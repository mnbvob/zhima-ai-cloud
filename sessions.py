#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 多轮会话记忆（可管理 · 持久化）
========================================
修复旧缺陷：前端把 history 传给 /api/chat，后端却只取最后一句 text，多轮上下文从未真正生效；
且 bot._WEB_SESSION 是全局单例，所有访客共用一份记忆，串话、重启即丢。

本模块提供：按 session_id 隔离的多会话、落盘持久化、新建/切换/清空/删除、
标题自动摘要、构建带 system prompt 的完整 messages。
"""
import json
import os
import re
import threading
import time
import uuid
import logging

log = logging.getLogger("zhima.sessions")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_DIR = os.path.join(BASE_DIR, "storage")
SESSIONS_FILE = os.path.join(STORE_DIR, "sessions.json")

MAX_SESSIONS = 60                 # 最多保留会话数
MAX_MESSAGES = 40                # 每个会话最多消息条数
DEFAULT_CONTEXT_TURNS = 6        # 默认注入模型的上下文轮数（每轮 user+assistant）
_LOCK = threading.RLock()

os.makedirs(STORE_DIR, exist_ok=True)


def _load():
    try:
        with open(SESSIONS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    tmp = SESSIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SESSIONS_FILE)


def _title_from(text):
    t = re.sub(r"\s+", " ", (text or "").strip())
    t = re.sub(r"^[/@]\S+\s*", "", t)
    return (t[:18] + "…") if len(t) > 19 else (t or "新对话")


def _valid_sid(sid):
    return isinstance(sid, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid))


def list_sessions():
    """返回会话摘要列表（按最近更新倒序），不含消息正文。"""
    with _LOCK:
        d = _load()
        out = []
        for sid, s in d.items():
            msgs = s.get("messages") or []
            out.append({
                "id": sid,
                "title": s.get("title") or "新对话",
                "created": s.get("created", 0),
                "updated": s.get("updated", 0),
                "count": len(msgs),
                "preview": (msgs[-1].get("content", "")[:40] if msgs else ""),
                "pinned": bool(s.get("pinned")),
            })
        out.sort(key=lambda x: -x["updated"])
        return out


def create(title=""):
    with _LOCK:
        d = _load()
        # 超限时清理最旧的非置顶会话
        if len(d) >= MAX_SESSIONS:
            old = sorted((s.get("updated", 0), k) for k, s in d.items() if not s.get("pinned"))
            for _, k in old[:len(d) - MAX_SESSIONS + 1]:
                d.pop(k, None)
        sid = uuid.uuid4().hex[:16]
        now = int(time.time())
        d[sid] = {"title": (title or "新对话")[:40], "created": now, "updated": now,
                  "messages": [], "pinned": False}
        _save(d)
        return {"id": sid, "title": d[sid]["title"], "created": now, "updated": now, "count": 0}


def get(sid):
    if not _valid_sid(sid):
        return None
    with _LOCK:
        return _load().get(sid)


def ensure(sid):
    """取会话，不存在则创建；返回 (sid, session)。"""
    if _valid_sid(sid):
        with _LOCK:
            d = _load()
            if sid in d:
                return sid, d[sid]
    s = create()
    return s["id"], {"title": s["title"], "created": s["created"],
                     "updated": s["updated"], "messages": [], "pinned": False}


def append(sid, role, content):
    """追加一条消息；自动写标题、更新时间、裁剪长度。"""
    if not _valid_sid(sid) or role not in ("user", "assistant", "system"):
        return False
    with _LOCK:
        d = _load()
        s = d.get(sid)
        if s is None:
            s = {"title": "新对话", "created": int(time.time()), "updated": 0,
                 "messages": [], "pinned": False}
            d[sid] = s
        msgs = s.setdefault("messages", [])
        msgs.append({"role": role, "content": str(content or "")[:8000], "ts": int(time.time())})
        if len(msgs) > MAX_MESSAGES:
            del msgs[:len(msgs) - MAX_MESSAGES]
        if role == "user" and (s.get("title") in ("", "新对话") or not s.get("title")):
            s["title"] = _title_from(content)
        s["updated"] = int(time.time())
        _save(d)
        return True


DEFAULT_CHAR_BUDGET = 6000


def build_messages(sid, system_prompt, user_text, turns=None, char_budget=None):
    """构建可直接喂给大模型的完整 messages（含 system + 历史 + 当前用户输入）。

    v5.9：新增「上下文压缩」——历史总字符超预算时，保留最近若干轮原文，
    较早轮次压成一行要点摘要注入，避免长会话撑爆 token、拖慢首字与浪费免费额度。
    """
    turns = int(turns or DEFAULT_CONTEXT_TURNS)
    budget = int(char_budget or DEFAULT_CHAR_BUDGET)
    out = [{"role": "system", "content": system_prompt or "你是一个友好的中文 AI 助手。"}]
    s = get(sid)
    if s:
        hist = [m for m in (s.get("messages") or [])[-(turns * 2):]
                if m.get("role") in ("user", "assistant") and m.get("content")]
        total = sum(len(m["content"]) for m in hist)
        if total > budget:
            keep, used = [], 0
            for m in reversed(hist):
                c = m["content"]
                if used + len(c) > budget * 0.7 and keep:
                    break
                keep.append(m)
                used += len(c)
            keep.reverse()
            dropped = hist[:len(hist) - len(keep)]
            if dropped:
                brief = "；".join(
                    ("用户" if m["role"] == "user" else "助手") + "：" +
                    re.sub(r"\s+", " ", m["content"])[:36]
                    for m in dropped[-6:])
                out.append({"role": "system", "content": f"【较早对话要点（已压缩）】{brief}"})
            hist = keep
        for m in hist:
            out.append({"role": m["role"], "content": m["content"][:4000]})
    out.append({"role": "user", "content": user_text})
    return out


def clear(sid):
    """清空消息但保留会话（标题重置）。"""
    if not _valid_sid(sid):
        return False
    with _LOCK:
        d = _load()
        if sid not in d:
            return False
        d[sid]["messages"] = []
        d[sid]["title"] = "新对话"
        d[sid]["updated"] = int(time.time())
        _save(d)
        return True


def rename(sid, title):
    if not _valid_sid(sid):
        return False
    with _LOCK:
        d = _load()
        if sid not in d:
            return False
        d[sid]["title"] = str(title or "新对话")[:40]
        d[sid]["updated"] = int(time.time())
        _save(d)
        return True


def delete(sid):
    if not _valid_sid(sid):
        return False
    with _LOCK:
        d = _load()
        if sid not in d:
            return False
        d.pop(sid, None)
        _save(d)
        return True


def stats():
    with _LOCK:
        d = _load()
        return {"sessions": len(d), "messages": sum(len(v.get("messages") or []) for v in d.values())}
