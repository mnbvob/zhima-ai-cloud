# 芝麻锤AI · 容器镜像（用于魔搭创空间 / Hugging Face Spaces / 任意 Docker 平台）
# 构建：docker build -t zhima .
# 运行：docker run -p 7860:7860 -e PORT=7860 zhima
#
# 说明：
#  - 魔搭创空间与 HF Spaces 的 Docker SDK 都要求应用监听 7860，故默认 PORT=7860；
#    其它平台可用 -e PORT=8088 覆盖。
#  - 采用清华 pip 镜像 + 超时/重试，避免全新环境构建时卡在联网。
#  - 本地 7B 模型与 QQ 机器人凭证非必需：缺失时自动跳过，
#    AI 走 Pollinations 等免费后端兜底，游戏走"秒开可玩模板"，容器可直接跑起来。
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=7860

WORKDIR /app

# 仅拷贝依赖清单，利用 Docker 层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir \
      --index-url https://mirrors.cloud.tencent.com/pypi/simple/ \
      --timeout 30 --retries 3 \
      -r requirements.txt

# 拷贝全部源码（.dockerignore 已排除日志/媒体/本地模型/部署脚本）
COPY . .

# 保证存储目录与空索引存在（临时盘/命名卷首次挂载后自愈）
RUN mkdir -p storage games data media logs && \
    { [ -f storage/index.json ] || echo '[]' > storage/index.json; } && \
    { [ -f games/index.json ] || echo '[]' > games/index.json; }

# 容器级健康检查：崩溃/假死时编排器可据此自愈
HEALTHCHECK --interval=30s --timeout=6s --start-period=25s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8091')+'/health',timeout=4).status==200 else 1)" || exit 1

# 应用监听 7860（魔搭/HF Docker SDK 要求）；gunicorn.conf.py 从 PORT 环境变量读取
EXPOSE 7860

# 生产级 ASGI：gunicorn 多 worker + uvicorn worker
CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]
