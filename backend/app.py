"""FastAPI backend server, REST API, and single-URL SPA static serving for Cantonese Oral Studio."""

from __future__ import annotations

import asyncio
import base64
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.datastructures import Headers
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from .audio_builder import build_merged_audio_and_timeline
from .config import Settings, get_settings
from .html_exporter import export_offline_karaoke_html
from .jyutping import (
    annotate_jyutping,
    clean_tts_text,
    split_slash_examples,
    to_hk_traditional,
    to_simplified,
)
from .models import (
    SPEED_RATE_MAP,
    PolicyConfig,
    QueueItem,
    RepeatGapMode,
    SpeedTier,
    VoiceId,
)
from .mp4_exporter import Mp4ExportError, Mp4ExportReport, export_wechat_mp4
from .storage import (
    ARTIFACT_MEDIA_TYPES,
    MAX_CHAT_IMAGES,
    MAX_TOTAL_UPLOAD_BYTES,
    MAX_UPLOAD_BYTES,
    InvalidPathError,
    JobRecord,
    SavedUpload,
    UploadTooLargeError,
    UploadValidationError,
    WorkspaceState,
    WorkspaceStorage,
    _is_symlink_or_reparse,
    get_starter_sample_items,
    hydrate_queue_item,
    utc_now_iso,
)
from .tts_engine import EdgeTTSProvider, align_word_boundaries_to_display
from .vision_bridge import (
    OFFLINE_EXTRACTION_PROMPT,
    QueueOperation,
    VisionBridge,
    VisionBridgeError,
    VisionChatResult,
    VisionTurnPollResult,
    parse_manual_import,
    redact_secret,
    sanitize_origin,
)

VOICE_CATALOG: list[dict[str, str]] = [
    {"id": VoiceId.hiu_maan.value, "label": "曉曼 (女聲 · 推薦)", "gender": "female"},
    {"id": VoiceId.wan_lung.value, "label": "雲龍 (男聲)", "gender": "male"},
    {"id": VoiceId.hiu_gaai.value, "label": "曉佳 (女聲)", "gender": "female"},
]

SPEED_CATALOG: list[dict[str, str]] = [
    {"id": SpeedTier.slow.value, "rate": SPEED_RATE_MAP[SpeedTier.slow], "label": "慢速 (-25%)"},
    {"id": SpeedTier.medium.value, "rate": SPEED_RATE_MAP[SpeedTier.medium], "label": "中速 (-10%)"},
    {"id": SpeedTier.normal.value, "rate": SPEED_RATE_MAP[SpeedTier.normal], "label": "正常 (0%)"},
]

REPEAT_GAP_CATALOG: list[dict[str, str]] = [
    {"id": RepeatGapMode.none.value, "label": "無停頓 (0s)"},
    {"id": RepeatGapMode.short.value, "label": "短停頓 (1.2s)"},
    {"id": RepeatGapMode.auto.value, "label": "自動跟讀 (1×句長)"},
    {"id": RepeatGapMode.long.value, "label": "長停頓 (2.5s)"},
]


class QueueUpdateRequest(BaseModel):
    queue: list[QueueItem]


class AnnotateRequest(BaseModel):
    display_text: str
    tts_text: Optional[str] = None


class ConvertScriptRequest(BaseModel):
    script: Literal["simplified", "traditional"]
    item_ids: Optional[list[str]] = None


class SplitSlashesRequest(BaseModel):
    item_ids: Optional[list[str]] = None


class ImportQueueRequest(BaseModel):
    raw_text: str
    mode: Literal["replace", "append"] = "append"
    split_slashes: bool = True


class LoadSampleRequest(BaseModel):
    mode: Literal["replace", "append"] = "replace"


class AuditionRequest(BaseModel):
    display_text: str
    tts_text: Optional[str] = None
    voice: Optional[VoiceId] = None
    speed: Optional[SpeedTier] = None


class GenerateRequest(BaseModel):
    include_mp4: bool = False
    title: Optional[str] = None
    policy: Optional[PolicyConfig] = None


class OpenFolderRequest(BaseModel):
    filename: Optional[str] = None


def open_in_explorer(target_path: Path) -> None:
    """Open the local OS file manager at target_path, highlighting the file where supported."""
    raw_str = str(target_path)
    if any(ch in raw_str for ch in ('"', "\x00", "\r", "\n")):
        raise ValueError("Path contains unsafe characters for file explorer launch.")
    resolved = target_path.resolve()
    path_str = str(resolved)
    if any(ch in path_str for ch in ('"', "\x00", "\r", "\n")):
        raise ValueError("Resolved path contains unsafe characters for file explorer launch.")
    if sys.platform == "win32":
        if resolved.is_file():
            subprocess.Popen(f'explorer.exe /select,"{path_str}"', shell=False)
        else:
            subprocess.Popen(f'explorer.exe "{path_str}"', shell=False)
    elif sys.platform == "darwin":
        if resolved.is_file():
            subprocess.Popen(["open", "-R", path_str], shell=False)
        else:
            subprocess.Popen(["open", path_str], shell=False)
    else:
        folder = str(resolved.parent if resolved.is_file() else resolved)
        subprocess.Popen(["xdg-open", folder], shell=False)


def _check_ffmpeg_available(settings: Settings) -> bool:
    try:
        exe = settings.get_ffmpeg_exe()
        return bool(exe) and Path(exe).is_file()
    except Exception:
        return False


def _get_session_summary(bridge: Any) -> dict[str, Any]:
    custom = getattr(bridge, "get_session_summary", None)
    if callable(custom):
        summary = custom()
        if isinstance(summary, dict):
            raw_base = summary.get("base_url")
            safe_base = sanitize_origin(str(raw_base)) if raw_base else ""
            return {**summary, "base_url": safe_base or ""}
    return {
        "provider": str(getattr(bridge, "provider", "offline")),
        "bound": False,
        "session_id": None,
        "base_url": sanitize_origin(str(getattr(bridge, "base_url", ""))) or "",
        "model": getattr(bridge, "model", None),
        "created_at": None,
    }


def _scrub_bridge_error(bridge: Any, exc: BaseException | str) -> str:
    scrubber = getattr(bridge, "scrub_error", None)
    if callable(scrubber):
        return str(scrubber(exc))
    secret = getattr(bridge, "_api_key", None) or getattr(bridge, "_kimi_token", None)
    return redact_secret(str(exc), secret if isinstance(secret, str) else None)


def _vision_http_status(exc: VisionBridgeError, safe_msg: str) -> int:
    if exc.status_code in (401, 403, 429, 502, 503, 504):
        return int(exc.status_code)
    lower = safe_msg.lower()
    if any(
        needle in lower
        for needle in (
            "timed out",
            "timeout",
            "connect",
            "unreachable",
            "refused",
            "token file",
            "未配置视觉",
        )
    ):
        return 503
    return 502


def _coerce_optional_speed(raw: Any) -> Optional[SpeedTier]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, SpeedTier):
        return raw
    try:
        return SpeedTier(str(raw).strip())
    except ValueError:
        return None


