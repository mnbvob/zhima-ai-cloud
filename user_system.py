# -*- coding: utf-8 -*-
"""
芝麻锤 · 用户系统与实用工具
========================
包含：每日签到 / 积分 / 等级 / 排行榜（JSON 持久化）、抽奖、计算器、抽签（今日宜忌）、
      真心话大冒险、段子、冷知识。全部纯本地、无需联网、毫秒级响应。

设计：
  - 积分/签到数据持久化到 user_data.json（重启不丢），其余内容为内置题库
  - 每个函数签名 (text, st, ctx) -> str|None；不匹配返回 None 交回 AI
  - 状态 st 为会话私有字典；ctx 含 openid 用于积分归属
"""

import json
import os
import re
import random
import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "user_data.json")

# 等级阈值（积分）与名称
_LEVELS = [(0, "萌新"), (50, "常客"), (200, "活跃"), (500, "铁粉"),
           (1200, "元老"), (3000, "传说")]


def _load():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save(db):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _get(db, openid):
    return db.setdefault(openid, {"points": 0, "last_sign": "", "sign_streak": 0, "total_sign": 0})


def level_info(points):
    lvl, name = 1, _LEVELS[0][1]
    for th, nm in _LEVELS:
        if points >= th:
            lvl, name = th, nm
    # 用等级序号而非阈值作为 lvl
    rank = sum(1 for th, _ in _LEVELS if points >= th)
    return rank, name


def add_points(openid, n):
    """给某用户加/减积分（持久化）。"""
    db = _load()
    u = _get(db, openid)
    u["points"] = max(0, u["points"] + n)
    _save(db)
    return u["points"]


