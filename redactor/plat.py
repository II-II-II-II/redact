"""What differs between macOS, Linux and Windows, in one place: the settings file, helper
programs started without a console window, processes that outlive the redactor (the model
server, the folder watcher), and file locks."""
import os, shutil, subprocess, sys

MAC = sys.platform == "darwin"
WIN = os.name == "nt"
LINUX = sys.platform.startswith("linux")

# On Windows, every console program started from a windowless process (File Explorer, the
# folder watcher) would flash a console window.
NO_WINDOW = 0x08000000 if WIN else 0                  # CREATE_NO_WINDOW
_NEW_GROUP, _BREAKAWAY = 0x00000200, 0x01000000       # CREATE_NEW_PROCESS_GROUP, CREATE_BREAKAWAY_FROM_JOB


def config_file():
    """Optional settings (REDACT_MODEL=..., one per line), shared by every way of running."""
    if os.environ.get("REDACT_CONFIG"):
        return os.path.expanduser(os.environ["REDACT_CONFIG"])
    if WIN:
        base = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "redact", "env")


def load_env(path=None):
    """Read KEY=VALUE lines (shell style: comments, `export`, quotes, $VAR and ~ expanded).
    Variables already set win, so the shell wrapper's own reading of the file agrees."""
    path = path or config_file()
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        if ln.startswith("export "):
            ln = ln[7:].lstrip()
        k, v = (s.strip() for s in ln.split("=", 1))
        if not k.replace("_", "").isalnum():
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1] if v[0] == "'" else os.path.expandvars(v[1:-1])
        else:
            v = os.path.expandvars(v.split(" #")[0].strip())
        if v.startswith("~"):
            v = os.path.expanduser(v)
        os.environ.setdefault(k, v)


def run(args, **kw):
    """subprocess.run, without a console window on Windows."""
    if WIN:
        kw["creationflags"] = kw.get("creationflags", 0) | NO_WINDOW
    return subprocess.run(args, **kw)


def spawn(args, log_path=None, env=None):
    """Start a process that keeps running after this one exits."""
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL
    kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, close_fds=True)
    try:
        if not WIN:
            return subprocess.Popen(args, start_new_session=True, **kw)
        try:     # leave the parent's job too, or closing a terminal could take it along
            return subprocess.Popen(args, creationflags=NO_WINDOW | _NEW_GROUP | _BREAKAWAY, **kw)
        except OSError:
            return subprocess.Popen(args, creationflags=NO_WINDOW | _NEW_GROUP, **kw)
    finally:
        if log_path:
            out.close()


def try_lock(path):
    """An exclusive lock on `path`, or None if another process holds it. The lock lasts
    until unlock() or the process ends."""
    f = open(path, "a+")
    try:
        if WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def unlock(f):
    if f is None or f.closed:
        return
    try:
        if WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()


def fix_streams(log_path):
    """pythonw (File Explorer, the watcher) has no stdout: write to a log instead. A console
    that is a pipe on Windows uses the ANSI code page, which can't print every name."""
    if sys.stdout is None or sys.stderr is None:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        f = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    for s in (sys.stdout, sys.stderr):
        try:
            if WIN and not s.isatty():
                s.reconfigure(encoding="utf-8", errors="replace")
            else:
                s.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE")


def session_env():
    """The environment for work that may show a dialog. A Linux watcher started by systemd at
    login can predate the desktop session; ask systemd for the session's display now."""
    env = dict(os.environ)
    if LINUX and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")) and shutil.which("systemctl"):
        try:
            r = run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5)
            for ln in r.stdout.splitlines():
                k, _, v = ln.partition("=")
                if k in SESSION_VARS and v and not v.startswith("$'"):
                    env[k] = v
        except (OSError, subprocess.SubprocessError):
            pass
    return env


def has_display():
    return MAC or WIN or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def in_use(path):
    """True while another program has the file open for writing (a copy still running). Only
    Windows refuses to read or move such a file; elsewhere this is always False."""
    if not WIN:
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # GENERIC_READ, share read only, OPEN_EXISTING: fails while anyone else may be writing.
    h = k32.CreateFileW(path, 0x80000000, 0x00000001, None, 3, 0x80, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error() in (32, 33)     # sharing / lock violation
    k32.CloseHandle(h)
    return False
