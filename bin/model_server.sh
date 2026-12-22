#!/bin/bash
# Start / stop / check the local model server the redactor talks to.
#
#   bin/model_server.sh start     # no-op if already up; waits until healthy
#   bin/model_server.sh stop
#   bin/model_server.sh status
#
# Serves Qwen4-35B-A3B (Unsloth UD-Q4_K_XL) with its vision projector through llama.cpp's
# llama-server, on 127.0.0.1 only. Every setting can be overridden in ~/.config/redact/env
# (see README.md). To use a server you run yourself, set REDACT_LLM_URL instead; then this
# script is never called.
set -euo pipefail

LLAMA_BIN="${LLAMA_BIN:-/opt/homebrew/opt/llama.cpp/bin}"   # Homebrew's arm64 build has Metal
[ -x "$LLAMA_BIN/llama-server" ] || LLAMA_BIN="$(dirname "$(command -v llama-server || echo /missing/llama-server)")"
MODEL="${REDACT_MODEL:-$HOME/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf}"
MMPROJ="${REDACT_MMPROJ-$(dirname "$(dirname "$MODEL")")/mmproj-F16.gguf}"   # empty = no vision
PORT="${REDACT_PORT:-8899}"
CTX="${REDACT_CTX:-131072}"
ALIAS="${REDACT_ALIAS:-qwen4-35b-a3b}"
LOG="${REDACT_SERVER_LOG:-/tmp/redact_llama_server.log}"
VISION=(); [ -n "$MMPROJ" ] && [ -f "$MMPROJ" ] && VISION=(--mmproj "$MMPROJ")

healthy() { curl -s -m 2 "http://127.0.0.1:${PORT}/health" 2>/dev/null | grep -q '"ok"'; }

case "${1:-status}" in
  start)
    healthy && exit 0
    [ -x "$LLAMA_BIN/llama-server" ] || { echo "llama-server not found: brew install llama.cpp" >&2; exit 1; }
    [ -f "$MODEL" ] || { echo "model not found: $MODEL (see README.md, 'Install')" >&2; exit 1; }
    # Already starting (the folder watcher and a Finder action at once): wait for it.
    if pgrep -f "llama-server.*--port ${PORT}" >/dev/null; then
      echo "llama-server on port ${PORT} is starting; waiting..." >&2
      for _ in $(seq 1 150); do
        healthy && exit 0
        pgrep -f "llama-server.*--port ${PORT}" >/dev/null || break
        sleep 2
      done
    fi
    # One model server at a time: two big models swap memory, and swapping has produced
    # corrupted output. A different llama-server is the user's to stop.
    if pgrep -f "llama-server" >/dev/null; then
      echo "another llama-server is running (pkill -f llama-server to stop it):" >&2
      pgrep -fl "llama-server" | cut -c1-160 >&2
      exit 1
    fi
    # Ollama models reload on their next request, so unloading them only costs a reload.
    if command -v ollama >/dev/null && ollama ps 2>/dev/null | tail -n +2 | grep -q .; then
      ollama ps 2>/dev/null | tail -n +2 | awk '{print $1}' | while read -r m; do
        echo "unloading ollama model $m to free memory" >&2
        ollama stop "$m" >/dev/null 2>&1 || true
      done
    fi
    # MTP speculative decoding: about +34% speed, identical output at temperature 0.
    # --reasoning off: no hidden thinking tokens unless a request asks for them.
    # Per-layer embeddings on the CPU and lazy mmap keep the big tables out of GPU memory.
    nohup "$LLAMA_BIN/llama-server" -m "$MODEL" --alias "$ALIAS" \
      -ngl 99 -lm mmap -lzm on -ot "per_layer_token_embd=CPU" ${VISION[@]+"${VISION[@]}"} \
      --spec-type draft-mtp --spec-draft-n-max 2 \
      --reasoning off \
      --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0 \
      -c "$CTX" --port "$PORT" --host 127.0.0.1 \
      > "$LOG" 2>&1 &
    echo "starting llama-server on 127.0.0.1:${PORT} (log: $LOG)..." >&2
    for _ in $(seq 1 150); do
      healthy && { echo "ready" >&2; exit 0; }
      pgrep -f "llama-server" >/dev/null || { echo "llama-server exited:" >&2; tail -5 "$LOG" >&2; exit 1; }
      sleep 2
    done
    echo "llama-server did not become healthy in 300s; see $LOG" >&2
    exit 1
    ;;
  stop)
    pkill -f "llama-server.*--port ${PORT}" && echo "stopped" >&2 || echo "not running" >&2
    ;;
  status)
    if healthy; then echo "up on 127.0.0.1:${PORT}"; else echo "down"; exit 3; fi
    ;;
  *)
    echo "usage: $0 start|stop|status" >&2; exit 2 ;;
esac
