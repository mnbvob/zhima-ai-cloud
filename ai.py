#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 大模型调度（多后端自动切换 + 健康检查 + 熔断降级 + 本地引擎看门狗）
================================================================================
后端链（按 config.ai_backends 顺序，前一个失败自动切下一个）：
  1. 本地 Qwen2.5-7B（llama.cpp OpenAI 兼容，端口 8080）—— 离线备份，中文/代码更强
  2. Pollinations（免 Key 在线兜底，GPT-OSS 20B）
  3. 硅基流动 / DeepSeek / OpenRouter（填 Key 后启用，跑开源大模型，额外冗余）
特性：
  - 每个后端独立健康状态 + 熔断冷却（连续失败自动冷却，避免无效重试拖慢）
  - 后台健康检查循环：周期性探测各后端，状态实时可在 /status 看板查看
  - 本地引擎「看门狗」保活：挂了自动拉起，消灭“断机/卡”
  - 全部失败才优雅报错（绝不空转等待）
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict

import httpx

from config import CFG, BASE_DIR
import metrics

log = logging.getLogger("zhima.ai")

_LLM_BASE = "http://127.0.0.1:8080"
_AI_LOCK = asyncio.Lock()         # 串行推理（本地模型单线程生成，避免堆积）
_GAME_LOCK = asyncio.Lock()       # 游戏生成专用锁：避免长耗时生成阻塞交互聊天
_LLM_LOCK = asyncio.Lock()        # 避免并发重复拉起本地引擎
_last_ai_call = 0.0
LAST_USED = ""                     # 最近一次实际使用的后端名（供状态/聊天头展示“当前核心”）
_ARENA_GUARD = asyncio.Lock()      # 竞技场探测串行，避免并发打爆免费额度

# 各后端健康状态：name -> {ok, last_check, fails, cooldown_until, note, score, latency_ms}
_health = {}
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

# v5.8：重复问答结果缓存（省免费额度、秒回）。仅缓存短对话、非流式结果，带 TTL + 容量上限。
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 180
_CACHE_MAX = 128


class _AuthError(Exception):
    """鉴权失败（401/403）：Key 无效或未填，应长冷却并跳过该后端。"""


def strip_think(text: str) -> str:
    """过滤 Qwen3 思考模式的 <think>…</think> 内容，只保留正文。"""
    text = _THINK_RE.sub("", text)
    if "<think>" in text:          # 生成被截断、思考未闭合：丢弃思考残留
        text = text.split("<think>", 1)[0]
    return text.strip()


# ===================== 后端配置 =====================
def load_backends():
    return [b for b in CFG.get("ai_backends", []) if isinstance(b, dict)]


BACKENDS = load_backends()


# ===================== 健康状态管理 =====================
def record_backend(name, ok, note="", cooldown=0):
    h = _health.setdefault(name, {"ok": False, "last_check": 0.0, "fails": 0,
                                  "cooldown_until": 0.0, "note": "", "score": 0.0,
                                  "latency_ms": 0})
    h["last_check"] = time.time()
    if ok:
        h["ok"] = True
        h["fails"] = 0
        h["cooldown_until"] = 0.0
        h["note"] = note or "正常"
    else:
        h["ok"] = False
        h["fails"] += 1
        h["note"] = note or "失败"
        cd = cooldown if cooldown > 0 else min(30 * h["fails"], 300)
        h["cooldown_until"] = time.time() + cd


def backend_usable(be) -> (bool, str):
    if be.get("enabled", True) is False:
        return False, "未启用"
    h = _health.get(be["name"])
    if h and h.get("cooldown_until", 0) > time.time():
        return False, f"冷却中({int(h['cooldown_until'] - time.time())}s)"
    return True, ""


async def ai_health() -> str:
    """AI 健康一句话描述（供 QQ 指令「状态/体检」与管理员通知使用）。"""
    parts = []
    core = core_model()
    if core:
        parts.append(f"🚀 核心:{core['name']}({core['score']:.0f}分)")
    if llm_ready():
        parts.append("✅ 本地引擎")
    else:
        parts.append("⚠️ 本地引擎未就绪")
    for be in load_backends():
        if _is_local(be["base"]) or not be.get("enabled", True):
            continue
        h = _health.get(be["name"])
        if core and be["name"] == core["name"]:
            continue
        parts.append(f"✅ {be['name']}" if (h and h.get("ok")) else f"⚠️ {be['name']}(不可达)")
    return " · ".join(parts) if parts else "⚠️ 无可用 AI 后端"


