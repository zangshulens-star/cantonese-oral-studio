# Cantonese Oral Studio -- Architecture Guide

Cantonese Oral Studio is a local-first web application consisting of a **FastAPI** backend (`backend/`) and a **React + TypeScript + Vite** frontend (`frontend/`). In production mode (`start.ps1` / `start.sh`), FastAPI serves both the REST API (`/api/*`) and the built SPA bundle (`frontend/dist/`) from a single local URL (`http://127.0.0.1:8765`).

---

## System Overview

```
+-----------------------------------------------------------------------+
|  Browser SPA (React 19 + TypeScript + Vite)                           |
|  [Zone 1: AI Vision Chat] [Zone 2: Queue Editor] [Zone 3: Karaoke]    |
+----------------------------------+------------------------------------+
                                   | REST / Multipart JSON
                                   v
+-----------------------------------------------------------------------+
|  FastAPI Backend (backend/app.py)                                     |
|  - VisionBridge (OpenAI-compat / optional local Kimi / Offline)       |
|  - Jyutping & Text Engine (OpenCC s2hk/hk2s + ToJyutping)             |
|  - EdgeTTSProvider (SHA-256 disk cache + WordBoundary alignment)      |
|  - Audio Builder (FFmpeg 24kHz mono concat + exact silence gaps)      |
|  - Exporters: Offline Karaoke HTML & WeChat <10MB 9:16 H.264 MP4      |
|  - WorkspaceStorage (Atomic JSON persistence under DATA_DIR)          |
+-----------------------------------------------------------------------+
```

---

## Backend Modules

| Module | Responsibility |
| --- | --- |
| `backend/config.py` | Zero-dependency `.env` + process environment loader (`Settings.from_env()`), provider auto-resolution (`openai_compatible` / `kimi_local` / `offline`), and bundled FFmpeg lookup. |
| `backend/models.py` | Pydantic v2 domain schemas (`QueueItem`, `PolicyConfig`, `CharAnnotation`, `CharTiming`, `SegmentTiming`, `KaraokeTimeline`). |
| `backend/jyutping.py` | Mixed Simplified/Traditional text handling: preserves display characters verbatim while internally converting via OpenCC `s2hk` to generate 1:1 `ToJyutping` annotations (including CJK Ext-B glyphs), slash splitting, and parenthetical variant cleaning. |
| `backend/tts_engine.py` | `EdgeTTSProvider` with content-addressed SHA-256 disk cache, per-attempt timeout (`20s`), proxy/direct fallback schedule, and `difflib.SequenceMatcher` WordBoundary-to-character alignment guaranteeing monotonic `0 <= start_ms <= end_ms <= duration_ms`. |
| `backend/audio_builder.py` | Deduplicates identical `(text, voice, rate)` clips with a 3-way concurrency semaphore, synthesizes each unique clip once, and stitches repeats + follow-along silence gaps via FFmpeg `filter_complex` into `merged.mp3` and `timeline.json`. |
| `backend/html_exporter.py` | Generates a zero-CDN self-contained offline `karaoke.html` player with Base64-embedded MP3, XSS-safe JSON script escaping, `requestAnimationFrame` character sweep (`--p`), single-sentence loop, and font scaling. |
| `backend/mp4_exporter.py` | Generates a 9:16 vertical ASS v4+ karaoke subtitle script (`{\kf<cs>}`) and encodes a WeChat-compatible H.264 Main Level 3.1 + 44.1 kHz stereo AAC-LC MP4 via a 4-rung adaptive compression ladder (`720p_15fps` -> `540p_12fps` -> `480p_10fps` -> `360p_8fps`) targeting `<= 9.4 MB` and strictly capped below `10,000,000` bytes (decimal 10 MB). |
| `backend/vision_bridge.py` | Unified async multimodal vision bridge supporting OpenAI-compatible `/chat/completions` (base64 JPEG after Pillow EXIF transpose & Lanczos `<=1600px` resize), optional explicit loopback Kimi Web adapter, and offline mode, plus resilient `cantonese-queue-ops` JSON and plain-text parsers. |
| `backend/storage.py` | Atomic file persistence (`os.replace`) for `workspace.json`, uploaded images (15 MB limit, MIME/extension allowlist, traversal/symlink rejection), and job artifacts with clean query-free download filenames. |
| `backend/app.py` | Dependency-injectable FastAPI app (`create_app`), REST routes, async chat submit/poll/recover workflow, OS file manager reveal (`open-folder`), and SPA static asset serving. |

---

## Frontend Modules

| Module | Responsibility |
| --- | --- |
| `frontend/src/App.tsx` | Three-zone studio layout, monotonic single-flight `SaveCoordinator` instances for queue & policy persistence, async chat polling/recovery, and stale preview detection. |
| `frontend/src/components/ChatPanel.tsx` | Multimodal chat panel with `Ctrl+V` paste / drag-and-drop screenshots, provider status pill, quick prompt chips, offline prompt copy button, undo, and session reset. |
| `frontend/src/components/PolicyBar.tsx` | Voice selector, 3-tier speed presets, repeat count (`1–5`), and 4 follow-along gap modes. |
| `frontend/src/components/QueueEditor.tsx` | Live Jyutping ruby preview cards, single-sentence TTS audition, script conversion, slash splitting, reverse order, clear, starter sample loader, and per-item TTS override editor. |
| `frontend/src/components/KaraokePlayer.tsx` | 60 fps `requestAnimationFrame` karaoke preview stage, follow-along countdown bar, scrubber, single-sentence loop, clean artifact downloads, MP4 export trigger, and local folder reveal. |
| `frontend/src/components/ImportModal.tsx` | Offline paste-import dialog with one-click structured vision prompt copy for zero-API-key workflows. |
| `frontend/src/components/JobsDrawer.tsx` | Historical generated practice packages drawer. |
| `frontend/src/utils/` | Pure, unit-tested helpers for karaoke timing (`karaoke.ts`), single-flight save coordination (`saveCoordinator.ts`), and async chat progress (`chatHelpers.ts`). |

---

## Key REST API Endpoints

- `GET /api/health` -- FFmpeg availability, active vision provider status, offline extraction prompt, and voice/speed/gap catalogs.
- `GET /api/workspace` / `PUT /api/queue` / `PUT /api/policy` -- Persistent workspace state.
- `POST /api/queue/annotate` / `convert` / `split-slashes` / `import` / `load-sample` -- Queue transformations and starter corpus.
- `POST /api/chat/submit` / `GET /api/chat/status/{prompt_id}` / `POST /api/chat/recover` / `POST /api/chat/undo` / `POST /api/session/reset` -- Asynchronous multimodal vision chat and undo.
- `POST /api/tts/audition` -- Single-line Cantonese TTS audition.
- `POST /api/generate` / `POST /api/jobs/{job_id}/export-mp4` / `POST /api/jobs/{job_id}/open-folder` -- Audio/HTML/MP4 generation and local folder reveal.
- `GET /api/jobs` / `GET /api/jobs/{job_id}` / `GET,HEAD /api/download/{job_id}/{download_name}` -- Job history and clean query-free downloads.
