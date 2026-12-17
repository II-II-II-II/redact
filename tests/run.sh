#!/bin/bash
# Run the end-to-end test with the same environment as the `redact` command.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONWARNINGS=ignore TOKENIZERS_PARALLELISM=false HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/redact/env"
if [ -f "$CONF" ]; then set -a; . "$CONF"; set +a; fi
exec "$ROOT/.venv/bin/python" "$ROOT/tests/e2e.py" "$@"
