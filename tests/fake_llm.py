#!/usr/bin/env python3
"""A stand-in for llama-server in tests that check the plumbing, not the model: /health
says ok, and every chat request gets the smallest reply its JSON schema allows (empty
lists), so detection is down to the patterns and GLiNER.

    python tests/fake_llm.py [PORT]      # or: start(port=0) from a test -> base URL"""
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def minimal(schema):
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "object":
        return {k: minimal(v) for k, v in schema.get("properties", {}).items()}
    return {"array": [], "string": "", "integer": 0, "number": 0, "boolean": False}.get(t)


class Handler(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"status": "ok"} if self.path.startswith("/health") else {"error": "not found"}, 200 if self.path.startswith("/health") else 404)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        schema = ((req.get("response_format") or {}).get("json_schema") or {}).get("schema")
        content = json.dumps(minimal(schema)) if schema else "OK"
        self._send({"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})

    def log_message(self, *a):
        pass


def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8899), Handler)
    print(f"fake model server on http://127.0.0.1:{srv.server_address[1]}", flush=True)
    srv.serve_forever()