def _coerce_optional_repeat(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if 1 <= val <= 5 else None


def _build_queue_item_from_dict(
    raw: dict[str, Any],
    *,
    existing_ids: Optional[set[str]] = None,
) -> Optional[QueueItem]:
    display_text = str(raw.get("display_text") or "").strip()
    if not display_text:
        return None

    item_id = str(raw.get("id") or "").strip() or uuid4().hex[:12]
    if existing_ids is not None and item_id in existing_ids:
        item_id = uuid4().hex[:12]

    if "tts_text" in raw and raw["tts_text"] is not None:
        raw_tts = str(raw["tts_text"]).strip()
        tts_text: Optional[str] = raw_tts or None
    else:
        cleaned = clean_tts_text(display_text)
        tts_text = cleaned if cleaned and cleaned != display_text else None

    note = str(raw.get("note") or "").strip()
    source_word = str(raw.get("source_word") or "").strip()
    selected = bool(raw["selected"]) if isinstance(raw.get("selected"), bool) else True
    speed_override = _coerce_optional_speed(raw.get("speed_override"))
    repeat_override = _coerce_optional_repeat(raw.get("repeat_override"))

    return QueueItem(
        id=item_id,
        display_text=display_text,
        tts_text=tts_text,
        note=note,
        source_word=source_word,
        selected=selected,
        speed_override=speed_override,
        repeat_override=repeat_override,
        chars=annotate_jyutping(display_text),
    )


def _apply_queue_operation(
    current_queue: Sequence[QueueItem],
    operation: QueueOperation,
) -> tuple[list[QueueItem], bool, str]:
    queue = [hydrate_queue_item(item) for item in current_queue]
    action = operation.action

    if action == "replace_queue":
        new_items: list[QueueItem] = []
        seen_ids: set[str] = set()
        for raw in operation.items:
            if not isinstance(raw, dict):
                continue
            built = _build_queue_item_from_dict(raw, existing_ids=seen_ids)
            if built is not None:
                seen_ids.add(built.id)
                new_items.append(built)
        if not new_items:
            return queue, False, "No replacement items provided; queue unchanged."
        return new_items, True, f"Replaced queue with {len(new_items)} items."

    if action == "append_items":
        seen_ids = {item.id for item in queue}
        appended: list[QueueItem] = []
        for raw in operation.items:
            if not isinstance(raw, dict):
                continue
            built = _build_queue_item_from_dict(raw, existing_ids=seen_ids)
            if built is not None:
                seen_ids.add(built.id)
                appended.append(built)
        if not appended:
            return queue, False, "No items appended."
        queue.extend(appended)
        return queue, True, f"Appended {len(appended)} items."

    if action == "update_items":
        id_to_idx = {item.id: idx for idx, item in enumerate(queue)}
        updated_count = 0
        for raw in operation.items:
            if not isinstance(raw, dict):
                continue
            target_idx: Optional[int] = None
            raw_id = str(raw.get("id") or "").strip()
            if raw_id and raw_id in id_to_idx:
                target_idx = id_to_idx[raw_id]
            elif "index" in raw and raw["index"] is not None and not isinstance(raw["index"], bool):
                try:
                    one_based = int(raw["index"])
                except (TypeError, ValueError):
                    one_based = -1
                if 1 <= one_based <= len(queue):
                    target_idx = one_based - 1

            if target_idx is None:
                continue

            existing = queue[target_idx]
            updates: dict[str, Any] = {}

            new_display = str(raw.get("display_text") or "").strip()
            if new_display:
                updates["display_text"] = new_display
                updates["chars"] = annotate_jyutping(new_display)
                if "tts_text" not in raw:
                    cleaned = clean_tts_text(new_display)
                    updates["tts_text"] = (
                        cleaned if cleaned and cleaned != new_display else None
                    )

            if "tts_text" in raw:
                if raw["tts_text"] is None:
                    updates["tts_text"] = None
                else:
                    tts_val = str(raw["tts_text"]).strip()
                    updates["tts_text"] = tts_val or None

            if "note" in raw and raw["note"] is not None:
                updates["note"] = str(raw["note"]).strip()

            if "source_word" in raw and raw["source_word"] is not None:
                updates["source_word"] = str(raw["source_word"]).strip()

            if "selected" in raw and isinstance(raw["selected"], bool):
                updates["selected"] = raw["selected"]

            if "speed_override" in raw:
                raw_speed = raw["speed_override"]
                if raw_speed is None or raw_speed == "":
                    updates["speed_override"] = None
                else:
                    coerced_speed = _coerce_optional_speed(raw_speed)
                    if coerced_speed is not None:
                        updates["speed_override"] = coerced_speed

            if "repeat_override" in raw:
                raw_repeat = raw["repeat_override"]
                if raw_repeat is None or raw_repeat == "":
                    updates["repeat_override"] = None
                else:
                    coerced_repeat = _coerce_optional_repeat(raw_repeat)
                    if coerced_repeat is not None:
                        updates["repeat_override"] = coerced_repeat

            if updates:
                updated_item = existing.model_copy(update=updates)
                if "chars" not in updates:
                    updated_item = updated_item.model_copy(
                        update={"chars": annotate_jyutping(updated_item.display_text)}
                    )
                queue[target_idx] = updated_item
                updated_count += 1

        return queue, updated_count > 0, f"Updated {updated_count} items."

    if action == "delete_items":
        delete_set = {str(did).strip() for did in operation.delete_ids if str(did).strip()}
        if not delete_set:
            return queue, False, "No item IDs provided for deletion."
        remaining = [item for item in queue if item.id not in delete_set]
        deleted_count = len(queue) - len(remaining)
        return remaining, deleted_count > 0, f"Deleted {deleted_count} items."

    return queue, False, "No queue changes."


def _serialize_mp4_report(report: Mp4ExportReport) -> dict[str, Any]:
    data = report.model_dump(mode="json")
    data["output_path"] = Path(report.output_path).name
    return data


def _serialize_saved_uploads(saved_uploads: Sequence[SavedUpload]) -> list[dict[str, Any]]:
    return [
        {
            "filename": item.filename,
            "url": item.url,
            "media_type": item.media_type,
            "original_name": item.original_name,
            "size_bytes": item.size_bytes,
        }
        for item in saved_uploads
    ]


def _compute_elapsed_s(submitted_at: Optional[str]) -> int:
    if not submitted_at:
        return 0
    try:
        dt = datetime.fromisoformat(submitted_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        diff = (datetime.now(timezone.utc) - dt).total_seconds()
        return max(0, int(diff))
    except ValueError:
        return 0


def _find_history_turn_by_prompt_id(
    chat_history: Sequence[dict[str, Any]],
    prompt_id: str,
) -> Optional[dict[str, Any]]:
    for entry in reversed(chat_history):
        if entry.get("prompt_id") == prompt_id:
            return entry
    return None


def _apply_completed_chat_result(
    storage: WorkspaceStorage,
    result: VisionChatResult,
    *,
    user_message: str,
    images_meta: list[dict[str, Any]],
    secret_scrubber: Optional[Callable[[str], str]] = None,
) -> tuple[WorkspaceState, dict[str, Any], bool]:
    ws = storage.load_workspace()
    existing = _find_history_turn_by_prompt_id(ws.chat_history, result.prompt_id)
    if existing is not None:
        if (
            isinstance(ws.pending_chat, dict)
            and ws.pending_chat.get("prompt_id") == result.prompt_id
        ):
            ws = storage.save_workspace(ws.model_copy(update={"pending_chat": None}))
        return ws, existing, True

    scrubber = secret_scrubber or (lambda s: redact_secret(s, None))
    previous_queue_dump = [item.model_dump(mode="json") for item in ws.queue]
    next_queue, mutated, applied_summary = _apply_queue_operation(
        ws.queue,
        result.operation,
    )
    safe_raw_reply = scrubber(result.reply_text)
    safe_clean_reply = scrubber((result.clean_reply_text or "").strip())
    reply_display = safe_clean_reply or safe_raw_reply
    turn_entry: dict[str, Any] = {
        "id": uuid4().hex[:12],
        "created_at": utc_now_iso(),
        "user_message": user_message,
        "images": list(images_meta),
        "reply": reply_display,
        "raw_reply": safe_raw_reply,
        "operation": result.operation.model_dump(mode="json"),
        "applied_summary": applied_summary,
        "mutated": mutated,
        "undone": False,
        "previous_queue": previous_queue_dump if mutated else None,
        "session_id": result.session_id,
        "prompt_id": result.prompt_id,
    }
    next_history = list(ws.chat_history) + [turn_entry]
    next_pending = ws.pending_chat
    if (
        isinstance(next_pending, dict)
        and next_pending.get("prompt_id") == result.prompt_id
    ):
        next_pending = None
    saved_ws = storage.save_workspace(
        ws.model_copy(
            update={
                "queue": next_queue,
                "chat_history": next_history,
                "pending_chat": next_pending,
            }
        )
    )
    return saved_ws, turn_entry, False


MAX_MULTIPART_REQUEST_BYTES: int = MAX_TOTAL_UPLOAD_BYTES + 2 * 1024 * 1024
_MULTIPART_LIMITED_PATHS: frozenset[str] = frozenset({"/api/chat", "/api/chat/submit"})


class _RequestBodyTooLarge(Exception):
    """Internal signal raised when a streamed multipart request exceeds MAX_MULTIPART_REQUEST_BYTES."""


def _normalize_origin_url(raw_origin: str) -> Optional[str]:
    """Normalize an Origin string (`scheme://host[:port]`) to canonical form, omitting default ports."""
    if not isinstance(raw_origin, str):
        return None
    cleaned = raw_origin.strip()
    if not cleaned or any(ord(ch) < 32 or ch.isspace() for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return None
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            return None
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            return None
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return None
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        return f"{scheme}://{formatted_host}:{port}"
    return f"{scheme}://{formatted_host}"


def _normalize_origin(scheme: str, host: str) -> Optional[str]:
    """Compute canonical `scheme://host[:port]` from request scheme and Host header."""
    norm_scheme = (scheme or "").strip().lower()
    norm_host = (host or "").strip()
    if norm_scheme not in ("http", "https") or not norm_host:
        return None
    if any(ch in norm_host for ch in ("/", "?", "#", "@")):
        return None
    return _normalize_origin_url(f"{norm_scheme}://{norm_host}")


def _parse_form_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return False


async def _parse_chat_multipart_form(
    request: Request,
) -> tuple[str, list[StarletteUploadFile], bool, list[StarletteUploadFile]]:
    """Parse chat multipart/form-data with explicit max_files and max_fields caps."""
    try:
        form = await request.form(max_files=MAX_CHAT_IMAGES, max_fields=32)
    except (MultiPartException, StarletteHTTPException) as exc:
        raise HTTPException(
            status_code=400,
            detail="Too many uploaded files or malformed multipart form.",
        ) from exc

    all_uploads: list[StarletteUploadFile] = [
        value for _, value in form.multi_items() if isinstance(value, StarletteUploadFile)
    ]
    raw_message = form.get("message")
    cleaned_message = raw_message.strip() if isinstance(raw_message, str) else ""
    fresh_session = _parse_form_bool(form.get("fresh_session"))
    images: list[StarletteUploadFile] = [
        item for item in form.getlist("images") if isinstance(item, StarletteUploadFile)
    ]
    return cleaned_message, images, fresh_session, all_uploads


class MutationOriginMiddleware:
    """Pure-ASGI middleware enforcing exact scheme+host+effective-port Origin checks on API mutations."""

    def __init__(self, app: Any, allowed_origins: frozenset[str]) -> None:
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        if method in ("POST", "PUT", "PATCH", "DELETE") and (
            path == "/api" or path.startswith("/api/")
        ):
            headers = Headers(scope=scope)
            origin = (headers.get("origin") or "").strip()
            if origin:
                normalized_origin = _normalize_origin_url(origin)
                scheme = str(scope.get("scheme") or "http")
                host = (headers.get("host") or "").strip()
                expected_same_origin = _normalize_origin(scheme, host)
                if normalized_origin is None or (
                    normalized_origin != expected_same_origin
                    and normalized_origin not in self.allowed_origins
                ):
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "detail": "Cross-origin state-changing request rejected: Origin is not allowed."
                        },
                    )
                    await response(scope, receive, send)
                    return

        await self.app(scope, receive, send)


class MultipartLimitMiddleware:
    """Pure-ASGI streaming request size cap preventing oversized multipart bodies from spooling."""

    def __init__(self, app: Any, max_bytes: int = MAX_MULTIPART_REQUEST_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        if method != "POST" or path not in _MULTIPART_LIMITED_PATHS:
            await self.app(scope, receive, send)
            return

        content_lengths: list[int] = []
        for raw_name, raw_val in scope.get("headers") or ():
            if raw_name.lower() == b"content-length":
                try:
                    parsed_len = int(raw_val.decode("ascii").strip())
                except (UnicodeDecodeError, ValueError):
                    response = JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."},
                    )
                    await response(scope, receive, send)
                    return
                if parsed_len < 0:
                    response = JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."},
                    )
                    await response(scope, receive, send)
                    return
                content_lengths.append(parsed_len)

        if content_lengths:
            if len(set(content_lengths)) > 1:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Conflicting Content-Length headers."},
                )
                await response(scope, receive, send)
                return
            if content_lengths[0] > self.max_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request body exceeds maximum allowed size."},
                )
                await response(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def limited_receive() -> dict[str, Any]:
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"") or b""
                received_bytes += len(chunk)
                if received_bytes > self.max_bytes:
                    raise _RequestBodyTooLarge()
            return message

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _RequestBodyTooLarge:
            if not response_started:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request body exceeds maximum allowed size."},
                )
                await response(scope, receive, send)


