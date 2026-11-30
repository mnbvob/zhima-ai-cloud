# -*- coding: utf-8 -*-
"""
芝麻锤 · 文字小游戏模块
========================
设计原则：
  - 纯内存、毫秒级响应，**不调用任何 AI**（群聊里玩不能卡顿）
  - 状态按会话隔离（群聊 g{群id} / 私聊 u{用户id}），同一群友一起玩一局互不干扰
  - 每个游戏函数签名 (text, st, ctx) -> str|None；不匹配则返回 None，交回 AI 处理
  - st 是该会话的私有游戏状态字典（猜数字目标数 / 接龙当前词 / 当前急转弯等）
"""

import random
import re
import datetime

# ===================== 成语接龙词库 =====================
# 覆盖常见首字/尾字，保证接龙能连续玩几轮；库里没有的尾字有兜底提示。
_IDIOMS = [
    "一帆风顺", "一鸣惊人", "一心一意", "一举两得", "一目了然", "一丝不苟", "一诺千金", "一败涂地",
    "画龙点睛", "画蛇添足", "守株待兔", "亡羊补牢", "对牛弹琴", "井底之蛙", "杯弓蛇影", "狐假虎威",
    "叶公好龙", "掩耳盗铃", "滥竽充数", "自相矛盾", "刻舟求剑", "拔苗助长", "愚公移山", "精卫填海",
    "开天辟地", "八仙过海", "三顾茅庐", "草船借箭", "七上八下", "五光十色", "十全十美", "四面楚歌",
    "百发百中", "千军万马", "万无一失", "万众一心", "风和日丽", "春暖花开", "鸟语花香", "山清水秀",
    "水落石出", "水滴石穿", "火树银花", "风花雪月", "花好月圆", "月明星稀", "星罗棋布", "车水马龙",
    "龙飞凤舞", "龙争虎斗", "生龙活虎", "虎头蛇尾", "马到成功", "马革裹尸", "老马识途", "声东击西",
    "东施效颦", "南辕北辙", "北雁南飞", "飞蛾扑火", "火上浇油", "油嘴滑舌", "舌战群儒", "入木三分",
    "分秒必争", "争分夺秒", "秒变惊喜", "喜出望外", "外强中干", "干净利落", "落花流水", "水到渠成",
    "成竹在胸", "胸有成竹", "竹报平安", "安居乐业", "业精于勤", "勤能补拙", "拙嘴笨舌", "舌灿莲花",
    "花言巧语", "语重心长", "长篇大论", "论功行赏", "赏心悦目", "目瞪口呆", "呆若木鸡", "鸡飞蛋打",
    "打草惊蛇", "蛇蝎心肠", "肠肥脑满", "满面春风", "风调雨顺", "顺水推舟", "舟车劳顿", "顿开茅塞",
    "塞翁失马", "马首是瞻", "瞻前顾后", "后来居上", "上行下效", "效犬马劳", "劳燕分飞", "飞黄腾达",
    "达官贵人", "人山人海", "海阔天空", "空前绝后", "后顾之忧", "忧心忡忡", "忡忡不安", "安居乐业",
    "业荒于嬉", "嬉皮笑脸", "脸红耳赤", "赤胆忠心", "心心相印", "印累绶若", "若无其事", "事半功倍",
    "倍道兼行", "行云流水", "水滴石穿", "穿针引线", "线断风筝", "筝人青云", "云开雾散", "散兵游勇",
    "勇往直前", "前赴后继", "继往开来", "来日方长", "长治久安", "安分守己", "己饥己溺", "溺水三千",
    "千变万化", "化险为夷", "夷为平地", "地大物博", "博学多才", "才华横溢", "溢于言表", "表里如一",
    "一帆风顺", "顺理成章", "章台杨柳", "柳暗花明", "明察秋毫", "毫发不爽", "爽然若失", "失之交臂",
    "臂有四肘", "肘腋之患", "患得患失", "失魂落魄", "魄散魂飞", "飞沙走石", "石破天惊", "惊天动地",
    "地久天长", "长生不老", "老当益壮", "壮志凌云", "云淡风轻", "轻而易举", "举一反三", "三心二意",
    "意气风发", "发愤图强", "强词夺理", "理直气壮", "壮志未酬", "酬功给效", "笑里藏刀", "刀光剑影",
    "影影绰绰", "绰绰有余", "余音绕梁", "梁上君子", "子虚乌有", "有口皆碑", "碑沉汉水", "水乳交融",
    "融会贯通", "通情达理", "理屈词穷", "穷途末路", "路不拾遗", "遗臭万年", "年富力强", "强人所难",
]
IDIOM_SET = set(_IDIOMS)
IDIOM_BY_HEAD = {}
for _w in _IDIOMS:
    IDIOM_BY_HEAD.setdefault(_w[0], []).append(_w)

