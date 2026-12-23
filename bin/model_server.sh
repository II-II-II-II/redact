#!/bin/bash
# Start / stop / check the local model server. Kept for old instructions and scripts: the
# server is managed by `redact server start|stop|status` (redactor/server.py) everywhere now.
exec "$(cd "$(dirname "$0")/.." && pwd)/redact" server "${1:-status}"
