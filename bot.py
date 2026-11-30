#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · QQ 官方机器人（一体化版）
=================================
单进程运行：本模块既提供 QQ 官方协议接入（WebSocket 网关 / Webhook 回调），
也提供「应用模式后台」可直接控制的 BotManager（进程内自愈，无需看门狗脚本）。

  QQ 群 @机器人 / QQ 私聊机器人
        ↕ (官方 WebSocket 网关 wss://api.sgroup.qq.com/websocket)
  BotManager → WSBot（本服务，同一进程）
        ↕ (OpenAI 兼容 API，多后端自动切换)
  AI 大模型（本地 Qwen3-8B / 在线 Pollinations 兜底）

特性：
  - 群聊 @机器人 / 私聊(C2C) AI 回复（被动回复，符合官方规则）
  - 指令 / 10+ 小游戏 / 用户系统（签到积分抽奖）/ 长期记忆 / 免费联网搜索
  - access_token 自动刷新、断线自动重连（Resume 补发事件）
  - 进程内自愈：机器人崩溃或断线，BotManager 自动拉起，永不凭空消失
  - 控制台可一键启动/重启/停止、在线改凭证、查看实时状态与日志
"""
import asyncio
import json
import logging
import os
import random
import re
import time

import httpx
import websockets

from config import CFG, INTENTS, VERSION, PUBLIC_BASE, SHARE_CODE
from ai import call_ai, ensure_llm, llm_ready, ai_health
from games import match_game, clear_games
import codegame  # AI 代码小游戏生成
from user_system import match_system, add_points, match_memory
import search  # 免费联网搜索（无需 API key）
import metrics  # 运行指标与事件采集

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("zhima.bot")

ADMIN_OPENID = CFG.get("admin_openid", "")
START_TIME = time.time()          # 后端启动时间（用于 /status 在线时长）


def strip_mention(text: str) -> str:
    """去掉 QQ 群消息里的 @机器人 标记 '<@!12345>'，避免 AI 收到乱码。"""
    return re.sub(r"<@!?\d+>", "", text or "").strip()


# ===================== Token 管理 =====================
class TokenManager:
    def __init__(self):
        self.token = None
        self.expire_at = 0.0
        self.lock = asyncio.Lock()

    async def get(self) -> str:
        async with self.lock:
            if self.token and time.time() < self.expire_at - 300:
                return self.token
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(
                    CFG.get("token_url", "https://bots.qq.com/app/getAppAccessToken"),
                    json={"appId": CFG["app_id"], "clientSecret": CFG["app_secret"]},
                )
                r.raise_for_status()        # 401/400 会抛出，由上层转成「连接失败」
                data = r.json()
            self.token = data["access_token"]
            self.expire_at = time.time() + int(data.get("expires_in", 7200))
            log.info("access_token 已刷新（有效期 %s 秒）", data.get("expires_in"))
            return self.token


TOKEN_MGR = TokenManager()


# ===================== 网关地址获取 =====================
async def get_gateway() -> str:
    override = (CFG.get("gateway_url") or "").strip()
    if override:
        return override
    base = CFG["api_base"].rstrip("/")
    token = await TOKEN_MGR.get()
    headers = {"Authorization": f"QQBot {token}", "X-Union-Appid": CFG["app_id"]}
    for path in ("/gateway/bot", "/gateway"):
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get(base + path, headers=headers)
            r.raise_for_status()
            data = r.json()
            url = data.get("url")
            if url:
                log.info("📡 获取网关地址成功: %s（剩余连接: %s）",
                         url, data.get("session_start_limit", {}).get("remaining"))
                return url
        except Exception as e:
            log.warning("获取网关地址失败(%s): %s", path, e)
    default = "wss://api.sgroup.qq.com/websocket"
    log.warning("无法从接口获取网关，沿用默认: %s", default)
    return default


# ===================== 会话记忆 =====================
class Session:
    def __init__(self, key):
        self.key = key
        self.history = []
        self.lock = asyncio.Lock()

    def build_messages(self, user_text):
        msgs = [{"role": "system", "content": CFG["system_prompt"]}]
        msgs += self.history[-(CFG["max_history"] * 2):]
        msgs.append({"role": "user", "content": user_text})
        return msgs

    def remember(self, user_text, ai_text):
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": ai_text})
        limit = CFG["max_history"] * 2 + 4
        if len(self.history) > limit:
            self.history = self.history[-limit:]


SESSIONS = {}


def get_session(key):
    if key not in SESSIONS:
        SESSIONS[key] = Session(key)
    return SESSIONS[key]


# ===================== 官方 API 调用 =====================
async def api_post(path, body):
    token = await TOKEN_MGR.get()
    url = CFG["api_base"].rstrip("/") + path
    headers = {"Authorization": f"QQBot {token}", "Content-Type": "application/json",
               "X-Union-Appid": CFG["app_id"]}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(url, headers=headers, json=body)
    try:
        return resp.status_code, resp.json()
    except json.JSONDecodeError:
        return resp.status_code, {"raw": resp.text[:200]}


async def reply_group(group_openid, msg_id, seq, text):
    code, data = await api_post(f"/v2/groups/{group_openid}/messages",
                               {"content": text, "msg_type": 0, "msg_id": msg_id, "msg_seq": seq})
    if code != 200:
        log.warning("群回复失败 HTTP %s: %s", code, json.dumps(data, ensure_ascii=False)[:200])
    return code == 200


async def reply_c2c(user_openid, msg_id, seq, text):
    code, data = await api_post(f"/v2/users/{user_openid}/messages",
                               {"content": text, "msg_type": 0, "msg_id": msg_id, "msg_seq": seq})
    if code != 200:
        log.warning("私聊回复失败 HTTP %s: %s", code, json.dumps(data, ensure_ascii=False)[:200])
    return code == 200


async def api_get(url: str) -> bytes:
    token = await TOKEN_MGR.get()
    headers = {"Authorization": f"QQBot {token}", "X-Union-Appid": CFG["app_id"]}
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.get(url, headers=headers)
    r.raise_for_status()
    return r.content


async def handle_attachment(attachments, reply_fn, msg_id, question=None):
    """处理图片/视频附件：下载 → OCR/理解 → 回复（多模态模块缺失时优雅降级）。"""
    if not attachments:
        return False
    att = attachments[0]
    url = att.get("url") or att.get("src_url") or att.get("image_url")
    if not url:
        return False
    try:
        data = await api_get(url)
    except Exception as e:
        log.warning("附件下载失败: %s", e)
        return False
    try:
        import multimodal  # 懒加载：本机没装 opencv/tesseract 也不影响机器人主体
    except Exception as e:
        await reply_fn("🧩 多模态功能需要在装有 opencv/tesseract/ffmpeg 的机器上运行，当前环境未启用。", 1)
        return True
    ctype = (att.get("content_type") or "").lower()
    is_video = ("video" in ctype) or url.lower().endswith((".mp4", ".webm", ".mov", ".mkv"))
    try:
        if is_video:
            import tempfile
            tp = tempfile.mktemp(suffix=".mp4")
            with open(tp, "wb") as f:
                f.write(data)
            try:
                await reply_fn("🎬 正在分析视频（抽帧识别中，稍等）…", 1)
                res = await asyncio.to_thread(multimodal.understand_video, tp, question, 2.0, 12)
            finally:
                try:
                    os.remove(tp)
                except Exception:
                    pass
        else:
            await reply_fn("🖼 正在识别图片（OCR + 理解）…", 1)
            res = await asyncio.to_thread(multimodal.understand_image, data, question)
    except Exception as e:
        log.error("附件处理失败: %s", e)
        await reply_fn("😵 处理这个文件时出错了，换张图片或视频试试～", 2)
        return True
    await _send_parts(reply_fn, res, msg_id, start_seq=2)
    return True


# ===================== 自检 / 通知 =====================
_THINKING_MSGS = ["🤔 让我想想…", "⏳ 正在思考…", "💭 稍等，我组织下语言…"]
_LAST_NOTIFY = 0.0


async def notify_admin(text: str):
    global _LAST_NOTIFY
    if not ADMIN_OPENID:
        return
    now = time.time()
    if now - _LAST_NOTIFY < 60:
        return
    _LAST_NOTIFY = now
    text = f"{text}\n{await ai_health()}"
    try:
        await api_post(f"/v2/users/{ADMIN_OPENID}/messages", {"content": text, "msg_type": 0})
    except Exception as e:
        log.warning("管理员通知发送失败: %s", e)


async def _thinking_first(reply_fn):
    try:
        await reply_fn(random.choice(_THINKING_MSGS), 1)
    except Exception:
        pass


# ===================== 指令分发 =====================
HELP_TEXT = (
    f"🤖 芝麻锤使用帮助（{VERSION} 一体化 · 应用模式后台版）\n"
    "· 直接发消息 / 在群里 @我 即可聊天（每次聊天 +1 积分）\n"
    "· 🔍 联网搜索：发「搜索 XXX」/「百度 XXX」获取实时信息\n"
    "· 🧠 长期记忆：发「记住 我喜欢吃辣」/「回忆」/「忘记 辣」\n"
    "· /clear 清空记忆 · /about 关于我 · /ping 在线 · 状态 体检\n"
    "🎮 小游戏：猜数字 / 石头剪刀布 / 掷骰子 / 今日运势 / 成语接龙 / 脑筋急转弯 /\n"
    "          猜谜语 / 知识问答 / 24点 / 成语填空（发「游戏」看全部）\n"
    "🏅 系统：签到 / 我的积分 / 排行榜 / 抽奖 / 计算器 / 抽签 / 真心话大冒险 / 段子 / 冷知识\n"
    "✍️ AI 创作：故事 / 翻译 / 藏头诗 / 写诗 / 起名 / 顺口溜\n"
    "🌐 控制台：浏览器打开「芝麻锤控制台」(/admin) 登录一键管理机器人（默认密码 zhima888）\n"
    "· 我由本地 Qwen3-8B / 在线 Pollinations 驱动，免费、无限流、隐私安全"
)


async def match_command(text: str, session, ctx=None) -> str | None:
    t = text.strip().lower().lstrip("/").strip()
    if t in ("help", "menu", "帮助", "菜单", "功能", "指令") \
            or t.startswith(("帮助", "菜单", "功能", "指令", "使用说明", "怎么用")):
        return HELP_TEXT
    if t in ("clear", "reset") or t.startswith(("清空", "重置", "清屏", "清掉", "清除", "删掉记忆", "忘掉")):
        session.history.clear()
        clear_games(session)
        return "🧹 已清空我们的聊天记忆和游戏进度，开始新的对话吧～"
    if t in ("about", "who") or "你是谁" in t or t.startswith(("介绍", "身份", "简介", "关于")):
        return ("我是芝麻锤 🔨，一个运行在 QQ 上的 AI 机器人助手，"
                "由通义千问 Qwen3 大模型驱动。免费、无限流、随时陪你聊天解题～")
    if t in ("ping", "alive", "在线") or t.startswith(("在吗", "在不在")):
        return "在的！随时为你服务 😊"
    if t in ("识图", "看图", "图片", "ocr", "识别图片", "图片识别", "提取文字", "文字识别", "识别文字") \
            or t.startswith(("识图", "看图", "识别图片", "图片识别", "提取文字", "文字识别")):
        return ("🖼 图片识别已开启！直接发一张图片给我（私聊或群里 @我 都行），"
                "我会用 OCR 提取图中文字，并用 AI 理解图片内容。\n更完整体验见「芝麻锤」App。")
    if t in ("视频理解", "视频", "看视频", "读懂视频", "分析视频") \
            or t.startswith(("视频理解", "读懂视频", "分析视频", "看视频")):
        return "🎬 视频理解已开启！直接发一段视频给我，我会抽关键帧、逐帧识别文字并概括内容。"
    if t in ("做视频", "生成视频", "文生视频", "文字视频", "制作视频") \
            or t.startswith(("做视频", "生成视频", "文生视频", "制作视频", "文字视频")):
        return "🎥 文字生成视频：打开「芝麻锤」App →「做视频」→ 输入脚本 → 一键生成竖屏短视频。"
    if t in ("status", "state", "体检") or t.startswith(("状态", "运行情况", "系统状态", "体检")):
        up = int(time.time() - START_TIME)
        h, m = divmod(up, 3600)
        mm, s = divmod(m, 60)
        health = await ai_health()
        return (f"🔧 芝麻锤运行状态（{VERSION}）\n"
                f"· 在线时长：{h}小时 {mm}分 {s}秒\n"
                f"· AI 后端：{health}\n· 当前会话数：{len(SESSIONS)}")
    # 联网搜索
    if t in ("搜索", "联网", "搜索一下") or t.startswith(("搜索", "搜一下", "搜一搜", "查一下", "查询", "查一查", "联网", "百度一下", "百度", "google")):
        q = re.sub(r"^(搜索|搜一下|搜一搜|查一下|查询|查一查|联网|百度一下|百度|google)\s*", "", t).strip()
        if not q:
            return "🔍 想搜什么？例如「搜索 今天的新闻」或「百度 世界杯赛程」"
        try:
            search_text = await asyncio.to_thread(search.search_as_text, q, 4)
        except Exception:
            search_text = "（联网搜索暂时不可用）"
        sys = ("你是芝麻锤，一个中文 AI 助手。下面提供了联网搜索结果，"
               "请据此用中文简洁回答用户问题；若搜索结果无相关信息，就凭常识回答。")
        usr = f"用户问题：{q}\n\n{search_text}\n\n请基于以上信息作答（200字内）。"
        try:
            ans = await call_ai([{"role": "system", "content": sys}, {"role": "user", "content": usr}])
        except Exception:
            ans = "🔍 搜到了一些信息，但 AI 暂时开小差，稍后再试～"
        return ans
    return None


def match_ai_command(text: str):
    t = text.strip()
    tl = t.lower()
    if tl.startswith(("故事", "讲个故事", "说个故事")) or tl in ("故事", "story", "讲个故事"):
        return ("你是一个会讲中文小故事的助手。用中文讲一个 200 字以内、温馨或有趣的小故事，"
                "有开头和结尾，不要分段标题。", "请讲一个故事")
    if tl.startswith(("翻译", "译一下", "translate")):
        src = re.sub(r"^(翻译|译一下|translate)\s*", "", t).strip()
        if not src:
            return ("你是翻译助手。", "请告诉我需要翻译的内容，以及目标语言（如「翻译成英文」）。")
        return ("你是中英互译助手。判断原文语言并翻译成另一种语言，只输出译文，不要解释或加引号。",
                f"翻译：{src}")
    m = re.match(r"藏头诗\s*([一-龥]{2,8})", t)
    if m:
        heads = m.group(1)
        return ((f"你是一位诗人。请写一首每句首字依次为「{heads}」的中文诗"
                 f"（{len(heads)}句，五言或七言均可），意境优美，只输出诗句本身。"),
                f"以「{heads}」为每句开头写一首诗")
    if tl in ("藏头诗", "写藏头诗"):
        return ("你是诗人。", "请告诉我藏头诗的头几个字（2-8 个汉字），我为你写诗。")
    if tl.startswith(("写诗", "作诗")) or tl in ("写诗", "写首诗", "作诗", "poem"):
        return ("你是一位中国古典诗人。写一首意境优美的七言绝句，只输出诗句本身，不要标题和解释。",
                "请写一首诗")
    if tl.startswith(("起名", "取名")) or tl in ("起名", "取个名字", "起个名字", "取名"):
        subject = re.sub(r"^(起名|取个名字|起个名字|取名)\s*", "", t).strip() or "小宝宝"
        return ((f"你擅长起名。请为「{subject}」起 5 个好听且有意义的中文名字，"
                 f"每个名字附一句简短寓意，用数字分行列出。"), f"为「{subject}」起名")
    if tl.startswith("顺口溜") or tl in ("顺口溜", "来段顺口溜"):
        return ("你擅长编朗朗上口的顺口溜。用中文编一段 4~8 句的顺口溜，押韵、接地气、有趣。",
                "编一段顺口溜")
    return None


async def _send_parts(reply_fn, text, msg_id, max_len=None, start_seq=1):
    if max_len is None:
        max_len = CFG.get("max_reply_len", 900)
    parts = [text[i:i + max_len] for i in range(0, len(text), max_len)] or ["（空）"]
    for i, part in enumerate(parts):
        ok = await reply_fn(part, start_seq + i)
        if not ok:
            break
        if i < len(parts) - 1:
            await asyncio.sleep(1.2)


EVENT_HANDLERS = {}


# ===================== 统一分发管道（QQ 与 Web 共用） =====================
async def match_code_game(text: str) -> str:
    """识别“做个XX游戏”请求 → 调 AI 生成可玩网页小游戏，返回带链接的回复。"""
    prompt = re.sub(r"^(做|写|生成|编|开发|给我|来|整|搞|弄|玩个|来个|要个)\s*(个|一|一个|款|个网页)?\s*", "", text).strip()
    prompt = re.sub(r"(的游戏|小游戏|网页游戏|html游戏|代码|h5)$", "", prompt).strip()
    if not prompt:
        prompt = "休闲小游戏"
    try:
        g = await codegame.make_game(prompt, user="qq")
        link = PUBLIC_BASE.rstrip("/") + g["url"]
        # 托管网关要求带 sharecode，否则用户点链接会 403
        if "?" not in link:
            link += "?sharecode=" + SHARE_CODE
        else:
            link += "&sharecode=" + SHARE_CODE
        return (f"🎮 我现场给你写代码做了一个小游戏：{g['title']}！\n"
                f"点这里开玩 👉 {link}\n"
                f"（电脑/手机浏览器都能玩，也能在网页端底部「🎮 游戏」里找到）")
    except Exception as e:
        return (f"😅 刚才生成游戏失败了（{e}），换个说法再试试？\n"
                f"例如：「做个贪吃蛇」「生成 2048」「来个打地鼠小游戏」")


async def _dispatch(text, session, openid) -> str | None:
    """指令 → AI代码游戏 → 文字游戏 → 用户系统 → 长期记忆 → AI。命中即返回文本，否则 None。"""
    metrics.record_msg("total")
    cmd = await match_command(text, session, {"openid": openid})
    if cmd is None and codegame.is_code_game_request(text):
        cmd = await match_code_game(text)
    if cmd is None:
        cmd = match_game(text, session, {"openid": openid})
    if cmd is None:
        cmd = match_system(text, session, {"openid": openid})
    if cmd is None:
        cmd = match_memory(text, {"openid": openid})
    return cmd


# ===================== 事件处理 =====================
async def handle_group_at_message(d):
    content = strip_mention(d.get("content") or "")
    group_openid = d.get("group_openid")
    msg_id = d.get("id")
    author = d.get("author", {})
    member_openid = author.get("member_openid", "unknown")
    if not msg_id:
        return
    if d.get("attachments"):
        reply_fn = lambda txt, seq: reply_group(group_openid, msg_id, seq, txt)
        if await handle_attachment(d["attachments"], reply_fn, msg_id, question=content or None):
            return
    if not content:
        content = "你好"
    log.info("群消息 [%s|%s]: %s", group_openid[-6:], member_openid[-6:], content[:80])
    session = get_session(f"g{group_openid}")
    cmd = await _dispatch(content, session, member_openid)
    if cmd is not None:
        await _send_parts(lambda txt, seq: reply_group(group_openid, msg_id, seq, txt), cmd, msg_id)
        return
    grp_reply = lambda txt, seq: reply_group(group_openid, msg_id, seq, txt)
    if not llm_ready():
        await ensure_llm(grp_reply)
    else:
        await _thinking_first(grp_reply)
    ai_cmd = match_ai_command(content)
    req_messages = ([{"role": "system", "content": ai_cmd[0]}, {"role": "user", "content": ai_cmd[1]}]
                   if ai_cmd else session.build_messages(content))
    async with session.lock:
        try:
            ai_text = await call_ai(req_messages)
        except Exception as e:
            log.error("AI 调用失败: %s", e)
            ai_text = "哎呀，AI 服务暂时开小差了，请稍后再试～"
        session.remember(content, ai_text)
    try:
        add_points(member_openid, 1)
    except Exception:
        pass
    await _send_parts(lambda txt, seq: reply_group(group_openid, msg_id, seq, txt), ai_text, msg_id, start_seq=2)


async def handle_c2c_message(d):
    content = strip_mention(d.get("content") or "")
    msg_id = d.get("id")
    author = d.get("author", {})
    user_openid = author.get("user_openid") or author.get("id", "unknown")
    if not msg_id:
        return
    if d.get("attachments"):
        reply_fn = lambda txt, seq: reply_c2c(user_openid, msg_id, seq, txt)
        if await handle_attachment(d["attachments"], reply_fn, msg_id, question=content or None):
            return
    if not content:
        return
    log.info("私聊 [%s]: %s", user_openid[-6:], content[:80])
    session = get_session(f"u{user_openid}")
    cmd = await _dispatch(content, session, user_openid)
    if cmd is not None:
        await _send_parts(lambda txt, seq: reply_c2c(user_openid, msg_id, seq, txt), cmd, msg_id)
        return
    c2c_reply = lambda txt, seq: reply_c2c(user_openid, msg_id, seq, txt)
    if not llm_ready():
        await ensure_llm(c2c_reply)
    else:
        await _thinking_first(c2c_reply)
    ai_cmd = match_ai_command(content)
    req_messages = ([{"role": "system", "content": ai_cmd[0]}, {"role": "user", "content": ai_cmd[1]}]
                   if ai_cmd else session.build_messages(content))
    async with session.lock:
        try:
            ai_text = await call_ai(req_messages)
        except Exception as e:
            log.error("AI 调用失败: %s", e)
            ai_text = "哎呀，AI 服务暂时开小差了，请稍后再试～"
        session.remember(content, ai_text)
    try:
        add_points(user_openid, 1)
    except Exception:
        pass
    await _send_parts(lambda txt, seq: reply_c2c(user_openid, msg_id, seq, txt), ai_text, msg_id, start_seq=2)


# ===================== Web 聊天（与 QQ 共用同一套能力） =====================
_WEB_SESSION = get_session("web")


async def handle_web_message(text: str) -> str:
    """网页/App 聊天：复用与 QQ 完全相同的指令/游戏/系统/记忆/AI 管道。"""
    text = (text or "").strip()
    if not text:
        return "（说点什么吧～）"
    cmd = await _dispatch(text, _WEB_SESSION, "web")
    if cmd is not None and str(cmd).strip():
        return cmd
    if not llm_ready():
        await ensure_llm()
    ai_cmd = match_ai_command(text)
    req_messages = ([{"role": "system", "content": ai_cmd[0]}, {"role": "user", "content": ai_cmd[1]}]
                   if ai_cmd else _WEB_SESSION.build_messages(text))
    try:
        ai_text = await call_ai(req_messages)
    except Exception:
        ai_text = "哎呀，AI 服务暂时开小差了，请稍后再试～"
    # 空回复兜底：任何环节返回空串都不应触达用户
    if not ai_text:
        ai_text = "（我一时不知道说什么好…）"
    _WEB_SESSION.remember(text, ai_text)
    return ai_text


EVENT_HANDLERS = {
    "GROUP_AT_MESSAGE_CREATE": handle_group_at_message,
    "C2C_MESSAGE_CREATE": handle_c2c_message,
}


# ===================== WebSocket 主循环 =====================
# 致命关闭码（凭证/权限问题）：这类错误重连也无效，应停止并通知管理员。
FATAL_CLOSE_CODES = {4001, 4004, 4010, 4011, 4014}


class WSBot:
    def __init__(self):
        self.session_id = None
        self.last_seq = None
        self.connected = False
        self.last_error = ""
        self.fatal = False           # 是否命中致命关闭码（停止重连）
        self.good_connect = False    # 本次是否成功建立过连接（用于重置退避）
        self._bo = 5                # 重连退避基数（秒）

    def _backoff(self):
        b = self._bo
        self._bo = min(self._bo * 2, 60)
        return b

    async def run(self):
        """单次连接生命周期：连上后处理事件直到断开；由 BotManager 负责重试/退避。"""
        try:
            gateway = await get_gateway()
            log.info("连接官方网关 %s", gateway)
            async with websockets.connect(gateway, ping_interval=None, close_timeout=10) as ws:
                await self._session(ws)
        except websockets.ConnectionClosed as e:
            code = getattr(e, "code", None)
            self.connected = False
            if code in FATAL_CLOSE_CODES:
                self.fatal = True
                self.last_error = f"致命关闭码 {code}（凭证/权限错误，停止重连）"
                log.error(self.last_error)
                metrics.record_bot_event("fatal", self.last_error)
            else:
                self.last_error = str(e)
                metrics.record_bot_event("disconnect", f"连接关闭: {e}")
                log.warning("连接断开（%s），重连中…", e)
            raise
        except (ConnectionError, OSError) as e:
            self.connected = False
            self.last_error = str(e)
            metrics.record_bot_event("disconnect", f"网络错误: {e}")
            log.warning("网络错误（%s），重连中…", e)
            raise
        except Exception as e:
            self.connected = False
            self.last_error = str(e)
            metrics.record_bot_event("disconnect", f"未知错误: {e}")
            log.error("未知错误: %s，重连中…", e)
            raise

    async def _session(self, ws):
        hello = json.loads(await ws.recv())
        if hello.get("op") != 10:
            raise RuntimeError(f"未收到 Hello: {hello}")
        hb_interval = hello["d"]["heartbeat_interval"] / 1000
        token = await TOKEN_MGR.get()
        if self.session_id and self.last_seq:
            payload = {"op": 6, "d": {"token": f"QQBot {token}", "session_id": self.session_id,
                                      "seq": self.last_seq}}
            log.info("尝试 Resume（session=%s, seq=%s）", self.session_id[-8:], self.last_seq)
        else:
            payload = {"op": 2, "d": {"token": f"QQBot {token}", "intents": INTENTS,
                                      "shard": [0, 1],
                                      "properties": {"$os": "linux", "$browser": "zhimabot", "$device": "zhimabot"}}}
            log.info("订阅 intents=%s（群@消息 + 私聊）", INTENTS)
        await ws.send(json.dumps(payload))
        hb_task = asyncio.create_task(self._heartbeat_loop(ws, hb_interval))
        try:
            while True:
                raw = await ws.recv()
                data = json.loads(raw)
                op = data.get("op")
                if op == 0:
                    t = data.get("t")
                    self.last_seq = data.get("s", self.last_seq)
                    if t == "READY":
                        d = data["d"]
                        self.session_id = d["session_id"]
                        self.connected = True
                        self.good_connect = True
                        self.last_error = ""
                        self._bo = 5           # 成功连接 → 重置退避
                        log.info("🎉 官方机器人已就绪：%s", d.get("user", {}).get("username"))
                        metrics.record_bot_event("ready", d.get("user", {}).get("username", ""))
                        await notify_admin(f"✅ 芝麻锤已上线（{VERSION}）")
                    elif t == "RESUMED":
                        self.connected = True
                        self.good_connect = True
                        log.info("✓ Resume 成功，事件已补发")
                        metrics.record_bot_event("resumed", "")
                        await notify_admin(f"🔄 芝麻锤已重连（{VERSION}）")
                    elif t in EVENT_HANDLERS:
                        asyncio.create_task(EVENT_HANDLERS[t](data.get("d", {})))
                    else:
                        log.debug("忽略事件 %s", t)
                elif op == 11:
                    pass
                elif op == 7:
                    self.connected = False
                    log.warning("收到服务端重连指令(op7)，正在重连…")
                    metrics.record_bot_event("reconnect", "服务端要求重连(op7)")
                    await notify_admin(f"🔌 芝麻锤被要求重连（{VERSION}）")
                    raise websockets.ConnectionClosed(None, None, "server reconnect")
                elif op == 9:
                    self.connected = False
                    log.warning("收到无效会话(op9)，清除 session 并重连")
                    self.session_id = None
                    self.last_seq = None
                    metrics.record_bot_event("reconnect", "会话失效(op9)")
                    raise websockets.ConnectionClosed(None, None, "invalid session")
                elif op == 13:
                    log.debug("WS 模式收到 op13（仅 webhook 用），忽略")
                else:
                    log.debug("op=%s", op)
        finally:
            self.connected = False
            hb_task.cancel()

    async def _heartbeat_loop(self, ws, interval):
        while True:
            await asyncio.sleep(interval)
            try:
                await ws.send(json.dumps({"op": 1, "d": self.last_seq}))
            except websockets.ConnectionClosed:
                return


# ===================== Webhook 回调模式 =====================
class WebhookBot:
    def __init__(self):
        self.session_id = None
        self.last_seq = None

    @staticmethod
    def _ed25519_sign(secret: str, event_ts: str, plain_token: str) -> str:
        seed = secret
        while len(seed) < 32:
            seed = seed * 2
        seed = seed[:32].encode("utf-8")
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        priv = Ed25519PrivateKey.from_private_bytes(seed)
        return priv.sign((str(event_ts) + str(plain_token)).encode("utf-8")).hex()

    def _make_handler(self, loop, path_prefix: str):
        from http.server import BaseHTTPRequestHandler
        bot = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body: bytes):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_POST(self):
                req_path = self.path.split("?", 1)[0].rstrip("/")
                if req_path != path_prefix.rstrip("/"):
                    self._send(404, b'{"code":404}')
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw or b"{}")
                except Exception:
                    self._send(400, b'{"code":400}')
                    return
                op = payload.get("op")
                if op == 13:
                    d = payload.get("d", {})
                    sig = bot._ed25519_sign(CFG["app_secret"], d.get("event_ts", ""), d.get("plain_token", ""))
                    resp = json.dumps({"plain_token": d.get("plain_token"), "signature": sig}).encode("utf-8")
                    self._send(200, resp)
                    log.info("✓ 回调地址验证通过（ed25519 签名返回）")
                    return
                if op == 0:
                    t = payload.get("t")
                    bot.last_seq = payload.get("s", bot.last_seq)
                    if t == "READY":
                        bot.session_id = payload.get("d", {}).get("session_id")
                        log.info("🎉 Webhook 模式就绪，session=%s", bot.session_id)
                        asyncio.run_coroutine_threadsafe(notify_admin(f"✅ 芝麻锤已上线（{VERSION}·Webhook）"), loop)
                    elif t in EVENT_HANDLERS:
                        d = payload.get("d", {})
                        log.info("Webhook 收到事件 %s", t)
                        asyncio.run_coroutine_threadsafe(EVENT_HANDLERS[t](d), loop)
                    self._send(200, b'{"code":0}')
                    return
                self._send(200, b'{"code":0}')

        return _Handler

    async def run(self):
        from http.server import ThreadingHTTPServer
        import threading
        port = int(CFG.get("webhook_port", 8080))
        path_prefix = CFG.get("webhook_path", "/qqbot/callback")
        loop = asyncio.get_event_loop()
        Handler = self._make_handler(loop, path_prefix)
        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        log.info("🌐 Webhook 模式启动：监听 0.0.0.0:%s（回调路径 %s）", port, path_prefix)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        await asyncio.Event().wait()


# ===================== 应用模式后台：BotManager（进程内自愈控制） =====================
class BotManager:
    """进程内管理 QQ 机器人：启动/停止/重启/自动重连/崩溃自愈，无需独立看门狗脚本。
    控制台「自动托管」开关即控制 self.auto。"""

    def __init__(self):
        self.ws = WSBot()
        self.mode = CFG.get("connection_mode", "websocket")
        self.running = False
        self.task = None
        self.auto = bool(CFG.get("auto_manage", True))
        self.started_at = None
        self.reconnects = 0

    async def start(self):
        if self.running:
            return True
        if not (CFG.get("app_id") and CFG.get("app_secret")):
            self.ws.last_error = "未配置 QQ 机器人凭证（app_id/app_secret）"
            return False
        self.running = True
        self.auto = True
        self.started_at = time.time()
        self.task = asyncio.create_task(self._loop())
        log.info("🧩 BotManager 已启动（模式=%s，自动托管=%s）", self.mode, self.auto)
        return True

    async def _loop(self):
        backoff = 5
        while self.running:
            self.ws.connected = False
            self.ws.fatal = False
            try:
                if self.mode == "webhook":
                    await WebhookBot().run()
                else:
                    await self.ws.run()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.ws.last_error = str(e)
            # 致命错误（凭证/权限）：停止重连并通知
            if self.ws.fatal:
                await notify_admin(f"⛔ 机器人因致命错误停止：{self.ws.last_error}")
                self.running = False
                self.ws.connected = False
                break
            # 断线计数（仅非致命断开）
            self.reconnects += 1
            metrics.record_bot_event("reconnect", f"第{self.reconnects}次重连")
            # 成功连接过则重置退避，否则指数退避（上限 60s）
            if self.ws.good_connect:
                backoff = 5
                self.ws.good_connect = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
        self.ws.connected = False

    def stop(self):
        self.running = False
        self.auto = False
        if self.task:
            self.task.cancel()
            self.task = None
        self.ws.connected = False

    def restart(self):
        self.stop()
        self.running = True
        self.auto = True
        self.started_at = time.time()
        self.task = asyncio.create_task(self._loop())

    def set_mode(self, mode):
        self.mode = mode
        CFG["connection_mode"] = mode

    @property
    def connected(self):
        return self.ws.connected

    @property
    def last_error(self):
        return self.ws.last_error


# 全局单例（app.py 启动它；admin.py 控制它）
BOT = BotManager()


async def main():
    mode = CFG.get("connection_mode", "websocket")
    log.info("QQ 官方机器人 AI 服务启动 | AppID: %s | 模式: %s", CFG["app_id"], mode)
    if mode == "webhook":
        await WebhookBot().run()
    else:
        await WSBot().run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("已停止")
