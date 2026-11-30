#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · AI 代码小游戏生成模块
============================
用户提出"做个XX游戏"等请求时，调用大模型生成【单文件可玩 HTML 小游戏】，
保存到 games/<id>.html 并提供在线可玩链接。Web 控制台 / 主页 与 QQ 机器人均可触发。

与 games.py（纯文字小游戏：猜数字 / 成语接龙 …）互补：
  - games.py 是内置规则游戏（无需 AI、即时响应）
  - 本模块是由 AI 现场"写代码"生成的网页小游戏（canvas / DOM，移动端适配）
"""
import os
import re
import time
import json
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAMES_DIR = os.path.join(BASE_DIR, "games")
os.makedirs(GAMES_DIR, exist_ok=True)
INDEX_PATH = os.path.join(GAMES_DIR, "index.json")

# 让 AI 充当前端游戏工程师的系统提示词
SYS_PROMPT = """你是一名资深前端游戏开发工程师。用户会用中文描述想要的小游戏，
你必须【只输出】一个完整、可直接用浏览器打开、立即可玩的单文件 HTML 游戏。

严格要求：
1. 输出唯一一个 HTML 文件，从 <!doctype html> 开始到 </html> 结束，所有 CSS 与 JS 全部内联。
2. 界面中文、移动端自适应（viewport + 大按钮 + 触屏/键盘友好），配色现代活泼（深色或明亮均可），带圆角与简单动画。
3. 禁止任何外部资源：不要引用图片 CDN、网络字体、外部 JS 库（jQuery/Phaser/Three 等一律不可用），
   不要加载网络图片；所有图形用 canvas 或纯 DOM + 内联样式用代码绘制。
