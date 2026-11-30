#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 私有知识库（轻量检索增强 / RAG-lite）
=============================================
真实痛点：免费公共模型读不到用户自己的资料（产品手册、笔记、规章、文章），
问「我文档里怎么写的」只能瞎编。

本模块让用户粘贴/上传文本 → 自动切片建索引 → 提问时用 2-gram + IDF
检索出最相关片段，注入 system prompt 并标注来源。纯标准库、零外部依赖、
无需向量数据库、无需 API Key，重启不丢（落盘 JSON）。
"""
import json
import math
import os
import re
import threading
import time
import uuid
import logging
from collections import Counter

log = logging.getLogger("zhima.knowledge")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_DIR = os.path.join(BASE_DIR, "storage")
FILE = os.path.join(STORE_DIR, "knowledge.json")
_LOCK = threading.RLock()

MAX_DOCS = 20               # 最多文档数
MAX_TOTAL_CHARS = 200_000   # 全库总字符上限
MAX_DOC_CHARS = 60_000      # 单篇上限
CHUNK_SIZE = 320            # 每片字符数
CHUNK_OVERLAP = 60          # 片间重叠
MAX_CHUNKS_PER_DOC = 200
MAX_CONTEXT_CHARS = 1400    # 注入 prompt 的最大字符数

os.makedirs(STORE_DIR, exist_ok=True)

_STOP = {"什么", "怎么", "怎样", "如何", "为什", "是否", "可以", "一下", "帮我", "请帮",
         "我们", "这个", "那个", "知道", "告诉", "里面", "关于", "的时", "有没", "能否",
         "一些", "哪些", "请问", "我想", "需要", "说说", "介绍", "看看"}


def _load():
    try:
        with open(FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("enabled", True)
            d.setdefault("docs", {})
            return d
    except Exception:
        pass
    return {"enabled": True, "docs": {}}


def _save(d):
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def _tokens(s):
    """中文 2-gram + 英文/数字词，全部小写。"""
    s = (s or "").lower()
    toks = re.findall(r"[a-z0-9_]{2,}", s)
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", s):
        toks.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return [t for t in toks if t not in _STOP]


def _split_chunks(text):
    """按段落合并切片，片间保留重叠，尽量不切断句子。"""
    text = re.sub(r"\r\n?", "\n", (text or "").strip())
    paras = [p.strip() for p in re.split(r"\n{1,}", text) if p.strip()]
    chunks, buf = [], ""
    for p in paras:
        # 超长段落再按句号切
        units = re.split(r"(?<=[。！？；.!?;])", p) if len(p) > CHUNK_SIZE else [p]
        for u in units:
            u = u.strip()
            if not u:
                continue
            if len(buf) + len(u) + 1 >= CHUNK_SIZE and buf:
                chunks.append(buf.strip())
                buf = (buf[-CHUNK_OVERLAP:] + " " + u) if CHUNK_OVERLAP else u
            else:
                buf = (buf + "\n" + u) if buf else u
            if len(chunks) >= MAX_CHUNKS_PER_DOC:
                break
        if len(chunks) >= MAX_CHUNKS_PER_DOC:
            break
    if buf.strip() and len(chunks) < MAX_CHUNKS_PER_DOC:
        chunks.append(buf.strip())
    return [{"i": i, "text": c} for i, c in enumerate(chunks) if c]


def _valid_did(did):
    return isinstance(did, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}", did))


def add(title, text):
    """新增一篇资料，返回摘要。"""
    text = (text or "").strip()
    title = (title or "").strip()[:60] or "未命名资料"
    if len(text) < 10:
        return {"ok": False, "msg": "内容太短了（至少 10 个字）"}
    if len(text) > MAX_DOC_CHARS:
        return {"ok": False, "msg": f"单篇最多 {MAX_DOC_CHARS} 字，请分批添加"}
    chunks = _split_chunks(text)
    if not chunks:
        return {"ok": False, "msg": "没解析出有效内容"}
    with _LOCK:
        d = _load()
        total = sum(x.get("chars", 0) for x in d["docs"].values())
        if len(d["docs"]) >= MAX_DOCS:
            return {"ok": False, "msg": f"最多 {MAX_DOCS} 篇资料，请先删掉一些"}
        if total + len(text) > MAX_TOTAL_CHARS:
            return {"ok": False, "msg": "知识库总容量已满，请先删掉一些资料"}
        did = "d_" + uuid.uuid4().hex[:12]
        d["docs"][did] = {"id": did, "title": title, "created": int(time.time()),
                          "chars": len(text), "chunks": chunks, "enabled": True}
        _save(d)
    return {"ok": True, "doc": _brief(d["docs"][did])}


def _brief(doc):
    return {"id": doc["id"], "title": doc["title"], "created": doc["created"],
            "chars": doc["chars"], "chunks": len(doc["chunks"]),
            "enabled": bool(doc.get("enabled", True))}


def list_docs():
    with _LOCK:
        d = _load()
        docs = [_brief(x) for x in d["docs"].values()]
        enabled = bool(d.get("enabled", True))
    docs.sort(key=lambda x: -x["created"])
    return {"ok": True, "enabled": enabled, "docs": docs, "count": len(docs),
            "total_chars": sum(x["chars"] for x in docs),
            "limits": {"max_docs": MAX_DOCS, "max_total_chars": MAX_TOTAL_CHARS,
                       "max_doc_chars": MAX_DOC_CHARS}}


def delete(did):
    if not _valid_did(did):
        return False
    with _LOCK:
        d = _load()
        if did not in d["docs"]:
            return False
        d["docs"].pop(did, None)
        _save(d)
    return True


def toggle_doc(did):
    if not _valid_did(did):
        return None
    with _LOCK:
        d = _load()
        doc = d["docs"].get(did)
        if not doc:
            return None
        doc["enabled"] = not bool(doc.get("enabled", True))
        _save(d)
        return bool(doc["enabled"])


def set_enabled(flag):
    with _LOCK:
        d = _load()
        d["enabled"] = bool(flag)
        _save(d)
        return bool(flag)


def clear():
    with _LOCK:
        d = _load()
        n = len(d["docs"])
        d["docs"] = {}
        _save(d)
        return n


def _all_chunks():
    with _LOCK:
        d = _load()
        if not d.get("enabled", True):
            return []
        out = []
        for doc in d["docs"].values():
            if not doc.get("enabled", True):
                continue
            for c in doc.get("chunks") or []:
                out.append({"doc": doc["title"], "did": doc["id"],
                            "i": c.get("i", 0), "text": c.get("text", "")})
        return out


def search(query, topk=3):
    """返回最相关片段（带相关性得分）。库为空或未命中返回空列表。"""
    q = (query or "").strip()
    if not q:
        return []
    qtoks = set(_tokens(q))
    if not qtoks:
        return []
    chunks = _all_chunks()
    if not chunks:
        return []
    # 文档频率 → IDF（高频词权重低）
    df = Counter()
    sets = []
    for c in chunks:
        s = set(_tokens(c["text"]))
        sets.append(s)
        df.update(s)
    n = len(chunks)
    idf = {t: math.log(1.0 + n / (1.0 + df.get(t, 0))) for t in qtoks}
    scored = []
    for c, s in zip(chunks, sets):
        hit = qtoks & s
        if not hit:
            continue
        score = sum(idf.get(t, 0.0) for t in hit) / math.sqrt(len(qtoks) + 1)
        score *= (0.5 + 0.5 * len(hit) / len(qtoks))   # 覆盖率权重
        if score > 0.12:
            scored.append((score, c, len(hit)))
    scored.sort(key=lambda x: -x[0])
    return [{"score": round(sc, 3), "title": c["doc"], "did": c["did"],
             "chunk": c["i"], "matched": m, "text": c["text"]}
            for sc, c, m in scored[:max(1, int(topk))]]


def build_context(query, topk=3):
    """构造注入 system prompt 的资料上下文；未命中返回空串。"""
    hits = search(query, topk=topk)
    if not hits:
        return {"text": "", "hits": [], "count": 0}
    lines = ["【用户私有资料 · 回答时优先依据以下内容，并在结尾标注引用了哪篇资料】"]
    used = 0
    for h in hits:
        piece = h["text"]
        room = MAX_CONTEXT_CHARS - used - 80
        if room < 80:
            break
        if len(piece) > room:
            piece = piece[:room] + "…"
        lines.append(f"[{len(lines)}] 《{h['title']}》第{h['chunk'] + 1}段：{piece}")
        used += len(piece)
    if len(lines) == 1:
        return {"text": "", "hits": [], "count": 0}
    return {"text": "\n".join(lines), "hits": hits, "count": len(hits)}


def stats():
    d = list_docs()
    return {"enabled": d["enabled"], "docs": d["count"], "chunks": sum(x["chunks"] for x in d["docs"]),
            "chars": d["total_chars"]}
