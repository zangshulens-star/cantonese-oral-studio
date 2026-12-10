"""Unit tests for configuration, Jyutping, Edge TTS caching/alignment, and FFmpeg audio stitching."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from backend.audio_builder import build_merged_audio_and_timeline, compute_repeat_gap_ms
from backend.config import DEFAULT_OPENAI_BASE_URL, Settings, get_ffmpeg_exe
from backend.jyutping import (
    annotate_jyutping,
    clean_tts_text,
    split_slash_examples,
    to_hk_traditional,
    to_simplified,
)
from backend.models import (
    SPEED_RATE_MAP,
    KaraokeTimeline,
    PolicyConfig,
    QueueItem,
    RepeatGapMode,
    SpeedTier,
    VoiceId,
)
from backend.tts_engine import (
    EdgeTTSProvider,
    TTSClipResult,
    align_word_boundaries_to_display,
    normalize_edge_rate,
    probe_audio_duration_ms,
)


def _generate_silent_mp3(path: Path, duration_ms: int) -> Path:
    """Create a real valid 24kHz mono MP3 file of the requested duration via bundled ffmpeg."""
    ffmpeg_exe = get_ffmpeg_exe()
    dur_sec = duration_ms / 1000.0
    proc = subprocess.run(
        [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=24000:cl=mono",
            "-t",
            f"{dur_sec:.6f}",
            "-c:a",
            "libmp3lame",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-b:a",
            "48k",
            "-y",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Failed to generate fixture MP3: {proc.stderr}"
    return path


def test_settings_from_env_provider_resolution_and_dotenv(tmp_path: Path) -> None:
    # 1. Empty env -> auto resolves cleanly to offline mode with zero hardcoded defaults
    cfg_empty = Settings.from_env({})
    assert cfg_empty.resolved_llm_provider == "offline"
    assert cfg_empty.kimi_base_url == ""
    assert cfg_empty.kimi_token_file is None
    assert cfg_empty.llm_api_key == ""

    # 2. LLM_API_KEY present -> auto resolves to openai_compatible with default base URL
    cfg_openai = Settings.from_env({"LLM_API_KEY": "test-api-key-value"})
    assert cfg_openai.resolved_llm_provider == "openai_compatible"
    assert cfg_openai.llm_base_url == DEFAULT_OPENAI_BASE_URL
    assert cfg_openai.llm_model == "gpt-4o-mini"

    # 3. Local Ollama LLM_BASE_URL without key -> auto resolves to openai_compatible
    cfg_ollama = Settings.from_env(
        {
            "LLM_BASE_URL": "http://127.0.0.1:11434/v1/",
            "LLM_MODEL": "qwen2.5vl:7b",
        }
    )
    assert cfg_ollama.resolved_llm_provider == "openai_compatible"
    assert cfg_ollama.llm_base_url == "http://127.0.0.1:11434/v1"
    assert cfg_ollama.llm_model == "qwen2.5vl:7b"

    # 4. Explicit KIMI_BASE_URL + KIMI_TOKEN_FILE -> auto resolves to kimi_local
    tok_path = tmp_path / "local_token.txt"
    cfg_kimi = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "custom_data"),
            "KIMI_BASE_URL": "http://127.0.0.1:59999/",
            "KIMI_TOKEN_FILE": str(tok_path),
            "HTTPS_PROXY": "http://127.0.0.1:7890",
        }
    )
    assert cfg_kimi.resolved_llm_provider == "kimi_local"
    assert cfg_kimi.data_dir == tmp_path / "custom_data"
    assert cfg_kimi.tts_cache_dir == tmp_path / "custom_data" / "tts_cache"
    assert cfg_kimi.kimi_base_url == "http://127.0.0.1:59999"
    assert cfg_kimi.kimi_token_file == tok_path
    assert cfg_kimi.tts_proxy == "http://127.0.0.1:7890"

    # 5. .env file loader works when env is None without overriding process env
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        'LLM_PROVIDER=openai_compatible\nLLM_BASE_URL="http://127.0.0.1:11434/v1"\nLLM_MODEL=llama3.2-vision\n',
        encoding="utf-8",
    )
    cfg_dotenv = Settings.from_env(dotenv_path=dotenv)
    assert cfg_dotenv.llm_provider == "openai_compatible"
    assert cfg_dotenv.llm_model == "llama3.2-vision"

    # 6. Bundled ffmpeg & speed rates
    assert Path(cfg_empty.get_ffmpeg_exe()).exists()
    assert SPEED_RATE_MAP == {
        SpeedTier.slow: "-25%",
        SpeedTier.medium: "-10%",
        SpeedTier.normal: "0%",
    }
    assert normalize_edge_rate(SpeedTier.normal) == "+0%"
    assert normalize_edge_rate("0%") == "+0%"
    assert normalize_edge_rate(SpeedTier.slow) == "-25%"


def test_opencc_roundtrip_and_mixed_sc_tc_jyutping() -> None:
    assert to_hk_traditional("呢间茶餐厅嘅菠萝油好正呀！") == "呢間茶餐廳嘅菠蘿油好正呀！"
    assert to_simplified("呢間茶餐廳嘅菠蘿油好正呀！") == "呢间茶餐厅嘅菠萝油好正呀！"

    # Mixed SC/TC + English loanword OT
    text_mixed = "你今日开会要唔要 OT 呀？"
    ann_mixed = annotate_jyutping(text_mixed)
    assert len(ann_mixed) == len(text_mixed)
    assert "".join(a.char for a in ann_mixed) == text_mixed
    assert ann_mixed[0].jyutping == "nei5"
    assert ann_mixed[3].char == "开" and ann_mixed[3].jyutping == "hoi1"
    assert ann_mixed[4].char == "会" and ann_mixed[4].jyutping == "wui2"
    assert ann_mixed[9].char == "O" and ann_mixed[9].is_word and ann_mixed[9].jyutping == ""
    assert ann_mixed[10].char == "T" and ann_mixed[10].is_word and ann_mixed[10].jyutping == ""
    assert ann_mixed[12].char == "呀" and ann_mixed[12].jyutping == "aa3"
    assert ann_mixed[13].char == "？" and not ann_mixed[13].is_word

    # CJK Extension B character support ("𨋢" = lift/elevator in HK Cantonese)
    ext_b = "搭𨋢上樓"
    ann_ext = annotate_jyutping(ext_b)
    assert len(ann_ext) == 4
    assert ann_ext[1].char == "𨋢"
    assert ann_ext[1].is_word is True


def test_split_slash_examples_and_clean_tts_text() -> None:
    assert split_slash_examples("呢/嗰杯凍檸茶幾好飲。") == [
        "呢杯凍檸茶幾好飲。",
        "嗰杯凍檸茶幾好飲。",
    ]
    assert split_slash_examples("唔好急，慢慢嚟！/咪急，慢慢嚟！") == [
        "唔好急，慢慢嚟！",
        "咪急，慢慢嚟！",
    ]
    assert split_slash_examples("我食飯/麵。") == ["我食飯。", "我食麵。"]
    assert split_slash_examples("早晨！") == ["早晨！"]
    assert split_slash_examples("   ") == []

    assert clean_tts_text("噉(咁)，我哋聽日再傾啦！") == "咁，我哋聽日再傾啦！"
    assert clean_tts_text("噉（咁），我哋聽日再傾啦！") == "咁，我哋聽日再傾啦！"
    assert clean_tts_text("電梯(𨋢)壞咗。") == "電梯壞咗。"
    assert clean_tts_text("佢(他)今日放假。") == "佢今日放假。"
    assert clean_tts_text("你今日开会要唔要 OT 呀？") == "你今日开会要唔要 OT 呀？"


def test_align_word_boundaries_multi_char_english_and_monotonic() -> None:
    text_morning = "早晨！"
    timings_morning = align_word_boundaries_to_display(
        display_text=text_morning,
        tts_text=text_morning,
        boundaries=[{"text": "早晨", "offset": 1_000_000, "duration": 4_000_000}],
        duration_ms=600,
        annotations=annotate_jyutping(text_morning),
    )
    assert len(timings_morning) == 3
    assert (timings_morning[0].start_ms, timings_morning[0].end_ms) == (100, 300)
    assert (timings_morning[1].start_ms, timings_morning[1].end_ms) == (300, 500)
    assert (timings_morning[2].start_ms, timings_morning[2].end_ms) == (500, 600)

    text_ot = "你今日开会要唔要 OT 呀？"
    boundaries_ot = [
        {"text": "你", "offset": 500_000, "duration": 2_000_000},
        {"text": "今日", "offset": 2_500_000, "duration": 4_000_000},
        {"text": "開會", "offset": 6_500_000, "duration": 4_000_000},
        {"text": "要唔要", "offset": 10_500_000, "duration": 4_500_000},
        {"text": "OT", "offset": 15_000_000, "duration": 4_000_000},
        {"text": "呀", "offset": 19_000_000, "duration": 2_000_000},
    ]
    timings_ot = align_word_boundaries_to_display(
        display_text=text_ot,
        tts_text=text_ot,
        boundaries=boundaries_ot,
        duration_ms=2200,
        annotations=annotate_jyutping(text_ot),
    )
    assert len(timings_ot) == len(text_ot)
    assert timings_ot[3].char == "开" and (timings_ot[3].start_ms, timings_ot[3].end_ms) == (650, 850)
    assert timings_ot[9].char == "O" and (timings_ot[9].start_ms, timings_ot[9].end_ms) == (1500, 1700)
    assert timings_ot[10].char == "T" and (timings_ot[10].start_ms, timings_ot[10].end_ms) == (1700, 1900)
    for idx, ct in enumerate(timings_ot):
        assert 0 <= ct.start_ms <= ct.end_ms <= 2200
        if idx > 0:
            assert ct.start_ms >= timings_ot[idx - 1].end_ms


@pytest.mark.asyncio
async def test_edge_tts_provider_cache_and_proxy_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture_mp3 = _generate_silent_mp3(tmp_path / "fixture.mp3", 450)
    fixture_bytes = fixture_mp3.read_bytes()
    seen_proxies: list[str | None] = []

    class FakeCommunicate:
        def __init__(self, text: str, voice: str, rate: str, boundary: str, proxy: str | None = None):
            self.proxy = proxy
            seen_proxies.append(proxy)

        async def stream(self):
            if self.proxy is not None:
                raise OSError("Simulated proxy connect error")
            yield {"type": "WordBoundary", "text": "早晨", "offset": 500_000, "duration": 3_000_000}
            yield {"type": "audio", "data": fixture_bytes}

    monkeypatch.setattr("backend.tts_engine.edge_tts.Communicate", FakeCommunicate)
    provider = EdgeTTSProvider(
        cache_dir=tmp_path / "cache",
        proxy="http://127.0.0.1:9",
        max_attempts=2,
        stream_timeout_s=5.0,
    )

    first = await provider.synthesize("早晨", voice=VoiceId.hiu_maan, rate=SpeedTier.slow)
    assert first.cache_hit is False
    assert first.audio_path.exists()
    assert seen_proxies == ["http://127.0.0.1:9", None]

    # Second identical call hits SHA-256 disk cache without invoking Edge TTS again
    second = await provider.synthesize("早晨", voice=VoiceId.hiu_maan, rate=SpeedTier.slow)
    assert second.cache_hit is True
    assert second.audio_path == first.audio_path
    assert len(seen_proxies) == 2


@pytest.mark.asyncio
async def test_build_merged_audio_and_timeline_stitching_and_concurrency(tmp_path: Path) -> None:
    clip_a = _generate_silent_mp3(tmp_path / "a.mp3", 400)
    clip_b = _generate_silent_mp3(tmp_path / "b.mp3", 500)

    active = 0
    max_active = 0
    calls: list[tuple[str, str, str]] = []

    class FakeTTS:
        async def synthesize(
            self,
            tts_text: str,
            voice: VoiceId | str = VoiceId.hiu_maan,
            rate: SpeedTier | str = SpeedTier.slow,
        ) -> TTSClipResult:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            calls.append((tts_text, str(voice), str(rate)))
            await asyncio.sleep(0.02)
            active -= 1
            path = clip_a if "飲茶" in tts_text else clip_b
            dur = probe_audio_duration_ms(path)
            return TTSClipResult(
                audio_path=path,
                duration_ms=dur,
                boundaries=[{"text": tts_text, "offset": 0, "duration": dur * 10_000}],
                cache_hit=False,
                tts_text=tts_text,
                voice=str(voice),
                rate=str(rate),
            )

    items = [
        QueueItem(id="i1", display_text="去飲茶吖！", note="去喝茶吧！", selected=True),
        QueueItem(id="i2", display_text="唔選呢句", selected=False),
        QueueItem(id="i3", display_text="菠蘿油好正！", note="菠萝油很棒！", selected=True),
        QueueItem(id="i4", display_text="去飲茶吖！", note="重复句去重验证", selected=True),
    ]
    policy = PolicyConfig(
        voice=VoiceId.hiu_maan,
        speed=SpeedTier.slow,
        repeats=2,
        repeat_gap_mode=RepeatGapMode.short,
        sentence_gap_ms=800,
        title="日常對話練習",
    )

    out_dir = tmp_path / "job_out"
    mp3_path, timeline_path, timeline = await build_merged_audio_and_timeline(
        items, policy, out_dir, FakeTTS()
    )

    assert mp3_path.is_file() and mp3_path.stat().st_size > 0
    assert timeline_path.is_file()
    assert len(calls) == 2  # i1 and i4 deduplicated
    assert max_active <= 3
    assert len(timeline.segments) == 6  # 3 selected items x 2 repeats
    assert compute_repeat_gap_ms(800, RepeatGapMode.auto) == 1000
    assert compute_repeat_gap_ms(2200, RepeatGapMode.auto) == 2200
    assert compute_repeat_gap_ms(9000, RepeatGapMode.auto) == 6000

    reloaded = KaraokeTimeline.model_validate(
        json.loads(timeline_path.read_text(encoding="utf-8"))
    )
    assert reloaded.total_duration_ms == timeline.total_duration_ms
    actual_mp3_ms = probe_audio_duration_ms(mp3_path)
    assert abs(actual_mp3_ms - timeline.total_duration_ms) < 400
