#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 能力核心层（v7.0 新增）
====================================
在不动主引擎 ai.py 的前提下，为服务器加装一组"免付费 Key、真实可用"的 AI 能力：

  1) web_search  联网搜索（Bing RSS 主源 + 网页 HTML 降级，免 Key）
  2) read_url    网页正文阅读（带 SSRF 内网防护）
  3) run_tool    AI 工具箱（20+ 实用文本/代码工具，纯 LLM 驱动）
  4) multi_ask   多模型对比 / 合议（并发调用多个后端，取长补短）
  5) agent_run   自治 Agent（LLM 决策调用站内工具，形成推理-行动闭环）
  6) memory      长期记忆（跨会话记住事实/偏好，JSON 持久化）
  7) prompts     提示词库（内置 + 自定义模板）
  8) research    深度研究（搜索 → 抓取 → 多源综合报告）

设计原则：全部能力幂等、可降级、有超时、有异常兜底；不引入任何付费依赖。
"""
import asyncio
import html as _html
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from urllib.parse import urlparse, quote

import httpx
from bs4 import BeautifulSoup

import ai
import knowledge
import config as cfg

log = logging.getLogger("zhima.ailab")

BASE_DIR = cfg.BASE_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
MEM_PATH = os.path.join(DATA_DIR, "ailab_memory.json")
PROMPT_PATH = os.path.join(DATA_DIR, "ailab_prompts.json")

_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# ============================ 1) 联网搜索 ============================

async def web_search(query: str, topk: int = 5) -> dict:
    """免 Key 联网搜索：Bing RSS 主源；失败降级到 Bing 网页解析。返回结构化结果。"""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "query": q, "items": [], "error": "查询为空"}
    topk = max(1, min(int(topk or 5), 10))
    items, source, err = [], "", ""
    try:
        async with httpx.AsyncClient(headers={"User-Agent": _UA},
                                    follow_redirects=True, timeout=12) as c:
            r = await c.get("https://www.bing.com/search",
                            params={"q": q, "format": "rss", "count": topk})
            if r.status_code == 200 and b"<rss" in r.content[:200]:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(r.content)
                for node in root.findall(".//item")[:topk]:
                    def _t(tag):
                        e = node.find(tag)
                        return _html.unescape((e.text or "").strip()) if e is not None else ""
                    items.append({"title": _t("title"), "url": _t("link"),
                                  "snippet": re.sub(r"<[^>]+>", "", _t("description"))})
                source = "Bing·RSS"
    except Exception as e:
        err = f"RSS: {type(e).__name__}: {e}"[:120]
        log.warning("联网搜索 RSS 失败: %s", e)

    if not items:
        try:
            async with httpx.AsyncClient(headers={"User-Agent": _UA},
                                        follow_redirects=True, timeout=12) as c:
                r = await c.get("https://www.bing.com/search", params={"q": q})
                soup = BeautifulSoup(r.text, "html.parser")
                for li in soup.select("li.b_algo")[:topk]:
                    a = li.select_one("h2 a")
                    if not a:
                        continue
                    sn = li.select_one(".b_caption p") or li.select_one("p")
                    items.append({"title": a.get_text(" ", strip=True),
                                  "url": a.get("href", ""),
                                  "snippet": sn.get_text(" ", strip=True) if sn else ""})
                source = "Bing·网页"
        except Exception as e:
            err = (err + " | " if err else "") + f"HTML: {type(e).__name__}: {e}"[:120]
            log.warning("联网搜索 HTML 降级也失败: %s", e)

    return {"ok": bool(items), "query": q, "items": items,
            "count": len(items), "source": source, "error": err}


def format_search(items: list, limit: int = 5) -> str:
    """把搜索结果压成给 LLM 看的紧凑上下文。"""
    lines = []
    for i, it in enumerate(items[:limit], 1):
        lines.append(f"[{i}] {it.get('title','')}\n    {it.get('snippet','')}\n    {it.get('url','')}")
    return "\n".join(lines)


# ============================ 2) 网页阅读 ============================

def _safe_url(url: str):
    """SSRF 防护：仅允许公网 http/https，拒绝回环/私有/保留地址。"""
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False, "仅支持 http/https 链接"
        infos = socket.getaddrinfo(p.hostname, None)
        for _, _, _, _, sa in infos:
            ip = ipaddress.ip_address(sa[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False, "出于安全考虑，禁止读取内网地址"
        return True, ""
    except Exception as e:
        return False, f"地址校验失败: {type(e).__name__}"


async def read_url(url: str, max_chars: int = 6000) -> dict:
    """抓取公网网页正文（去脚本/样式/导航），返回纯文本。"""
    ok, why = _safe_url(url)
    if not ok:
        return {"ok": False, "url": url, "text": "", "error": why}
    try:
        async with httpx.AsyncClient(headers={"User-Agent": _UA},
                                    follow_redirects=True, timeout=14) as c:
            r = await c.get(url)
        if r.status_code != 200:
            return {"ok": False, "url": url, "text": "", "error": f"HTTP {r.status_code}"}
        soup = BeautifulSoup(r.text, "html.parser")
        title = soup.title.get_text(strip=True) if soup.title else ""
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
            tag.decompose()
        text = soup.get_text("\n", strip=True)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return {"ok": True, "url": url, "title": title,
                "text": text[:max_chars], "chars": min(len(text), max_chars),
                "truncated": len(text) > max_chars}
    except Exception as e:
        return {"ok": False, "url": url, "text": "", "error": f"{type(e).__name__}: {e}"[:120]}


# ============================ 3) AI 工具箱 ============================

# name -> {label, system, hint}  ；{text} / {opt} 占位
TOOLS = {
    "translate":   {"label": "翻译", "opt": "目标语言", "system": "你是专业翻译。把用户文本准确、自然地翻译成{opt}，只输出译文，不要解释。"},
    "summarize":   {"label": "摘要", "opt": "字数上限", "system": "把用户文本压缩成不超过{opt}字的中文摘要，保留关键信息与结论，用简洁条目或短段落。"},
    "polish":      {"label": "润色", "opt": "风格", "system": "按「{opt}」风格润色用户文本，修正病句与错别字，保持原意，只输出润色后的文本。"},
    "rewrite":     {"label": "改写", "opt": "要求", "system": "按「{opt}」要求改写用户文本，保持核心信息，只输出改写结果。"},
    "explain_code":{"label": "代码解释", "opt": "语言", "system": "你是资深工程师。逐段解释下面代码（语言：{opt}）的逻辑、关键算法与潜在问题，用中文，条理清晰。"},
    "review_code": {"label": "代码审查", "opt": "关注点", "system": "审查下面代码，指出 bug、性能、安全、可维护性问题（关注：{opt}），给出可执行的修改建议，按严重程度排序。"},
    "brainstorm":  {"label": "头脑风暴", "opt": "数量", "system": "围绕用户主题做发散思考，给出 {opt} 个有创意、可执行、彼此不同的点子，每个一句话说明亮点。"},
    "outline":     {"label": "提纲", "opt": "层级", "system": "为用户主题生成一份结构清晰的{opt}级提纲，用 Markdown 层级列表，覆盖背景、要点、结论。"},
    "extract_json":{"label": "结构化提取", "opt": "字段", "system": "从用户文本中提取信息，输出严格合法的 JSON 对象（不要 markdown 围栏）。字段：{opt}。缺失字段用 null。"},
    "title":       {"label": "标题生成", "opt": "数量", "system": "为用户内容生成 {opt} 个吸引人、不夸张的中文标题，逐行列出，只输出标题。"},
    "sql":         {"label": "生成 SQL", "opt": "数据库", "system": "根据用户的自然语言需求生成{opt} SQL，只输出 SQL 语句（可含简短注释），并说明假设的表结构。"},
    "regex":       {"label": "生成正则", "opt": "语言", "system": "根据用户描述生成{opt}可用的正则表达式，给出模式、测试用例与简短说明。"},
    "email":       {"label": "文案/邮件", "opt": "场景", "system": "按「{opt}」场景为用户写一封得体的中文文案/邮件，含称呼、正文、落款，语气专业自然。"},
    "mindmap":     {"label": "思维导图", "opt": "深度", "system": "把用户主题整理成{opt}层深的 Markdown 思维导图（用 - 缩进层级），层级清楚、用词精炼。"},
    "qa":          {"label": "基于文本问答", "opt": "问题", "system": "仅依据用户提供的文本内容回答下列问题，若文中没有依据就明确说「材料未提及」，不要编造。问题：{opt}"},
    "pros_cons":   {"label": "利弊分析", "opt": "视角", "system": "从「{opt}」视角对用户主题做利弊分析：先列优势、再列劣势、最后给平衡结论与适用条件。"},
    "continue":    {"label": "续写", "opt": "风格", "system": "按「{opt}」风格续写用户文本，保持人称、语气与设定连贯，只输出续写部分。"},
    "simplify":    {"label": "通俗化", "opt": "受众", "system": "把用户文本改写成{opt}也能听懂的大白话，用生活化类比，去掉术语或当场解释。"},
    "expand":      {"label": "扩写", "opt": "倍数", "system": "把用户文本扩写到约 {opt} 倍篇幅，补充论据、例子与细节，保持主题一致，不要空话。"},
    "keywords":    {"label": "关键词", "opt": "数量", "system": "从用户文本中提取 {opt} 个核心关键词/短语，逗号分隔，只输出关键词。"},
    "sentiment":   {"label": "情感分析", "opt": "维度", "system": "分析用户文本的情感倾向（{opt}），给出倾向、强度、依据片段，以及简短的应对建议。"},
    "table":       {"label": "转表格", "opt": "列", "system": "把用户文本整理成 Markdown 表格，列：{opt}。信息不足处用 —，只输出表格。"},
    "unit_test":   {"label": "生成单测", "opt": "框架", "system": "为下面的代码生成{opt}单元测试，覆盖正常、边界、异常三类情况，只输出可运行测试代码。"},
    "proofread":   {"label": "纠错校订", "opt": "标准", "system": "按「{opt}」标准校订用户文本：列出错误原文、修改、原因（表格），最后给出校订后全文。"},
    "explain_term":{"label": "名词解释", "opt": "深度", "system": "用{opt}深度解释用户给出的概念：定义、直觉理解、例子、常见误区、与其他概念的区别。"},
}


def tool_list() -> list:
    return [{"name": k, "label": v["label"], "opt": v["opt"]} for k, v in TOOLS.items()]


async def run_tool(name: str, text: str, opt: str = "", budget: int = 70) -> dict:
    """执行一个工具箱能力。返回 {ok, name, label, result, backend}。"""
    t = TOOLS.get(name)
    if not t:
        return {"ok": False, "error": f"未知工具 {name}", "available": [x["name"] for x in tool_list()]}
    if not (text or "").strip():
        return {"ok": False, "error": "输入文本为空"}
    opt = (opt or "").strip() or {
        "translate": "英文", "summarize": "200", "polish": "简洁专业", "rewrite": "更口语化",
        "explain_code": "自动识别", "review_code": "全面", "brainstorm": "8", "outline": "三",
        "extract_json": "title,summary,tags", "title": "5", "sql": "MySQL", "regex": "Python",
        "email": "商务合作", "mindmap": "三", "qa": "请概括核心内容", "pros_cons": "实用",
        "continue": "原文", "simplify": "小学生", "expand": "2", "keywords": "8",
        "sentiment": "整体", "table": "项目,内容,备注", "unit_test": "pytest",
        "proofread": "通用中文", "explain_term": "入门",
    }.get(name, "通用")
    sys = t["system"].replace("{opt}", opt)
    messages = [{"role": "system", "content": sys},
                {"role": "user", "content": text[:12000]}]
    t0 = time.time()
    try:
        out = await asyncio.wait_for(ai.call_ai(messages, max_tokens=1400, budget=budget,
                                                task="writing", use_cache=False),
                                     timeout=budget + 8)
        return {"ok": True, "name": name, "label": t["label"], "opt": opt,
                "result": out, "backend": ai.LAST_USED, "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "name": name, "error": f"{type(e).__name__}: {e}"[:160],
                "latency_ms": int((time.time() - t0) * 1000)}


# ============================ 4) 多模型对比 / 合议 ============================

async def multi_ask(question: str, count: int = 2, budget: int = 45, synthesize: bool = True) -> dict:
    """并发询问多个可用后端，返回各自答案；可选再让模型做一次合议综合。"""
    ranked = ai.ranked_backends()
    picked = []
    for score, be in ranked:
        if len(picked) >= max(1, min(int(count or 2), 4)):
            break
        picked.append(be)
    if not picked:
        return {"ok": False, "error": "当前无可用 AI 后端"}
    messages = [{"role": "user", "content": question[:8000]}]
    deadline = time.monotonic() + budget

    async def _one(be):
        t0 = time.time()
        try:
            raw = await asyncio.wait_for(
                ai._call_one_backend(be, messages, 900, deadline), timeout=budget + 5)
            return {"name": be["name"], "model": be.get("model", ""), "ok": True,
                    "answer": ai.strip_think(raw or ""), "latency_ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            return {"name": be["name"], "ok": False, "error": f"{type(e).__name__}: {e}"[:120],
                    "latency_ms": int((time.time() - t0) * 1000)}

    t0 = time.time()
    answers = await asyncio.gather(*[_one(be) for be in picked])
    good = [a for a in answers if a.get("ok") and a.get("answer")]
    out = {"ok": bool(good), "question": question[:200], "count": len(answers),
           "answers": list(answers), "latency_ms": int((time.time() - t0) * 1000),
           "synthesis": ""}
    if synthesize and len(good) >= 2:
        ctx = "\n\n".join(f"【模型{i+1}·{a['name']}】\n{a['answer'][:1600]}" for i, a in enumerate(good))
        msg = [{"role": "system", "content": "你是合议裁判。下面是多个模型对同一问题的回答，请综合它们，取长补短、纠正明显错误，给出一份更准确完整的最终答案。用中文，不要提「模型1/模型2」。"},
               {"role": "user", "content": f"问题：{question}\n\n{ctx}"}]
        try:
            out["synthesis"] = await asyncio.wait_for(
                ai.call_ai(msg, max_tokens=1200, budget=budget, task="reasoning", use_cache=False),
                timeout=budget + 8)
            out["synthesis_backend"] = ai.LAST_USED
        except Exception as e:
            out["synthesis_error"] = f"{type(e).__name__}: {e}"[:120]
    return out


# ============================ 5) 长期记忆 ============================

_MEM_LOCK = threading.RLock()


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        for k, v in default.items():
            d.setdefault(k, v)
        return d
    except Exception:
        return json.loads(json.dumps(default))


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def memory_list(limit: int = 100) -> list:
    with _MEM_LOCK:
        return _load(MEM_PATH, {"items": []})["items"][-limit:]


def memory_add(text: str, tag: str = "general") -> dict:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "内容为空"}
    with _MEM_LOCK:
        d = _load(MEM_PATH, {"items": []})
        item = {"id": uuid.uuid4().hex[:10], "text": text[:2000], "tag": (tag or "general")[:40],
                "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        d["items"].append(item)
        d["items"] = d["items"][-500:]
        _save(MEM_PATH, d)
    return {"ok": True, "item": item}


def memory_delete(mid: str) -> dict:
    with _MEM_LOCK:
        d = _load(MEM_PATH, {"items": []})
        n = len(d["items"])
        d["items"] = [x for x in d["items"] if x.get("id") != mid]
        _save(MEM_PATH, d)
    return {"ok": True, "removed": n - len(d["items"])}


def memory_clear() -> dict:
    with _MEM_LOCK:
        _save(MEM_PATH, {"items": []})
    return {"ok": True}


def memory_recall(query: str = "", topk: int = 5) -> list:
    """轻量关键词匹配召回相关记忆（无需向量库）。"""
    items = memory_list(500)
    q = (query or "").strip()
    if not q:
        return items[-topk:]
    qt = set(re.findall(r"[\u4e00-\u9fa5]{2,}|[a-zA-Z]{3,}", q.lower()))
    scored = []
    for it in items:
        s = set(re.findall(r"[\u4e00-\u9fa5]{2,}|[a-zA-Z]{3,}", it["text"].lower()))
        score = len(qt & s)
        if score:
            scored.append((score, it))
    scored.sort(key=lambda x: -x[0])
    return [it for _, it in scored[:topk]] or items[-min(topk, 3):]


def memory_context(query: str = "", topk: int = 5) -> str:
    items = memory_recall(query, topk)
    if not items:
        return ""
    return "【关于用户的长期记忆（请自然参考，不要生硬复述）】\n" + \
           "\n".join(f"- {x['text']}" for x in items)


# ============================ 6) 提示词库 ============================

BUILTIN_PROMPTS = [
    {"id": "b1", "name": "苏格拉底式追问", "content": "不要直接给答案，用连续提问引导我自己想清楚，每次只问一个问题。", "builtin": True},
    {"id": "b2", "name": "费曼讲解", "content": "用费曼技巧讲解：先给直觉类比，再拆解概念，最后用一个具体例子验证我是否真懂。", "builtin": True},
    {"id": "b3", "name": "严格审稿人", "content": "以严格审稿人身份审查我的内容，逐条指出逻辑漏洞、证据不足与措辞问题，不给客套话。", "builtin": True},
    {"id": "b4", "name": "代码导师", "content": "讲解代码时先给整体思路，再逐段注释，最后给一个可自己动手改的小练习。", "builtin": True},
    {"id": "b5", "name": "决策顾问", "content": "帮我做决策：列出选项、各自代价与风险、关键假设，最后给一个明确建议及反转条件。", "builtin": True},
    {"id": "b6", "name": "极简回答", "content": "用最短的话回答，能用一句话就不用两句，去掉所有铺垫和客套。", "builtin": True},
]


def prompts_list() -> list:
    d = _load(PROMPT_PATH, {"custom": []})
    return BUILTIN_PROMPTS + d.get("custom", [])


def prompts_add(name: str, content: str) -> dict:
    name, content = (name or "").strip(), (content or "").strip()
    if not name or not content:
        return {"ok": False, "error": "名称和内容不能为空"}
    with _MEM_LOCK:
        d = _load(PROMPT_PATH, {"custom": []})
        item = {"id": uuid.uuid4().hex[:10], "name": name[:80], "content": content[:4000], "builtin": False}
        d["custom"].append(item)
        _save(PROMPT_PATH, d)
    return {"ok": True, "item": item}


def prompts_delete(pid: str) -> dict:
    with _MEM_LOCK:
        d = _load(PROMPT_PATH, {"custom": []})
        n = len(d["custom"])
        d["custom"] = [x for x in d["custom"] if x.get("id") != pid]
        _save(PROMPT_PATH, d)
    return {"ok": True, "removed": n - len(d["custom"])}


# ============================ 7) Agent 工具集 ============================

AGENT_TOOLS = {
    "web_search":  "联网搜索最新公开信息。参数: query(搜索词)",
    "read_url":    "读取某个公网网页正文。参数: url",
    "kb_search":   "检索我的私有知识库。参数: query",
    "memory_recall": "召回关于用户的长期记忆。参数: query(可空)",
    "memory_save": "记住一条关于用户的事实。参数: text",
    "ranking":     "查看当前 AI 模型能力排名与各后端状态。参数: 无",
    "tool":        "调用 AI 文本工具（翻译/摘要/代码解释等）。参数: name, text, opt",
    "calc":        "做数学计算。参数: expr（仅数字与 + - * / ( ) . ）",
    "now":         "获取当前日期时间。参数: 无",
}


def _agent_tool_desc() -> str:
    return "\n".join(f"- {k}: {v}" for k, v in AGENT_TOOLS.items())


async def _agent_exec(name: str, args: dict) -> str:
    """执行 Agent 选中的工具，返回文本观察结果。"""
    try:
        if name == "web_search":
            r = await web_search(args.get("query", ""), 4)
            return format_search(r.get("items", [])) or "搜索无结果"
        if name == "read_url":
            r = await read_url(args.get("url", ""), 3500)
            return (r.get("title", "") + "\n" + r.get("text", "")) if r.get("ok") else f"读取失败: {r.get('error')}"
        if name == "kb_search":
            hits = knowledge.search(args.get("query", ""), 3)
            return "\n".join(f"[{h['title']}] {h['text'][:400]}" for h in hits) if hits else "知识库无相关片段"
        if name == "memory_recall":
            return "\n".join(f"- {x['text']}" for x in memory_recall(args.get("query", ""), 5)) or "无相关记忆"
        if name == "memory_save":
            return json.dumps(memory_add(args.get("text", "")), ensure_ascii=False)
        if name == "ranking":
            rank = ai.model_ranking()
            return "\n".join(f"{x['rank']}. {x['name']} 分数{x['score']} 可达={x['ok']}" for x in rank[:8])
        if name == "tool":
            r = await run_tool(args.get("name", ""), args.get("text", ""), args.get("opt", ""), 45)
            return r.get("result") or f"工具失败: {r.get('error')}"
        if name == "calc":
            expr = str(args.get("expr", ""))
            if not re.fullmatch(r"[\d\s\+\-\*/\(\)\.]+", expr):
                return "表达式含非法字符"
            return f"{expr} = {eval(expr, {'__builtins__': {}}, {})}"  # 已白名单校验
        if name == "now":
            return time.strftime("%Y-%m-%d %H:%M:%S %A")
        return f"未知工具 {name}"
    except Exception as e:
        return f"工具执行异常: {type(e).__name__}: {e}"[:200]


def _parse_agent_json(text: str):
    """宽松解析 LLM 的工具决策 JSON。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    m = re.search(r"\{[\s\S]*\}", t)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        try:
            return json.loads(m.group(0).replace("'", '"'))
        except Exception:
            return None


