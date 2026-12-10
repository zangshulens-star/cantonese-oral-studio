"""Pluggable multimodal vision bridge (OpenAI-compatible / optional local Kimi / offline) and queue-ops parsers."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Sequence
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from .config import (
    DEFAULT_OPENAI_BASE_URL,
    ResolvedLLMProvider,
    Settings,
    get_settings,
    validate_timeout_s,
)
from .jyutping import clean_tts_text, split_slash_examples
from .models import QueueItem

VALID_QUEUE_ACTIONS: tuple[str, ...] = (
    "replace_queue",
    "append_items",
    "update_items",
    "delete_items",
    "reply_only",
)
_VALID_ACTION_SET = set(VALID_QUEUE_ACTIONS)
_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_TERMINAL_ERROR_STATUSES = {"failed", "error", "cancelled", "canceled", "aborted"}

_BEARER_PATTERN = re.compile(r"(Bearer\s+)([^\s\"',;]+)", re.IGNORECASE)
_SK_KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_GOOGLE_KEY_PATTERN = re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b")
_GH_TOKEN_PATTERN = re.compile(r"\bghp_[A-Za-z0-9]{16,}\b")
_QUERY_TOKEN_PATTERN = re.compile(
    r"([?&](?:api_key|apikey|token|access_token|key|secret|auth)=)([^&\s\"'<>]+)",
    re.IGNORECASE,
)
_FENCED_OPS_RE = re.compile(
    r"```[ \t]*cantonese-queue-ops[ \t]*\r?\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_OPS_FENCE_RE = re.compile(
    r"```[ \t]*cantonese-queue-ops\b.*",
    re.IGNORECASE | re.DOTALL,
)
_FENCED_GENERIC_RE = re.compile(
    r"```[ \t]*(?:json)?[ \t]*\r?\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)
_LIST_PREFIX_RE = re.compile(r"^\s*(?:(?:\d{1,3}[.)、．])|[-*•·▪▸])\s+")

_EXIF_ORIENTATION_TAG = 274
_MAX_PASSTHROUGH_IMAGE_BYTES = 600_000
_MAX_STORED_HISTORY_MESSAGES = 20
_MAX_STORED_TURNS = 30

OFFLINE_HINT = "未配置视觉 API，可直接使用手动编辑、示例语料或「粘贴导入」"

_SYSTEM_TUTOR_PROMPT = """\
You are the built-in Cantonese Oral Training Tutor for Cantonese Oral Studio.
Help the user build and refine a structured Cantonese practice queue from photos, pasted text, or natural-language edit requests.

Rules:
1. Photos / screenshots: IGNORE handwritten pencil/pen notes, underlines, doodles, and margin scribbles unless asked. Extract ONLY printed Cantonese example sentences (and optional vocabulary glosses).
2. STRICT ORDERING: ALWAYS output items in the EXACT top-to-bottom, row-by-row, page-by-page order as printed in the images (Image 1 row 1 -> Image 1 last row -> Image 2 row 1 -> ...). NEVER reverse, sort alphabetically, or reorder items.
3. Mixed Simplified / Traditional Chinese: Respect the exact Simplified/Traditional characters the user writes or requests in `display_text`. Do not convert characters unless asked.
4. Slash dual examples: Split `/` dual sentences (e.g. "唔好急，慢慢嚟！/咪急，慢慢嚟！" or "呢/嗰杯凍檸茶幾好飲。") into separate clean queue items.
5. Parenthetical variant hints / glosses: Keep `display_text` readable; when parenthetical hints like "噉(咁)" or "佢(他)" would confuse TTS, provide a cleaned spoken `tts_text` without duplicate syllables.
6. Keep your conversational reply concise and helpful (Chinese or English matching the user).
7. ALWAYS end your reply with ONE fenced `cantonese-queue-ops` JSON block using this exact schema:
```cantonese-queue-ops
{
  "action": "replace_queue" | "append_items" | "update_items" | "delete_items" | "reply_only",
  "items": [
    {
      "id": "optional-existing-id-for-update",
      "display_text": "Cantonese sentence to show in karaoke",
      "tts_text": "optional cleaned spoken override",
      "note": "concise Mandarin meaning or usage note",
      "source_word": "optional headword or topic tag"
    }
  ],
  "delete_ids": ["optional-ids-when-deleting"]
}
```
Use `"action": "reply_only"` with `"items": []` when answering a question without changing the queue.
"""

OFFLINE_EXTRACTION_PROMPT = """\
请帮我从我发送的粤语学习图片/教材截图中，按从上到下、逐行逐页的原始顺序提取全部印刷体粤语例句（忽略手写批注和涂鸦）。
要求：
1. 拆分含斜杠 `/` 的双句（如「唔好急，慢慢嚟！/咪急，慢慢嚟！」或「呢/嗰杯凍檸茶幾好飲。」）为独立条目；
2. 括号内如有异体字或普通话注音（如「噉(咁)」），在 `tts_text` 中给出自然连贯的粤语朗读文本（无须改写则填 `null`）；
3. 为每句附上简明普通话释义 `note`；
4. 仅输出如下 JSON 代码块（可直接粘贴导入 Cantonese Oral Studio）：

```cantonese-queue-ops
{
  "action": "replace_queue",
  "items": [
    {
      "display_text": "粵語例句原文",
      "tts_text": null,
      "note": "简明普通话释义",
      "source_word": "关键词（选填）"
    }
  ]
}
```"""


class VisionBridgeError(RuntimeError):
    """Error raised when communicating with or validating a vision provider."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[int] = None,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class QueueOperation(BaseModel):
    """Structured queue mutation parsed from an assistant reply."""

    action: Literal[
        "replace_queue",
        "append_items",
        "update_items",
        "delete_items",
        "reply_only",
    ] = "reply_only"
    items: list[dict[str, Any]] = Field(default_factory=list)
    delete_ids: list[str] = Field(default_factory=list)


class VisionChatResult(BaseModel):
    """Result of one multimodal or text chat turn."""

    session_id: str
    prompt_id: str
    reply_text: str
    clean_reply_text: str
    operation: QueueOperation


class VisionSubmittedTurn(BaseModel):
    """Immediate handle returned once a prompt is submitted."""

    session_id: str
    prompt_id: str
    submitted_at: str


class VisionTurnPollResult(BaseModel):
    """Single-shot poll snapshot for a queued, running, completed, or failed turn."""

    state: Literal["queued", "running", "completed", "failed", "not_found"]
    session_id: str
    prompt_id: str
    tool_calls_count: int = 0
    has_reasoning: bool = False
    assistant_preview: str = ""
    duration_ms: Optional[int] = None
    error: Optional[str] = None
    result: Optional[VisionChatResult] = None


def prepare_image_for_vision(
    image_bytes: bytes,
    filename: str,
    media_type: str,
    max_edge: int = 1600,
    jpeg_quality: int = 88,
) -> tuple[bytes, str, str]:
    """Normalize phone EXIF rotation and downscale oversized images for fast multimodal OCR.

    Returns original `(image_bytes, filename, media_type)` untouched when already
    within `max_edge` and `<= 600_000` bytes without EXIF transposition, or when
    the bytes cannot be decoded by Pillow (e.g., synthetic test fixtures).
    """
    if not image_bytes:
        return image_bytes, filename, media_type

    try:
        with Image.open(io.BytesIO(image_bytes)) as opened:
            exif = opened.getexif()
            orientation = exif.get(_EXIF_ORIENTATION_TAG) if exif else None
            needs_exif_transpose = orientation in {2, 3, 4, 5, 6, 7, 8}

            img = ImageOps.exif_transpose(opened)
            try:
                width, height = img.size
                needs_resize = max(width, height) > max_edge
                is_large_file = len(image_bytes) > _MAX_PASSTHROUGH_IMAGE_BYTES

                if not needs_resize and not is_large_file and not needs_exif_transpose:
                    return image_bytes, filename, media_type

                if needs_resize:
                    scale = max_edge / float(max(width, height))
                    new_w = max(1, min(max_edge, round(width * scale)))
                    new_h = max(1, min(max_edge, round(height * scale)))
                    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    if img is not opened:
                        img.close()
                    img = resized

                if img.mode == "P":
                    if "transparency" in img.info:
                        converted = img.convert("RGBA")
                    else:
                        converted = img.convert("RGB")
                    if img is not opened:
                        img.close()
                    img = converted

                if img.mode in ("RGBA", "LA"):
                    rgba = img.convert("RGBA") if img.mode == "LA" else img
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.getchannel("A"))
                    if rgba is not img:
                        rgba.close()
                    if img is not opened:
                        img.close()
                    img = bg
                elif img.mode != "RGB":
                    converted = img.convert("RGB")
                    if img is not opened:
                        img.close()
                    img = converted

                out_buf = io.BytesIO()
                img.save(out_buf, format="JPEG", quality=jpeg_quality, optimize=True)
                out_bytes = out_buf.getvalue()
            finally:
                if img is not opened:
                    img.close()

        raw_name = (filename or "image.jpg").strip() or "image.jpg"
        stem = Path(raw_name).stem or "image"
        return out_bytes, f"{stem}.jpg", "image/jpeg"
    except Exception:
        return image_bytes, filename, media_type


