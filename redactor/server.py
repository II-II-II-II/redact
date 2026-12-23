"""Start / stop / check the local model server the redactor talks to.

    redact server start     # no-op if already up; waits until healthy
    redact server stop
    redact server status    # exit status 3 when down

Serves Qwen4-35B-A3B (Unsloth UD-Q4_K_XL) with its vision projector through llama.cpp's
llama-server, on 127.0.0.1 only. Every setting can be overridden in the settings file (see
README.md). To use a server you run yourself, set REDACT_LLM_URL instead; then this is never
called."""
import os, shlex, shutil, subprocess, sys, time, urllib.request

from . import config, plat

DEFAULT_MODEL = os.path.join("~", "models", "Qwen4-35B-A3B-GGUF", "UD-Q4_K_XL", "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf")
EXE = "llama-server.exe" if plat.WIN else "llama-server"


def settings():
    model = os.path.expanduser(os.environ.get("REDACT_MODEL") or DEFAULT_MODEL)
    mmproj = os.environ.get("REDACT_MMPROJ")         # set but empty: no vision
    if mmproj is None:
        mmproj = os.path.join(os.path.dirname(os.path.dirname(model)), "mmproj-F16.gguf")
    return {
        "model": model,
        "mmproj": os.path.expanduser(mmproj) if mmproj else "",
        "port": int(os.environ.get("REDACT_PORT", "8899")),
        # Apple Silicon shares memory between CPU and GPU, so the long context is cheap there.
        # Elsewhere one 32k slot: enough for any request the redactor makes.
        "ctx": os.environ.get("REDACT_CTX") or ("131072" if plat.MAC else "32768"),
        "alias": os.environ.get("REDACT_ALIAS", "qwen4-35b-a3b"),
        "log": os.environ.get("REDACT_SERVER_LOG") or os.path.join(config.LOGS, "llama-server.log"),
    }


def llama_server():
    """The llama-server program: LLAMA_BIN, Homebrew (macOS), the copy setup downloads, PATH."""
    dirs = [os.environ["LLAMA_BIN"]] if os.environ.get("LLAMA_BIN") else []
    if plat.MAC:
        dirs.append("/opt/homebrew/opt/llama.cpp/bin")       # Homebrew's arm64 build has Metal
    dirs.append(os.path.join(config.APP, "vendor", "llama.cpp"))
    for d in dirs:
        p = os.path.join(os.path.expanduser(d), EXE)
        if os.path.isfile(p):
            return p
    return shutil.which("llama-server")


def healthy(port=None):
    port = port or settings()["port"]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            return b'"ok"' in r.read()
    except Exception:
        return False


def _servers(port=None):
    """Running llama-server processes (all, or the one on `port`) as (pid, command line)."""
    import psutil
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (p.info["name"] or "").lower()
            cmd = p.info["cmdline"] or []
            if not (name.startswith("llama-server") or (cmd and os.path.basename(cmd[0]).lower().startswith("llama-server"))):
                continue
            if port is not None and not any((a == "--port" and i + 1 < len(cmd) and cmd[i + 1] == str(port)) or a == f"--port={port}"
                                            for i, a in enumerate(cmd)):
                continue
            out.append((p.info["pid"], " ".join(cmd)))
        except (psutil.Error, OSError):
            continue
    return out


def _supports(exe, word):
    try:
        r = plat.run([exe, "--help"], capture_output=True, text=True, timeout=30, errors="replace")
        return word in (r.stdout + r.stderr)
    except (OSError, subprocess.SubprocessError):
        return False


