"""Self-contained zero-CDN offline karaoke HTML exporter."""

from __future__ import annotations

import base64
import html
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from .models import KaraokeTimeline


def safe_json_for_html_script(payload: Any) -> str:
    """Serialize payload to JSON safe for embedding directly inside an HTML <script> tag.

    Escapes `<`, `>`, `&`, U+2028, and U+2029 so `</script>`, `<!--`, and JS line
    separators can never break out of or corrupt the script block.
    """
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _render_html_document(
    *,
    page_title: str,
    audio_data_uri: str,
    timeline_json_js: str,
) -> str:
    sanitized_title = (
        page_title.replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
        .strip()
    )
    escaped_title = html.escape(sanitized_title, quote=True)
    return f"""<!DOCTYPE html>
<html lang="zh-HK">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=2" />
  <title>{escaped_title}</title>
  <style>
    :root {{
      --bg: #0f172a;
      --card: #1e293b;
      --card-soft: #263449;
      --text: #faf7f4;
      --muted: #cbd5e1;
      --gold: #ffd166;
      --gold-strong: #ffb703;
      --mint: #4ade80;
      --accent: #38bdf8;
      --border: rgba(255, 255, 255, 0.12);
      --font-scale: 1;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: radial-gradient(circle at top, #1e293b 0%, #0f172a 70%);
      color: var(--text);
      font-family: "PingFang HK", "PingFang TC", "Microsoft JhengHei", "Noto Sans TC",
                   "Hiragino Sans GB", system-ui, -apple-system, sans-serif;
      display: flex;
      justify-content: center;
      padding: 16px;
    }}
    .app {{
      width: 100%;
      max-width: 780px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 14px 18px;
    }}
    .title-wrap h1 {{
      margin: 0;
      font-size: 1.25rem;
      font-weight: 700;
      letter-spacing: 0.02em;
    }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 6px;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      padding: 4px 12px;
      border-radius: 999px;
      font-size: 0.92rem;
      font-weight: 600;
      background: rgba(255, 209, 102, 0.15);
      color: var(--gold);
      border: 1px solid rgba(255, 209, 102, 0.35);
    }}
    .badge.speed {{
      background: rgba(56, 189, 248, 0.14);
      color: var(--accent);
      border-color: rgba(56, 189, 248, 0.35);
    }}
    .font-controls {{
      display: flex;
      gap: 8px;
    }}
    .btn {{
      appearance: none;
      border: 1px solid var(--border);
      background: var(--card-soft);
      color: var(--text);
      border-radius: 14px;
      padding: 12px 16px;
      font-size: 1.05rem;
      font-weight: 700;
      cursor: pointer;
      transition: transform 0.08s ease, background 0.15s ease, border-color 0.15s ease;
      user-select: none;
      -webkit-tap-highlight-color: transparent;
    }}
    .btn:active {{
      transform: scale(0.97);
    }}
    .btn.primary {{
      background: linear-gradient(135deg, #ffd166, #f59e0b);
      color: #0f172a;
      border-color: transparent;
      min-width: 148px;
      font-size: 1.25rem;
      padding: 16px 26px;
    }}
    .btn.active {{
      background: rgba(74, 222, 128, 0.2);
      border-color: var(--mint);
      color: var(--mint);
    }}
    .stage {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 24px;
      padding: 28px 20px 24px;
      min-height: 290px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      gap: 18px;
      box-shadow: 0 18px 40px rgba(0, 0, 0, 0.35);
    }}
    .karaoke-line {{
      display: flex;
      flex-wrap: wrap;
      justify-content: center;
      align-items: flex-end;
      row-gap: calc(18px * var(--font-scale));
      column-gap: calc(4px * var(--font-scale));
      line-height: 1.45;
      max-width: 100%;
    }}
    ruby.k-char {{
      display: inline-flex;
      flex-direction: column-reverse;
      align-items: center;
      ruby-position: over;
      --p: 0%;
    }}
    ruby.k-char .k-glyph {{
      font-size: calc(2.7rem * var(--font-scale));
      font-weight: 800;
      letter-spacing: 0.02em;
      background-image: linear-gradient(
        90deg,
        var(--gold) 0%,
        var(--gold) var(--p),
        var(--text) var(--p),
        var(--text) 100%
      );
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      -webkit-text-fill-color: transparent;
      white-space: pre;
    }}
    ruby.k-char rt {{
      font-size: calc(0.98rem * var(--font-scale));
      font-weight: 600;
      letter-spacing: 0.01em;
      margin-bottom: 4px;
      min-height: 1.25em;
      background-image: linear-gradient(
        90deg,
        var(--gold) 0%,
        var(--gold) var(--p),
        var(--muted) var(--p),
        var(--muted) 100%
      );
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      -webkit-text-fill-color: transparent;
    }}
    .note-box {{
      font-size: calc(1.18rem * var(--font-scale));
      color: var(--muted);
      background: rgba(15, 23, 42, 0.55);
      border-radius: 14px;
      padding: 10px 18px;
      max-width: 92%;
      min-height: 1.4em;
    }}
    .note-box.empty {{
      display: none;
    }}
    .follow-box {{
      width: 100%;
      max-width: 460px;
      opacity: 0;
      transform: translateY(4px);
      transition: opacity 0.16s ease, transform 0.16s ease;
      pointer-events: none;
    }}
    .follow-box.visible {{
      opacity: 1;
      transform: translateY(0);
    }}
    .follow-label {{
      font-size: 1.25rem;
      font-weight: 800;
      color: var(--mint);
      margin-bottom: 8px;
    }}
    .follow-track {{
      width: 100%;
      height: 12px;
      background: rgba(255, 255, 255, 0.14);
      border-radius: 999px;
      overflow: hidden;
    }}
    .follow-fill {{
      height: 100%;
      width: 100%;
      background: linear-gradient(90deg, #4ade80, #22c55e);
      transform-origin: left center;
      transform: scaleX(0);
    }}
    .controls {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 16px 18px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .scrub-row {{
      display: flex;
      align-items: center;
      gap: 12px;
    }}
    .time-label {{
      font-variant-numeric: tabular-nums;
      font-size: 0.96rem;
      color: var(--muted);
      min-width: 48px;
      text-align: center;
    }}
    input[type="range"] {{
      flex: 1;
      accent-color: var(--gold);
      height: 8px;
      cursor: pointer;
    }}
    .btn-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: center;
      gap: 12px;
    }}
    .jump-panel {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 16px;
    }}
    .jump-panel h2 {{
      margin: 0 0 12px 0;
      font-size: 1.05rem;
      color: var(--muted);
    }}
    .jump-list {{
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-height: 320px;
      overflow-y: auto;
    }}
    .jump-item {{
      width: 100%;
      text-align: left;
      background: rgba(15, 23, 42, 0.5);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 12px 14px;
      color: var(--text);
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }}
    .jump-item.current {{
      border-color: var(--gold);
      background: rgba(255, 209, 102, 0.14);
    }}
    .jump-main {{
      font-size: 1.12rem;
      font-weight: 700;
    }}
    .jump-note {{
      font-size: 0.9rem;
      color: var(--muted);
      margin-top: 3px;
    }}
    .jump-meta {{
      font-size: 0.86rem;
      color: var(--gold);
      white-space: nowrap;
      font-weight: 600;
    }}
  </style>
</head>
<body>
  <main class="app">
    <header class="topbar">
      <div class="title-wrap">
        <h1 id="sessionTitle">{escaped_title}</h1>
        <div class="badges">
          <span class="badge" id="repeatBadge"></span>
          <span class="badge speed" id="speedBadge"></span>
        </div>
      </div>
      <div class="font-controls">
        <button type="button" class="btn" id="fontDownBtn" aria-label="Decrease font size">A-</button>
        <button type="button" class="btn" id="fontUpBtn" aria-label="Increase font size">A+</button>
      </div>
    </header>

    <section class="stage" aria-live="polite">
      <div class="karaoke-line" id="karaokeLine"></div>
      <div class="note-box empty" id="noteBox"></div>
      <div class="follow-box" id="followBox">
        <div class="follow-label" id="followLabel">請跟讀…</div>
        <div class="follow-track">
          <div class="follow-fill" id="followFill"></div>
        </div>
      </div>
    </section>

    <section class="controls">
      <div class="scrub-row">
        <span class="time-label" id="curTime">0:00</span>
        <input type="range" id="seekBar" min="0" max="1000" value="0" step="1" aria-label="Seek audio" />
        <span class="time-label" id="totTime">0:00</span>
      </div>
      <div class="btn-row">
        <button type="button" class="btn" id="prevBtn">⏮ 上一句</button>
        <button type="button" class="btn primary" id="playBtn">▶ 播放</button>
        <button type="button" class="btn" id="nextBtn">⏭ 下一句</button>
        <button type="button" class="btn" id="loopBtn" aria-pressed="false">🔁 單句循環</button>
      </div>
    </section>

    <section class="jump-panel">
      <h2>句子列表（點擊即可跳轉播放）</h2>
      <div class="jump-list" id="jumpList"></div>
    </section>

    <audio id="audioPlayer" preload="auto" src="{audio_data_uri}"></audio>
  </main>

  <script>
    (function () {{
      "use strict";
      const TIMELINE = {timeline_json_js};
      const SPEED_LABELS = {{
        slow: "慢速 (-25%)",
        medium: "中速 (-10%)",
        normal: "正常 (0%)"
      }};

      const audio = document.getElementById("audioPlayer");
      const karaokeLine = document.getElementById("karaokeLine");
      const noteBox = document.getElementById("noteBox");
      const repeatBadge = document.getElementById("repeatBadge");
      const speedBadge = document.getElementById("speedBadge");
      const followBox = document.getElementById("followBox");
      const followLabel = document.getElementById("followLabel");
      const followFill = document.getElementById("followFill");
      const seekBar = document.getElementById("seekBar");
      const curTimeEl = document.getElementById("curTime");
      const totTimeEl = document.getElementById("totTime");
      const playBtn = document.getElementById("playBtn");
      const prevBtn = document.getElementById("prevBtn");
      const nextBtn = document.getElementById("nextBtn");
      const loopBtn = document.getElementById("loopBtn");
      const fontUpBtn = document.getElementById("fontUpBtn");
      const fontDownBtn = document.getElementById("fontDownBtn");
      const jumpList = document.getElementById("jumpList");

      const segments = Array.isArray(TIMELINE.segments) ? TIMELINE.segments : [];
      const totalMs = Math.max(1, Number(TIMELINE.total_duration_ms) || 1);
      seekBar.max = String(totalMs);
      totTimeEl.textContent = formatMs(totalMs);

      let activeSegIdx = -1;
      let charNodes = [];
      let singleLoop = false;
      let fontScale = 1.0;
      let rafId = null;

      function formatMs(ms) {{
        const totalSec = Math.max(0, Math.floor(ms / 1000));
        const mins = Math.floor(totalSec / 60);
        const secs = totalSec % 60;
        return mins + ":" + String(secs).padStart(2, "0");
      }}

      function setFontScale(next) {{
        fontScale = Math.max(0.7, Math.min(1.65, Math.round(next * 100) / 100));
        document.documentElement.style.setProperty("--font-scale", String(fontScale));
      }}

      function buildJumpList() {{
        jumpList.textContent = "";
        segments.forEach(function (seg, idx) {{
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "jump-item";
          btn.dataset.segIdx = String(idx);

          const left = document.createElement("div");
          const main = document.createElement("div");
          main.className = "jump-main";
          main.textContent = seg.display_text || "";
          left.appendChild(main);

          if (seg.note) {{
            const note = document.createElement("div");
            note.className = "jump-note";
            note.textContent = seg.note;
            left.appendChild(note);
          }}

          const meta = document.createElement("div");
          meta.className = "jump-meta";
          meta.textContent = "第 " + seg.repeat_index + "/" + seg.repeat_total + " 遍 · " + formatMs(seg.start_ms);

          btn.appendChild(left);
          btn.appendChild(meta);
          btn.addEventListener("click", function () {{
            jumpToSegment(idx, true);
          }});
          jumpList.appendChild(btn);
        }});
      }}

      function renderSegment(idx) {{
        if (idx === activeSegIdx || idx < 0 || idx >= segments.length) {{
          return;
        }}
        activeSegIdx = idx;
        const seg = segments[idx];

        repeatBadge.style.display = "";
        speedBadge.style.display = "";
        repeatBadge.textContent = "第 " + seg.repeat_index + "/" + seg.repeat_total + " 遍";
        speedBadge.textContent = SPEED_LABELS[seg.speed] || String(seg.speed || "");

        karaokeLine.textContent = "";
        charNodes = [];
        const fallbackRaw = Array.from(seg.display_text || "");
        const fallbackSpan = Math.max(0, seg.end_ms - seg.start_ms);
        const fallbackCount = Math.max(1, fallbackRaw.length);
        const chars = Array.isArray(seg.chars) && seg.chars.length > 0
          ? seg.chars
          : fallbackRaw.map(function (ch, cIdx) {{
              const cStart = seg.start_ms + Math.round((fallbackSpan * cIdx) / fallbackCount);
              const cEnd = seg.start_ms + Math.round((fallbackSpan * (cIdx + 1)) / fallbackCount);
              return {{ char: ch, jyutping: "", start_ms: cStart, end_ms: Math.max(cStart, cEnd) }};
            }});

        chars.forEach(function (ct) {{
          const ruby = document.createElement("ruby");
          ruby.className = "k-char";
          ruby.style.setProperty("--p", "0%");

          const glyph = document.createElement("span");
          glyph.className = "k-glyph";
          glyph.textContent = ct.char;

          const rt = document.createElement("rt");
          rt.textContent = ct.jyutping || "";

          ruby.appendChild(glyph);
          ruby.appendChild(rt);
          karaokeLine.appendChild(ruby);
          charNodes.push({{ el: ruby, start: ct.start_ms, end: ct.end_ms }});
        }});

        if (seg.note && seg.note.trim()) {{
          noteBox.textContent = seg.note;
          noteBox.classList.remove("empty");
        }} else {{
          noteBox.textContent = "";
          noteBox.classList.add("empty");
        }}

        const listItems = jumpList.querySelectorAll(".jump-item");
        listItems.forEach(function (item, itemIdx) {{
          item.classList.toggle("current", itemIdx === idx);
        }});
      }}

      function findSegmentIndexAt(ms) {{
        if (!segments.length) return -1;
        for (let i = 0; i < segments.length; i++) {{
          const seg = segments[i];
          const upper = Math.max(seg.end_ms, seg.gap_end_ms);
          const isLast = i === segments.length - 1;
          const nextStart = isLast ? Infinity : segments[i + 1].start_ms;
          if (ms >= seg.start_ms && (isLast ? ms <= upper : ms < Math.min(upper, nextStart))) {{
            return i;
          }}
        }}
        for (let i = segments.length - 1; i >= 0; i--) {{
          if (ms >= segments[i].start_ms) {{
            return i;
          }}
        }}
        return 0;
      }}

      function updateFrame() {{
        const nowMs = Math.round((audio.currentTime || 0) * 1000);
        curTimeEl.textContent = formatMs(nowMs);
        seekBar.value = String(Math.min(totalMs, nowMs));

        if (segments.length > 0) {{
          if (singleLoop && activeSegIdx >= 0 && !audio.paused) {{
            const loopSeg = segments[activeSegIdx];
            const loopEnd = Math.max(loopSeg.end_ms, loopSeg.gap_end_ms);
            if (loopEnd > loopSeg.start_ms && nowMs >= loopEnd) {{
              audio.currentTime = loopSeg.start_ms / 1000;
            }}
          }}

          const idx = findSegmentIndexAt(Math.round((audio.currentTime || 0) * 1000));
          if (idx !== activeSegIdx) {{
            renderSegment(idx);
          }}

          const seg = segments[activeSegIdx];
          if (seg) {{
            const cur = (audio.currentTime || 0) * 1000;
            for (let i = 0; i < charNodes.length; i++) {{
              const cn = charNodes[i];
              let pct = 0;
              if (cur >= cn.end && (cn.end > cn.start || cur > cn.start)) {{
                pct = 100;
              }} else if (cur > cn.start) {{
                const span = Math.max(1, cn.end - cn.start);
                pct = Math.max(0, Math.min(100, ((cur - cn.start) / span) * 100));
              }}
              cn.el.style.setProperty("--p", pct.toFixed(1) + "%");
            }}

            const isLastSeg = activeSegIdx === segments.length - 1;
            const inFollowGap =
              seg.gap_end_ms > seg.end_ms &&
              cur >= seg.end_ms &&
              (isLastSeg ? cur <= seg.gap_end_ms : cur < seg.gap_end_ms);
            if (inFollowGap) {{
              const gapSpan = Math.max(1, seg.gap_end_ms - seg.end_ms);
              const remainRatio = Math.max(0, Math.min(1, (seg.gap_end_ms - cur) / gapSpan));
              const remainSec = Math.max(0, (seg.gap_end_ms - cur) / 1000).toFixed(1);
              followBox.classList.add("visible");
              followLabel.textContent = "請跟讀… " + remainSec + "s";
              followFill.style.transform = "scaleX(" + remainRatio.toFixed(4) + ")";
            }} else {{
              followBox.classList.remove("visible");
              followFill.style.transform = "scaleX(0)";
            }}
          }}
        }}

        if (!audio.paused && !audio.ended) {{
          rafId = window.requestAnimationFrame(updateFrame);
        }} else {{
          rafId = null;
        }}
      }}

      function startLoop() {{
        if (rafId === null) {{
          rafId = window.requestAnimationFrame(updateFrame);
        }}
      }}

      function jumpToSegment(idx, autoPlay) {{
        if (!segments.length) return;
        const clamped = Math.max(0, Math.min(segments.length - 1, idx));
        renderSegment(clamped);
        audio.currentTime = segments[clamped].start_ms / 1000;
        updateFrame();
        if (autoPlay) {{
          audio.play().catch(function () {{}});
        }}
      }}

      playBtn.addEventListener("click", function () {{
        if (audio.paused || audio.ended) {{
          audio.play().catch(function () {{}});
        }} else {{
          audio.pause();
        }}
      }});

      prevBtn.addEventListener("click", function () {{
        const target = activeSegIdx > 0 ? activeSegIdx - 1 : 0;
        jumpToSegment(target, !audio.paused);
      }});

      nextBtn.addEventListener("click", function () {{
        const target = activeSegIdx + 1 < segments.length ? activeSegIdx + 1 : segments.length - 1;
        jumpToSegment(target, !audio.paused);
      }});

      loopBtn.addEventListener("click", function () {{
        singleLoop = !singleLoop;
        loopBtn.classList.toggle("active", singleLoop);
        loopBtn.setAttribute("aria-pressed", singleLoop ? "true" : "false");
      }});

      fontUpBtn.addEventListener("click", function () {{
        setFontScale(fontScale + 0.12);
      }});

      fontDownBtn.addEventListener("click", function () {{
        setFontScale(fontScale - 0.12);
      }});

      seekBar.addEventListener("input", function () {{
        audio.currentTime = Number(seekBar.value) / 1000;
        updateFrame();
      }});

      audio.addEventListener("play", function () {{
        playBtn.textContent = "⏸ 暫停";
        startLoop();
      }});

      audio.addEventListener("pause", function () {{
        playBtn.textContent = "▶ 播放";
        updateFrame();
      }});

      audio.addEventListener("ended", function () {{
        if (singleLoop && activeSegIdx >= 0 && activeSegIdx < segments.length) {{
          const loopSeg = segments[activeSegIdx];
          const loopEnd = Math.max(loopSeg.end_ms, loopSeg.gap_end_ms);
          if (loopEnd > loopSeg.start_ms) {{
            audio.currentTime = loopSeg.start_ms / 1000;
            audio.play().catch(function () {{}});
            updateFrame();
            return;
          }}
        }}
        playBtn.textContent = "▶ 播放";
        updateFrame();
      }});

      audio.addEventListener("seeked", function () {{
        updateFrame();
      }});

      buildJumpList();
      if (segments.length > 0) {{
        renderSegment(0);
      }} else {{
        repeatBadge.textContent = "";
        speedBadge.textContent = "";
        repeatBadge.style.display = "none";
        speedBadge.style.display = "none";
      }}
      updateFrame();
    }})();
  </script>
</body>
</html>
"""


def export_offline_karaoke_html(
    mp3_path: Path,
    timeline: KaraokeTimeline,
    output_html: Path,
) -> Path:
    """Export a zero-CDN, single-file offline karaoke HTML player with embedded base64 MP3."""
    src_mp3 = Path(mp3_path)
    if not src_mp3.exists() or src_mp3.stat().st_size == 0:
        raise FileNotFoundError(f"Input MP3 does not exist or is empty: {src_mp3}")

    mp3_bytes = src_mp3.read_bytes()
    b64_mp3 = base64.b64encode(mp3_bytes).decode("ascii")
    audio_data_uri = f"data:audio/mpeg;base64,{b64_mp3}"

    timeline_dict = timeline.model_dump(mode="json")
    timeline_json_js = safe_json_for_html_script(timeline_dict)
    page_title = (timeline.title or "").strip() or "粵語跟讀卡拉OK"

    doc = _render_html_document(
        page_title=page_title,
        audio_data_uri=audio_data_uri,
        timeline_json_js=timeline_json_js,
    )

    out_path = Path(output_html)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.parent / f".{out_path.name}.{uuid4().hex}.tmp.html"
    try:
        tmp_path.write_text(doc, encoding="utf-8")
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return out_path
