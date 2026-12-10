"""WeChat <10MB adaptive karaoke MP4 exporter using bundled ffmpeg + libass."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence
from uuid import uuid4

from pydantic import BaseModel

from .config import get_ffmpeg_exe
from .models import CharTiming, KaraokeTimeline, SegmentTiming, SpeedTier
from .tts_engine import probe_audio_duration_ms

WECHAT_HARD_LIMIT_BYTES: int = 10_000_000  # Strict decimal 10 MB (< 10 MiB)
TARGET_MAX_BYTES: int = 9_400_000  # 9.4 MB safety target

_AUDIO_LADDER_KBPS: tuple[int, ...] = (64, 48, 32, 24, 16)
_SPEED_LABELS: dict[SpeedTier, str] = {
    SpeedTier.slow: "慢速 (-25%)",
    SpeedTier.medium: "中速 (-10%)",
    SpeedTier.normal: "正常 (0%)",
}

# (name, width, height, fps, max_audio_kbps, base_crf, budget_ratio)
_LADDER_SPECS: tuple[tuple[str, int, int, int, int, int, float], ...] = (
    ("720p_15fps", 720, 1280, 15, 64, 26, 0.92),
    ("540p_12fps", 540, 960, 12, 48, 30, 0.84),
    ("480p_10fps", 480, 854, 10, 32, 34, 0.76),
    ("360p_8fps", 360, 640, 8, 24, 38, 0.68),
)


class Mp4ExportError(RuntimeError):
    """Raised when MP4 rendering fails or exceeds the WeChat hard size cap."""


@dataclass(frozen=True)
class CompressionProfile:
    """Single rung in the deterministic adaptive compression ladder."""

    name: str
    width: int
    height: int
    fps: int
    audio_bitrate_kbps: int
    video_maxrate_kbps: int
    video_bufsize_kbps: int
    crf: int


class Mp4ExportReport(BaseModel):
    """Structured metadata describing a completed WeChat MP4 export."""

    output_path: Path
    size_bytes: int
    size_mb: float
    width: int
    height: int
    fps: int
    audio_bitrate_kbps: int
    video_maxrate_kbps: int
    crf: int
    attempts: int
    profile_name: str
    duration_s: float
    target_max_bytes: int
    hard_limit_bytes: int


def escape_ass_text(text: str) -> str:
    """Escape ASS control characters (\\, {, }) and newlines safely for libass."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    cleaned = cleaned.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    return cleaned


def format_ass_timestamp(ms: int) -> str:
    """Format milliseconds into ASS timestamp H:MM:SS.cc with clean carry rounding."""
    total_cs = max(0, round(ms / 10.0))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minutes = total_min % 60
    hours = total_min // 60
    return f"{hours}:{minutes:02d}:{sec:02d}.{cs:02d}"


def char_display_units(ch: str) -> float:
    """Approximate CJK-equivalent width units for one character or string (CJK=1.0, ASCII=0.55)."""
    if not ch:
        return 0.0
    total = 0.0
    for c in ch:
        eaw = unicodedata.east_asian_width(c)
        total += 1.0 if eaw in ("W", "F") else 0.55
    return total


def _group_char_tokens(chars: Sequence[CharTiming]) -> list[list[CharTiming]]:
    """Group contiguous ASCII alphanumeric runs so English tokens like 'OT' stay together."""
    tokens: list[list[CharTiming]] = []
    idx = 0
    n = len(chars)
    while idx < n:
        ch = chars[idx].char
        if ch.isascii() and ch.isalnum():
            run: list[CharTiming] = []
            while idx < n and chars[idx].char.isascii() and chars[idx].char.isalnum():
                run.append(chars[idx])
                idx += 1
            tokens.append(run)
        else:
            tokens.append([chars[idx]])
            idx += 1
    return tokens