def ai_health_report():
    """返回各后端健康快照（供状态查询系统）。按竞技场得分降序，标注是否免费/排名。"""
    ranked = model_ranking()
    by_name = {r["name"]: r for r in ranked}
    out = []
    for be in load_backends():
        h = _health.get(be["name"], {})
        r = by_name.get(be["name"], {})
        out.append({
            "name": be["name"],
            "enabled": be.get("enabled", True) is not False,
            "model": be.get("model", ""),
            "free": bool(be.get("free", False)),
            "ok": h.get("ok", False),
            "note": h.get("note", "未探测"),
            "fails": h.get("fails", 0),
            "last_check": int(h.get("last_check", 0)),
            "cooldown_sec": max(0, int(h.get("cooldown_until", 0) - time.time())),
            "score": round(r.get("score", h.get("score", 0.0)), 1),
            "latency_ms": h.get("latency_ms", 0),
            "rank": r.get("rank", 0),
        })
    return out


# ===================== 模型竞技场（系统性评估，筛选最强核心） =====================
# v5.8 升级：从「单道算术题」扩展为多题综合评测（推理 / 中文 / 代码），
# 并纳入「历史成功率 + 在线率」权重，避免偶发抖动把弱模型顶上核心位。
_ARENA_PROBES = [
    {"dim": "reasoning", "q": "只回答一个数字，不要解释：3乘以7再加2等于几？", "answer": "23"},
    {"dim": "chinese", "q": "只回答一个成语，不要解释：「画蛇添足」的意思最接近哪个成语？只输出四个字。",
     "answer": "多此一举"},
    {"dim": "code", "q": "只输出一行 Python 代码，不要解释：定义函数 f(n) 返回 n 的平方。",
     "answer": "return"},
]
_ARENA_ROUND = 0          # 轮换题目索引：每轮只测 1 题，避免打爆免费额度


def _arena_correct(text: str, probe: dict) -> bool:
    """按题目维度判定答案是否正确（宽松匹配，容忍模型附加格式）。"""
    if not text:
        return False
    t = text.strip()
    ans = probe["answer"]
    if probe["dim"] == "reasoning":
        if ans in t:
            return True
        return ans in re.findall(r"-?\d+", t)
    if probe["dim"] == "chinese":
        return ans in t or ("多此" in t) or ("一举" in t)
    if probe["dim"] == "code":
        return "return" in t and ("*" in t or "**" in t or "n" in t)
    return ans in t


def _arena_score(strength: float, correct: bool, latency_ms: float, success_rate: float = 1.0) -> float:
    """能力分 × 速度 × 在线率 的复合评分（0~100）。
    success_rate 为历史探测成功率（0~1），低于 0.6 明显降权。"""
    s = strength * (1.0 if correct else 0.55) - min(22, latency_ms / 100.0)
    s *= (0.75 + 0.25 * max(0.0, min(1.0, success_rate)))
    return max(0.0, min(100.0, s))


# ===================== 任务类型识别 + 按任务智能选模型 =====================
_TASK_RULES = [
    ("code", r"(代码|写代码|编程|python|javascript|java\b|函数|算法|bug|报错|html|css|sql|脚本|生成.*游戏)"),
    ("reasoning", r"(推理|证明|计算|数学|逻辑|为什么|推导|分析一下|步骤)"),
    ("creative", r"(写(一首|篇|个故事|个诗|个小故事|段文案)|故事|写诗|文案|起名|顺口溜|创意|编一段|续写|藏头诗)"),
    ("translate", r"(翻译|译成|translate|英文怎么说)"),
    ("general", r".*"),
]
# 各模型家族的领域特长（用于任务路由的加权，非硬编码排名）
_TASK_AFFINITY = {
    "code": (("deepseek", "qwen", "coder", "code"), ("llama", "gemini")),
    "reasoning": (("deepseek", "qwen3", "gpt-oss", "r1"), ("llama")),
    "creative": (("llama", "gpt-oss", "gemini"), ("deepseek")),
    "translate": (("qwen", "gemini", "gpt-oss"), ()),
    "general": ((), ()),
}


def detect_task(messages) -> str:
    """从最近一条用户消息推断任务类型（用于挑选更擅长的模型）。"""
    text = ""
    if isinstance(messages, str):
        text = messages
    elif isinstance(messages, list):
        for m in reversed(messages):
            if m.get("role") == "user":
                text = m.get("content", "")
                break
    low = (text or "").lower()
    for task, pat in _TASK_RULES:
        if re.search(pat, low, re.I):
            return task
    return "general"


