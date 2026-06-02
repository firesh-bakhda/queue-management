#!/usr/bin/env bash
# start.sh - Cross-platform app launcher (Linux + Windows Git-Bash/WSL)
#
# Behavior:
# - Uses system uv when available.
# - If uv is missing, downloads a temporary uv binary to an isolated temp dir.
# - Creates .venv with Python 3.12.
# - Syncs dependencies with uv.
# - Runs app.py via: uv run --python 3.12 python app.py

set -euo pipefail

log()  { printf '\033[1;34m[start]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[done]\033[0m  %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m  %s\n' "$*"; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# OneDrive-backed folders can fail on hardlinks (os error 396), so force copies.
export UV_LINK_MODE="copy"

OS="linux"
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) OS="windows" ;;
    Linux) OS="linux" ;;
    Darwin) OS="macos" ;;
esac

UV_BIN=""
UV_BOOTSTRAP_DIR=""
cleanup() {
    if [[ -n "$UV_BOOTSTRAP_DIR" && -d "$UV_BOOTSTRAP_DIR" ]]; then
        rm -rf "$UV_BOOTSTRAP_DIR" || true
    fi
}
trap cleanup EXIT

download_file() {
    local url="$1"
    local out="$2"

    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$url" -o "$out"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$out" "$url"
    else
        die "Neither curl nor wget is available to download uv."
    fi
}

bootstrap_uv() {
    local arch
    arch="$(uname -m)"

    UV_BOOTSTRAP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/uv-bootstrap-XXXXXX")"

    if [[ "$OS" == "linux" || "$OS" == "macos" ]]; then
        local target archive
        if [[ "$OS" == "macos" ]]; then
            case "$arch" in
                x86_64|amd64) target="x86_64-apple-darwin" ;;
                aarch64|arm64) target="aarch64-apple-darwin" ;;
                *) die "Unsupported macOS architecture for uv: $arch" ;;
            esac
        else
         case "$arch" in
             x86_64|amd64) target="x86_64-unknown-linux-gnu" ;;
             aarch64|arm64) target="aarch64-unknown-linux-gnu" ;;
             *) die "Unsupported Linux architecture for uv: $arch" ;;
         esac
        fi

        archive="$UV_BOOTSTRAP_DIR/uv.tar.gz"
        download_file "https://github.com/astral-sh/uv/releases/latest/download/uv-${target}.tar.gz" "$archive"
        tar -xzf "$archive" -C "$UV_BOOTSTRAP_DIR"

        UV_BIN="$(find "$UV_BOOTSTRAP_DIR" -type f -name uv | head -1)"
        [[ -n "$UV_BIN" ]] || die "Failed to locate bootstrapped uv binary."
        chmod +x "$UV_BIN" || true
    elif [[ "$OS" == "windows" ]]; then
        local target archive
        case "$arch" in
            x86_64|amd64) target="x86_64-pc-windows-msvc" ;;
            aarch64|arm64) target="aarch64-pc-windows-msvc" ;;
            *) die "Unsupported Windows architecture for uv: $arch" ;;
        esac

        archive="$UV_BOOTSTRAP_DIR/uv.zip"
        download_file "https://github.com/astral-sh/uv/releases/latest/download/uv-${target}.zip" "$archive"

        if command -v unzip >/dev/null 2>&1; then
            unzip -q "$archive" -d "$UV_BOOTSTRAP_DIR"
        elif command -v powershell.exe >/dev/null 2>&1; then
            powershell.exe -NoProfile -Command "Expand-Archive -Path '$(cygpath -w "$archive")' -DestinationPath '$(cygpath -w "$UV_BOOTSTRAP_DIR")' -Force" >/dev/null
        else
            die "Cannot extract uv zip (need unzip or powershell.exe)."
        fi

        UV_BIN="$(find "$UV_BOOTSTRAP_DIR" -type f -name uv.exe | head -1)"
        [[ -n "$UV_BIN" ]] || die "Failed to locate bootstrapped uv.exe."
    else
        die "Unsupported OS for uv bootstrap: $OS"
    fi

    ok "Using temporary uv: $UV_BIN"
}

ensure_uv() {
    if command -v uv >/dev/null 2>&1; then
        UV_BIN="$(command -v uv)"
        ok "Using system uv: $UV_BIN"
    else
        warn "uv not found on PATH. Downloading temporary uv..."
        bootstrap_uv
    fi
}

ensure_uv

VENV_DIR="$SCRIPT_DIR/.venv"
if [[ "$OS" == "windows" ]]; then
    VENV_PY="$VENV_DIR/Scripts/python.exe"
else
    VENV_PY="$VENV_DIR/bin/python"
fi

if [[ -f "$VENV_PY" ]]; then
    log "Using existing virtual environment: $VENV_DIR"
else
    log "Creating .venv with Python 3.12..."
    "$UV_BIN" venv --python 3.12 "$VENV_DIR"
fi

[[ -f "$VENV_PY" ]] || die "Python binary not found in venv: $VENV_PY"

log "Syncing dependencies from pyproject.toml..."
"$UV_BIN" sync --no-dev --python "$VENV_PY"

# Some mirrored indexes/lock combinations can miss this transitive package.
"$UV_BIN" pip install --python "$VENV_PY" typing-extensions

ok "Starting app with uv run (Python 3.12)..."
exec "$UV_BIN" run --python 3.12 python app.py
