"""
multimodal.py —— 芝麻锤「免费多模态」核心模块
================================================
全部使用本地 / 免费方案，无任何付费依赖：

  · OCR 文字识别      : Tesseract（中英文 chi_sim + eng），离线免费
  · 图片理解          : OCR 提取文字 + 本地/云端大模型解读（"看图说话"）
  · 视频抽帧 + 理解   : ffmpeg 抽关键帧 → 逐帧 OCR → 大模型综合总结
  · 文生视频(制作视频): 文字分镜 → 免费 Pollinations 文生图 → ffmpeg 合成 MP4

设计原则：
  - 每个函数都是「同步」实现，方便在 bot(asyncio) 里用 run_in_executor 调用
  - 任一子系统失败都会优雅降级，不会让整个请求崩掉
  - LLM 调用优先用本地 llama-server(127.0.0.1:8080)，其次用配置里 enabled 的云端后端
"""
import io
import os
import re
import json
import time
import logging
import subprocess
import tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import requests

try:
    from PIL import Image, ImageDraw, ImageFont
    import pytesseract
    _PIL_OK = True
except Exception as e:  # pragma: no cover
    _PIL_OK = False
    logging.warning("Pillow/pytesseract 不可用: %s", e)

log = logging.getLogger("zhima.multimodal")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "official_bot_config.json"
TMP = HERE / ".mm_tmp"
TMP.mkdir(exist_ok=True)

LOCAL_LLM = "http://127.0.0.1:8080/v1"
POLLINATIONS = "https://image.pollinations.ai/prompt/"

