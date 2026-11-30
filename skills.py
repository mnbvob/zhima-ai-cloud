#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 技能中枢（可执行工具集）
====================================
让 AI 从「只会说」升级为「能做事」：把用户意图路由到一个真实可执行的本地工具，
拿到确定性的结果后再交给大模型组织语言。全部工具零依赖、零 Key、离线可用（联网搜索除外）。

设计原则：
  1) 工具结果必须由代码算出，绝不交给模型「自由发挥」，避免算错/编造；
  2) 任何工具异常都返回可读文本，绝不抛到上层把聊天搞崩；
  3) 意图识别只用高置信度规则，识别不出就返回 None，交回普通聊天管道，不干扰既有指令。
"""
import ast
import hashlib
import json
import math
import operator
import os
import random
import re
import time
import logging

log = logging.getLogger("zhima.skills")

# ===================== 技能元信息（供前端面板 /api/skills 渲染） =====================
SKILLS = [
    {"id": "calc", "icon": "🧮", "name": "精确计算", "desc": "四则运算、幂、括号，用 AST 安全求值，不会算错",
     "example": "算一下 (128*37+4096)/8", "hint": "算一下 / 计算 / = 开头的算式"},
    {"id": "search", "icon": "🔍", "name": "联网搜索", "desc": "实时检索网页并摘要，回答时效性问题",
     "example": "搜索 2026 年国内可用的免费容器平台", "hint": "搜索 / 查一下 / 帮我查"},
    {"id": "time", "icon": "🕐", "name": "时间日期", "desc": "当前日期、星期、北京时间，回答「几点了」",
     "example": "现在几点？今天星期几", "hint": "几点 / 几号 / 星期几 / 今天日期"},
    {"id": "convert", "icon": "📐", "name": "单位换算", "desc": "长度/重量/温度/存储单位互换",
     "example": "换算 100 华氏度是多少摄氏度", "hint": "换算 / 等于多少 / 转成"},
    {"id": "random", "icon": "🎲", "name": "抽签随机", "desc": "抛硬币、掷骰子、抽签、生成随机数",
     "example": "帮我从 张三,李四,王五 里抽一个", "hint": "抽签 / 抛硬币 / 掷骰子 / 随机数"},
    {"id": "status", "icon": "📊", "name": "系统体检", "desc": "当前核心模型、各后端在线率、运行时长",
     "example": "查看系统状态", "hint": "状态 / 体检 / 核心模型 / 哪个模型"},
    {"id": "game", "icon": "🎮", "name": "生成小游戏", "desc": "一句话生成可玩网页游戏，秒开即玩",
     "example": "做个打地鼠游戏", "hint": "做个…游戏 / 生成…游戏"},
    # v5.9 新增：把「AI 能力」封装成可单独调用、可组合的技能
    {"id": "translate", "icon": "🌐", "name": "AI 翻译官", "desc": "中英互译与多语翻译，忠实原意、只给译文",
     "example": "/translate 把「芝麻锤很好用」翻译成英文", "hint": "/translate 内容（或「翻译」开头的对话）"},
    {"id": "encode", "icon": "🔐", "name": "编码解码", "desc": "Base64 / URL 编解码、MD5、SHA256、进制转换",
     "example": "base64 编码 芝麻锤", "hint": "base64 / url编码 / md5 / sha256 / 进制"},
    {"id": "text", "icon": "📝", "name": "文本工具箱", "desc": "字数统计、按行去重、大小写、全半角、提取链接邮箱",
     "example": "字数统计 芝麻锤是一个网站", "hint": "字数统计 / 去重 / 大写 / 提取链接"},
    {"id": "weather", "icon": "🌤️", "name": "天气查询", "desc": "查询城市实时天气（联网，失败时优雅降级）",
     "example": "/weather 北京", "hint": "/weather 城市（仅显式调用，避免误判聊天）"},
]


def list_skills():
    return {"skills": SKILLS, "count": len(SKILLS)}


# ===================== 工具 1：安全算术 =====================
_ALLOWED_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_ALLOWED_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _safe_eval(node):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BIN:
        a, b = _safe_eval(node.left), _safe_eval(node.right)
        if type(node.op) is ast.Pow and (abs(b) > 64 or abs(a) > 1e12):
            raise ValueError("幂运算过大")
        return _ALLOWED_BIN[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARY:
        return _ALLOWED_UNARY[type(node.op)](_safe_eval(node.operand))
    raise ValueError("含不支持的表达式")


def _format_num(v):
    if isinstance(v, float):
        if not math.isfinite(v):
            return "（结果超出可表示范围）"
        if abs(v - round(v)) < 1e-10:
            return str(int(round(v)))
        return f"{v:.10g}"
    return str(v)


def skill_calc(expr):
    expr = (expr or "").strip()
    # 中文运算符归一化；全角数字/符号归一化
    expr = expr.replace("×", "*").replace("÷", "/").replace("－", "-").replace("＋", "+")
    expr = expr.replace("（", "(").replace("）", ")").replace("^", "**")
    expr = "".join(chr(ord(c) - 0xFEE0) if 0xFF10 <= ord(c) <= 0xFF19 else c for c in expr)
    expr = re.sub(r"\s+", "", expr)
    # 去掉「算一下/计算/=」等前缀与结尾问号
    expr = re.sub(r"^(算一下|算一算|计算|算|等于|求解|请问)?", "", expr).rstrip("=?？")
    if not expr:
        return {"ok": False, "text": "给我一个算式吧，例如：`算一下 (128*37+4096)/8`"}
    if len(expr) > 200:
        return {"ok": False, "text": "算式太长了，简化一下再给我～"}
    if not re.fullmatch(r"[0-9.+\-*/%()eE ]+", expr):
        return {"ok": False, "text": f"这个我没法按算式解析：`{expr[:60]}`（只支持数字与 + - * / % ** 括号）"}
    try:
        val = _safe_eval(ast.parse(expr, mode="eval"))
        return {"ok": True, "text": f"`{expr}` = **{_format_num(val)}**", "value": val}
    except ZeroDivisionError:
        return {"ok": False, "text": "除数不能为 0 哦"}
    except Exception as e:
        return {"ok": False, "text": f"算式没算出来：{e}"}


# ===================== 工具 2：联网搜索 =====================
def skill_search(query):
    q = re.sub(r"^(搜索|搜一下|查一下|查查|帮我查|检索|搜|查)\s*[:：,，]?\s*", "", (query or "").strip())
    q = q.rstrip("?？。")
    if not q:
        return {"ok": False, "text": "想搜什么？例如：`搜索 国内免费容器平台`"}
    try:
        import search as web
        raw = web.search(q, num=5)
        if not raw:
            return {"ok": False, "text": f"联网搜索「{q}」暂时没拿到结果（网络波动），稍后再试～"}
        lines = [f"🔍 **联网搜索：{q}**", ""]
        for i, r in enumerate(raw, 1):
            title = (r.get("title") or "").strip()
            snip = (r.get("snippet") or "").strip()
            url = (r.get("url") or "").strip()
            lines.append(f"**{i}. {title}**")
            if snip:
                lines.append(f"   {snip[:180]}")
            if url and url.startswith("http"):
                lines.append(f"   [查看原文]({url})")
        return {"ok": True, "text": "\n".join(lines), "query": q, "items": raw}
    except Exception as e:
        return {"ok": False, "text": f"联网搜索出错：{e}"}


# ===================== 工具 3：时间日期 =====================
def skill_time(_arg=""):
    # 服务端按北京时间（UTC+8）输出，与用户所在时区一致
    t = time.time() + 8 * 3600
    lt = time.gmtime(t)
    week = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"][lt.tm_wday]
    return {"ok": True, "text":
            f"🕐 现在是**北京时间 {lt.tm_year} 年 {lt.tm_mon} 月 {lt.tm_mday} 日 "
            f"{lt.tm_hour:02d}:{lt.tm_min:02d}:{lt.tm_sec:02d}，{week}**",
            "ts": int(time.time())}


# ===================== 工具 4：单位换算 =====================
_UNITS = {
    # 类别: {别名: (换算到基准的系数, 偏移)}
    "length": {"mm": 0.001, "毫米": 0.001, "cm": 0.01, "厘米": 0.01, "m": 1.0, "米": 1.0,
               "km": 1000.0, "千米": 1000.0, "公里": 1000.0, "里": 500.0,
               "in": 0.0254, "英寸": 0.0254, "ft": 0.3048, "英尺": 0.3048,
               "mile": 1609.344, "英里": 1609.344, "海里": 1852.0},
    "weight": {"mg": 1e-6, "毫克": 1e-6, "g": 0.001, "克": 0.001, "kg": 1.0, "千克": 1.0,
               "公斤": 1.0, "斤": 0.5, "两": 0.05, "t": 1000.0, "吨": 1000.0,
               "lb": 0.45359237, "磅": 0.45359237, "oz": 0.0283495231, "盎司": 0.0283495231},
    "data": {"b": 1.0, "bit": 1.0, "B": 8.0, "byte": 8.0, "字节": 8.0,
             "kb": 8000.0, "KB": 8000.0, "mb": 8e6, "MB": 8e6,
             "gb": 8e9, "GB": 8e9, "tb": 8e12, "TB": 8e12},
}
_TEMP_ALIAS = {"c": "c", "℃": "c", "摄氏度": "c", "摄氏": "c", "°c": "c",
               "f": "f", "℉": "f", "华氏度": "f", "华氏": "f", "°f": "f",
               "k": "k", "开尔文": "k", "K": "k"}


def skill_convert(text):
    s = (text or "").strip()
    # 温度：100 华氏度 / 100f → 摄氏度
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(华氏度|华氏|摄氏度|摄氏|℉|℃|°?[fFcCkK])(?![a-zA-Z])", s)
    if m:
        v = float(m.group(1))
        u = _TEMP_ALIAS.get(m.group(2).lower(), m.group(2).lower())
        if u == "f":
            c = (v - 32) * 5 / 9
            return {"ok": True, "text": f"🌡️ {_format_num(v)} ℉ = **{_format_num(round(c, 4))} ℃**（摄氏度）"}
        if u == "c":
            f = v * 9 / 5 + 32
            return {"ok": True, "text": f"🌡️ {_format_num(v)} ℃ = **{_format_num(round(f, 4))} ℉**（华氏度）"}
        if u == "k":
            return {"ok": True, "text": f"🌡️ {_format_num(v)} K = **{_format_num(round(v - 273.15, 4))} ℃**"}
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*([A-Za-z一-龥°]+)\s*(?:换算成|转换为|转成|等于|换算|换|是|→|=>|to)\s*(?:多少)?\s*([A-Za-z一-龥°]+)", s)
    if not m:
        return {"ok": False, "text": "换算格式例如：`10 公里等于多少英里`、`100 斤换算成 kg`、`100 华氏度`"}
    v, a, b = float(m.group(1)), m.group(2).lower(), m.group(3).lower().rstrip("?？")
    for units in _UNITS.values():
        if a in units and b in units:
            res = v * units[a] / units[b]
            return {"ok": True, "text": f"📐 {_format_num(v)} {m.group(2)} = **{_format_num(round(res, 8))} {m.group(3)}**"}
    return {"ok": False, "text": f"暂不支持 `{m.group(2)}` → `{m.group(3)}`；支持长度/重量/存储/温度"}


# ===================== 工具 5：抽签随机 =====================
def skill_random(text):
    s = (text or "").strip()
    if "硬币" in s:
        return {"ok": True, "text": f"🪙 抛硬币：**{'正面' if random.getrandbits(1) else '反面'}**"}
    m = re.search(r"(\d+)\s*(?:面)?骰子|掷\s*(\d+)\s*面|d(\d+)", s, re.I)
    if "骰" in s or m:
        sides = int(next((g for g in (m.groups() if m else ()) if g), 6))
        sides = max(2, min(sides, 1000))
        return {"ok": True, "text": f"🎲 掷 {sides} 面骰子：**{random.randint(1, sides)}**"}
    m = re.search(r"(\d+)\s*(?:到|-|~|～)\s*(\d+)\s*(?:之间)?(?:的)?随机数", s)
    if m:
        lo, hi = sorted([int(m.group(1)), int(m.group(2))])
        return {"ok": True, "text": f"🎲 {lo}~{hi} 随机数：**{random.randint(lo, hi)}**"}
    # 抽签：从逗号/空格分隔的候选里抽
    cleaned = re.sub(r"^(帮我|请|从|在|抽签|抽一个|抽|随机选|选一个|随机抽)\s*", "", s)
    cleaned = re.sub(r"(里|中|里面|之间)\s*(抽|选|随机抽|随机选)?\s*(一个|一位|一个出来)?\s*$", "", cleaned)
    parts = [p.strip() for p in re.split(r"[,，、\s]+", cleaned) if p.strip()]
    parts = [p for p in parts if p not in ("抽签", "抽一个", "随机", "一个")]
    if len(parts) >= 2:
        pick = random.choice(parts)
        return {"ok": True, "text": f"🎯 候选：{'、'.join(parts)}\n\n**抽中：{pick}**"}
    return {"ok": False, "text": "可以这样：`抛硬币`、`掷 20 面骰子`、`1 到 100 的随机数`、`从 张三,李四,王五 里抽一个`"}


# ===================== 工具 6：系统体检 =====================
def skill_status(_arg=""):
    try:
        import ai
        import config as cfg
        core = ai.core_model()
        rank = ai.model_ranking()[:5]
        ok_cnt = sum(1 for r in rank if r.get("ok"))
        lines = [f"📊 **芝麻锤系统体检 · {cfg.VERSION}**", ""]
        if core:
            lines.append(f"- 🚀 当前核心模型：**{core['name']}**（{core['score']} 分，{'免费' if core.get('free') else '需 Key'}）")
        else:
            lines.append("- ⚠️ 暂无已评分模型，正在自动探测中")
        lines.append(f"- ✅ 排名前 5 中在线：**{ok_cnt}/5**")
        lines.append("- 📈 模型排名：" + " · ".join(f"{r['rank']}.{r['name']}({r['score']})" for r in rank))
        lines.append("- ⚡ 已启用技能：" + str(len(SKILLS)) + " 项")
        try:
            import sessions
            lines.append("- 🧠 已保存会话：" + str(len(sessions.list_sessions())) + " 个")
        except Exception:
            pass
        return {"ok": True, "text": "\n".join(lines)}
    except Exception as e:
        return {"ok": False, "text": f"状态读取失败：{e}"}


# ===================== 工具 7：生成小游戏 =====================
async def skill_game(text):
    prompt = re.sub(r"^(做|写|生成|编|开发|给我|来|整|搞|弄|玩个|来个|要个)\s*(个|一|一个|款|个网页)?\s*", "", (text or "").strip())
    prompt = re.sub(r"(的游戏|小游戏|网页游戏|html游戏|代码|h5)$", "", prompt).strip() or "休闲小游戏"
    try:
        import codegame
        g = await codegame.make_game(prompt, user="skill")
        return {"ok": True, "text":
                f"🎮 已生成 **{g['title']}**（{g.get('engine', 'template')} 引擎）\n\n"
                f"▶ 打开即玩：[{g['title']}]({g['url']})",
                "game": g}
    except Exception as e:
        return {"ok": False, "text": f"游戏生成失败：{e}"}


# ===================== v5.9 工具 8：AI 翻译官 =====================
async def skill_translate(text):
    """把「翻译」封装成可单独调用的技能（带专业提示词 + 结果缓存）。
    注意：聊天里以「翻译…」开头的自然语言仍走 bot.match_ai_command 的成熟管道，
    本技能只在显式 /translate 或技能面板调用，避免破坏既有已验证行为。"""
    s = re.sub(r"^[/@](translate|翻译)\s*[:：]?\s*", "", (text or "").strip()).strip()
    if not s:
        return {"ok": False, "text": "用法：`/translate 把「芝麻锤很好用」翻译成英文`"}
    sys_p = ("你是专业翻译。判断原文语言，按用户要求译为目标语言（未指定则中英互译）。"
             "忠实原意、保留语气与专有名词，只输出译文，不加解释、不加引号。")
    try:
        import ai
        out = await ai.call_ai(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": s}],
            task="translate", use_cache=True, budget=45)
        out = (out or "").strip()
        if not out:
            return {"ok": False, "text": "模型这次没返回译文，稍后再试～"}
        return {"ok": True, "text": f"🌐 **译文**\n\n{out}", "translated": out}
    except Exception as e:
        log.warning("翻译技能失败: %s", e)
        return {"ok": False, "text": f"翻译暂时没成功（{type(e).__name__}），可以直接在聊天里说「翻译 …」再试～"}


# ===================== v5.9 工具 9：编码解码 =====================
def skill_encode(text):
    """Base64 / URL 编解码、MD5 / SHA256、进制转换。全部由标准库算出，确定性。"""
    import base64
    import hashlib
    import urllib.parse
    s = (text or "").strip()
    low = s.lower()

    def take(pattern):
        m = re.match(pattern, s, re.I | re.S)
        return (m.group(1).strip() if m else None)

    v = take(r"^(?:base64\s*编码|b64\s*编码|base64\s*encode|编码)\s*[:：]?\s*(.+)$")
    if v is not None:
        return {"ok": True, "text": f"🔐 Base64 编码\n\n`{base64.b64encode(v.encode('utf-8')).decode()}`"}
    v = take(r"^(?:base64\s*解码|b64\s*解码|base64\s*decode|解码)\s*[:：]?\s*(.+)$")
    if v is not None:
        try:
            dec = base64.b64decode(v, validate=True).decode("utf-8")
            return {"ok": True, "text": f"🔐 Base64 解码\n\n`{dec[:500]}`"}
        except Exception as e:
            return {"ok": False, "text": f"这不是合法的 Base64：`{str(e)[:50]}`"}
    v = take(r"^(?:url\s*编码|urlencode|网址编码)\s*[:：]?\s*(.+)$")
    if v is not None:
        return {"ok": True, "text": f"🔐 URL 编码\n\n`{urllib.parse.quote(v, safe='')}`"}
    v = take(r"^(?:url\s*解码|urldecode|网址解码)\s*[:：]?\s*(.+)$")
    if v is not None:
        return {"ok": True, "text": f"🔐 URL 解码\n\n`{urllib.parse.unquote(v)[:500]}`"}
    m = re.match(r"^(md5|sha1|sha256|摘要)\s*[:：]?\s*(.+)$", s, re.I | re.S)
    if m:
        algo = m.group(1).lower()
        raw = m.group(2).strip().encode("utf-8")
        fn = {"md5": hashlib.md5, "sha1": hashlib.sha1, "sha256": hashlib.sha256,
              "摘要": hashlib.sha256}.get(algo, hashlib.sha256)
        return {"ok": True, "text": f"🔐 {algo.upper()} 摘要\n\n`{fn(raw).hexdigest()}`"}
    m = re.match(r"^(?:进制|转换进制|convert)\s+(\d+)\s*(?:转|转换成|到|to)\s*"
                 r"(2|8|16|二|八|十六|二进制|八进制|十六进制)(?:\s*进制)?$", s, re.I)
    if m:
        num, base = int(m.group(1)), {"2": 2, "8": 8, "16": 16, "二": 2, "八": 8, "十六": 16,
                                     "二进制": 2, "八进制": 8, "十六进制": 16}.get(m.group(2), 16)
        out = {2: bin, 8: oct, 16: hex}[base](num)
        return {"ok": True, "text": f"🔐 进制转换：{num} → {base} 进制\n\n`{out}`"}
    m = re.match(r"^(hex|bin|oct)\s+(\d+)$", low)
    if m:
        num = int(m.group(2))
        return {"ok": True, "text": f"🔐 `{num}` → `{ {'hex': hex, 'bin': bin, 'oct': oct}[m.group(1)](num) }`"}
    return {"ok": False, "text":
            "🔐 编码解码用法：\n\n"
            "- `base64 编码 芝麻锤` / `base64 解码 6Iqd6bq76ZSk`\n"
            "- `url 编码 芝麻锤 AI` / `url 解码 ...`\n"
            "- `md5 芝麻锤` / `sha256 芝麻锤`\n"
            "- `进制 255 转 16` / `hex 255` / `bin 10`"}


# ===================== v5.9 工具 10：文本工具箱 =====================
def skill_text(text):
    """字数统计 / 按行去重 / 大小写 / 全半角 / 提取链接邮箱 / 反转。确定性。"""
    s = (text or "").strip()

    def take(pattern):
        m = re.match(pattern, s, re.I | re.S)
        return (m.group(1).strip() if m else None)

    v = take(r"^(?:字数统计|统计字数|字符统计|字数|count)\s*[:：]?\s*(.*)$")
    if v is not None:
        if not v:
            return {"ok": False, "text": "给我一段文本吧：`字数统计 芝麻锤是一个网站`"}
        zh = len(re.findall(r"[\u4e00-\u9fff]", v))
        en = len(re.findall(r"[A-Za-z]+", v))
        lines = len(v.splitlines())
        no_ws = len(re.sub(r"\s+", "", v))
        return {"ok": True, "text":
                f"📝 **文本统计**\n\n- 总字符：**{len(v)}**\n- 不含空白：**{no_ws}**\n"
                f"- 汉字：**{zh}**\n- 英文单词：**{en}**\n- 行数：**{lines}**"}
    v = take(r"^(?:按行去重|行去重|去重|dedupe)\s*[:：]?\s*(.*)$")
    if v is not None:
        if not v:
            return {"ok": False, "text": "给我几行文本吧（换行分隔）：`去重 苹果\\n香蕉\\n苹果`"}
        seen, out = set(), []
        for ln in v.splitlines():
            if ln.strip() and ln.strip() not in seen:
                seen.add(ln.strip()); out.append(ln.strip())
        return {"ok": True, "text": f"📝 去重后 **{len(out)}** 行（原 {len(v.splitlines())} 行）：\n\n" +
                "\n".join(f"- {x}" for x in out[:60])}
    v = take(r"^(?:转大写|大写|uppercase|upper)\s*[:：]?\s*(.*)$")
    if v is not None:
        return {"ok": True, "text": f"📝 大写\n\n`{v.upper()[:800]}`"}
    v = take(r"^(?:转小写|小写|lowercase|lower)\s*[:：]?\s*(.*)$")
    if v is not None:
        return {"ok": True, "text": f"📝 小写\n\n`{v.lower()[:800]}`"}
    v = take(r"^(?:全角转半角|转半角|半角|tohalf)\s*[:：]?\s*(.*)$")
    if v is not None:
        conv = "".join(chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else
                       (" " if c == "\u3000" else c) for c in v)
        return {"ok": True, "text": f"📝 半角\n\n`{conv[:800]}`"}
    v = take(r"^(?:提取链接|找链接|urls?)\s*[:：]?\s*(.*)$")
    if v is not None:
        urls = re.findall(r"https?://[^\s<>()\"']+", v or "")
        return {"ok": True, "text": ("📝 找到 **%d** 个链接：\n\n" % len(urls)) +
                "\n".join(f"- {u}" for u in urls[:30]) if urls else "没找到 http(s) 链接"}
    v = take(r"^(?:提取邮箱|找邮箱|emails?)\s*[:：]?\s*(.*)$")
    if v is not None:
        mails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", v or "")
        return {"ok": True, "text": ("📝 找到 **%d** 个邮箱：\n\n" % len(mails)) +
                "\n".join(f"- {m}" for m in mails[:30]) if mails else "没找到邮箱地址"}
    v = take(r"^(?:反转|倒序|reverse)\s*[:：]?\s*(.*)$")
    if v is not None:
        return {"ok": True, "text": f"📝 反转\n\n`{v[::-1][:800]}`"}
    # 无动作词时默认给统计，保证面板「点卡片即出结果」
    if s and len(s) < 3000:
        zh = len(re.findall(r"[\u4e00-\u9fff]", s))
        return {"ok": True, "text":
                f"📝 **文本统计**（默认）\n\n- 总字符：**{len(s)}**\n- 汉字：**{zh}**\n"
                f"- 行数：**{len(s.splitlines())}**\n\n"
                "还支持：`去重 …` `大写 …` `全角转半角 …` `提取链接 …` `提取邮箱 …` `反转 …`"}
    return {"ok": False, "text": "📝 文本工具箱用法：`字数统计 …`、`去重 …`、`大写 …`、`全角转半角 …`、`提取链接 …`"}


# ===================== v5.9 工具 11：天气查询（优雅降级） =====================
def skill_weather(text):
    city = re.sub(r"^[/@](weather|天气)\s*[:：]?\s*", "", (text or "").strip()).strip()
    city = re.sub(r"(的)?(实时)?(天气|天气预报|预报|查询|查一下)$", "", city).strip()
    if not city:
        return {"ok": False, "text": "用法：`/weather 北京`（或「天气 上海」）"}
    if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z\s]{1,20}", city):
        return {"ok": False, "text": "城市名看起来不太对，例如：`/weather 北京`"}
    try:
        import httpx
        import urllib.parse
        url = "https://wttr.in/" + urllib.parse.quote(city) + "?format=j1"
        with httpx.Client(timeout=4.0, follow_redirects=True) as c:
            r = c.get(url, headers={"User-Agent": "curl/8.0"})
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        cur = (r.json().get("current_condition") or [{}])[0]
        desc = ((cur.get("weatherDesc") or [{}])[0].get("value") or "—").strip()
        temp = cur.get("temp_C", "?"); feel = cur.get("FeelsLikeC", "?")
        hum = cur.get("humidity", "?"); wind = cur.get("windspeedKmph", "?")
        return {"ok": True, "city": city, "text":
                f"🌤️ **{city} 实时天气**\n\n- 天气：**{desc}**\n- 气温：**{temp} ℃**（体感 {feel} ℃）\n"
                f"- 湿度：**{hum}%**\n- 风速：**{wind} km/h**\n\n数据来源：wttr.in"}
    except Exception as e:
        # 国内网络常访问不到 wttr.in，友好降级而不是报错/拖慢聊天
        return {"ok": True, "city": city, "degraded": True, "text":
                f"🌤️ 暂时没取到 **{city}** 的实时天气（{type(e).__name__}，多为网络受限）。\n\n"
                f"可以用「🔍 联网搜索」技能代替：`搜索 {city}今天天气`"}


# ===================== 意图识别 =====================
def detect(text):
    """命中返回 (skill_id, 原文)；否则 None（交回普通聊天，不干扰既有指令）。"""
    if not text:
        return None
    s = text.strip()
    low = s.lower()
    # 显式调用：/calc 1+1 或 @计算 1+1
    m = re.match(r"^[/@](calc|search|time|convert|random|status|game|translate|encode|text|weather|"
                 r"计算|搜索|时间|换算|抽签|状态|游戏|翻译|编码|文本|天气)\s*(.*)$", s, re.I)
    if m:
        alias = {"计算": "calc", "搜索": "search", "时间": "time", "换算": "convert",
                 "抽签": "random", "状态": "status", "游戏": "game", "翻译": "translate",
                 "编码": "encode", "文本": "text", "天气": "weather"}
        sid = alias.get(m.group(1).lower(), m.group(1).lower())
        return (sid, (m.group(2) or s))
    # 系统状态（放在游戏之前，避免「查看状态」被误判）
    if re.search(r"(系统状态|运行状态|体检|核心模型|哪个模型|模型排名|系统信息|服务状态)", s):
        return ("status", s)
    # 时间
    if re.search(r"(现在几点|几点了|当前时间|今天几号|今天日期|星期几|几月几号|今天周几|现在时间)", s):
        return ("time", s)
    # 换算（含温度）
    if re.search(r"(华氏|摄氏|\d\s*(公里|千米|英里|斤|公斤|磅|kg|km|mb|gb|tb|米|厘米|英寸|英尺)\s*(等于|换算|转成|是|到)|单位换算|换算成)", s, re.I):
        return ("convert", s)
    # 抽签随机（容忍「帮我抛个硬币」这类插入语）
    if re.search(r"(抛.{0,4}硬币|掷.{0,4}骰|骰子|抽签|随机数|随机抽|随机选|帮我抽|抽一个)", s):
        return ("random", s)
    # 联网搜索
    if re.match(r"^(搜索|搜一下|查一下|查查|帮我查|检索|搜)\b|^搜索|^查一下", s) or re.search(r"^(搜索|查一下|搜一下)\s*\S", s):
        return ("search", s)
    # v5.9：编码解码 / 文本工具箱（只认高置信动作词，避免抢走普通聊天）
    if re.match(r"^(base64|b64|url\s*编码|url\s*解码|url编码|url解码|md5|sha1|sha256|进制|hex\s+\d|bin\s+\d|oct\s+\d)", low) \
       or re.search(r"(base64\s*(编码|解码)|url\s*(编码|解码)|(md5|sha256|sha1)\s+\S|转\s*(2|8|16)\s*进制)", low):
        return ("encode", s)
    if re.match(r"^(字数统计|统计字数|字符统计|按行去重|行去重|去重|转大写|转小写|大写|小写|"
                r"全角转半角|转半角|提取链接|找链接|提取邮箱|找邮箱|反转|倒序)", s):
        return ("text", s)
    # 算术：以「算一下/计算」开头，或纯算式（含 = 结尾）
    if re.match(r"^(算一下|算一算|计算一下|计算|算|求解|请问)\s*[\d(（+\-]", s) or re.match(r"^[\d(（][\d\s.+\-*/%()（）×÷×^eE]+[=＝?？]?$", s):
        return ("calc", s)
    # 生成游戏（交给既有 _dispatch 更稳妥，这里仅作为技能面板/显式调用入口）
    if re.search(r"(做|写|生成|编|来)(个|一|一款|款)?[\u4e00-\u9fa5A-Za-z0-9\s]{0,12}(游戏|小游戏)", s):
        return ("game", s)
    return None


# ===================== 统一执行入口 =====================
async def run(skill_id, arg=""):
    """执行技能，统一返回 {ok, skill, text, ...}。绝不抛异常。"""
    sid = (skill_id or "").strip().lower()
    alias = {"计算": "calc", "搜索": "search", "时间": "time", "换算": "convert",
             "抽签": "random", "状态": "status", "游戏": "game"}
    sid = alias.get(sid, sid)
    try:
        if sid == "calc":
            r = skill_calc(arg)
        elif sid == "search":
            r = skill_search(arg)
        elif sid == "time":
            r = skill_time(arg)
        elif sid == "convert":
            r = skill_convert(arg)
        elif sid == "random":
            r = skill_random(arg)
        elif sid == "status":
            r = skill_status(arg)
        elif sid == "game":
            r = await skill_game(arg)
        elif sid == "translate":
            r = await skill_translate(arg)
        elif sid == "encode":
            r = skill_encode(arg)
        elif sid == "text":
            r = skill_text(arg)
        elif sid == "weather":
            r = skill_weather(arg)
        else:
            return {"ok": False, "skill": sid, "text": f"没有名为「{sid}」的技能，可用：{', '.join(s['id'] for s in SKILLS)}"}
    except Exception as e:
        log.warning("技能[%s]执行异常: %s", sid, e)
        return {"ok": False, "skill": sid, "text": f"技能执行出错：{e}"}
    r["skill"] = sid
    meta = next((s for s in SKILLS if s["id"] == sid), {})
    r["icon"] = meta.get("icon", "⚡")
    r["name"] = meta.get("name", sid)
    return r


async def auto_run(text):
    """聊天管道自动调用：命中技能则执行，否则返回 None。

    注意：game 交回 bot._dispatch 的成熟游戏管道（它生成的链接自带 sharecode 且文案完整），
    这里不抢，避免破坏线上已验证的游戏生成流程。面板里仍可显式调用 game 技能。
    """
    hit = detect(text)
    if not hit or hit[0] == "game":
        return None
    return await run(hit[0], hit[1])
