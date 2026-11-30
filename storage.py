#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 存储与上传模块（含人机验证）
=====================================
- 上传文件落盘到 storage/ 目录，并维护 index.json 元数据索引（重启不丢，升级了原内存态存储）
- 上传前必须完成「人机验证」：服务端签发算术题 + HMAC 签名 token（含过期），
  无需任何第三方验证码 Key，纯离线即可挡住 trivial 机器人
- 所有文件名做安全处理，下载/删除接口均防目录穿越
"""
import os
import time
import json
import hmac
import hashlib
import base64
import secrets
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
INDEX_FILE = os.path.join(STORAGE_DIR, "index.json")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024          # 单文件上限 20MB
CAPTCHA_SECRET = os.environ.get("CAPTCHA_SECRET") or "zhima-captcha-2026"
CAPTCHA_TTL = 300                            # 验证码有效期 5 分钟

os.makedirs(STORAGE_DIR, exist_ok=True)

_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
    ".txt": "text/plain", ".md": "text/markdown", ".json": "application/json",
    ".html": "text/html", ".htm": "text/html", ".css": "text/css",
    ".js": "application/javascript", ".pdf": "application/pdf",
    ".zip": "application/zip", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".mp4": "video/mp4", ".webm": "video/webm", ".csv": "text/csv",
}


# ===================== 人机验证（服务端签发算术验证码） =====================
def make_captcha():
    """生成一道简单加法题 + 签名 token（含过期时间）。"""
    a = secrets.randbelow(20) + 1
    b = secrets.randbelow(20) + 1
    payload = {"a": a, "b": b, "exp": int(time.time()) + CAPTCHA_TTL}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    sig = hmac.new(CAPTCHA_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return {"q": f"{a} ＋ {b} = ?", "token": raw + "." + sig}


def verify_captcha(token, answer):
    """校验用户答案 + token 签名 + 未过期。任一不满足即拒绝。"""
    if not token or answer is None or answer == "":
        return False
    try:
        raw, sig = token.rsplit(".", 1)
        expect = hmac.new(CAPTCHA_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, sig):
            return False
        payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
        if int(time.time()) > int(payload.get("exp", 0)):
            return False
        return str(int(payload["a"]) + int(payload["b"])) == str(answer).strip()
    except Exception:
        return False


# ===================== 存储索引（持久化元数据） =====================
def _load_index():
    try:
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save_index(items):
    tmp = INDEX_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, INDEX_FILE)


def list_files():
    items = _load_index()
    items.sort(key=lambda x: x.get("ctime", 0), reverse=True)
    return items


def _safe_ext(name):
    ext = os.path.splitext(name)[1].lower()
    ext = "".join(ch for ch in ext if ch.isalnum() or ch == ".")
    return ext[:12]


def _guess_mime(name):
    return _MIME.get(os.path.splitext(name)[1].lower(), "application/octet-stream")


def save_file(filename, data: bytes):
    """保存上传文件，返回元数据。文件过大抛 ValueError。"""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件过大（单文件上限 20MB）")
    orig = (os.path.basename(filename) or "未命名")[:120]
    fid = uuid.uuid4().hex
    saved = fid + _safe_ext(orig)
    with open(os.path.join(STORAGE_DIR, saved), "wb") as f:
        f.write(data)
    item = {
        "id": fid,
        "saved": saved,
        "orig": orig,
        "size": len(data),
        "ctime": int(time.time()),
        "mime": _guess_mime(saved),
    }
    items = _load_index()
    items.append(item)
    _save_index(items)
    return item


def get_meta(name):
    return next((x for x in list_files() if x.get("saved") == name), None)


def get_file_path(name):
    """防目录穿越：仅允许 storage 目录内的已知文件名。"""
    name = os.path.basename(name)
    if not name or ".." in name or "/" in name:
        return None
    p = os.path.join(STORAGE_DIR, name)
    return p if os.path.isfile(p) else None


def delete_file(name):
    p = get_file_path(name)
    if not p:
        return False
    try:
        os.remove(p)
    except OSError:
        return False
    items = [x for x in _load_index() if x.get("saved") != name]
    _save_index(items)
    return True
