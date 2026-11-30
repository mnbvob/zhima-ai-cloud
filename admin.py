#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 应用模式后台（最强控制台逻辑）
=====================================
- 控制台带访问密码保护（默认 1026，改密见 config.ADMIN_PASS）
- 实时状态：QQ 机器人（在线/连接/最后错误/重连次数）、AI 引擎、后端运行时长、版本
- 一键操作：启动/重启/停止机器人、重启 AI、清理会话、切换连接模式、开关自动托管
- 凭证热更新：控制台直接填 app_id/app_secret，即时写回 config.json 并生效
- 自动托管（自愈）：查看状态时若开启自动托管且机器人未运行，会自动拉起
"""
import os
import time
import logging

from config import CFG, VERSION, START_TIME, BASE_DIR
from bot import BOT
import ai
from ai import llm_ready, _boot_local_llm, ai_health_report
import metrics
import codegame

log = logging.getLogger("zhima.admin")
LOG_PATH = os.path.join(BASE_DIR, "logs", "bot.log")




# ===================== 进程探测 =====================
def bot_running():
    return BOT.running


def llm_online():
    return llm_ready()


# ===================== 状态（含自动托管自愈） =====================
def status() -> dict:
    # 自愈：开自动托管且机器人未运行 → 自动拉起
    if CFG.get("auto_manage", True) and not BOT.running:
        try:
            import asyncio
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.ensure_future(BOT.start())
        except Exception:
            pass
    up = int(time.time() - START_TIME)
    h, m = divmod(up, 3600)
    mm, s = divmod(m, 60)
    return {
        "version": VERSION,
        "bot_running": BOT.running,
        "bot_connected": BOT.connected,
        "bot_mode": BOT.mode,
        "bot_auto": BOT.auto,
        "bot_last_error": BOT.last_error or "",
        "bot_reconnects": BOT.reconnects,
        "llm": "online" if llm_online() else "offline(sleeping)",
        "server_uptime": f"{h}小时{mm}分{s}秒",
        "server_uptime_sec": up,
        "sessions": len(__import__("bot").SESSIONS),
        "app_id_masked": (CFG.get("app_id", "")[:4] + "****" if CFG.get("app_id") else ""),
        "admin_open": bool(CFG.get("admin_open", True)),
        "games": len(codegame.list_games()),
        # 开放多模型：当前最强核心 + 全量模型排名（竞技场评估）
        "core_model": ai.core_model(),
        "model_ranking": ai.model_ranking(),
        # AI 后端链健康（含各后端 ok/熔断冷却状态），供控制台展示冗余情况
        "ai_backends": ai_health_report(),
        # v5.8 新能力概览（技能中枢 / 会话 / 缓存 / 竞技场多题评测）
        "capabilities": {
            "skills": len(__import__("skills").list_skills()["skills"]),
            "sessions": __import__("sessions").stats()["sessions"],
            "cache": ai.cache_stats(),
            "arena_probes": len(ai._ARENA_PROBES),
            "task_routing": True,
            "streaming": True,
        },
        "ts": int(time.time()),
    }


# ===================== 动作 =====================
def action(act: str) -> dict:
    if act == "start":
        import asyncio
        ok = _run_coro(BOT.start())
        return {"ok": True, "action": act, "started": ok}
    if act == "restart_bot":
        BOT.restart()
        metrics.record_restart()
        return {"ok": True, "action": act}
    if act == "stop_bot":
        BOT.stop()
        return {"ok": True, "action": act}
    if act == "restart_llm":
        # 杀掉本地 llama-server 并立即重新拉起（看门狗兜底）
        import subprocess
        subprocess.run("pkill -f [l]lama-server 2>/dev/null", shell=True)
        _boot_local_llm()
        metrics.record_restart()
        return {"ok": True, "action": act, "restarting": True}
    if act == "clear_sessions":
        import bot as _bot
        _bot.SESSIONS.clear()
        return {"ok": True, "action": act, "cleared": True}
    if act == "set_auto":
        CFG["auto_manage"] = True
        BOT.auto = True
        if not BOT.running:
            _run_coro(BOT.start())
        return {"ok": True, "action": act, "auto": True}
    if act == "unset_auto":
        CFG["auto_manage"] = False
        BOT.auto = False
        return {"ok": True, "action": act, "auto": False}
    if act in ("set_mode_ws", "set_mode_webhook"):
        mode = "websocket" if act == "set_mode_ws" else "webhook"
        BOT.set_mode(mode)
        CFG["connection_mode"] = mode
        BOT.restart()
        return {"ok": True, "action": act, "mode": mode}
    return {"ok": False, "error": "unknown action"}


def _run_coro(coro):
    try:
        import asyncio
        loop = asyncio.get_event_loop()
        if loop.is_running():
            fut = asyncio.ensure_future(coro)
            return True
        return False
    except Exception:
        return False


# ===================== 配置（凭证/人设热更新） =====================
def get_config() -> dict:
    return {
        "app_id": CFG.get("app_id", ""),
        "app_secret": CFG.get("app_secret", ""),
        "connection_mode": CFG.get("connection_mode", "websocket"),
        "admin_openid": CFG.get("admin_openid", ""),
        "system_prompt": CFG.get("system_prompt", ""),
        "api_base": CFG.get("api_base", "https://api.sgroup.qq.com"),
        "auto_manage": bool(CFG.get("auto_manage", True)),
    }


def set_config(data: dict) -> dict:
    from config import set_credentials, save_config
    if "app_id" in data or "app_secret" in data:
        set_credentials(data.get("app_id", CFG.get("app_id", "")),
                        data.get("app_secret", CFG.get("app_secret", "")))
    for k in ("connection_mode", "admin_openid", "system_prompt", "api_base", "auto_manage"):
        if k in data:
            CFG[k] = data[k]
    ok = save_config()
    # 凭证/模式变化 → 重启机器人使其生效（失败不影响已保存的配置）
    restarted = False
    if ("app_id" in data or "app_secret" in data or "connection_mode" in data) and getattr(BOT, "running", False):
        try:
            BOT.restart()
            restarted = True
        except Exception as e:
            log.warning("重启机器人失败（配置已保存）: %s", e)
    return {"ok": bool(ok), "restarted": restarted, **get_config()}


# ===================== 日志 =====================
def tail_log(path, n=50):
    if not os.path.exists(path):
        return "(暂无日志)"
    try:
        with open(path, "r", errors="ignore") as f:
            lines = f.readlines()[-n:]
        return "".join(lines)
    except Exception as e:
        return f"(读日志失败: {e})"


def logs() -> dict:
    return {
        "bot": tail_log(LOG_PATH),
        "server": tail_log(os.path.join(BASE_DIR, "logs", "server.log")),
    }


# ===================== 公开状态（在线查询系统用） =====================
def public_status() -> dict:
    """聚合给「在线状态查询系统」使用的完整状态（无需登录）。"""
    s = status()
    s["ai_backends"] = ai_health_report()
    st = metrics.get_stats()
    s["metrics"] = {
        "msg_total": st["msg_total"],
        "ai_calls": st["ai_calls"],
        "ai_fails": st["ai_fails"],
        "restart_count": st["restart_count"],
        "last_ai_used": st["last_ai_used"],
        "last_bot_connect": st["last_bot_connect"],
        "last_bot_disconnect": st["last_bot_disconnect"],
        "events": st["events"][:12],
    }
    s["server_time"] = int(time.time())
    return s