# ===================== 脑筋急转弯题库 =====================
_RIDDLES = [
    {"q": "什么东西越洗越脏？", "a": "水"},
    {"q": "什么东西明明是你的，别人却用得比你多？", "a": "你的名字"},
    {"q": "一个人从十米高的梯子上掉下来居然没受伤，为什么？", "a": "他从最低一级掉下来的"},
    {"q": "什么船从来不下水？", "a": "宇宙飞船"},
    {"q": "什么东西不能吃却越吃越饿？", "a": "亏（吃亏）"},
    {"q": "什么动物你打死了它，却流的是你的血？", "a": "蚊子"},
    {"q": "什么时候有人敲门你绝不会说请进？", "a": "上厕所的时候"},
    {"q": "什么东西天气越热它爬得越高？", "a": "温度计"},
    {"q": "小明的爸爸有三个儿子，大儿子叫大毛，二儿子叫二毛，三儿子叫什么？", "a": "小明"},
    {"q": "什么书你不能在书店买到？", "a": "遗书"},
    {"q": "什么东西有头无脚，有眼无眉？", "a": "针"},
    {"q": "一个盒子有几个边？", "a": "里边和外边，两个边"},
]

# 游戏状态：session.key -> dict
_STATE = {}

# 各游戏"开局指令"关键词：状态型游戏在作答分支里，若检测到这些词，
# 说明用户想开/切到另一个游戏，直接放行（交回 match_game 继续分发），避免误吞。
_START_KEYWORDS = (
    "猜谜语", "字谜", "谜语", "灯谜", "知识问答", "问答", "考考我", "百科问答",
    "24点", "算24点", "二十四点", "成语填空", "填成语", "成语填字", "填字",
    "脑筋急转弯", "急转弯", "成语接龙", "接龙", "猜数字", "掷骰子", "运势",
    "石头", "剪刀", "布", "游戏", "抽奖", "签到", "积分", "排行榜", "计算器",
    "抽签", "真心话", "段子", "冷知识", "我的积分", "算一下", "算一算",
)


def _st(key):
    return _STATE.setdefault(key, {})


def _clear_games(key):
    if key in _STATE:
        del _STATE[key]


# ===================== 猜数字 =====================
def guess_number(text, st, ctx):
    t = text.strip().lower()
    if t in ("猜数字", "猜个数", "猜数", "数字游戏", "guess", "number"):
        st.clear()  # 开新游戏前清空其它进行中的游戏，避免状态互相干扰
        st["guess"] = {"target": random.randint(1, 100), "count": 0}
        return "🔢 我想好了一个 1~100 之间的整数，你来猜！直接发数字就行～"
    g = st.get("guess")
    if g is None:
        return None  # 未开局：不拦截数字，交给其它游戏/AI/计算器
    # 仅当消息含数字（疑似猜测）才处理；其余放行给指令/系统/AI，避免吞消息
    m = re.search(r"\d+", text)
    if not m:
        return None
    n = int(m.group())
    if n < 1 or n > 100:
        return "范围在 1~100 之间哦～"
    g["count"] += 1
    if n == g["target"]:
        c = g["count"]
        del st["guess"]
        return f"🎉 厉害！你用了 {c} 次就猜中了：{g['target']}！"
    if n < g["target"]:
        return f"⬆️ {n} 小了，往大里猜（已猜 {g['count']} 次）"
    return f"⬇️ {n} 大了，往小里猜（已猜 {g['count']} 次）"


# ===================== 石头剪刀布 =====================
def rock_paper(text, st, ctx):
    if not re.search(r"(石头|剪刀|布|出拳|出个|我出)", text):
        return None
    m = re.search(r"(石头|剪刀|布)", text)
    if not m:
        return "出拳呀！发「石头」「剪刀」或「布」跟我比～"
    player = m.group()
    bot = random.choice(["石头", "剪刀", "布"])
    win = {"石头": "剪刀", "剪刀": "布", "布": "石头"}
    if player == bot:
        res = "平局 😐"
    elif win[player] == bot:
        res = "你赢啦 🎉"
    else:
        res = "我赢咯 😎"
    return f"✊✋✌️ 你出{player}，我出{bot} —— {res}！再来？"


