# 粵語口語跟讀工坊 · Cantonese Oral Studio

> **[中文文档](./README.zh-CN.md)** | **English**
>
> Turn any Cantonese textbook page, dialogue screenshot, or vocabulary list into synchronized Jyutping karaoke audio, zero-CDN offline HTML practice pages, and WeChat-ready `< 10 MB` vertical MP4 videos — powered by free Microsoft Edge Neural Hong Kong Cantonese voices.

---

## Live Preview & Demo Assets

All sample assets under [`docs/assets/`](./docs/assets/) are **100% original, MIT-licensed demo materials** generated directly by Cantonese Oral Studio (zero copyrighted textbook scans, zero personal data):

![Cantonese Oral Studio 3-Column Workbench](./docs/assets/workbench-demo.png)

| Input · Sample Handout (Try pasting into the app!) | Output · 9:16 WeChat Karaoke MP4 Frame |
| :---: | :---: |
| <img src="./docs/assets/sample-textbook-page.png" alt="Sample Cantonese Handout Page" width="380" /> | <img src="./docs/assets/karaoke-frame.png" alt="WeChat 9:16 Karaoke MP4 Preview Frame" width="240" /> |
| [`docs/assets/sample-textbook-page.png`](./docs/assets/sample-textbook-page.png) | **Play / Download Video:** [`docs/assets/karaoke-demo.mp4`](./docs/assets/karaoke-demo.mp4) (`14.3 s`, `~182 KB`, H.264 + 44.1 kHz AAC) |

> **Tip for GitHub Forks:** GitHub Markdown renders local MP4 links as downloadable files; if you want an inline audio-enabled video player on your GitHub README, simply drag `docs/assets/karaoke-demo.mp4` directly into GitHub's web README editor.

---

## Key Features

- **Screenshot-to-Karaoke Workflow (Textbook-Neutral)**: Paste (`Ctrl+V`) or drag screenshots from **any** Cantonese textbook, dialogue sheet, or notes. Ignore handwritten scribbles automatically and preserve exact top-to-bottom row order.
- **Mixed Simplified & Traditional Chinese Support**: Displays your exact Simplified, Traditional, or mixed characters verbatim (`你今日开会要唔要 OT 呀？`) while internally normalizing via OpenCC `s2hk` + `ToJyutping` for authentic Hong Kong Cantonese Jyutping and pronunciation (including CJK Extension B characters such as `𨋢`).
- **Smart Cantonese Text Helpers**:
  - One-click **Simplified ↔ Hong Kong Traditional** conversion (`OpenCC`).
  - Automatic **slash dual-sentence splitting** (`唔好急，慢慢嚟！/咪急，慢慢嚟！` or `呢/嗰杯凍檸茶幾好飲。`).
  - **Parenthetical orthographic variant cleaning** (`噉(咁)` -> spoken `咁`) so TTS never reads duplicate syllables, plus per-line TTS override editing.
- **3-Tier Speed, Repeats & Follow-Along Gaps**:
  - Free Microsoft Edge Neural HK Cantonese voices (`zh-HK-HiuMaanNeural`, `zh-HK-WanLungNeural`, `zh-HK-HiuGaaiNeural`) with SHA-256 disk caching and 3-way bounded concurrency.
  - 3 speech speeds (`slow -25%`, `medium -10%`, `normal 0%`), `1–5` repeats per sentence, and 4 follow-along pause modes (`none`, `short 1.2s`, `auto 1× clip length`, `long 2.5s`) with a live countdown bar (`請跟讀…`).
- **3 Export Formats Ready for Daily Practice**:
  1. **Merged Audio (`merged.mp3`)** + exact character-level `timeline.json`.
  2. **Zero-CDN Offline Karaoke Webpage (`karaoke.html`)**: Single self-contained HTML file with embedded base64 MP3, character-by-character gold sweep, Jyutping ruby annotations, A-/A+ font sizing, single-sentence loop, and jump list. Works completely offline on phones & tablets once exported.
  3. **WeChat `< 10 MB` Adaptive Karaoke Video (`wechat_karaoke.mp4`)**: 9:16 mobile video encoded with universal H.264 Main Level 3.1 + 44.1 kHz stereo AAC-LC using a deterministic 4-rung compression ladder that targets `<= 9.4 MB` (`9,400,000` bytes) and enforces a strict `< 10,000,000` bytes (decimal 10 MB) cap — failing cleanly instead of writing an oversized file if extreme durations cannot fit.
- **Works With or Without a Vision API Key**:
  - Plug in **any OpenAI-compatible vision API** (OpenAI, Gemini, Moonshot Kimi, Qwen-VL, OpenRouter), **local Ollama**, an optional **local Kimi loopback server**, OR run in **Zero-API-Key Mode** with the built-in **"Copy Vision Prompt"** + **"Paste Import"** workflow.
  - *Network scope in Zero-API-Key Mode*: queue editing, Jyutping annotation, Paste Import, and exported HTML/MP4 playback all run locally, while **uncached speech synthesis contacts Microsoft Edge's free online TTS service**.

---

## Quick Start

### Prerequisites