4. 游戏必须完整可玩：有开始/重玩按钮、计分或胜负反馈、清晰的操作说明；逻辑无 bug、不卡死。
5. 把完整代码放在 ```html 和 ``` 之间，除此之外不要输出任何解释性文字。
如果用户没有指定玩法，自己设计一个有趣、易上手的小游戏。"""

# 触发词：用户想"生成/做个游戏"或点名经典游戏时命中
TRIGGER = re.compile(
    r"(做|写|生成|编|开发|给我|来|整|搞|弄|整一个|来个)\s*(个|一|一个|款|个网页)?\s*(游戏|小游戏|网页游戏|h5游戏|html游戏|小游戏代码)"
    r"|(?:贪吃蛇|俄罗斯方块|扫雷|打地鼠|打砖块|2048|消消乐|飞机大战|猜数字游戏|拼图|flappy|flappy bird|弹球|井字棋|五子棋|迷宫|跳一跳|合成大西瓜|飞机|坦克|推箱子|记忆翻牌|连连看|贪吃蛇游戏|俄罗斯方块游戏)",
    re.I,
)


def is_code_game_request(text: str) -> bool:
    """判断一条消息是否是在请求 AI 生成代码小游戏。"""
    t = (text or "").strip()
    if not t or len(t) > 80:
        return False
    return bool(TRIGGER.search(t))


def _load_index():
    try:
        with open(INDEX_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save_index(idx):
    try:
        with open(INDEX_PATH, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _extract_html(text: str):
    """从模型输出中稳健地抽取单个 HTML 文档（容忍被截断 / 续写拼接）。"""
    # 取第一个代码栅栏之后的全部内容（容忍未闭合栅栏，用于“续写”拼接）
    m = re.search(r"```(?:html)?\s*\n?(.*)", text, re.S | re.I)
    if m:
        html = m.group(1)
    else:
        s = text.lower().find("<!doctype")
        if s < 0:
            s = text.lower().find("<html")
        e = text.lower().rfind("</html>")
        if s >= 0 and e >= 0:
            html = text[s:e + 7]
        else:
            return None
    html = html.strip()
    # 去掉末尾可能残留的栅栏
    html = re.sub(r"\n?```\s*$", "", html)
    if not html or "<html" not in html.lower() or "</html>" not in html.lower():
        return None
    # 安全：剥离任何外链脚本/资源（只允许本地内联）
    html = re.sub(r"<script[^>]+src\s*=\s*[\"']https?://", "<script ", html, flags=re.I)
    html = re.sub(r"<link[^>]+href\s*=\s*[\"']https?://", "<link ", html, flags=re.I)
    html = re.sub(r"<img[^>]+src\s*=\s*[\"']https?://", "<img ", html, flags=re.I)
    # 内联 CSP：进一步禁止外部加载
    csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'self\' \'unsafe-inline\'; img-src \'self\' data:; connect-src \'none\';">'
    if "<head>" in html.lower():
        html = re.sub(r"<head>", "<head>\n" + csp, html, count=1, flags=re.I)
    else:
        html = csp + "\n" + html
    return html


def _guess_title(prompt: str) -> str:
    p = re.sub(r"(做|写|生成|编|开发|给我|来|整|搞|弄|一个|款|网页|游戏|小游戏|代码)", "", (prompt or ""), flags=re.I).strip()
    p = p[:18] or "AI"
    return p + " 小游戏"


def template_game_html(prompt: str) -> str:
    """兜底模板：一个结构完整、按钮已绑定、100% 可玩的「反应点击」小游戏。

    修复要点（v5.7）：
    - doctype 必须位于文档最前，CSP 放进 <head>，避免浏览器进入 BackCompat 怪异模式；
    - 「开始」按钮在首屏即绑定点击事件（此前仅在 stop() 内绑定，导致初次点击无反应）；
    - 补全 </body></html> 结束标签。
    """
    title = (prompt or "小游戏")[:20]
    return (
        '<!doctype html>\n<html lang="zh">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">\n'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'self\' \'unsafe-inline\'; '
        'img-src \'self\' data:; connect-src \'none\';">\n'
        '<title>' + title + ' · 芝麻锤</title>\n'
        '<style>*{box-sizing:border-box}body{margin:0;background:#0c0e12;color:#e8eaed;'
        'font-family:system-ui,sans-serif;display:flex;flex-direction:column;align-items:center;'
        'min-height:100vh;padding:16px;gap:12px}h1{font-size:22px;margin:4px;text-align:center}'
        '.bar{display:flex;gap:10px}.sc{background:#161a22;border-radius:10px;padding:8px 14px;font-weight:700}'
        '.sc b{color:#ffb15c}#field{position:relative;width:min(92vw,360px);height:min(92vw,360px);'
        'background:#161a22;border-radius:14px;overflow:hidden;touch-action:none}'
        '.tgt{position:absolute;width:54px;height:54px;border-radius:50%;background:#ff5a3c;'
        'display:flex;align-items:center;justify-content:center;font-size:26px;cursor:pointer}'
        'button{background:#ff5a3c;color:#fff;border:0;border-radius:12px;padding:11px 20px;'
        'font-size:15px;font-weight:700;cursor:pointer}.hint{color:#9aa0ab;font-size:13px;text-align:center}</style>\n'
        '</head>\n<body>\n'
        '<h1>🎯 ' + title + '</h1>'
        '<div class="bar"><div class="sc">得分 <b id="s">0</b></div><div class="sc">时间 <b id="t">30</b>s</div></div>'
        '<div id="field"></div><button id="btn">开始</button>'
        '<div class="hint">点「开始」后，目标冒头就点它得分，30 秒挑战高分！</div>\n'
        '<script>\n'
        'const F=document.getElementById("field");'
        'const B=document.getElementById("btn");'
        'let score=0,time=30,run=false,timer=null,spawnT=null;\n'
        'function hit(t){if(!run)return;t.remove();score++;document.getElementById("s").textContent=score;}\n'
        'function spawn(){F.querySelectorAll(".tgt").forEach(e=>e.remove());if(!run)return;'
        'const t=document.createElement("div");t.className="tgt";t.textContent="🐹";'
        't.style.left=(Math.random()*(F.clientWidth-54))+"px";t.style.top=(Math.random()*(F.clientHeight-54))+"px";'
        't.onclick=()=>hit(t);F.appendChild(t);spawnT=setTimeout(spawn,560+Math.random()*440);}\n'
        'function tick(){time--;document.getElementById("t").textContent=time;if(time<=0)stop();}\n'
        'function stop(){run=false;clearInterval(timer);clearTimeout(spawnT);'
        'F.querySelectorAll(".tgt").forEach(e=>e.remove());'
        'B.textContent="再来一局";B.onclick=start;}\n'
        'function start(){score=0;time=30;document.getElementById("s").textContent=0;'
        'document.getElementById("t").textContent=30;run=true;B.textContent="结束";B.onclick=stop;'
        'timer=setInterval(tick,1000);spawn();}\n'
        'B.onclick=start;\n'   # 关键：首屏即绑定，修复「点开始没反应」
        '</script>\n</body>\n</html>'
    )


BUILTIN_DIR = os.path.join(BASE_DIR, "static", "builtin")

# ===================== 可靠模板库（v5.7 根治"游戏无法完成/打不开"） =====================
# 免费 AI 现场写完整 HTML 极不可靠（截断、JS 语法错误、按钮不绑定）。
# 因此：常见玩法一律走「已验证 100% 可玩」的本地模板，秒开、必能玩、必能玩到结束。
# 只有描述无法匹配任何模板时，才尝试 AI 原创，并强制过「JS 语法闸门」，不合格自动回退模板。
# 每条：(关键词正则, 内置 html 文件, 规范标题)
_TEMPLATES = [
    # 更具体的玩法放前面，避免被泛化关键词抢先命中
    (r"打砖块|弹球|breakout|消砖|乒乓|pong", "breakout.html", "弹球打砖块"),
    (r"飞机大战|飞机|战机|射击|打飞机|shooter|太空|飞船|陨石", "shooter.html", "飞机大战"),
    (r"躲避|闪避|下落|柱子|会跳|跳一跳|跳的方块|dodge|避开|躲开", "dodge.html", "躲避方块"),
    (r"贪吃蛇|snake|贪食蛇|蛇", "snake.html", "贪吃蛇"),
    (r"2048|合并|数字合成|合成数字", "2048.html", "2048 合并数字"),
    (r"记忆|翻牌|配对|memory|卡牌配对", "memory.html", "记忆翻牌"),
    (r"井字棋|三连|tic.?tac|九宫格|圈叉|⭕|连珠", "tictactoe.html", "井字棋"),
    (r"打地鼠|地鼠|whack|敲地鼠|锤", "whack.html", "打地鼠"),
]
_CSP = ('<meta http-equiv="Content-Security-Policy" content="default-src \'self\' '
        '\'unsafe-inline\'; img-src \'self\' data:; connect-src \'none\';">')


def _match_template(prompt: str):
    """按关键词匹配到可靠模板文件，返回 (file, label) 或 None。"""
    p = (prompt or "").lower()
    for pat, fname, label in _TEMPLATES:
        if re.search(pat, p, re.I):
            return fname, label
    return None


def _normalize_html(html: str) -> str:
    """把任意 HTML 规范化成结构完整、doctype 在首、CSP 在 head 内、含闭合标签的文档。"""
    html = (html or "").strip()
    # 去掉游离在 doctype 之前/重复的 CSP（历史 bug：CSP 在 doctype 前导致 BackCompat 怪异模式）
    html = re.sub(r'<meta[^>]*Content-Security-Policy[^>]*>\s*', '', html, flags=re.I)
    # 去掉外链资源
    html = re.sub(r'<script[^>]+src\s*=\s*["\']https?://', '<script ', html, flags=re.I)
    html = re.sub(r'<link[^>]+href\s*=\s*["\']https?://', '<link ', html, flags=re.I)
    html = re.sub(r'<img[^>]+src\s*=\s*["\']https?://', '<img ', html, flags=re.I)
    # 确保 doctype 在最前
    if not html.lower().lstrip().startswith("<!doctype"):
        html = "<!doctype html>\n" + html
    # 把 CSP 注入 <html ...> 之后（落在 head 区，不破坏 doctype）
    if "<html" in html.lower():
        html = re.sub(r'(<html[^>]*>)', r'\1\n' + _CSP, html, count=1, flags=re.I)
    else:
        html = html.replace("<!doctype html>", "<!doctype html>\n" + _CSP, 1)
    # 补全闭合标签
    low = html.lower()
    if "</html>" not in low:
        if "</body>" not in low:
            html += "\n</body>"
        html += "\n</html>"
    # v7.4：注入「返回芝麻锤」入口。iframe 内（站内全屏播放器）自动隐藏，
    # 独立窗口打开时可见，避免用户进得去出不来。幂等，避免重复注入。
    if "zmGameBack" not in html:
        idx = html.lower().rfind("</body>")
        if idx >= 0:
            html = html[:idx] + _BACK_SNIPPET + "\n" + html[idx:]
        else:
            html += "\n" + _BACK_SNIPPET
    # v7.7：注入「芝麻 AI 游戏内控制桥」，让所有生成的游戏也能被中文指挥。
    # 生成游戏 CSP 为 default-src 'self'，同源 /gameai.js 可加载；
    # connect-src 'none' 禁止本页直连，云端理解由主站代理（postMessage）。
    if "gameai.js" not in html:
        idx = html.lower().rfind("</body>")
        if idx >= 0:
            html = html[:idx] + '<script src="/gameai.js"></script>\n' + html[idx:]
        else:
            html += '\n<script src="/gameai.js"></script>'
    return html


# v7.4 所有生成游戏共享的返回入口（内联脚本在 CSP 'unsafe-inline' 下允许）
_BACK_SNIPPET = """<style>
#zmGameBack{position:fixed;left:10px;top:calc(10px + env(safe-area-inset-top));z-index:9999;
  height:38px;padding:0 14px;border-radius:999px;border:1px solid rgba(255,177,92,.5);
  background:rgba(22,19,16,.92);color:#ffb15c;font:700 14px/1 system-ui,-apple-system,"PingFang SC",sans-serif;
  display:none;align-items:center;gap:6px;cursor:pointer;text-decoration:none;box-shadow:0 4px 16px rgba(0,0,0,.45)}
