#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 运行指标与事件采集（供「在线状态查询系统」使用）
====================================================
集中记录：机器人上下线/重连事件、消息量、AI 后端调用情况。
所有状态均可在 /status 接口与 /status.html 看板实时查看。
"""
import time

from config import START_TIME

_stats = {
    "start_time": START_TIME,
    "msg_total": 0,
    "msg_ai": 0,
    "msg_cmd": 0,
    "msg_game": 0,
    "events": [],                 # 机器人上下线/重连事件（最新在前，最多 60 条）
    "last_bot_connect": None,
    "last_bot_disconnect": None,
    "last_ai_used": None,         # {"backend": str, "t": int}
    "ai_calls": 0,
    "ai_fails": 0,
    "restart_count": 0,
}


def record_msg(kind="total"):
    _stats["msg_total"] += 1
    if kind == "ai":
        _stats["msg_ai"] += 1
    elif kind == "cmd":
        _stats["msg_cmd"] += 1
    elif kind == "game":
        _stats["msg_game"] += 1


def record_bot_event(etype: str, note: str = ""):
    t = int(time.time())
    _stats["events"].insert(0, {"t": t, "type": etype, "note": str(note)[:120]})
    if len(_stats["events"]) > 60:
        _stats["events"] = _stats["events"][:60]
    if etype in ("ready", "resumed", "connect"):
        _stats["last_bot_connect"] = t
    elif etype in ("disconnect", "reconnect", "fatal"):
        _stats["last_bot_disconnect"] = t


def record_ai(backend: str, ok: bool):
    _stats["ai_calls"] += 1
    if ok:
        _stats["last_ai_used"] = {"backend": backend, "t": int(time.time())}
    else:
        _stats["ai_fails"] += 1


def record_restart():
    _stats["restart_count"] += 1


def get_stats():
    return _stats
