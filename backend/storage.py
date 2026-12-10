"""Atomic persistent workspace, upload, and job artifact storage under settings.data_dir."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import struct
import sys
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from .config import Settings, get_settings
from .jyutping import annotate_jyutping, clean_tts_text
from .models import KaraokeTimeline, PolicyConfig, QueueItem

MAX_UPLOAD_BYTES: int = 15 * 1024 * 1024  # 15 MB per image
MAX_CHAT_IMAGES: int = 10
MAX_TOTAL_UPLOAD_BYTES: int = 30 * 1024 * 1024  # 30 MB aggregate per request
MAX_IMAGE_PIXELS: int = 40_000_000

ALLOWED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif"}
)
ALLOWED_IMAGE_MIME_TYPES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
EXT_TO_IMAGE_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_PIL_FORMAT_TO_EXTS: dict[str, frozenset[str]] = {
    "JPEG": frozenset({".jpg", ".jpeg"}),
    "PNG": frozenset({".png"}),
    "WEBP": frozenset({".webp"}),
    "GIF": frozenset({".gif"}),
}
_PIL_FORMAT_TO_MIME: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}
_DARWIN_SYSTEM_SYMLINK_ANCESTORS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})

ALLOWED_ARTIFACTS: frozenset[str] = frozenset(
    {"merged.mp3", "timeline.json", "karaoke.html", "wechat_karaoke.mp4"}
)
ARTIFACT_MEDIA_TYPES: dict[str, str] = {
    "merged.mp3": "audio/mpeg",
    "timeline.json": "application/json",
    "karaoke.html": "text/html; charset=utf-8",
    "wechat_karaoke.mp4": "video/mp4",
}

JOB_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_SAFE_UPLOAD_FILENAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")

_STARTER_SAMPLE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("早晨！今日天氣好好，不如去飲茶吖？", "早上好！今天天气很好，不如去喝茶吧？", "早晨 / 飲茶"),
    ("你今日开会要唔要 OT 呀？", "你今天开会要不要加班呀？", "開會 / OT"),
    ("唔好急，慢慢嚟！/咪急，慢慢嚟！", "别着急，慢慢来！/别急，慢慢来！", "唔好 / 咪"),
    ("呢/嗰杯凍檸茶幾好飲。", "这/那杯冻柠茶挺好喝。", "呢 / 嗰"),
    ("噉(咁)，我哋聽日再傾啦！", "那（这样），我们明天再聊吧！", "噉(咁) / 傾"),
    ("呢間茶餐廳嘅菠蘿油好正呀！", "这家茶餐厅的菠萝油很棒呀！", "好正"),
    ("請問去地鐵站要行幾耐呀？", "请问去地铁站要走多久呀？", "幾耐"),
    ("唔使唔該，慢慢行！", "不用客气，慢走！", "唔使唔該"),
)


class StorageError(RuntimeError):
    """Base error for persistent storage failures."""


class InvalidPathError(ValueError):
    """Raised when a job ID, upload filename, or artifact name fails safety validation."""


class UploadValidationError(ValueError):
    """Raised when an uploaded image fails type, extension, or emptiness checks."""


class UploadTooLargeError(UploadValidationError):
    """Raised when an uploaded image exceeds MAX_UPLOAD_BYTES (15 MB)."""


def _is_symlink_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink or a Windows reparse point (e.g. directory junction)."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except OSError:
        return False
    if sys.platform == "win32":
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if attrs & reparse_flag:
            return True
    return False


def _assert_safe_storage_chain(data_dir: Path, *rel_parts: str) -> None:
    """Validate data_dir, its existing ancestors, and every component down to target against symlinks/junctions."""
    # Check existing ancestors of data_dir (skipping macOS standard root symlinks)
    ancestors = list(reversed(data_dir.parents))
    for anc in ancestors:
        if sys.platform == "darwin" and str(anc) in _DARWIN_SYSTEM_SYMLINK_ANCESTORS:
            continue
        if _is_symlink_or_reparse(anc):
            raise InvalidPathError(f"Storage ancestor path cannot be a symlink or junction: {anc.name}")

    if _is_symlink_or_reparse(data_dir):
        raise InvalidPathError("Storage data_dir cannot be a symlink or junction.")

    cur = data_dir
    for part in rel_parts:
        cur = cur / part
        if _is_symlink_or_reparse(cur):
            raise InvalidPathError(f"Symlinks and junctions are not permitted in storage path: {part}")


def _verify_image_bytes(
    data: bytes,
    declared_ext: str,
    declared_mime: str,
) -> str:
    """Decode and verify image bytes via Pillow, enforcing pixel cap and format/extension/MIME match."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            pil_format = (img.format or "").upper()
            if pil_format not in _PIL_FORMAT_TO_EXTS:
                raise UploadValidationError(
                    f"Decoded image format {pil_format or 'unknown'!r} is not supported."
                )
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
                raise UploadValidationError(
                    f"Image dimensions ({width}x{height}) exceed allowed limit ({MAX_IMAGE_PIXELS} pixels)."
                )
            img.verify()

        with Image.open(io.BytesIO(data)) as reopened:
            r_width, r_height = reopened.size
            if r_width <= 0 or r_height <= 0 or (r_width * r_height) > MAX_IMAGE_PIXELS:
                raise UploadValidationError(
                    f"Image dimensions ({r_width}x{r_height}) exceed allowed limit ({MAX_IMAGE_PIXELS} pixels)."
                )
            reopened.load()
    except UploadValidationError:
        raise
    except (
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        zlib.error,
        struct.error,
    ) as exc:
        raise UploadValidationError("Uploaded file is not a valid image.") from exc

    allowed_exts = _PIL_FORMAT_TO_EXTS[pil_format]
    canonical_mime = _PIL_FORMAT_TO_MIME[pil_format]
    if declared_ext not in allowed_exts:
        raise UploadValidationError(
            f"Uploaded image bytes ({pil_format}) do not match file extension {declared_ext!r}."
        )
    if declared_mime:
        norm_mime = "image/jpeg" if declared_mime == "image/jpg" else declared_mime
        if norm_mime != canonical_mime:
            raise UploadValidationError(
                f"Uploaded image bytes ({pil_format}) do not match Content-Type {declared_mime!r}."
            )
    return canonical_mime


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".{target_path.name}.{uuid4().hex}.tmp"
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(target_path, encoded)