def _unload_ollama(log):
    """Ollama models reload on their next request, so unloading them only costs a reload."""
    if not shutil.which("ollama"):
        return
    try:
        r = plat.run(["ollama", "ps"], capture_output=True, text=True, timeout=20)
        for ln in r.stdout.splitlines()[1:]:
            if ln.split():
                log(f"unloading ollama model {ln.split()[0]} to free memory")
                plat.run(["ollama", "stop", ln.split()[0]], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def _tail(path, n=5):
    try:
        return "\n".join(open(path, encoding="utf-8", errors="replace").read().splitlines()[-n:])
    except OSError:
        return ""


def start(log=lambda m: print(m, file=sys.stderr, flush=True)):
    s = settings()
    if healthy(s["port"]):
        return
    exe = llama_server()
    if not exe:
        raise RuntimeError("llama-server not found: run setup again, or set LLAMA_BIN (see README.md)")
    if not os.path.isfile(s["model"]):
        raise RuntimeError(f"model not found: {s['model']} (see README.md, 'Install')")
    # Already starting (the folder watcher and a right-click at once): wait for it.
    if _servers(s["port"]):
        log(f"llama-server on port {s['port']} is starting; waiting...")
        for _ in range(150):
            if healthy(s["port"]):
                return
            if not _servers(s["port"]):
                break
            time.sleep(2)
    # One model server at a time: two big models swap memory, and swapping has produced
    # corrupted output. A different llama-server is the user's to stop.
    others = _servers()
    if others:
        raise RuntimeError("another llama-server is running (stop it first: redact server stop, or end it):\n"
                           + "\n".join(f"  {pid} {cmd[:160]}" for pid, cmd in others))
    _unload_ollama(log)
    args = [exe, "-m", s["model"], "--alias", s["alias"]]
    if s["mmproj"] and os.path.isfile(s["mmproj"]):
        args += ["--mmproj", s["mmproj"]]
    if plat.MAC:
        # Per-layer embeddings on the CPU and lazy mmap keep the big tables out of GPU memory.
        args += ["-ngl", "99", "-lm", "mmap", "-lzm", "on", "-ot", "per_layer_token_embd=CPU"]
    else:
        # Discrete GPUs vary: llama.cpp's --fit (on by default) places as many layers and
        # experts on the GPU as fit, the rest on the CPU.
        args += ["--parallel", os.environ.get("REDACT_PARALLEL", "1")]
    spec = []
    if _supports(exe, "draft-mtp"):
        # MTP speculative decoding: about +34% speed, identical output at temperature 0. Only
        # models with MTP layers have it (Qwen4 does); others are started again without.
        spec = ["--spec-type", "draft-mtp", "--spec-draft-n-max", "2"]
    # --reasoning off: no hidden thinking tokens unless a request asks for them.
    rest = ["--reasoning", "off", "--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0.0",
            "-c", str(s["ctx"]), "--port", str(s["port"]), "--host", "127.0.0.1"]
    rest += shlex.split(os.environ.get("REDACT_SERVER_ARGS", ""), posix=not plat.WIN)
    os.makedirs(os.path.dirname(s["log"]) or ".", exist_ok=True)
    log(f"starting llama-server on 127.0.0.1:{s['port']} (log: {s['log']})...")
    err, logged = _launch(args + spec + rest, s)
    if err and spec and "MTP" in logged:
        log("this model has no MTP layers; starting without speculative decoding")
        err, logged = _launch(args + rest, s)
    if err:
        raise RuntimeError(err)
    log("ready")


def _launch(args, s):
    """Start llama-server and wait until it answers: (None, "") when healthy, else (what went
    wrong, what it logged this time)."""
    start = os.path.getsize(s["log"]) if os.path.exists(s["log"]) else 0
    p = plat.spawn(args, log_path=s["log"])
    for _ in range(150):
        if healthy(s["port"]):
            return None, ""
        if p.poll() is not None:
            try:
                with open(s["log"], encoding="utf-8", errors="replace") as f:
                    f.seek(start)
                    logged = f.read()
            except OSError:
                logged = ""
            return "llama-server exited:\n" + "\n".join(logged.splitlines()[-6:]), logged
        time.sleep(2)
    return f"llama-server did not become healthy in 300s; see {s['log']}", ""


def stop(log=lambda m: print(m, file=sys.stderr, flush=True)):
    import psutil
    procs = []
    for pid, _ in _servers(settings()["port"]):
        try:
            p = psutil.Process(pid)
            p.terminate()
            procs.append(p)
        except psutil.Error:
            pass
    if not procs:
        log("not running")
        return
    gone, alive = psutil.wait_procs(procs, timeout=15)
    for p in alive:
        p.kill()
    log("stopped")


def main(action):
    if action == "start":
        try:
            start()
        except RuntimeError as e:
            print(e, file=sys.stderr)
            return 1
    elif action == "stop":
        stop()
    elif action == "status":
        port = settings()["port"]
        if healthy(port):
            print(f"up on 127.0.0.1:{port}")
        else:
            print("down")
            return 3
    return 0
