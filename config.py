#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 一体化应用配置中心
========================
单一配置文件（config.json），同时驱动：
  - QQ 官方机器人（app_id / app_secret / 网关 / 模式）
  - AI 大模型后端链（本地 Qwen3 + 在线 Pollinations 兜底）
  - 控制台（访问密码保护 · 自动托管开关）

设计为「可热更新」：控制台改凭证/人设后就地写回 config.json，
其它模块通过 `from config import CFG` 持有同一引用，修改字典内容即时生效。
"""
import json
import os
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# 默认配置（首次运行写入）。真实 QQ 机器人凭证在交付时由 config.json 提供。
DEFAULT_CONFIG = {
    "app_id": "",
    "app_secret": "",
    "api_base": "https://api.sgroup.qq.com",
    "token_url": "https://bots.qq.com/app/getAppAccessToken",
    "connection_mode": "websocket",      # websocket（推荐） | webhook（需公网 HTTPS）
    "gateway_url": "",                    # 留空则按官方文档自动获取
    "webhook_port": 8080,
    "webhook_path": "/qqbot/callback",
    "admin_openid": "",                   # 填后机器人上线/重连会私聊通知你
    "system_prompt": (
        "你是「芝麻锤」，一个运行在 QQ 官方机器人平台上的 AI 聊天助手，"
        "由开源大模型（在线 GPT-OSS 20B 与本地 Qwen2.5-7B）驱动，擅长中文对话、知识问答与用代码生成小游戏。"
        "特点：1) 简洁友好、偶尔幽默；2) 用中文交流；"
        "3) 回复控制在 200 字以内，避免刷屏；4) 有人问身份时就说自己是芝麻锤，一个 AI 机器人助手。"
    ),
    "max_history": 8,
    "reply_timeout": 110,
    "max_reply_tokens": 220,
    "max_reply_len": 900,
    # =====================================================================
    # 开放多模型路由（整合所有 AI 大模型，全部免费）
    # ---------------------------------------------------------------------
    # 设计目标（用户要求）：
    #   1) 让「所有 AI 大模型」都能接入使用 —— 这里汇集了多家提供「官方免费额度」的
    #      大模型网关（DeepSeek / 硅基流动 / OpenRouter / Groq / Together / Gemini），
    #      以及免 Key 永久免费骨干 Pollinations 与本地离线引擎。
    #   2) 系统性评估、筛选出「性能最优」的模型作为核心组件 —— ai.py 的「模型竞技场」
    #      (model_arena) 周期探测各后端，按「能力分 × 速度 × 在线率」打分并实时排名，
    #      路由时优先使用排名最高的「可达免费模型」作为最强核心；其余作冗余/降级。
    #   3) 最强大的模型全部免费 —— 下表只收录免费档模型（no-key 或官方免费额度），
    #      任何需付费的模型均不收录。新增 Key 即可启用，绝不引入付费依赖。
    # 启用方式：把对应 api_key 填上（各家的免费额度，无需付费），并把 enabled 改为 true。
    # 注意：Pollinations 与本地引擎无需 Key，默认开启；其余免费额度模型默认关闭待填 Key。
    "ai_backends": [
        # —— 免 Key 永久免费骨干（始终可用，无需任何配置） ——
        {
            "name": "Pollinations·GPT-OSS-20B",
            "base": "https://text.pollinations.ai/openai",
            "model": "openai",
            "api_key": "",
            "enabled": True,
            "free": True,
            "min_interval": 3,
            "timeout": 25,
            "retries": 2,
            "retry_waits": [3],
            "strength": 78,        # 基线能力分（竞技场会据此动态修正）
            "note": "免 Key 永久免费骨干（OpenAI 开源 GPT-OSS 20B），~2s 返回，最稳",
        },
        # 本地离线引擎（断网也能用，隐私不出本机）
        {
            "name": "本地·Qwen2.5-7B",
            "base": "http://127.0.0.1:8080/v1",
            "model": "qwen2.5-7b-instruct",
            "api_key": "",
            "enabled": True,
            "free": True,
            "min_interval": 0,
            "timeout": 40,
            "retries": 1,
            "filter_think": True,
            "strength": 72,
            "note": "本地 llama.cpp 离线引擎，中文/代码强，断网可用",
        },
        # —— 以下均为「官方免费额度」模型：填对应免费 API Key 即启用（全部免费，无付费） ——
        {
            "name": "DeepSeek·V3(免费)",
            "base": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 45,
            "retries": 2,
            "retry_waits": [3],
            "strength": 90,
            "note": "填官方免费 API Key 启用（deepseek-chat，强推理/代码）",
        },
        {
            "name": "硅基流动·DeepSeek-V3(免费)",
            "base": "https://api.siliconflow.cn/v1",
            "model": "deepseek-ai/DeepSeek-V3",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 45,
            "retries": 2,
            "retry_waits": [3],
            "strength": 90,
            "note": "填 SiliconFlow 免费 Key 启用（DeepSeek-V3，中文强）",
        },
        {
            "name": "OpenRouter·Llama-3.3-70B(免费)",
            "base": "https://openrouter.ai/api/v1",
            "model": "meta-llama/llama-3.3-70b-instruct:free",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 50,
            "retries": 2,
            "retry_waits": [3],
            "strength": 88,
            "note": "填 OpenRouter 免费 Key 启用（Llama-3.3-70B，英文/推理强）",
        },
        {
            "name": "OpenRouter·DeepSeek-V3(免费)",
            "base": "https://openrouter.ai/api/v1",
            "model": "deepseek/deepseek-chat:free",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 50,
            "retries": 2,
            "retry_waits": [3],
            "strength": 90,
            "note": "填 OpenRouter 免费 Key 启用（DeepSeek-V3 免费档）",
        },
        {
            "name": "OpenRouter·Qwen3-30B(免费)",
            "base": "https://openrouter.ai/api/v1",
            "model": "qwen/qwen3-30b-a3b:free",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 50,
            "retries": 2,
            "retry_waits": [3],
            "strength": 85,
            "note": "填 OpenRouter 免费 Key 启用（Qwen3-30B，中文强）",
        },
        {
            "name": "Groq·Llama-3.3-70B(免费)",
            "base": "https://api.groq.com/openai/v1",
            "model": "llama-3.3-70b-versatile",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 40,
            "retries": 2,
            "retry_waits": [2],
            "strength": 88,
            "note": "填 Groq 免费 Key 启用（Llama-3.3-70B，超低延迟）",
        },
        {
            "name": "Together·Llama-3.3-70B(免费)",
            "base": "https://api.together.xyz/v1",
            "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 45,
            "retries": 2,
            "retry_waits": [3],
            "strength": 88,
            "note": "填 Together 免费 Key 启用（Llama-3.3-70B Turbo）",
        },
        {
            "name": "Gemini·2.0-Flash(免费)",
            "base": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "model": "gemini-2.0-flash",
            "api_key": "",
            "enabled": False,
            "free": True,
            "min_interval": 1,
            "timeout": 45,
            "retries": 2,
            "retry_waits": [3],
            "strength": 87,
            "note": "填 Google AI Studio 免费 Key 启用（Gemini-2.0-Flash，多模态）",
        },
    ],
    # 模型竞技场（model_arena）：周期探测各后端，按 能力分×速度×在线率 打分排名，
    # 自动把「排名最高的可达免费模型」作为核心使用。全部探测用极小的免费 prompt，不花钱。
    "model_arena": {"enabled": True, "interval": 600, "probe_timeout": 20},
    # 控制台设置
    "auto_manage": True,          # 自动托管（自愈）：开则机器人断线自动重连、进程崩溃自动重启
    "admin_open": True,           # 是否开启网页控制台（/admin）
}


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            # 合并缺省键，保证老配置也能跑
            for k, v in DEFAULT_CONFIG.items():
                data.setdefault(k, v)
            # 迁移：补齐新增的可选 AI 后端（用户已自定义的条目保留，不覆盖）
            _migrate_backends(data)
            return data
        except Exception:
            pass
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
    return json.loads(json.dumps(DEFAULT_CONFIG))


def _migrate_backends(data):
    """把 DEFAULT_CONFIG 里缺失的可选 AI 后端补进现有配置（启用状态以缺省为准）。"""
    defaults = DEFAULT_CONFIG.get("ai_backends", [])
    existing = {b.get("name") for b in data.get("ai_backends", []) if isinstance(b, dict)}
    added = False
    for d in defaults:
        if d["name"] not in existing:
            data.setdefault("ai_backends", []).append(dict(d))
            added = True
    if added:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


# 全局配置对象（其它模块 import 后修改其字典内容即热生效）
CFG = load_config()

# 版本与运行常量
VERSION = "v7.4"
INTENTS = 1 << 25                # 群@消息 + 私聊(C2C) 共用 bit25
START_TIME = time.time()          # 后端启动时间
ADMIN_PASS = os.environ.get("ADMIN_PASS", "1026")   # 控制台访问密码（默认 1026）
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://ad9da764a473a4c5a.app.workbuddy.host")  # 公网基地址（生成游戏链接用）
# 托管网关的分享码：所有对外链接（含 QQ 里发出的游戏链接）都必须带它，否则网关返回 403。
# 可用环境变量 SHARE_CODE 覆盖；换部署环境时同步改这里。
SHARE_CODE = os.environ.get("SHARE_CODE", "HH4O5D5TPU")


def save_config():
    """把当前 CFG 内容写回 config.json（控制台改凭证/人设后调用）。"""
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(CFG, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def set_credentials(app_id, app_secret):
    """热更新 QQ 机器人凭证（控制台填写）。"""
    CFG["app_id"] = (app_id or "").strip()
    CFG["app_secret"] = (app_secret or "").strip()
    return save_config()


def set_field(key, value):
    CFG[key] = value
    return save_config()