class WorkspaceState(BaseModel):
    """Persisted workspace state stored at <data_dir>/workspace.json."""

    queue: list[QueueItem] = Field(default_factory=list)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    chat_history: list[dict[str, Any]] = Field(default_factory=list)
    pending_chat: Optional[dict[str, Any]] = None
    session_generation: int = 0
    updated_at: str = Field(default_factory=utc_now_iso)


class JobArtifactMeta(BaseModel):
    """Metadata and URLs for one allowlisted job output file."""

    filename: str
    url: str
    download_url: str
    clean_download_url: Optional[str] = None
    download_filename: Optional[str] = None
    size_bytes: int = Field(ge=0)
    media_type: str


class JobRecord(BaseModel):
    """Persisted generation job record stored at <data_dir>/jobs/<job_id>/job.json."""

    job_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    title: str = ""
    item_count: int = Field(ge=0)
    total_duration_ms: int = Field(ge=0)
    policy: PolicyConfig
    files: dict[str, JobArtifactMeta] = Field(default_factory=dict)
    mp4_report: Optional[dict[str, Any]] = None


@dataclass(frozen=True)
class SavedUpload:
    """Metadata for a safely persisted uploaded image."""

    filename: str
    path: Path
    media_type: str
    size_bytes: int
    original_name: str

    @property
    def url(self) -> str:
        return f"/api/uploads/{self.filename}"


def validate_job_id(job_id: str) -> str:
    """Validate job_id strictly against /^[A-Za-z0-9_-]{1,64}$/."""
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise InvalidPathError(
            "Invalid job_id: must match ^[A-Za-z0-9_-]{1,64}$."
        )
    return job_id


def validate_artifact_name(filename: str) -> str:
    """Validate artifact filename strictly against the allowlist."""
    if not isinstance(filename, str) or filename not in ALLOWED_ARTIFACTS:
        raise InvalidPathError(
            f"Artifact {filename!r} is not in allowlist {sorted(ALLOWED_ARTIFACTS)}."
        )
    return filename


def build_download_filename(job_id: str, artifact_name: str) -> str:
    """Generate a unique, ASCII-only, extension-preserving download filename for an artifact."""
    valid_id = validate_job_id(job_id)
    valid_name = validate_artifact_name(artifact_name)
    mapping = {
        "wechat_karaoke.mp4": f"cantonese_{valid_id}.mp4",
        "merged.mp3": f"cantonese_{valid_id}.mp3",
        "karaoke.html": f"cantonese_{valid_id}_karaoke.html",
        "timeline.json": f"cantonese_{valid_id}_timeline.json",
    }
    return mapping[valid_name]


