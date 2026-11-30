#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 nginx 访问日志翻译成人看得懂的中文「网站日志」。
输出 static/weblog.txt（JSON），供 logs.html 与主站状态页读取。
只依赖标准库，可被 cron / 常驻守护反复执行。
"""
import re
import json
import datetime
from pathlib import Path

SRC = "/var/log/nginx/zhima_access.log"
OUT = "/workspace/zhima/static/weblog.txt"

PAT = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>\S+) (?P<path>\S+) [^"]*" (?P<code>\d{3}) \S+ '
    r'"(?P<ref>[^"]*)" "(?P<ua>[^"]*)"'
)

SKIP_EXT = (
    ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".webp",
    ".woff", ".woff2", ".ttf", ".eot", ".json", ".webmanifest", ".map",
    ".txt", ".bin", ".apk", ".zip", ".gz", ".tgz",
)

NAMES = {
    "/": "首页 · 芝麻锤",
    "/portal.html": "首页 · 芝麻锤",
    "/index.html": "首页 · 芝麻锤",
    "/start.html": "一键入口页",
    "/jianyun.html": "简云说明页",
    "/openlocal.html": "装好了 · 打开页",
    "/logs.html": "网站日志页",
    "/auto.html": "自动建服务器",
    "/deploy.html": "部署包下载",
    "/lab.html": "AI 实验室",
    "/status.html": "状态页",
    "/health": "健康检查",
    "/status": "状态查询",
    "/login": "登录页",
    "/logout": "退出登录",
    "/jy": "一键部署脚本",
    "/jy.txt": "一键部署脚本",
    "/jy.sh": "一键部署脚本",
    "/api/version": "版本检查",
    "/sw.js": "离线缓存",
    "/manifest.json": "桌面图标",
}

API_NAMES = {
    "/api/chat": "AI 聊天",
    "/api/chat/stream": "AI 聊天（连续输出）",
    "/api/sessions": "会话列表",
    "/api/games": "游戏列表",
    "/api/make_game": "生成游戏",
    "/api/games/clear": "清空游戏",
    "/api/skills": "技能列表",
    "/api/knowledge": "知识库",
    "/api/personas": "人设列表",
    "/api/analytics": "使用统计",
    "/api/capabilities": "能力列表",
    "/api/version": "版本检查",
    "/api/ollama/status": "模型状态",
    "/admin/api/status": "后台状态",
    "/admin/api/config": "后台设置",
    "/admin/api/logs": "后台日志",
}


def label(path):
    p = path.split("?")[0]
    if p in NAMES:
        return NAMES[p]
    if p.startswith("/builtin/"):
        return "内置游戏 · " + p.split("/")[-1].replace(".html", "")
    if p.startswith("/game/"):
        return "生成的游戏"
    if p.startswith("/api/") or p.startswith("/admin/api/"):
        return API_NAMES.get(p, "后台接口")
    if p.startswith("/auto/"):
        return "自动建站实例"
    if p.endswith(".html"):
        return "页面 · " + p.lstrip("/").replace(".html", "")
    if p.startswith("/"):
        return "页面 · " + p.lstrip("/")
    return p


def device(ua):
    u = ua.lower()
    if "curl" in u or "wget" in u or "python-requests" in u:
        return "自动自检"
    if re.search(r"android|harmonyos|iphone|mobile|windows phone", u):
        return "手机"
    if re.search(r"windows|macintosh|x11|linux", u):
        return "电脑"
    return "浏览器"


def keep(path):
    p = path.split("?")[0].lower()
    if p.endswith(SKIP_EXT):
        return False
    if p in ("/sw.js", "/manifest.json"):
        return False
    return True


def main():
    try:
        lines = Path(SRC).read_text("utf-8", errors="replace").splitlines()[-1500:]
    except Exception:
        lines = []

    today = datetime.datetime.now().strftime("%m-%d")
    today_count = 0
    rows = []
    for ln in lines:
        m = PAT.match(ln.strip())
        if not m:
            continue
        path = m.group("path")
        if not keep(path):
            continue
        try:
            dt = datetime.datetime.strptime(m.group("ts"), "%d/%b/%Y:%H:%M:%S %z")
            t = dt.strftime("%H:%M:%S")
            day = dt.strftime("%m-%d")
            full = dt.strftime("%m-%d %H:%M:%S")
        except Exception:
            raw = m.group("ts")
            t, day, full = raw[12:20], "", raw
        if day == today:
            today_count += 1
        code = m.group("code")
        status = "正常" if code.startswith("2") else ("跳转" if code.startswith("3") else "没打开")
        rows.append({
            "t": t,
            "full": full,
            "p": label(path),
            "f": device(m.group("ua")),
            "s": status,
        })

    rows = rows[-80:][::-1]
    data = {
        "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": today_count,
        "count": len(rows),
        "items": rows,
    }
    Path(OUT).write_text(json.dumps(data, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    main()
