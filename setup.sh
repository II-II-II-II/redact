#!/bin/bash
# One-time setup on macOS and Linux (Windows: setup.ps1). The work is in bootstrap.py:
#
#   ./setup.sh               # asks before the big downloads
#   ./setup.sh --no-install  # everything except `redact install`
#   ./setup.sh --yes         # don't ask
#   ./setup.sh --help        # all options
set -euo pipefail
cd "$(dirname "$0")"
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    exec "$c" bootstrap.py "$@"
  fi
done
echo "need Python 3.11+ (macOS: brew install python@3.13; Ubuntu/Debian: sudo apt install python3 python3-venv)" >&2
exit 1
