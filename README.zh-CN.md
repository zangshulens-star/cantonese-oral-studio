# 粵語口語跟讀工坊 · Cantonese Oral Studio

> **[English](./README.md)** | **中文文档**
>
> 把任意粤语教材页面、日常对话截图或生词表，一键转化为带逐字粤拼扫色的卡拉 OK 跟读音频、零依赖离线 HTML 跟读网页，以及适配微信直传的 `< 10 MB` 竖屏 MP4 跟读视频 —— 内置免费微软 Edge 香港粤语神经语音，开箱即用。

---

## 效果预览与示例素材

[`docs/assets/`](./docs/assets/) 目录下的全部演示图片与视频均为 **100% 原创、MIT 协议开源素材**，由本工具直接生成（不含任何版权教材扫描件或个人隐私信息）：

![粵語口語跟讀工坊三栏工作台预览](./docs/assets/workbench-demo.png)

| 输入 · 无版权示例讲义（可直接粘贴进工坊测试识图） | 输出 · 9:16 微信唱 K 竖屏视频效果 |
| :---: | :---: |
| <img src="./docs/assets/sample-textbook-page.png" alt="无版权粤语示例讲义页" width="380" /> | <img src="./docs/assets/karaoke-frame.png" alt="微信 9:16 唱 K 竖屏视频关键帧" width="240" /> |
| [`docs/assets/sample-textbook-page.png`](./docs/assets/sample-textbook-page.png) | **下载/试听演示视频：** [`docs/assets/karaoke-demo.mp4`](./docs/assets/karaoke-demo.mp4)（`14.3 s`，`~182 KB`，H.264 + 44.1 kHz AAC） |

> **GitHub 展示小贴士**：GitHub 仓库内的相对路径 `.mp4` 链接默认展示为文件下载入口；发布到 GitHub 后，如需在 README 页面内直接内联播放带声音的演示视频，可将 `docs/assets/karaoke-demo.mp4` 拖入 GitHub 网页版 README 编辑器自动转为内联播放器链接。

---

## 核心特性

- **截图直出跟读队列（不限教材）**：支持在左侧 AI 面板直接按 `Ctrl+V` 粘贴或拖入任意粤语课本、对话卡片、学习笔记截图，自动忽略手写涂鸦并严格按从上到下原顺序提取例句。
- **简繁混用无痛支持**：完整保留你输入的简体、繁体或简繁混排原字（例如 `你今日开会要唔要 OT 呀？`），后台自动通过 OpenCC `s2hk` 与 `ToJyutping` 标注地道香港粤拼（支持香港粤语扩展字如 `𨋢`）。
- **粤语教材专用整理工具**：
  - 一键 **简体 ↔ 香港繁体** 批量转换；
  - 一键 **拆分斜杠 `/` 双句**（如 `唔好急，慢慢嚟！/咪急，慢慢嚟！`、`呢/嗰杯凍檸茶幾好飲。`）；
  - 自动清理 **括号异体字与普通话释义**（如 `噉(咁)` 自动按 `咁` 朗读，避免重复念字），并支持逐句自定义 TTS 读音微调。
- **三档语速 · 重复朗读 · 跟读留白**：
  - 免费调用微软 Edge 香港粤语神经声线（曉曼女声、雲龍男声、曉佳女声），内置 SHA-256 磁盘缓存与 3 路并发控制；
  - 支持 **慢速 (-25%) / 中速 (-10%) / 常速 (0%)** 三档语速、每句 **1–5 次重复**，以及 **无 / 短 1.2s / 自适应（1×句长）/ 长 2.5s** 四种跟读留白模式，并带「請跟讀…」倒计时进度条。