def resolve_download_name(job_id: str, download_name: str) -> str:
    """Map an allowlisted clean download filename (or exact artifact name) to its artifact file."""
    valid_id = validate_job_id(job_id)
    if (
        not isinstance(download_name, str)
        or not download_name
        or "\x00" in download_name
        or "/" in download_name
        or "\\" in download_name
        or ".." in download_name
    ):
        raise InvalidPathError(f"Unsafe download filename: {download_name!r}")

    if download_name in ALLOWED_ARTIFACTS:
        return download_name

    reverse_map = {
        build_download_filename(valid_id, artifact_name): artifact_name
        for artifact_name in ALLOWED_ARTIFACTS
    }
    artifact_name = reverse_map.get(download_name)
    if artifact_name is None:
        raise InvalidPathError(
            f"Download filename {download_name!r} is not allowlisted for job {valid_id!r}."
        )
    return artifact_name


def _hydrate_job_record(record: JobRecord) -> JobRecord:
    """Ensure JobRecord.files includes clean_download_url and download_filename."""
    if not record.files or not JOB_ID_RE.fullmatch(record.job_id):
        return record
    updated_files: dict[str, JobArtifactMeta] = {}
    mutated = False
    for name, meta in record.files.items():
        if name in ALLOWED_ARTIFACTS and (
            not meta.download_filename or not meta.clean_download_url
        ):
            dl_name = meta.download_filename or build_download_filename(record.job_id, name)
            clean_url = meta.clean_download_url or f"/api/download/{record.job_id}/{dl_name}"
            updated_files[name] = meta.model_copy(
                update={
                    "download_filename": dl_name,
                    "clean_download_url": clean_url,
                }
            )
            mutated = True
        else:
            updated_files[name] = meta
    if mutated:
        return record.model_copy(update={"files": updated_files})
    return record


def hydrate_queue_item(item: QueueItem) -> QueueItem:
    """Ensure QueueItem has a non-empty id and 1:1 Jyutping annotations."""
    updates: dict[str, Any] = {}
    if not (item.id or "").strip():
        updates["id"] = uuid4().hex[:12]
    if len(item.chars) != len(item.display_text):
        updates["chars"] = annotate_jyutping(item.display_text)
    if updates:
        return item.model_copy(update=updates)
    return item


def get_starter_sample_items() -> list[QueueItem]:
    """Return 8 original copyright-free everyday Cantonese sentences showcasing all engine features."""
    items: list[QueueItem] = []
    for display_text, note, source_word in _STARTER_SAMPLE_SPECS:
        cleaned = clean_tts_text(display_text)
        tts_override = cleaned if cleaned and cleaned != display_text else None
        items.append(
            QueueItem(
                display_text=display_text,
                tts_text=tts_override,
                note=note,
                source_word=source_word,
                selected=True,
                chars=annotate_jyutping(display_text),
            )
        )
    return items