# ===================== 掷骰子 =====================
def dice(text, st, ctx):
    if not re.search(r"(骰子|掷骰|摇骰子|扔骰子|投骰子|色子)", text):
        return None
    d1, d2 = random.randint(1, 6), random.randint(1, 6)
    total = d1 + d2
    luck = "🍀 欧气爆棚" if total >= 11 else ("😊 手气尚可" if total >= 7 else "🤔 平平无奇")
    return f"🎲 掷出 {d1} + {d2} = {total} 点 —— {luck}"


# ===================== 今日运势（每人每天稳定）=====================
def fortune(text, st, ctx):
    if not re.search(r"(运势|今日运|黄历|今日运气|lucky|运气)", text):
        return None
    openid = (ctx or {}).get("openid", "anon")
    today = datetime.date.today().isoformat()
    seed = (hash((openid, today)) & 0x7fffffff)
    rnd = random.Random(seed)
    stars = rnd.randint(1, 5)
    levels = ["⚡ 诸事不顺，宜躺平", "🌤 小有波折，谨慎行事", "🌥 平稳普通，按部就班",
              "☀️ 顺风顺水，诸事皆宜", "🌟 鸿运当头，想啥来啥"]
    lucky_dir = rnd.choice(["东南", "正北", "西南", "正东", "西北", "正南", "东北", "正西"])
    color = rnd.choice(["红色", "黄色", "蓝色", "绿色", "白色", "紫色", "金色"])
    num = rnd.randint(0, 9)
    return (f"🔮 {today} 今日运势：{'⭐' * stars}\n"
            f"评级：{levels[stars - 1]}\n"
            f"幸运方位：{lucky_dir}　幸运色：{color}　幸运数字：{num}")


# ===================== 成语接龙 =====================
def idiom(text, st, ctx):
    t = text.strip().lower()
    if t in ("成语接龙", "接龙", "成语", "idiom", "成语接龙开始"):
        st.clear()
        w = random.choice(_IDIOMS)
        st["idiom"] = w
        return f"🀄 成语接龙开始！我先：{w}\n请用尾字「{w[-1]}」开头的成语接上～"
    cur = st.get("idiom")
    if cur is None:
        return None
    # 仅当用户明显在接龙（输入含「以尾字开头且库内的四字成语」）才处理；
    # 否则放行给 AI / 其它指令，避免接龙进行中打断群友正常聊天。
    cand = re.findall(r"[一-龥]{4}", text)
    word = next((c for c in cand if c[0] == cur[-1] and c in IDIOM_SET), None)
    if not word and re.match(r"^[一-龥]{4}$", text.strip()) and text.strip()[0] == cur[-1]:
        word = text.strip()
    if word is None:
        return None  # 没有接龙意图 → 放行（交给 AI 或其它游戏指令）
    if word not in IDIOM_SET:
        return f"「{word}」不在我的成语库里，换个以「{cur[-1]}」开头的成语吧～"
    nxt = IDIOM_BY_HEAD.get(word[-1])
    if not nxt:
        st["idiom"] = word
        return f"✅ 接得好：「{word}」！但「{word[-1]}」开头我一时接不上，发「接龙」重开一局～"
    nb = random.choice(nxt)
    st["idiom"] = nb
    return f"✅ 你接：「{word}」\n🀄 我接：「{nb}」—— 请接「{nb[-1]}」开头成语！"


# ===================== 脑筋急转弯 =====================
def riddle(text, st, ctx):
    t = text.strip().lower()
    if t in ("脑筋急转弯", "急转弯", "脑筋", "riddle", "来一题", "出题"):
        st.clear()
        r = random.choice(_RIDDLES)
        st["riddle"] = r
        return f"🤔 脑筋急转弯：{r['q']}\n（不知道就发「答案」）"
    if t in ("答案", "揭晓", "谜底", "答案是"):
        r = st.get("riddle")
        if r:
            return f"💡 答案是：{r['a']}"
        return "目前没有进行中的急转弯，发「脑筋急转弯」来一题～"
    return None


# ===================== 字谜（猜谜语） =====================
_WORD_RIDDLES = [
    {"q": "千条线，万条线，落到水里看不见。（打一自然现象）", "a": ["雨", "下雨", "雨水"]},
    {"q": "远看山有色，近听水无声。春去花还在，人来鸟不惊。（打一物）", "a": ["画", "图画"]},
    {"q": "上不怕水，下不怕火；家家厨房，都有一个。（打一物）", "a": ["锅", "铁锅"]},
    {"q": "一间小小房，只有一扇窗，唱歌又演戏，天天换新装。（打一物）", "a": ["电视机", "电视"]},
    {"q": "身穿大红袍，头戴绿翎帽，一日跳三跳，从不走正道。（打一动物）", "a": ["青蛙", "蟾蜍"]},
    {"q": "白胖娃娃泥里藏，腰身细细心眼多。（打一植物）", "a": ["藕", "莲藕"]},
    {"q": "有头没有颈，身上冷冰冰，有翅不能飞，无脚也能行。（打一动物）", "a": ["鱼"]},
    {"q": "一个老头，不跑不走；请他睡觉，他就摇头。（打一物）", "a": ["不倒翁"]},
]