- **三种随身复习导出格式**：
  1. **合并音频（`merged.mp3`）** + 精确到每个字的 `timeline.json`；
  2. **离线唱 K 网页（`karaoke.html`）**：单个零外部 CDN 的离线 HTML 文件（内嵌 Base64 MP3），支持逐字金色扫色、粤拼注音、A-/A+ 字体缩放、单句循环与段落目录直跳，导出后手机平板断网也能练；
  3. **微信 `< 10 MB` 自适应唱 K 视频（`wechat_karaoke.mp4`）**：9:16 竖屏高清视频，采用通用 H.264 Main Level 3.1 + 44.1 kHz 立体声 AAC-LC 编码，通过 4 档自适应压缩阶梯将目标体积控制在 `<= 9.4 MB`（`9,400,000` 字节）并严格执行 `< 10,000,000` 字节（十进制 10 MB）硬上限；若极端超长内容在所有档位下均无法压入上限，则干净报错而不会写出超限文件。
- **有/无视觉 API Key 都能畅用**：
  - 支持任意 **OpenAI 兼容视觉 API**（OpenAI / Gemini / Moonshot Kimi / 通义千问 Qwen-VL / OpenRouter）、**本地 Ollama 视觉模型**、可选 **本地 Kimi Loopback**；
  - 即使 **完全不配 API Key**，也支持零门槛 **零密钥模式**：队列编辑、粤拼标注、「复制识图提示词 + 粘贴导入」以及已导出的 HTML/MP4 回放全部在本地运行（**未命中本地缓存的语音合成会联网请求微软 Edge 免费在线 TTS 服务**）。

---

## 快速开始

### 环境要求