class WorkspaceStorage:
    """Atomic file-backed store for workspace state, image uploads, and generated jobs."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings: Settings = settings or get_settings()
        self.data_dir: Path = Path(self.settings.data_dir)

    @property
    def workspace_file(self) -> Path:
        return self.data_dir / "workspace.json"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    def load_workspace(self) -> WorkspaceState:
        """Load workspace.json or initialize cleanly with defaults when missing."""
        _assert_safe_storage_chain(self.data_dir, "workspace.json")
        if not self.workspace_file.exists():
            return WorkspaceState()
        try:
            raw = json.loads(self.workspace_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageError(f"Failed to read workspace.json: {exc}") from exc
        state = WorkspaceState.model_validate(raw)
        hydrated_queue = [hydrate_queue_item(item) for item in state.queue]
        if any(a is not b for a, b in zip(hydrated_queue, state.queue)):
            state = state.model_copy(update={"queue": hydrated_queue})
        return state

    def save_workspace(self, state: WorkspaceState) -> WorkspaceState:
        """Persist workspace.json atomically with refreshed UTC updated_at."""
        _assert_safe_storage_chain(self.data_dir, "workspace.json")
        updated = state.model_copy(update={"updated_at": utc_now_iso()})
        _atomic_write_json(self.workspace_file, updated.model_dump(mode="json"))
        return updated

    def save_upload(
        self,
        data: bytes,
        original_filename: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> SavedUpload:
        """Validate image bytes, extension, MIME type, and size (<= 15 MB), then persist safely."""
        if not data:
            raise UploadValidationError("Uploaded image file is empty.")
        if len(data) > MAX_UPLOAD_BYTES:
            raise UploadTooLargeError(
                f"Uploaded image exceeds maximum allowed size of {MAX_UPLOAD_BYTES} bytes (15 MB)."
            )

        raw_name = (original_filename or "").strip()
        safe_orig_name = Path(raw_name.replace("\\", "/")).name if raw_name else "upload"
        ext = Path(safe_orig_name).suffix.lower()

        raw_ct = (content_type or "").split(";", 1)[0].strip().lower()
        if raw_ct and raw_ct not in ALLOWED_IMAGE_MIME_TYPES:
            raise UploadValidationError(
                f"Unsupported image media type {raw_ct!r}; allowed: "
                f"{sorted(ALLOWED_IMAGE_MIME_TYPES)}."
            )

        if ext:
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise UploadValidationError(
                    f"Unsupported image file extension {ext!r}; allowed: "
                    f"{sorted(ALLOWED_IMAGE_EXTENSIONS)}."
                )
        elif raw_ct:
            ext = ALLOWED_IMAGE_MIME_TYPES[raw_ct]
        else:
            raise UploadValidationError(
                "Uploaded image must specify an allowed image extension or Content-Type."
            )

        if raw_ct:
            norm_ct = "image/jpeg" if raw_ct == "image/jpg" else raw_ct
            if EXT_TO_IMAGE_MIME[ext] != norm_ct:
                raise UploadValidationError(
                    f"File extension {ext!r} does not match Content-Type {raw_ct!r}."
                )

        media_type = _verify_image_bytes(data, ext, raw_ct)

        _assert_safe_storage_chain(self.data_dir, "uploads")
        generated_name = f"{uuid4().hex}{ext}"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        _assert_safe_storage_chain(self.data_dir, "uploads", generated_name)
        target_path = self.uploads_dir / generated_name
        _atomic_write_bytes(target_path, data)

        return SavedUpload(
            filename=generated_name,
            path=target_path,
            media_type=media_type,
            size_bytes=len(data),
            original_name=safe_orig_name,
        )

    def resolve_upload_path(self, filename: str) -> Path:
        """Resolve an uploaded image path safely, rejecting traversal, slashes, and symlinks/junctions."""
        if (
            not isinstance(filename, str)
            or not filename
            or "\x00" in filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or not _SAFE_UPLOAD_FILENAME_RE.fullmatch(filename)
        ):
            raise InvalidPathError(f"Unsafe upload filename: {filename!r}")

        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            raise InvalidPathError(f"Disallowed upload extension: {ext!r}")

        _assert_safe_storage_chain(self.data_dir, "uploads", filename)
        if not self.uploads_dir.exists():
            raise FileNotFoundError(f"Upload not found: {filename}")
        base_resolved = self.uploads_dir.resolve()
        candidate = self.uploads_dir / filename
        if _is_symlink_or_reparse(candidate):
            raise InvalidPathError("Symlinks and junctions are not permitted in uploads.")
        candidate_resolved = candidate.resolve()
        if candidate_resolved.parent != base_resolved:
            raise InvalidPathError("Upload path escapes uploads directory.")
        if not candidate_resolved.is_file():
            raise FileNotFoundError(f"Upload not found: {filename}")
        return candidate_resolved

    def get_upload_media_type(self, path: Path) -> str:
        return EXT_TO_IMAGE_MIME.get(path.suffix.lower(), "application/octet-stream")

    def generate_job_id(self) -> str:
        """Generate a sortable, strictly allowlisted job identifier."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return f"{stamp}_{uuid4().hex[:8]}"

    def create_job_dir(self, job_id: str) -> Path:
        """Create and return <data_dir>/jobs/<job_id> safely."""
        valid_id = validate_job_id(job_id)
        _assert_safe_storage_chain(self.data_dir, "jobs", valid_id)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        job_dir = self.jobs_dir / valid_id
        if _is_symlink_or_reparse(job_dir):
            raise InvalidPathError("Job directory cannot be a symlink or junction.")
        job_dir.mkdir(parents=True, exist_ok=True)
        if job_dir.resolve().parent != self.jobs_dir.resolve():
            raise InvalidPathError("Job directory escapes jobs root.")
        return job_dir

    def resolve_job_dir(self, job_id: str, *, must_exist: bool = True) -> Path:
        """Validate job_id and resolve <data_dir>/jobs/<job_id> safely."""
        valid_id = validate_job_id(job_id)
        _assert_safe_storage_chain(self.data_dir, "jobs", valid_id)
        if not self.jobs_dir.exists():
            if must_exist:
                raise FileNotFoundError(f"Job not found: {valid_id}")
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
        base_resolved = self.jobs_dir.resolve()
        job_dir = self.jobs_dir / valid_id
        if _is_symlink_or_reparse(job_dir):
            raise InvalidPathError("Job directory cannot be a symlink or junction.")
        resolved = job_dir.resolve()
        if resolved.parent != base_resolved:
            raise InvalidPathError("Job directory escapes jobs root.")
        if must_exist and not resolved.is_dir():
            raise FileNotFoundError(f"Job not found: {valid_id}")
        return resolved

    def build_job_files_meta(self, job_id: str, job_dir: Path) -> dict[str, JobArtifactMeta]:
        """Collect allowlisted artifact URLs and file sizes present in job_dir."""
        valid_id = validate_job_id(job_id)
        files: dict[str, JobArtifactMeta] = {}
        for name in ("merged.mp3", "timeline.json", "karaoke.html", "wechat_karaoke.mp4"):
            path = job_dir / name
            if path.is_file() and not _is_symlink_or_reparse(path):
                dl_name = build_download_filename(valid_id, name)
                files[name] = JobArtifactMeta(
                    filename=name,
                    url=f"/api/artifacts/{valid_id}/{name}",
                    download_url=f"/api/artifacts/{valid_id}/{name}?download=1",
                    clean_download_url=f"/api/download/{valid_id}/{dl_name}",
                    download_filename=dl_name,
                    size_bytes=path.stat().st_size,
                    media_type=ARTIFACT_MEDIA_TYPES[name],
                )
        return files

    def save_job(self, record: JobRecord) -> JobRecord:
        """Atomically persist <data_dir>/jobs/<job_id>/job.json."""
        job_dir = self.create_job_dir(record.job_id)
        _assert_safe_storage_chain(self.data_dir, "jobs", record.job_id, "job.json")
        _atomic_write_json(job_dir / "job.json", record.model_dump(mode="json"))
        return record

    def load_job(self, job_id: str) -> JobRecord:
        """Load JobRecord from <data_dir>/jobs/<job_id>/job.json."""
        job_dir = self.resolve_job_dir(job_id, must_exist=True)
        _assert_safe_storage_chain(self.data_dir, "jobs", job_id, "job.json")
        meta_path = job_dir / "job.json"
        if _is_symlink_or_reparse(meta_path):
            raise InvalidPathError("job.json cannot be a symlink or junction.")
        if not meta_path.is_file():
            raise FileNotFoundError(f"Job metadata not found: {job_id}")
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageError(f"Failed to read job.json for {job_id}: {exc}") from exc
        return _hydrate_job_record(JobRecord.model_validate(raw))

    def load_job_timeline(self, job_id: str) -> KaraokeTimeline:
        """Load KaraokeTimeline from <data_dir>/jobs/<job_id>/timeline.json."""
        timeline_path = self.resolve_artifact_path(job_id, "timeline.json")
        try:
            raw = json.loads(timeline_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageError(f"Failed to read timeline.json for {job_id}: {exc}") from exc
        return KaraokeTimeline.model_validate(raw)

    def list_jobs(self) -> list[JobRecord]:
        """List all persisted JobRecords sorted newest-first."""
        _assert_safe_storage_chain(self.data_dir, "jobs")
        if not self.jobs_dir.is_dir():
            return []
        records: list[JobRecord] = []
        for entry in self.jobs_dir.iterdir():
            if _is_symlink_or_reparse(entry) or not entry.is_dir():
                continue
            if not JOB_ID_RE.fullmatch(entry.name):
                continue
            meta_path = entry / "job.json"
            if not meta_path.is_file() or _is_symlink_or_reparse(meta_path):
                continue
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                records.append(_hydrate_job_record(JobRecord.model_validate(raw)))
            except Exception:
                continue
        records.sort(key=lambda r: (r.created_at, r.job_id), reverse=True)
        return records

    def resolve_artifact_path(self, job_id: str, filename: str) -> Path:
        """Resolve an allowlisted artifact file safely, rejecting traversal and symlinks/junctions."""
        valid_name = validate_artifact_name(filename)
        job_dir = self.resolve_job_dir(job_id, must_exist=True)
        _assert_safe_storage_chain(self.data_dir, "jobs", job_id, valid_name)
        target = job_dir / valid_name
        if _is_symlink_or_reparse(target):
            raise InvalidPathError("Artifact symlinks and junctions are not permitted.")
        resolved = target.resolve()
        if resolved.parent != job_dir.resolve():
            raise InvalidPathError("Artifact path escapes job directory.")
        if not resolved.is_file():
            raise FileNotFoundError(f"Artifact not found: {job_id}/{valid_name}")
        return resolved

    def resolve_download_artifact(self, job_id: str, download_name: str) -> tuple[Path, str]:
        """Resolve an allowlisted clean download name to (artifact_path, safe_download_name)."""
        artifact_name = resolve_download_name(job_id, download_name)
        artifact_path = self.resolve_artifact_path(job_id, artifact_name)
        return artifact_path, download_name