def _resolve_spa_static_file(
    project_root: Path,
    dist_dir: Path,
    rel_path: str,
) -> Optional[Path]:
    rel = rel_path.strip("/")
    if not rel or "\x00" in rel or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    if _is_symlink_or_reparse(project_root):
        return None
    try:
        dist_rel = dist_dir.relative_to(project_root)
    except ValueError:
        return None
    cur = project_root
    for part in dist_rel.parts:
        cur = cur / part
        if _is_symlink_or_reparse(cur):
            return None
    for part in parts:
        cur = cur / part
        if _is_symlink_or_reparse(cur):
            return None
    try:
        project_resolved = project_root.resolve()
        dist_resolved = dist_dir.resolve()
        resolved = cur.resolve()
    except OSError:
        return None
    if not dist_resolved.is_relative_to(project_resolved):
        return None
    if not resolved.is_relative_to(project_resolved) or not resolved.is_relative_to(dist_resolved):
        return None
    if resolved.is_file():
        return resolved
    return None


def create_app(
    settings: Optional[Settings] = None,
    tts_provider: Any = None,
    vision_bridge: Any = None,
    folder_opener: Optional[Callable[[Path], None]] = None,
) -> FastAPI:
    """Create a dependency-injectable FastAPI application for Cantonese Oral Studio."""
    cfg = settings or get_settings()
    storage = WorkspaceStorage(cfg)
    tts = tts_provider if tts_provider is not None else EdgeTTSProvider(settings=cfg)
    bridge = vision_bridge if vision_bridge is not None else VisionBridge(settings=cfg)
    opener = folder_opener if folder_opener is not None else open_in_explorer
    ws_lock = asyncio.Lock()
    reset_lock = asyncio.Lock()
    reset_in_progress = False

    application = FastAPI(
        title="Cantonese Oral Studio",
        version="1.0.0",
        description="Open-source AI-assisted Cantonese oral training & karaoke studio",
    )

    normalized_allowlist = frozenset(
        norm
        for origin in cfg.cors_allow_origins
        if (norm := _normalize_origin_url(origin)) is not None
    )

    application.add_middleware(
        MultipartLimitMiddleware,
        max_bytes=MAX_MULTIPART_REQUEST_BYTES,
    )
    application.add_middleware(
        MutationOriginMiddleware,
        allowed_origins=normalized_allowlist,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.cors_allow_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.state.settings = cfg
    application.state.storage = storage
    application.state.tts_provider = tts
    application.state.vision_bridge = bridge
    application.state.folder_opener = opener

    @application.get("/api/health")
    async def get_health() -> dict[str, Any]:
        try:
            vision_status = await bridge.probe()
            if isinstance(vision_status, dict):
                sanitized_status = dict(vision_status)
                if sanitized_status.get("base_url") is not None:
                    sanitized_status["base_url"] = sanitize_origin(
                        str(sanitized_status["base_url"])
                    )
                if isinstance(sanitized_status.get("error"), str):
                    sanitized_status["error"] = _scrub_bridge_error(
                        bridge, sanitized_status["error"]
                    )
                vision_status = sanitized_status
        except Exception as exc:
            vision_status = {
                "provider": str(getattr(bridge, "provider", cfg.resolved_llm_provider)),
                "status": "error",
                "configured": False,
                "reachable": False,
                "model": getattr(bridge, "model", None),
                "base_url": sanitize_origin(str(getattr(bridge, "base_url", ""))),
                "hint": "视觉服务状态探测失败，可先使用示例语料或「粘贴导入」",
                "error": _scrub_bridge_error(bridge, exc),
            }
        return {
            "status": "ok",
            "ffmpeg_available": _check_ffmpeg_available(cfg),
            "vision": vision_status,
            "extraction_prompt": OFFLINE_EXTRACTION_PROMPT,
            "voices": VOICE_CATALOG,
            "speeds": SPEED_CATALOG,
            "repeat_gap_modes": REPEAT_GAP_CATALOG,
        }

    @application.get("/api/workspace")
    async def get_workspace() -> dict[str, Any]:
        async with ws_lock:
            ws = storage.load_workspace()
        return {
            "queue": [item.model_dump(mode="json") for item in ws.queue],
            "policy": ws.policy.model_dump(mode="json"),
            "chat_history": ws.chat_history,
            "pending_chat": ws.pending_chat,
            "session": _get_session_summary(bridge),
            "updated_at": ws.updated_at,
        }

    @application.put("/api/policy")
    async def put_policy(policy: PolicyConfig) -> dict[str, Any]:
        async with ws_lock:
            ws = storage.load_workspace()
            saved = storage.save_workspace(ws.model_copy(update={"policy": policy}))
        return saved.policy.model_dump(mode="json")

    @application.put("/api/queue")
    async def put_queue(
        payload: list[QueueItem] | QueueUpdateRequest = Body(...),
    ) -> dict[str, Any]:
        raw_items = payload.queue if isinstance(payload, QueueUpdateRequest) else payload
        refreshed: list[QueueItem] = []
        seen_ids: set[str] = set()
        for item in raw_items:
            item_id = (item.id or "").strip()
            if not item_id or item_id in seen_ids:
                item_id = uuid4().hex[:12]
            seen_ids.add(item_id)
            refreshed.append(
                item.model_copy(
                    update={
                        "id": item_id,
                        "chars": annotate_jyutping(item.display_text),
                    }
                )
            )
        async with ws_lock:
            ws = storage.load_workspace()
            saved = storage.save_workspace(ws.model_copy(update={"queue": refreshed}))
        return {"queue": [item.model_dump(mode="json") for item in saved.queue]}

    @application.post("/api/queue/annotate")
    async def post_queue_annotate(req: AnnotateRequest) -> dict[str, Any]:
        cleaned_tts = (
            req.tts_text.strip()
            if req.tts_text and req.tts_text.strip()
            else clean_tts_text(req.display_text)
        )
        chars = annotate_jyutping(req.display_text)
        slash_splits = split_slash_examples(req.display_text)
        return {
            "display_text": req.display_text,
            "cleaned_tts_text": cleaned_tts,
            "chars": [ch.model_dump(mode="json") for ch in chars],
            "slash_splits": slash_splits,
        }

    @application.post("/api/queue/convert")
    async def post_queue_convert(req: ConvertScriptRequest) -> dict[str, Any]:
        converter = to_simplified if req.script == "simplified" else to_hk_traditional
        target_ids = set(req.item_ids) if req.item_ids is not None else None

        async with ws_lock:
            ws = storage.load_workspace()
            converted_queue: list[QueueItem] = []
            for item in ws.queue:
                if target_ids is None or item.id in target_ids:
                    new_display = converter(item.display_text)
                    new_tts = converter(item.tts_text) if item.tts_text else item.tts_text
                    converted_queue.append(
                        item.model_copy(
                            update={
                                "display_text": new_display,
                                "tts_text": new_tts,
                                "chars": annotate_jyutping(new_display),
                            }
                        )
                    )
                else:
                    converted_queue.append(hydrate_queue_item(item))
            saved = storage.save_workspace(ws.model_copy(update={"queue": converted_queue}))
        return {"queue": [item.model_dump(mode="json") for item in saved.queue]}

    @application.post("/api/queue/split-slashes")
    async def post_queue_split_slashes(
        req: Optional[SplitSlashesRequest] = Body(default=None),
    ) -> dict[str, Any]:
        request = req or SplitSlashesRequest()
        target_ids = set(request.item_ids) if request.item_ids is not None else None
        expanded_count = 0

        async with ws_lock:
            ws = storage.load_workspace()
            expanded_queue: list[QueueItem] = []
            for item in ws.queue:
                should_split = (target_ids is None or item.id in target_ids) and (
                    "/" in item.display_text or "／" in item.display_text
                )
                if should_split:
                    parts = split_slash_examples(item.display_text)
                    if len(parts) > 1:
                        expanded_count += 1
                        for idx, part in enumerate(parts):
                            cleaned = clean_tts_text(part)
                            tts_override = (
                                cleaned if cleaned and cleaned != part else None
                            )
                            expanded_queue.append(
                                QueueItem(
                                    id=item.id if idx == 0 else uuid4().hex[:12],
                                    display_text=part,
                                    tts_text=tts_override,
                                    note=item.note,
                                    source_word=item.source_word,
                                    selected=item.selected,
                                    speed_override=item.speed_override,
                                    repeat_override=item.repeat_override,
                                    chars=annotate_jyutping(part),
                                )
                            )
                        continue
                expanded_queue.append(hydrate_queue_item(item))

            saved = storage.save_workspace(ws.model_copy(update={"queue": expanded_queue}))

        return {
            "queue": [item.model_dump(mode="json") for item in saved.queue],
            "expanded_count": expanded_count,
        }

    @application.post("/api/queue/import")
    async def post_queue_import(req: ImportQueueRequest) -> dict[str, Any]:
        parsed_dicts = parse_manual_import(req.raw_text, split_slashes=req.split_slashes)
        async with ws_lock:
            ws = storage.load_workspace()
            existing_ids = set() if req.mode == "replace" else {item.id for item in ws.queue}
            new_items: list[QueueItem] = []
            for raw in parsed_dicts:
                built = _build_queue_item_from_dict(raw, existing_ids=existing_ids)
                if built is not None:
                    existing_ids.add(built.id)
                    new_items.append(built)

            if req.mode == "replace":
                next_queue = new_items
            else:
                next_queue = [hydrate_queue_item(item) for item in ws.queue] + new_items
            saved = storage.save_workspace(ws.model_copy(update={"queue": next_queue}))

        return {
            "added_count": len(new_items),
            "queue": [item.model_dump(mode="json") for item in saved.queue],
        }

    @application.post("/api/queue/load-sample")
    async def post_queue_load_sample(
        req: Optional[LoadSampleRequest] = Body(default=None),
    ) -> dict[str, Any]:
        request = req or LoadSampleRequest()
        samples = get_starter_sample_items()
        async with ws_lock:
            ws = storage.load_workspace()
            if request.mode == "replace":
                next_queue = samples
            else:
                next_queue = [hydrate_queue_item(item) for item in ws.queue] + samples
            saved = storage.save_workspace(ws.model_copy(update={"queue": next_queue}))
        return {"queue": [item.model_dump(mode="json") for item in saved.queue]}

    # -- AI Chat & Session Management -----------------------------------------

    async def _validate_and_save_chat_uploads(
        cleaned_message: str,
        images: list[StarletteUploadFile],
    ) -> tuple[list[SavedUpload], list[tuple[bytes, str, str]]]:
        if not cleaned_message and not images:
            for upload in images:
                await upload.close()
            raise HTTPException(
                status_code=400,
                detail="Please provide a message or at least one image.",
            )

        if len(images) > MAX_CHAT_IMAGES:
            for upload in images:
                await upload.close()
            raise HTTPException(
                status_code=400,
                detail=f"Too many images uploaded: maximum {MAX_CHAT_IMAGES} images per request.",
            )

        saved_uploads: list[SavedUpload] = []
        image_tuples: list[tuple[bytes, str, str]] = []
        total_bytes = 0
        try:
            for upload in images:
                data = await upload.read(MAX_UPLOAD_BYTES + 1)
                if len(data) > MAX_UPLOAD_BYTES:
                    raise UploadTooLargeError(
                        f"Uploaded image exceeds maximum allowed size of {MAX_UPLOAD_BYTES} bytes (15 MB)."
                    )
                total_bytes += len(data)
                if total_bytes > MAX_TOTAL_UPLOAD_BYTES:
                    raise UploadTooLargeError(
                        f"Total uploaded image size exceeds maximum allowed {MAX_TOTAL_UPLOAD_BYTES} bytes (30 MB)."
                    )
                saved = storage.save_upload(
                    data=data,
                    original_filename=upload.filename,
                    content_type=upload.content_type,
                )
                saved_uploads.append(saved)
                image_tuples.append((data, saved.filename, saved.media_type))
        except UploadTooLargeError as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except (UploadValidationError, InvalidPathError) as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            for upload in images:
                await upload.close()
        return saved_uploads, image_tuples

    @application.post("/api/chat")
    async def post_chat(request: Request) -> dict[str, Any]:
        async with ws_lock:
            if reset_in_progress:
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )

        cleaned_message, images, fresh_session, all_uploads = await _parse_chat_multipart_form(
            request
        )
        try:
            saved_uploads, image_tuples = await _validate_and_save_chat_uploads(
                cleaned_message,
                images,
            )
        finally:
            for upload in all_uploads:
                await upload.close()

        async with ws_lock:
            if reset_in_progress:
                for item in saved_uploads:
                    item.path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )
            current_ws = storage.load_workspace()
            snapshot_queue = list(current_ws.queue)
            captured_gen = current_ws.session_generation

        try:
            result = await bridge.send_chat_turn(
                cleaned_message,
                image_tuples,
                snapshot_queue,
                fresh_session=fresh_session,
            )
        except VisionBridgeError as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            safe_msg = _scrub_bridge_error(bridge, exc)
            status_code = _vision_http_status(exc, safe_msg)
            raise HTTPException(status_code=status_code, detail=safe_msg) from exc
        except Exception as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            safe_msg = _scrub_bridge_error(bridge, exc)
            raise HTTPException(
                status_code=502,
                detail=f"AI chat failed: {safe_msg}",
            ) from exc

        saved_meta = _serialize_saved_uploads(saved_uploads)
        async with ws_lock:
            latest_ws = storage.load_workspace()
            if reset_in_progress or latest_ws.session_generation != captured_gen:
                for item in saved_uploads:
                    item.path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=409,
                    detail="Session was reset while request was in flight; stale result discarded.",
                )
            saved_ws, turn_entry, _already = _apply_completed_chat_result(
                storage,
                result,
                user_message=cleaned_message,
                images_meta=saved_meta,
                secret_scrubber=lambda s: _scrub_bridge_error(bridge, s),
            )

        return {
            "reply": turn_entry["reply"],
            "operation": turn_entry["operation"],
            "applied_summary": turn_entry["applied_summary"],
            "queue": [item.model_dump(mode="json") for item in saved_ws.queue],
            "chat_history": saved_ws.chat_history,
            "session_id": result.session_id,
            "prompt_id": result.prompt_id,
        }

    @application.post("/api/chat/submit")
    async def post_chat_submit(request: Request) -> dict[str, Any]:
        async with ws_lock:
            if reset_in_progress:
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )

        cleaned_message, images, fresh_session, all_uploads = await _parse_chat_multipart_form(
            request
        )
        try:
            saved_uploads, image_tuples = await _validate_and_save_chat_uploads(
                cleaned_message,
                images,
            )
        finally:
            for upload in all_uploads:
                await upload.close()

        async with ws_lock:
            if reset_in_progress:
                for item in saved_uploads:
                    item.path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )
            current_ws = storage.load_workspace()
            snapshot_queue = list(current_ws.queue)
            captured_gen = current_ws.session_generation

        try:
            submitted = await bridge.submit_chat_turn(
                cleaned_message,
                image_tuples,
                snapshot_queue,
                fresh_session=fresh_session,
            )
        except VisionBridgeError as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            safe_msg = _scrub_bridge_error(bridge, exc)
            status_code = _vision_http_status(exc, safe_msg)
            raise HTTPException(status_code=status_code, detail=safe_msg) from exc
        except Exception as exc:
            for item in saved_uploads:
                item.path.unlink(missing_ok=True)
            safe_msg = _scrub_bridge_error(bridge, exc)
            raise HTTPException(
                status_code=502,
                detail=f"AI chat submit failed: {safe_msg}",
            ) from exc

        saved_meta = _serialize_saved_uploads(saved_uploads)
        pending_payload: dict[str, Any] = {
            "prompt_id": submitted.prompt_id,
            "session_id": submitted.session_id,
            "user_message": cleaned_message,
            "images": saved_meta,
            "submitted_at": submitted.submitted_at,
            "fresh_session": bool(fresh_session),
        }
        async with ws_lock:
            ws = storage.load_workspace()
            if reset_in_progress or ws.session_generation != captured_gen:
                for item in saved_uploads:
                    item.path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=409,
                    detail="Session was reset while submitting request.",
                )
            storage.save_workspace(ws.model_copy(update={"pending_chat": pending_payload}))

        return {
            "status": "running",
            "prompt_id": submitted.prompt_id,
            "session_id": submitted.session_id,
            "submitted_at": submitted.submitted_at,
            "images": saved_meta,
            "user_message": cleaned_message,
            "fresh_session": bool(fresh_session),
        }

    @application.get("/api/chat/status/{prompt_id}")
    async def get_chat_status(
        prompt_id: str,
        session_id: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        async with ws_lock:
            if reset_in_progress:
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )
            ws = storage.load_workspace()
            captured_gen = ws.session_generation
            existing_turn = _find_history_turn_by_prompt_id(ws.chat_history, prompt_id)
            if existing_turn is not None:
                if (
                    isinstance(ws.pending_chat, dict)
                    and ws.pending_chat.get("prompt_id") == prompt_id
                ):
                    ws = storage.save_workspace(ws.model_copy(update={"pending_chat": None}))
                return {
                    "status": "completed",
                    "already_applied": True,
                    "reply": existing_turn.get("reply", ""),
                    "operation": existing_turn.get("operation"),
                    "applied_summary": existing_turn.get("applied_summary", ""),
                    "queue": [item.model_dump(mode="json") for item in ws.queue],
                    "chat_history": ws.chat_history,
                    "session_id": str(existing_turn.get("session_id") or session_id or ""),
                    "prompt_id": prompt_id,
                }

            pending = (
                dict(ws.pending_chat)
                if isinstance(ws.pending_chat, dict)
                and ws.pending_chat.get("prompt_id") == prompt_id
                else None
            )

        resolved_session_id = ""
        submitted_at: Optional[str] = None
        if pending and pending.get("session_id"):
            resolved_session_id = str(pending["session_id"]).strip()
            raw_sub = pending.get("submitted_at")
            submitted_at = str(raw_sub) if raw_sub else None
        elif session_id and session_id.strip():
            resolved_session_id = session_id.strip()
        else:
            summary = _get_session_summary(bridge)
            resolved_session_id = str(summary.get("session_id") or "").strip()

        if not resolved_session_id:
            raise HTTPException(
                status_code=404,
                detail=f"No active AI session found for prompt {prompt_id}.",
            )

        try:
            poll_res = await bridge.poll_chat_turn(resolved_session_id, prompt_id)
        except VisionBridgeError as exc:
            safe_msg = _scrub_bridge_error(bridge, exc)
            status_code = _vision_http_status(exc, safe_msg)
            raise HTTPException(status_code=status_code, detail=safe_msg) from exc
        except Exception as exc:
            safe_msg = _scrub_bridge_error(bridge, exc)
            raise HTTPException(
                status_code=502,
                detail=f"AI chat poll failed: {safe_msg}",
            ) from exc

        if poll_res.state in ("queued", "running"):
            return {
                "status": poll_res.state,
                "prompt_id": prompt_id,
                "session_id": resolved_session_id,
                "elapsed_s": _compute_elapsed_s(submitted_at),
                "tool_calls_count": poll_res.tool_calls_count,
                "has_reasoning": poll_res.has_reasoning,
                "assistant_preview": _scrub_bridge_error(bridge, poll_res.assistant_preview),
            }

        if poll_res.state == "completed" and poll_res.result is not None:
            async with ws_lock:
                latest_ws = storage.load_workspace()
                if reset_in_progress or latest_ws.session_generation != captured_gen:
                    return {
                        "status": "not_found",
                        "prompt_id": prompt_id,
                        "session_id": resolved_session_id,
                    }
                matched_pending = (
                    latest_ws.pending_chat
                    if isinstance(latest_ws.pending_chat, dict)
                    and latest_ws.pending_chat.get("prompt_id") == prompt_id
                    else None
                )
                user_msg = (
                    str(matched_pending.get("user_message") or "")
                    if matched_pending
                    else ""
                )
                images_meta = (
                    list(matched_pending.get("images") or [])
                    if matched_pending and isinstance(matched_pending.get("images"), list)
                    else []
                )
                saved_ws, turn_entry, already_applied = _apply_completed_chat_result(
                    storage,
                    poll_res.result,
                    user_message=user_msg,
                    images_meta=images_meta,
                    secret_scrubber=lambda s: _scrub_bridge_error(bridge, s),
                )
            return {
                "status": "completed",
                "already_applied": already_applied,
                "reply": turn_entry["reply"],
                "operation": turn_entry["operation"],
                "applied_summary": turn_entry["applied_summary"],
                "queue": [item.model_dump(mode="json") for item in saved_ws.queue],
                "chat_history": saved_ws.chat_history,
                "session_id": str(turn_entry.get("session_id") or resolved_session_id),
                "prompt_id": prompt_id,
            }

        if poll_res.state == "failed":
            async with ws_lock:
                latest_ws = storage.load_workspace()
                if reset_in_progress or latest_ws.session_generation != captured_gen:
                    return {
                        "status": "not_found",
                        "prompt_id": prompt_id,
                        "session_id": resolved_session_id,
                    }
                if (
                    isinstance(latest_ws.pending_chat, dict)
                    and latest_ws.pending_chat.get("prompt_id") == prompt_id
                ):
                    storage.save_workspace(latest_ws.model_copy(update={"pending_chat": None}))
            safe_err = _scrub_bridge_error(bridge, poll_res.error or "AI request failed.")
            return {
                "status": "failed",
                "prompt_id": prompt_id,
                "session_id": resolved_session_id,
                "error": safe_err,
            }

        async with ws_lock:
            latest_ws = storage.load_workspace()
            if (
                not reset_in_progress
                and latest_ws.session_generation == captured_gen
                and isinstance(latest_ws.pending_chat, dict)
                and latest_ws.pending_chat.get("prompt_id") == prompt_id
            ):
                storage.save_workspace(latest_ws.model_copy(update={"pending_chat": None}))
        return {
            "status": "not_found",
            "prompt_id": prompt_id,
            "session_id": resolved_session_id,
        }

    @application.post("/api/chat/recover")
    async def post_chat_recover() -> dict[str, Any]:
        async with ws_lock:
            if reset_in_progress:
                raise HTTPException(
                    status_code=409,
                    detail="Session reset is in progress; please retry shortly.",
                )
            ws = storage.load_workspace()
            captured_gen = ws.session_generation
            pending = dict(ws.pending_chat) if isinstance(ws.pending_chat, dict) else None

        poll_res: Optional[VisionTurnPollResult] = None
        try:
            if pending and pending.get("session_id") and pending.get("prompt_id"):
                pending_pid = str(pending["prompt_id"])
                candidate = await bridge.poll_chat_turn(
                    str(pending["session_id"]),
                    pending_pid,
                )
                if candidate.state in ("queued", "running"):
                    async with ws_lock:
                        latest_ws = storage.load_workspace()
                    return {
                        "recovered": False,
                        "already_applied": False,
                        "message": "当前 AI 请求仍在后台处理中，尚未完成，请稍候。",
                        "queue": [item.model_dump(mode="json") for item in latest_ws.queue],
                        "chat_history": latest_ws.chat_history,
                    }
                if candidate.state == "failed":
                    async with ws_lock:
                        latest_ws = storage.load_workspace()
                        if (
                            not reset_in_progress
                            and latest_ws.session_generation == captured_gen
                            and isinstance(latest_ws.pending_chat, dict)
                            and latest_ws.pending_chat.get("prompt_id") == pending_pid
                        ):
                            latest_ws = storage.save_workspace(
                                latest_ws.model_copy(update={"pending_chat": None})
                            )
                    safe_err = _scrub_bridge_error(
                        bridge,
                        candidate.error or "AI turn failed.",
                    )
                    return {
                        "recovered": False,
                        "already_applied": False,
                        "message": f"上次 AI 请求执行失败：{safe_err}",
                        "queue": [item.model_dump(mode="json") for item in latest_ws.queue],
                        "chat_history": latest_ws.chat_history,
                    }
                if candidate.state == "completed" and candidate.result is not None:
                    poll_res = candidate
                elif candidate.state == "not_found":
                    async with ws_lock:
                        latest_ws = storage.load_workspace()
                        if (
                            not reset_in_progress
                            and latest_ws.session_generation == captured_gen
                            and isinstance(latest_ws.pending_chat, dict)
                            and latest_ws.pending_chat.get("prompt_id") == pending_pid
                        ):
                            storage.save_workspace(
                                latest_ws.model_copy(update={"pending_chat": None})
                            )
                    poll_res = await bridge.collect_latest_completed_turn()
            else:
                poll_res = await bridge.collect_latest_completed_turn()
        except VisionBridgeError as exc:
            safe_msg = _scrub_bridge_error(bridge, exc)
            status_code = _vision_http_status(exc, safe_msg)
            raise HTTPException(status_code=status_code, detail=safe_msg) from exc
        except Exception as exc:
            safe_msg = _scrub_bridge_error(bridge, exc)
            raise HTTPException(
                status_code=502,
                detail=f"AI chat recovery failed: {safe_msg}",
            ) from exc

        if poll_res is None or poll_res.state != "completed" or poll_res.result is None:
            async with ws_lock:
                latest_ws = storage.load_workspace()
            return {
                "recovered": False,
                "already_applied": False,
                "message": "未在会话中找到可捞回的已完成结果。",
                "queue": [item.model_dump(mode="json") for item in latest_ws.queue],
                "chat_history": latest_ws.chat_history,
            }

        async with ws_lock:
            latest_ws = storage.load_workspace()
            if reset_in_progress or latest_ws.session_generation != captured_gen:
                return {
                    "recovered": False,
                    "already_applied": False,
                    "message": "会话已重置，已丢弃重置前的过期结果。",
                    "queue": [item.model_dump(mode="json") for item in latest_ws.queue],
                    "chat_history": latest_ws.chat_history,
                }
            existing = _find_history_turn_by_prompt_id(
                latest_ws.chat_history,
                poll_res.prompt_id,
            )
            if existing is not None:
                if (
                    isinstance(latest_ws.pending_chat, dict)
                    and latest_ws.pending_chat.get("prompt_id") == poll_res.prompt_id
                ):
                    latest_ws = storage.save_workspace(
                        latest_ws.model_copy(update={"pending_chat": None})
                    )
                return {
                    "recovered": False,
                    "already_applied": True,
                    "message": "最近一次 AI 结果已同步到队列中，无需重复捞回。",
                    "prompt_id": poll_res.prompt_id,
                    "queue": [item.model_dump(mode="json") for item in latest_ws.queue],
                    "chat_history": latest_ws.chat_history,
                }

            matched_pending = (
                latest_ws.pending_chat
                if isinstance(latest_ws.pending_chat, dict)
                and latest_ws.pending_chat.get("prompt_id") == poll_res.prompt_id
                else None
            )
            user_msg = (
                str(matched_pending.get("user_message") or "")
                if matched_pending
                else "（从历史会话捞回的结果）"
            )
            images_meta = (
                list(matched_pending.get("images") or [])
                if matched_pending and isinstance(matched_pending.get("images"), list)
                else []
            )
            saved_ws, turn_entry, _already = _apply_completed_chat_result(
                storage,
                poll_res.result,
                user_message=user_msg,
                images_meta=images_meta,
                secret_scrubber=lambda s: _scrub_bridge_error(bridge, s),
            )

        return {
            "recovered": True,
            "already_applied": False,
            "prompt_id": poll_res.prompt_id,
            "session_id": poll_res.session_id,
            "reply": turn_entry["reply"],
            "operation": turn_entry["operation"],
            "applied_summary": turn_entry["applied_summary"],
            "queue": [item.model_dump(mode="json") for item in saved_ws.queue],
            "chat_history": saved_ws.chat_history,
        }

    @application.post("/api/chat/undo")
    async def post_chat_undo() -> dict[str, Any]:
        async with ws_lock:
            ws = storage.load_workspace()
            history = [dict(entry) for entry in ws.chat_history]
            target_idx: Optional[int] = None
            for idx in range(len(history) - 1, -1, -1):
                entry = history[idx]
                if (
                    entry.get("mutated") is True
                    and not entry.get("undone")
                    and isinstance(entry.get("previous_queue"), list)
                ):
                    target_idx = idx
                    break

            if target_idx is None:
                raise HTTPException(
                    status_code=400,
                    detail="No chat queue mutation available to undo.",
                )

            target = history[target_idx]
            restored_queue = [
                hydrate_queue_item(QueueItem.model_validate(item_dict))
                for item_dict in target["previous_queue"]
            ]
            target["undone"] = True
            target["undone_at"] = utc_now_iso()
            history[target_idx] = target

            saved_ws = storage.save_workspace(
                ws.model_copy(
                    update={
                        "queue": restored_queue,
                        "chat_history": history,
                    }
                )
            )

        return {
            "ok": True,
            "undone_turn_id": target.get("id"),
            "queue": [item.model_dump(mode="json") for item in saved_ws.queue],
            "chat_history": saved_ws.chat_history,
        }

    @application.post("/api/session/reset")
    async def post_session_reset() -> dict[str, Any]:
        nonlocal reset_in_progress
        async with reset_lock:
            reset_warning: Optional[str] = None
            initial_saved = False
            try:
                async with ws_lock:
                    reset_in_progress = True
                    ws = storage.load_workspace()
                    storage.save_workspace(
                        ws.model_copy(
                            update={
                                "chat_history": [],
                                "pending_chat": None,
                                "session_generation": ws.session_generation + 1,
                            }
                        )
                    )
                    initial_saved = True

                try:
                    await bridge.reset_session()
                except Exception as exc:
                    reset_warning = _scrub_bridge_error(bridge, exc)
                    session_file = getattr(bridge, "session_file", None)
                    if isinstance(session_file, Path):
                        session_file.unlink(missing_ok=True)
            finally:
                async with ws_lock:
                    try:
                        if initial_saved:
                            ws_after = storage.load_workspace()
                            storage.save_workspace(
                                ws_after.model_copy(
                                    update={
                                        "chat_history": [],
                                        "pending_chat": None,
                                        "session_generation": ws_after.session_generation + 1,
                                    }
                                )
                            )
                    finally:
                        reset_in_progress = False

            session_summary = _get_session_summary(bridge)
            if reset_warning:
                session_summary = {**session_summary, "warning": reset_warning}
            return {"ok": True, "session": session_summary}

    # -- TTS Audition & Generation Jobs ---------------------------------------

    @application.post("/api/tts/audition")
    async def post_tts_audition(req: AuditionRequest) -> dict[str, Any]:
        display_text = (req.display_text or "").strip()
        if not display_text:
            raise HTTPException(status_code=400, detail="display_text must not be empty.")
        eff_tts = (
            req.tts_text.strip()
            if req.tts_text and req.tts_text.strip()
            else clean_tts_text(display_text)
        )
        if not eff_tts:
            raise HTTPException(status_code=400, detail="Effective tts_text must not be empty.")

        async with ws_lock:
            ws = storage.load_workspace()
        voice = req.voice or ws.policy.voice
        speed = req.speed or ws.policy.speed

        try:
            clip = await tts.synthesize(tts_text=eff_tts, voice=voice, rate=speed)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"TTS synthesis failed: {exc}") from exc

        annotations = annotate_jyutping(display_text)
        chars = align_word_boundaries_to_display(
            display_text=display_text,
            tts_text=eff_tts,
            boundaries=clip.boundaries,
            duration_ms=clip.duration_ms,
            annotations=annotations,
        )
        audio_bytes = await asyncio.to_thread(clip.audio_path.read_bytes)
        audio_b64 = base64.b64encode(audio_bytes).decode("ascii")

        return {
            "audio_base64": audio_b64,
            "media_type": "audio/mpeg",
            "duration_ms": clip.duration_ms,
            "cache_hit": clip.cache_hit,
            "chars": [ct.model_dump(mode="json") for ct in chars],
        }

    @application.post("/api/generate")
    async def post_generate(
        req: Optional[GenerateRequest] = Body(default=None),
    ) -> dict[str, Any]:
        request = req or GenerateRequest()
        async with ws_lock:
            ws = storage.load_workspace()

        selected_items = [item for item in ws.queue if item.selected]
        if not selected_items:
            raise HTTPException(
                status_code=400,
                detail="No selected queue items to generate.",
            )

        eff_policy = request.policy or ws.policy
        if request.title is not None and request.title.strip():
            eff_policy = eff_policy.model_copy(update={"title": request.title.strip()})

        job_id = storage.generate_job_id()
        job_dir = storage.create_job_dir(job_id)

        try:
            mp3_path, _timeline_path, timeline = await build_merged_audio_and_timeline(
                ws.queue,
                eff_policy,
                job_dir,
                tts,
            )
            await asyncio.to_thread(
                export_offline_karaoke_html,
                mp3_path,
                timeline,
                job_dir / "karaoke.html",
            )
            mp4_report_dict: Optional[dict[str, Any]] = None
            if request.include_mp4:
                mp4_report = await asyncio.to_thread(
                    export_wechat_mp4,
                    mp3_path,
                    timeline,
                    job_dir / "wechat_karaoke.mp4",
                )
                mp4_report_dict = _serialize_mp4_report(mp4_report)

            record = JobRecord(
                job_id=job_id,
                created_at=utc_now_iso(),
                title=eff_policy.title,
                item_count=len(selected_items),
                total_duration_ms=timeline.total_duration_ms,
                policy=eff_policy,
                files=storage.build_job_files_meta(job_id, job_dir),
                mp4_report=mp4_report_dict,
            )
            storage.save_job(record)
        except ValueError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Mp4ExportError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except Exception as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail=f"Generation failed: {exc}") from exc

        return {
            **record.model_dump(mode="json"),
            "timeline": timeline.model_dump(mode="json"),
        }

    @application.post("/api/jobs/{job_id}/export-mp4")
    async def post_job_export_mp4(job_id: str) -> dict[str, Any]:
        try:
            record = storage.load_job(job_id)
            timeline = storage.load_job_timeline(job_id)
            mp3_path = storage.resolve_artifact_path(job_id, "merged.mp3")
            job_dir = storage.resolve_job_dir(job_id, must_exist=True)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        try:
            mp4_report = await asyncio.to_thread(
                export_wechat_mp4,
                mp3_path,
                timeline,
                job_dir / "wechat_karaoke.mp4",
            )
        except Mp4ExportError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"MP4 export failed: {exc}") from exc

        mp4_report_dict = _serialize_mp4_report(mp4_report)
        updated_record = record.model_copy(
            update={
                "files": storage.build_job_files_meta(job_id, job_dir),
                "mp4_report": mp4_report_dict,
            }
        )
        storage.save_job(updated_record)
        return updated_record.model_dump(mode="json")

    @application.post("/api/jobs/{job_id}/open-folder")
    async def post_job_open_folder(
        job_id: str,
        req: Optional[OpenFolderRequest] = Body(default=None),
    ) -> dict[str, Any]:
        requested_filename = (req.filename or "").strip() if req else ""
        try:
            if requested_filename:
                target_path = storage.resolve_artifact_path(job_id, requested_filename)
            else:
                target_path = storage.resolve_job_dir(job_id, must_exist=True)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        try:
            await asyncio.to_thread(opener, target_path)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to open folder in file explorer: {exc}",
            ) from exc

        return {"ok": True, "path": str(target_path)}

    @application.get("/api/jobs")
    async def get_jobs() -> dict[str, Any]:
        jobs = storage.list_jobs()
        return {"jobs": [record.model_dump(mode="json") for record in jobs]}

    @application.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        try:
            record = storage.load_job(job_id)
            timeline = storage.load_job_timeline(job_id)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        return {
            **record.model_dump(mode="json"),
            "timeline": timeline.model_dump(mode="json"),
        }

    # -- Artifact & Upload Serving ---------------------------------------------

    @application.api_route(
        "/api/download/{job_id}/{download_name:path}",
        methods=["GET", "HEAD"],
    )
    async def download_artifact(
        job_id: str,
        download_name: str,
    ) -> FileResponse:
        try:
            artifact_path, safe_download_name = storage.resolve_download_artifact(
                job_id,
                download_name,
            )
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        media_type = ARTIFACT_MEDIA_TYPES[artifact_path.name]
        return FileResponse(
            path=artifact_path,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{safe_download_name}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @application.api_route(
        "/api/artifacts/{job_id}/{filename:path}",
        methods=["GET", "HEAD"],
    )
    async def get_artifact(
        job_id: str,
        filename: str,
        download: bool = Query(default=False),
    ) -> FileResponse:
        try:
            artifact_path = storage.resolve_artifact_path(job_id, filename)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        media_type = ARTIFACT_MEDIA_TYPES[artifact_path.name]
        headers = {"X-Content-Type-Options": "nosniff"}
        if download:
            return FileResponse(
                path=artifact_path,
                media_type=media_type,
                filename=artifact_path.name,
                headers={**headers, "Cache-Control": "no-store"},
            )
        return FileResponse(path=artifact_path, media_type=media_type, headers=headers)

    @application.get("/api/uploads/{filename:path}")
    async def get_upload(filename: str) -> FileResponse:
        try:
            upload_path = storage.resolve_upload_path(filename)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        media_type = storage.get_upload_media_type(upload_path)
        return FileResponse(
            path=upload_path,
            media_type=media_type,
            headers={"X-Content-Type-Options": "nosniff"},
        )

    # -- Single-URL SPA Static Serving -----------------------------------------

    @application.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        normalized = full_path.lstrip("/")
        if normalized == "api" or normalized.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")

        dist_dir = cfg.project_root / "frontend" / "dist"
        index_html = _resolve_spa_static_file(cfg.project_root, dist_dir, "index.html")
        if index_html is None:
            raise HTTPException(
                status_code=404,
                detail="Frontend dist bundle not found. Run `cd frontend && npm install && npm run build`.",
            )

        static_asset = _resolve_spa_static_file(cfg.project_root, dist_dir, full_path)
        if static_asset is not None:
            return FileResponse(path=static_asset)
        return FileResponse(path=index_html, media_type="text/html; charset=utf-8")

    return application


app = create_app()