async def agent_run(question: str, max_steps: int = 4, budget: int = 100) -> dict:
    """ReAct 风格自治 Agent：LLM 决策 → 调用站内工具 → 观察 → 最终作答。"""
    question = (question or "").strip()
    if not question:
        return {"ok": False, "error": "问题为空"}
    tools_desc = _agent_tool_desc()
    mem = memory_context(question, 4)
    history = [{"role": "system", "content":
        "你是「芝麻锤 Agent」，可以调用站内工具来更准确地回答。\n"
        "可用工具：\n" + tools_desc + "\n\n"
        "每次只输出一个严格 JSON 对象，不要输出其它文字，格式二选一：\n"
        '  需要工具: {"action":"tool","tool":"工具名","args":{...},"thought":"一句话理由"}\n'
        '  可以作答: {"action":"final","answer":"最终中文答案"}\n'
        "判断标准：涉及时效信息用 web_search；涉及我的私有资料用 kb_search；"
        "涉及用户偏好用 memory_recall；能凭常识直接答就 final。最多用 3 次工具。\n"
        + (mem if mem else "")},
        {"role": "user", "content": question[:6000]}]
    trace, final, t0 = [], "", time.time()
    for step in range(max(1, min(int(max_steps or 4), 6))):
        try:
            raw = await asyncio.wait_for(
                ai.call_ai(history, max_tokens=700, budget=45, task="reasoning", use_cache=False),
                timeout=52)
        except Exception as e:
            final = f"（Agent 决策失败，已用通用能力回答）\n\n"
            try:
                final += await ai.call_ai([{"role": "user", "content": question[:6000]}],
                                         max_tokens=1000, budget=60, use_cache=False)
            except Exception as e2:
                final += f"回答失败: {e2}"
            trace.append({"step": step + 1, "error": f"{type(e).__name__}: {e}"[:120]})
            break
        decision = _parse_agent_json(raw)
        if not decision or decision.get("action") == "final" or not decision.get("tool"):
            answer = (decision or {}).get("answer") or raw
            final = re.sub(r"^```(?:json)?|```$", "", answer, flags=re.M).strip()
            trace.append({"step": step + 1, "decision": "final"})
            break
        tool_name, args = decision.get("tool", ""), decision.get("args") or {}
        if tool_name not in AGENT_TOOLS:
            trace.append({"step": step + 1, "tool": tool_name, "error": "未知工具"})
            break
        obs = await _agent_exec(tool_name, args)
        trace.append({"step": step + 1, "tool": tool_name, "args": args,
                      "thought": decision.get("thought", ""),
                      "observation": obs[:1200]})
        history.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
        history.append({"role": "user", "content":
                        f"工具 {tool_name} 的观察结果：\n{obs[:3000]}\n\n"
                        "请据此继续：还需要别的工具就输出 tool JSON，否则输出 final JSON 给出最终答案。"})
    else:
        final = "（已达工具调用上限）" + (trace[-1].get("observation", "")[:600] if trace else "")
    return {"ok": True, "question": question[:300], "answer": final,
            "trace": trace, "steps": len(trace), "backend": ai.LAST_USED,
            "latency_ms": int((time.time() - t0) * 1000)}


