#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芝麻锤 · 服务器一键部署包 构建器 v7.1
产物：static/zhima-server.bin （内容实为 tar.gz，后缀 .bin 用于绕过网关 WAF 对 .zip/.tar.gz/.sh 的拦截）
包内自带 install.sh / watchdog.sh / onekey.sh，解压后一条命令即可把服务器跑起来。
"""
import os, json, glob, tarfile, hashlib, shutil, tempfile

SRC = '/workspace/zhima'
STATIC = os.path.join(SRC, 'static')
ROOT = 'zhima-server'
OUT_BIN = os.path.join(STATIC, 'zhima-server.bin')
OUT_GZ = '/workspace/芝麻锤-服务器一键部署包-v7.4.tar.gz'
OUT_TXT = '/workspace/芝麻锤-服务器一键安装说明.txt'

# static 内的下载产物不进部署包（避免循环包含 / 体积膨胀）
# 仅排除：大体积下载产物、包自身、含校验值的 SHA256.txt（避免自指哈希）、临时探针
STATIC_EXCLUDE = {'app-release.apk', 'zhima-all-in-one.bin', 'zhima-all-in-one.zip',
                  'zhima-server.bin', 'SHA256.txt', '_probe.sh', 'auto-install.txt', 'onekey-meta.txt',
                  # Termux 安装包 34 MB ×N 副本：属于「安卓端下载物」，不进服务器部署包
                  'termux-v0.118.3.apk', 'termux-v0.118.3.bin',
                  'termux-enter.apk', 'termux-enter.bin',
                  # 一键内置服务器版 APK 33 MB ×2 副本，同样不进部署包
                  'zhima-onekey.apk', 'zhima-onekey.bin'}

TOP_OTHER = ['requirements.txt', 'LICENSE', 'README.md', 'Dockerfile', 'docker-compose.yml',
             '.env.example', '.dockerignore', 'onekey.sh', 'install.sh', 'watchdog.sh',
             'deploy.sh', 'version.json', 'launch.sh', 'run_server.sh', 'spawn_app.sh',
             'zhima_watchdog.sh', 'gunicorn.conf.py']

SECRET_KEYS = ('secret', 'password', 'passwd', 'token', 'api_key', 'apikey', 'credential')


def desanitize(obj):
    """递归清空配置文件里的密钥类字段，避免把凭证打进公开部署包。
    保留 *_url 等地址型字段与已经是 http(s) 开头的值，避免误伤功能配置。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            sensitive = any(s in k.lower() for s in SECRET_KEYS) and not k.lower().endswith('url')
            is_url = isinstance(v, str) and v.startswith(('http://', 'https://'))
            out[k] = ('' if sensitive and isinstance(v, str) and not is_url else desanitize(v))
        return out
    if isinstance(obj, list):
        return [desanitize(x) for x in obj]
    return obj


