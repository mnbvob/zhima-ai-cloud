#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 一体化应用入口（单进程）
================================
一个进程同时跑：Web 服务（PWA 主页 + 控制台）+ QQ 机器人（BotManager 进程内自愈）。
启动：python3 app.py  （默认端口 8088，可用 PORT 环境变量覆盖）
"""
import os
import time
import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

import config as cfg
import admin
import ai
import bot
import codegame
import skills
import sessions
import knowledge
import personas
import analytics
import storage as store
from bot import BOT, handle_web_message
import hashlib
import json as _json

# Ollama 云端密钥：只在服务端进程内加载，源码 / 前端 / 下载包均不含明文
import ollama_gateway as _ollama
_OLLAMA_KEY_READY = _ollama.install_env()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE_DIR, "static")
MEDIA = os.path.join(BASE_DIR, "media")
LOGS = os.path.join(BASE_DIR, "logs")
os.makedirs(MEDIA, exist_ok=True)
os.makedirs(LOGS, exist_ok=True)

# 日志同时写文件（控制台日志读取用）
_fh = logging.FileHandler(os.path.join(LOGS, "bot.log"), encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_fh)
log = logging.getLogger("zhima.server")


# ===================== 控制台访问密码鉴权（默认 1026） =====================
ADMIN_COOKIE = "zhima_admin"


def _admin_token() -> str:
    """由访问密码派生出的无状态令牌（重启后仍有效，改密码即失效）。"""
    return hashlib.sha256(("zhima::" + cfg.ADMIN_PASS).encode("utf-8")).hexdigest()[:32]


def _authed(req: Request) -> bool:
    return req.cookies.get(ADMIN_COOKIE) == _admin_token()


def _sc(req: Request) -> str:
    """取回当前请求携带的 sharecode（托管网关要求透传，否则跳转后 403）。"""
    try:
        v = req.query_params.get("sharecode") or ""
    except Exception:
        v = ""
    if not v:
        try:
            v = req.headers.get("x-sharecode") or ""
        except Exception:
            v = ""
    return v


def _redirect(req: Request, path: str) -> RedirectResponse:
    """构造保留 sharecode 的重定向，避免跳到无权限页面。"""
    sc = _sc(req)
    sep = "&" if "?" in path else "?"
    if sc and "sharecode=" not in path:
        path = f"{path}{sep}sharecode={sc}"
    return RedirectResponse(path, status_code=303)


def _auth_guard(req: Request):
    """未登录时：API 返回 401 JSON，页面跳转 /login（保留 sharecode）。已登录返回 None。"""
    if _authed(req):
        return None
    path = (req.url.path or "")
    # API 路径始终返回 401（前端 authFetch 据此跳登录）；页面路径才跳转到登录页
    if path.startswith("/admin/api/") or path.startswith("/api/"):
        return JSONResponse({"ok": False, "msg": "未登录或会话已过期"}, status_code=401)
    return _redirect(req, "/login")


# ===================== 多 worker 主锁（gunicorn 多进程下只让一个 worker 跑后台任务） =====================
import fcntl as _fcntl

_LEADER_LOCK_PATH = os.path.join(LOGS, ".leader.lock")


def _acquire_leader():
    """在 worker 进程内（fork 之后）打开锁文件并抢非阻塞排他锁。
    抢到返回保留打开的文件描述符（持有即主），抢不到返回 None。
    这样 gunicorn 多 worker 时不会重复拉起 Bot / 看门狗；主 worker 挂掉后
    锁自动释放，gunicorn 拉起的新 worker 会在自己的 lifespan 里重新抢主，实现自愈。
    """
    try:
        fd = open(_LEADER_LOCK_PATH, "w")
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        return fd
    except OSError:
        try:
            fd.close()
        except Exception:
            pass
        return None


@asynccontextmanager
async def lifespan(app):
    log.info("🚀 芝麻锤一体化应用启动（%s）", cfg.VERSION)
    # 多 worker 单例：只让抢到主锁的 worker 负责 Bot 与后台看门狗
    leader = _acquire_leader()
    if leader:
        # 打开即自愈：启动机器人（无凭证/关闭自动托管时自动跳过）
        try:
            await BOT.start()
        except Exception as e:
            log.warning("BotManager 启动失败（可稍后在控制台手动启动）: %s", e)
        # 本地 AI 引擎保活看门狗（挂了自动拉起，消灭“断机/卡”）
        ai.ensure_local_at_startup()
        llm_task = asyncio.create_task(ai.llm_watchdog(60))
        health_task = asyncio.create_task(ai.ai_health_check_loop(120))
        arena_task = asyncio.create_task(ai.model_arena_loop(600))   # 模型竞技场：评估选最强免费核心
        log.info("本 worker 已抢到主锁：负责 Bot 与后台看门狗")
    else:
        llm_task = health_task = arena_task = None
        log.info("本 worker 未抢到主锁：仅处理 Web 请求，后台任务由主 worker 负责")
    try:
        yield
    finally:
        for t in (llm_task, health_task, arena_task):
            if t:
                t.cancel()
        if leader:
            try:
                BOT.stop()
            except Exception:
                pass
            try:
                leader.close()
            except Exception:
                pass


app = FastAPI(title="芝麻锤一体化应用", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
# v7.3 · 响应压缩：移动端省流量（Starlette 内置开源中间件，gunicorn/单进程通用）
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=512)



# ===================== 健康检查 =====================
@app.get("/health")
async def health():
    try:
        from ai import llm_ready
        llm = "ok" if llm_ready() else "down"
    except Exception:
        llm = "down"
    return {
        "app": "ok",
        "bot": "online" if BOT.connected else ("running" if BOT.running else "offline"),
        "llm": llm,
        "version": cfg.VERSION,
        "auto_manage": cfg.CFG.get("auto_manage", True),
        "ai_backends_ok": sum(1 for b in ai.ai_health_report() if b["enabled"] and b["ok"]),
        "ollama": _ollama.status(ttl=600),
    }


# ===================== 在线状态查询系统（公开，可一直轮询） =====================
@app.get("/status")
async def public_status(req: Request):
    """公开状态 JSON：机器人/AI/各后端健康/运行时长/消息量/最近事件，供看板持续轮询。
    额外带 authed 标记（仅表示“当前浏览器会话是否已登录控制台”），供门户判定是否显示控制台，
    避免门户为探测登录态而请求受保护接口导致浏览器控制台出现 401 噪声。"""
    d = admin.public_status()
    d["authed"] = _authed(req)
    return JSONResponse(d)


@app.post("/api/arena/reeval")
async def api_arena_reeval():
    """手动触发一轮「模型竞技场」即时评估：逐个探测所有免费大模型并重新选出最强核心。

    v5.7 新功能：让"结合所有 AI 大模型 → 系统性评估 → 选最强免费核心"从后台自动
    变成用户可见、可一键触发。带 _ARENA_GUARD 锁串行，避免并发打爆免费额度。
    """
    try:
        await asyncio.wait_for(ai.model_arena(), timeout=90)
        return JSONResponse({"ok": True, "core_model": ai.core_model(),
                             "model_ranking": ai.model_ranking(),
                             "msg": "评估完成"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"评估未完成：{e}",
                             "core_model": ai.core_model(),
                             "model_ranking": ai.model_ranking()})


@app.get("/status.html")
async def status_page():
    return FileResponse(os.path.join(STATIC, "status.html"))


# ===================== 版本与更新系统（PWA 更新中心 / 原生安卓内部自动更新共用） =====================
_RELEASE_CACHE = {"mtime": 0.0, "data": None}

def _load_release():
    """读取发布元数据 version.json（带 mtime 缓存，部署新版本后自动刷新）。"""
    global _RELEASE_CACHE
    p = os.path.join(BASE_DIR, "version.json")
    try:
        m = os.path.getmtime(p)
        if _RELEASE_CACHE["data"] is not None and _RELEASE_CACHE["mtime"] == m:
            return _RELEASE_CACHE["data"]
        with open(p, "r", encoding="utf-8") as f:
            d = _json.load(f)
        _RELEASE_CACHE = {"mtime": m, "data": d}
        return d
    except Exception:
        return {"version": cfg.VERSION, "build": 0, "notes": []}


def _cmp_ver(a: str, b: str) -> int:
    """版本号比较：a>b 返回 1，a<b 返回 -1，相等 0。支持 v1.2.3 / 1.2.3 形式。"""
    def _n(s):
        s = str(s).lstrip("vV").split("-")[0]
        out = []
        for x in s.split("."):
            try:
                out.append(int(x))
            except Exception:
                out.append(0)
        while len(out) < 3:
            out.append(0)
        return out[:3]
    aa, bb = _n(a), _n(b)
    return (aa > bb) - (aa < bb)


@app.get("/api/version")
async def api_version():
    """返回当前运行版本与最新发布版本，供前端判定是否需要更新。"""
    rel = _load_release()
    latest = rel.get("version", cfg.VERSION)
    return JSONResponse({
        "ok": True,
        "running": cfg.VERSION,
        "latest": latest,
        "update_available": _cmp_ver(latest, cfg.VERSION) > 0,
        "build": rel.get("build", 0),
        "released": rel.get("released", ""),
        "notes": rel.get("notes", []),
    })


@app.get("/api/update/check")
async def api_update_check():
    """原生安卓「内部自动更新」轮询入口：返回完整发布元数据 + 当前运行版本 + 是否可更新。

    原生 APP 用 UpdateManager 周期性调用本接口；当 latest 高于 App 自带版本且 apk.url 可用时，
    触发「下载 → 安装」流程。PWA 更新中心同样复用本接口的最新版本与更新日志。
    """
    rel = _load_release()
    latest = rel.get("version", cfg.VERSION)
    return JSONResponse({
        "ok": True,
        "app_id": rel.get("app_id", "com.zhima.hammer"),
        "running": cfg.VERSION,
        "latest": latest,
        "build": rel.get("build", 0),
        "released": rel.get("released", ""),
        "channel": rel.get("channel", "stable"),
        "min_android": rel.get("min_android", "1.0.0"),
        "site": rel.get("site", cfg.PUBLIC_BASE),
        "apk": rel.get("apk", {}),
        "notes": rel.get("notes", []),
        "update_available": _cmp_ver(latest, cfg.VERSION) > 0,
    })


# ===================== v5.9：聊天增强公共层 =====================
def _record_chat(t0, kind, backend, **kw):
    """请求级埋点。任何异常都吞掉，绝不影响聊天主流程。"""
    try:
        analytics.record(kind=kind, backend=backend,
                         task=kw.get("task", "general"), skill=kw.get("skill", ""),
                         persona=kw.get("persona", ""), cached=bool(kw.get("cached")),
                         kb_hits=int(kw.get("kb", 0)),
                         latency_ms=int((time.monotonic() - t0) * 1000),
                         first_ms=int(kw.get("first_ms", 0)), ok=bool(kw.get("ok", True)),
                         chars=int(kw.get("chars", 0)), sid=kw.get("sid", ""),
                         note=kw.get("note", ""))
    except Exception as e:
        log.warning("埋点异常（已忽略）: %s", e)


def _enhanced_messages(text, sid, bsess):
    """统一构造 messages：私有知识库检索 + AI 人设 system prompt + 长会话压缩。
    返回 (messages, kb_hits, persona_id)。任一新模块异常都自动退回 v5.8 旧行为。"""
    kb_ctx, kb_n, sys_p = "", 0, cfg.CFG.get("system_prompt", "")
    try:
        if knowledge.stats().get("enabled"):
            c = knowledge.build_context(text)
            kb_ctx, kb_n = c["text"], c["count"]
    except Exception as e:
        log.warning("知识库检索异常（已忽略）: %s", e)
    try:
        sys_p = personas.system_prompt(sid, extra=kb_ctx, base=sys_p)
        persona_id = personas.current(sid).get("id", "default")
    except Exception as e:
        log.warning("人设读取异常（已忽略）: %s", e)
        persona_id = "default"
        if kb_ctx:
            sys_p = (sys_p or "") + "\n\n" + kb_ctx
    ai_cmd = bot.match_ai_command(text)
    if ai_cmd:
        msgs = [{"role": "system", "content": ai_cmd[0] + (("\n\n" + kb_ctx) if kb_ctx else "")},
                {"role": "user", "content": ai_cmd[1]}]
    elif sid:
        msgs = sessions.build_messages(sid, sys_p, text)
    else:
        old = bsess.build_messages(text)
        msgs = [{"role": "system", "content": sys_p}] + (list(old[1:]) if old else
               [{"role": "user", "content": text}])
    return msgs, kb_n, persona_id


# ===================== 网页聊天（与 QQ 同源能力） =====================
# v5.9：统一聊天管道 —— 技能自动执行 → 指令/游戏分发 → 知识库/人设注入 → 多轮会话记忆
#       → 任务路由调用最强模型 → 回答质量自评与自动重试 → 请求级埋点。
# 旧调用（只传 message/messages，不带 session_id）行为完全不变，保证零回归。
async def _chat_pipeline(text: str, session_id: str = "", use_skills: bool = True) -> dict:
    """返回统一响应字典。任何异常都被收敛成可读回复，绝不把 500 抛给前端。"""
    text = (text or "").strip()
    if not text:
        return {"reply": "（说点什么吧～）", "error": False, "backend": ""}
    t0 = time.monotonic()
    meta = {"skill": "", "skill_name": "", "skill_icon": "", "task": "general",
            "session_id": session_id, "memory": False, "stream": False,
            "kb": 0, "persona": "default", "retried": False}

    # ① 技能中枢：高置信度意图直接由代码算出确定结果（不劳模型猜）
    if use_skills:
        try:
            r = await skills.auto_run(text)
        except Exception as e:
            log.warning("技能中枢异常: %s", e)
            r = None
        if r and r.get("ok"):
            if session_id:
                sessions.append(session_id, "user", text)
                sessions.append(session_id, "assistant", r["text"])
            meta.update({"skill": r.get("skill", ""), "skill_name": r.get("name", ""),
                         "skill_icon": r.get("icon", ""), "backend": "⚡ 技能中枢"})
            try:
                meta["persona"] = personas.current(session_id).get("id", "default")
            except Exception:
                pass
            _record_chat(t0, "skill", "⚡ 技能中枢", task="skill",
                         skill=meta["skill"], persona=meta["persona"],
                         chars=len(r["text"]), sid=session_id)
            return {"reply": r["text"], "error": False, **meta}

    # ② 会话对象：有 session_id 走隔离的持久会话；否则沿用全局 web 会话（旧行为）
    if session_id:
        _, _sess = sessions.ensure(session_id)
        bsess = bot.get_session("web_" + session_id)
        meta["memory"] = True
    else:
        bsess = bot._WEB_SESSION

    # ③ 指令 / 游戏 / 系统 分发（复用既有成熟能力，保持完全兼容）
    try:
        cmd = await bot._dispatch(text, bsess, "web")
    except Exception as e:
        log.warning("指令分发异常: %s", e)
        cmd = None
    if cmd is not None and str(cmd).strip():
        if session_id:
            sessions.append(session_id, "user", text)
            sessions.append(session_id, "assistant", str(cmd))
        meta["backend"] = "指令/游戏"
        _record_chat(t0, "cmd", "指令/游戏", task="cmd", persona=meta["persona"],
                     chars=len(str(cmd)), sid=session_id)
        return {"reply": str(cmd), "error": False, **meta}

    # ④ v5.9：构造 messages —— 私有知识库检索 + 人设 system prompt + 长会话压缩
    msgs, kb_n, persona_id = _enhanced_messages(text, session_id, bsess)
    meta["kb"] = kb_n
    meta["persona"] = persona_id
    task = ai.detect_task(msgs)
    meta["task"] = task

    # ⑤ 调用 AI（按任务类型选擅长模型 + 缓存）
    try:
        reply = await asyncio.wait_for(
            ai.call_ai(msgs, task=task),
            timeout=float(cfg.CFG.get("reply_timeout", 110)) + 15,
        )
    except asyncio.TimeoutError:
        reply = "（AI 响应超时，已自动切换备用通道，稍后再试～）"
        log.warning("web chat 超时（%.0fs）", cfg.CFG.get("reply_timeout", 110))
    except Exception as e:
        reply = "（AI 暂时开小差了，稍后再试～）"
        log.warning("web chat error: %s", e)
    # v5.9：回答质量自评不合格 → 自动换一个后端重试一次（限时，避免拖长总耗时）
    ok_q, why = ai.answer_quality(reply)
    if not ok_q and (time.monotonic() - t0) < 60:
        try:
            retry = await asyncio.wait_for(
                ai.call_ai(msgs, task=task, use_cache=False, skip_first=1, budget=40),
                timeout=48)
            if ai.answer_quality(retry)[0]:
                reply = retry
                meta["retried"] = True
                log.info("回答质量自评不合格(%s)，换后端重试成功", why)
        except Exception as e:
            log.warning("质量重试未成功（保留原回复）: %s", e)
    if not reply:
        reply = "（我一时不知道说什么好…）"
    if session_id:
        sessions.append(session_id, "user", text)
        sessions.append(session_id, "assistant", reply)
    else:
        try:
            bsess.remember(text, reply)
        except Exception:
            pass
    meta["backend"] = getattr(ai, "LAST_USED", "")
    _record_chat(t0, "chat", meta["backend"], task=task, persona=persona_id,
                 kb=kb_n, ok=ai.answer_quality(reply)[0], chars=len(reply),
                 sid=session_id, note="retry" if meta["retried"] else "")
    return {"reply": reply, "error": False, **meta}


@app.post("/api/chat")
async def chat(req: Request):
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"reply": "（消息格式不对）"})
    messages = body.get("messages") or []
    text = body.get("message") or (messages[-1]["content"] if messages else "")
    sid = str(body.get("session_id") or "").strip()
    use_skills = body.get("use_skills", True) is not False

    # Ollama 云端密钥：额度可用时优先用真大模型；无额度 / 异常自动回退原有免费链路
    try:
        st = _ollama.status()
        if st.get("quota") and str(text or "").strip():
            from starlette.concurrency import run_in_threadpool
            ans, err = await run_in_threadpool(
                _ollama.chat, str(text).strip(),
                "你是芝麻锤 AI 助手，请用中文简洁准确地回答。")
            if ans:
                return JSONResponse({"reply": ans, "error": False,
                                     "backend": "Ollama·" + st["model"],
                                     "ollama": True})
    except Exception:
        pass
    return JSONResponse(await _chat_pipeline(text, sid, use_skills))


@app.get("/api/ollama/status")
async def ollama_status(refresh: int = 0):
    """只读：密钥是否配置 / 是否通过鉴权 / 是否有额度。绝不返回密钥明文。"""
    return JSONResponse({"ok": True, **_ollama.status(refresh=bool(refresh))})


# ===================== v5.8 新功能：流式逐字输出（SSE） =====================
@app.post("/api/chat/stream")
async def chat_stream(req: Request):
    """Server-Sent Events 流式聊天：逐字推送，前端可随时「停止生成」。
    事件：meta / delta / done / error。技能与指令走一次性整段推送（结果确定，无需逐字）。"""
    try:
        body = await req.json()
    except Exception:
        body = {}
    messages = body.get("messages") or []
    text = body.get("message") or (messages[-1]["content"] if messages else "")
    sid = str(body.get("session_id") or "").strip()
    use_skills = body.get("use_skills", True) is not False

    async def gen():
        t0 = time.monotonic()
        kb_n, persona_id = 0, "default"
        def pack(obj):
            return "data: " + _json.dumps(obj, ensure_ascii=False) + "\n\n"
        text_in = (text or "").strip()
        if not text_in:
            yield pack({"type": "done", "full": "（说点什么吧～）", "backend": ""})
            return
        # ① 技能命中：一次性整段推送
        if use_skills:
            try:
                r = await skills.auto_run(text_in)
            except Exception:
                r = None
            if r and r.get("ok"):
                yield pack({"type": "meta", "backend": "⚡ 技能中枢",
                            "skill": r.get("skill", ""), "task": "skill"})
                for part in ai._chunk_text(r["text"], 24):
                    yield pack({"type": "delta", "text": part})
                    await asyncio.sleep(0.015)
                if sid:
                    sessions.append(sid, "user", text_in)
                    sessions.append(sid, "assistant", r["text"])
                yield pack({"type": "done", "full": r["text"], "backend": "⚡ 技能中枢",
                            "skill": r.get("skill", "")})
                _record_chat(t0, "skill", "⚡ 技能中枢", task="skill",
                             skill=r.get("skill", ""), persona=persona_id,
                             chars=len(r["text"]), sid=sid)
                return
        # ② 指令/游戏分发
        bsess = bot.get_session("web_" + sid) if sid else bot._WEB_SESSION
        try:
            cmd = await bot._dispatch(text_in, bsess, "web")
        except Exception:
            cmd = None
        if cmd is not None and str(cmd).strip():
            yield pack({"type": "done", "full": str(cmd), "backend": "指令/游戏"})
            if sid:
                sessions.append(sid, "user", text_in)
                sessions.append(sid, "assistant", str(cmd))
            _record_chat(t0, "cmd", "指令/游戏", task="cmd", persona=persona_id,
                         chars=len(str(cmd)), sid=sid)
            return
        # ③ v5.9：构造 messages（知识库检索 + 人设注入 + 长会话压缩）并流式生成
        if sid:
            _, _ = sessions.ensure(sid)
        msgs, kb_n, persona_id = _enhanced_messages(text_in, sid, bsess)
        full = []
        last_ev = {}
        try:
            async for ev in ai.stream_ai(msgs):
                last_ev = ev
                if ev.get("type") == "delta":
                    full.append(ev.get("text", ""))
                yield pack(ev)
        except Exception as e:
            log.warning("流式生成异常: %s", e)
            yield pack({"type": "error", "msg": "（生成中断，请重试～）"})
        text_out = "".join(full).strip()
        _record_chat(t0, "stream", str(last_ev.get("backend") or ""),
                     task=(ai.detect_task(msgs) if msgs else "general"),
                     persona=persona_id, kb=kb_n,
                     cached=bool(last_ev.get("cached")),
                     first_ms=int(last_ev.get("first_ms") or 0),
                     ok=(last_ev.get("type") == "done" and bool(text_out)),
                     chars=len(text_out), sid=sid,
                     note=("stream" if last_ev.get("stream") else "fallback"))
        if sid and text_out:
            sessions.append(sid, "user", text_in)
            sessions.append(sid, "assistant", text_out)
        elif text_out and not sid:
            try:
                bsess.remember(text_in, text_out)
            except Exception:
                pass

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform",
                                      "X-Accel-Buffering": "no", "Connection": "keep-alive"})


# ===================== v5.8 新功能：AI 技能中枢接口 =====================
@app.get("/api/skills")
async def api_skills():
    return JSONResponse({"ok": True, **skills.list_skills()})


@app.post("/api/skills/run")
async def api_skill_run(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    sid = str(body.get("skill") or "").strip()
    arg = str(body.get("arg") or body.get("text") or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "msg": "缺少 skill 参数"})
    t0 = time.monotonic()
    r = await skills.run(sid, arg)
    _record_chat(t0, "skill", "⚡ 技能中枢", task="skill", skill=sid,
                 ok=bool(r.get("ok")), chars=len(r.get("text") or ""), note="panel")
    return JSONResponse(r)


# ===================== v5.8 新功能：可管理多轮会话 =====================
@app.get("/api/sessions")
async def api_sessions_list():
    return JSONResponse({"ok": True, "sessions": sessions.list_sessions(),
                         "stats": sessions.stats()})


@app.post("/api/sessions")
async def api_sessions_create(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    s = sessions.create(str(body.get("title") or ""))
    return JSONResponse({"ok": True, "session": s})


@app.get("/api/sessions/{sid}")
async def api_sessions_get(sid: str):
    s = sessions.get(sid)
    if not s:
        return JSONResponse({"ok": False, "msg": "会话不存在"}, status_code=404)
    return JSONResponse({"ok": True, "session": s})


@app.delete("/api/sessions/{sid}")
async def api_sessions_delete(sid: str):
    return JSONResponse({"ok": sessions.delete(sid)})


@app.post("/api/sessions/{sid}/clear")
async def api_sessions_clear(sid: str):
    return JSONResponse({"ok": sessions.clear(sid)})


@app.post("/api/sessions/{sid}/rename")
async def api_sessions_rename(sid: str, req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse({"ok": sessions.rename(sid, str(body.get("title") or ""))})


# ===================== v5.8：AI 能力总览 / 缓存管理 =====================
@app.get("/api/capabilities")
async def api_capabilities():
    return JSONResponse({
        "ok": True, "version": cfg.VERSION,
        "skills": skills.list_skills(),
        "sessions": sessions.stats(),
        "cache": ai.cache_stats(),
        "task_routing": True, "streaming": True,
        "arena_probes": len(ai._ARENA_PROBES),
        "core_model": ai.core_model(),
        "knowledge": knowledge.stats(),
        "personas": personas.list_personas()["count"],
        "analytics": analytics.summary(24)["total"],
        "answer_retry": True, "context_compression": True,
    })


@app.post("/api/cache/clear")
async def api_cache_clear():
    return JSONResponse({"ok": True, "cleared": ai.cache_clear()})


# ===================== v5.9 新功能一：私有知识库（文档问答） =====================
@app.get("/api/knowledge")
async def api_kb_list():
    return JSONResponse(knowledge.list_docs())


@app.post("/api/knowledge")
async def api_kb_add(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse(knowledge.add(str(body.get("title") or ""), str(body.get("text") or "")))


@app.post("/api/knowledge/search")
async def api_kb_search(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    q = str(body.get("query") or body.get("q") or "")
    topk = min(8, max(1, int(body.get("topk") or 3)))
    return JSONResponse({"ok": True, "query": q, "hits": knowledge.search(q, topk),
                         "context": knowledge.build_context(q, topk)["text"]})


@app.post("/api/knowledge/clear")
async def api_kb_clear():
    return JSONResponse({"ok": True, "cleared": knowledge.clear()})


@app.post("/api/knowledge/enabled")
async def api_kb_enabled(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse({"ok": True,
                         "enabled": knowledge.set_enabled(body.get("enabled", True) is not False)})


@app.post("/api/knowledge/{did}/toggle")
async def api_kb_toggle(did: str):
    v = knowledge.toggle_doc(did)
    return JSONResponse({"ok": v is not None, "enabled": v})


@app.delete("/api/knowledge/{did}")
async def api_kb_delete(did: str):
    return JSONResponse({"ok": knowledge.delete(did)})


# ===================== v5.9 新功能二：AI 人设系统 =====================
@app.get("/api/personas")
async def api_personas(req: Request):
    sid = str(req.query_params.get("sid") or "")
    d = personas.list_personas()
    d["current"] = personas.current(sid)
    return JSONResponse(d)


@app.post("/api/personas/select")
async def api_personas_select(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    sid = str(body.get("session_id") or "")
    pid = str(body.get("persona_id") or "default")
    ok = personas.select(sid, pid)
    return JSONResponse({"ok": ok, "current": personas.current(sid)})


@app.post("/api/personas/custom")
async def api_personas_custom(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse(personas.save_custom(
        str(body.get("id") or ""), str(body.get("name") or ""),
        str(body.get("prompt") or ""), str(body.get("icon") or "✨"),
        str(body.get("desc") or "")))


@app.delete("/api/personas/custom/{pid}")
async def api_personas_custom_del(pid: str):
    return JSONResponse({"ok": personas.delete_custom(pid)})


# ===================== v5.9 新功能三：用量与质量看板 =====================
@app.get("/api/analytics")
async def api_analytics(req: Request):
    try:
        hours = int(req.query_params.get("hours") or 24)
    except Exception:
        hours = 24
    return JSONResponse(analytics.summary(hours))


@app.post("/api/analytics/clear")
async def api_analytics_clear():
    return JSONResponse({"ok": analytics.clear()})


# ===================== 多模态（懒加载，缺失则优雅降级） =====================
def _import_multimodal():
    try:
        import multimodal
        return multimodal
    except Exception as e:
        raise RuntimeError(f"多模态模块未启用（需 opencv/tesseract/ffmpeg）：{e}")


@app.post("/api/ocr")
async def api_ocr(file: UploadFile = File(...)):
    data = await file.read()
    try:
        mm = _import_multimodal()
        text = await _to_thread(mm.ocr_image, data)
    except Exception as e:
        return JSONResponse({"text": "", "error": str(e)})
    return JSONResponse({"text": text, "error": False})


@app.post("/api/understand")
async def api_understand(file: UploadFile = File(...), question: str = ""):
    data = await file.read()
    try:
        mm = _import_multimodal()
        result = await _to_thread(mm.understand_image, data, question or None)
    except Exception as e:
        return JSONResponse({"result": "", "error": str(e)})
    return JSONResponse({"result": result, "error": False})


@app.post("/api/video_understand")
async def api_video_understand(file: UploadFile = File(...), question: str = ""):
    data = await file.read()
    vpath = os.path.join(MEDIA, "up_" + str(abs(hash(file.filename or "v"))) + ".mp4")
    with open(vpath, "wb") as f:
        f.write(data)
    try:
        mm = _import_multimodal()
        result = await _to_thread(mm.understand_video, vpath, question or None, 2.0, 12)
    except Exception as e:
        return JSONResponse({"result": "", "error": str(e)})
    finally:
        try:
            os.remove(vpath)
        except Exception:
            pass
    return JSONResponse({"result": result, "error": False})


_STYLE_HINT = {
    "电影感": "cinematic lighting, volumetric light, anamorphic lens, dramatic composition, film grain, 35mm, high contrast, masterpiece",
    "动漫": "anime style, vibrant colors, clean lineart, cel shading, detailed background, studio quality",
    "水墨国风": "Chinese ink wash painting, elegant brush strokes, xuan paper texture, minimalist, poetic, traditional art",
    "赛博朋克": "cyberpunk, neon lights, rain-soaked streets, holographic signs, high tech low life, purple and cyan, dramatic",
    "油画": "oil painting, thick brush strokes, canvas texture, warm tones, classical fine art, museum quality",
    "写实摄影": "photorealistic, DSLR, shallow depth of field, natural light, ultra detailed, 8k, award winning photography",
    "可爱萌系": "kawaii, cute chibi, soft pastel colors, round shapes, adorable expression, children's illustration",
}


def _polish_prompt(prompt, style):
    """风格智能润色：把用户的中文短句扩写成更专业的绘画提示，提升出图质量。"""
    p = prompt.strip()
    hint = _STYLE_HINT.get((style or "").strip(), "")
    if not hint:
        return p
    return f"{p}, {hint}"


@app.post("/api/make_image")
async def api_make_image(req: Request):
    """文生图：优先免费生图 API，失败时用本地艺术海报兜底，保证永远出图。"""
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"image_url": "", "error": "格式不对"})
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"image_url": "", "error": "请先输入画面描述"})
    style = (body.get("style") or "").strip()
    gen_prompt = _polish_prompt(prompt, style)   # 润色后的提示词用于出图
    ratio = body.get("ratio", "9:16")
    size_map = {"9:16": (720, 1280), "1:1": (960, 960), "16:9": (1280, 720)}
    w, h = size_map.get(ratio, (720, 1280))
    try:
        mm = _import_multimodal()
        fname = f"img_{abs(hash(gen_prompt + ratio))}.jpg"
        out = os.path.join(MEDIA, fname)
        if not os.path.exists(out):
            def _gen():
                data = mm._gen_image(gen_prompt, w, h)
                if data:
                    with open(out, "wb") as f:
                        f.write(data)
                    return True
                return False
            ok = await _to_thread(_gen)
            if not ok:
                # 本地兜底：程序化生成一张带标题的艺术卡，按风格换色，永不空手
                from PIL import Image, ImageDraw, ImageFont
                _palette = {
                    "赛博朋克": ((24,12,48),(120,30,150)), "水墨国风": ((30,30,28),(120,120,110)),
                    "动漫": ((40,20,55),(230,120,180)), "电影感": ((12,18,28),(70,90,120)),
                    "油画": ((45,28,15),(180,120,50)), "可爱萌系": ((50,30,45),(240,170,190)),
                }
                c0, c1 = _palette.get(style, ((24,20,38),(74,60,78)))
                im = Image.new("RGB", (w, h))
                d = ImageDraw.Draw(im)
                for y in range(h):
                    t = y / h
                    d.line([(0, y), (w, y)], fill=(int(c0[0]+(c1[0]-c0[0])*t),
                                                 int(c0[1]+(c1[1]-c0[1])*t),
                                                 int(c0[2]+(c1[2]-c0[2])*t)))
                fp = getattr(mm, "CJK_FONT", None)
                font = ImageFont.truetype(fp, 46) if fp and os.path.exists(fp) else ImageFont.load_default()
                d.text((40, h // 2 - 40), prompt[:40], font=font, fill=(245, 215, 165))
                d.text((40, h // 2 + 30), "芝麻锤 · AI 创作 · " + (style or "通用"), font=font, fill=(180, 160, 130))
                im.save(out, quality=88)
        return JSONResponse({"image_url": f"/api/media/{os.path.basename(out)}", "error": False})
    except Exception as e:
        return JSONResponse({"image_url": "", "error": str(e)})


@app.post("/api/make_video")
async def api_make_video(req: Request):
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"video_url": "", "error": "格式不对"})
    script = (body.get("script") or "").strip()
    if not script:
        return JSONResponse({"video_url": "", "error": "请先输入要生成的文字内容"})
    try:
        mm = _import_multimodal()
        # 文件名含随机 nonce，保证每次生成都是新视频、不受缓存影响
        import secrets as _sec
        fname = f"made_{abs(hash(script)) % 100000}_{_sec.token_hex(3)}.webm"
        out = os.path.join(MEDIA, fname)
        # 不传时长，用 make_video 的新默认（每幕 5.5 秒）；允许前端覆盖
        dur = float(body.get("duration", 5.5))
        path = await _to_thread(mm.make_video, script, out, dur, body.get("use_images", True))
    except Exception as e:
        return JSONResponse({"video_url": "", "error": str(e)})
    if not os.path.exists(path):
        return JSONResponse({"video_url": "", "error": "视频生成失败"})
    return JSONResponse({"video_url": f"/api/media/{os.path.basename(path)}", "error": False})


# ===== 异步视频任务：提交立刻返回、前端轮询，绕开公网网关超时 =====
# 状态用文件存储（gunicorn 多 worker 共享文件系统，内存字典会跨进程丢失）
import threading as _threading
import json as _json


def _task_path(task_id):
    return os.path.join(MEDIA, f"task_{task_id}.json")


def _save_task(task_id, info):
    p = _task_path(task_id)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        _json.dump(info, f)
    os.replace(tmp, p)  # 原子写，避免读到半截


def _video_task_worker(task_id, script, out, dur, use_images):
    try:
        mm = _import_multimodal()
        path = mm.make_video(script, out, dur, use_images)
        ok = bool(path and os.path.exists(path) and os.path.getsize(path) > 2000)
        _save_task(task_id, {
            "state": "done" if ok else "error",
            "video_url": f"/api/media/{os.path.basename(path)}" if ok else "",
            "error": "" if ok else "视频生成失败",
        })
    except Exception as e:
        _save_task(task_id, {"state": "error", "video_url": "", "error": str(e)})


@app.post("/api/make_video_task")
async def api_make_video_task(req: Request):
    """提交异步视频生成任务，立刻返回任务号（约 0.01 秒），避免网关超时。"""
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"task_id": "", "error": "格式不对"})
    script = (body.get("script") or "").strip()
    if not script:
        return JSONResponse({"task_id": "", "error": "请先输入要生成的文字内容"})
    import secrets as _sec
    task_id = _sec.token_hex(8)
    fname = f"made_{abs(hash(script)) % 100000}_{_sec.token_hex(3)}.webm"
    out = os.path.join(MEDIA, fname)
    dur = float(body.get("duration", 5.5))
    use_images = body.get("use_images", True)
    _save_task(task_id, {"state": "running", "video_url": "", "error": ""})
    t = _threading.Thread(target=_video_task_worker, args=(task_id, script, out, dur, use_images), daemon=True)
    t.start()
    return JSONResponse({"task_id": task_id, "error": False})


@app.get("/api/video_task/{task_id}")
async def api_video_task_status(task_id: str):
    """查询异步视频任务状态：running / done / error（跨 worker 从文件读）。"""
    p = _task_path(task_id)
    if not os.path.exists(p):
        return JSONResponse({"state": "error", "video_url": "", "error": "任务不存在或已过期"})
    try:
        with open(p, encoding="utf-8") as f:
            return JSONResponse(_json.load(f))
    except Exception:
        return JSONResponse({"state": "running", "video_url": "", "error": ""})


@app.get("/api/media/{name}")
async def serve_media(name: str):
    name = os.path.basename(name)
    p = os.path.join(MEDIA, name)
    if not os.path.exists(p):
        return JSONResponse({"error": "not found"}, status_code=404)
    ctype = "video/webm" if name.endswith(".webm") else "image/jpeg"
    return FileResponse(p, media_type=ctype)


async def _to_thread(fn, *a):
    import asyncio
    return await asyncio.to_thread(fn, *a)


# ===================== 登录 / 控制台（密码保护） =====================

@app.get("/login")
async def login_page(req: Request):
    if _authed(req):
        return _redirect(req, "/admin")
    return FileResponse(os.path.join(STATIC, "login.html"))


@app.post("/login")
async def login_post(req: Request):
    pw = ""
    ct = req.headers.get("content-type", "")
    try:
        if "application/json" in ct:
            d = await req.json()
            pw = (d.get("password") or "")
        else:
            f = await req.form()
            pw = (f.get("password") or "")
    except Exception:
        pw = ""
    if pw == cfg.ADMIN_PASS:
        resp = _redirect(req, "/admin")
        resp.set_cookie(ADMIN_COOKIE, _admin_token(), httponly=True,
                        max_age=60 * 60 * 24 * 30, samesite="lax")
        return resp
    if "application/json" in ct:
        return JSONResponse({"ok": False, "msg": "密码错误"}, status_code=401)
    return _redirect(req, "/login?err=1")


@app.get("/logout")
async def logout(req: Request):
    resp = _redirect(req, "/login")
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


@app.get("/admin")
async def admin_page(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    return FileResponse(os.path.join(STATIC, "admin.html"))


@app.get("/admin/api/status")
async def admin_status(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    return JSONResponse(admin.status())


@app.post("/admin/api/action")
async def admin_action(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    try:
        body = await req.json()
    except Exception:
        body = {}
    act = body.get("action")
    return JSONResponse(admin.action(act))


@app.get("/admin/api/logs")
async def admin_logs(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    return JSONResponse(admin.logs())


@app.get("/admin/api/config")
async def admin_get_config(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    return JSONResponse(admin.get_config())


@app.post("/admin/api/config")
async def admin_set_config(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    try:
        data = await req.json()
    except Exception:
        data = {}
    return JSONResponse(admin.set_config(data))


@app.post("/admin/api/chat")
async def admin_chat(req: Request):
    g = _auth_guard(req)
    if g:
        return g
    return await chat(req)


# ===================== AI 代码小游戏（生成 / 游玩 / 游戏厅） =====================

@app.post("/api/make_game")
async def make_game_api(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"ok": False, "msg": "请描述你想要的小游戏（例如：贪吃蛇 / 2048 / 打地鼠）"})
    force_ai = bool(data.get("force_ai"))
    try:
        g = await codegame.make_game(prompt, user="web", force_ai=force_ai)
        return JSONResponse({"ok": True, **g})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"生成失败：{e}"})


@app.get("/api/games")
async def api_games():
    return JSONResponse({"ok": True, "games": codegame.list_games()})


@app.delete("/api/games/{name}")
async def api_game_delete(name: str):
    """删除单款生成的游戏（修复"游戏无法删除"）。"""
    ok = codegame.delete_game(name)
    return JSONResponse({"ok": ok, "msg": "已删除" if ok else "未找到该游戏"})


@app.post("/api/games/clear")
async def api_games_clear():
    """一键清空游戏库（仅删生成的游戏文件）。"""
    n = codegame.clear_games()
    return JSONResponse({"ok": True, "deleted": n, "msg": f"已清空 {n} 款游戏"})


# ===================== AI 文字冒险（真正用上各 AI 大模型） =====================
_ADV = {}                       # adv_id -> 对话历史（内存态，按会话隔离）
_ADV_SYS = (
    "你是一个中文文字冒险游戏的旁白与主持人(Game Master)。"
    "规则：1) 每次用 2~4 句生动描写推进场景；2) 结尾给出 2~3 个简短的玩家可选行动，"
    "用「选项：A. …… B. …… C. ……」的格式列出；3) 根据玩家选择让剧情连续推进，"
    "风格轻松有趣、带一点奇幻色彩；4) 不要输出与游戏无关的解释。现在开始第一幕。"
)


@app.post("/api/ai_adventure")
async def ai_adventure(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    adv_id = (data.get("adv_id") or "").strip()
    action = (data.get("action") or "").strip()
    if adv_id and adv_id in _ADV:
        history = _ADV[adv_id]
    else:
        adv_id = uuid.uuid4().hex[:10]
        history = [{"role": "system", "content": _ADV_SYS}]
        _ADV[adv_id] = history
    history.append({"role": "user", "content": action or "开始游戏"})
    # 限制上下文长度（保留 system + 最近若干轮），避免越攒越长
    if len(history) > 16:
        history[:] = [history[0]] + history[-15:]
    try:
        text = await asyncio.wait_for(
            ai.call_ai(history, max_tokens=420),
            timeout=float(cfg.CFG.get("reply_timeout", 110)) + 10,
        )
    except Exception as e:
        text = "（AI 暂时开小差了，稍后再试～）"
        log.warning("ai_adventure error: %s", e)
    history.append({"role": "assistant", "content": text})
    # 内存上限保护：超过 240 局清掉最早一批
    if len(_ADV) > 240:
        for k in list(_ADV)[:120]:
            _ADV.pop(k, None)
    return JSONResponse({"ok": True, "adv_id": adv_id, "text": text})


@app.get("/game/{name}")
async def serve_game(name: str):
    html = codegame.get_game_html(name)
    if html is None:
        sc = "?sharecode=" + cfg.SHARE_CODE
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><body style='font-family:sans-serif;padding:40px'>"
            "<h2>游戏不存在或已过期</h2><p><a href='/games" + sc + "'>← 返回游戏厅</a></p></body>",
            status_code=404)
    return HTMLResponse(html)


@app.get("/games")
async def games_gallery(req: Request):
    return FileResponse(os.path.join(STATIC, "games.html"))


# ===================== 存储 / 上传（含人机验证） =====================
@app.get("/api/captcha")
async def api_captcha():
    """签发人机验证算术题 + 签名 token。"""
    return JSONResponse(store.make_captcha())


@app.post("/api/upload")
async def api_upload(req: Request):
    """上传文件：必须先通过人机验证（token + 答案）。"""
    try:
        form = await req.form()
    except Exception:
        return JSONResponse({"ok": False, "msg": "上传格式错误"}, status_code=400)
    token = form.get("token", "")
    answer = form.get("answer", "")
    if not store.verify_captcha(token, answer):
        return JSONResponse({"ok": False, "msg": "人机验证失败，请重试"}, status_code=400)
    up = form.get("file")
    if not up or not getattr(up, "filename", ""):
        return JSONResponse({"ok": False, "msg": "请先选择文件"}, status_code=400)
    try:
        data = await up.read()
    except Exception:
        return JSONResponse({"ok": False, "msg": "读取文件失败"}, status_code=400)
    try:
        item = store.save_file(up.filename, data)
    except ValueError as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)
    return JSONResponse({"ok": True, **item})


@app.get("/api/files")
async def api_files():
    return JSONResponse({"ok": True, "files": store.list_files()})


@app.get("/api/files/{name}")
async def api_file_get(name: str):
    p = store.get_file_path(name)
    if not p:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    meta = store.get_meta(name)
    return FileResponse(
        p,
        media_type=(meta or {}).get("mime"),
        filename=(meta or {}).get("orig", name),
    )


@app.delete("/api/files/{name}")
async def api_file_del(name: str):
    ok = store.delete_file(name)
    return JSONResponse({"ok": ok, "msg": "已删除" if ok else "删除失败"})


# ===================== 静态资源 + 统一门户主页 =====================
@app.get("/")
async def index(req: Request):
    """统一门户：聊天 / 游戏 / 控制台 / 状态 全部整合在这一个网站里。"""
    return FileResponse(os.path.join(STATIC, "portal.html"))


@app.get("/portal")
async def portal_alias(req: Request):
    return FileResponse(os.path.join(STATIC, "portal.html"))


@app.get("/old")
async def old_index(req: Request):
    """旧版多页版主页（保留备用）。"""
    return FileResponse(os.path.join(STATIC, "index.html"))


# ===================== 芝麻锤·世界盒子 AI：应用下载（无后缀路由，避开网关对 .apk 的拦截） =====================
@app.get("/worldbox-ai")
async def worldbox_ai_page(req: Request):
    """中文下载页：一个能装、能设置、能操作、对着真正的《世界盒子》工作的应用。"""
    return FileResponse(os.path.join(STATIC, "worldbox-ai.html"), media_type="text/html; charset=utf-8")


@app.get("/c")
async def create_short(req: Request):
    """创作页超短入口 /c。"""
    return FileResponse(os.path.join(STATIC, "create.html"), media_type="text/html; charset=utf-8")


@app.get("/create")
async def create_page(req: Request):
    """网页版 AI 创作：一句话生成图片 / 文字分镜生成视频，手机适配、免安装。"""
    return FileResponse(os.path.join(STATIC, "create.html"), media_type="text/html; charset=utf-8")


# ============ 芝麻锤 AI 原型站（AI 协作设计稿落地，含后台操作台）============
ZMUI = os.path.join(BASE_DIR, "zhimachui")


@app.get("/z")
@app.get("/z/")
async def zmui_home(req: Request):
    return FileResponse(os.path.join(ZMUI, "index.html"), media_type="text/html; charset=utf-8")


@app.get("/z/{sub:path}")
async def zmui_page(sub: str):
    """原型站页面与静态资源；白名单防目录穿越。"""
    # 新版为平铺结构(style.css / api.js 在根)，旧版为 css/ 与 js/ 子目录，两者都放行以兼容
    # lab.html / worldbox-ai.html 已按协作设计删除，不再放行
    allow = {"index.html", "c.html", "games.html", "admin.html",
             "handoff.html", "交接说明.md",
             "style.css", "api.js", "css/style.css", "js/api.js", "设计说明.md", "docs/设计说明.md"}
    sub = sub.lstrip("/")
    if sub not in allow:
        return JSONResponse({"error": "not found"}, status_code=404)
    p = os.path.join(ZMUI, *sub.split("/"))
    if not os.path.exists(p):
        return JSONResponse({"error": "not found"}, status_code=404)
    ctype = "text/css" if sub.endswith(".css") else ("application/javascript" if sub.endswith(".js")
             else ("text/markdown; charset=utf-8" if sub.endswith(".md") else "text/html; charset=utf-8"))
    return FileResponse(p, media_type=ctype)


@app.get("/wbai")
async def worldbox_ai_apk(req: Request):
    """直出已签名的安卓安装包；URL 无后缀，响应头里给出中文文件名。"""
    p = os.path.join(STATIC, "zhima-worldbox-ai.bin")
    if not os.path.exists(p):
        return JSONResponse({"error": "安装包还没上传"}, status_code=404)
    return FileResponse(
        p,
        media_type="application/vnd.android.package-archive",
        filename="芝麻锤·世界盒子AI.apk",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/wbmod")
async def worldbox_ai_mod(req: Request):
    """PC 正版游戏进程内部模组（NML 官方模组）下载。"""
    p = os.path.join(STATIC, "zhima-worldbox-mod.zip")
    if not os.path.exists(p):
        return JSONResponse({"error": "模组包还没上传"}, status_code=404)
    return FileResponse(
        p,
        media_type="application/zip",
        filename="芝麻锤·世界盒子内置模组.zip",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/wbmods")
async def worldbox_ai_mobile_mods(req: Request):
    """手机端 NML 模组包：与电脑端同一份 mod.json 格式，可放进正版游戏的 mods 目录。"""
    p = os.path.join(STATIC, "zhima-worldbox-mods.zip")
    if not os.path.exists(p):
        return JSONResponse({"error": "手机端模组包还没上传"}, status_code=404)
    return FileResponse(
        p,
        media_type="application/zip",
        filename="芝麻锤·手机端NML模组包.zip",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/wbframe")
async def worldbox_ai_frame(req: Request):
    """网页版框架容器预览：不用装 APK 也能看框架、内置世界与事件盒子。"""
    return FileResponse(os.path.join(STATIC, "framework.html"), media_type="text/html; charset=utf-8")


# v7.0 · AI 实验室（独立模块挂载，主文件仅此一处改动）
from ailab_api import router as _ailab_router
app.include_router(_ailab_router)

# v7.2 · 手机自适应自动建站引擎（进去自动检测手机 → 自动编写服务器代码 → 自动部署到容器）
# 挂载在 StaticFiles 之前，确保 /auto/* 路由优先于静态回退
import sys as _sys
_sys.path.insert(0, os.path.join(BASE_DIR, "autobuild"))
try:
    from autobuild_api import router as _auto_router
    app.include_router(_auto_router)
except Exception as _e:
    import logging as _lg
    _lg.getLogger("zhima").warning("自动建站引擎挂载失败: %s", _e)

app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", "8088"))
    uvicorn.run(app, host="0.0.0.0", port=port)