def _affinity(be, task: str) -> float:
    """返回该模型对当前任务的加分（+6 擅长 / -4 不擅长 / 0 中性）。"""
    if task == "general":
        return 0.0
    good, bad = _TASK_AFFINITY.get(task, ((), ()))
    label = (be.get("name", "") + " " + be.get("model", "")).lower()
    if any(k in label for k in good if k):
        return 6.0
    if any(k in label for k in bad if k):
        return -4.0
    return 0.0


async def _probe_backend(be):
    """对单个后端做一次极小的能力+速度探测，写入得分（不花钱，prompt 极短）。"""
    if not be.get("enabled", True):
        return
    base = (be.get("base") or "").rstrip("/")
    # 无 Key 且非本地、又非 Pollinations（免 Key 骨干）→ 无法鉴权，跳过探测
    no_key = not (be.get("api_key") or "").strip()
    if no_key and not _is_local(base) and "pollinations" not in base.lower():
        return
    if _is_local(base) and not llm_ready():
        return
    strength = float(be.get("strength", 70))
    url = base + ("/chat/completions" if not base.endswith("/chat/completions") else "")
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if be.get("api_key"):
        headers["Authorization"] = f"Bearer {be['api_key']}"
    # v5.8：按轮次轮换题目，多轮累积覆盖推理/中文/代码三个维度
    probe = _ARENA_PROBES[_ARENA_ROUND % len(_ARENA_PROBES)]
    payload = {"model": be["model"], "messages": [{"role": "user", "content": probe["q"]}],
               "max_tokens": 32, "temperature": 0, **(be.get("extra_body") or {})}
    timeout = float(CFG.get("model_arena", {}).get("probe_timeout", 20))
    t0 = time.time()
    h = _health.setdefault(be["name"], {"score": 0.0, "latency_ms": 0,
                                        "probes": 0, "probe_ok": 0, "dims": {}})
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.post(url, headers=headers, json=payload)
        if r.status_code in (401, 403):
            record_backend(be["name"], False, "Key 无效/未填", cooldown=600)
            return
        r.raise_for_status()
        txt = (r.json()["choices"][0]["message"]["content"] or "")
        correct = _arena_correct(txt, probe)
        lat = (time.time() - t0) * 1000
        h["probes"] = int(h.get("probes", 0)) + 1
        h["probe_ok"] = int(h.get("probe_ok", 0)) + (1 if correct else 0)
        rate = h["probe_ok"] / max(1, h["probes"])
        score = _arena_score(strength, correct, lat, rate)
        h["score"] = (h["score"] * 0.6 + score * 0.4) if h.get("score") else score
        h["latency_ms"] = int(lat)
        dims = h.setdefault("dims", {})
        dims[probe["dim"]] = round(dims.get(probe["dim"], 0) * 0.6 + (100 if correct else 40) * 0.4, 1)
        record_backend(be["name"], True, (f"竞技场✓{probe['dim']}" if correct else f"竞技场·{probe['dim']}答偏"))
        log.info("竞技场[%s] %s 正确=%s 延迟=%.0fms 得分=%.1f 成功率=%.0f%%",
                 be["name"], probe["dim"], correct, lat, h["score"], rate * 100)
    except Exception as e:
        h["probes"] = int(h.get("probes", 0)) + 1
        record_backend(be["name"], False, f"探测失败: {str(e)[:40]}")


async def model_arena():
    """对所有启用后端做一轮探测打分（串行，避免并发打爆免费额度）。
    v5.8：每轮轮换一道题，多轮累积覆盖三个能力维度。"""
    global _ARENA_ROUND
    async with _ARENA_GUARD:
        for be in load_backends():
            await _probe_backend(be)
        _ARENA_ROUND += 1


async def model_arena_loop(interval: int = None):
    """周期运行竞技场；首轮立即跑（让核心模型尽快确定），之后按 interval。"""
    if not CFG.get("model_arena", {}).get("enabled", True):
        return
    interval = interval or int(CFG.get("model_arena", {}).get("interval", 600))
    await asyncio.sleep(8)                      # 等本地/在线后端就绪
    while True:
        try:
            await model_arena()
        except Exception as e:
            log.warning("竞技场异常: %s", e)
        await asyncio.sleep(interval)


def ranked_backends(task: str = "general"):
    """返回 [(score, backend), ...] 按得分降序；只含已启用且当前可达的后端。
    v5.8：task 非 general 时叠加「领域特长」加权，让代码/推理/创作各用更擅长的模型。"""
    scored = []
    for be in load_backends():
        if not be.get("enabled", True):
            continue
        h = _health.get(be["name"], {})
        if h.get("cooldown_until", 0) > time.time():
            continue
        if _is_local(be.get("base", "")) and not llm_ready():
            continue
        if h.get("score") is not None and h.get("ok"):
            score = h["score"]
        elif h.get("ok"):
            score = float(be.get("strength", 70))
        else:
            score = 0.0
        score += _affinity(be, task or "general")
        scored.append((score, be))
    scored.sort(key=lambda x: -x[0])
    return scored