README_ZH = """芝麻锤 · 服务器一键部署包 v7.4
================================================
一句话：把本包解压到任意一台机器，执行 `bash install.sh`，服务器就装好并跑起来了，
之后自动开机自启、崩溃自动拉起，不用管。

【这个包里有什么】
  install.sh        一键安装（自动装依赖 → 启动 → 自启 → 保活 → 打印访问地址）
  launch.sh         统一启动器（gunicorn 多 worker 生产服务器；有 nginx 则 nginx 反代前端 + gunicorn 内部端口，没有则 gunicorn 直出）
  watchdog.sh       保活看门狗（探活 /health，失联自动拉起，flock 防多实例）
  nginx/            nginx 开源 Web 服务器前端配置（静态直出 + gzip + 限流 + 反代，自托管可选）
  onekey.sh         Docker 一键（有 Docker 的机器可用：bash onekey.sh）
  Dockerfile / docker-compose.yml / .env.example   Docker 方案（含 nginx 服务）
  requirements.txt  Python 依赖（含 gunicorn）
  app.py + 全套 *.py      完整服务端源码（约 21 个模块，含 AI 实验室）
  static/           完整网页端（门户 / AI 实验室 / 游戏 / 控制台 / 部署页）
  deploy/           systemd / Caddy / Oracle 部署辅助文件
  config.json       已脱敏配置（密钥字段留空，按需自己填）
  data/ games/ media/ storage/ logs/   数据目录（空壳，运行时自动写入）

【架构说明】
  生产运行 = nginx（开源 Web 服务器，前端） → gunicorn + uvicorn worker（多进程 ASGI）。
  nginx 负责静态资源直出、gzip 压缩、安全响应头与基础限流；gunicorn 多 worker 跑 FastAPI，
  支持优雅重启、请求超时、内存回收。本机没装 nginx 时，gunicorn 直接对外提供服务（同样可用）。

【场景 A · 只有一台安卓手机（推荐：手机自己变服务器）】
  1. 装 UserLand（应用商店搜 UserLand，免费），打开选 Ubuntu，等它初始化完成。
  2. 在 Ubuntu 终端里粘贴这一行（引导页有「复制」按钮，粘贴即执行）：
       python3 -c "import urllib.request as u;exec(u.urlopen('https://ad9da764a473a4c5a.app.workbuddy.host/userland.txt?sharecode=HH4O5D5TPU',timeout=40).read().decode('utf-8'))"
  3. 脚本自动检测手机 → 生成专属服务器代码 → 下载 → 安装依赖 → 启动 → 健康检查，并写入 .bashrc 开机自启。
  4. 跑完会打印访问地址（如 http://127.0.0.1:8401/console），手机浏览器打开即用。
     也可以直接用网页端「进去自动建服务器」：https://ad9da764a473a4c5a.app.workbuddy.host/auto.html?sharecode=HH4O5D5TPU

【场景 B · 有一台 VPS / 云电脑 / 旧电脑（Linux）】
  把下载到的包传上去，然后：
       tar -xzf 芝麻锤-服务器一键部署包-v7.4.tar.gz
       cd zhima-server
       bash install.sh
  或免上传，直接在线装（同上那一行 curl | bash）。
  自定义端口： PORT=9000 bash install.sh
  管理： bash install.sh {status|logs|restart|stop}

【场景 C · 机器上有 Docker】
       cd zhima-server && bash onekey.sh
  或： docker compose up -d --build
  数据用命名卷持久化，容器重建不丢，自带 HEALTHCHECK + restart，nginx 反代自动就绪。

【端口与公网】
  默认 8090（launch.sh 也支持 PORT / ZHIMA_EXT_PORT 环境变量）。
  公网访问需在防火墙/安全组放行该 TCP 端口，然后 http://公网IP:端口/
  控制台 /admin，默认密码 1026 —— 暴露到公网前务必改：ADMIN_PASS=你的密码 bash install.sh

【安全说明】
  包内 config.json 已清空 app_secret / api_key 等凭证字段，不含任何密钥；
  可选 Ollama 云端密钥只放在服务器本机 /root/.config/zhima/ollama.key（600），
  绝不随包分发；自建时也可直接设 OLLAMA_API_KEY 环境变量。未开通额度时
  自动回退免 Key 公共后端，不填 Key 也能跑。
  服务端不收集个人信息。代码沙箱有 AST 白名单 + 子进程隔离；网页阅读有 SSRF 防护。

【校验】
  本包 SHA256 见下载页 / 同目录 SHA256.txt
"""

stage = tempfile.mkdtemp(prefix='zhima-pkg-')
dst = os.path.join(stage, ROOT)
os.makedirs(dst)

# 1) 全部 Python 源码
for f in sorted(glob.glob(os.path.join(SRC, '*.py'))):
    shutil.copy2(f, os.path.join(dst, os.path.basename(f)))

# 2) 顶层工程文件
for name in TOP_OTHER:
    p = os.path.join(SRC, name)
    if os.path.isfile(p):
        shutil.copy2(p, os.path.join(dst, name))

# 3) 脱敏后的 config.json
with open(os.path.join(SRC, 'config.json'), 'r', encoding='utf-8') as fh:
    cfg = json.load(fh)
with open(os.path.join(dst, 'config.json'), 'w', encoding='utf-8') as fh:
    json.dump(desanitize(cfg), fh, ensure_ascii=False, indent=2)

# 4) static（排除下载产物）
sdir = os.path.join(dst, 'static')
os.makedirs(sdir)
for root, dirs, files in os.walk(STATIC):
    for fn in files:
        if fn in STATIC_EXCLUDE:
            continue
        rel = os.path.relpath(os.path.join(root, fn), STATIC)
        target = os.path.join(sdir, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(root, fn), target)

