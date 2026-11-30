# 芝麻锤 AI · 免费云端版（魔搭创空间 / Hugging Face Spaces 通用）

一个中文 AI 网站：聊天创作、AI 图片/视频、AI 导演成片、8 款小游戏、AI 实验室，全部免费。

> 推荐用**魔搭创空间**部署（国内直连、手机号注册、2核16G 永久免费）。
> 详见教程：`https://github.com/mnbvob/zhima-ai-cloud` 同目录或工作区的《芝麻锤AI-魔搭创空间部署教程.md》。

## 部署（魔搭创空间，国内直连免费）

1. 注册 https://modelscope.cn（手机号）+ 实名认证
2. 头像 → **创建创空间** → SDK 选 **Docker**
3. 导入本仓库，或上传全部文件（含 Dockerfile、ms_deploy.json）
4. 等 `Building` 变 `Running`，打开 `https://modelscope.cn/studios/你的用户名/空间名`

`ms_deploy.json` 已配好：`sdk_type=docker`、免费档 `platform/2v-cpu-16g-mem`、端口 `7860`。

## 功能

| 入口 | 说明 |
|---|---|
| 💬 聊天 | 中文对话，免费 AI 后端自动兜底 |
| 🎨 创作 | 一句话生成图片 / 视频，分镜成片 |
| 🎮 游戏 | 8 款即开即玩的小游戏 |
| 🔬 AI 实验室 | 搜索 / 工具箱 |

## 配置（可选）

云端**无需任何密钥**即可运行：凭证留空时自动走免费 AI 后端（Pollinations 等）。
若需接入自己的服务，在平台的「环境变量」里添加 `ADMIN_PASS`、`SHARE_CODE` 等。

应用监听 `PORT`（平台自动设为 `7860`），健康检查在 `/health`。

## 技术栈

FastAPI + gunicorn/uvicorn + Docker；前端原生 HTML/CSS/JS（ATELIER 设计语言）。