- **Python 3.12 或 3.13** + **[uv](https://docs.astral.sh/uv/)**
- **Node.js 20+**（全新克隆仓库时**必须安装**，用于构建被 `.gitignore` 忽略的 `frontend/dist/` 前端产物）
- *无需手动安装 FFmpeg，项目通过 `imageio-ffmpeg` 自动内置。*

### 一键启动

**Windows (PowerShell)：**

```powershell
.\start.ps1
```

在 Windows 上，`start.ps1` 会在首次运行时自动构建 `frontend/dist/`，并在健康检查就绪后**自动调用默认浏览器打开 `http://127.0.0.1:8765`**（如需禁用自动打开浏览器，可加 `-NoBrowser`）。

**macOS / Linux：**

```bash
chmod +x start.sh
./start.sh
```

在 macOS / Linux 上，`start.sh` 会在首次运行时自动构建 `frontend/dist/`，并在终端**打印本地访问地址（`http://127.0.0.1:8765`）**，请手动在浏览器中打开。

两个启动脚本默认均仅监听本地回环地址（`127.0.0.1`，亦允许 `localhost` 与 `::1`）。若指定非回环监听地址（如 `0.0.0.0`），脚本将默认拒绝启动，除非显式传入 `-AllowRemote`（`start.ps1`）或 `--allow-remote`（`start.sh`）。

打开页面后，点击中间队列的 **「📚 载入示例语料」**，无需配置任何 API Key 即可立即体验完整的粤语跟读合成、唱 K 预览与 MP4/HTML 导出！

### 手动安装与开发运行

```bash
# 1. 安装后端 Python 依赖
uv sync

# 2. 构建前端静态资源（需要 Node.js 20+）
cd frontend
npm install
npm run build
cd ..

# 3. 启动本地单端口服务（同时托管 API 与前端界面）
uv run uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

如需单独运行 Vite 前端开发服务器（`cd frontend && npm run dev`），请在 `.env` 中显式配置 `CORS_ALLOW_ORIGINS=http://127.0.0.1:5173,http://localhost:5173`。

---

## AI 识图配置指南（三种方式任选）

先在项目根目录复制环境变量模板：

```bash
cp .env.example .env
```

### 方式一：配置任意 OpenAI 兼容视觉 API（推荐）

在 `.env` 中填入以下任意一家服务商的参数即可：

| 服务商 | `LLM_BASE_URL` | 推荐 `LLM_MODEL` |
| --- | --- | --- |
| **OpenAI** | `https://api.openai.com/v1` | `gpt-4o-mini` / `gpt-4o` |
| **Google Gemini** | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| **Moonshot Kimi** | `https://api.moonshot.cn/v1` | `moonshot-v1-8k-vision-preview` |
| **通义千问 Qwen-VL** | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-vl-max-latest` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `google/gemini-2.5-flash` |

```env
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=你的API密钥
LLM_MODEL=gpt-4o-mini
```

### 方式二：本地 Ollama 免费离线识图

安装 [Ollama](https://ollama.com/) 并拉取视觉模型（例如 `ollama pull qwen2.5vl:7b`），在 `.env` 中配置：

```env
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_API_KEY=
LLM_MODEL=qwen2.5vl:7b
```

### 方式三：零 API Key 模式（复制提示词 + 粘贴导入）

不修改 `.env` 直接启动即可零密钥使用：队列编辑、粤拼标注、粘贴导入与已导出 HTML/MP4 的播放全部在本地完成（未缓存的新句子语音合成仍会访问微软 Edge 免费在线 TTS 服务）：
1. 在左侧 AI 面板或「📋 粘贴导入」弹窗中点击 **「📋 复制识图提示词」**；
2. 将截图与提示词发给任意网页版 AI（ChatGPT / Gemini / Kimi 等）；
3. 把返回的 JSON 代码块（或普通 `粤语例句 | 普通话释义` 文本）粘贴进 **「📋 粘贴导入」** 即可一键入队。

---

## 环境变量说明（`.env.example`）

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto`（自动识别）、`openai_compatible`、`kimi_local` 或 `offline`。 |
| `LLM_BASE_URL` | *(空)* | OpenAI 兼容接口地址（如 `https://api.openai.com/v1` 或本地 Ollama）。 |
| `LLM_API_KEY` | *(空)* | 视觉 API 密钥（本地回环 Ollama 可留空）。 |
| `LLM_MODEL` | `gpt-4o-mini` | 视觉大模型名称。 |
| `LLM_TIMEOUT_S` | `120` | 视觉 API 请求有限超时秒数（允许范围 `1..1800`）。 |
| `KIMI_BASE_URL` | *(空)* | 可选：本地 Kimi Web 纯回环地址（仅允许 `http://127.0.0.1:<port>`、`localhost` 或 `[::1]`）。 |
| `KIMI_TOKEN_FILE` | *(空)* | 可选：本地 Kimi 令牌文件路径。**请务必将令牌文件存放在代码仓库之外。** |
| `TTS_PROXY` | *(空)* | 可选：Edge TTS 代理地址（未设时自动读取 `HTTPS_PROXY` / `HTTP_PROXY`）。 |
| `CORS_ALLOW_ORIGINS` | *(空)* | 逗号分隔的允许跨域来源白名单（单端口同源托管默认留空；Vite 开发模式可设为 `http://127.0.0.1:5173,http://localhost:5173`）。 |
| `DATA_DIR` | `./.data` | 本地数据存储目录（队列状态、TTS 缓存、上传截图与历史练习包）。**自定义 `DATA_DIR` 请放在代码仓库目录之外。** |
| `PORT` | `8765` | `start.ps1` / `start.sh` 启动监听端口（十进制 `1..65535`）。 |

---

## 架构说明与测试

详见 [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)。

运行自动化测试：

```bash
# 后端单元测试、API 集成测试与开源脱敏合规检查
uv run pytest tests/ -v

# 前端类型检查、Vitest 单元测试与生产构建
cd frontend
npm run typecheck
npm run test
npm run build
```

---

## 第三方许可证与外部服务声明

本项目自有源代码基于 MIT 协议开源，同时依赖以下第三方组件与外部服务（请在使用或二次分发时遵守其各自协议与条款）：

- **`edge-tts`**（`LGPL-3.0-only AND MIT`）：通过微软 Edge 非官方在线朗读接口合成香港粤语语音；未缓存的语音合成需要联网，受微软在线服务可用性及相关条款约束。
- **`mutagen`**（`GPL-2.0-or-later`）：用于 MP3 时长/元数据读取。
- **`imageio-ffmpeg`**（Python 包装层为 `BSD-2-Clause`；内置 FFmpeg 可执行文件包含 **GPL** / `libx264` 组件）：用于音频拼接与 H.264/AAC MP4 编码。若您对包含二进制文件的打包产物进行再分发，请注意履行上游 LGPL/GPL 开源合规义务。

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
