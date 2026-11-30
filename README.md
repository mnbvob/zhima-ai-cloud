# 芝麻锤 AI · 免费云端版

一个中文 AI 网站：聊天创作、AI 图片/视频、AI 导演成片、8 款小游戏、AI 实验室、下载中心，全部免费。

> 本页面由 Hugging Face Spaces 免费托管。首次启动需 2–5 分钟构建，之后秒开。

## 功能

| 入口 | 说明 |
|---|---|
| 💬 聊天 | 中文对话，免费 AI 后端自动兜底，断网也能用游戏/模板 |
| 🎨 创作 | 一句话生成图片 / 视频，分镜成片 |
| 🎮 游戏 | 8 款即开即玩的小游戏 |
| 🔬 AI 实验室 | 搜索 / 工具箱 |
| 📥 下载中心 | 安卓 App、世界盒子 AI、Termux、部署包、模组等精选资源 |

## 部署（Hugging Face Spaces，永久免费）

1. 注册 https://huggingface.co（只需邮箱）
2. 头像 → **New Space** → SDK 选 **Docker** → 硬件 **CPU basic（免费）** → 可见性 **Public**
3. 本仓库已是完整源码：在 Space 页面点 **Files → Add file → Upload files** 上传全部文件，或直接 **Link a repository** 关联本仓库 → **Commit**
4. 等状态从 `Building` 变成 `Running`，打开 `https://你的用户名-仓库名.hf.space` 即可

## 配置（可选）

云端**无需任何密钥**即可运行：QQ 机器人凭证留空时自动走免费 AI 后端（Pollinations 等），游戏走内置模板。

若需接入自己的 AI / QQ 机器人，在 Space 的 **Settings → Variables and secrets** 添加：

| 变量 | 说明 |
|---|---|
| `ADMIN_PASS` | 控制台口令，默认 `1026` |
| `QQ_APP_ID` / `QQ_APP_SECRET` | QQ 官方机器人凭证（可选） |
| `SHARE_CODE` | 托管网关分享码（可选） |

应用监听 `PORT` 环境变量（HF 自动设为 `7860`），健康检查在 `/health`。

## 技术栈

FastAPI + gunicorn/uvicorn + Docker；前端原生 HTML/CSS/JS（ATELIER 设计语言）。