def word_riddle(text, st, ctx):
    t = text.strip().lower()
    if t in ("猜谜语", "字谜", "谜语", "灯谜", "riddle2", "猜灯谜"):
        st.clear()
        r = random.choice(_WORD_RIDDLES)
        st["word_riddle"] = r
        return f"🐉 谜语：{r['q']}\n（猜到了直接发答案；发「谜底」揭晓）"
    if t in ("谜底", "揭晓", "答案", "答案是"):
        r = st.get("word_riddle")
        if r:
            return f"💡 谜底：{r['a'][0]}"
        return "当前没有进行中的谜语，发「猜谜语」来一个～"
    r = st.get("word_riddle")
    if r is None:
        return None
    ans = text.strip().lower()
    if any(k in text for k in _START_KEYWORDS):
        return None  # 用户想开/切到其它游戏 → 放行
    if re.search(r"[\d+\-*/=?.？]", ans):
        return None  # 数字/算式/问句不是谜底 → 放行给 AI/计算器
    if ans in [a.lower() for a in r["a"]]:
        return f"🎉 答对啦！谜底是「{r['a'][0]}」！发「猜谜语」再来一个～"
    if len(ans) > 6:
        return None  # 不像在答题 → 放行给 AI
    return "❓ 不对哦，再想想～（发「谜底」看答案）"


# ===================== 知识问答 =====================
_TRIVIA = [
    {"q": "《西游记》里孙悟空的师父是谁？", "a": ["唐僧", "玄奘", "唐三藏"]},
    {"q": "地球上最大的海洋是哪个？", "a": ["太平洋"]},
    {"q": "一年有多少个月？", "a": ["12", "十二"]},
    {"q": "中国的首都是哪座城市？", "a": ["北京"]},
    {"q": "光在真空中的速度约为每秒多少万公里？", "a": ["30", "三十"]},
    {"q": "太阳系中离太阳最近的行星是？", "a": ["水星"]},
    {"q": "人体最大的器官是什么？", "a": ["皮肤"]},
    {"q": "《论语》主要记录哪位先贤的言行？", "a": ["孔子", "孔夫子"]},
]


def trivia(text, st, ctx):
    t = text.strip().lower()
    if t in ("知识问答", "问答", "考考我", "百科问答", "trivia", "quiz"):
        st.clear()
        q = random.choice(_TRIVIA)
        st["trivia"] = q
        return f"📚 知识问答：{q['q']}\n（知道就直接发答案；发「换一个」换题）"
    q = st.get("trivia")
    if q is not None and t in ("换一个", "下一题", "换题", "重来"):
        q = random.choice(_TRIVIA)
        st["trivia"] = q
        return f"📚 新题：{q['q']}"
    if q is None:
        return None
    ans = text.strip().lower()
    if any(k in text for k in _START_KEYWORDS):
        return None  # 用户想开/切到其它游戏 → 放行
    if re.search(r"[\d+\-*/=?.？]", ans):
        return None  # 数字/算式/问句不是答案 → 放行给 AI/计算器
    if ans in [a.lower() for a in q["a"]]:
        del st["trivia"]
        return f"✅ 答对啦！答案正是「{q['a'][0]}」！发「知识问答」再来～"
    if len(ans) > 8:
        return None
    return "❓ 再想想～（发「换一个」换一题）"


# ===================== 24点 =====================
def _p24_solvable(nums):
    if len(nums) == 1:
        return abs(nums[0] - 24) < 1e-6
    ops = ["+", "-", "*", "/"]
    for i in range(len(nums)):
        for j in range(len(nums)):
            if i == j:
                continue
            rest = [nums[k] for k in range(len(nums)) if k != i and k != j]
            a, b = nums[i], nums[j]
            for op in ops:
                if op == "+":
                    c = a + b
                elif op == "-":
                    c = a - b
                elif op == "*":
                    c = a * b
                else:
                    if b == 0:
                        continue
                    c = a / b
                if _p24_solvable(rest + [c]):
                    return True
    return False


