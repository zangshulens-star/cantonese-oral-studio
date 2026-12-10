"""Pydantic v2 domain models for queues, speech policy, and karaoke timelines."""

from __future__ import annotations

from enum import Enum
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field


class SpeedTier(str, Enum):
    """Three-tier Cantonese speech rate presets."""

    slow = "slow"
    medium = "medium"
    normal = "normal"

    @property
    def rate(self) -> str:
        return SPEED_RATE_MAP[self]


SPEED_RATE_MAP: dict[SpeedTier, str] = {
    SpeedTier.slow: "-25%",
    SpeedTier.medium: "-10%",
    SpeedTier.normal: "0%",
}


class RepeatGapMode(str, Enum):
    """Follow-along silence duration strategy between repeats."""

    none = "none"
    short = "short"
    auto = "auto"
    long = "long"


class VoiceId(str, Enum):
    """Supported Hong Kong Cantonese Edge Neural voices."""

    hiu_maan = "zh-HK-HiuMaanNeural"
    wan_lung = "zh-HK-WanLungNeural"
    hiu_gaai = "zh-HK-HiuGaaiNeural"


class CharAnnotation(BaseModel):
    """Single-character Jyutping annotation aligned 1:1 with display_text."""

    char: str
    jyutping: str = ""
    is_word: bool = True


class QueueItem(BaseModel):
    """Single practice sentence in the training queue."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    display_text: str
    tts_text: Optional[str] = None
    note: str = ""
    source_word: str = ""
    selected: bool = True
    speed_override: Optional[SpeedTier] = None
    repeat_override: Optional[int] = Field(default=None, ge=1, le=5)
    chars: list[CharAnnotation] = Field(default_factory=list)


class PolicyConfig(BaseModel):
    """Synthesis, repeat, and silence-gap policy for a training session."""

    voice: VoiceId = VoiceId.hiu_maan
    speed: SpeedTier = SpeedTier.slow
    repeats: int = Field(default=2, ge=1, le=5)
    repeat_gap_mode: RepeatGapMode = RepeatGapMode.auto
    sentence_gap_ms: int = Field(default=1200, ge=0, le=30000)
    title: str = ""


class CharTiming(BaseModel):
    """Millisecond timing span for one character in display_text."""

    char: str
    jyutping: str = ""
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    is_word: bool = True


class SegmentTiming(BaseModel):
    """One spoken repeat instance inside the merged audio timeline."""

    segment_index: int = Field(ge=0)
    item_id: str
    display_text: str
    tts_text: str
    note: str = ""
    speed: SpeedTier
    repeat_index: int = Field(ge=1)
    repeat_total: int = Field(ge=1)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    gap_end_ms: int = Field(ge=0)
    chars: list[CharTiming] = Field(default_factory=list)


class KaraokeTimeline(BaseModel):
    """Global karaoke timeline persisted alongside merged.mp3."""

    version: int = 1
    title: str = ""
    voice: VoiceId = VoiceId.hiu_maan
    speed: SpeedTier = SpeedTier.slow
    repeats: int = Field(default=2, ge=1, le=5)
    total_duration_ms: int = Field(ge=0)
    segments: list[SegmentTiming] = Field(default_factory=list)