- **Python 3.12 or 3.13** + **[uv](https://docs.astral.sh/uv/)**
- **Node.js 20+** (required on a clean clone to build the gitignored `frontend/dist/` SPA bundle)
- *FFmpeg is bundled automatically via `imageio-ffmpeg` — no manual FFmpeg installation required.*

### One-Click Launch

**Windows (PowerShell):**

```powershell
.\start.ps1
```

On Windows, `start.ps1` automatically builds `frontend/dist/` on first run and **opens `http://127.0.0.1:8765` in your default browser** once the health check passes (pass `-NoBrowser` to disable).

**macOS / Linux:**

```bash
chmod +x start.sh
./start.sh
```

On macOS/Linux, `start.sh` automatically builds `frontend/dist/` on first run and **prints the local URL (`http://127.0.0.1:8765`)** in your terminal for you to open in a browser.

Both launchers bind strictly to loopback (`127.0.0.1` by default; `localhost` and `::1` are also permitted). Binding to a non-loopback address (e.g., `0.0.0.0`) is refused by default unless you explicitly opt in with `-AllowRemote` (`start.ps1`) or `--allow-remote` (`start.sh`).

Once open, click **"📚 载入示例语料"** (Load Starter Samples) to try the entire Cantonese karaoke workflow immediately without any API keys.

### Manual Setup (Development)

```bash
# 1. Install Python dependencies
uv sync

# 2. Build the frontend SPA bundle (requires Node.js 20+)
cd frontend
npm install
npm run build
cd ..

# 3. Start the local server (serves both API and UI on one URL)
uv run uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

If you run the Vite dev server separately (`cd frontend && npm run dev`), set `CORS_ALLOW_ORIGINS=http://127.0.0.1:5173,http://localhost:5173` in `.env` so cross-origin requests from Vite are explicitly allowlisted.

---

## AI Vision Setup Guide (3 Zero-Friction Options)

Copy `.env.example` to `.env` in the project root:

```bash
cp .env.example .env
```

### Option 1: Any OpenAI-Compatible Cloud Vision API (Recommended)

Edit `.env` with your preferred multimodal provider:

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` |
| --- | --- | --- |
| **OpenAI** | `https://api.openai.com/v1` | `gpt-4o-mini` or `gpt-4o` |
| **Google Gemini** | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| **Moonshot Kimi** | `https://api.moonshot.cn/v1` | `moonshot-v1-8k-vision-preview` |
| **Qwen-VL (DashScope)** | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-vl-max-latest` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `google/gemini-2.5-flash` |

```env
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=your-api-key-here
LLM_MODEL=gpt-4o-mini
```

### Option 2: 100% Free Local Vision via Ollama

Run a local vision model with [Ollama](https://ollama.com/) (`ollama pull qwen2.5vl:7b`):

```env
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_API_KEY=
LLM_MODEL=qwen2.5vl:7b
```

### Option 3: Zero-API-Key Mode (Prompt + Paste Import)

Leave `.env` unconfigured! Queue editing, Jyutping annotation, Paste Import, and exported HTML/MP4 playback all work locally without any API key (note that uncached audio synthesis contacts Microsoft Edge's free online TTS service):
1. Click **"📋 复制识图提示词"** (Copy Vision Prompt) in the AI panel or Import modal.
2. Drop your textbook/dialogue screenshots + the copied prompt into ChatGPT, Gemini, or Kimi web chat.
3. Paste the returned JSON (or plain `Cantonese | Mandarin note` lines) into **"📋 粘贴导入"** (Paste Import).

---

## Configuration Reference (`.env.example`)

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto`, `openai_compatible`, `kimi_local`, or `offline`. |
| `LLM_BASE_URL` | *(empty)* | Base URL for an OpenAI-compatible `/chat/completions` API. |
| `LLM_API_KEY` | *(empty)* | API key for your vision provider (optional for local loopback Ollama). |
| `LLM_MODEL` | `gpt-4o-mini` | Multimodal vision model identifier. |
| `LLM_TIMEOUT_S` | `120` | Finite vision API request timeout in seconds (`1..1800`). |
| `KIMI_BASE_URL` | *(empty)* | Optional explicit bare loopback URL (`http://127.0.0.1:<port>`, `localhost`, or `[::1]`) for local Kimi Web. |
| `KIMI_TOKEN_FILE` | *(empty)* | Optional explicit path to local Kimi bearer token file. **Keep token files outside the repository.** |
| `TTS_PROXY` | *(empty)* | Optional HTTP/SOCKS proxy for Microsoft Edge TTS (falls back to `HTTPS_PROXY`/`HTTP_PROXY`). |
| `CORS_ALLOW_ORIGINS` | *(empty)* | Comma-separated explicit allowed browser origins (empty by default for same-origin serving; set `http://127.0.0.1:5173,http://localhost:5173` for Vite dev mode). |
| `DATA_DIR` | `./.data` | Local storage directory for workspace state, TTS cache, uploads, and generated jobs. **Keep custom `DATA_DIR` paths outside the repository.** |
| `PORT` | `8765` | Decimal HTTP port (`1..65535`) used by `start.ps1` / `start.sh`. |

---

## Architecture & Testing

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) for the complete system architecture, audio/subtitle alignment pipeline, and REST API overview.

Run the automated test suites:

```bash
# Backend unit, integration & hygiene tests
uv run pytest tests/ -v

# Frontend typecheck, unit tests & production build
cd frontend
npm run typecheck
npm run test
npm run build
```

---

## Third-Party Licenses & Service Notices

While Cantonese Oral Studio's own source code is licensed under MIT, it relies on third-party packages and external services with their own terms and licenses:

- **`edge-tts`** (`LGPL-3.0-only AND MIT`): Synthesizes Cantonese speech by contacting Microsoft Edge's unofficial online Read Aloud endpoint. Uncached TTS requests require internet access and are subject to Microsoft's service availability and terms.
- **`mutagen`** (`GPL-2.0-or-later`): Used for MP3 duration/metadata inspection.
- **`imageio-ffmpeg`** (Python wrapper: `BSD-2-Clause`; bundled FFmpeg binary: includes **GPL** / `libx264` components): Used for audio concatenation and H.264/AAC MP4 encoding. If you redistribute bundled binaries or containers, ensure compliance with upstream LGPL/GPL obligations.

---

## License

Released under the [MIT License](./LICENSE).