def core_model() -> dict:
    """当前「最强可达免费模型」—— 竞技场排名第一者；无则 None。"""
    r = ranked_backends()
    if not r:
        return None
    score, be = r[0]
    h = _health.get(be["name"], {})
    return {"name": be["name"], "model": be.get("model", ""),
            "score": round(score, 1), "latency_ms": h.get("latency_ms", 0),
            "free": bool(be.get("free", False))}


def model_ranking() -> list:
    """全量后端的能力排名（含未启用/冷却中者，便于控制台展示全部模型）。"""
    backends = load_backends()
    tmp = []
    for be in backends:
        h = _health.get(be["name"], {})
        if h.get("score") is not None and h.get("ok"):
            score = h["score"]
        elif h.get("ok"):
            score = float(be.get("strength", 70))
        else:
            score = 0.0
        tmp.append((score, be))
    tmp.sort(key=lambda x: -x[0])
    out = []
    for i, (score, be) in enumerate(tmp):
        h = _health.get(be["name"], {})
        probes = int(h.get("probes", 0))
        out.append({
            "rank": i + 1, "name": be["name"], "model": be.get("model", ""),
            "score": round(score, 1), "latency_ms": h.get("latency_ms", 0),
            "ok": h.get("ok", False), "free": bool(be.get("free", False)),
            "enabled": be.get("enabled", True) is not False,
            "probes": probes, "success_rate": round(int(h.get("probe_ok", 0)) / probes, 2) if probes else 0,
            "dims": h.get("dims", {}),
        })
    return out


def llm_ready() -> bool:
    """本地 Qwen3-8B 是否在线（3 秒探测）。"""
    try:
        with httpx.Client(timeout=3) as c:
            r = c.get(f"{_LLM_BASE}/health")
        return r.status_code == 200
    except Exception:
        return False


def _boot_local_llm():
    """后台拉起本地 llama-server（仅当 start_llm.sh 存在时）。"""
    script = os.path.join(BASE_DIR, "start_llm.sh")
    if not os.path.exists(script):
        return False
    try:
        subprocess.Popen(["bash", script], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:
        return False


async def ensure_llm(boot_msg_fn=None) -> bool:
    """按需开机：本地引擎未运行时，先回调通知，再拉起并等待就绪。
    本地没装模型/脚本时立即返回 False，由上层回退到在线兜底，绝不空转等待。"""
    if llm_ready():
        return True
    async with _LLM_LOCK:
        if llm_ready():
            return True
        if boot_msg_fn is not None:
            try:
                await boot_msg_fn("⏳ 正在开机，AI 引擎启动中…（首次加载约需 20~40 秒，请稍候）")
            except Exception:
                pass
        launched = _boot_local_llm()
        if not launched:
            return False
        log.info("🚀 按需启动本地 AI 引擎，等待就绪…")
        for _ in range(60):
            await asyncio.sleep(2)
            if llm_ready():
                log.info("✓ AI 引擎已就绪")
                return True
    return llm_ready()


def _is_local(base: str) -> bool:
    return "127.0.0.1" in base or "localhost" in base


def _call_one_backend_sync(be, messages, max_tokens=None, deadline=None) -> str:
    """同步调用单个后端（在 worker 线程中执行，绕开 uvloop+异步 httpx 与本地 llama 的卡死坑）。

    deadline：端到端剩余时间预算（time.monotonic 基准）。用于保证
    “多后端 × 多重试 × 长超时”不会把用户请求拖成几分钟（卡顿/无响应的根因）。
    """
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 ZhimaBot/5.4",
        "Connection": "close",
    }
    if be.get("api_key"):
        headers["Authorization"] = f"Bearer {be['api_key']}"

    payload = {"model": be["model"], "messages": messages, "temperature": 0.7}
    if "max_tokens" not in payload:
        payload["max_tokens"] = int(max_tokens) if max_tokens else int(CFG.get("max_reply_tokens", 220))
    payload.update(be.get("extra_body") or {})

    base = be["base"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"

    retries = int(be.get("retries", 3))
    timeout = float(be.get("timeout", 60))
    # 退避等待：默认 [3, 6]，可被后端 retry_waits 覆盖；总退避不超过 12s
    waits = list(be.get("retry_waits") or [3, 6])
    last_err = None
    for attempt in range(retries):
        # 预算耗尽 → 立刻放弃该后端，快速切下一个（宁可降级也不要卡住）
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 1.0:
                raise RuntimeError("时间预算耗尽，快速降级")
            timeout = min(timeout, max(3.0, left))
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=payload)
            if resp.status_code in (401, 403):
                raise _AuthError(f"HTTP {resp.status_code}（Key 无效/未填）")
            if resp.status_code in (402, 429, 500, 502, 503, 504):
                # 402=限流/需付费额度（如 Pollinations 突发限流）；429=限流；5xx=服务端错误
                last_err = f"HTTP {resp.status_code}"
                if attempt >= retries - 1:
                    break
                wait = waits[attempt] if attempt < len(waits) else waits[-1]
                # 预算不足则不再等待，直接降级
                if deadline is not None and deadline - time.monotonic() < wait + 2:
                    break
                log.warning("后端[%s] 限流/错误 %s，%.0f 秒后重试…", be["name"], resp.status_code, wait)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            data = resp.json()
            content = (data["choices"][0]["message"]["content"] or "").strip()
            if be.get("filter_think"):
                content = strip_think(content)
            return content or "（我一时不知道说什么好…）"
        except _AuthError:
            raise
        except httpx.ConnectError as e:
            raise RuntimeError(f"连接失败: {e}")     # 快速失败 → 切换后端
        except httpx.TimeoutException as e:
            # 超时不再原地重试，直接降级（这是“卡”的最大来源）
            last_err = f"超时({timeout:.0f}s)"
            log.warning("后端[%s] 超时（%.0fs），快速降级", be["name"], timeout)
            break
        except Exception as e:
            last_err = f"{type(e).__name__}: {e!r}"
            log.exception("后端[%s] 调用异常（第 %d 次）", be["name"], attempt + 1)
            if attempt >= retries - 1:
                break
            time.sleep(1 + attempt)
    raise RuntimeError(f"连续失败: {last_err}")