def sanitize_origin(url: Optional[str]) -> Optional[str]:
    """Return ONLY scheme://host[:port] for a valid http(s) URL, stripping userinfo, path, query, fragment."""
    if not isinstance(url, str):
        return None
    if any(ord(ch) < 32 or ch in "\r\n\t" for ch in url):
        return None
    raw = url.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return None
    try:
        parsed = urlsplit(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return None
        host = (parsed.hostname or "").lower()
        if not host:
            return None
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    formatted_host = f"[{host}]" if ":" in host else host
    if port is not None:
        return f"{scheme}://{formatted_host}:{port}"
    return f"{scheme}://{formatted_host}"


def redact_secret(text: str, secret: Optional[str]) -> str:
    """Scrub exact secret tokens, Bearer payloads, API keys, and query tokens from any string."""
    if not text:
        return ""
    scrubbed = str(text)
    if secret:
        raw_tok = str(secret)
        stripped_tok = raw_tok.strip()
        for candidate in (raw_tok, stripped_tok):
            if candidate:
                scrubbed = scrubbed.replace(candidate, "[REDACTED]")
    scrubbed = _BEARER_PATTERN.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _SK_KEY_PATTERN.sub("[REDACTED]", scrubbed)
    scrubbed = _GOOGLE_KEY_PATTERN.sub("[REDACTED]", scrubbed)
    scrubbed = _GH_TOKEN_PATTERN.sub("[REDACTED]", scrubbed)
    scrubbed = _QUERY_TOKEN_PATTERN.sub(r"\1[REDACTED]", scrubbed)
    return scrubbed


def assert_loopback_origin(base_url: str) -> str:
    """Validate and normalize a bare loopback HTTP origin without echoing sensitive URL parts.

    Only permits:
        - http://127.0.0.1:<port>
        - http://localhost:<port>
        - http://[::1]:<port>
    """
    if not isinstance(base_url, str):
        raise VisionBridgeError("Loopback base_url must be a string.")
    if any(ord(ch) < 32 or ch in "\r\n\t" for ch in base_url):
        raise VisionBridgeError("Loopback base_url contains invalid control characters.")
    raw = base_url.strip()
    if not raw:
        raise VisionBridgeError("Loopback base_url must not be empty.")
    if any(ch.isspace() for ch in raw):
        raise VisionBridgeError("Loopback base_url contains invalid whitespace.")
    if "?" in raw or "#" in raw:
        raise VisionBridgeError("Loopback base_url must not contain query or fragment components.")

    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise VisionBridgeError("Invalid Kimi loopback URL.") from exc
    if parsed.scheme.lower() != "http":
        raise VisionBridgeError("Loopback base_url must use a bare http:// origin.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise VisionBridgeError("Loopback base_url must not contain userinfo.")
    if parsed.path != "":
        raise VisionBridgeError("Loopback base_url must be a bare origin without a path.")
    if parsed.query != "" or parsed.fragment != "":
        raise VisionBridgeError("Loopback base_url must not contain query or fragment.")

    if host not in _ALLOWED_LOOPBACK_HOSTS:
        raise VisionBridgeError(
            "Refusing non-loopback host; only 127.0.0.1, localhost, and ::1 are allowed."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise VisionBridgeError("Loopback base_url has an invalid port.") from exc
    if port is None or not (1 <= port <= 65535):
        raise VisionBridgeError("Loopback base_url must specify an explicit valid port (1..65535).")

    if host == "::1":
        return f"http://[::1]:{port}"
    return f"http://{host}:{port}"


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
        return host in _ALLOWED_LOOPBACK_HOSTS
    except Exception:
        return False


def _normalize_path_for_compare(path_str: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path_str)))


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".{target_path.name}.{uuid4().hex}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        tmp_path.write_text(encoded, encoding="utf-8")
        os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _normalize_item_dict(
    raw_item: Any,
    *,
    allow_partial_update: bool = False,
) -> Optional[dict[str, Any]]:
    """Normalize one queue item dict or string into canonical QueueItem-compatible keys."""
    if isinstance(raw_item, str):
        text = raw_item.strip()
        if not text:
            return None
        cleaned = clean_tts_text(text)
        return {
            "display_text": text,
            "tts_text": cleaned if cleaned and cleaned != text else None,
            "note": "",
            "source_word": "",
        }

    if not isinstance(raw_item, dict):
        return None

    item_id = raw_item.get("id")
    item_id_str = str(item_id).strip() if item_id is not None else ""

    raw_display = raw_item.get("display_text")
    if raw_display is None:
        raw_display = raw_item.get("text") or raw_item.get("sentence")
    display_text = str(raw_display).strip() if raw_display is not None else ""

    if not display_text:
        if not (allow_partial_update and item_id_str):
            return None

    result: dict[str, Any] = {}
    if item_id_str:
        result["id"] = item_id_str
    if display_text:
        result["display_text"] = display_text

    if "tts_text" in raw_item and raw_item["tts_text"] is not None:
        tts_val = str(raw_item["tts_text"]).strip()
        result["tts_text"] = tts_val or None
    elif display_text and not allow_partial_update:
        cleaned = clean_tts_text(display_text)
        result["tts_text"] = cleaned if cleaned and cleaned != display_text else None

    if "note" in raw_item and raw_item["note"] is not None:
        result["note"] = str(raw_item["note"]).strip()
    elif not allow_partial_update:
        result["note"] = ""

    if "source_word" in raw_item and raw_item["source_word"] is not None:
        result["source_word"] = str(raw_item["source_word"]).strip()
    elif not allow_partial_update:
        result["source_word"] = ""

    return result


def _coerce_parsed_json_to_operation(
    parsed: Any,
    *,
    strict_inline: bool = False,
) -> Optional[QueueOperation]:
    """Convert a parsed JSON object or list into a QueueOperation if valid."""
    if isinstance(parsed, list):
        if strict_inline:
            if not parsed or not all(isinstance(entry, dict) for entry in parsed):
                return None
            if not any(
                any(
                    entry.get(key) is not None and str(entry.get(key)).strip()
                    for key in ("display_text", "text", "sentence")
                )
                for entry in parsed
            ):
                return None
        items = [
            norm
            for entry in parsed
            if (norm := _normalize_item_dict(entry, allow_partial_update=False)) is not None
        ]
        if not items and (parsed or strict_inline):
            return None
        return QueueOperation(action="replace_queue", items=items, delete_ids=[])

    if not isinstance(parsed, dict):
        return None

    raw_action = parsed.get("action")
    if "action" in parsed and raw_action is not None:
        if not isinstance(raw_action, str) or raw_action.strip() not in _VALID_ACTION_SET:
            return None
        has_action = True
        action = raw_action.strip()
    else:
        has_action = False
        action = ""

    if strict_inline and not has_action:
        return None

    has_items = isinstance(parsed.get("items"), list)
    has_delete_ids = isinstance(parsed.get("delete_ids"), list)
    if not (has_action or has_items or has_delete_ids):
        return None

    if not has_action:
        if has_delete_ids and not has_items:
            action = "delete_items"
        else:
            action = "replace_queue"

    allow_partial = action == "update_items"
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    norm_items = [
        norm
        for entry in raw_items
        if (norm := _normalize_item_dict(entry, allow_partial_update=allow_partial)) is not None
    ]
    raw_delete = parsed.get("delete_ids") if isinstance(parsed.get("delete_ids"), list) else []
    delete_ids = [str(val).strip() for val in raw_delete if str(val).strip()]

    return QueueOperation(
        action=action,  # type: ignore[arg-type]
        items=norm_items,
        delete_ids=delete_ids,
    )


def _try_parse_json_str(snippet: str) -> Optional[Any]:
    candidate = snippet.strip()
    if not candidate:
        return None
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return None


def _scan_inline_json_operation(text: str) -> Optional[QueueOperation]:
    """Scan text for a bare inline JSON object/array representing a queue operation."""
    decoder = json.JSONDecoder()
    candidates: list[QueueOperation] = []
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if ch in "{[":
            try:
                obj, end_idx = decoder.raw_decode(text, idx)
            except json.JSONDecodeError:
                idx += 1
                continue
            op = _coerce_parsed_json_to_operation(obj, strict_inline=True)
            if op is not None:
                candidates.append(op)
            idx = max(idx + 1, end_idx)
        else:
            idx += 1
    return candidates[-1] if candidates else None


def _extract_queue_op_or_none(reply_text: str) -> Optional[QueueOperation]:
    """Return a parsed QueueOperation if reply_text contains one, else None."""
    if not reply_text or not reply_text.strip():
        return None

    ops_matches = list(_FENCED_OPS_RE.finditer(reply_text))
    for match in reversed(ops_matches):
        parsed = _try_parse_json_str(match.group(1))
        if parsed is not None:
            op = _coerce_parsed_json_to_operation(parsed, strict_inline=False)
            if op is not None:
                return op

    generic_matches = list(_FENCED_GENERIC_RE.finditer(reply_text))
    for match in reversed(generic_matches):
        parsed = _try_parse_json_str(match.group(1))
        if parsed is not None:
            op = _coerce_parsed_json_to_operation(parsed, strict_inline=False)
            if op is not None:
                return op

    return _scan_inline_json_operation(reply_text)


def parse_queue_ops_from_reply(reply_text: str) -> QueueOperation:
    """Parse a structured QueueOperation from an assistant reply."""
    op = _extract_queue_op_or_none(reply_text)
    if op is not None:
        return op
    return QueueOperation(action="reply_only", items=[], delete_ids=[])


def strip_queue_ops_block(reply_text: str) -> str:
    """Remove fenced cantonese-queue-ops (or queue-ops JSON) blocks for clean UI display."""
    if not reply_text:
        return ""
    cleaned = _FENCED_OPS_RE.sub("", reply_text)
    if cleaned == reply_text:

        def _drop_if_queue_json(match: re.Match[str]) -> str:
            parsed = _try_parse_json_str(match.group(1))
            if parsed is not None and _coerce_parsed_json_to_operation(parsed) is not None:
                return ""
            return match.group(0)

        cleaned = _FENCED_GENERIC_RE.sub(_drop_if_queue_json, cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def parse_manual_import(raw_text: str, split_slashes: bool = True) -> list[dict[str, Any]]:
    """Parse pasted text into normalized queue-item dicts offline."""
    if not raw_text or not raw_text.strip():
        return []

    stripped = raw_text.strip()
    if stripped in ("[]", "{}"):
        return []

    explicit_op = _extract_queue_op_or_none(raw_text)
    if explicit_op is not None:
        return list(explicit_op.items)

    top_parsed = _try_parse_json_str(stripped)
    if top_parsed is not None:
        top_op = _coerce_parsed_json_to_operation(top_parsed, strict_inline=False)
        if top_op is not None:
            return list(top_op.items)

    if _FENCED_OPS_RE.search(raw_text):
        return []

    items: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("```"):
            continue
        line = _LIST_PREFIX_RE.sub("", line).strip()
        if not line:
            continue

        note = ""
        if "\t" in line:
            sent_part, note_part = line.split("\t", 1)
            line = sent_part.strip()
            note = note_part.strip()
        elif "|" in line:
            sent_part, note_part = line.split("|", 1)
            line = sent_part.strip()
            note = note_part.strip()

        if not line:
            continue

        sentences = split_slash_examples(line) if split_slashes else [line]
        for sentence in sentences:
            sent = sentence.strip()
            if not sent:
                continue
            cleaned = clean_tts_text(sent)
            items.append(
                {
                    "display_text": sent,
                    "tts_text": cleaned if cleaned and cleaned != sent else None,
                    "note": note,
                    "source_word": "",
                }
            )
    return items


def _format_queue_snapshot(current_queue: Sequence[QueueItem]) -> str:
    if not current_queue:
        return "(current queue is empty)"
    compact = [
        {
            "id": item.id,
            "display_text": item.display_text,
            "tts_text": item.tts_text,
            "note": item.note,
            "source_word": item.source_word,
            "selected": item.selected,
        }
        for item in current_queue
    ]
    return json.dumps(compact, ensure_ascii=False)


def _build_user_turn_text(
    user_text: str,
    current_queue: Sequence[QueueItem],
    image_names: Sequence[str] = (),
    *,
    include_system_prompt: bool = False,
) -> str:
    queue_json = _format_queue_snapshot(current_queue)
    cleaned_user = (
        (user_text or "").strip()
        or "Please inspect the attached image(s) and extract Cantonese practice sentences."
    )
    manifest_block = ""
    if image_names:
        manifest_entries = ", ".join(
            f"[Image {idx}: {name}]" for idx, name in enumerate(image_names, start=1)
        )
        manifest_block = f"Uploaded Images in Exact Page Order: {manifest_entries}\n\n"
    prefix = f"{_SYSTEM_TUTOR_PROMPT}\n" if include_system_prompt else ""
    return (
        f"{prefix}"
        f"Current Queue Snapshot:\n{queue_json}\n\n"
        f"{manifest_block}"
        f"User Message:\n{cleaned_user}"
    )


def _extract_openai_reply_text(payload: Any) -> str:
    """Extract assistant reply text from a standard OpenAI-compatible chat/completions payload."""
    if not isinstance(payload, dict):
        raise VisionBridgeError("Vision API response must be a JSON object.")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise VisionBridgeError("Vision API response contained no choices.")
    first = choices[0]
    if not isinstance(first, dict):
        raise VisionBridgeError("Vision API choice entry is malformed.")
    message = first.get("message")
    if not isinstance(message, dict):
        raise VisionBridgeError("Vision API choice missing 'message' object.")
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str) and block:
                parts.append(block)
            elif isinstance(block, dict):
                b_type = str(block.get("type") or "").lower()
                if b_type in {"reasoning", "thinking", "thought"}:
                    continue
                text_val = block.get("text")
                if isinstance(text_val, str) and text_val:
                    parts.append(text_val)
        return "\n".join(parts).strip()
    return ""


# -- Optional local Kimi loopback wire helpers ---------------------------------


def _extract_text_from_content_node(node: Any) -> list[str]:
    if node is None:
        return []
    if isinstance(node, str):
        return [node] if node else []
    if isinstance(node, list):
        parts: list[str] = []
        for entry in node:
            parts.extend(_extract_text_from_content_node(entry))
        return parts
    if isinstance(node, dict):
        block_type = str(node.get("type") or node.get("kind") or "").lower()
        if block_type in {"thinking", "thought", "reasoning", "tool_call", "tool_result", "image"}:
            return []
        if block_type == "text":
            text_val = node.get("text")
            if text_val is None:
                text_val = node.get("content")
            if isinstance(text_val, str) and text_val:
                return [text_val]
            return []
        parts = []
        for key in ("items", "content", "parts"):
            if key in node and node[key] is not None:
                parts.extend(_extract_text_from_content_node(node[key]))
        if not parts and isinstance(node.get("text"), str) and node["text"]:
            parts.append(node["text"])
        return parts
    return []


def _find_user_message_index_in_items(turn: dict[str, Any], prompt_id: str) -> Optional[int]:
    items = turn.get("items")
    if not isinstance(items, list):
        return None
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").lower() != "user_message":
            continue
        prompt_ids = item.get("prompt_ids")
        if isinstance(prompt_ids, list) and prompt_id in prompt_ids:
            return idx
        if item.get("prompt_id") == prompt_id:
            return idx
    return None


def _extract_assistant_text_from_turn(
    turn: dict[str, Any],
    prompt_id: Optional[str] = None,
) -> str:
    items = turn.get("items")
    if isinstance(items, list) and items:
        start_idx = _find_user_message_index_in_items(turn, prompt_id) if prompt_id else None
        scan_slice = items[start_idx + 1 :] if start_idx is not None else items
        item_parts: list[str] = []
        for item in scan_slice:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").lower()
            if start_idx is not None and item_type == "user_message":
                break
            if item_type != "assistant_message":
                continue
            item_parts.extend(_extract_text_from_content_node(item))
        if item_parts:
            return "\n\n".join(part for part in item_parts if part).strip()

    parts = _extract_text_from_content_node(turn.get("assistant_message"))
    if not parts and isinstance(turn.get("assistant_messages"), list):
        parts = _extract_text_from_content_node(turn["assistant_messages"])
    return "\n".join(part for part in parts if part).strip()


def _turn_matches_prompt_id(turn: dict[str, Any], prompt_id: str) -> bool:
    if _find_user_message_index_in_items(turn, prompt_id) is not None:
        return True
    user_msg = turn.get("user_message")
    if isinstance(user_msg, dict):
        prompt_ids = user_msg.get("prompt_ids")
        if isinstance(prompt_ids, list) and prompt_id in prompt_ids:
            return True
        if user_msg.get("prompt_id") == prompt_id:
            return True
    return turn.get("prompt_id") == prompt_id


def _prompt_bucket_state(
    prompts_data: Any,
    prompt_id: str,
) -> Literal["active", "queued", "none"]:
    if not isinstance(prompts_data, dict):
        return "none"

    def _entry_matches(entry: Any) -> bool:
        if isinstance(entry, str):
            return entry == prompt_id
        if isinstance(entry, dict):
            return entry.get("prompt_id") == prompt_id or entry.get("id") == prompt_id
        return False

    active = prompts_data.get("active")
    if isinstance(active, list):
        if any(_entry_matches(item) for item in active):
            return "active"
    elif _entry_matches(active):
        return "active"

    queued = prompts_data.get("queued")
    if isinstance(queued, list):
        if any(_entry_matches(item) for item in queued):
            return "queued"
    elif _entry_matches(queued):
        return "queued"
    return "none"


def _extract_prompt_id_from_turn(turn: dict[str, Any]) -> Optional[str]:
    items = turn.get("items")
    if isinstance(items, list):
        for item in reversed(items):
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "").lower() != "user_message":
                continue
            prompt_ids = item.get("prompt_ids")
            if isinstance(prompt_ids, list):
                for pid in reversed(prompt_ids):
                    if isinstance(pid, str) and pid.strip():
                        return pid.strip()
            raw_pid = item.get("prompt_id")
            if isinstance(raw_pid, str) and raw_pid.strip():
                return raw_pid.strip()

    user_msg = turn.get("user_message")
    if isinstance(user_msg, dict):
        prompt_ids = user_msg.get("prompt_ids")
        if isinstance(prompt_ids, list):
            for pid in reversed(prompt_ids):
                if isinstance(pid, str) and pid.strip():
                    return pid.strip()
        raw_pid = user_msg.get("prompt_id")
        if isinstance(raw_pid, str) and raw_pid.strip():
            return raw_pid.strip()

    raw_top = turn.get("prompt_id")
    if isinstance(raw_top, str) and raw_top.strip():
        return raw_top.strip()
    return None