# ===================== 每日签到 =====================
def sign_in(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(签到|打卡|每日|签个到|sign)", t):
        return None
    openid = (ctx or {}).get("openid", "anon")
    db = _load()
    u = _get(db, openid)
    today = datetime.date.today().isoformat()
    if u["last_sign"] == today:
        rank, name = level_info(u["points"])
        return (f"✅ 你今天已经签到过啦～\n当前积分：{u['points']}（{name}·Lv{rank}）"
                f"\n连续签到：{u['sign_streak']} 天")
    # 连续天数：昨天签过则 +1，否则重置为 1
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    u["sign_streak"] = u["sign_streak"] + 1 if u["last_sign"] == yesterday else 1
    bonus = 5 + min(u["sign_streak"], 10)  # 连续签到额外奖励，封顶 +15
    u["points"] += bonus
    u["last_sign"] = today
    u["total_sign"] += 1
    _save(db)
    rank, name = level_info(u["points"])
    return (f"📅 签到成功！+{bonus} 积分（连续 {u['sign_streak']} 天）\n"
            f"当前积分：{u['points']}（{name}·Lv{rank}）")


# ===================== 积分 / 等级查询 =====================
def my_status(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(我的积分|积分|等级|我的等级|我多少分|rank|level|我的状态)", t):
        return None
    openid = (ctx or {}).get("openid", "anon")
    u = _get(_load(), openid)
    rank, name = level_info(u["points"])
    return (f"🏅 你的资料\n· 积分：{u['points']}\n· 等级：{name}（Lv{rank}）\n"
            f"· 连续签到：{u['sign_streak']} 天　累计签到：{u['total_sign']} 天\n"
            f"· 发「签到」每天领积分，发「抽奖」用积分试手气")


# ===================== 排行榜 =====================
def leaderboard(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(排行榜|排名|榜单|富豪榜|积分榜|leaderboard| rank)", t):
        return None
    db = _load()
    items = sorted(db.items(), key=lambda kv: kv[1].get("points", 0), reverse=True)[:10]
    if not items:
        return "📊 排行榜还空空如也，快来「签到」攒积分当第一名！"
    lines = ["📊 积分排行榜 TOP10："]
    for i, (oid, u) in enumerate(items, 1):
        rank, name = level_info(u.get("points", 0))
        short = ("你" if oid == (ctx or {}).get("openid") else oid[-6:])
        lines.append(f"{i}. {short} —— {u.get('points',0)} 分（{name}）")
    return "\n".join(lines)


# ===================== 抽奖 =====================
_LUCKY = [
    (40, "谢谢参与，再来一次～"),
    (25, "🎉 小奖！+20 积分"),
    (15, "🎉 中奖！+50 积分"),
    (10, "💎 大奖！+100 积分"),
    (7, "🍀 运气爆棚！+200 积分"),
    (3, "👑 超级欧皇！+500 积分"),
]


def lottery(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(抽奖|抽一下|试试手气|lottery|运气测试)", t):
        return None
    openid = (ctx or {}).get("openid", "anon")
    u = _get(_load(), openid)
    if u["points"] < 10:
        return "🎰 抽奖需要 10 积分，先去「签到」攒点积分吧～"
    add_points(openid, -10)
    r = random.randint(1, 100)
    acc = 0
    for prob, desc in _LUCKY:
        acc += prob
        if r <= acc:
            if "+" in desc:
                gain = int(re.search(r"\+(\d+)", desc).group(1))
                add_points(openid, gain)
                return f"🎰 抽奖结果：{desc}（已扣除 10 积分）"
            return f"🎰 抽奖结果：{desc}（已扣除 10 积分）"
    return "🎰 抽奖结果：谢谢参与～（已扣除 10 积分）"


# ===================== 计算器 =====================
def calculator(text, st, ctx):
    t = text.strip().lower()
    expr = None
    if t.startswith(("计算", "算一下", "算一算", "calc", "计算器")):
        expr = re.sub(r"^(计算|算一下|算一算|calc|计算器)\s*", "", text.strip())
    else:
        # 纯算式：仅数字与运算符，且含运算符、无中文
        if re.match(r"^[\d\s+\-*/().%]+$", text.strip()) and re.search(r"[+\-*/]", text):
            expr = text.strip()
    if expr is None:
        return None
    expr = expr.rstrip("=").strip()
    if re.search(r"[^0-9+\-*/().%\s]", expr):
        return "我只会算基本的 + - * / % 和括号哦～"
    try:
        val = eval(expr, {"__builtins__": {}}, {})
        if isinstance(val, float) and val.is_integer():
            val = int(val)
    except Exception:
        return "算式算不出来，检查一下写法～"
    return f"🧮 {expr} = {val}"


# ===================== 抽签（今日宜忌） =====================
_YI = ["宜表白", "宜摸鱼", "宜学习", "宜出门浪", "宜点奶茶", "宜搬砖", "宜发呆", "宜撸猫", "宜早睡", "宜剁手"]
_JI = ["忌内卷", "忌熬夜", "忌剁手", "忌生气", "忌拖延", "忌吃瓜", "忌摆烂", "忌加班", "忌emo", "忌赖床"]

_DRAW = [
    "🀄 上上签：今天诸事顺遂，放手去干！",
    "🀄 中签：平稳的一天，稳中求进。",
    "🀄 下下签：宜静不宜动，今天适合躺平回血。",
    "🀄 桃花签：今天人际关系棒，容易遇到贵人。",
    "🀄 财运签：小有偏财，但别冲动消费哦。",
]


def draw_activity(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(抽签|求签|今日宜忌|算一卦|测一测|运势|luck|占卜)", t):
        return None
    if re.search(r"运势|运气|lucky", t):  # 运势交给 fortune 游戏处理，不冲突
        return None
    return (f"{random.choice(_DRAW)}\n🟢 今日{random.choice(_YI)}\n🔴 今日{random.choice(_JI)}")


# ===================== 真心话大冒险 =====================
_TRUTHS = [
    "你最近一次偷偷脸红是因为什么？",
    "你手机里最舍不得删的一张照片是什么？",
    "说一个你从没告诉过别人的小秘密（安全的那种）。",
    "你做过最尴尬的事是什么？",
    "你暗恋过谁？（可以说类型，不用说名字）",
    "如果明天不用上班/上学，你最想干什么？",
]
_DARES = [
    "用一句话夸夸群里最活跃的这个人（或你身边的一个人）。",
    "发一个你觉得超好笑的表情包/emoji 组合。",
    "模仿一种动物的叫声，发文字描述也行。",
    "给最近联系的一个朋友发句『突然想你了』。",
    "用三个词形容你现在的自己。",
    "现学现卖，说一句绕口令。",
]


def truth_dare(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(真心话|大冒险|大冒险|truth|dare|聚会游戏)", t):
        return None
    if "大冒险" in t or "dare" in t:
        return f"🎲 大冒险：{random.choice(_DARES)}"
    if "真心话" in t or "truth" in t:
        return f"💭 真心话：{random.choice(_TRUTHS)}"
    return f"🎭 真心话大冒险：\n💭 真心话：{random.choice(_TRUTHS)}\n🎲 大冒险：{random.choice(_DARES)}"


# ===================== 段子（冷笑话） =====================
_JOKES = [
    "为什么数学书总是很忧郁？——因为它有太多『问题』。",
    "我问我的钱包：『你有多少钱？』钱包说：『我连零点零零都没有。』",
    "有一天，0 碰见 8，0 说：『胖就胖呗，还系什么腰带。』",
    "小明上课睡觉，老师叫醒他说：『你怎么睡着了？』小明：『我在梦里去上学了，比这儿快。』",
    "为什么企鹅只穿黑白衣服？——因为彩色洗衣费太贵了。",
    "我妈说我是捡来的，我问在哪捡的，她说：『垃圾堆。』我说难怪我这么能装。",
    "薯片：我脆。饼干：我脆。我：我……我也脆（钱包）。",
    "医生：你平时多喝水吗？我：不喝，我怕水费。",
]


def joke(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(段子|笑话|冷笑话|讲个笑话|搞笑|joke|笑一个)", t):
        return None
    return f"😂 {random.choice(_JOKES)}"


# ===================== 冷知识 =====================
_FACTS = [
    "蜂蜜永远不会变质，考古发现过三千多年前的可食用蜂蜜。",
    "章鱼有三颗心脏，而且血液是蓝色的。",
    "香蕉是浆果，而草莓并不是真正的浆果。",
    "人类和香蕉共享约 60% 的 DNA。",
    "一只蜗牛可以睡上三年。",
    "大象其实不会跳。",
    "金星上的一天比它的一年还长。",
    "猫的呼噜声频率有助于骨头愈合。",
]


def fact(text, st, ctx):
    t = text.strip().lower()
    if not re.search(r"(冷知识|小知识|科普|知道吗|冷门|facts|涨知识)", t):
        return None
    return f"🧠 冷知识：{random.choice(_FACTS)}"


# ===================== 统一分发 =====================
def match_system(text, session, ctx=None):
    """识别用户系统/工具指令，命中返回回复文本，否则返回 None（交回 AI）。"""
    key = getattr(session, "key", "default")
    # 各函数共享一个按会话隔离的状态字典
    shared = _STATE.setdefault(key, {})
    for fn in (sign_in, my_status, leaderboard, lottery, calculator,
               draw_activity, truth_dare, joke, fact):
        r = fn(text, shared, ctx)
        if r is not None:
            return r
    return None


_STATE = {}


# ===================== 长期记忆（按用户持久化） =====================
def _mem(db, openid):
    return db.setdefault("memory", {}).setdefault(openid, [])


def remember_fact(openid, fact):
    """记住一条关于用户的事实，返回确认文本。"""
    db = _load()
    mem = _mem(db, openid)
    fact = fact.strip().strip("。").strip()
    if not fact:
        return "没记住任何内容哦～"
    # 去重（同一句不重复存）
    if not any(fact in m or m in fact for m in mem):
        mem.append(fact)
        if len(mem) > 50:
            mem.pop(0)
        _save(db)
    return f"📝 已记住：{fact}"


def recall_memory(openid):
    db = _load()
    mem = _mem(db, openid)
    if not mem:
        return "🧠 我还没记住关于你的事。发「记住 XXX」让我记住吧～"
    return "🧠 我记得关于你的：\n" + "\n".join(f"· {m}" for m in mem)


def forget_memory(openid, kw):
    db = _load()
    mem = _mem(db, openid)
    if not mem:
        return "🧠 暂时没有可忘记的内容。"
    kw = kw.strip()
    before = len(mem)
    if kw:
        mem[:] = [m for m in mem if kw not in m]
    else:
        mem.clear()
    _save(db)
    removed = before - len(mem)
    return f"🧹 已忘记 {removed} 条" + (f"（含「{kw}」）" if kw else "")


def query_memory(openid, text):
    """自然语言查记忆：『我的昵称是什么』『我是谁』『你知道我几岁吗』等。
    只在确实存有一条相关记忆时返回，否则交回 AI，避免误吞闲聊。"""
    db = _load()
    mem = _mem(db, openid)
    if not mem:
        return None
    m = re.search(r"我的(.+?)(?:是|叫|叫什么|是什么|是谁|多少|几)|你知道我(.+?)吗|我是谁|我叫什么", text)
    if not m:
        return None
    kw = (m.group(1) or m.group(2) or "").strip("什么谁叫吗的是 的")
    if not kw:                      # 如「我是谁」「我叫什么」→ 回忆全部
        return recall_memory(openid)
    hits = [x for x in mem if kw in x]
    if hits:
        return "🧠 " + "；".join(hits)
    return None                     # 记忆里没有这条 → 交 AI


def match_memory(text, ctx):
    """记忆指令：记住 / 回忆 / 忘记 / 自然语言查询。命中返回文本，否则 None。"""
    openid = (ctx or {}).get("openid", "default")
    t = text.strip()
    tl = t.lower()
    if tl in ("记住", "记一下", "记下") or t.startswith(("记住", "记一下", "记下", "我记得", "你知道", "我是", "我叫", "我的名字")):
        # 提取事实
        for p in ("记住", "记一下", "记下", "我记得", "你知道", "我是", "我叫", "我的名字是", "我的名字"):
            if t.startswith(p):
                fact = t[len(p):].strip("：: ，。")
                if fact:
                    return remember_fact(openid, fact)
        return "想让我记住什么？例如「记住 我喜欢吃辣」"
    if tl in ("回忆", "我的记忆", "你还记得我吗", "你还记得吗") or t.startswith(("回忆", "我的记忆", "你还记得")):
        return recall_memory(openid)
    if tl in ("忘记", "忘掉", "清空记忆", "删除记忆") or t.startswith(("忘记", "忘掉", "清空记忆", "删除记忆")):
        kw = t.lstrip("忘记掉清空除记忆").strip("：: ，。")
        return forget_memory(openid, kw)
    # 自然语言查询：『我的昵称是什么』等（仅在命中记忆时返回）
    q = query_memory(openid, t)
    if q is not None:
        return q
    return None