def wrap_char_timings(
    chars: Sequence[CharTiming],
    max_units: float = 11.0,
) -> list[list[CharTiming]]:
    """Wrap character timings into lines of <= max_units CJK-equivalent width units."""
    if not chars:
        return []

    tokens = _group_char_tokens(chars)
    lines: list[list[CharTiming]] = []
    current_line: list[CharTiming] = []
    current_units = 0.0
    eps = 1e-9

    for token in tokens:
        token_units = sum(char_display_units(ct.char) for ct in token)

        if token_units > max_units + eps and len(token) > 1:
            for ct in token:
                cu = char_display_units(ct.char)
                if current_line and current_units + cu > max_units + eps:
                    lines.append(current_line)
                    current_line = []
                    current_units = 0.0
                current_line.append(ct)
                current_units += cu
            continue

        if current_line and current_units + token_units > max_units + eps:
            lines.append(current_line)
            current_line = []
            current_units = 0.0
            if len(token) == 1 and token[0].char.isspace():
                continue

        current_line.extend(token)
        current_units += token_units

    if current_line:
        lines.append(current_line)
    return lines


def _wrap_plain_text(text: str, max_units: float = 18.0) -> str:
    """Wrap plain note/header text into ASS \\N-separated lines."""
    cleaned = escape_ass_text(text.strip())
    if not cleaned:
        return ""
    lines: list[str] = []
    cur: list[str] = []
    cur_units = 0.0
    eps = 1e-9
    for ch in cleaned:
        u = char_display_units(ch)
        if cur and cur_units + u > max_units + eps:
            lines.append("".join(cur).strip())
            cur = []
            cur_units = 0.0
            if ch.isspace():
                continue
        cur.append(ch)
        cur_units += u
    if cur:
        lines.append("".join(cur).strip())
    return r"\N".join(line for line in lines if line)


def _fallback_chars_for_segment(seg: SegmentTiming) -> list[CharTiming]:
    """Synthesize evenly spaced CharTiming entries if a segment has empty chars."""
    if seg.chars:
        return list(seg.chars)
    text = seg.display_text
    if not text:
        return []
    span = max(0, seg.end_ms - seg.start_ms)
    count = len(text)
    fallback: list[CharTiming] = []
    for idx, ch in enumerate(text):
        c_start = seg.start_ms + round(span * idx / count)
        c_end = seg.start_ms + round(span * (idx + 1) / count)
        fallback.append(
            CharTiming(
                char=ch,
                jyutping="",
                start_ms=c_start,
                end_ms=max(c_start, c_end),
                is_word=not ch.isspace(),
            )
        )
    return fallback


def _build_main_karaoke_ass_text(
    seg: SegmentTiming,
    wrapped_lines: Sequence[Sequence[CharTiming]],
) -> str:
    """Build ASS MainKaraoke dialogue text with exact {\\kf<cs>} character sweeps."""
    seg_dur_cs = max(0, round((seg.end_ms - seg.start_ms) / 10.0))
    cursor_cs = 0
    rendered_lines: list[str] = []

    for line in wrapped_lines:
        parts: list[str] = []
        for ct in line:
            rel_start_cs = min(seg_dur_cs, max(cursor_cs, round((ct.start_ms - seg.start_ms) / 10.0)))
            rel_end_cs = min(seg_dur_cs, max(rel_start_cs, round((ct.end_ms - seg.start_ms) / 10.0)))
            if rel_start_cs > cursor_cs:
                parts.append(f"{{\\k{rel_start_cs - cursor_cs}}}")
                cursor_cs = rel_start_cs
            dur_cs = rel_end_cs - cursor_cs
            if dur_cs == 0 and ct.end_ms > ct.start_ms and ct.is_word and cursor_cs < seg_dur_cs:
                dur_cs = 1
            parts.append(f"{{\\kf{dur_cs}}}{escape_ass_text(ct.char)}")
            cursor_cs += dur_cs
        rendered_lines.append("".join(parts))

    return r"\N".join(rendered_lines)