def _inspect_turn_progress(
    turn: dict[str, Any],
    prompt_id: Optional[str] = None,
    *,
    secret: Optional[str] = None,
) -> tuple[int, bool, str]:
    tool_calls_count = 0
    has_reasoning = False
    items = turn.get("items")
    if isinstance(items, list) and items:
        start_idx = _find_user_message_index_in_items(turn, prompt_id) if prompt_id else None
        scan_slice = items[start_idx + 1 :] if start_idx is not None else items
        for item in scan_slice:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").lower()
            if start_idx is not None and item_type == "user_message":
                break
            if item_type == "tool_call":
                tool_calls_count += 1
            elif item_type in {"reasoning", "thinking", "thought"}:
                has_reasoning = True

    raw_text = _extract_assistant_text_from_turn(turn, prompt_id=prompt_id)
    preview_text = strip_queue_ops_block(raw_text)
    preview_text = _UNCLOSED_OPS_FENCE_RE.sub("", preview_text).strip()
    preview_text = re.sub(r"\s+", " ", preview_text).strip()
    preview_text = redact_secret(preview_text, secret)
    if len(preview_text) > 160:
        preview_text = preview_text[:159].rstrip() + "…"
    return tool_calls_count, has_reasoning, preview_text


def _extract_turns_list(turns_data: Any) -> list[dict[str, Any]]:
    if isinstance(turns_data, list):
        return [t for t in turns_data if isinstance(t, dict)]
    if isinstance(turns_data, dict):
        for key in ("turns", "items"):
            val = turns_data.get(key)
            if isinstance(val, list):
                return [t for t in val if isinstance(t, dict)]
    return []