# ============================ 8) 深度研究 ============================

async def research(topic: str, depth: int = 3, budget: int = 110) -> dict:
    """搜索 → 抓取多个来源 → LLM 综合成带引用的研究报告。"""
    topic = (topic or "").strip()
    if not topic:
        return {"ok": False, "error": "主题为空"}
    t0 = time.time()
    s = await web_search(topic, 6)
    items = s.get("items", [])
    reads = []
    urls = [x.get("url") for x in items if x.get("url")][:max(1, min(int(depth or 3), 5))]
    if urls:
        rs = await asyncio.gather(*[read_url(u, 3200) for u in urls], return_exceptions=True)
        for u, r in zip(urls, rs):
            if isinstance(r, dict) and r.get("ok"):
                reads.append({"url": u, "title": r.get("title", ""), "text": r.get("text", "")})
    src = "【搜索摘要】\n" + format_search(items, 6)
    for i, rd in enumerate(reads, 1):
        src += f"\n\n【来源{i}·{rd['title']}】{rd['url']}\n{rd['text'][:900]}"
    src = src[:5200]          # 免费后端对超长上下文易超时，严格控长
    sys_prompt = ("你是研究员。依据给定材料写一份简洁中文研究报告：先给结论摘要，"
                  "再分点列关键事实与不确定性，最后列参考链接。材料不足就说明，不要编造。用 Markdown。")
    report, err, degraded = "", "", False
    # 两次尝试：正常 → 更短材料 + 更小输出；仍失败则结构化兜底，保证永不空结果
    for attempt, (clip, maxtok) in enumerate([(5200, 1000), (2200, 600)]):
        msg = [{"role": "system", "content": sys_prompt},
               {"role": "user", "content": f"研究主题：{topic}\n\n{src[:clip]}"}]
        try:
            report = await asyncio.wait_for(
                ai.call_ai(msg, max_tokens=maxtok, budget=55, task="writing", use_cache=False),
                timeout=68)
            if report:
                break
        except Exception as e:
            err = f"第{attempt+1}次: {type(e).__name__}: {e}"[:140]
            log.warning("深度研究模型综合失败(%s)", err)
    if not report:
        degraded = True
        report = (f"# 关于「{topic}」的资料汇总\n\n"
                  "> 在线模型综合暂时不可用，已自动降级为**原始资料汇总**（功能不中断）。\n\n"
                  "## 检索摘要\n" + format_search(items, 6) + "\n\n## 已抓取来源正文\n")
        for i, rd in enumerate(reads, 1):
            report += f"\n### {i}. {rd['title']}\n{rd['url']}\n\n{rd['text'][:1200]}\n"
        report += "\n\n## 参考来源\n" + "\n".join(
            f"- [{x.get('title','')}]({x.get('url','')})" for x in items)
    return {"ok": True, "topic": topic, "report": report, "error": err,
            "degraded": degraded,
            "sources": [{"title": x.get("title"), "url": x.get("url")} for x in items],
            "fetched": len(reads), "backend": ai.LAST_USED,
            "latency_ms": int((time.time() - t0) * 1000)}


