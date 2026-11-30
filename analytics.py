#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 用量与质量看板（请求级持久化埋点）
==========================================
旧 metrics.py 只有进程内累计计数，重启即丢、看不到趋势，也无法回答
「最近是不是被限流了」「哪个模型用得最多」「缓存到底省了多少次」这类真实问题。

本模块按请求逐条记录到 JSONL（追加写，崩溃不丢已落盘数据），并提供
24 小时汇总：请求量趋势、成功率、延迟分位、首字延迟、缓存命中率、
知识库命中、后端/技能/任务/人设分布。零外部依赖。
"""
import json
import os
import threading
import time
import logging
from collections import defaultdict

log = logging.getLogger("zhima.analytics")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_DIR = os.path.join(BASE_DIR, "storage")
FILE = os.path.join(STORE_DIR, "analytics.jsonl")

MAX_LINES = 3000          # 最多保留条数
MAX_BYTES = 1_500_000     # 文件超过 ~1.5MB 时压缩
_LOCK = threading.RLock()

os.makedirs(STORE_DIR, exist_ok=True)


def record(kind="chat", backend="", task="", skill="", persona="", cached=False,
           kb_hits=0, latency_ms=0, first_ms=0, ok=True, chars=0, sid="", note=""):
    """记录一次请求。绝不抛异常、绝不阻塞主流程过久。"""
    row = {
        "t": int(time.time()),
        "kind": str(kind or "chat")[:16],
        "backend": str(backend or "")[:48],
        "task": str(task or "")[:24],
        "skill": str(skill or "")[:24],
        "persona": str(persona or "")[:24],
        "cached": bool(cached),
        "kb": int(kb_hits or 0),
        "lat": int(latency_ms or 0),
        "first": int(first_ms or 0),
        "ok": bool(ok),
        "chars": int(chars or 0),
        "sid": str(sid or "")[:32],
        "note": str(note or "")[:60],
    }
    try:
        with _LOCK:
            with open(FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            _maybe_compact()
    except Exception as e:
        log.warning("埋点写入失败（已忽略）: %s", e)
    return row


def _maybe_compact():
    try:
        if not os.path.exists(FILE) or os.path.getsize(FILE) <= MAX_BYTES:
            return
        with open(FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()[-MAX_LINES:]
        tmp = FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.replace(tmp, FILE)
    except Exception as e:
        log.warning("埋点压缩失败（已忽略）: %s", e)


def _load(hours=24):
    cutoff = int(time.time()) - int(hours) * 3600
    rows = []
    try:
        with _LOCK:
            if os.path.exists(FILE):
                with open(FILE, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            r = json.loads(line)
                        except Exception:
                            continue
                        if r.get("t", 0) >= cutoff:
                            rows.append(r)
    except Exception as e:
        log.warning("埋点读取失败: %s", e)
    return rows[-MAX_LINES:]


def _pct(vals, p):
    if not vals:
        return 0
    s = sorted(vals)
    return int(s[min(len(s) - 1, int(len(s) * p))])


def summary(hours=24):
    """返回看板汇总数据（全部为可 JSON 序列化的数字/字符串）。"""
    hours = max(1, min(int(hours or 24), 168))
    rows = _load(hours)
    total = len(rows)
    oks = [r for r in rows if r.get("ok")]
    lats = [r.get("lat", 0) for r in rows if r.get("lat", 0) > 0]
    firsts = [r.get("first", 0) for r in rows if r.get("first", 0) > 0]

    # 按小时分桶（最近 24 个小时，含当前）
    now = int(time.time())
    buckets = []
    for i in range(min(hours, 24) - 1, -1, -1):
        start = now - i * 3600
        buckets.append({"start": start, "label": time.strftime("%H:00", time.localtime(start)),
                        "count": 0, "ok": 0})
    idx = {b["start"] // 3600: b for b in buckets}
    for r in rows:
        b = idx.get(r.get("t", 0) // 3600)
        if b:
            b["count"] += 1
            if r.get("ok"):
                b["ok"] += 1

    def top(field, n=8):
        c = defaultdict(int)
        for r in rows:
            v = (r.get(field) or "").strip()
            if v:
                c[v] += 1
        out = [{"name": k, "count": v} for k, v in c.items()]
        out.sort(key=lambda x: -x["count"])
        return out[:n]

    return {
        "ok": True,
        "range_hours": hours,
        "tracked": total,
        "total": total,
        "success": len(oks),
        "ok_rate": round(len(oks) * 100.0 / total, 1) if total else 100.0,
        "avg_latency": int(sum(lats) / len(lats)) if lats else 0,
        "p50_latency": _pct(lats, 0.5),
        "p90_latency": _pct(lats, 0.9),
        "avg_first_ms": int(sum(firsts) / len(firsts)) if firsts else 0,
        "cache_hits": sum(1 for r in rows if r.get("cached")),
        "cache_rate": round(sum(1 for r in rows if r.get("cached")) * 100.0 / total, 1) if total else 0.0,
        "kb_hits": sum(1 for r in rows if r.get("kb", 0) > 0),
        "skill_hits": sum(1 for r in rows if r.get("skill")),
        "chars": sum(r.get("chars", 0) for r in rows),
        "by_hour": buckets,
        "by_backend": top("backend"),
        "by_skill": top("skill"),
        "by_task": top("task"),
        "by_persona": top("persona"),
        "recent": list(reversed(rows[-12:])),
    }


def clear():
    try:
        with _LOCK:
            with open(FILE, "w", encoding="utf-8") as f:
                f.write("")
        return True
    except Exception as e:
        log.warning("埋点清空失败: %s", e)
        return False


def stats():
    try:
        with _LOCK:
            size = os.path.getsize(FILE) if os.path.exists(FILE) else 0
        return {"file": FILE, "bytes": size, "max_lines": MAX_LINES}
    except Exception:
        return {"file": FILE, "bytes": 0, "max_lines": MAX_LINES}