#zmGameBack.show{display:inline-flex}
#zmGameBack:active{transform:scale(.95)}
</style>
<a id="zmGameBack" href="/portal.html" title="返回芝麻锤">‹ 返回</a>
<script>(function(){try{if(window.top!==window.self)return;var b=document.getElementById('zmGameBack');if(!b)return;
var sc=new URLSearchParams(location.search).get('sharecode');if(sc)b.href='/portal.html?sharecode='+encodeURIComponent(sc);
b.classList.add('show');b.addEventListener('click',function(e){if(history.length>1){e.preventDefault();history.back();}});}catch(_){}})();</script>"""


def _load_template(fname: str) -> str:
    """读取内置模板并规范化；文件缺失时回退到通用反应点击模板。"""
    try:
        with open(os.path.join(BUILTIN_DIR, fname), encoding="utf-8") as f:
            return _normalize_html(f.read())
    except Exception:
        return template_game_html("小游戏")


def _js_syntax_ok(html: str) -> bool:
    """JS 语法闸门：抽出内联脚本用 node --check 校验；node 不可用时退回结构检查。"""
    scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.S | re.I)
    code = "\n".join(scripts)
    if not code.strip():
        return False
    import shutil, subprocess, tempfile
    if shutil.which("node"):
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                tf.write(code)
                tmp = tf.name
            try:
                r = subprocess.run(["node", "--check", tmp], capture_output=True, timeout=10)
                return r.returncode == 0
            finally:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
        except Exception:
            return False
    # 无 node：至少保证不是明显截断/畸形
    low = html.lower()
    return "</html>" in low and "<script" in low and "function" in code


def _valid_game(html: str) -> bool:
    """完整性 + 语法双闸门：AI 产物必须同时通过，否则一律回退模板。"""
    if not html:
        return False
    low = html.lower()
    if not ("<html" in low and "</html>" in low and "<script" in low):
        return False
    # 结构：必须有开始/重玩入口（按钮或键盘监听），避免"点不动"的死游戏
    has_start = ("button" in low or "onclick" in low or "addEventListener" in low or "onkeydown" in low)
    if not has_start:
        return False
    return _js_syntax_ok(html)


async def _ai_generate(prompt: str, sys_prompt: str, max_continue: int = 2, budget: float = 35.0):
    """尝试让 AI 原创一个游戏（可续写补全），带硬性时间预算。

    免费模型生成完整 HTML 常超时/失败，这里用 asyncio.wait_for 给整段生成设定上限（默认 35s），
    超时立即中止并回退模板，避免用户干等 60s+ 才拿到一个兜底结果。
    任何异常/超时都返回 None 交给兜底。
    """
    import asyncio
    import ai
    user_msg = (
        f"请帮我用 HTML 做一个小游戏，主题/玩法：{prompt}。"
        f"只输出单个可直接打开的 HTML 文件，CSS/JS 全部内联，必须包含完整的 </html> 结束标签，"
        f"必须有开始按钮或键盘监听、计分与结束/重玩逻辑。代码尽量精简。"
    )
    messages = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}]

    async def _run():
        parts = []
        raw = await ai.call_ai(messages, max_tokens=6000, game_lock=True)
        parts.append(raw)
        html = _extract_html(raw)
        attempt = 0
        while html is None and attempt < max_continue:
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": (
                "你刚才的代码被截断了。请【只输出剩余部分】，从断掉的地方直接接着写 HTML，"
                "直到出现完整的 </html>。不要重复、不要代码栅栏、不要解释。"
            )})
            raw = await ai.call_ai(messages, max_tokens=6000, game_lock=True)
            parts.append(raw)
            html = _extract_html("\n".join(parts))
            attempt += 1
        return html

    try:
        return await asyncio.wait_for(_run(), timeout=budget)
    except Exception as e:
        try:
            import logging; logging.getLogger("zhima.codegame").warning("AI 生成游戏超时/失败，回退模板：%s", e)
        except Exception:
            pass
        return None


async def make_game(prompt: str, user: str = "web", max_continue: int = 2, force_ai: bool = False) -> dict:
    """生成并保存一个小游戏。返回 {id,title,url,html_len,engine,matched}。

    v5.7 策略（根治"游戏无法完成/打不开/玩不了"）：
      1) 关键词命中可靠模板 → 直接用已验证 100% 可玩的内置游戏（秒开、必可玩）；
      2) 未命中 或 显式 force_ai → 尝试 AI 原创，但必须通过 JS 语法 + 完整性双闸门；
      3) AI 产物不合格 → 自动回退到匹配模板或通用「反应点击」模板。
    任何情况下都返回一个"能打开、能开始、能玩到结束"的游戏，绝不落空。
    """
    title = _guess_title(prompt)
    hit = _match_template(prompt)
    engine = "template"
    html = None
    matched = ""

    if not force_ai:
        # 默认：任何描述都「秒开可玩模板」，绝不等待 AI —— 根治"生成卡住/无法完成"
        if hit:
            fname, label = hit
            html = _load_template(fname)
            matched = label
            title = label + " 小游戏"
        else:
            html = template_game_html(prompt)
            matched = "通用反应挑战"
    else:
        # 仅当用户显式勾选「AI 原创」才尝试 AI，且带时间预算 + 语法闸门 + 模板兜底
        cand = await _ai_generate(prompt, SYS_PROMPT, max_continue)
        if _valid_game(cand):
            html = _normalize_html(cand)
            engine = "ai"
        else:
            if hit:
                html = _load_template(hit[0])
                matched = hit[1]
                title = hit[1] + " 小游戏"
            else:
                html = template_game_html(prompt)
                matched = "通用反应挑战"

    if not html:
        html = template_game_html(prompt)
    # v7.4 兜底：所有生成路径统一再规范化一次，确保含 CSP、闭合标签与「返回」入口
    html = _normalize_html(html)

    gid = time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
    path = os.path.join(GAMES_DIR, gid + ".html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    idx = _load_index()
    idx.insert(0, {
        "id": gid, "title": title, "prompt": (prompt or "")[:60],
        "user": user, "ts": int(time.time()), "size": len(html),
        "engine": engine, "matched": matched,
    })
    _save_index(idx[:60])
    return {"id": gid, "title": title, "url": f"/game/{gid}.html",
            "html_len": len(html), "engine": engine, "matched": matched}


def list_games() -> list:
    return _load_index()


def delete_game(name: str) -> bool:
    """删除一款已生成游戏（按 id 或 xxx.html）。严格白名单防目录穿越。返回是否删到。"""
    name = os.path.basename(str(name or ""))
    if name.endswith(".html"):
        name = name[:-5]
    if not re.fullmatch(r"\d{8}-[0-9a-f]{6,12}", name):
        return False
    p = os.path.join(GAMES_DIR, name + ".html")
    removed = False
    try:
        if os.path.isfile(p):
            os.remove(p)
            removed = True
    except OSError:
        return False
    idx = _load_index()
    new = [g for g in idx if g.get("id") != name]
    if len(new) != len(idx):
        removed = True
    _save_index(new)
    return removed


def clear_games() -> int:
    """清空所有已生成游戏，返回删除数量（仅删白名单文件，不动其它目录内容）。"""
    cnt = 0
    try:
        for fn in os.listdir(GAMES_DIR):
            if re.fullmatch(r"\d{8}-[0-9a-f]{6,12}\.html", fn):
                try:
                    os.remove(os.path.join(GAMES_DIR, fn)); cnt += 1
                except OSError:
                    pass
    except OSError:
        pass
    _save_index([])
    return cnt


def get_game_html(name: str):
    """按文件名（如 xxx.html）读取已生成游戏，不存在返回 None。"""
    name = os.path.basename(str(name))
    if not name.endswith(".html") or ".." in name or "/" in name:
        return None
    p = os.path.join(GAMES_DIR, name)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None
