"""Environment-driven runtime configuration for Cantonese Oral Studio."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping, Optional

import imageio_ffmpeg

LLMProviderMode = Literal["auto", "openai_compatible", "kimi_local", "offline"]
ResolvedLLMProvider = Literal["openai_compatible", "kimi_local", "offline"]

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
DEFAULT_LLM_TIMEOUT_S = 120.0
MIN_LLM_TIMEOUT_S = 1.0
MAX_LLM_TIMEOUT_S = 1800.0
_VALID_PROVIDER_MODES = {"auto", "openai_compatible", "kimi_local", "offline"}
_DOUBLE_QUOTED_VAL_RE = re.compile(r'^"([^"]*)"(?:\s*(?:#.*)?)?$')
_SINGLE_QUOTED_VAL_RE = re.compile(r"^'([^']*)'(?:\s*(?:#.*)?)?$")
_UNQUOTED_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


def _resolve_project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without external dependencies."""
    if not dotenv_path.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        raw_lines = dotenv_path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 encoding in .env file: {dotenv_path}") from exc
    except OSError:
        return {}
    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = raw_val.strip()
        dq_match = _DOUBLE_QUOTED_VAL_RE.match(val)
        sq_match = _SINGLE_QUOTED_VAL_RE.match(val)
        if dq_match is not None:
            val = dq_match.group(1)
        elif sq_match is not None:
            val = sq_match.group(1)
        else:
            val = _UNQUOTED_INLINE_COMMENT_RE.sub("", val).strip()
        values[key] = val
    return values


def _resolve_tts_proxy(env: Mapping[str, str]) -> Optional[str]:
    for key in ("TTS_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = (env.get(key) or "").strip()
        if value:
            return value
    return None


def validate_timeout_s(value: float, *, name: str = "llm_timeout_s") -> float:
    """Validate a finite numeric timeout within [1.0, 1800.0] seconds."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number in [{MIN_LLM_TIMEOUT_S}, {MAX_LLM_TIMEOUT_S}].")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{name} must be a finite number in [{MIN_LLM_TIMEOUT_S}, {MAX_LLM_TIMEOUT_S}]."
        ) from exc
    if not math.isfinite(parsed) or not (MIN_LLM_TIMEOUT_S <= parsed <= MAX_LLM_TIMEOUT_S):
        raise ValueError(
            f"{name} must be finite and between {MIN_LLM_TIMEOUT_S} and {MAX_LLM_TIMEOUT_S} seconds, got {value!r}."
        )
    return parsed


def _parse_timeout(raw: Optional[str], default: float) -> float:
    text = (raw or "").strip()
    if not text:
        return validate_timeout_s(default, name="LLM_TIMEOUT_S")
    try:
        parsed = float(text)
    except ValueError as exc:
        raise ValueError(
            f"LLM_TIMEOUT_S must be a finite number between {MIN_LLM_TIMEOUT_S} and {MAX_LLM_TIMEOUT_S}, got {text!r}."
        ) from exc
    return validate_timeout_s(parsed, name="LLM_TIMEOUT_S")


def _parse_cors_origins(raw: Optional[str]) -> tuple[str, ...]:
    text = (raw or "").strip()
    if not text:
        return ()
    origins: list[str] = []
    for entry in text.split(","):
        cleaned = entry.strip().rstrip("/")
        if cleaned and cleaned not in origins:
            origins.append(cleaned)
    return tuple(origins)


def get_ffmpeg_exe() -> str:
    """Resolve the bundled imageio-ffmpeg executable path."""
    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass(frozen=True)
class Settings:
    """Env-driven settings without hardcoded machine paths or embedded secrets."""

    project_root: Path = field(default_factory=_resolve_project_root)
    data_dir: Path = field(default_factory=lambda: _resolve_project_root() / ".data")
    llm_provider: LLMProviderMode = "auto"
    llm_base_url: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = DEFAULT_LLM_MODEL
    llm_timeout_s: float = DEFAULT_LLM_TIMEOUT_S
    kimi_base_url: str = ""
    kimi_token_file: Optional[Path] = None
    tts_proxy: Optional[str] = None
    cors_allow_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_timeout_s(self.llm_timeout_s, name="llm_timeout_s")

    @classmethod
    def from_env(
        cls,
        env: Optional[Mapping[str, str]] = None,
        *,
        dotenv_path: Optional[Path] = None,
    ) -> "Settings":
        root = _resolve_project_root()
        if env is None:
            merged: dict[str, str] = _parse_dotenv(dotenv_path or (root / ".env"))
            merged.update(os.environ)
            source: Mapping[str, str] = merged
        else:
            source = env

        raw_data_dir = (source.get("DATA_DIR") or "").strip()
        data_dir = Path(raw_data_dir).expanduser() if raw_data_dir else root / ".data"

        raw_provider = (source.get("LLM_PROVIDER") or "auto").strip().lower()
        if raw_provider not in _VALID_PROVIDER_MODES:
            raw_provider = "auto"
        llm_provider: LLMProviderMode = raw_provider  # type: ignore[assignment]

        llm_api_key = (source.get("LLM_API_KEY") or "").strip()
        raw_llm_base = (source.get("LLM_BASE_URL") or "").strip().rstrip("/")
        llm_base_url = raw_llm_base
        if not llm_base_url and (llm_api_key or llm_provider == "openai_compatible"):
            llm_base_url = DEFAULT_OPENAI_BASE_URL

        llm_model = (source.get("LLM_MODEL") or "").strip() or DEFAULT_LLM_MODEL
        llm_timeout_s = _parse_timeout(source.get("LLM_TIMEOUT_S"), DEFAULT_LLM_TIMEOUT_S)

        kimi_base_url = (source.get("KIMI_BASE_URL") or "").strip().rstrip("/")
        raw_kimi_token_file = (source.get("KIMI_TOKEN_FILE") or "").strip()
        kimi_token_file = (
            Path(raw_kimi_token_file).expanduser() if raw_kimi_token_file else None
        )

        tts_proxy = _resolve_tts_proxy(source)
        cors_allow_origins = _parse_cors_origins(source.get("CORS_ALLOW_ORIGINS"))
        return cls(
            project_root=root,
            data_dir=data_dir,
            llm_provider=llm_provider,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
            llm_timeout_s=llm_timeout_s,
            kimi_base_url=kimi_base_url,
            kimi_token_file=kimi_token_file,
            tts_proxy=tts_proxy,
            cors_allow_origins=cors_allow_origins,
        )

    @property
    def resolved_llm_provider(self) -> ResolvedLLMProvider:
        """Resolve effective provider from LLM_PROVIDER + available env credentials."""
        if self.llm_provider != "auto":
            return self.llm_provider
        if self.llm_api_key or self.llm_base_url:
            return "openai_compatible"
        if self.kimi_base_url and self.kimi_token_file is not None:
            return "kimi_local"
        return "offline"

    @property
    def tts_cache_dir(self) -> Path:
        return self.data_dir / "tts_cache"

    @staticmethod
    def get_ffmpeg_exe() -> str:
        """Resolve the bundled imageio-ffmpeg executable path."""
        return get_ffmpeg_exe()


def get_settings() -> Settings:
    """Return fresh Settings loaded from the current process environment and optional .env."""
    return Settings.from_env()
