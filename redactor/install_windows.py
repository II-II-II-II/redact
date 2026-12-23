"""Windows: the `redact` command, the folder watcher and the File Explorer menu.

  command  redact.exe (made by `pip install -e .`, see pyproject.toml) copied to
           %USERPROFILE%\\.local\\bin, which is added to your PATH
  watcher  `redactw watch --forever`, started at sign-in (HKCU ...\\Run) and right away;
           redactw.exe is the same program without a console window
  menu     right-click > Redact on the supported file types (HKCU\\Software\\Classes); on
           Windows 11 it is under "Show more options"
Everything is per user: no administrator rights needed."""
import ctypes, os, shutil, sys, time
import winreg

from . import config, plat
from .install_linux import SUPPORTED_EXT

BIN = os.path.join(os.path.expanduser("~"), ".local", "bin")
EXE = os.path.join(BIN, "redact.exe")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Redact folder watcher"
VERB = "Redact"
MARK = os.path.join(os.path.dirname(plat.config_file()), "added-to-path")


def _scripts():
    """redact.exe / redactw.exe next to this Python, or the Python itself as a fallback."""
    d = os.path.dirname(sys.executable)
    con, gui = os.path.join(d, "redact.exe"), os.path.join(d, "redactw.exe")
    if os.path.isfile(con) and os.path.isfile(gui):
        return [con], [gui]
    pyw = os.path.join(d, "pythonw.exe")
    return [sys.executable, "-m", "redactor.cli"], [pyw if os.path.isfile(pyw) else sys.executable, "-m", "redactor.cli"]


def _cmdline(args):
    return " ".join(f'"{a}"' if (" " in a or not a) else a for a in args)


def _set(root, path, name, value, kind=winreg.REG_SZ):
    with winreg.CreateKeyEx(root, path, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, kind, value)


def _delete_tree(root, path):
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(root, path + "\\" + sub)
        winreg.DeleteKey(root, path)
    except FileNotFoundError:
        pass


def _broadcast():
    """Tell Explorer and new terminals that the environment changed (WM_SETTINGCHANGE)."""
    try:
        r = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(r))
    except Exception:
        pass


def _user_path():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            v, kind = winreg.QueryValueEx(k, "Path")
            return v, kind
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ


def _add_to_path():
    v, kind = _user_path()
    parts = [p for p in v.split(";") if p]
    if any(os.path.normcase(os.path.expandvars(p)).rstrip("\\") == os.path.normcase(BIN) for p in parts):
        return False
    _set(winreg.HKEY_CURRENT_USER, "Environment", "Path", ";".join(parts + [BIN]), kind)
    os.makedirs(os.path.dirname(MARK), exist_ok=True)
    open(MARK, "w").close()
    _broadcast()
    return True


def _remove_from_path():
    if not os.path.exists(MARK):
        return
    v, kind = _user_path()
    parts = [p for p in v.split(";") if p and os.path.normcase(os.path.expandvars(p)).rstrip("\\") != os.path.normcase(BIN)]
    _set(winreg.HKEY_CURRENT_USER, "Environment", "Path", ";".join(parts), kind)
    os.remove(MARK)
    _broadcast()


def install():
    con, gui = _scripts()
    os.makedirs(BIN, exist_ok=True)
    if con[0].lower().endswith("redact.exe"):
        try:
            shutil.copy2(con[0], EXE)
        except PermissionError:     # it is the program running this install: move it aside
            os.replace(EXE, EXE + f".old-{int(time.time())}")
            shutil.copy2(con[0], EXE)
        command = EXE
    else:
        command = os.path.join(BIN, "redact.cmd")
        with open(command, "w", encoding="utf-8") as f:
            f.write(f"@echo off\r\n{_cmdline(con)} %*\r\n")
    added = _add_to_path()
    # The folder watcher: at every sign-in, and now.
    _stop_watchers()
    watch = gui + ["watch", "--forever"]
    _set(winreg.HKEY_CURRENT_USER, RUN_KEY, RUN_NAME, _cmdline(watch))
    plat.spawn(watch, log_path=os.path.join(config.LOGS, "watch.log"))
    # File Explorer: right-click > Redact on every supported type.
    review = _cmdline(gui + ["review", "--queue"]) + ' "%1"'
    for ext in SUPPORTED_EXT:
        key = rf"Software\Classes\SystemFileAssociations\.{ext}\shell\{VERB}"
        _set(winreg.HKEY_CURRENT_USER, key, "", "Redact")
        _set(winreg.HKEY_CURRENT_USER, key + r"\command", "", review)
    try:   # make Explorer pick up the new menu entries without a restart
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except Exception:
        pass
    print(f"Installed.\n  drop zone:     {config.INPUT}\n  redacted:      {config.OUTPUT}\n"
          f"  command:       {command}" + (f"  ({BIN} was added to your PATH: open a new terminal)" if added else "") +
          f"\n  folder watch:  starts at sign-in (and is running now)\n"
          f"  File Explorer: right-click a file > Redact (Windows 11: Show more options > Redact)")


def uninstall():
    _stop_watchers()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, RUN_NAME)
    except FileNotFoundError:
        pass
    for ext in SUPPORTED_EXT:
        _delete_tree(winreg.HKEY_CURRENT_USER, rf"Software\Classes\SystemFileAssociations\.{ext}\shell\{VERB}")
    for p in (EXE, os.path.join(BIN, "redact.cmd")):
        if os.path.exists(p):
            try:
                os.remove(p)
            except PermissionError:      # it is the program running this uninstall
                os.replace(p, p + f".old-{int(time.time())}")
    _remove_from_path()
    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except Exception:
        pass
    print("Removed the folder watcher, the File Explorer menu and the command.")


def _stop_watchers():
    """End running watchers and wait, so a new one can take the watcher lock."""
    import psutil
    me, procs = os.getpid(), []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
            if p.info["pid"] != me and "watch" in cmd and "--forever" in cmd and any(
                    "redact" in os.path.basename(c).lower() or c == "redactor.cli" for c in cmd):
                p.terminate()
                procs.append(p)
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)