async def _call_one_backend(be, messages, max_tokens=None, deadline=None) -> str:
    """异步包装：在 worker 线程里跑同步 httpx，避免 uvloop 异步传输与本地 llama 服务卡死。"""
    return await asyncio.to_thread(_call_one_backend_sync, be, messages, max_tokens, deadline)


def _cache_key(messages, max_tokens, task):
    try:
        raw = json.dumps([messages, max_tokens, task], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    except Exception:
        return None


def _cache_get(key):
    if not key:
        return None
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item:
            return None
        if time.time() - item[0] > _CACHE_TTL:
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        return item[1]


def _cache_put(key, value):
    if not key or not value:
        return
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)


def cache_clear():
    with _CACHE_LOCK:
        n = len(_CACHE)
        _CACHE.clear()
        return n


def cache_stats():
    with _CACHE_LOCK:
        return {"entries": len(_CACHE), "ttl": _CACHE_TTL, "max": _CACHE_MAX}


# ===================== 流式专用路由（真实首字延迟优先） =====================
# 竞技场用 32-token 短探针测延迟：本地 7B 短探针 0.5s 看着很快，但真实长回复首字
# 要 10~20s；在线服务短探针慢、长回复却快。短探针延迟不能代表流式体验，因此流式
# 单独维护「真实首字耗时」指标，并优先选用实测最快的后端。
_STREAM_FIRST = {}        # backend name -> 实测首字秒数（EMA）
_STREAM_FAIL_UNTIL = {}   # backend name -> 短时降权截止（流式专用，不碰竞技场评分）


def record_stream_first(name, seconds):
    if not name or seconds is None or seconds < 0:
        return
    old = _STREAM_FIRST.get(name)
    _STREAM_FIRST[name] = seconds if old is None else round(old * 0.6 + seconds * 0.4, 2)
    _STREAM_FAIL_UNTIL.pop(name, None)


def mark_stream_fail(name, cooldown=20):
    """流式失败短时降权（20s），避免每次请求都先撞一下已知慢/限流的后端。"""
    if name:
        _STREAM_FAIL_UNTIL[name] = time.time() + cooldown


def ranked_for_stream(task="general"):
    """流式后端排序：实测首字快的优先；短时失败者降权；未测在线优先于本地引擎。"""
    base = ranked_backends(task)
    now = time.time()
    def key(item):
        score, be = item
        name = be["name"]
        if _STREAM_FAIL_UNTIL.get(name, 0) > now:
            return (3, 0, -score)              # 刚失败过：暂时排最后
        first = _STREAM_FIRST.get(name)
        if first is not None:
            return (0, first, -score)          # 实测过：快的在前
        if _is_local(be.get("base", "")):
            return (2, 0, -score)              # 本地未测：靠后（长回复通常最慢）
        return (1, 0, -score)                  # 在线未测：中间，优先尝试
    return sorted(base, key=key)


