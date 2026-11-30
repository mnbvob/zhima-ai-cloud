# -*- coding: utf-8 -*-
"""
芝麻锤 · 生产级 ASGI 服务配置（开源 gunicorn + uvicorn worker）
==============================================================
替代原先的单进程 `python3 app.py`（开发服务器），用 gunicorn 进程管理器跑多 worker：
  - 多进程并发，吃满多核，移动端高并发不卡
  - 请求/优雅超时、max_requests 防内存泄漏、HUP 热重启
  - 配合 app.py 内的「主锁」保证 Bot/看门狗只在 1 个 worker 里跑，不会重复拉起
  - 前端的 gzip 已由 Starlette GZipMiddleware 处理；此处负责进程与连接层

启动（生产）：
  gunicorn -c gunicorn.conf.py app:app
回退（开发）：
  python3 app.py
"""
import os
import multiprocessing

PORT = int(os.environ.get("PORT", os.environ.get("ZHIMA_PORT", "8091")))
BIND = f"0.0.0.0:{PORT}"

# ---- 进程模型 ----
# 默认按 CPU 核数起 worker（上限 4，避免小内存机被撑爆）；可用 GUNICORN_WORKERS 覆盖
_workers = int(os.environ.get("GUNICORN_WORKERS", "0"))
workers = _workers if _workers > 0 else min(multiprocessing.cpu_count() or 1, 4)
worker_class = "uvicorn.workers.UvicornWorker"   # ASGI worker（开源）
threads = 2                                       # 每个 worker 内的 IO 线程
worker_connections = 1000
preload_app = True                                # 主进程预加载，worker 间共享只读内存

# ---- 超时与稳定性 ----
timeout = 120                                      # 单请求最长处理时间（秒）
graceful_timeout = 30                              # 优雅停机的宽限
keepalive = 5                                      # keep-alive 秒数
max_requests = 2000                                # 每个 worker 处理 N 请求后自重启（防内存泄漏）
max_requests_jitter = 200
reload = False                                     # 生产关闭热重载

# ---- 日志 ----
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" %(D)sμs'

# ---- 反向代理（nginx / 网关）透传真实客户端 IP ----
forwarded_allow_ips = "*"
proxy_allow_ips = "*"
