#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${HOST:-127.0.0.1}"
CLI_PORT=""
CLI_PORT_SET="0"
RELOAD_FLAG=""
ALLOW_REMOTE="0"

is_loopback_host() {
  local lower
  lower="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$lower" in
    127.0.0.1|localhost|"::1"|"[::1]")
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

parse_port_strict() {
  local raw="$1"
  local source_label="$2"
  local trimmed="$raw"
  trimmed="${trimmed#"${trimmed%%[![:space:]]*}"}"
  trimmed="${trimmed%"${trimmed##*[![:space:]]}"}"
  if [[ -z "$trimmed" || ! "$trimmed" =~ ^[0-9]+$ ]]; then
    echo "Error: Invalid ${source_label} port '${raw}' (must be a decimal integer 1..65535)." >&2
    exit 1
  fi
  local stripped="${trimmed#"${trimmed%%[!0]*}"}"
  if [[ -z "$stripped" || ${#stripped} -gt 5 ]]; then
    echo "Error: Out-of-range ${source_label} port '${raw}' (must be 1..65535)." >&2
    exit 1
  fi
  local num=$((10#$stripped))
  if (( num < 1 || num > 65535 )); then
    echo "Error: Out-of-range ${source_label} port '${raw}' (must be 1..65535)." >&2
    exit 1
  fi
  printf '%d' "$num"
}

read_dotenv_port() {
  local dotenv_file="$1"
  local found=""
  if [[ ! -f "$dotenv_file" ]]; then
    return 0
  fi
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    local line="${raw_line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    if [[ "$line" == export\ * ]]; then
      line="${line#export }"
      line="${line#"${line%%[![:space:]]*}"}"
    fi
    if [[ "$line" =~ ^PORT[[:space:]]*=[[:space:]]*(.*)$ ]]; then
      local val="${BASH_REMATCH[1]}"
      val="${val#"${val%%[![:space:]]*}"}"
      val="${val%"${val##*[![:space:]]}"}"
      if [[ "$val" =~ ^\"([^\"]*)\"([[:space:]]*#.*)?$ ]]; then
        val="${BASH_REMATCH[1]}"
      elif [[ "$val" =~ ^\'([^\']*)\'([[:space:]]*#.*)?$ ]]; then
        val="${BASH_REMATCH[1]}"
      else
        val="$(printf '%s' "$val" | sed -E 's/[[:blank:]]+#.*$//')"
      fi
      val="${val#"${val%%[![:space:]]*}"}"
      val="${val%"${val##*[![:space:]]}"}"
      if [[ "$val" =~ ^[0-9]+$ ]]; then
        local stripped="${val#"${val%%[!0]*}"}"
        if [[ -n "$stripped" && ${#stripped} -le 5 ]]; then
          local num=$((10#$stripped))
          if (( num >= 1 && num <= 65535 )); then
            found="$num"
          fi
        fi
      fi
    fi
  done < "$dotenv_file"
  printf '%s' "$found"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      if [[ $# -lt 2 ]]; then
        echo "Error: $1 requires a value" >&2
        exit 1
      fi
      HOST="$2"
      shift 2
      ;;
    --port)
      if [[ $# -lt 2 ]]; then
        echo "Error: $1 requires a value" >&2
        exit 1
      fi
      CLI_PORT="$2"
      CLI_PORT_SET="1"
      shift 2
      ;;
    --reload)
      RELOAD_FLAG="--reload"
      shift
      ;;
    --allow-remote)
      ALLOW_REMOTE="1"
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      echo "Usage: ./start.sh [--host 127.0.0.1] [--port 8765] [--reload] [--allow-remote]" >&2
      exit 1
      ;;
  esac
done

HOST="${HOST#"${HOST%%[![:space:]]*}"}"
HOST="${HOST%"${HOST##*[![:space:]]}"}"
if [[ -z "$HOST" ]]; then
  HOST="127.0.0.1"
fi

if ! is_loopback_host "$HOST" && [[ "$ALLOW_REMOTE" != "1" ]]; then
  echo "Error: Refusing to bind to non-loopback host '${HOST}' without explicit --allow-remote flag. Only 127.0.0.1, localhost, and ::1 are allowed by default." >&2
  exit 1
fi

# Exact precedence: CLI --port > process env PORT > .env PORT > 8765
if [[ "$CLI_PORT_SET" == "1" ]]; then
  PORT="$(parse_port_strict "$CLI_PORT" "--port")"
elif [[ -n "${PORT+x}" ]]; then
  PORT="$(parse_port_strict "$PORT" "PORT env")"
else
  DOTENV_PORT="$(read_dotenv_port "$PROJECT_ROOT/.env")"
  if [[ -n "$DOTENV_PORT" ]]; then
    PORT="$DOTENV_PORT"
  else
    PORT="8765"
  fi
fi

BIND_HOST="$HOST"
if [[ "$BIND_HOST" == \[*\] ]]; then
  BIND_HOST="${BIND_HOST#[}"
  BIND_HOST="${BIND_HOST%]}"
fi

BROWSE_HOST="$HOST"
case "$HOST" in
  0.0.0.0|"::"|"[::]")
    BROWSE_HOST="127.0.0.1"
    ;;
esac
if [[ "$BROWSE_HOST" == *:* && "$BROWSE_HOST" != \[*\] ]]; then
  BROWSE_HOST="[${BROWSE_HOST}]"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Error: uv is not installed or not in PATH. Install from https://docs.astral.sh/uv/" >&2
  exit 1
fi

cd "$PROJECT_ROOT"

if [[ ! -d ".venv" ]]; then
  echo "[1/3] Creating Python environment with uv sync..."
  uv sync
fi

if [[ ! -f "frontend/dist/index.html" ]]; then
  if command -v npm >/dev/null 2>&1; then
    echo "[2/3] Building frontend bundle (frontend/dist)..."
    (
      cd frontend
      if [[ ! -d "node_modules" ]]; then
        npm install
      fi
      npm run build
    )
  else
    echo "Warning: frontend/dist is missing and npm was not found. API will run without UI." >&2
  fi
fi

echo "=============================================================="
echo " Cantonese Oral Studio -- Local Cantonese Training Workbench"
echo "=============================================================="
echo "Local URL    : http://${BROWSE_HOST}:${PORT}"
echo "Health Check : http://${BROWSE_HOST}:${PORT}/api/health"
echo ""

if [[ -n "$RELOAD_FLAG" ]]; then
  exec uv run uvicorn backend.app:app --host "$BIND_HOST" --port "$PORT" --reload
else
  exec uv run uvicorn backend.app:app --host "$BIND_HOST" --port "$PORT"
fi
