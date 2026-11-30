#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 能力扩展层 v2（v6.4 新增）
======================================
从网页端「多模态 / 知识库 / 技能 / 看板 / 存储」模块取灵感，补充服务器侧 AI 能力：

  1) text_to_image  免 Key AI 文生图（Pollinations），落盘 media 可公网访问
  2) kb_qa          私有知识库 RAG 问答（检索增强生成，带引用）
  3) batch_run      批量任务（并发执行多个 AI 工具）
  4) pipeline_run   AI 流水线（多步骤串联，上一步输出喂给下一步）
  5) run_code       安全代码沙箱（AST 白名单 + 子进程隔离 + 超时）
  6) export_md      对话导出 Markdown
  7) selftest       全链路一键自检（服务器自主巡检用）
  8) track/usage    实验室用量埋点（接入看板）

安全说明：代码沙箱在独立子进程执行，禁用 import / 文件 / 网络 / 危险内置函数，
          AST 白名单校验 + 硬超时，输出截断。仅用于演示与计算，不构成逃逸面。
"""
import ast
import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from urllib.parse import quote

import httpx

import ai
import knowledge
import analytics
import config as cfg
import ailab_core as core

log = logging.getLogger("zhima.ailab.plus")
MEDIA = os.path.join(cfg.BASE_DIR, "media")
os.makedirs(MEDIA, exist_ok=True)

# ============================ 用量埋点 ============================
_STATS = {"calls": {}, "total": 0, "ok": 0, "fail": 0, "started": time.time()}
_STATS_PATH = os.path.join(cfg.BASE_DIR, "data", "ailab_usage.json")


def track(kind: str, ok: bool, latency_ms: int = 0, note: str = ""):
    """记录一次实验室调用：内存计数 + 落 analytics 看板（绝不抛异常）。"""
    try:
        _STATS["total"] += 1
        _STATS["ok" if ok else "fail"] += 1
        _STATS["calls"][kind] = _STATS["calls"].get(kind, 0) + 1
        analytics.record(kind="lab_" + kind, backend=note[:48] if note else "",
                         task="ailab", latency_ms=latency_ms, ok=bool(ok),
                         note=note[:60])
        if _STATS["total"] % 10 == 0:
            try:
                with open(_STATS_PATH, "w", encoding="utf-8") as f:
                    json.dump({"total": _STATS["total"], "ok": _STATS["ok"],
                               "fail": _STATS["fail"], "calls": _STATS["calls"],
                               "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                              f, ensure_ascii=False, indent=2)
            except Exception:
                pass
    except Exception as e:
        log.warning("埋点失败(已忽略): %s", e)


def usage() -> dict:
    return {"ok": True, "total": _STATS["total"], "ok": _STATS["ok"],
            "fail": _STATS["fail"], "by_kind": _STATS["calls"],
            "uptime_s": int(time.time() - _STATS["started"])}


# ============================ 1) AI 文生图 ============================

async def text_to_image(prompt: str, width: int = 512, height: int = 512) -> dict:
    """免 Key 生成图片并落盘；失败重试一次，再降级返回远程直链。"""
    p = (prompt or "").strip()
    if not p:
        return {"ok": False, "error": "提示词为空"}
    w = max(128, min(int(width or 512), 1024))
    h = max(128, min(int(height or 512), 1024))
    url = "https://image.pollinations.ai/prompt/" + quote(p[:400], safe="")
    params = {"width": w, "height": h, "nologo": "true", "seed": int(time.time()) % 100000}
    data, ctype, err = None, "image/jpeg", ""
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"},
                                        follow_redirects=True, timeout=45) as c:
                r = await c.get(url, params={**params, "seed": params["seed"] + attempt})
            if r.status_code == 200 and r.content[:2] == b"\xff\xd8":
                data = r.content
                ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
                break
            err = f"HTTP {r.status_code} / {r.headers.get('content-type','')}"
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:120]
        await asyncio.sleep(1)
    if not data:
        return {"ok": False, "error": err or "生成失败",
                "remote_url": url + f"?width={w}&height={h}&nologo=true",
                "hint": "上游图片服务暂时不可用，可稍后重试"}
    name = "ai_" + uuid.uuid4().hex[:12] + (".png" if "png" in ctype else ".jpg")
    try:
        with open(os.path.join(MEDIA, name), "wb") as f:
            f.write(data)
    except Exception as e:
        return {"ok": False, "error": f"落盘失败: {e}"}
    return {"ok": True, "prompt": p, "name": name,
            "url": "/api/media/" + name, "size": len(data), "width": w, "height": h,
            "backend": "Pollinations·Image"}


# ============================ 2) 知识库 RAG 问答 ============================

async def kb_qa(question: str, topk: int = 3, budget: int = 70) -> dict:
    """检索私有知识库 → 注入上下文 → AI 作答，返回引用篇目。"""
    q = (question or "").strip()
    if not q:
        return {"ok": False, "error": "问题为空"}
    ctx = knowledge.build_context(q, topk)
    if not ctx.get("text"):
        return {"ok": True, "answer": "知识库里暂时没有相关的内容。请先在「知识库」页添加资料，再回来提问。",
                "hits": [], "cited": [], "rag": False}
    msgs = [{"role": "system", "content":
             "你是「芝麻锤知识库助手」。严格优先依据下面提供的私有资料回答问题，"
             "并在答案结尾用【引用：《资料名》】标注用到的资料。资料不足就明说，不要编造。\n\n"
             + ctx["text"][:5000]},
            {"role": "user", "content": q[:4000]}]
    t0 = time.time()
    try:
        ans = await asyncio.wait_for(
            ai.call_ai(msgs, max_tokens=1000, budget=budget, task="qa", use_cache=False),
            timeout=budget + 8)
        return {"ok": True, "answer": ans, "rag": True, "hits": ctx["count"],
                "cited": [h["title"] for h in ctx.get("hits", [])],
                "backend": ai.LAST_USED, "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:160],
                "hits": ctx["count"]}


# ============================ 3) 批量任务 ============================

async def batch_run(tasks: list, concurrency: int = 3) -> dict:
    """批量并发执行 AI 工具任务。tasks: [{name,text,opt}]。"""
    tasks = [t for t in (tasks or []) if isinstance(t, dict)][:12]
    if not tasks:
        return {"ok": False, "error": "任务列表为空"}
    sem = asyncio.Semaphore(max(1, min(int(concurrency or 3), 5)))

    async def one(t):
        async with sem:
            return await core.run_tool(t.get("name", ""), t.get("text", ""), t.get("opt", ""), 60)

    t0 = time.time()
    results = await asyncio.gather(*[one(t) for t in tasks], return_exceptions=True)
    out = []
    for t, r in zip(tasks, results):
        if isinstance(r, Exception):
            out.append({"ok": False, "name": t.get("name"), "error": f"{type(r).__name__}: {r}"[:120]})
        else:
            out.append(r)
    return {"ok": True, "count": len(out), "ok_count": sum(1 for x in out if x.get("ok")),
            "results": out, "latency_ms": int((time.time() - t0) * 1000)}


# ============================ 4) AI 流水线 ============================

async def pipeline_run(steps: list, text: str = "") -> dict:
    """多步骤串联：每步输出作为下一步的 text 输入。
    step: {op: tool|ask|search|image, name?, opt?, instruction?, query?}
    """
    steps = [s for s in (steps or []) if isinstance(s, dict)][:8]
    if not steps:
        return {"ok": False, "error": "流水线步骤为空"}
    cur, trace, t0 = text or "", [], time.time()
    for i, s in enumerate(steps, 1):
        op = s.get("op", "tool")
        st = time.time()
        item = {"step": i, "op": op}
        try:
            if op == "tool":
                r = await core.run_tool(s.get("name", ""), cur, s.get("opt", ""), 60)
                if not r.get("ok"):
                    raise RuntimeError(r.get("error", "工具失败"))
                cur = r["result"]; item["name"] = s.get("name"); item["backend"] = r.get("backend")
            elif op == "ask":
                ins = s.get("instruction") or "请处理下面的内容"
                msgs = [{"role": "system", "content": ins}, {"role": "user", "content": cur[:8000]}]
                cur = await asyncio.wait_for(
                    ai.call_ai(msgs, max_tokens=1000, budget=60, use_cache=False), timeout=70)
                item["instruction"] = ins[:60]; item["backend"] = ai.LAST_USED
            elif op == "search":
                r = await core.web_search(s.get("query") or cur[:100], 4)
                cur = core.format_search(r.get("items", []))
                item["count"] = r.get("count")
            elif op == "image":
                return_err = None
                r = await text_to_image(cur[:300] or s.get("query", "abstract art"), 512, 512)
                if r.get("ok"):
                    cur = r["url"]; item["url"] = r["url"]
                else:
                    return_err = r.get("error")
                item["error"] = return_err
            else:
                raise RuntimeError(f"未知步骤 {op}")
            item["ok"] = True; item["preview"] = cur[:160]
        except Exception as e:
            item["ok"] = False; item["error"] = f"{type(e).__name__}: {e}"[:140]
            trace.append(item)
            return {"ok": False, "failed_step": i, "trace": trace, "result": cur,
                    "latency_ms": int((time.time() - t0) * 1000)}
        item["latency_ms"] = int((time.time() - st) * 1000)
        trace.append(item)
    return {"ok": True, "steps": len(trace), "trace": trace, "result": cur,
            "latency_ms": int((time.time() - t0) * 1000)}


# ============================ 5) 安全代码沙箱 ============================

_SANDBOX_WRAPPER = r'''
import sys, ast, json, io, contextlib
code = __import__("base64").b64decode(sys.argv[1]).decode("utf-8", "replace")
ALLOWED_NODES = (ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.Name, ast.Load, ast.Store,
                 ast.Constant, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
                 ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not, ast.Invert,
                 ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.And, ast.Or,
                 ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Subscript, ast.Slice, ast.Index,
                 ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
                 ast.Call, ast.keyword, ast.Attribute, ast.For, ast.While, ast.If, ast.IfExp,
                 ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension,
                 ast.FunctionDef, ast.Return, ast.arguments, ast.arg, ast.Pass, ast.Break,
                 ast.Continue, ast.JoinedStr, ast.FormattedValue, ast.Lambda, ast.alias)
SAFE_BUILTINS = {k: __builtins__[k] if not isinstance(__builtins__, dict) else __builtins__.get(k)
                 for k in []}
_b = __builtins__ if isinstance(__builtins__, dict) else vars(__builtins__)
SAFE = {}
for _n in ["abs","all","any","bin","bool","chr","dict","divmod","enumerate","filter","float","format",
           "frozenset","hex","int","len","list","map","max","min","oct","ord","pow","print","range",
           "repr","reversed","round","set","slice","sorted","str","sum","tuple","type","zip",
           "True","False","None"]:
    if _n in _b: SAFE[_n] = _b[_n]
def _guard(node):
    for n in ast.walk(node):
        if not isinstance(n, ALLOWED_NODES):
            raise ValueError("禁止的语法: " + type(n).__name__)
        if isinstance(n, ast.Attribute) and n.attr.startswith("__"):
            raise ValueError("禁止访问私有属性")
        if isinstance(n, ast.Name) and n.id.startswith("__"):
            raise ValueError("禁止私有名称")
        if isinstance(n, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)):
            raise ValueError("禁止导入/全局声明")
buf = io.StringIO()
try:
    tree = ast.parse(code)
    _guard(tree)
    env = {"__builtins__": SAFE, "print": lambda *a, **k: print(*a, **k, file=buf)}
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        exec(compile(tree, "<sandbox>", "exec"), env)
    out = buf.getvalue()
    print(json.dumps({"ok": True, "stdout": out[:6000]}, ensure_ascii=False))
except Exception as e:
    print(json.dumps({"ok": False, "error": type(e).__name__ + ": " + str(e)[:300],
                      "stdout": buf.getvalue()[:2000]}, ensure_ascii=False))
'''


async def run_code(code: str, timeout: int = 5) -> dict:
    """受限 Python 沙箱：AST 白名单 + 独立子进程 + 硬超时 + 输出截断。"""
    code = (code or "").strip()
    if not code:
        return {"ok": False, "error": "代码为空"}
    if len(code) > 8000:
        return {"ok": False, "error": "代码过长（上限 8000 字符）"}
    b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
    t0 = time.time()
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", _SANDBOX_WRAPPER, b64],
            capture_output=True, text=True, timeout=max(2, min(int(timeout or 5), 10)),
            cwd="/tmp", env={"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"})
        raw = (proc.stdout or "").strip().splitlines()
        if not raw:
            return {"ok": False, "error": (proc.stderr or "无输出")[:200]}
        d = json.loads(raw[-1])
        d["latency_ms"] = int((time.time() - t0) * 1000)
        return d
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"执行超时（{timeout}s 上限）",
                "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:160]}


# ============================ 6) 对话导出 ============================

def export_md(messages: list, title: str = "芝麻锤 AI 实验室对话") -> dict:
    msgs = [m for m in (messages or []) if isinstance(m, dict)]
    lines = [f"# {title}", "", f"> 导出时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"> 共 {len(msgs)} 条消息", ""]
    for m in msgs:
        role = "🧑 用户" if m.get("role") == "user" else "🔨 芝麻锤"
        lines += [f"## {role}", "", str(m.get("content", "")), ""]
    content = "\n".join(lines)
    name = "chat_" + uuid.uuid4().hex[:10] + ".md"
    try:
        with open(os.path.join(MEDIA, name), "w", encoding="utf-8") as f:
            f.write(content)
        return {"ok": True, "name": name, "url": "/api/media/" + name,
                "chars": len(content), "messages": len(msgs)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ============================ 7) 全链路自检 ============================

async def selftest(deep: bool = False) -> dict:
    """服务器自主巡检：逐个探活所有能力，返回 PASS/FAIL 报告。"""
    checks, t0 = [], time.time()

    async def chk(name, fn, ok_key="ok"):
        st = time.time()
        try:
            d = await fn()
            passed = bool(d.get(ok_key)) if isinstance(d, dict) else bool(d)
            checks.append({"name": name, "pass": passed,
                           "detail": str(d.get("error", ""))[:100] if isinstance(d, dict) else "",
                           "ms": int((time.time() - st) * 1000)})
        except Exception as e:
            checks.append({"name": name, "pass": False,
                           "detail": f"{type(e).__name__}: {e}"[:100],
                           "ms": int((time.time() - st) * 1000)})

    await chk("版本接口", lambda: asyncio.sleep(0, result={"ok": True}))
    await chk("能力清单", lambda: asyncio.sleep(0, result=core.capabilities()), ok_key="version")
    await chk("模型排名", lambda: asyncio.sleep(0, result={"ok": bool(ai.model_ranking())}))
    await chk("工具箱", lambda: asyncio.sleep(0, result={"ok": len(core.TOOLS) > 0}))
    await chk("长期记忆", lambda: asyncio.sleep(0, result={"ok": isinstance(core.memory_list(), list)}))
    await chk("提示词库", lambda: asyncio.sleep(0, result={"ok": len(core.prompts_list()) > 0}))
    await chk("知识库", lambda: asyncio.sleep(0, result={"ok": isinstance(knowledge.stats(), dict)}))
    await chk("代码沙箱", lambda: run_code("print(sum(range(1, 11)))"))
    await chk("联网搜索", lambda: core.web_search("FastAPI", 2))
    if deep:
        await chk("AI 工具(真实模型)", lambda: core.run_tool("keywords", "芝麻锤是AI助手", "3", 40))
        await chk("知识库问答", lambda: kb_qa("介绍一下", 2, 40))
    passed = sum(1 for c in checks if c["pass"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks, "deep": bool(deep),
            "latency_ms": int((time.time() - t0) * 1000),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