# ============================ 9) 能力总览 / 服务器自检 ============================

def capabilities() -> dict:
    return {
        "version": "v7.0-ailab",
        "modules": [
            {"key": "search", "name": "联网搜索", "desc": "免 Key 实时检索（Bing RSS + 网页降级）"},
            {"key": "read", "name": "网页阅读", "desc": "抓取公网正文，带内网防护"},
            {"key": "tools", "name": "AI 工具箱", "desc": f"{len(TOOLS)} 个文本/代码工具"},
            {"key": "compare", "name": "多模型合议", "desc": "并发询问多个后端并综合"},
            {"key": "agent", "name": "自治 Agent", "desc": f"可调用 {len(AGENT_TOOLS)} 种站内工具"},
            {"key": "memory", "name": "长期记忆", "desc": "跨会话记住事实与偏好"},
            {"key": "prompts", "name": "提示词库", "desc": "内置 + 自定义模板"},
            {"key": "research", "name": "深度研究", "desc": "搜索→抓取→综合报告"},
        ],
        "tool_count": len(TOOLS), "agent_tool_count": len(AGENT_TOOLS),
        "prompt_count": len(BUILTIN_PROMPTS),
    }


def overview() -> dict:
    """聚合网页端「状态/看板」同款数据，形成服务器屋顶级总览。"""
    try:
        import metrics
        m = metrics.snapshot() if hasattr(metrics, "snapshot") else {}
    except Exception:
        m = {}
    try:
        cs = ai.cache_stats()
    except Exception:
        cs = {}
    try:
        rank = ai.model_ranking()
    except Exception:
        rank = []
    return {
        "version": cfg.VERSION,
        "uptime_s": int(time.time() - cfg.START_TIME),
        "core_model": ai.core_model(),
        "last_used": ai.LAST_USED,
        "backends_total": len(rank),
        "backends_ok": sum(1 for x in rank if x.get("ok")),
        "top_models": rank[:5],
        "cache": cs,
        "memory_items": len(memory_list(500)),
        "prompts": len(prompts_list()),
        "knowledge_docs": len(knowledge.list_docs()) if hasattr(knowledge, "list_docs") else None,
        "metrics": m,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
