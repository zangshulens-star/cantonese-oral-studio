"""Edge TTS Cantonese synthesis, disk caching, and character-level timeline alignment."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence
from uuid import uuid4

import aiohttp
import edge_tts
from edge_tts.exceptions import EdgeTTSException
from mutagen.mp3 import MP3

from .config import Settings, get_ffmpeg_exe, get_settings
from .jyutping import annotate_jyutping, is_word_char, to_hk_traditional
from .models import SPEED_RATE_MAP, CharAnnotation, CharTiming, SpeedTier, VoiceId

_RATE_RE = re.compile(r"^[+-]\d+%$")
_FFMPEG_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_TICKS_PER_MS = 10_000


@dataclass(frozen=True)
class TTSClipResult:
    """Synthesized (or cached) single-sentence TTS audio clip with WordBoundary metadata."""

    audio_path: Path
    duration_ms: int
    boundaries: list[dict[str, Any]]
    cache_hit: bool
    tts_text: str
    voice: str
    rate: str


def normalize_edge_rate(rate: SpeedTier | str) -> str:
    """Normalize a SpeedTier or rate string to Edge TTS signed percentage syntax.

    Example:
        SpeedTier.normal / "0%" -> "+0%"
        SpeedTier.slow / "-25%" -> "-25%"
    """
    if isinstance(rate, SpeedTier):
        raw = SPEED_RATE_MAP[rate]
    else:
        raw = str(rate).strip()
        if raw in {tier.value for tier in SpeedTier}:
            raw = SPEED_RATE_MAP[SpeedTier(raw)]

    if raw and raw[0].isdigit():
        raw = f"+{raw}"

    if not _RATE_RE.match(raw):
        raise ValueError(f"Invalid Edge TTS rate string: {rate!r}")
    return raw


def _probe_duration_via_ffmpeg(audio_path: Path) -> int:
    ffmpeg_exe = get_ffmpeg_exe()
    proc = subprocess.run(
        [ffmpeg_exe, "-i", str(audio_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    match = _FFMPEG_DURATION_RE.search(proc.stderr or "")
    if not match:
        raise RuntimeError(f"Could not probe duration for {audio_path} via ffmpeg")
    hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
    return max(1, round((hours * 3600 + minutes * 60 + seconds) * 1000))


def probe_audio_duration_ms(audio_path: Path) -> int:
    """Probe exact MP3 duration in milliseconds via mutagen with ffmpeg fallback."""
    try:
        audio = MP3(str(audio_path))
        length_sec = getattr(audio.info, "length", 0.0) or 0.0
        if length_sec > 0:
            return max(1, round(length_sec * 1000))
    except Exception:
        pass
    return _probe_duration_via_ffmpeg(audio_path)


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".{target_path.name}.{uuid4().hex}.tmp"
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(target_path, encoded)


class EdgeTTSProvider:
    """Content-addressed disk-cached Edge TTS provider for HK Cantonese."""

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        proxy: Optional[str] = None,
        settings: Optional[Settings] = None,
        max_attempts: int = 4,
        stream_timeout_s: float = 20.0,
    ) -> None:
        cfg = settings or get_settings()
        self.cache_dir: Path = Path(cache_dir) if cache_dir is not None else cfg.tts_cache_dir
        raw_proxy = proxy if proxy is not None else cfg.tts_proxy
        self.proxy: Optional[str] = (
            raw_proxy.strip() if isinstance(raw_proxy, str) and raw_proxy.strip() else None
        )
        self.max_attempts: int = max(1, int(max_attempts))
        self.stream_timeout_s: float = max(0.01, float(stream_timeout_s))

    def _build_proxy_schedule(self) -> list[Optional[str]]:
        """Build per-attempt proxy schedule alternating configured proxy and direct (None)."""
        if self.proxy:
            return [self.proxy if idx % 2 == 0 else None for idx in range(self.max_attempts)]
        return [None] * self.max_attempts

    @staticmethod
    def build_cache_key(synth_text: str, voice: str, rate: str) -> str:
        digest_input = f"{synth_text}|{voice}|{rate}".encode("utf-8")
        return hashlib.sha256(digest_input).hexdigest()

    async def synthesize(
        self,
        tts_text: str,
        voice: VoiceId | str = VoiceId.hiu_maan,
        rate: SpeedTier | str = SpeedTier.slow,
    ) -> TTSClipResult:
        """Synthesize Cantonese audio + WordBoundary timings, serving from disk cache on hit."""
        cleaned_input = (tts_text or "").strip()
        if not cleaned_input:
            raise ValueError("tts_text must not be empty.")

        synth_text = to_hk_traditional(cleaned_input)
        voice_str = voice.value if isinstance(voice, VoiceId) else str(voice).strip()
        edge_rate = normalize_edge_rate(rate)

        cache_key = self.build_cache_key(synth_text, voice_str, edge_rate)
        mp3_path = self.cache_dir / f"{cache_key}.mp3"
        meta_path = self.cache_dir / f"{cache_key}.meta.json"

        # Serve from cache only when both audio and metadata are intact.
        if mp3_path.exists() and meta_path.exists() and mp3_path.stat().st_size > 0:
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                duration_ms = int(meta["duration_ms"])
                boundaries = list(meta.get("boundaries", []))
                if duration_ms > 0:
                    return TTSClipResult(
                        audio_path=mp3_path,
                        duration_ms=duration_ms,
                        boundaries=boundaries,
                        cache_hit=True,
                        tts_text=synth_text,
                        voice=voice_str,
                        rate=edge_rate,
                    )
            except Exception:
                # Corrupt metadata; fall through and regenerate cleanly.
                pass

        audio_chunks: list[bytes] = []
        boundaries: list[dict[str, Any]] = []
        last_exc: Optional[Exception] = None
        proxy_schedule = self._build_proxy_schedule()

        for attempt, attempt_proxy in enumerate(proxy_schedule, start=1):
            audio_chunks = []
            boundaries = []
            try:
                communicate = edge_tts.Communicate(
                    text=synth_text,
                    voice=voice_str,
                    rate=edge_rate,
                    boundary="WordBoundary",
                    proxy=attempt_proxy,
                )
                async with asyncio.timeout(self.stream_timeout_s):
                    async for chunk in communicate.stream():
                        chunk_type = chunk.get("type")
                        if chunk_type == "audio":
                            data = chunk.get("data")
                            if data:
                                audio_chunks.append(data)
                        elif chunk_type == "WordBoundary":
                            offset = int(chunk["offset"])
                            duration = int(chunk["duration"])
                            boundaries.append(
                                {
                                    "text": str(chunk["text"]),
                                    "offset": offset,
                                    "duration": duration,
                                    "start_ms": round(offset / _TICKS_PER_MS),
                                    "end_ms": round((offset + duration) / _TICKS_PER_MS),
                                }
                            )
                if audio_chunks:
                    last_exc = None
                    break
                last_exc = RuntimeError(
                    f"Edge TTS returned no audio bytes for text: {synth_text!r}"
                )
            except (
                EdgeTTSException,
                aiohttp.ClientError,
                asyncio.TimeoutError,
                TimeoutError,
                OSError,
            ) as exc:
                last_exc = exc

            if attempt < self.max_attempts:
                await asyncio.sleep(min(0.5 * attempt, self.stream_timeout_s))

        if last_exc is not None:
            raise last_exc

        audio_bytes = b"".join(audio_chunks)
        if not audio_bytes:
            raise RuntimeError(f"Edge TTS returned no audio bytes for text: {synth_text!r}")

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(mp3_path, audio_bytes)
        duration_ms = await asyncio.to_thread(probe_audio_duration_ms, mp3_path)

        meta_payload = {
            "version": 1,
            "tts_text": cleaned_input,
            "synth_text": synth_text,
            "voice": voice_str,
            "rate": edge_rate,
            "duration_ms": duration_ms,
            "boundaries": boundaries,
        }
        _atomic_write_json(meta_path, meta_payload)

        return TTSClipResult(
            audio_path=mp3_path,
            duration_ms=duration_ms,
            boundaries=boundaries,
            cache_hit=False,
            tts_text=synth_text,
            voice=voice_str,
            rate=edge_rate,
        )


def _extract_boundary_ms(boundary: dict[str, Any], duration_ms: int) -> tuple[int, int]:
    """Convert raw Edge TTS 100ns ticks (or precomputed ms) into clamped [start_ms, end_ms]."""
    if "offset" in boundary and "duration" in boundary:
        start_ms = round(int(boundary["offset"]) / _TICKS_PER_MS)
        end_ms = round((int(boundary["offset"]) + int(boundary["duration"])) / _TICKS_PER_MS)
    else:
        start_ms = int(boundary.get("start_ms", 0))
        end_ms = int(boundary.get("end_ms", start_ms))

    upper = max(0, int(duration_ms))
    start_ms = max(0, min(start_ms, upper))
    end_ms = max(start_ms, min(end_ms, upper))
    return start_ms, end_ms


def _build_hk_norm_chars(display_text: str) -> list[str]:
    """Return a 1:1 list of lowercased HK-Traditional characters for display_text."""
    hk_full = to_hk_traditional(display_text)
    if len(hk_full) == len(display_text):
        return [ch.lower() for ch in hk_full]
    result: list[str] = []
    for ch in display_text:
        hk_ch = to_hk_traditional(ch)
        result.append((hk_ch[0] if hk_ch else ch).lower())
    return result


def _extract_word_chars(text: str) -> str:
    """Keep only pronounceable word characters (CJK + ASCII alnum), normalized to HK + lower."""
    hk = to_hk_traditional(text)
    return "".join(ch.lower() for ch in hk if is_word_char(ch))


def align_word_boundaries_to_display(
    display_text: str,
    tts_text: str,
    boundaries: Sequence[dict[str, Any]],
    duration_ms: int,
    annotations: Sequence[CharAnnotation],
) -> list[CharTiming]:
    """Align Edge TTS WordBoundary timings 1:1 onto every character of display_text.

    Multi-character boundaries are linearly interpolated across their normalized
    characters and globally aligned against display word characters using
    difflib.SequenceMatcher(autojunk=False). Unmatched characters (parentheticals,
    punctuation, spaces) are monotonically interpolated so every character satisfies:
        0 <= start_ms <= end_ms <= duration_ms
    """
    _ = tts_text
    if not display_text:
        return []

    upper_ms = max(0, int(duration_ms))
    ann_list = (
        list(annotations)
        if len(annotations) == len(display_text)
        else annotate_jyutping(display_text)
    )
    n = len(display_text)
    hk_chars = _build_hk_norm_chars(display_text)

    word_entries: list[tuple[int, str]] = [
        (idx, hk_chars[idx])
        for idx in range(n)
        if ann_list[idx].is_word or is_word_char(display_text[idx])
    ]

    boundary_chars: list[tuple[str, int, int]] = []
    for boundary in boundaries:
        tok_text = str(boundary.get("text", ""))
        norm_tok = _extract_word_chars(tok_text)
        if not norm_tok:
            continue
        b_start, b_end = _extract_boundary_ms(boundary, upper_ms)
        count = len(norm_tok)
        span = b_end - b_start
        for pos, ch in enumerate(norm_tok):
            c_start = b_start + round(span * pos / count)
            c_end = b_start + round(span * (pos + 1) / count)
            boundary_chars.append((ch, c_start, max(c_start, c_end)))

    assigned: list[Optional[tuple[int, int]]] = [None] * n
    if word_entries and boundary_chars:
        display_word_chars = [ch for _, ch in word_entries]
        tts_word_chars = [ch for ch, _, _ in boundary_chars]
        matcher = difflib.SequenceMatcher(
            a=display_word_chars,
            b=tts_word_chars,
            autojunk=False,
        )
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    char_idx = word_entries[i1 + offset][0]
                    _, c_start, c_end = boundary_chars[j1 + offset]
                    assigned[char_idx] = (c_start, c_end)
            elif tag == "replace" and i2 > i1 and j2 > j1:
                lo = boundary_chars[j1][1]
                hi = max(lo, boundary_chars[j2 - 1][2])
                d_len = i2 - i1
                span = hi - lo
                for offset in range(d_len):
                    char_idx = word_entries[i1 + offset][0]
                    c_start = lo + round(span * offset / d_len)
                    c_end = lo + round(span * (offset + 1) / d_len)
                    assigned[char_idx] = (c_start, max(c_start, c_end))

    matched_positions = [idx for idx, timing in enumerate(assigned) if timing is not None]
    if not matched_positions:
        targets = [idx for idx, _ in word_entries] or list(range(n))
        count = len(targets)
        for pos, char_idx in enumerate(targets):
            c_start = round(upper_ms * pos / count)
            c_end = round(upper_ms * (pos + 1) / count)
            assigned[char_idx] = (c_start, max(c_start, c_end))
        matched_positions = targets

    first_idx = matched_positions[0]
    if first_idx > 0:
        first_start = assigned[first_idx][0]  # type: ignore[index]
        for pos in range(first_idx):
            c_start = round(first_start * pos / first_idx)
            c_end = round(first_start * (pos + 1) / first_idx)
            assigned[pos] = (c_start, max(c_start, c_end))

    for m_pos in range(len(matched_positions) - 1):
        left_idx = matched_positions[m_pos]
        right_idx = matched_positions[m_pos + 1]
        gap_len = right_idx - left_idx - 1
        if gap_len <= 0:
            continue
        lo = assigned[left_idx][1]  # type: ignore[index]
        hi = max(lo, assigned[right_idx][0])  # type: ignore[index]
        span = hi - lo
        for step in range(gap_len):
            c_start = lo + round(span * step / gap_len)
            c_end = lo + round(span * (step + 1) / gap_len)
            assigned[left_idx + 1 + step] = (c_start, max(c_start, c_end))

    last_idx = matched_positions[-1]
    if last_idx < n - 1:
        tail_len = n - 1 - last_idx
        lo = assigned[last_idx][1]  # type: ignore[index]
        hi = max(lo, upper_ms)
        span = hi - lo
        for step in range(tail_len):
            c_start = lo + round(span * step / tail_len)
            c_end = lo + round(span * (step + 1) / tail_len)
            assigned[last_idx + 1 + step] = (c_start, max(c_start, c_end))

    timings: list[CharTiming] = []
    prev_end = 0
    for idx, ann in enumerate(ann_list):
        raw_start, raw_end = assigned[idx] or (prev_end, prev_end)
        s = max(prev_end, min(int(raw_start), upper_ms))
        e = max(s, min(int(raw_end), upper_ms))
        prev_end = e
        timings.append(
            CharTiming(
                char=ann.char,
                jyutping=ann.jyutping,
                start_ms=s,
                end_ms=e,
                is_word=ann.is_word,
            )
        )

    return timings