# ---------- 中文字体自动查找 ----------
def _find_cjk_font():
    candidates = [
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    # 兜底：扫描系统里第一个含中文的 ttc/otf/ttf
    try:
        out = subprocess.run(["fc-list", ":lang=zh"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            p = line.split(":")[0].strip()
            if p and os.path.exists(p):
                return p
    except Exception:
        pass
    return None

CJK_FONT = _find_cjk_font()
log.info("CJK 字体: %s", CJK_FONT)


# ============================================================
#  LLM 调用（复用本地模型或配置里的云端后端）
# ============================================================
def _load_llm_endpoints():
    """返回 [(base, model, key), ...]，本地优先，其次 enabled 云端。"""
    eps = []
    eps.append((LOCAL_LLM, "qwen3-8b", ""))  # 本地始终尝试
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        for b in cfg.get("ai_backends", []):
            if b.get("enabled") and "127.0.0.1" not in b.get("base", ""):
                eps.append((b["base"].rstrip("/"), b.get("model", ""), b.get("api_key", "")))
    except Exception:
        pass
    return eps


def llm_chat(messages, max_tokens=400, timeout=90, retries=2):
    """调用一个大模型。成功返回文本，全部失败返回 None。"""
    bodies = []
    for base, model, key in _load_llm_endpoints():
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
        bodies.append({
            "url": base + "/chat/completions",
            "headers": headers,
            "json": {
                "model": model or "default",
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": 0.5,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        })
    last_err = None
    for attempt in range(max(retries, 1)):
        for b in bodies:
            try:
                r = requests.post(b["url"], headers=b["headers"], json=b["json"], timeout=timeout)
                if r.ok:
                    d = r.json()
                    return d["choices"][0]["message"]["content"].strip()
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                last_err = str(e)
        time.sleep(1)
    log.warning("LLM 调用失败: %s", last_err)
    return None


# ============================================================
#  1) OCR 文字识别
# ============================================================
def ocr_image(src, lang="chi_sim+eng"):
    """src 可是 文件路径 / bytes / PIL.Image。返回去噪后的文字。"""
    if not _PIL_OK:
        return "（OCR 不可用：缺少 Pillow/pytesseract）"
    if isinstance(src, (bytes, bytearray)):
        img = Image.open(io.BytesIO(src)).convert("RGB")
    elif isinstance(src, str):
        img = Image.open(src).convert("RGB")
    elif hasattr(src, "convert"):
        img = src.convert("RGB")
    else:
        return "（不支持的图片来源）"
    # 放大一点提升小字识别率
    if max(img.size) < 1200:
        img = img.resize((int(img.width * 1.6), int(img.height * 1.6)))
    try:
        raw = pytesseract.image_to_string(img, lang=lang)
    except Exception as e:
        return f"（OCR 出错：{e}）"
    text = re.sub(r"[ \t]+", " ", raw)
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return text or "（未在图片中检测到文字）"


# ============================================================
#  2) 图片理解（OCR + 大模型解读）
# ============================================================
def understand_image(src, question=None, use_llm=True):
    """识别并"看懂"一张图片。返回自然语言描述。"""
    ocr = ocr_image(src)
    if not use_llm:
        return f"【图片中的文字】\n{ocr}"
    q = question or "请结合图片里的文字，用中文简要描述这张图片的内容与含义。"
    sys = ("你是芝麻锤的视觉助手。下面是一张图片里用 OCR 提取出的文字（可能不完整），"
           "请据此推测并描述图片大致内容、可能的场景或用途，语言简洁友好，不超过120字。"
           "如果文字很少就如实说明。")
    ans = llm_chat([
        {"role": "system", "content": sys},
        {"role": "user", "content": f"图片OCR文字：\n{ocr}\n\n用户问题：{q}"},
    ], max_tokens=300)
    if ans is None:
        return f"【图片文字】\n{ocr}\n\n（AI 解读暂时离线，以上为图片中提取的文字）"
    # 去掉可能的思考残留
    ans = re.sub(r"<think:6124c78e>.*?</think:6124c78e>", "", ans, flags=re.S).strip()
    return f"🔍 图片理解：\n{ans}\n\n📝 图中文字：\n{ocr}"


# ============================================================
#  3) 视频抽帧 + 理解
# ============================================================
def extract_frames(video_path, interval=2.0, max_frames=12):
    """用 ffmpeg 每隔 interval 秒抽一帧，返回帧图片路径列表。"""
    out_dir = TMP / ("frames_" + str(int(time.time() * 1000)))
    out_dir.mkdir(exist_ok=True)
    pattern = str(out_dir / "f%03d.jpg")
    try:
        subprocess.run([
            "ffmpeg", "-y", "-i", video_path,
            "-vf", f"fps=1/{interval}", "-frames:v", str(max_frames),
            "-q:v", "4", pattern,
        ], capture_output=True, text=True, timeout=120)
    except Exception as e:
        log.warning("抽帧失败: %s", e)
        return []
    frames = sorted(out_dir.glob("f*.jpg"))
    return [str(f) for f in frames]


def understand_video(video_path, question=None, interval=2.0, max_frames=12):
    """抽帧 → 逐帧 OCR → 大模型综合，得到视频内容摘要。"""
    frames = extract_frames(video_path, interval, max_frames)
    if not frames:
        return "（视频抽帧失败，可能格式不支持或文件损坏）"
    per_frame = []
    for i, fp in enumerate(frames, 1):
        t = ocr_image(fp)
        per_frame.append(f"[第{i}帧] {t}")
    joined = "\n".join(per_frame)
    q = question or "请综合这些视频帧里出现的文字与画面信息，用中文概括这段视频大概在讲什么，不超过150字。"
    ans = llm_chat([
        {"role": "system", "content": "你是芝麻锤的视频理解助手。下面是视频若干关键帧的 OCR 文字，请据此概括视频内容。"},
        {"role": "user", "content": f"{joined}\n\n问题：{q}"},
    ], max_tokens=400)
    if ans is None:
        return "【视频各帧文字】\n" + joined + "\n\n（AI 综合解读离线，以上为各帧提取文字）"
    ans = re.sub(r"<think:6124c78e>.*?</think:6124c78e>", "", ans, flags=re.S).strip()
    return f"🎬 视频理解：\n{ans}\n\n📝 各帧文字：\n{joined}"


# ============================================================
#  4) 文生视频（制作视频）
# ============================================================
# 主题配色：根据 prompt 关键词选一套高级渐变色，保证"图随文变"
_ART_THEMES = [
    (["宇宙","太空","星空","银河","星球","宇航","科幻","未来"], [(10,8,30),(40,25,90),(120,60,160),(240,150,90)]),
    (["海","水","鱼","浪","蓝","天空","云"], [(6,30,60),(12,80,120),(30,150,170),(180,230,220)]),
    (["森林","树","山","自然","春","草","花","绿"], [(10,30,20),(30,80,45),(110,160,70),(220,220,140)]),
    (["火","岩浆","火山","熔","红","日落","夕阳"], [(30,8,8),(110,25,15),(200,80,30),(250,200,90)]),
    (["城市","夜景","霓虹","赛博","街","灯","科技"], [(8,10,30),(30,20,70),(120,40,120),(0,220,200)]),
    (["猫","狗","萌","可爱","动物","兔","熊","粉"], [(40,15,35),(120,40,80),(220,110,140),(255,210,180)]),
    (["雪","冬","冰","寒","白"], [(20,30,50),(70,100,130),(160,190,210),(235,245,255)]),
    (["金","奖励","豪华","高端","尊贵","黄"], [(30,20,5),(110,70,15),(210,150,40),(255,225,140)]),
]

def _pick_theme(prompt):
    low = prompt.lower()
    for kws, colors in _ART_THEMES:
        for k in kws:
            if k in low: return colors
    # 默认：暖金高级色
    return [(18,16,28),(60,45,60),(150,95,70),(255,190,110)]


# ===== 视频分镜智能扩展：一句话也能拆成多幕、且每幕画面不同 =====
# 生图修饰词（这些不该出现在字幕里，只用于喂给生图模型）
_VID_DECOR = ("唯美电影画面", "柔和光线", "高清摄影", "色彩通透", "电影感",
              "高清", "唯美", "柔和光", "细腻质感", "8k")
# 每幕不同的意象/光线，让画面和氛围明显区分
_VID_HINTS = [
    ("清晨薄雾中", "晨曦微光", "宁静蓝绿"),
    ("金色夕阳下", "暖色逆光", "琥珀金黄"),
    ("璀璨星空下", "幽蓝夜色", "深蓝紫"),
    ("缤纷花海中", "柔和日光", "樱粉暖橙"),
    ("朦胧细雨里", "青灰柔光", "青灰冷调"),
    ("宁静湖畔边", "镜面倒影", "湖蓝青碧"),
    ("苍翠森林间", "林间光束", "森绿金斑"),
    ("浪漫晚霞中", "渐变霞光", "橘粉紫"),
]


def _strip_decor(text):
    """去掉字幕里不该出现的生图修饰词。"""
    s = str(text or "").strip()
    for d in _VID_DECOR:
        s = s.replace(d, "")
    s = re.sub(r"[，,、\s]+$", "", s).strip("，,、 ")
    return s.strip()


def _smart_scenes(script, max_scenes=6):
    """把任意文字扩展成多个不同的分镜（每幕一句），保证内容不雷同、时长够。"""
    raw = re.split(r"[。\n；;！!？?]+|【([^】]*)】", script or "")
    parts = [_strip_decor(x) for x in raw if x and str(x).strip()]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        # 只有一句：按逗号/顿号再拆
        one = parts[0] if parts else _strip_decor(script)
        sub = [_strip_decor(x) for x in re.split(r"[，,、]+", one) if x and x.strip()]
        sub = [x for x in sub if x]
        parts = sub if len(sub) >= 2 else ([one] if one else ["芝麻锤为你生成的画面"])
    # 扩展：保证至少 4 幕，每幕套用不同意象，画面各不相同
    if len(parts) < 4:
        base = parts or ["芝麻锤为你生成的画面"]
        extra = []
        for i in range(max_scenes - len(base)):
            hint = _VID_HINTS[i % len(_VID_HINTS)][0]
            # 轮转使用已有的每一句，而不是只重复第一句
            seed_line = base[i % len(base)]
            extra.append(f"{seed_line}，{hint}")
        parts = base + extra
    # 若用户给了很多幕，按意象补足区分；最多 max_scenes 幕
    seen = set()
    uniq = []
    for i, p in enumerate(parts):
        key = p
        if key in seen:
            hint = _VID_HINTS[i % len(_VID_HINTS)][0]
            p = f"{p}，{hint}"
        seen.add(key)
        uniq.append(p[:60])
    return uniq[:max_scenes]


def _hue_shift(colors, degrees):
    """把配色整体旋转色相，保证同一主题的不同幕呈现不同颜色。
    降低饱和度、压低高亮，避免荧光色，保持柔和高级的观感。"""
    import colorsys
    out = []
    for c in colors:
        r, g, b = [v / 255.0 for v in c]
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        h = (h + degrees / 360.0) % 1.0
        s = min(s, 0.55)          # 限制饱和度，避免荧光绿/荧光粉
        l = min(l, 0.62)          # 压低亮度，保持沉稳
        rr, gg, bb = colorsys.hls_to_rgb(h, l, s)
        out.append((int(rr * 255), int(gg * 255), int(bb * 255)))
    return out


def _gen_image(prompt, w=720, h=1280, timeout=60):
    """
    生成图片 bytes（JPEG）。
    优先在线 AI 生图；外部 API 不可用/付费墙时，自动用本地程序化 AI 艺术生成器兜底
    —— 依据文字关键词选主题渐变 + 光晕 + 星点 + 几何 + 标题排版，永远能出图、图随文变。
    """
    p = prompt.replace("\n", " ").strip()
    # 1) 尝试在线（免费额度可能恢复）
    try:
        url = f"{POLLINATIONS}{requests.utils.quote(p)}?width={w}&height={h}&nologo=true&model=flux&enhance=true"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
        r = requests.get(url, headers=headers, timeout=min(timeout, 12))
        if r.status_code == 200 and r.content[:2] == b"\xff\xd8":
            return r.content
    except Exception:
        pass
    # 2) 本地程序化艺术（永不失败）
    try:
        return _procedural_art(p, w, h)
    except Exception as e:
        log.warning("本地生图失败: %s", e)
        return None

def _procedural_art(prompt, w=720, h=1280, no_title=False, hue=0):
    """纯本地程序化 AI 风格艺术海报：主题渐变 + 柔光球 + 星点 + 几何 + 中文标题。
    no_title=True 时不画标题（供视频背景使用，避免与视频字幕层重复）。
    hue=色相偏移角度，用于让同一主题的多幕颜色各不相同。"""
    import math, random
    colors = _pick_theme(prompt)
    if hue:
        colors = _hue_shift(colors, hue)
    seed = abs(hash(prompt)) % (2**31)
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    c0, c1, c2, c3 = colors
    # 对角渐变 + 柔光球叠加
    glows = [(rnd.uniform(0, w), rnd.uniform(0, h*0.8), rnd.uniform(0.18, 0.5)*max(w,h), c2),
             (rnd.uniform(0, w), rnd.uniform(0, h), rnd.uniform(0.15, 0.4)*max(w,h), c3)]
    gw, gh = max(1, w//6), max(1, h//6)
    small = Image.new("RGB", (gw, gh)); sp = small.load()
    for yy in range(gh):
        for xx in range(gw):
            fx, fy = xx/gw, yy/gh
            base_t = (fx*0.5 + fy*0.5)
            if base_t < 0.34:
                t = base_t/0.34; a, b = c0, c1
            elif base_t < 0.7:
                t = (base_t-0.34)/0.36; a, b = c1, c2
            else:
                t = (base_t-0.7)/0.30; a, b = c2, c3
            r = a[0]+(b[0]-a[0])*t; g = a[1]+(b[1]-a[1])*t; bl = a[2]+(b[2]-a[2])*t
            for (gx, gy, gr, gc) in glows:
                d = math.hypot(xx/gw*w-gx, yy/gh*h-gy)
                if d < gr:
                    f = (1-d/gr)**2
                    r += (gc[0]-r)*f*0.55; g += (gc[1]-g)*f*0.55; bl += (gc[2]-bl)*f*0.55
            sp[xx, yy] = (int(min(255,r)), int(min(255,g)), int(min(255,bl)))
    im = small.resize((w, h), Image.BICUBIC)
    d = ImageDraw.Draw(im, "RGBA")
    # 星点/光尘
    for _ in range(int(w*h/2600)):
        x, y = rnd.randrange(w), rnd.randrange(h)
        rr = rnd.choice([1,1,1,2,3])
        alpha = rnd.randrange(60, 200)
        d.ellipse([x-rr,y-rr,x+rr,y+rr], fill=(255,245,220,alpha))
    # 半圆/环形几何装饰
    cx, cy = w*rnd.uniform(0.3,0.7), h*rnd.uniform(0.28,0.5)
    rad = min(w,h)*rnd.uniform(0.28,0.42)
    for k in range(3):
        rr = rad*(1-k*0.22)
        d.arc([cx-rr,cy-rr,cx+rr,cy+rr], start=rnd.randrange(0,360), end=rnd.randrange(200,359),
              fill=(255,255,255,40+k*15), width=max(1,w//160))
    # 底部暗角，保证文字可读
    for i in range(int(h*0.28)):
        y = h-int(h*0.28)+i
        a = int(180*(i/(h*0.28))**1.5)
        d.line([(0,y),(w,y)], fill=(0,0,0,a))
    if not no_title:
        d = ImageDraw.Draw(im)
        fp = globals().get("CJK_FONT")
        f_title = ImageFont.truetype(fp, max(30, w//13)) if fp and os.path.exists(fp) else ImageFont.load_default()
        f_sub = ImageFont.truetype(fp, max(16, w//26)) if fp and os.path.exists(fp) else ImageFont.load_default()
        title = prompt[:18]
        y0 = int(h*0.74)
        # 标题自动换行
        lines, cur = [], ""
        for ch in title:
            if d.textlength(cur+ch, font=f_title) > w-72 and cur:
                lines.append(cur); cur = ch
            else:
                cur += ch
        if cur: lines.append(cur)
        for ln in lines[:2]:
            d.text((36, y0), ln, font=f_title, fill=(255,246,230))
            y0 += int(w//10)
        d.text((38, h-int(h*0.07)), "芝麻锤 · AI 创作", font=f_sub, fill=(255,205,140))
    bio = io.BytesIO(); im.save(bio, format="JPEG", quality=88)
    return bio.getvalue()


def _wrap_text(draw, text, font, max_w):
    lines = []
    for para in text.split("\n"):
        line = ""
        for ch in para:
            test = line + ch
            if draw.textlength(test, font=font) <= max_w or not line:
                line = test
            else:
                lines.append(line)
                line = ch
        lines.append(line)
    return lines


def _make_frame(scene_text, idx, total, w=720, h=1280, img_bytes=None):
    """生成一帧：背景图(可选) + 场景文字 + 进度。返回 PIL.Image。"""
    if img_bytes:
        try:
            bg = Image.open(io.BytesIO(img_bytes)).convert("RGB").resize((w, h))
        except Exception:
            bg = None
    else:
        bg = None
    if bg is None:
        # 渐变兜底背景
        bg = Image.new("RGB", (w, h), (18, 17, 26))
        px = bg.load()
        for y in range(h):
            r = int(30 + 40 * y / h); g = int(20 + 30 * y / h); b = int(10 + 20 * y / h)
            for x in range(w):
                px[x, y] = (r, g, b)
    img = bg.copy()
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    # 半透明遮罩，保证文字可读
    d.rectangle([0, h // 2 - 200, w, h // 2 + 220], fill=(0, 0, 0, 120))
    img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(CJK_FONT, 44) if CJK_FONT else ImageFont.load_default()
    title = f"第 {idx}/{total} 幕"
    d.text((40, 60), title, font=ImageFont.truetype(CJK_FONT, 30) if CJK_FONT else font, fill=(230, 184, 74))
    lines = _wrap_text(d, scene_text, font, w - 80)
    y = h // 2 - 200 + 40
    for ln in lines[:6]:
        d.text((40, y), ln, font=font, fill=(243, 233, 210))
        y += 60
    return img


def _safe_text(s):
    """把文字处理成 ffmpeg drawtext 可用的单行：转义特殊字符、按长度截断。"""
    s = re.sub(r"\s+", " ", (s or "").strip())
    s = s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    return s[:48]


def _esc_font(path):
    """ffmpeg filter 里的字体路径转义（冒号需要反斜杠）。"""
    return (path or "").replace(":", "\\:").replace("\\", "/")


def make_video(script, out_path=None, duration_per_scene=5.5, use_images=True, w=720, h=1280):
    """
    把一段文字脚本做成竖屏短视频（电影感）：
    每幕一张唯美配图 + Ken Burns 缓动推拉 + 交叉溶解转场 + 字幕 + 片头片尾 + 氛围音乐。
    返回生成后的视频路径（.webm，VP8，安卓/Chrome/Firefox 原生支持，免费无专利）。
    """
    if out_path is None:
        out_path = str(TMP / f"video_{int(time.time())}.webm")
    # 分镜：智能扩展成多幕（一句话也会扩成 6 幕不同意象，杜绝"内容都一样"）
    scenes = _smart_scenes(script, max_scenes=6)

    work = TMP / ("mk_" + str(int(time.time() * 1000)))
    work.mkdir(exist_ok=True, parents=True)
    font = _esc_font(CJK_FONT)
    fps = 25

    # 1) 每幕生成唯美配图（在线优先，本地艺术兜底）
    imgs = [None] * len(scenes)
    if use_images:
        for i, s in enumerate(scenes):
            hint = _VID_HINTS[i % len(_VID_HINTS)][1]
            imgs[i] = _gen_image(f"{s}，{hint}，唯美电影画面，柔和光线，高清摄影，色彩通透", w, h)
            if imgs[i] is None:
                log.info("第%d幕配图失败，用本地艺术图", i + 1)
    img_files = []
    for i, s in enumerate(scenes):
        data = imgs[i]
        if not data:
            # 每幕强制不同色相（60° 递增）+ 不同意象词，兜底图也绝不雷同
            data = _procedural_art(s, w, h, no_title=True, hue=(i * 62) % 360)
        # 在线免费图右下角常有水印：裁掉底部约 5% 再缩放，画面更干净
        try:
            from PIL import Image as _Im
            _im = _Im.open(io.BytesIO(data)).convert("RGB")
            _cw, _ch = _im.size
            _im = _im.crop((0, 0, _cw, int(_ch * 0.95))).resize((w, h))
            _tmp = work / f"clean_{i:02d}.jpg"
            _im.save(_tmp, quality=92)
            fp = _tmp
        except Exception:
            fp = work / f"img_{i:02d}.jpg"
            with open(fp, "wb") as f:
                f.write(data)
        img_files.append(str(fp))

    # 2) 每幕做成一段带 Ken Burns 缓动 + 字幕的视频片段
    #    偶数幕缓慢推近(zoom in)，奇数幕缓慢拉远，交替产生运镜感
    segs = []
    seg_dur = duration_per_scene
    for i, imgf in enumerate(img_files):
        z = "min(zoom+0.0015,1.18)" if i % 2 == 0 else "max(zoom-0.0012,1.0)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
        cap = _safe_text(scenes[i])
        # 字幕按字数自适应字号，保证不超过画面宽度
        cap_size = 40 if len(cap) <= 12 else (32 if len(cap) <= 18 else 26)
        vf = (
            f"zoompan=z='{z}':x='{x}':y='{y}':d={int(seg_dur*fps)}:s={w}x{h}:fps={fps},"
            f"drawbox=x=0:y=ih-190:w=iw:h=190:color=black@0.42:t=fill,"
            f"drawtext=fontfile='{font}':text='{cap}':fontcolor=white:fontsize={cap_size}:"
            f"x=(w-text_w)/2:y=h-118:shadowcolor=black@0.8:shadowx=2:shadowy=2"
        )
        seg = str(work / f"seg_{i:02d}.webm")
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", imgf,
            "-vf", vf, "-t", str(seg_dur),
            "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-b:v", "1200k",
            "-auto-alt-ref", "0", "-an", seg,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            log.warning("第%d幕片段生成失败: %s", i + 1, r.stderr[-300:])
            # 兜底：静态片段
            subprocess.run([
                "ffmpeg", "-y", "-loop", "1", "-i", imgf, "-t", str(seg_dur),
                "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-b:v", "1200k",
                "-auto-alt-ref", "0", "-an", seg,
            ], capture_output=True, text=True, timeout=120)
        segs.append(seg)

    # 3) 片头标题卡（1.6 秒）
    intro = str(work / "intro.webm")
    title = _safe_text(scenes[0])[:20]
    intro_vf = (
        f"drawbox=x=0:y=0:w=iw:h=ih:color=0x0e1310:t=fill,"
        f"drawtext=fontfile='{font}':text='{title}':fontcolor=0xf6d9ab:fontsize=64:"
        f"x=(w-text_w)/2:y=(h-text_h)/2-30:shadowcolor=black@0.6:shadowx=3:shadowy=3,"
        f"drawtext=fontfile='{font}':text='芝麻锤 AI 创作':fontcolor=0x7bd88f:fontsize=34:"
        f"x=(w-text_w)/2:y=h/2+50"
    )
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x0e1310:s={w}x{h}:r={fps}:d=1.6",
        "-vf", intro_vf, "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-b:v", "1000k",
        "-auto-alt-ref", "0", "-an", intro,
    ], capture_output=True, text=True, timeout=120)

    # 片尾卡：用最后一幕做背景，叠加"感谢观看"字样，不再突然黑屏
    # 时长与 seg_dur 一致，简化 xfade 累加
    outro = str(work / "outro.webm")
    outro_bg = img_files[-1]
    outro_vf = (
        f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.35:t=fill,"
        f"drawtext=fontfile='{font}':text='感谢观看':fontcolor=0xf6d9ab:fontsize=58:"
        f"x=(w-text_w)/2:y=(h-text_h)/2-30:shadowcolor=black@0.7:shadowx=3:shadowy=3,"
        f"drawtext=fontfile='{font}':text='芝麻锤 AI 创作 · 关注我':fontcolor=0x7bd88f:fontsize=34:"
        f"x=(w-text_w)/2:y=h/2+50"
    )
    subprocess.run([
        "ffmpeg", "-y", "-loop", "1", "-i", outro_bg,
        "-vf", outro_vf, "-t", str(seg_dur),
        "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-b:v", "1000k",
        "-auto-alt-ref", "0", "-an", outro,
    ], capture_output=True, text=True, timeout=120)

    # 4) 串接：片头 + 各幕 + 片尾，用 xfade 交叉溶解（0.5 秒）
    allins = [intro] + segs + [outro]
    if len(allins) == 1:
        subprocess.run(["cp", allins[0], out_path], capture_output=True)
    else:
        fade = 0.5
        inputs = []
        for f in allins:
            inputs += ["-i", f]
        # 逐段 xfade 叠加：cur=上一步输出标签，nxt=第 i 路原始输入（不能混淆）
        filt = ""
        cur = "[0:v]"
        off = 1.6 - fade  # 片头结束后开始交叠
        for i in range(1, len(allins)):
            nxt = f"[{i}:v]"
            outlab = f"[vx{i}]"
            filt += f"{cur}{nxt}xfade=transition=fade:duration={fade}:offset={off:.2f}{outlab};"
            cur = outlab
            off += seg_dur - fade
        filt = filt.rstrip(";")
        cmd = ["ffmpeg", "-y"] + inputs + [
            "-filter_complex", filt, "-map", cur,
            "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-b:v", "1400k",
            "-auto-alt-ref", "0", "-r", str(fps), "-an", out_path,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 2000:
            log.warning("xfade 串接失败，退回简单拼接: %s", r.stderr[-300:])
            # 退回 concat（无转场，但至少有动效）
            lst = work / "concat.txt"
            with open(lst, "w") as f:
                for x in allins:
                    f.write(f"file '{x}'\n")
            subprocess.run([
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                "-c", "copy", out_path,
            ], capture_output=True, text=True, timeout=180)

    # 5) 加氛围背景音乐（合成柔和的三音和弦循环，音量压低不盖字幕）
    try:
        audio = str(work / "ambient.m4a")
        dur_est = 1.6 + len(scenes) * seg_dur
        # 用 sine 合成舒缓和弦（220/277/330Hz），淡入淡出
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=44100:duration={dur_est:.1f}",
            "-f", "lavfi", "-i", f"sine=frequency=277:sample_rate=44100:duration={dur_est:.1f}",
            "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=44100:duration={dur_est:.1f}",
            "-filter_complex",
            "[0:a]volume=0.06[a0];[1:a]volume=0.05[a1];[2:a]volume=0.04[a2];"
            "[a0][a1][a2]amix=inputs=3,afade=t=in:st=0:d=1,afade=t=out:st=" +
            f"{max(0,dur_est-2):.1f}:d=2[aout]",
            "-map", "[aout]", "-c:a", "aac", "-b:a", "96k", audio,
        ], capture_output=True, text=True, timeout=120)
        if os.path.exists(audio) and os.path.getsize(audio) > 1000:
            final = out_path.replace(".webm", "_mux.webm")
            subprocess.run([
                "ffmpeg", "-y", "-i", out_path, "-i", audio,
                "-c:v", "copy", "-c:a", "libopus", "-shortest", final,
            ], capture_output=True, text=True, timeout=180)
            if os.path.exists(final) and os.path.getsize(final) > 2000:
                os.replace(final, out_path)
    except Exception as e:
        log.warning("背景音乐合成跳过: %s", e)

    if not os.path.exists(out_path) or os.path.getsize(out_path) < 1000:
        return "（视频合成失败）"
    return out_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # 自测
    print("CJK字体:", CJK_FONT)
    t = ocr_image("/tmp/ocr_cn.png")
    print("OCR自测:", repr(t[:80]))
    v = make_video("春天来了，万物复苏。小鱼在河里欢快地游。太阳升起来，照亮了大地。", out_path="/tmp/demo.mp4")
    print("视频生成:", v, os.path.getsize(v) if os.path.exists(v) else "")