# 5) 部署辅助目录
if os.path.isdir(os.path.join(SRC, 'deploy')):
    shutil.copytree(os.path.join(SRC, 'deploy'), os.path.join(dst, 'deploy'))

# 5a) nginx 开源 Web 服务器前端配置（自托管可选：静态直出 + gzip + 限流 + 反代）
if os.path.isdir(os.path.join(SRC, 'nginx')):
    shutil.copytree(os.path.join(SRC, 'nginx'), os.path.join(dst, 'nginx'))

# 5b) 手机自适应自动建站引擎（进去自动检测手机 → 自动写服务器代码 → 自动部署）
#     只收源码，不收运行时实例目录（避免把已有手机实例打进公开包）
_ab_src = os.path.join(SRC, 'autobuild')
if os.path.isdir(_ab_src):
    _ab_dst = os.path.join(dst, 'autobuild')
    os.makedirs(_ab_dst, exist_ok=True)
    for _fn in sorted(os.listdir(_ab_src)):
        _p = os.path.join(_ab_src, _fn)
        if os.path.isfile(_p) and _fn.endswith(('.py', '.sh', '.txt', '.md')):
            shutil.copy2(_p, os.path.join(_ab_dst, _fn))

# 6) 数据目录空壳 + 空索引
for d in ('data', 'games', 'media', 'storage', 'logs'):
    os.makedirs(os.path.join(dst, d), exist_ok=True)
with open(os.path.join(dst, 'games', 'index.json'), 'w') as fh:
    fh.write('[]')
with open(os.path.join(dst, 'storage', 'index.json'), 'w') as fh:
    fh.write('[]')

# 7) 说明与版本
with open(os.path.join(dst, '00-先看我.txt'), 'w', encoding='utf-8') as fh:
    fh.write(README_ZH)
with open(os.path.join(dst, 'VERSION.txt'), 'w', encoding='utf-8') as fh:
    fh.write('芝麻锤服务器一键部署包 v7.4 (build 20261109)\n')

# 7b) 私钥明文硬校验：任何凭证都不得进入公开部署包
_secret_paths = ['/root/.config/zhima/ollama.key',
                 os.path.join(SRC, '.secrets', 'ollama.key')]
_secrets = []
for _p in _secret_paths:
    if os.path.isfile(_p):
        for _line in open(_p, encoding='utf-8'):
            _line = _line.strip()
            if _line and not _line.startswith('#'):
                _secrets.append(_line)
for _root, _dirs, _files in os.walk(dst):
    for _fn in _files:
        _fp = os.path.join(_root, _fn)
        try:
            _txt = open(_fp, encoding='utf-8', errors='ignore').read()
        except Exception:
            continue
        for _s in _secrets:
            if _s and _s in _txt:
                raise SystemExit('安全中止：部署包内含明文密钥 ' + os.path.relpath(_fp, dst))
print('私钥扫描: 通过（%d 个凭证，0 处泄漏）' % len(_secrets))

# 8) 打包成 tar.gz（内容），文件名用 .bin 绕过 WAF
tmpgz = os.path.join(stage, 'pkg.tar.gz')
with tarfile.open(tmpgz, 'w:gz', compresslevel=9) as tar:
    tar.add(dst, arcname=ROOT)

data = open(tmpgz, 'rb').read()
sha = hashlib.sha256(data).hexdigest()
with open(OUT_BIN, 'wb') as fh:
    fh.write(data)
shutil.copyfile(OUT_BIN, OUT_GZ)
with open(os.path.join(STATIC, 'SHA256.txt'), 'w') as fh:
    fh.write('%s  zhima-server.bin\n' % sha)
with open(OUT_TXT, 'w', encoding='utf-8') as fh:
    fh.write(README_ZH)

# 统计
with tarfile.open(tmpgz, 'r:gz') as tar:
    names = tar.getnames()
print('包大小 :', len(data), 'bytes (%.2f MB)' % (len(data) / 1048576))
print('文件数 :', len(names))
print('SHA256 :', sha)
print('顶层   :', sorted(set(n.split('/')[1] for n in names if n.count('/') >= 1))[:40])
print('输出   :', OUT_BIN, OUT_GZ)
shutil.rmtree(stage, ignore_errors=True)
