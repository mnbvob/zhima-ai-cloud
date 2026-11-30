#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「AI 游戏框架」打包成一个自包含的 HTML APP。

框架 JS 全部内联，10 个原版游戏 HTML 一起内嵌（GAME_PACK），
因此这个单文件不依赖网络：双击/装进任意 WebView 壳就能用，
AI 与原版游戏仍然在同一个环境里（srcdoc 与父页同源，可直接读写内部对象）。
线上版 framework.html 不带 GAME_PACK，走站内 URL 装载最新游戏。
"""
import json
import pathlib
import re

BASE = pathlib.Path("/workspace/zhima/static")
OUT_STATIC = BASE / "framework-app.html"
OUT_DELIVER = pathlib.Path("/workspace/芝麻锤·AI游戏框架APP.html")
CLOUD = "https://ad9da764a473a4c5a.app.workbuddy.host/?sharecode=HH4O5D5TPU"

GAME_FILES = [
    "worldbox.html", "2048.html", "snake.html", "breakout.html", "shooter.html",
    "memory.html", "tictactoe.html", "whack.html", "dodge.html", "adventure.html",
]


def pack_game(name):
    s = (BASE / "builtin" / name).read_text("utf-8")
    # 离线版不需要跨 iframe 的消息桥（框架自己直连游戏 window），去掉避免 404
    s = s.replace('<script src="/gameai.js"></script>', "")
    # 游戏里的「返回」按钮指向云上首页，避免 file:// 下跳到不存在的 /portal.html
    s = s.replace('href="/portal.html"', 'href="' + CLOUD + '"')
    return s


def main():
    html = (BASE / "framework.html").read_text("utf-8")

    games = {"builtin/" + f: pack_game(f) for f in GAME_FILES}
    pack_js = json.dumps(games, ensure_ascii=False).replace("</script", "<\\/script")
    html = html.replace(
        "</head>",
        "<script>/* 内嵌原版游戏（离线可用） */\nwindow.GAME_PACK=" + pack_js + ";\n</script>\n</head>",
        1,
    )

    def inline(m):
        name = m.group(1) + ".js"
        code = (BASE / name).read_text("utf-8").replace("</script", "<\\/script")
        return "<script>/* 内联框架组件: " + name + " */\n" + code + "\n</script>"

    html, n = re.subn(r'<script src="(gamehost|modloader|mods|aiagent)\.js"></script>', inline, html)
    if n != 4:
        raise SystemExit("框架组件内联数量不对: %d" % n)

    # 单文件版：去掉外链 manifest 与图标请求，做到真正零外部依赖；回首页链接指向云上
    html = re.sub(r'\s*<link rel="manifest"[^>]*>', "", html, count=1)
    html = re.sub(r'\s*<link rel="apple-touch-icon"[^>]*>', "", html, count=1)
    html = html.replace('href="icon-192.png"', 'href="' + CLOUD + '"')
    html = html.replace('href="start.html"', 'href="' + CLOUD + '"')

    OUT_STATIC.write_text(html, "utf-8")
    OUT_DELIVER.write_text(html, "utf-8")
    print("生成完成")
    print("  %s  %d 字节" % (OUT_STATIC, OUT_STATIC.stat().st_size))
    print("  内嵌原版游戏 %d 个，框架组件 %d 个" % (len(games), n))


if __name__ == "__main__":
    main()