def _build_chat_result(session_id: str, prompt_id: str, reply_text: str) -> VisionChatResult:
    operation = parse_queue_ops_from_reply(reply_text)
    clean_reply = strip_queue_ops_block(reply_text)
    return VisionChatResult(
        session_id=session_id,
        prompt_id=prompt_id,
        reply_text=reply_text,
        clean_reply_text=clean_reply,
        operation=operation,
    )


class VisionBridge:
    """Unified pluggable multimodal vision client supporting OpenAI-compatible APIs,
    optional local Kimi loopback, and zero-key offline mode.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        provider: Optional[ResolvedLLMProvider] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        kimi_base_url: Optional[str] = None,
        kimi_token_file: Optional[Path] = None,
        data_dir: Optional[Path] = None,
        project_root: Optional[Path] = None,
        timeout_s: Optional[float] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        cfg = settings or get_settings()
        self.provider: ResolvedLLMProvider = provider or cfg.resolved_llm_provider
        self.data_dir: Path = Path(data_dir) if data_dir is not None else cfg.data_dir
        self.project_root: Path = (
            Path(project_root) if project_root is not None else cfg.project_root
        )
        self.timeout_s: float = validate_timeout_s(
            timeout_s if timeout_s is not None else cfg.llm_timeout_s,
            name="timeout_s",
        )
        self._transport = transport

        # OpenAI-compatible settings
        raw_base = cfg.llm_base_url if base_url is None else base_url
        self.llm_base_url: str = (raw_base or "").strip().rstrip("/")
        if self.provider == "openai_compatible" and not self.llm_base_url:
            self.llm_base_url = DEFAULT_OPENAI_BASE_URL
        self._api_key: str = (cfg.llm_api_key if api_key is None else api_key).strip()
        self.model: str = (cfg.llm_model if model is None else model).strip() or "gpt-4o-mini"

        # Optional local Kimi loopback settings (strictly env-driven, zero hardcoded defaults)
        raw_kimi_base = cfg.kimi_base_url if kimi_base_url is None else kimi_base_url
        self._raw_kimi_base_url: str = (raw_kimi_base or "").strip().rstrip("/")
        self.kimi_base_url: Optional[str] = None
        self._kimi_config_error: Optional[str] = None
        if self.provider == "kimi_local":
            if self._raw_kimi_base_url:
                try:
                    self.kimi_base_url = assert_loopback_origin(self._raw_kimi_base_url)
                except VisionBridgeError as exc:
                    self._kimi_config_error = str(exc)
            else:
                self._kimi_config_error = (
                    "KIMI_BASE_URL must be explicitly set when LLM_PROVIDER=kimi_local."
                )
        self.kimi_token_file: Optional[Path] = (
            Path(kimi_token_file) if kimi_token_file is not None else cfg.kimi_token_file
        )
        self._kimi_token: Optional[str] = None

        # Background async tasks & state for OpenAI-compatible turns
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._state_lock = asyncio.Lock()

    def __repr__(self) -> str:
        return (
            f"VisionBridge(provider={self.provider!r}, model={self.model!r}, "
            f"data_dir={str(self.data_dir)!r})"
        )

    @property
    def base_url(self) -> str:
        if self.provider == "openai_compatible":
            return sanitize_origin(self.llm_base_url) or ""
        if self.provider == "kimi_local":
            return sanitize_origin(self.kimi_base_url) or ""
        return ""

    @property
    def session_file(self) -> Path:
        if self.provider == "kimi_local":
            return self.data_dir / "kimi_session.json"
        return self.data_dir / "vision_session.json"

    def _active_secret(self) -> Optional[str]:
        if self.provider == "openai_compatible":
            return self._api_key or None
        if self.provider == "kimi_local":
            return self._kimi_token
        return None

    def scrub_error(self, exc: BaseException | str) -> str:
        return redact_secret(str(exc), self._active_secret())

    # -- Provider Probe & Session Summary --------------------------------------

    async def probe(self) -> dict[str, Any]:
        """Non-destructive readiness probe for the active vision provider."""
        if self.provider == "offline":
            return {
                "provider": "offline",
                "status": "offline",
                "configured": False,
                "reachable": False,
                "model": None,
                "base_url": None,
                "hint": OFFLINE_HINT,
                "error": None,
            }

        if self.provider == "openai_compatible":
            sanitized_origin = sanitize_origin(self.llm_base_url)
            if not self.llm_base_url or sanitized_origin is None:
                return {
                    "provider": "openai_compatible",
                    "status": "misconfigured",
                    "configured": False,
                    "reachable": False,
                    "model": self.model,
                    "base_url": None,
                    "hint": "请在 .env 中配置有效的 LLM_BASE_URL 与 LLM_API_KEY",
                    "error": "LLM_BASE_URL is missing or invalid.",
                }
            is_local = _is_loopback_url(self.llm_base_url)
            if not self._api_key and not is_local:
                return {
                    "provider": "openai_compatible",
                    "status": "misconfigured",
                    "configured": False,
                    "reachable": False,
                    "model": self.model,
                    "base_url": sanitized_origin,
                    "hint": "请在 .env 中填入 LLM_API_KEY（本地 Ollama 可免填）",
                    "error": "LLM_API_KEY is required for non-loopback endpoints.",
                }
            return {
                "provider": "openai_compatible",
                "status": "configured",
                "configured": True,
                "reachable": False,
                "model": self.model,
                "base_url": sanitized_origin,
                "hint": f"OpenAI 兼容 API · 已配置 ({self.model})",
                "error": None,
            }

        # kimi_local
        if self._kimi_config_error:
            return {
                "provider": "kimi_local",
                "status": "misconfigured",
                "configured": False,
                "reachable": False,
                "model": None,
                "base_url": None,
                "hint": "请在 .env 中显式配置本地回环 KIMI_BASE_URL 与 KIMI_TOKEN_FILE",
                "error": self._kimi_config_error,
            }
        safe_kimi_origin = sanitize_origin(self.kimi_base_url)
        try:
            self._load_kimi_token()
            async with self._build_kimi_client(timeout_s=min(self.timeout_s, 10.0)) as client:
                await self._kimi_request_json(
                    client,
                    "GET",
                    "/api/v1/sessions",
                    params={"page_size": 1},
                )
            return {
                "provider": "kimi_local",
                "status": "connected",
                "configured": True,
                "reachable": True,
                "model": "kimi-local",
                "base_url": safe_kimi_origin,
                "hint": f"本地 Kimi Loopback 已连接 ({safe_kimi_origin})",
                "error": None,
            }
        except Exception as exc:
            return {
                "provider": "kimi_local",
                "status": "unreachable",
                "configured": False,
                "reachable": False,
                "model": None,
                "base_url": safe_kimi_origin,
                "hint": "本地 Kimi 服务未响应，可改用 OpenAI 兼容 API 或「粘贴导入」",
                "error": redact_secret(str(exc), self._kimi_token),
            }

    def get_session_summary(self) -> dict[str, Any]:
        """Return a non-sensitive summary of the active conversation session."""
        if self.provider == "offline":
            return {
                "provider": "offline",
                "bound": False,
                "session_id": None,
                "base_url": "",
                "model": None,
                "created_at": None,
            }
        if self.provider == "openai_compatible":
            safe_origin = sanitize_origin(self.llm_base_url) or ""
            state = self._read_openai_session()
            if state and state.get("session_id"):
                return {
                    "provider": "openai_compatible",
                    "bound": True,
                    "session_id": str(state["session_id"]),
                    "base_url": safe_origin,
                    "model": self.model,
                    "created_at": str(state.get("created_at") or ""),
                }
            return {
                "provider": "openai_compatible",
                "bound": False,
                "session_id": None,
                "base_url": safe_origin,
                "model": self.model,
                "created_at": None,
            }

        safe_kimi = sanitize_origin(self.kimi_base_url) or ""
        binding = self._read_kimi_binding()
        if binding is not None:
            return {
                "provider": "kimi_local",
                "bound": True,
                "session_id": str(binding["session_id"]),
                "base_url": sanitize_origin(str(binding.get("base_url") or "")) or safe_kimi,
                "model": "kimi-local",
                "created_at": str(binding.get("created_at") or ""),
            }
        return {
            "provider": "kimi_local",
            "bound": False,
            "session_id": None,
            "base_url": safe_kimi,
            "model": None,
            "created_at": None,
        }

    # -- OpenAI-Compatible Provider --------------------------------------------

    def _read_openai_session(self) -> Optional[dict[str, Any]]:
        if not self.session_file.is_file():
            return None
        try:
            raw = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or not raw.get("session_id"):
            return None
        return raw

    def _ensure_openai_session_state(self, *, fresh: bool = False) -> dict[str, Any]:
        if not fresh:
            existing = self._read_openai_session()
            if existing is not None:
                return existing
        state: dict[str, Any] = {
            "session_id": f"sess_{uuid4().hex[:12]}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "messages": [],
            "turns": [],
        }
        _atomic_write_json(self.session_file, state)
        return state

    def _build_openai_client(self) -> httpx.AsyncClient:
        # Respect trust_env=False only for loopback (e.g. Ollama) so proxy doesn't break localhost.
        is_local = _is_loopback_url(self.llm_base_url)
        return httpx.AsyncClient(
            timeout=self.timeout_s,
            trust_env=not is_local,
            transport=self._transport,
        )

    async def _run_openai_turn_task(
        self,
        *,
        session_id: str,
        prompt_id: str,
        history_messages: list[dict[str, Any]],
        user_turn_text: str,
        user_content: Any,
        started_monotonic: float,
    ) -> None:
        endpoint = f"{self.llm_base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        messages_payload: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_TUTOR_PROMPT},
            *history_messages,
            {"role": "user", "content": user_content},
        ]
        request_body: dict[str, Any] = {
            "model": self.model,
            "messages": messages_payload,
            "temperature": 0.2,
        }

        try:
            async with self._build_openai_client() as client:
                response = await client.post(
                    endpoint,
                    headers=headers,
                    json=request_body,
                )
            if response.status_code >= 400:
                err_snippet = redact_secret(response.text, self._api_key)[:300]
                raise VisionBridgeError(
                    f"Vision API returned HTTP {response.status_code}: {err_snippet}",
                    status_code=response.status_code,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                snippet = redact_secret(response.text, self._api_key)[:240]
                raise VisionBridgeError(
                    f"Vision API returned non-JSON response: {snippet}",
                    status_code=response.status_code,
                ) from exc

            reply_text = _extract_openai_reply_text(payload)
            if not reply_text:
                raise VisionBridgeError("Vision API returned an empty assistant message.")
            reply_text = redact_secret(reply_text, self._api_key)

            chat_result = _build_chat_result(session_id, prompt_id, reply_text)
            duration_ms = max(1, int((time.monotonic() - started_monotonic) * 1000))

            async with self._state_lock:
                state = self._read_openai_session() or {
                    "session_id": session_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "messages": [],
                    "turns": [],
                }
                # Only append to conversation history if session was not reset mid-flight
                if state.get("session_id") == session_id:
                    msgs = list(state.get("messages") or [])
                    msgs.append({"role": "user", "content": user_turn_text})
                    msgs.append({"role": "assistant", "content": reply_text})
                    state["messages"] = msgs[-_MAX_STORED_HISTORY_MESSAGES:]

                turns = [
                    t
                    for t in (state.get("turns") or [])
                    if isinstance(t, dict) and t.get("prompt_id") != prompt_id
                ]
                turns.append(
                    {
                        "prompt_id": prompt_id,
                        "session_id": session_id,
                        "state": "completed",
                        "duration_ms": duration_ms,
                        "error": None,
                        "result": chat_result.model_dump(mode="json"),
                    }
                )
                state["turns"] = turns[-_MAX_STORED_TURNS:]
                _atomic_write_json(self.session_file, state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            safe_err = redact_secret(str(exc), self._api_key)
            duration_ms = max(1, int((time.monotonic() - started_monotonic) * 1000))
            async with self._state_lock:
                state = self._read_openai_session() or {
                    "session_id": session_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "messages": [],
                    "turns": [],
                }
                turns = [
                    t
                    for t in (state.get("turns") or [])
                    if isinstance(t, dict) and t.get("prompt_id") != prompt_id
                ]
                turns.append(
                    {
                        "prompt_id": prompt_id,
                        "session_id": session_id,
                        "state": "failed",
                        "duration_ms": duration_ms,
                        "error": safe_err,
                        "result": None,
                    }
                )
                state["turns"] = turns[-_MAX_STORED_TURNS:]
                _atomic_write_json(self.session_file, state)
        finally:
            self._tasks.pop(prompt_id, None)

    async def _submit_openai_turn(
        self,
        user_text: str,
        images: Sequence[tuple[bytes, str, str]],
        current_queue: Sequence[QueueItem],
        fresh_session: bool,
    ) -> VisionSubmittedTurn:
        if not self.llm_base_url:
            raise VisionBridgeError("LLM_BASE_URL is not configured.")
        if not self._api_key and not _is_loopback_url(self.llm_base_url):
            raise VisionBridgeError("LLM_API_KEY is required for non-loopback endpoints.")

        async with self._state_lock:
            state = self._ensure_openai_session_state(fresh=fresh_session)
            session_id = str(state["session_id"])
            history_messages = list(state.get("messages") or [])

            image_parts: list[dict[str, Any]] = []
            image_names: list[str] = []
            for idx, (image_bytes, filename, media_type) in enumerate(images, start=1):
                prep_bytes, prep_filename, prep_media = prepare_image_for_vision(
                    image_bytes,
                    filename,
                    media_type,
                )
                image_names.append(prep_filename or f"image_{idx}.jpg")
                b64 = base64.b64encode(prep_bytes).decode("ascii")
                image_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{prep_media};base64,{b64}"},
                    }
                )

            user_turn_text = _build_user_turn_text(
                user_text,
                current_queue,
                image_names=image_names,
                include_system_prompt=False,
            )
            user_content: Any
            if image_parts:
                user_content = [{"type": "text", "text": user_turn_text}, *image_parts]
            else:
                user_content = user_turn_text

            prompt_id = f"prompt_{uuid4().hex}"
            submitted_at = datetime.now(timezone.utc).isoformat()
            turns = list(state.get("turns") or [])
            turns.append(
                {
                    "prompt_id": prompt_id,
                    "session_id": session_id,
                    "state": "running",
                    "submitted_at": submitted_at,
                    "duration_ms": None,
                    "error": None,
                    "result": None,
                }
            )
            state["turns"] = turns[-_MAX_STORED_TURNS:]
            _atomic_write_json(self.session_file, state)

        task = asyncio.create_task(
            self._run_openai_turn_task(
                session_id=session_id,
                prompt_id=prompt_id,
                history_messages=history_messages,
                user_turn_text=user_turn_text,
                user_content=user_content,
                started_monotonic=time.monotonic(),
            )
        )
        self._tasks[prompt_id] = task
        return VisionSubmittedTurn(
            session_id=session_id,
            prompt_id=prompt_id,
            submitted_at=submitted_at,
        )

    async def _poll_openai_turn(
        self,
        session_id: str,
        prompt_id: str,
    ) -> VisionTurnPollResult:
        state = self._read_openai_session()
        turns = list(state.get("turns") or []) if state else []
        matched = next(
            (t for t in reversed(turns) if isinstance(t, dict) and t.get("prompt_id") == prompt_id),
            None,
        )
        if matched is None:
            if prompt_id in self._tasks and not self._tasks[prompt_id].done():
                return VisionTurnPollResult(
                    state="running",
                    session_id=session_id,
                    prompt_id=prompt_id,
                )
            return VisionTurnPollResult(
                state="not_found",
                session_id=session_id,
                prompt_id=prompt_id,
            )

        turn_state = str(matched.get("state") or "running")
        if turn_state == "completed" and isinstance(matched.get("result"), dict):
            res = VisionChatResult.model_validate(matched["result"])
            return VisionTurnPollResult(
                state="completed",
                session_id=str(matched.get("session_id") or session_id),
                prompt_id=prompt_id,
                duration_ms=matched.get("duration_ms"),
                result=res,
            )
        if turn_state == "failed":
            return VisionTurnPollResult(
                state="failed",
                session_id=str(matched.get("session_id") or session_id),
                prompt_id=prompt_id,
                duration_ms=matched.get("duration_ms"),
                error=str(matched.get("error") or "Vision request failed."),
            )
        # If process restarted while marked running and task is gone, mark not_found
        task = self._tasks.get(prompt_id)
        if task is None:
            return VisionTurnPollResult(
                state="not_found",
                session_id=str(matched.get("session_id") or session_id),
                prompt_id=prompt_id,
            )
        return VisionTurnPollResult(
            state="running",
            session_id=str(matched.get("session_id") or session_id),
            prompt_id=prompt_id,
        )

    async def _collect_latest_openai_turn(self) -> Optional[VisionTurnPollResult]:
        state = self._read_openai_session()
        if not state:
            return None
        turns = list(state.get("turns") or [])
        for entry in reversed(turns):
            if (
                isinstance(entry, dict)
                and entry.get("state") == "completed"
                and isinstance(entry.get("result"), dict)
            ):
                res = VisionChatResult.model_validate(entry["result"])
                return VisionTurnPollResult(
                    state="completed",
                    session_id=str(entry.get("session_id") or res.session_id),
                    prompt_id=str(entry.get("prompt_id") or res.prompt_id),
                    duration_ms=entry.get("duration_ms"),
                    result=res,
                )
        return None

    # -- Optional Local Kimi Loopback Provider ---------------------------------

    def _load_kimi_token(self) -> str:
        if self._kimi_token is not None:
            return self._kimi_token
        if self.kimi_token_file is None:
            raise VisionBridgeError(
                "KIMI_TOKEN_FILE must be explicitly configured when LLM_PROVIDER=kimi_local."
            )
        try:
            token = self.kimi_token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise VisionBridgeError(
                f"Failed to read local Kimi token file: {exc}"
            ) from exc
        if not token:
            raise VisionBridgeError("Configured Kimi token file is empty.")
        self._kimi_token = token
        return token

    def _build_kimi_client(self, timeout_s: Optional[float] = None) -> httpx.AsyncClient:
        if not self.kimi_base_url:
            raise VisionBridgeError(
                self._kimi_config_error or "KIMI_BASE_URL is not configured."
            )
        return httpx.AsyncClient(
            base_url=self.kimi_base_url,
            follow_redirects=False,
            trust_env=False,
            timeout=self.timeout_s if timeout_s is None else timeout_s,
            transport=self._transport,
        )

    async def _kimi_request_json(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        json_body: Optional[dict[str, Any]] = None,
        files: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> Any:
        token = self._load_kimi_token()
        headers = {"Authorization": f"Bearer {token}"}
        try:
            response = await client.request(
                method,
                path,
                headers=headers,
                json=json_body,
                files=files,
                params=params,
            )
        except httpx.HTTPError as exc:
            raise VisionBridgeError(
                redact_secret(f"Local Kimi HTTP request failed ({method} {path}): {exc}", token)
            ) from exc

        if 300 <= response.status_code < 400:
            raise VisionBridgeError(
                redact_secret(
                    f"Local Kimi loopback returned unexpected redirect ({response.status_code}).",
                    token,
                ),
                status_code=response.status_code,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            snippet = redact_secret(response.text, token)[:240]
            raise VisionBridgeError(
                f"Local Kimi endpoint returned non-JSON response (HTTP {response.status_code}): {snippet}",
                status_code=response.status_code,
            ) from exc

        if not isinstance(payload, dict):
            raise VisionBridgeError(
                f"Local Kimi envelope must be a JSON object (HTTP {response.status_code}).",
                status_code=response.status_code,
            )

        code = payload.get("code")
        if code != 0:
            raw_msg = payload.get("message") or payload.get("error") or f"code={code}"
            int_code = code if isinstance(code, int) else None
            raise VisionBridgeError(
                redact_secret(
                    f"Local Kimi API error (code={code}, HTTP {response.status_code}): {raw_msg}",
                    token,
                ),
                code=int_code,
                status_code=response.status_code,
            )

        if "data" not in payload:
            raise VisionBridgeError(
                f"Local Kimi API envelope missing 'data' field (HTTP {response.status_code}).",
                code=0,
                status_code=response.status_code,
            )
        return payload["data"]

    def _read_kimi_binding(self) -> Optional[dict[str, Any]]:
        if not self.kimi_base_url or not self.session_file.is_file():
            return None
        try:
            raw = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        session_id = str(raw.get("session_id") or "").strip()
        if not session_id or raw.get("base_url") != self.kimi_base_url:
            return None
        stored_root = str(raw.get("project_root") or "")
        if not stored_root or _normalize_path_for_compare(stored_root) != _normalize_path_for_compare(
            str(self.project_root)
        ):
            return None
        return {
            "session_id": session_id,
            "base_url": self.kimi_base_url,
            "project_root": str(self.project_root),
            "created_at": str(raw.get("created_at") or ""),
        }

    async def _ensure_kimi_session(self) -> dict[str, Any]:
        expected_root_norm = _normalize_path_for_compare(str(self.project_root))
        async with self._build_kimi_client() as client:
            binding = self._read_kimi_binding()
            if binding is not None:
                sid = binding["session_id"]
                try:
                    remote = await self._kimi_request_json(client, "GET", f"/api/v1/sessions/{sid}")
                    if isinstance(remote, dict):
                        remote_meta = remote.get("metadata")
                        remote_cwd = (
                            str(remote_meta.get("cwd") or "")
                            if isinstance(remote_meta, dict)
                            else ""
                        )
                        if (
                            remote_cwd
                            and _normalize_path_for_compare(remote_cwd) == expected_root_norm
                        ):
                            return binding
                except VisionBridgeError as exc:
                    if exc.code != 40401 and exc.status_code != 404:
                        raise

            created = await self._kimi_request_json(
                client,
                "POST",
                "/api/v1/sessions",
                json_body={
                    "title": "Cantonese Oral Studio -- Oral Tutor",
                    "metadata": {
                        "cwd": str(self.project_root),
                        "app": "cantonese-oral-studio",
                    },
                    "agent_config": {"permission_mode": "manual"},
                },
            )
            if not isinstance(created, dict):
                raise VisionBridgeError("Local Kimi create-session response data must be an object.")
            new_sid = str(created.get("id") or created.get("session_id") or "").strip()
            if not new_sid:
                raise VisionBridgeError("Local Kimi create-session response missing session id.")

            new_binding = {
                "session_id": new_sid,
                "base_url": self.kimi_base_url,
                "project_root": str(self.project_root),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            _atomic_write_json(self.session_file, new_binding)
            return new_binding

    async def _find_kimi_turn(
        self,
        client: httpx.AsyncClient,
        session_id: str,
        prompt_id: str,
        max_pages: int = 10,
    ) -> Optional[dict[str, Any]]:
        before_ordinal: Optional[int] = None
        for _ in range(max(1, max_pages)):
            params: dict[str, Any] = {"page_size": 50}
            if before_ordinal is not None:
                params["before_ordinal"] = before_ordinal
            turns_data = await self._kimi_request_json(
                client,
                "GET",
                f"/api/v1/sessions/{session_id}/agents/main/turns",
                params=params,
            )
            turns = _extract_turns_list(turns_data)
            matched = next(
                (t for t in reversed(turns) if _turn_matches_prompt_id(t, prompt_id)),
                None,
            )
            if matched is not None:
                return matched
            has_more = bool(turns_data.get("has_more")) if isinstance(turns_data, dict) else False
            if not has_more or not turns:
                return None
            ordinals = [
                t["ordinal"]
                for t in turns
                if isinstance(t.get("ordinal"), int) and not isinstance(t.get("ordinal"), bool)
            ]
            if not ordinals:
                return None
            next_before = min(ordinals)
            if before_ordinal is not None and next_before >= before_ordinal:
                return None
            before_ordinal = next_before
        return None

    async def _submit_kimi_turn(
        self,
        user_text: str,
        images: Sequence[tuple[bytes, str, str]],
        current_queue: Sequence[QueueItem],
        fresh_session: bool,
    ) -> VisionSubmittedTurn:
        if fresh_session:
            self.session_file.unlink(missing_ok=True)
        binding = await self._ensure_kimi_session()
        session_id = binding["session_id"]

        content_blocks: list[dict[str, Any]] = []
        image_manifest_names: list[str] = []
        async with self._build_kimi_client() as client:
            for idx, (image_bytes, filename, media_type) in enumerate(images, start=1):
                prep_bytes, prep_filename, prep_media = prepare_image_for_vision(
                    image_bytes,
                    filename,
                    media_type,
                )
                uploaded = await self._kimi_request_json(
                    client,
                    "POST",
                    "/api/v1/files",
                    files={"file": (prep_filename or "image.png", prep_bytes, prep_media)},
                )
                if not isinstance(uploaded, dict) or not str(uploaded.get("id") or "").strip():
                    raise VisionBridgeError("Local Kimi file upload response missing 'id'.")
                image_manifest_names.append(prep_filename or f"image_{idx}.jpg")
                content_blocks.append(
                    {
                        "type": "image",
                        "source": {"kind": "file", "file_id": uploaded["id"]},
                        "name": uploaded.get("name") or prep_filename,
                    }
                )

            prompt_text = _build_user_turn_text(
                user_text,
                current_queue,
                image_names=image_manifest_names,
                include_system_prompt=True,
            )
            content_blocks.append({"type": "text", "text": prompt_text})

            prompt_id = f"prompt_{uuid4().hex}"
            await self._kimi_request_json(
                client,
                "POST",
                f"/api/v1/sessions/{session_id}/prompts",
                json_body={
                    "prompt_id": prompt_id,
                    "permission_mode": "manual",
                    "content": content_blocks,
                },
            )

        return VisionSubmittedTurn(
            session_id=session_id,
            prompt_id=prompt_id,
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )

    async def _poll_kimi_turn(
        self,
        session_id: str,
        prompt_id: str,
    ) -> VisionTurnPollResult:
        async with self._build_kimi_client() as client:
            prompts_data = await self._kimi_request_json(
                client,
                "GET",
                f"/api/v1/sessions/{session_id}/prompts",
            )
            bucket = _prompt_bucket_state(prompts_data, prompt_id)
            prompt_pending = bucket != "none"
            matched_turn = await self._find_kimi_turn(client, session_id, prompt_id)

        if matched_turn is not None:
            status = str(matched_turn.get("status") or "").lower()
            tool_calls_count, has_reasoning, preview = _inspect_turn_progress(
                matched_turn,
                prompt_id=prompt_id,
                secret=self._kimi_token,
            )
            dur = matched_turn.get("duration_ms")
            duration_ms = int(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) else None

            if status in _TERMINAL_ERROR_STATUSES:
                reason = matched_turn.get("error") or matched_turn.get("reason") or status
                return VisionTurnPollResult(
                    state="failed",
                    session_id=session_id,
                    prompt_id=prompt_id,
                    tool_calls_count=tool_calls_count,
                    has_reasoning=has_reasoning,
                    assistant_preview=preview,
                    duration_ms=duration_ms,
                    error=redact_secret(f"Local Kimi turn failed ({status}): {reason}", self._kimi_token),
                )
            if status == "ended" and not prompt_pending:
                reply_text = redact_secret(
                    _extract_assistant_text_from_turn(matched_turn, prompt_id=prompt_id),
                    self._kimi_token,
                )
                return VisionTurnPollResult(
                    state="completed",
                    session_id=session_id,
                    prompt_id=prompt_id,
                    tool_calls_count=tool_calls_count,
                    has_reasoning=has_reasoning,
                    assistant_preview=preview,
                    duration_ms=duration_ms,
                    result=_build_chat_result(session_id, prompt_id, reply_text),
                )
            return VisionTurnPollResult(
                state="queued" if bucket == "queued" else "running",
                session_id=session_id,
                prompt_id=prompt_id,
                tool_calls_count=tool_calls_count,
                has_reasoning=has_reasoning,
                assistant_preview=preview,
                duration_ms=duration_ms,
            )

        if bucket == "queued":
            return VisionTurnPollResult(state="queued", session_id=session_id, prompt_id=prompt_id)
        if bucket == "active":
            return VisionTurnPollResult(state="running", session_id=session_id, prompt_id=prompt_id)
        return VisionTurnPollResult(state="not_found", session_id=session_id, prompt_id=prompt_id)

    async def _collect_latest_kimi_turn(
        self,
        session_id: Optional[str] = None,
    ) -> Optional[VisionTurnPollResult]:
        target_sid = (session_id or "").strip()
        if not target_sid:
            binding = self._read_kimi_binding()
            if binding is None:
                return None
            target_sid = binding["session_id"]

        async with self._build_kimi_client() as client:
            prompts_data = await self._kimi_request_json(
                client,
                "GET",
                f"/api/v1/sessions/{target_sid}/prompts",
            )
            turns_data = await self._kimi_request_json(
                client,
                "GET",
                f"/api/v1/sessions/{target_sid}/agents/main/turns",
                params={"page_size": 20},
            )
        turns = _extract_turns_list(turns_data)
        candidates: list[tuple[int, dict[str, Any], str]] = []
        for idx, turn in enumerate(turns):
            if str(turn.get("status") or "").lower() != "ended":
                continue
            pid = _extract_prompt_id_from_turn(turn)
            if pid and _prompt_bucket_state(prompts_data, pid) == "none":
                candidates.append((idx, turn, pid))
        if not candidates:
            return None
        _, chosen_turn, chosen_pid = candidates[-1]
        reply_text = redact_secret(
            _extract_assistant_text_from_turn(chosen_turn, prompt_id=chosen_pid),
            self._kimi_token,
        )
        return VisionTurnPollResult(
            state="completed",
            session_id=target_sid,
            prompt_id=chosen_pid,
            result=_build_chat_result(target_sid, chosen_pid, reply_text),
        )

    # -- Unified Public Async API ----------------------------------------------

    async def reset_session(self) -> dict[str, Any]:
        """Reset conversation history/session cleanly for the active provider."""
        if self.provider == "offline":
            return self.get_session_summary()
        if self.provider == "openai_compatible":
            cancelled_tasks: list[asyncio.Task[None]] = []
            for task in list(self._tasks.values()):
                if not task.done():
                    task.cancel()
                    cancelled_tasks.append(task)
            if cancelled_tasks:
                await asyncio.gather(*cancelled_tasks, return_exceptions=True)
            async with self._state_lock:
                self._tasks.clear()
                self.session_file.unlink(missing_ok=True)
                self._ensure_openai_session_state(fresh=True)
            return self.get_session_summary()

        self.session_file.unlink(missing_ok=True)
        await self._ensure_kimi_session()
        return self.get_session_summary()

    async def submit_chat_turn(
        self,
        user_text: str,
        images: Sequence[tuple[bytes, str, str]] = (),
        current_queue: Sequence[QueueItem] = (),
        fresh_session: bool = False,
    ) -> VisionSubmittedTurn:
        """Submit a text/multimodal prompt asynchronously and return its handle immediately."""
        if self.provider == "offline":
            raise VisionBridgeError(OFFLINE_HINT, status_code=503)
        if self.provider == "openai_compatible":
            return await self._submit_openai_turn(
                user_text=user_text,
                images=images,
                current_queue=current_queue,
                fresh_session=fresh_session,
            )
        return await self._submit_kimi_turn(
            user_text=user_text,
            images=images,
            current_queue=current_queue,
            fresh_session=fresh_session,
        )

    async def poll_chat_turn(
        self,
        session_id: str,
        prompt_id: str,
    ) -> VisionTurnPollResult:
        """Execute ONE non-blocking status check for `(session_id, prompt_id)`."""
        if self.provider == "offline":
            return VisionTurnPollResult(
                state="not_found",
                session_id=session_id,
                prompt_id=prompt_id,
            )
        if self.provider == "openai_compatible":
            return await self._poll_openai_turn(session_id, prompt_id)
        return await self._poll_kimi_turn(session_id, prompt_id)

    async def collect_latest_completed_turn(
        self,
        session_id: Optional[str] = None,
    ) -> Optional[VisionTurnPollResult]:
        """Recover the latest completed turn for the active provider."""
        if self.provider == "offline":
            return None
        if self.provider == "openai_compatible":
            return await self._collect_latest_openai_turn()
        return await self._collect_latest_kimi_turn(session_id=session_id)

    async def send_chat_turn(
        self,
        user_text: str,
        images: Sequence[tuple[bytes, str, str]] = (),
        current_queue: Sequence[QueueItem] = (),
        timeout_s: float = 180.0,
        poll_interval_s: float = 0.2,
        fresh_session: bool = False,
    ) -> VisionChatResult:
        """Submit a turn and wait until completion or failure."""
        submitted = await self.submit_chat_turn(
            user_text=user_text,
            images=images,
            current_queue=current_queue,
            fresh_session=fresh_session,
        )
        poll_sleep = max(0.01, float(poll_interval_s))
        deadline = time.monotonic() + max(0.1, float(timeout_s))

        while True:
            poll_res = await self.poll_chat_turn(submitted.session_id, submitted.prompt_id)
            if poll_res.state == "failed":
                raise VisionBridgeError(
                    poll_res.error or f"Vision turn {submitted.prompt_id} failed."
                )
            if poll_res.state == "completed" and poll_res.result is not None:
                return poll_res.result

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VisionBridgeError(
                    f"Timed out waiting for vision turn {submitted.prompt_id} after {timeout_s:.1f}s."
                )
            await asyncio.sleep(min(poll_sleep, remaining))