def stream_latency_stats():
    return dict(_STREAM_FIRST)


def answer_quality(text):
    """v5.9：轻量回答自评（不调模型、零延迟）。返回 (是否合格, 原因)。
    用于「回答明显失败时自动换一个后端重试一次」，避免用户看到占位文案却要手动重发。"""
    t = (text or "").strip()
    if not t:
        return False, "空回复"
    bad = ("开小差", "响应超时", "请求失败", "所有 AI 后端均失败", "生成中断",
           "暂时开小差", "已自动切换备用通道", "（无回复）")
    if any(b in t for b in bad):
        return False, "含失败占位文案"
    if len(t) < 2:
        return False, "回复过短"
    if not re.search(r"[\w\u4e00-\u9fff]", t):
        return False, "无实质内容"
    return True, ""


async def call_ai(messages, max_tokens=None, game_lock=False, budget=None,
                  task=None, use_cache=True, skip_first=0) -> str:
    """按竞技场排名依次尝试各后端：优先用「最强可达免费模型」作为核心，其余自动降级。
    本地未就绪则跳过（避免长超时）。全部失败才报错。
    v5.8 新增：task 按任务类型挑选擅长模型；use_cache 命中重复问答直接秒回（省额度）。"""
    global BACKENDS, _last_ai_call, LAST_USED
    BACKENDS = load_backends()    # 允许控制台热改后端链
    lock = _GAME_LOCK if game_lock else _AI_LOCK
    if task is None:
        task = detect_task(messages)
    # 生成游戏等长文本不缓存（内容需每次原创），且预算放宽
    long_form = game_lock or (max_tokens or 0) > 1000
    cacheable = use_cache and not long_form
    key = _cache_key(messages, max_tokens, task) if cacheable else None
    hit = _cache_get(key)
    if hit:
        log.info("缓存命中，跳过模型调用（省额度）")
        return hit
    if budget is None:
        budget = 150 if long_form else int(CFG.get("reply_timeout", 110))
    deadline = time.monotonic() + float(budget)
    last_err = None
    # 排序：竞技场得分降序（最强免费核心优先）+ 任务特长加权；首启未探测时退化为配置 strength 序
    ordered = ranked_backends(task)
    if not any(_health.get(be["name"], {}).get("score") is not None for _, be in ordered):
        ordered = [(float(be.get("strength", 70)), be) for be in BACKENDS if be.get("enabled", True)]
    # v5.9：质量自评不合格时，重试跳过首选后端（换一个模型再答一次）
    if skip_first and len(ordered) > 1:
        ordered = ordered[skip_first:]
    for score, be in ordered:
        usable, why = backend_usable(be)
        if not usable:
            continue
        if _is_local(be["base"]) and not llm_ready():
            record_backend(be["name"], False, "本地引擎未就绪")
            continue
        try:
            async with lock:
                interval = float(be.get("min_interval", 0))
                if interval > 0 and not game_lock:
                    gap = time.time() - _last_ai_call
                    if gap < interval:
                        await asyncio.sleep(interval - gap)
                _last_ai_call = time.time()
                t0 = time.time()
                result = await _call_one_backend(be, messages, max_tokens, deadline)
                log.info("后端[%s] 成功（%.1fs）: %s", be["name"], time.time() - t0, result[:60])
            record_backend(be["name"], True, "正常")
            metrics.record_ai(be["name"], True)
            LAST_USED = be["name"]
            if cacheable and result and "开小差" not in result:
                _cache_put(key, result)
            return result
        except _AuthError as e:
            record_backend(be["name"], False, f"{type(e).__name__}: {e}", cooldown=600)
            metrics.record_ai(be["name"], False)
            last_err = str(e)
            continue
        except Exception as e:
            log.warning("后端[%s] 失败（%.1fs）: %s", be["name"], time.time() - t0, e)
            record_backend(be["name"], False, f"{type(e).__name__}: {e}"[:80])
            metrics.record_ai(be["name"], False)
            last_err = str(e)
            continue
    raise RuntimeError(f"所有 AI 后端均失败（{last_err or 'unknown'}）")


# ===================== v5.8 流式生成（逐字输出） =====================
def _chunk_text(text, size=6):
    """把整段文本切成小片，用于渐进显示（模拟逐字，兼容不支持 SSE 的后端）。"""
    out, buf = [], []
    for ch in text:
        buf.append(ch)
        if len(buf) >= size:
            out.append("".join(buf))
            buf = []
    if buf:
        out.append("".join(buf))
    return out


