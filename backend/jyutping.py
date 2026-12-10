"""Mixed Simplified/Traditional Cantonese normalization, Jyutping, and text helpers."""

from __future__ import annotations

import difflib
import re
from functools import lru_cache

import opencc
import ToJyutping

from .models import CharAnnotation

# Common Cantonese orthographic characters paired with their spoken HK variant in parens,
# e.g. "噉(咁)，我哋聽日再傾啦！" -> "咁，我哋聽日再傾啦！"
_PREFERRED_VARIANT_MAP: dict[tuple[str, str], str] = {
    ("噉", "咁"): "咁",
    ("唞", "抖"): "唞",
}

_CJK_CHAR_CLASS = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef"
_CJK_CHAR_RE = re.compile(f"[{_CJK_CHAR_CLASS}]")
_SENTENCE_PUNCT = set("。！？!?；;，,、：:()（）[]【】「」『』\"'“”‘’…—-")

# Parenthetical containing CJK characters (orthographic variant or Mandarin gloss)
_CJK_PAREN_RE = re.compile(
    rf"(?P<prev>[{_CJK_CHAR_CLASS}])?"
    rf"[（(](?P<inner>[^()（）]*[{_CJK_CHAR_CLASS}][^()（）]*)[）)]"
)


@lru_cache(maxsize=2)
def _get_opencc(config_name: str) -> opencc.OpenCC:
    return opencc.OpenCC(config_name)


def is_cjk_char(char: str) -> bool:
    """Return True if char is a single CJK ideograph (including CJK Ext-B)."""
    return len(char) == 1 and bool(_CJK_CHAR_RE.match(char))


def is_word_char(char: str) -> bool:
    """Return True if char is a pronounceable CJK ideograph or ASCII alphanumeric."""
    if not char:
        return False
    if is_cjk_char(char):
        return True
    return char.isascii() and char.isalnum()


def to_hk_traditional(text: str) -> str:
    """Convert Simplified/mixed Chinese text to Hong Kong Traditional (OpenCC s2hk)."""
    if not text:
        return ""
    return _get_opencc("s2hk").convert(text)


def to_simplified(text: str) -> str:
    """Convert Hong Kong Traditional Chinese text to Simplified (OpenCC hk2s)."""
    if not text:
        return ""
    return _get_opencc("hk2s").convert(text)


def clean_tts_text(display_text: str) -> str:
    """Clean parenthetical variant annotations for natural Cantonese TTS.

    Examples:
        "噉(咁)，我哋聽日再傾啦！" -> "咁，我哋聽日再傾啦！"
        "佢(他)今日放假。" -> "佢今日放假。"
        "你今日开会要唔要 OT 呀？" -> "你今日开会要唔要 OT 呀？"
    """
    if not display_text:
        return ""

    def _replace_paren(match: re.Match[str]) -> str:
        prev = match.group("prev") or ""
        inner = match.group("inner").strip()
        if prev and (prev, inner) in _PREFERRED_VARIANT_MAP:
            return _PREFERRED_VARIANT_MAP[(prev, inner)]
        # Keep the preceding character and drop the parenthetical gloss/variant
        # so TTS never reads the same syllable twice.
        return prev

    cleaned = _CJK_PAREN_RE.sub(_replace_paren, display_text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def split_slash_examples(raw_text: str) -> list[str]:
    """Split slash-separated Cantonese examples into individual sentences.

    Handles both dual sentences and single-character choice variants:
        "唔好急，慢慢嚟！/咪急，慢慢嚟！" -> ["唔好急，慢慢嚟！", "咪急，慢慢嚟！"]
        "呢/嗰杯凍檸茶幾好飲。" -> ["呢杯凍檸茶幾好飲。", "嗰杯凍檸茶幾好飲。"]
    """
    text = raw_text.strip()
    if not text:
        return []

    parts = [part.strip() for part in re.split(r"[/／]", text) if part.strip()]
    if len(parts) <= 1:
        return parts

    # Prefix single-character choice variant: e.g. "呢/嗰杯凍檸茶幾好飲。"
    if (
        all(len(p) == 1 and is_cjk_char(p) for p in parts[:-1])
        and len(parts[-1]) >= 3
        and is_cjk_char(parts[-1][0])
    ):
        shared_tail = parts[-1][1:]
        return [f"{prefix}{shared_tail}" for prefix in parts[:-1]] + [parts[-1]]

    # Suffix single-character choice variant: e.g. "我食飯/麵" or "我食飯/麵。"
    if (
        len(parts) == 2
        and len(parts[0]) >= 3
        and len(parts[1]) >= 1
        and is_cjk_char(parts[1][0])
        and all(ch in _SENTENCE_PUNCT for ch in parts[1][1:])
        and is_cjk_char(parts[0][-1])
        and parts[0][-1] not in _SENTENCE_PUNCT
    ):
        shared_head = parts[0][:-1]
        trailing_punct = parts[1][1:]
        return [f"{parts[0]}{trailing_punct}", f"{shared_head}{parts[1]}"]

    return parts


def _flatten_jyutping_list(hk_text: str) -> list[tuple[str, str]]:
    """Run ToJyutping on HK Traditional text and guarantee 1 entry per character."""
    raw_pairs = ToJyutping.get_jyutping_list(hk_text)
    flattened: list[tuple[str, str]] = []
    for token, jp in raw_pairs:
        jp_str = jp or ""
        if len(token) == 1:
            flattened.append((token, jp_str))
        else:
            syllables = jp_str.split() if jp_str else []
            for idx, ch in enumerate(token):
                syl = syllables[idx] if idx < len(syllables) else ""
                flattened.append((ch, syl))
    return flattened


def _lookup_char_jyutping(char: str) -> str:
    """Fallback per-character Jyutping lookup via s2hk normalization."""
    hk_char = to_hk_traditional(char)
    pairs = ToJyutping.get_jyutping_list(hk_char)
    if pairs and pairs[0][1]:
        return str(pairs[0][1])
    return ""


def annotate_jyutping(display_text: str) -> list[CharAnnotation]:
    """Produce 1 CharAnnotation per character of display_text.

    Preserves every original character verbatim (including mixed Simplified/Traditional,
    English tokens such as "OT", spaces, and punctuation) while internally normalizing
    via OpenCC s2hk so Jyutping reflects authentic Hong Kong Cantonese readings.
    """
    if not display_text:
        return []

    hk_text = to_hk_traditional(display_text)
    hk_pairs = _flatten_jyutping_list(hk_text)

    if len(hk_pairs) == len(display_text):
        jyutping_per_char = [jp for _, jp in hk_pairs]
    else:
        # Rare OpenCC length-changing phrase conversion: align with SequenceMatcher
        jyutping_per_char = [""] * len(display_text)
        matcher = difflib.SequenceMatcher(a=display_text, b=hk_text, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal" or (i2 - i1) == (j2 - j1):
                for offset in range(i2 - i1):
                    jyutping_per_char[i1 + offset] = hk_pairs[j1 + offset][1]
            else:
                for idx in range(i1, i2):
                    jyutping_per_char[idx] = _lookup_char_jyutping(display_text[idx])

    annotations: list[CharAnnotation] = []
    for char, jp in zip(display_text, jyutping_per_char):
        if char.isspace() or char in _SENTENCE_PUNCT:
            annotations.append(CharAnnotation(char=char, jyutping="", is_word=False))
            continue

        word_flag = is_word_char(char) or bool(jp)
        annotations.append(
            CharAnnotation(
                char=char,
                jyutping=jp if word_flag else "",
                is_word=word_flag,
            )
        )
    return annotations
