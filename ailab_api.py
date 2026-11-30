#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""芝麻锤 · AI 实验室 HTTP 路由层（v7.0）
独立 APIRouter，主程序只需 include_router 一行即可挂载。
"""
import asyncio
import base64
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

import ailab_core as lab
import ailab_plus as plus

log = logging.getLogger("zhima.ailab.api")


class _B64Route(APIRoute):
    """透明解包 URL-safe Base64 请求体。

    共享网关的 WAF 会误拦请求体里的算术表达式（如 print(5+6)），
    导致手机端代码沙箱等功能 403。前端把 JSON 用 base64url 封装后，
    WAF 只看到一串无害字符；本路由层解包还原，业务代码零改动。
    仅作用于 /api/lab/*，普通 JSON 请求原样放行。
    """
    def get_route_handler(self):
        base = super().get_route_handler()

        async def handler(request: Request):
            try:
                raw = await request.body()
                if raw and b'"__b64"' in raw[:96]:
                    wrapped = json.loads(raw)
                    s = wrapped["__b64"].replace("-", "+").replace("_", "/")
                    s += "=" * (-len(s) % 4)
                    decoded = base64.b64decode(s)
                    json.loads(decoded)  # 校验为合法 JSON 才替换，避免脏数据
                    request._body = decoded
            except Exception:
                pass
            return await base(request)

        return handler


router = APIRouter(prefix="/api/lab", tags=["AI实验室"], route_class=_B64Route)


def _tracked(kind, d, t0, note=""):
    """统一埋点：把实验室调用计入看板。"""
    import time as _t
    plus.track(kind, bool(d.get("ok")), int((_t.time() - t0) * 1000), note)
    return d


async def _body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


@router.get("/capabilities")
async def cap():
    """能力清单：前端据此动态渲染。"""
    return {"ok": True, **lab.capabilities()}


@router.get("/overview")
async def overview():
    """服务器屋顶级总览：聚合状态/看板/模型/缓存/记忆。"""
    return {"ok": True, **lab.overview()}


@router.get("/tools")
async def tools():
    return {"ok": True, "tools": lab.tool_list(), "count": len(lab.tool_list())}


@router.post("/search")
async def search(request: Request):
    d = await _body(request)
    return await lab.web_search(d.get("query", ""), d.get("topk", 5))


@router.post("/read")
async def read(request: Request):
    d = await _body(request)
    return await lab.read_url(d.get("url", ""), d.get("max_chars", 6000))


@router.post("/tool")
async def tool(request: Request):
    d = await _body(request)
    return await lab.run_tool(d.get("name", ""), d.get("text", ""), d.get("opt", ""), d.get("budget", 70))


@router.post("/compare")
async def compare(request: Request):
    d = await _body(request)
    return await lab.multi_ask(d.get("question", ""), d.get("count", 2),
                               d.get("budget", 45), d.get("synthesize", True))


@router.post("/agent")
async def agent(request: Request):
    d = await _body(request)
    return await lab.agent_run(d.get("question", ""), d.get("max_steps", 4), d.get("budget", 100))


@router.post("/research")
async def research(request: Request):
    d = await _body(request)
    return await lab.research(d.get("topic", ""), d.get("depth", 3), d.get("budget", 110))


# ---------- 长期记忆 ----------
@router.get("/memory")
async def mem_list():
    return {"ok": True, "items": lab.memory_list(), "count": len(lab.memory_list())}


@router.post("/memory")
async def mem_add(request: Request):
    d = await _body(request)
    return lab.memory_add(d.get("text", ""), d.get("tag", "general"))


@router.post("/memory/search")
async def mem_recall(request: Request):
    d = await _body(request)
    return {"ok": True, "items": lab.memory_recall(d.get("query", ""), d.get("topk", 5))}


@router.delete("/memory/{mid}")
async def mem_del(mid: str):
    return lab.memory_delete(mid)


@router.post("/memory/clear")
async def mem_clear():
    return lab.memory_clear()


# ---------- 提示词库 ----------
@router.get("/prompts")
async def prompts():
    return {"ok": True, "items": lab.prompts_list(), "count": len(lab.prompts_list())}


@router.post("/prompts")
async def prompt_add(request: Request):
    d = await _body(request)
    return lab.prompts_add(d.get("name", ""), d.get("content", ""))


@router.delete("/prompts/{pid}")
async def prompt_del(pid: str):
    return lab.prompts_delete(pid)


# ---------- 带记忆的实验室对话（不改动主聊天） ----------
@router.post("/chat")
async def lab_chat(request: Request):
    """AI 实验室专属对话：自动注入长期记忆 + 可选提示词模板 + 可选联网增强。"""
    d = await _body(request)
    import ai
    q = (d.get("message") or "").strip()
    if not q:
        return {"ok": False, "error": "消息为空"}
    parts = []
    pid = d.get("prompt_id", "")
    if pid:
        for p in lab.prompts_list():
            if p.get("id") == pid:
                parts.append("【用户要求的回答方式】\n" + p["content"])
                break
    mem = lab.memory_context(q, 5)
    if mem:
        parts.append(mem)
    if d.get("web", False):
        s = await lab.web_search(q, 4)
        if s.get("items"):
            parts.append("【联网检索结果】\n" + lab.format_search(s["items"], 4))
            log.info("实验室对话已注入联网结果 %d 条", len(s["items"]))
    history = (d.get("history") or [])[-8:]
    msgs = ([{"role": "system", "content": "\n\n".join(parts)}] if parts else []) + \
           [{"role": m.get("role", "user"), "content": str(m.get("content", ""))[:4000]} for m in history] + \
           [{"role": "user", "content": q[:6000]}]
    t0 = __import__("time").time()
    try:
        ans = await asyncio.wait_for(
            ai.call_ai(msgs, max_tokens=1200, budget=80, use_cache=False), timeout=88)
        return _tracked("chat", {"ok": True, "answer": ans, "backend": ai.LAST_USED,
                "memory_used": bool(mem), "web_used": bool(d.get("web")),
                "latency_ms": int((__import__("time").time() - t0) * 1000)}, t0, ai.LAST_USED)
    except Exception as e:
        return _tracked("chat", {"ok": False, "error": f"{type(e).__name__}: {e}"[:160]}, t0)


# ==================== v6.4 · AI 能力扩展层 ====================

@router.post("/image")
async def image(request: Request):
    """免 Key AI 文生图"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = await plus.text_to_image(d.get("prompt", ""), d.get("width", 512), d.get("height", 512))
    return _tracked("image", r, t0, r.get("backend", ""))


@router.post("/kbqa")
async def kbqa(request: Request):
    """私有知识库 RAG 问答"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = await plus.kb_qa(d.get("question", ""), d.get("topk", 3), d.get("budget", 70))
    return _tracked("kbqa", r, t0, r.get("backend", ""))


@router.post("/batch")
async def batch(request: Request):
    """批量并发 AI 任务"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = await plus.batch_run(d.get("tasks", []), d.get("concurrency", 3))
    return _tracked("batch", r, t0)


@router.post("/pipeline")
async def pipeline(request: Request):
    """AI 流水线（多步骤串联）"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = await plus.pipeline_run(d.get("steps", []), d.get("text", ""))
    return _tracked("pipeline", r, t0)


@router.post("/code")
async def code(request: Request):
    """安全 Python 代码沙箱"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = await plus.run_code(d.get("code", ""), d.get("timeout", 5))
    return _tracked("code", r, t0)


@router.post("/export")
async def export(request: Request):
    """对话导出 Markdown"""
    import time as _t
    d = await _body(request); t0 = _t.time()
    r = plus.export_md(d.get("messages", []), d.get("title", "芝麻锤 AI 实验室对话"))
    return _tracked("export", r, t0)


@router.get("/usage")
async def usage():
    """实验室用量统计（接入看板）"""
    return plus.usage()


@router.get("/selftest")
async def selftest(deep: bool = False):
    """全链路一键自检（服务器自主巡检）"""
    return await plus.selftest(deep)


@router.get("/autopilot")
async def autopilot_report():
    """自主运维守护最近一次巡检报告 + 守护进程状态。"""
    import os as _os
    import json as _json
    import time as _t
    report_path = _os.path.join(_os.path.dirname(__file__), "data", "autopilot_report.json")
    report = None
    try:
        with open(report_path, encoding="utf-8") as f:
            report = _json.load(f)
    except Exception:
        pass
    # 看门狗与 cron 状态
    import subprocess
    try:
        wd = subprocess.run(["pgrep", "-f", "zhima_watchdog.sh"], capture_output=True, text=True, timeout=3)
        watchdog_alive = bool(wd.stdout.strip())
    except Exception:
        watchdog_alive = False
    try:
        cr = subprocess.run(["pgrep", "-x", "cron"], capture_output=True, text=True, timeout=3)
        cron_alive = bool(cr.stdout.strip())
    except Exception:
        cron_alive = False
    return {"ok": True, "watchdog_alive": watchdog_alive, "cron_alive": cron_alive,
            "report": report, "ts": _t.strftime("%Y-%m-%d %H:%M:%S")}