async def stream_ai(messages, max_tokens=None, task=None, budget=None):
    """异步生成器：逐块 yield 事件字典，供 SSE 接口推送给前端。

    事件：{"type":"meta"} / {"type":"delta","text"} / {"type":"done","full","backend"}
          / {"type":"error","msg"}
    策略：优先用最强后端的真实 SSE 流式；不支持/失败则退回 call_ai() 拿全文后渐进切片，
          保证前端永远有逐字效果、绝不空转等待。
    """
    global LAST_USED
    if task is None:
        task = detect_task(messages)
    key = _cache_key(messages, max_tokens, task)
    hit = _cache_get(key)
    if hit:
        yield {"type": "meta", "backend": "缓存", "cached": True, "task": task}
        for part in _chunk_text(hit, 12):
            yield {"type": "delta", "text": part}
            await asyncio.sleep(0.012)
        yield {"type": "done", "full": hit, "backend": "缓存", "cached": True}
        return

    if budget is None:
        budget = int(CFG.get("reply_timeout", 110))
    deadline = time.monotonic() + float(budget)
    ordered = ranked_for_stream(task)   # v5.8：流式按真实首字延迟排序，秒出字
    if not ordered:
        ordered = [(float(be.get("strength", 70)), be) for be in load_backends() if be.get("enabled", True)]
    last_err = None

    # 用「同步 httpx + worker 线程 + asyncio.Queue」实现真流式：
    # 本项目其余 AI 调用全用同步 httpx（代码注释里记录过 uvloop + 异步 httpx 会卡死），
    # 实测 httpx.AsyncClient.stream 在此环境偶发空异常失败，故统一改用已验证稳定的同步路径。
    for _score, be in ordered[:3]:     # 最多试 3 个后端，避免长尾拖慢
        usable, _why = backend_usable(be)
        if not usable:
            continue
        if _is_local(be["base"]) and not llm_ready():
            continue

        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        result = {}
        be_name = be["name"]

        def _emit(ev):
            try:
                loop.call_soon_threadsafe(queue.put_nowait, ev)
            except Exception:
                pass

        def _worker():
            full, first_at, t_start = [], None, time.monotonic()
            try:
                headers = {"Content-Type": "application/json", "User-Agent": "ZhimaBot/5.8",
                           "Accept": "text/event-stream", "Connection": "close"}
                if be.get("api_key"):
                    headers["Authorization"] = f"Bearer {be['api_key']}"
                payload = {"model": be["model"], "messages": messages, "temperature": 0.7,
                           "stream": True, "max_tokens": int(max_tokens or CFG.get("max_reply_tokens", 220))}
                payload.update(be.get("extra_body") or {})
                base = be["base"].rstrip("/")
                url = base if base.endswith("/chat/completions") else base + "/chat/completions"
                left = max(6.0, deadline - time.monotonic())
                # 流式读取用较短的 read 超时：免费网关常在连续请求时限流拖慢，
                # 与其干等 45s，不如 12s 就换下一个更快的后端。
                timeout = httpx.Timeout(min(float(be.get("timeout", 45)), left, 12.0), connect=8.0)
                with httpx.Client(timeout=timeout) as client:
                    with client.stream("POST", url, headers=headers, json=payload) as resp:
                        if resp.status_code in (401, 403):
                            raise _AuthError(f"HTTP {resp.status_code}")
                        if resp.status_code >= 400:
                            raise RuntimeError(f"HTTP {resp.status_code}")
                        for line in resp.iter_lines():
                            now = time.monotonic()
                            if now > deadline:
                                break
                            if first_at is None and now - t_start > 9.0:
                                raise RuntimeError("首字超时(>9s)，切换更快的后端")
                            if not line or not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                obj = json.loads(data)
                                delta = (obj.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                            except Exception:
                                continue
                            if delta:
                                if be.get("filter_think") and "<think>" in delta:
                                    continue
                                if first_at is None:
                                    first_at = now - t_start
                                full.append(delta)
                                _emit({"type": "delta", "text": delta})
                text = strip_think("".join(full)).strip() if be.get("filter_think") else "".join(full).strip()
                result.update({"ok": bool(text), "text": text, "first": first_at or 0.0})
            except _AuthError as e:
                result.update({"ok": False, "auth": True, "err": str(e)})
            except Exception as e:
                result.update({"ok": False, "err": f"{type(e).__name__}: {e}"})
            finally:
                _emit({"type": "_worker_done"})

        threading.Thread(target=_worker, daemon=True).start()
        got_any, meta_sent = False, False
        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=max(1.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                break
            if ev.get("type") == "_worker_done":
                break
            if ev.get("type") == "delta":
                if not meta_sent:
                    yield {"type": "meta", "backend": be_name, "task": task}
                    meta_sent = True
                got_any = True
                yield ev

        if result.get("ok") and got_any:
            first = result.get("first", 0.0)
            record_stream_first(be_name, first)
            metrics.record_ai(be_name, True)
            LAST_USED = be_name
            _cache_put(key, result["text"])
            yield {"type": "done", "full": result["text"], "backend": be_name, "stream": True,
                   "first_ms": int(first * 1000)}
            return
        # 流式失败不影响竞技场评分（否则一次网络抖动就把最强核心打成 0 分）
        last_err = result.get("err") or "后端未返回流式内容"
        log.warning("流式后端[%s]跳过: %s", be_name, last_err)
        mark_stream_fail(be_name, 20)
        if result.get("auth"):
            record_backend(be_name, False, "Key 无效/未填", cooldown=600)

    # —— 兜底：走稳定管道拿全文，再渐进切片逐字显示（前端体验一致）——
    try:
        text = await call_ai(messages, max_tokens=max_tokens, task=task,
                             use_cache=False, budget=max(10, int(deadline - time.monotonic())))
        backend = LAST_USED or "备用通道"
        yield {"type": "meta", "backend": backend, "fallback": True, "task": task}
        for part in _chunk_text(text, 8):
            yield {"type": "delta", "text": part}
            await asyncio.sleep(0.02)
        yield {"type": "done", "full": text, "backend": backend, "fallback": True}
    except Exception as e:
        yield {"type": "error", "msg": f"AI 暂时开小差了，稍后再试～（{last_err or e}）"}


# ===================== 后台健康检查（供状态查询系统） =====================
async def ai_health_check_loop(interval: int = 120):
    """周期性探测各启用的后端，更新健康状态并保活本地引擎。"""
    await asyncio.sleep(10)
    while True:
        try:
            await asyncio.sleep(interval)
            if not CFG.get("auto_manage", True):
                continue
            for be in load_backends():
                if be.get("enabled", True) is False:
                    continue
                if _is_local(be["base"]):
                    ok = llm_ready()
                    record_backend(be["name"], ok, "本地引擎正常" if ok else "本地引擎未就绪")
                    if not ok and CFG.get("auto_manage", True):
                        _boot_local_llm()
                else:
                    try:
                        headers = {}
                        if be.get("api_key"):
                            headers["Authorization"] = f"Bearer {be['api_key']}"
                        base = be["base"].rstrip("/")
                        r = await asyncio.to_thread(
                            lambda: httpx.Client(timeout=6).get(base + "/models", headers=headers))
                        if r.status_code == 200:
                            record_backend(be["name"], True, "在线可达")
                        elif r.status_code in (401, 403):
                            record_backend(be["name"], False, "Key 无效/未填", cooldown=600)
                        else:
                            record_backend(be["name"], False, f"HTTP {r.status_code}")
                    except Exception as e:
                        record_backend(be["name"], False, str(e)[:60])
        except Exception as e:
            log.warning("AI 健康检查异常: %s", e)


# ===================== 本地引擎看门狗（保活，消灭“断机/卡”） =====================
async def llm_watchdog(interval: int = 60):
    """周期性保活本地 Qwen3 引擎：挂了自动拉起，仅当本地后端启用且开启自动托管。"""
    await asyncio.sleep(5)
    while True:
        try:
            await asyncio.sleep(interval)
            backends = load_backends()
            local = next((b for b in backends if _is_local(b.get("base", ""))), None)
            if not local or not local.get("enabled", True):
                continue
            if not CFG.get("auto_manage", True):
                continue
            if not llm_ready():
                log.info("🔧 看门狗：本地 AI 引擎未就绪，尝试自动拉起…")
                _boot_local_llm()
        except Exception as e:
            log.warning("看门狗异常: %s", e)


def ensure_local_at_startup():
    """应用启动即预热本地引擎（后台拉起，不阻塞启动）。无脚本/未启用则跳过。"""
    try:
        backends = load_backends()
        local = next((b for b in backends if _is_local(b.get("base", ""))), None)
        if local and local.get("enabled", True) and CFG.get("auto_manage", True) and not llm_ready():
            log.info("🔧 启动即预热本地 AI 引擎…")
            _boot_local_llm()
    except Exception as e:
        log.warning("本地引擎预热跳过: %s", e)