def _build_jyutping_karaoke_ass_text(
    seg: SegmentTiming,
    wrapped_lines: Sequence[Sequence[CharTiming]],
) -> str:
    """Build aligned ASS JyutpingKaraoke dialogue text with matching {\\kf<cs>} sweeps."""
    has_any_jp = any(ct.jyutping for line in wrapped_lines for ct in line)
    if not has_any_jp:
        return ""

    seg_dur_cs = max(0, round((seg.end_ms - seg.start_ms) / 10.0))
    cursor_cs = 0
    rendered_lines: list[str] = []

    for line in wrapped_lines:
        parts: list[str] = []
        need_space = False
        for idx, ct in enumerate(line):
            rel_start_cs = min(seg_dur_cs, max(cursor_cs, round((ct.start_ms - seg.start_ms) / 10.0)))
            rel_end_cs = min(seg_dur_cs, max(rel_start_cs, round((ct.end_ms - seg.start_ms) / 10.0)))
            if rel_start_cs > cursor_cs:
                parts.append(f"{{\\k{rel_start_cs - cursor_cs}}}")
                cursor_cs = rel_start_cs
            dur_cs = rel_end_cs - cursor_cs
            if dur_cs == 0 and ct.end_ms > ct.start_ms and ct.is_word and cursor_cs < seg_dur_cs:
                dur_cs = 1

            if ct.jyutping:
                prefix = " " if need_space else ""
                parts.append(f"{prefix}{{\\kf{dur_cs}}}{escape_ass_text(ct.jyutping)}")
                need_space = True
            elif ct.is_word and ct.char.isascii() and ct.char.isalnum():
                prev_is_ascii_alnum = (
                    idx > 0 and line[idx - 1].char.isascii() and line[idx - 1].char.isalnum()
                )
                prefix = " " if (need_space and not prev_is_ascii_alnum) else ""
                parts.append(f"{prefix}{{\\kf{dur_cs}}}{escape_ass_text(ct.char)}")
                need_space = True
            else:
                if dur_cs > 0:
                    parts.append(f"{{\\k{dur_cs}}}")
            cursor_cs += dur_cs
        rendered_lines.append("".join(parts))

    return r"\N".join(rendered_lines)


