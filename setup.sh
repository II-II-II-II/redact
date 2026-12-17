#!/bin/bash
# One-time setup: Python environment, the NER model, llama.cpp, the local LLM, then
# `redact install` (folders, folder watcher, Finder Quick Action, the `redact` command).
#
#   ./setup.sh               # asks before the big downloads
#   ./setup.sh --no-install  # everything except `redact install`
#   ./setup.sh --yes         # don't ask
#
# After this the redactor runs offline; this script is the only part that downloads.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
INSTALL=1; YES=0
for a in "$@"; do case "$a" in --no-install) INSTALL=0;; --yes|-y) YES=1;; *) echo "unknown option $a" >&2; exit 2;; esac; done

say() { printf '\n== %s\n' "$*"; }
ask() { [ "$YES" = 1 ] && return 0; [ -t 0 ] || return 1; read -r -p "$1 [y/N] " r; [[ "$r" =~ ^[Yy] ]]; }

[ "$(uname -s)" = Darwin ] || { echo "macOS only (Apple Vision OCR, Finder, launchd)." >&2; exit 1; }
[ "$(uname -m)" = arm64 ] || echo "warning: not Apple Silicon; the local model will be very slow." >&2
RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
[ "$RAM_GB" -ge 48 ] || echo "warning: ${RAM_GB} GB RAM. The default model needs about 36 GB of memory." >&2

say "Python environment (.venv)"
PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "need Python 3.11+ (brew install python@3.13)" >&2; exit 1; }
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
echo "ok ($(.venv/bin/python --version))"

say "NER model (nvidia/gliner-PII, about 2 GB, into the Hugging Face cache)"
HF_HUB_DISABLE_TELEMETRY=1 PYTHONWARNINGS=ignore .venv/bin/python -c \
  'from gliner import GLiNER; GLiNER.from_pretrained("nvidia/gliner-PII"); print("ok")' 2>&1 | grep -v -i warn | tail -1

say "llama.cpp"
if [ -x /opt/homebrew/opt/llama.cpp/bin/llama-server ] || command -v llama-server >/dev/null; then
  echo "ok"
elif command -v brew >/dev/null && ask "Install llama.cpp with Homebrew?"; then
  brew install llama.cpp
else
  echo "missing: install it with  brew install llama.cpp"
fi

say "Local model (Qwen4-35B-A3B UD-Q4_K_XL + vision projector, about 37 GB)"
if [ -f "$HOME/.config/redact/env" ]; then set -a; . "$HOME/.config/redact/env"; set +a; fi
MODEL="${REDACT_MODEL:-$HOME/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf}"
if [ -n "${REDACT_LLM_URL:-}" ]; then
  echo "skipped: REDACT_LLM_URL is set ($REDACT_LLM_URL)"
elif [ -f "$MODEL" ]; then
  echo "ok ($MODEL)"
elif [ -z "${REDACT_MODEL:-}" ] && ask "Download it to ~/models/Qwen4-35B-A3B-GGUF now?"; then
  HF_HUB_DISABLE_TELEMETRY=1 .venv/bin/hf download unsloth/Qwen4-35B-A3B-GGUF \
    UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
    UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf \
    mmproj-F16.gguf --local-dir "$HOME/models/Qwen4-35B-A3B-GGUF"
else
  echo "missing: $MODEL"
  echo "download it later with the command in README.md, or set REDACT_MODEL / REDACT_LLM_URL"
fi

if [ "$INSTALL" = 1 ]; then
  say "redact install"
  ./redact install
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "add ~/.local/bin to your PATH to use the redact command";; esac
fi
echo
echo "Done. Try it: right-click a document in Finder > Quick Actions > Redact."