def point24(text, st, ctx):
    t = text.strip().lower()
    if t in ("24点", "算24点", "二十四点", "point24"):
        st.clear()
        for _ in range(60):
            nums = [random.randint(1, 9) for _ in range(4)]
            if _p24_solvable(nums):
                st["p24"] = nums
                return (f"🔢 24点挑战：用 {nums} 四个数字（每个用一次），"
                        f"加减乘除凑成 24。\n把算式发给我，例如 (a+b)*c-d")
        st["p24"] = [1, 2, 3, 4]
        return "🔢 24点挑战：用 [1,2,3,4] 凑 24，把算式发给我～"
    nums = st.get("p24")
    if nums is None:
        return None
    expr = text.strip()
    if not re.search(r"\d", expr):
        return None
    if re.search(r"[^0-9+\-*/().\s]", expr):
        return "算式里只能有数字和 + - * / ( ) 哦～"
    used = [int(x) for x in re.findall(r"\d+", expr)]
    if sorted(used) != sorted(nums):
        return f"要把 {nums} 这四个数字每个恰好用一次哦～"
    try:
        val = eval(expr, {"__builtins__": {}}, {})
    except Exception:
        return "算式算不出来，换个写法试试～"
    if abs(val - 24) < 1e-6:
        del st["p24"]
        return "🎉 完全正确！就是 24！发「24点」再来一局～"
    return f"算出来是 {val}，不是 24，再试试～"


# ===================== 成语填空 =====================
def idiom_blank(text, st, ctx):
    t = text.strip().lower()
    if t in ("成语填空", "填成语", "成语填字", "填字"):
        st.clear()
        w = random.choice(_IDIOMS)
        idx = random.randrange(4)
        blank = w[:idx] + "_" + w[idx + 1:]
        st["idiom_blank"] = (w, idx)
        return (f"🀄 成语填空：「{blank}」（第{idx + 1}个字空缺）\n"
                f"把完整成语发给我，或只发那个空缺的字～")
    ib = st.get("idiom_blank")
    if ib is None:
        return None
    ans = text.strip()
    if any(k in text for k in _START_KEYWORDS):
        return None  # 用户想开/切到其它游戏 → 放行
    if re.search(r"[\d+\-*/=?.？]", ans):
        return None  # 数字/算式/问句不是填空答案 → 放行
    w, idx = ib
    if ans == w:
        del st["idiom_blank"]
        return f"✅ 正确！「{w}」！发「成语填空」再来～"
    if ans == w[idx]:
        return f"✅ 对！那个字就是「{w[idx]}」，完整成语是「{w}」！"
    if len(ans) > 6:
        return None
    return "❓ 不对，再想想（完整成语发给我，或只发那个空缺的字）"


def game_help():
    return ("🎮 芝麻锤陪你玩（直接发指令，群聊私聊都能玩）：\n"
            "· 猜数字 —— 1~100 猜数，提示大小\n"
            "· 石头 / 剪刀 / 布 —— 跟我 PK\n"
            "· 掷骰子 —— 测测今日手气\n"
            "· 今日运势 —— 看今天运气（每人每天稳定不变）\n"
            "· 成语接龙 —— 跟我轮流接成语\n"
            "· 脑筋急转弯 —— 考考你脑洞\n"
            "· 猜谜语 —— 字谜灯谜，考考你脑洞\n"
            "· 知识问答 —— 百科小测验\n"
            "· 24点 —— 四个数字凑 24\n"
            "· 成语填空 —— 填出空缺的字\n"
            "· 游戏 —— 再次查看本帮助")


# ===================== 统一分发 =====================
def match_game(text, session, ctx=None):
    """识别游戏指令，命中返回回复文本，否则返回 None（交回 AI）。"""
    key = getattr(session, "key", "default")
    st = _st(key)
    t = text.strip().lower()
    if t in ("游戏", "小游戏", "games", "game", "来玩游戏", "玩游戏", "娱乐"):
        return game_help()
    # 1) 进行中的「24点」优先（答案是数字+运算符表达式，需先校验，避免被计算器吞掉）
    if st.get("p24") is not None:
        r = point24(text, st, ctx)
        if r is not None:
            return r
    # 2) 计算器表达式（无进行中24点时）放行给系统/AI，避免被其它游戏吞掉
    if re.match(r"^[\d\s+\-*/().%]+$", text.strip()) and re.search(r"[+\-*/]", text):
        return None
    # 3) 其余游戏（含进行中的猜谜/知识问答/成语填空，它们对非答案文本会放行）
    for fn in (guess_number, rock_paper, dice, idiom, riddle, fortune,
               word_riddle, trivia, point24, idiom_blank):
        r = fn(text, st, ctx)
        if r is not None:
            return r
    return None


def clear_games(session):
    """清空指令（/clear）时一并清掉游戏状态。"""
    _clear_games(getattr(session, "key", "default"))
