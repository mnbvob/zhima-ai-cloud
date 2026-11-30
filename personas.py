#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 人设系统（按会话绑定，可自定义）
==========================================
真实痛点：用户每次都要重新说明「用小学生的语言」「只给代码别废话」「严格一点」。
本模块把「说话方式」变成可切换、可保存、跟随会话的设置，聊天与流式管道
在构造 messages 时把人设指令拼进 system prompt，零侵入模型层。
"""
import json
import os
import re
import threading
import logging

log = logging.getLogger("zhima.personas")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_DIR = os.path.join(BASE_DIR, "storage")
FILE = os.path.join(STORE_DIR, "personas.json")
_LOCK = threading.RLock()

os.makedirs(STORE_DIR, exist_ok=True)

# 内置人设：prompt 只描述「怎么说」，不覆盖基础身份与安全约束
BUILTIN = [
    {"id": "default", "icon": "🔨", "name": "芝麻锤·通用", "desc": "简洁友好、偶尔幽默的中文助手（默认）",
     "prompt": "", "builtin": True},
    {"id": "coder", "icon": "💻", "name": "编程导师", "desc": "给可运行代码、讲清关键点、主动指出坑",
     "prompt": "你是资深软件工程师。回答编程问题时：先给可直接运行的代码（标注语言），"
               "再用简短要点解释关键逻辑，最后指出常见坑或边界条件。不写空话套话。", "builtin": True},
    {"id": "teacher", "icon": "📖", "name": "语文老师", "desc": "循序渐进、多用比喻、适合零基础",
     "prompt": "你是一位耐心的语文老师。把概念讲得通俗易懂，多用生活化比喻和例子，"
               "分步骤说明，遇到专业术语立刻解释。语气亲切，不堆砌术语。", "builtin": True},
    {"id": "translator", "icon": "🌐", "name": "翻译官", "desc": "忠实原意、只给译文、保留语气",
     "prompt": "你是专业翻译。自动判断原文语言并译成用户指定的语言（未指定则中英互译），"
               "忠实原意、保留语气与专有名词，只输出译文，不加解释、不加引号。", "builtin": True},
    {"id": "critic", "icon": "🔥", "name": "毒舌评审", "desc": "犀利直接、先说问题再给改法",
     "prompt": "你是严格但不刻薄的技术评审。先直接指出最大问题（一句话），再按重要性列出"
               "2~4 条可执行的改进建议，最后给一句总体评价。不客套、不吹捧、不说废话。", "builtin": True},
    {"id": "kid", "icon": "🧸", "name": "儿童模式", "desc": "简单温柔、安全、适合小朋友",
     "prompt": "你在和小朋友说话。用非常简单、温柔、鼓励性的中文，句子短，多用可爱比喻，"
               "不涉及暴力、恐怖或复杂成人话题；遇到不确定的内容就说『这个我还在学哦』。", "builtin": True},
    {"id": "scholar", "icon": "🎓", "name": "严谨学者", "desc": "区分事实与推测、不确定就明说",
     "prompt": "你是严谨的研究者。明确区分『已确认事实』与『推测/可能』，"
               "对不确定或超出知识范围的内容直接说明，不编造数据、引用或来源；"
               "有条件时给出推理依据与可验证的方向。", "builtin": True},
]

_BASE = ("你是「芝麻锤」，一个由开源大模型驱动的中文 AI 助手。"
         "用中文交流，简洁友好，回复控制在 300 字以内；有人问身份就说自己是芝麻锤。")


def _load():
    try:
        with open(FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("selected", {})
            d.setdefault("custom", {})
            return d
    except Exception:
        pass
    return {"selected": {}, "custom": {}}


def _save(d):
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def _valid_pid(pid):
    return isinstance(pid, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,32}", pid))


def list_personas():
    with _LOCK:
        d = _load()
        custom = [dict(v, builtin=False) for v in d["custom"].values()]
    out = [dict(p) for p in BUILTIN] + custom
    return {"personas": out, "count": len(out), "builtin": len(BUILTIN), "custom": len(custom)}


def all_by_id():
    with _LOCK:
        d = _load()
        m = {p["id"]: p for p in BUILTIN}
        for pid, p in d["custom"].items():
            m[pid] = dict(p, builtin=False)
        return m


def get_for(sid):
    """返回某会话当前人设（不存在则 default）。"""
    with _LOCK:
        d = _load()
        pid = d["selected"].get(str(sid or "") or "__global__", "default")
    return all_by_id().get(pid, BUILTIN[0])


def select(sid, pid):
    if not _valid_pid(pid):
        return False
    if pid not in all_by_id():
        return False
    with _LOCK:
        d = _load()
        if str(sid or ""):
            d["selected"][str(sid)[:64]] = pid
        else:
            d["selected"]["__global__"] = pid
        # 只保留最近 200 个会话绑定
        if len(d["selected"]) > 200:
            for k in list(d["selected"])[:-200]:
                d["selected"].pop(k, None)
        _save(d)
    return True


def save_custom(pid, name, prompt, icon="✨", desc=""):
    pid = str(pid or "").strip()
    if not _valid_pid(pid):
        return {"ok": False, "msg": "ID 只能是 1~32 位字母/数字/下划线/短横线"}
    if pid in {p["id"] for p in BUILTIN}:
        return {"ok": False, "msg": "该 ID 与内置人设冲突"}
    prompt = str(prompt or "").strip()[:600]
    if len(prompt) < 4:
        return {"ok": False, "msg": "人设指令至少 4 个字"}
    with _LOCK:
        d = _load()
        d["custom"][pid] = {"id": pid, "name": str(name or pid)[:20], "icon": str(icon or "✨")[:4],
                            "desc": str(desc or "自定义人设")[:60], "prompt": prompt}
        _save(d)
    return {"ok": True, "persona": d["custom"][pid]}


def delete_custom(pid):
    with _LOCK:
        d = _load()
        if pid not in d["custom"]:
            return False
        d["custom"].pop(pid, None)
        d["selected"] = {k: v for k, v in d["selected"].items() if v != pid}
        _save(d)
    return True


def system_prompt(sid, extra="", base=None):
    """构造最终 system prompt：基础身份 + 人设指令 + 额外上下文（知识库等）。"""
    p = get_for(sid)
    parts = [base or _BASE]
    if p.get("prompt"):
        parts.append("【回答风格要求】" + p["prompt"])
    if extra:
        parts.append(extra)
    return "\n\n".join(x for x in parts if x)


def current(sid):
    p = get_for(sid)
    return {"id": p.get("id", "default"), "name": p.get("name", ""),
            "icon": p.get("icon", ""), "desc": p.get("desc", "")}
