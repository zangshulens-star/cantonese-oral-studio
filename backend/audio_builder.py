"""FFmpeg audio stitching and global karaoke timeline construction."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence
from uuid import uuid4

from .config import get_ffmpeg_exe
from .jyutping import annotate_jyutping, clean_tts_text, to_hk_traditional
from .models import (
    CharAnnotation,
    CharTiming,
    KaraokeTimeline,
    PolicyConfig,
    QueueItem,
    RepeatGapMode,
    SegmentTiming,
    SpeedTier,
    VoiceId,
)
from .tts_engine import (
    TTSClipResult,
    align_word_boundaries_to_display,
    normalize_edge_rate,
)


class TTSProviderProtocol(Protocol):
    """Minimal protocol satisfied by EdgeTTSProvider and test doubles."""

    async def synthesize(
        self,
        tts_text: str,
        voice: VoiceId | str = ...,
        rate: SpeedTier | str = ...,
    ) -> TTSClipResult: ...


@dataclass(frozen=True)
class _ItemSpec:
    item: QueueItem
    tts_text: str
    speed: SpeedTier
    repeats: int
    annotations: list[CharAnnotation]
    dedup_key: tuple[str, str, str]


@dataclass(frozen=True)
class _PreparedItem:
    item: QueueItem
    tts_text: str
    speed: SpeedTier
    repeats: int
    clip: TTSClipResult
    relative_chars: list[CharTiming]


@dataclass(frozen=True)
class _AudioOp:
    kind: str  # "clip" or "silence"
    audio_path: Path | None = None
    duration_ms: int = 0


def compute_repeat_gap_ms(clip_duration_ms: int, mode: RepeatGapMode | str) -> int:
    """Compute follow-along silence duration in milliseconds for one repeat."""
    gap_mode = mode if isinstance(mode, RepeatGapMode) else RepeatGapMode(mode)
    if gap_mode is RepeatGapMode.none:
        return 0
    if gap_mode is RepeatGapMode.short:
        return 1200
    if gap_mode is RepeatGapMode.long:
        return 2500
    if gap_mode is RepeatGapMode.auto:
        return max(1000, min(6000, int(clip_duration_ms)))
    raise ValueError(f"Unsupported RepeatGapMode: {mode!r}")


def _coalesce_audio_ops(ops: Sequence[_AudioOp]) -> list[_AudioOp]:
    """Merge consecutive silence operations into single exact-duration silence spans."""
    coalesced: list[_AudioOp] = []
    for op in ops:
        if op.kind == "silence":
            if op.duration_ms <= 0:
                continue
            if coalesced and coalesced[-1].kind == "silence":
                prev = coalesced[-1]
                coalesced[-1] = _AudioOp(
                    kind="silence",
                    duration_ms=prev.duration_ms + op.duration_ms,
                )
                continue
        coalesced.append(op)
    return coalesced


def _run_ffmpeg_concat(ops: Sequence[_AudioOp], output_mp3: Path) -> None:
    """Stitch normalized 24kHz mono clips and exact anullsrc silences into a single MP3."""
    if not ops:
        raise ValueError("Cannot render empty audio operation list.")

    unique_paths: list[Path] = []
    path_to_input_idx: dict[Path, int] = {}
    path_use_counts: dict[Path, int] = {}

    for op in ops:
        if op.kind == "clip":
            assert op.audio_path is not None
            resolved = op.audio_path.resolve()
            if resolved not in path_to_input_idx:
                path_to_input_idx[resolved] = len(unique_paths)
                unique_paths.append(resolved)
                path_use_counts[resolved] = 0
            path_use_counts[resolved] += 1

    filter_lines: list[str] = []
    for path, input_idx in path_to_input_idx.items():
        uses = path_use_counts[path]
        base = (
            f"[{input_idx}:a]aresample=24000,"
            f"aformat=sample_rates=24000:channel_layouts=mono,"
            f"asetpts=PTS-STARTPTS"
        )
        if uses == 1:
            filter_lines.append(f"{base}[c{input_idx}_0]")
        else:
            split_labels = "".join(f"[c{input_idx}_{k}]" for k in range(uses))
            filter_lines.append(f"{base},asplit={uses}{split_labels}")

    path_next_slot: dict[Path, int] = {p: 0 for p in unique_paths}
    concat_labels: list[str] = []
    silence_counter = 0

    for op in ops:
        if op.kind == "clip":
            assert op.audio_path is not None
            resolved = op.audio_path.resolve()
            input_idx = path_to_input_idx[resolved]
            slot = path_next_slot[resolved]
            path_next_slot[resolved] = slot + 1
            concat_labels.append(f"[c{input_idx}_{slot}]")
        else:
            label = f"[s{silence_counter}]"
            silence_counter += 1
            dur_sec = op.duration_ms / 1000.0
            filter_lines.append(
                f"anullsrc=r=24000:cl=mono,atrim=duration={dur_sec:.6f},"
                f"asetpts=PTS-STARTPTS{label}"
            )
            concat_labels.append(label)

    if len(concat_labels) == 1:
        filter_lines.append(f"{concat_labels[0]}anull[outa]")
    else:
        inputs_expr = "".join(concat_labels)
        filter_lines.append(
            f"{inputs_expr}concat=n={len(concat_labels)}:v=0:a=1[outa]"
        )

    filter_script_text = ";\n".join(filter_lines) + "\n"
    ffmpeg_exe = get_ffmpeg_exe()

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp3 = output_mp3.parent / f".{output_mp3.name}.{uuid4().hex}.tmp.mp3"

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".ffscript",
        encoding="utf-8",
        delete=False,
    ) as script_file:
        script_file.write(filter_script_text)
        script_path = Path(script_file.name)

    try:
        cmd: list[str] = [ffmpeg_exe, "-hide_banner", "-loglevel", "error"]
        for path in unique_paths:
            cmd.extend(["-i", str(path)])
        cmd.extend(
            [
                "-/filter_complex",
                str(script_path),
                "-map",
                "[outa]",
                "-c:a",
                "libmp3lame",
                "-ar",
                "24000",
                "-ac",
                "1",
                "-b:a",
                "64k",
                "-y",
                str(tmp_mp3),
            ]
        )
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not tmp_mp3.exists() or tmp_mp3.stat().st_size == 0:
            raise RuntimeError(
                f"ffmpeg concat failed (exit {proc.returncode}): {proc.stderr.strip()}"
            )
        os.replace(tmp_mp3, output_mp3)
    except Exception:
        tmp_mp3.unlink(missing_ok=True)
        raise
    finally:
        script_path.unlink(missing_ok=True)


def _atomic_write_timeline(timeline_path: Path, timeline: KaraokeTimeline) -> None:
    timeline_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = timeline_path.parent / f".{timeline_path.name}.{uuid4().hex}.tmp"
    payload = json.dumps(
        timeline.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, timeline_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


async def build_merged_audio_and_timeline(
    items: Sequence[QueueItem],
    policy: PolicyConfig,
    output_dir: Path,
    tts_provider: TTSProviderProtocol,
) -> tuple[Path, Path, KaraokeTimeline]:
    """Synthesize selected queue items once, stitch repeats + gaps into merged.mp3 & timeline.json."""
    selected_items = [item for item in items if item.selected]
    if not selected_items:
        raise ValueError("No selected queue items to build.")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    item_specs: list[_ItemSpec] = []
    for item in selected_items:
        eff_tts_text = (
            item.tts_text.strip()
            if item.tts_text and item.tts_text.strip()
            else clean_tts_text(item.display_text)
        )
        eff_speed = item.speed_override or policy.speed
        eff_repeats = (
            item.repeat_override
            if item.repeat_override is not None
            else policy.repeats
        )
        annotations = (
            list(item.chars)
            if len(item.chars) == len(item.display_text)
            else annotate_jyutping(item.display_text)
        )
        dedup_key = (
            to_hk_traditional(eff_tts_text),
            policy.voice.value,
            normalize_edge_rate(eff_speed),
        )
        item_specs.append(
            _ItemSpec(
                item=item,
                tts_text=eff_tts_text,
                speed=eff_speed,
                repeats=eff_repeats,
                annotations=annotations,
                dedup_key=dedup_key,
            )
        )

    semaphore = asyncio.Semaphore(3)
    in_flight: dict[tuple[str, str, str], asyncio.Task[TTSClipResult]] = {}
    unique_keys_in_order: list[tuple[str, str, str]] = []

    async def _synth_with_bound(tts_text: str, speed: SpeedTier) -> TTSClipResult:
        async with semaphore:
            return await tts_provider.synthesize(
                tts_text=tts_text,
                voice=policy.voice,
                rate=speed,
            )

    for spec in item_specs:
        if spec.dedup_key not in in_flight:
            unique_keys_in_order.append(spec.dedup_key)
            in_flight[spec.dedup_key] = asyncio.create_task(
                _synth_with_bound(spec.tts_text, spec.speed)
            )

    try:
        unique_clips = await asyncio.gather(
            *(in_flight[key] for key in unique_keys_in_order)
        )
    except BaseException:
        for task in in_flight.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*in_flight.values(), return_exceptions=True)
        raise

    synth_cache: dict[tuple[str, str, str], TTSClipResult] = dict(
        zip(unique_keys_in_order, unique_clips)
    )

    prepared: list[_PreparedItem] = []
    for spec in item_specs:
        clip = synth_cache[spec.dedup_key]
        relative_chars = align_word_boundaries_to_display(
            display_text=spec.item.display_text,
            tts_text=spec.tts_text,
            boundaries=clip.boundaries,
            duration_ms=clip.duration_ms,
            annotations=spec.annotations,
        )
        prepared.append(
            _PreparedItem(
                item=spec.item,
                tts_text=spec.tts_text,
                speed=spec.speed,
                repeats=spec.repeats,
                clip=clip,
                relative_chars=relative_chars,
            )
        )

    cursor_ms = 0
    segment_index = 0
    segments: list[SegmentTiming] = []
    raw_ops: list[_AudioOp] = []

    for item_idx, entry in enumerate(prepared):
        clip_dur = entry.clip.duration_ms
        repeat_gap_ms = compute_repeat_gap_ms(clip_dur, policy.repeat_gap_mode)

        for rep_idx in range(1, entry.repeats + 1):
            seg_start = cursor_ms
            seg_end = seg_start + clip_dur
            gap_end = seg_end + repeat_gap_ms

            raw_ops.append(_AudioOp(kind="clip", audio_path=entry.clip.audio_path))
            if repeat_gap_ms > 0:
                raw_ops.append(_AudioOp(kind="silence", duration_ms=repeat_gap_ms))

            shifted_chars = [
                CharTiming(
                    char=ct.char,
                    jyutping=ct.jyutping,
                    start_ms=ct.start_ms + seg_start,
                    end_ms=ct.end_ms + seg_start,
                    is_word=ct.is_word,
                )
                for ct in entry.relative_chars
            ]

            segments.append(
                SegmentTiming(
                    segment_index=segment_index,
                    item_id=entry.item.id,
                    display_text=entry.item.display_text,
                    tts_text=entry.tts_text,
                    note=entry.item.note,
                    speed=entry.speed,
                    repeat_index=rep_idx,
                    repeat_total=entry.repeats,
                    start_ms=seg_start,
                    end_ms=seg_end,
                    gap_end_ms=gap_end,
                    chars=shifted_chars,
                )
            )
            cursor_ms = gap_end
            segment_index += 1

        if item_idx < len(prepared) - 1 and policy.sentence_gap_ms > 0:
            raw_ops.append(_AudioOp(kind="silence", duration_ms=policy.sentence_gap_ms))
            cursor_ms += policy.sentence_gap_ms

    coalesced_ops = _coalesce_audio_ops(raw_ops)
    merged_mp3_path = out_dir / "merged.mp3"
    timeline_json_path = out_dir / "timeline.json"

    await asyncio.to_thread(_run_ffmpeg_concat, coalesced_ops, merged_mp3_path)

    timeline = KaraokeTimeline(
        version=1,
        title=policy.title,
        voice=policy.voice,
        speed=policy.speed,
        repeats=policy.repeats,
        total_duration_ms=cursor_ms,
        segments=segments,
    )
    _atomic_write_timeline(timeline_json_path, timeline)

    return merged_mp3_path, timeline_json_path, timeline