def build_ass_karaoke_script(
    timeline: KaraokeTimeline,
    width: int = 720,
    height: int = 1280,
) -> str:
    """Generate a complete ASS v4+ karaoke subtitle script for 9:16 mobile playback."""
    scale = width / 720.0

    def _s(px: float) -> int:
        return max(1, round(px * scale))

    header_fs = _s(28)
    main_fs = _s(56)
    jp_fs = _s(22)
    note_fs = _s(30)
    follow_fs = _s(42)

    margin_h = _s(36)
    header_mv = _s(84)
    main_mv = _s(340)
    jp_mv = _s(660)
    note_mv = _s(215)
    follow_mv = _s(100)

    outline_main = max(1, round(3 * scale))
    outline_sub = max(1, round(2 * scale))
    shadow_px = max(1, round(2 * scale))

    lines: list[str] = [
        "[Script Info]",
        "Title: Cantonese Oral Studio Karaoke",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding"
        ),
        (
            f"Style: Header,Microsoft JhengHei,{header_fs},"
            f"&H00CBD5E1,&H00CBD5E1,&H000F172A,&H80000000,"
            f"0,0,0,0,100,100,1,0,1,{outline_sub},0,8,{margin_h},{margin_h},{header_mv},1"
        ),
        (
            f"Style: MainKaraoke,Microsoft JhengHei,{main_fs},"
            f"&H0066D1FF,&H00FAF7F4,&H000F172A,&H80000000,"
            f"-1,0,0,0,100,100,2,0,1,{outline_main},{shadow_px},8,{margin_h},{margin_h},{main_mv},1"
        ),
        (
            f"Style: JyutpingKaraoke,Microsoft JhengHei,{jp_fs},"
            f"&H0066D1FF,&H00C8CFD8,&H000F172A,&H80000000,"
            f"0,0,0,0,100,100,1,0,1,{outline_sub},0,8,{margin_h},{margin_h},{jp_mv},1"
        ),
        (
            f"Style: Note,Microsoft JhengHei,{note_fs},"
            f"&H00E2E8F0,&H00E2E8F0,&H000F172A,&H80000000,"
            f"0,0,0,0,100,100,0,0,1,{outline_sub},0,2,{margin_h},{margin_h},{note_mv},1"
        ),
        (
            f"Style: FollowPrompt,Microsoft JhengHei,{follow_fs},"
            f"&H0080DE4A,&H0080DE4A,&H000F172A,&H80000000,"
            f"-1,0,0,0,100,100,2,0,1,{outline_sub},{shadow_px},2,{margin_h},{margin_h},{follow_mv},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    title_wrapped = _wrap_plain_text(timeline.title, max_units=16.0)
    segments = timeline.segments
    for idx, seg in enumerate(segments):
        seg_start_ms = max(0, seg.start_ms)
        display_end_ms = max(seg.end_ms, seg.gap_end_ms, seg_start_ms + 10)
        if idx + 1 < len(segments):
            next_start = segments[idx + 1].start_ms
            if next_start > seg_start_ms:
                display_end_ms = min(display_end_ms, next_start)

        start_ts = format_ass_timestamp(seg_start_ms)
        end_ts = format_ass_timestamp(display_end_ms)

        speed_label = _SPEED_LABELS.get(seg.speed, seg.speed.value)
        badge = f"第 {seg.repeat_index}/{seg.repeat_total} 遍 · {speed_label}"
        header_text = f"{title_wrapped}\\N{badge}" if title_wrapped else badge
        lines.append(f"Dialogue: 0,{start_ts},{end_ts},Header,,0,0,0,,{header_text}")

        chars = _fallback_chars_for_segment(seg)
        wrapped = wrap_char_timings(chars, max_units=11.0)
        main_text = _build_main_karaoke_ass_text(seg, wrapped)
        if len(wrapped) >= 4:
            adjusted_fs = _s(44)
            main_text = f"{{\\fs{adjusted_fs}}}{main_text}"
        lines.append(f"Dialogue: 1,{start_ts},{end_ts},MainKaraoke,,0,0,0,,{main_text}")

        jp_text = _build_jyutping_karaoke_ass_text(seg, wrapped)
        if jp_text:
            lines.append(f"Dialogue: 1,{start_ts},{end_ts},JyutpingKaraoke,,0,0,0,,{jp_text}")

        if seg.note and seg.note.strip():
            wrapped_note = _wrap_plain_text(seg.note, max_units=18.0)
            if wrapped_note:
                lines.append(f"Dialogue: 0,{start_ts},{end_ts},Note,,0,0,0,,{wrapped_note}")

        if seg.gap_end_ms > seg.end_ms:
            follow_start_ms = max(seg_start_ms, seg.end_ms)
            follow_end_ms = min(display_end_ms, seg.gap_end_ms)
            if follow_end_ms > follow_start_ms:
                f_start = format_ass_timestamp(follow_start_ms)
                f_end = format_ass_timestamp(follow_end_ms)
                lines.append(f"Dialogue: 2,{f_start},{f_end},FollowPrompt,,0,0,0,,請跟讀…")

    return "\n".join(lines) + "\n"


def _select_audio_bitrate_kbps(total_kbps: float, max_audio_kbps: int) -> int:
    """Pick the highest AAC bitrate from (64, 48, 32, 24, 16) fitting within budget."""
    audio_cap = min(float(max_audio_kbps), total_kbps * 0.55)
    for candidate in _AUDIO_LADDER_KBPS:
        if candidate <= audio_cap + 1e-6:
            return candidate
    return _AUDIO_LADDER_KBPS[-1]


def plan_compression_ladder(
    duration_s: float,
    target_max_bytes: int = TARGET_MAX_BYTES,
) -> list[CompressionProfile]:
    """Compute a deterministic 4-rung compression ladder staying strictly under target_max_bytes."""
    dur = max(0.5, float(duration_s))
    if target_max_bytes <= 0:
        raise ValueError("target_max_bytes must be positive.")

    fixed_overhead_bytes = min(12_000.0, target_max_bytes * 0.06)
    net_target_bytes = max(1024.0, target_max_bytes - fixed_overhead_bytes)

    ladder: list[CompressionProfile] = []
    for idx, (name, width, height, fps, max_audio_kbps, base_crf, budget_ratio) in enumerate(
        _LADDER_SPECS
    ):
        usable_bytes = max(1024.0, net_target_bytes * budget_ratio)
        total_kbps = (usable_bytes * 8.0) / (dur * 1000.0)

        effective_audio_cap = max_audio_kbps
        if idx == len(_LADDER_SPECS) - 1 and total_kbps < 50.0:
            effective_audio_cap = min(effective_audio_cap, 16)

        audio_kbps = _select_audio_bitrate_kbps(total_kbps, effective_audio_cap)
        raw_video_kbps = total_kbps - audio_kbps
        video_maxrate_kbps = max(8, min(1200, int(raw_video_kbps)))

        max_combined_kbps = (net_target_bytes * budget_ratio * 8.0) / (dur * 1000.0)
        if audio_kbps + video_maxrate_kbps > max_combined_kbps and max_combined_kbps >= 24.0:
            video_maxrate_kbps = max(8, int(max_combined_kbps - audio_kbps))

        video_bufsize_kbps = max(64, video_maxrate_kbps * 4)
        crf = base_crf if video_maxrate_kbps >= 40 else min(44, base_crf + 4)

        ladder.append(
            CompressionProfile(
                name=name,
                width=width,
                height=height,
                fps=fps,
                audio_bitrate_kbps=audio_kbps,
                video_maxrate_kbps=video_maxrate_kbps,
                video_bufsize_kbps=video_bufsize_kbps,
                crf=crf,
            )
        )
    return ladder


def _atomic_install_file(source_file: Path, target_file: Path) -> None:
    """Atomically install source_file into target_file across potentially different drives."""
    target_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target_file.parent / f".{target_file.name}.{uuid4().hex}.tmp.mp4"
    try:
        shutil.copyfile(source_file, tmp_target)
        os.replace(tmp_target, target_file)
    except Exception:
        tmp_target.unlink(missing_ok=True)
        raise


def export_wechat_mp4(
    mp3_path: Path,
    timeline: KaraokeTimeline,
    output_mp4: Path,
    *,
    target_max_bytes: int = TARGET_MAX_BYTES,
    hard_limit_bytes: int = WECHAT_HARD_LIMIT_BYTES,
    profiles: Optional[Sequence[CompressionProfile]] = None,
) -> Mp4ExportReport:
    """Render a WeChat-safe (<10MB) 9:16 karaoke MP4 via an adaptive compression ladder."""
    src_mp3 = Path(mp3_path).resolve()
    if not src_mp3.exists() or src_mp3.stat().st_size == 0:
        raise Mp4ExportError(f"Input MP3 does not exist or is empty: {src_mp3}")

    out_mp4 = Path(output_mp4)
    if target_max_bytes <= 0 or hard_limit_bytes <= 0:
        raise ValueError("Size limits must be positive integers.")
    if hard_limit_bytes > WECHAT_HARD_LIMIT_BYTES:
        raise ValueError(
            f"hard_limit_bytes ({hard_limit_bytes}) must not exceed "
            f"WECHAT_HARD_LIMIT_BYTES ({WECHAT_HARD_LIMIT_BYTES})."
        )
    if target_max_bytes >= hard_limit_bytes:
        raise ValueError(
            f"target_max_bytes ({target_max_bytes}) must be strictly less than "
            f"hard_limit_bytes ({hard_limit_bytes})."
        )

    try:
        audio_dur_ms = probe_audio_duration_ms(src_mp3)
    except Exception:
        audio_dur_ms = timeline.total_duration_ms
    duration_s = max(0.2, max(audio_dur_ms, timeline.total_duration_ms) / 1000.0)

    ladder = (
        list(profiles)
        if profiles is not None
        else plan_compression_ladder(duration_s, target_max_bytes=target_max_bytes)
    )
    if not ladder:
        raise Mp4ExportError("Compression ladder must contain at least one profile.")

    ffmpeg_exe = get_ffmpeg_exe()
    best_candidate: Optional[Path] = None
    best_report: Optional[Mp4ExportReport] = None
    attempt_summaries: list[str] = []

    with tempfile.TemporaryDirectory(prefix="cantonese_mp4_") as tmp_str:
        tmp_dir = Path(tmp_str)

        for attempt_idx, profile in enumerate(ladder, start=1):
            ass_path = tmp_dir / "karaoke.ass"
            ass_script = build_ass_karaoke_script(
                timeline,
                width=profile.width,
                height=profile.height,
            )
            ass_path.write_text(ass_script, encoding="utf-8")

            candidate_mp4 = tmp_dir / f"attempt_{attempt_idx}.mp4"
            canvas_dur = duration_s + 0.5
            cmd = [
                ffmpeg_exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c=#111827:s={profile.width}x{profile.height}:r={profile.fps}:d={canvas_dur:.3f}",
                "-i",
                str(src_mp3),
                "-vf",
                "ass=karaoke.ass",
                "-c:v",
                "libx264",
                "-profile:v",
                "main",
                "-level",
                "3.1",
                "-preset",
                "veryfast",
                "-crf",
                str(profile.crf),
                "-maxrate",
                f"{profile.video_maxrate_kbps}k",
                "-bufsize",
                f"{profile.video_bufsize_kbps}k",
                "-g",
                str(profile.fps * 3),
                "-keyint_min",
                str(profile.fps),
                "-pix_fmt",
                "yuv420p",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-colorspace",
                "bt709",
                "-c:a",
                "aac",
                "-profile:a",
                "aac_low",
                "-ac",
                "2",
                "-ar",
                "44100",
                "-b:a",
                f"{profile.audio_bitrate_kbps}k",
                "-shortest",
                "-movflags",
                "+faststart",
                "-y",
                str(candidate_mp4),
            ]
            proc = subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if (
                proc.returncode != 0
                or not candidate_mp4.exists()
                or candidate_mp4.stat().st_size == 0
            ):
                raise Mp4ExportError(
                    f"ffmpeg MP4 render failed on profile {profile.name} "
                    f"(exit {proc.returncode}): {proc.stderr.strip()}"
                )

            size_bytes = candidate_mp4.stat().st_size
            attempt_summaries.append(f"{profile.name}={size_bytes}B")
            report = Mp4ExportReport(
                output_path=out_mp4,
                size_bytes=size_bytes,
                size_mb=round(size_bytes / 1_000_000.0, 3),
                width=profile.width,
                height=profile.height,
                fps=profile.fps,
                audio_bitrate_kbps=profile.audio_bitrate_kbps,
                video_maxrate_kbps=profile.video_maxrate_kbps,
                crf=profile.crf,
                attempts=attempt_idx,
                profile_name=profile.name,
                duration_s=round(duration_s, 3),
                target_max_bytes=target_max_bytes,
                hard_limit_bytes=hard_limit_bytes,
            )

            if best_report is None or size_bytes < best_report.size_bytes:
                best_candidate = candidate_mp4
                best_report = report

            if size_bytes <= target_max_bytes and size_bytes < hard_limit_bytes:
                _atomic_install_file(candidate_mp4, out_mp4)
                return report

        if best_candidate is not None and best_report is not None:
            if best_report.size_bytes < hard_limit_bytes:
                _atomic_install_file(best_candidate, out_mp4)
                return best_report.model_copy(update={"attempts": len(ladder)})
            raise Mp4ExportError(
                f"Rendered MP4 reached or exceeded hard limit ({hard_limit_bytes} bytes) across all "
                f"{len(ladder)} profiles ({', '.join(attempt_summaries)})."
            )

    raise Mp4ExportError("Failed to render MP4 output.")
