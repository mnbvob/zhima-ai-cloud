#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · Ollama 云端 API 密钥网关
===============================================================================
用户提供的 Ollama API 密钥只放在服务器本机的私有文件 / 进程环境变量里，
绝不写进任何 .py 源码、config.json、前端页面、自动生成的手机专属服务器源码，
也绝不打进公开的一键部署包（打包脚本会做明文扫描校验）。

读取优先级：
  1) OLLAMA_API_KEY 环境变量（容器 / 临时覆盖，最高优先级）
  2) ZHIMA_OLLAMA_KEY_FILE 指定的私有文件
  3) /root/.config/zhima/ollama.key   （chmod 600，主副本，项目目录之外）
  4) <项目>/.secrets/ollama.key       （自建部署可选，默认不预置）

额度状态：密钥有效但账户未开通额度时 Ollama 返回 HTTP 402，本模块如实标记
quota=false，对话自动回退原有免费链路；额度到账后无需改代码、无需重启，
最多 3 分钟自动启用云端模型。
"""
import os
import json
import time
import threading
import urllib.request
import urllib.error

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
API_CHAT = "https://ollama.com/api/chat"
DEFAULT_MODEL = "gpt-oss:20b"

KEY_FILES = (
    os.environ.get("ZHIMA_OLLAMA_KEY_FILE", ""),
    "/root/.config/zhima/ollama.key",
    os.path.join(BASE_DIR, ".secrets", "ollama.key"),
)


def load_key():
    """读取私钥。只用于服务端进程内，任何 HTTP 响应都不会返回它。"""
    k = (os.environ.get("OLLAMA_API_KEY") or "").strip()
    if k:
        return k
    for p in KEY_FILES:
        if not p or not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        return line
        except Exception:
            pass
    return ""


def install_env():
    """主服务启动时把私钥读进环境变量；自动建站启动的实例子进程会继承它。"""
    k = load_key()
    if k:
        os.environ["OLLAMA_API_KEY"] = k
    return bool(k)


def model():
    return (os.environ.get("OLLAMA_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


_LOCK = threading.Lock()
_STATE = {"checked": 0.0, "configured": False, "authenticated": False,
          "quota": False, "reason": "尚未检测", "model": DEFAULT_MODEL}


def _request(payload, key, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_CHAT, data=data, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key,
                 "User-Agent": "zhima-hammer/7.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _probe(timeout=12):
    key = load_key()
    d = {"configured": bool(key), "authenticated": False, "quota": False,
         "model": model()}
    if not key:
        d["reason"] = "未找到密钥文件（仅存于服务器本机私有目录）"
        return d
    d["authenticated"] = True       # 401 会在下面改回 False
    try:
        r = _request({"model": model(), "stream": False,
                      "messages": [{"role": "user", "content": "hi"}],
                      "options": {"num_predict": 1}}, key, timeout)
        txt = ((r.get("message") or {}).get("content") or "").strip()
        d["quota"] = bool(txt)
        d["reason"] = "云端模型可正常调用" if txt else "接口返回空内容"
    except urllib.error.HTTPError as e:
        if e.code == 401:
            d["authenticated"] = False
            d["reason"] = "密钥无效或已被撤销（HTTP 401）"
        elif e.code == 402:
            d["reason"] = "账户未开通额度 / 未订阅（HTTP 402）"
        elif e.code == 429:
            d["reason"] = "请求过于频繁或额度用尽（HTTP 429）"
        else:
            d["reason"] = "Ollama 返回 HTTP %s" % e.code
    except Exception as e:
        d["reason"] = "网络异常：%s" % type(e).__name__
    return d


def status(refresh=False, ttl=180):
    """只读额度状态，绝不返回密钥明文。"""
    with _LOCK:
        now = time.time()
        if refresh or not _STATE["checked"] or now - _STATE["checked"] > ttl:
            _STATE.update(_probe())
            _STATE["checked"] = now
        out = dict(_STATE)
    checked = out.pop("checked", now)
    out["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(checked))
    out["hint"] = ("到 https://ollama.com/plans 添加额度或订阅；之后无需改代码、"
                   "无需重启，系统自动启用 Ollama 云端模型"
                   if (out["configured"] and out["authenticated"] and not out["quota"])
                   else "")
    return out


def chat(message, system="", timeout=30):
    """调用 Ollama 云端模型，返回 (reply, None) 或 (None, 错误原因)。"""
    key = load_key()
    if not key:
        return None, "未配置密钥"
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": str(message)[:4000]})
    try:
        r = _request({"model": model(), "stream": False, "messages": msgs,
                      "options": {"num_predict": 512}}, key, timeout)
        txt = ((r.get("message") or {}).get("content") or "").strip()
        if not txt:
            return None, "云端返回空内容"
        with _LOCK:
            _STATE.update({"configured": True, "authenticated": True, "quota": True,
                           "reason": "云端模型可正常调用", "model": model(),
                           "checked": time.time()})
        return txt, None
    except urllib.error.HTTPError as e:
        return None, ("账户未开通额度 / 未订阅" if e.code == 402
                      else "密钥无效或已撤销" if e.code == 401
                      else "Ollama HTTP %s" % e.code)
    except Exception as e:
        return None, "网络异常：" + type(e).__name__


if __name__ == "__main__":
    install_env()
    print(json.dumps(status(refresh=True), ensure_ascii=False, indent=2))
