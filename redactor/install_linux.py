"""Linux: the `redact` command, the folder watcher and the file-manager menus.

  watcher  a systemd user service running `redact watch --forever`; where systemd isn't
           available (WSL, containers, other init systems) a desktop autostart entry
  menus    GNOME Files and Caja scripts, a Dolphin service menu, a Nemo action, and an
           "Open With > Redact" entry every file manager shows
Every file written here is listed in FILES, so uninstall removes exactly these."""
import os, shutil, subprocess

from . import config, plat
from .install import LINK, WRAPPER, link_command

SUPPORTED_EXT = ["pdf", "docx", "xlsx", "csv", "tsv", "jpg", "jpeg", "png", "heic", "heif", "tif", "tiff", "webp", "bmp", "gif"]
MIME = ["application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/csv", "text/tab-separated-values",
        "image/jpeg", "image/png", "image/heic", "image/heif", "image/tiff", "image/webp", "image/bmp", "image/gif"]

DATA = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
CONF = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
UNIT = os.path.join(CONF, "systemd", "user", "redact-watch.service")
AUTOSTART = os.path.join(CONF, "autostart", "redact-watch.desktop")
APP_ENTRY = os.path.join(DATA, "applications", "redact.desktop")
NAUTILUS = os.path.join(DATA, "nautilus", "scripts", "Redact")
CAJA = os.path.join(CONF, "caja", "scripts", "Redact")
DOLPHIN = os.path.join(DATA, "kio", "servicemenus", "redact.desktop")
NEMO = os.path.join(DATA, "nemo", "actions", "redact.nemo_action")
FILES = [UNIT, AUTOSTART, APP_ENTRY, NAUTILUS, CAJA, DOLPHIN, NEMO]


def _q(s):
    """One argument in a .desktop Exec line or a systemd command line."""
    if s and all(c.isalnum() or c in "/._-+=:," for c in s):
        return s
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in s) + '"'


def _write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


def _systemd_user():
    if not shutil.which("systemctl"):
        return False
    r = plat.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=10)
    return r.returncode == 0


def _systemctl(*args):
    return plat.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=60)


def _watcher():
    exec_line = f"{_q(WRAPPER)} watch --forever"
    if _systemd_user():
        env = {"REDACT_HOME": config.HOME, "REDACT_DIALOG_TIMEOUT": str(config.DIALOG_TIMEOUT),
               "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
        _write(UNIT, "[Unit]\n"
                     f"Description=Redact: watch {config.INPUT} for documents to redact\n\n"
                     "[Service]\n"
                     f"ExecStart={exec_line.replace('%', '%%')}\n"
                     + "".join(f"Environment={_q(f'{k}={v}').replace('%', '%%')}\n" for k, v in env.items()) +
                     "Restart=on-failure\nRestartSec=10\n"
                     "# a model server the watcher starts must outlive it\n"
                     "KillMode=process\n\n"
                     "[Install]\nWantedBy=default.target\n")
        _systemctl("daemon-reload")
        r = _systemctl("enable", "redact-watch.service")
        r2 = _systemctl("restart", "redact-watch.service")
        if r.returncode or r2.returncode:
            print("folder watcher failed to start:", (r.stderr + r2.stderr).strip()[-300:])
        return f"systemd user service ({UNIT})"
    # No systemd user session: start with the desktop, and right now.
    _stop_watchers()
    _write(AUTOSTART, "[Desktop Entry]\nType=Application\nName=Redact folder watcher\n"
                      f"Exec={exec_line}\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n")
    plat.spawn([WRAPPER, "watch", "--forever"], log_path=os.path.join(config.LOGS, "watch.log"))
    return f"started now and at every login ({AUTOSTART})"


def _menus():
    cmd = f"{_q(WRAPPER)} review --queue"
    made = []
    _write(APP_ENTRY, "[Desktop Entry]\nType=Application\nName=Redact\n"
                      "Comment=Remove personal information; the copy goes to ~/Redact/output\n"
                      f"Exec={cmd} %F\nIcon=document-properties\nTerminal=false\nNoDisplay=true\n"
                      f"MimeType={';'.join(MIME)};\nCategories=Utility;\n")
    if shutil.which("update-desktop-database"):
        plat.run(["update-desktop-database", os.path.dirname(APP_ENTRY)], capture_output=True, timeout=30)
    made.append("Open With > Redact")
    script = f'#!/bin/sh\n# Redact the selected files (copies go to {config.OUTPUT})\nexec {_q(WRAPPER)} review --queue "$@"\n'
    for path, tool, label in ((NAUTILUS, "nautilus", "GNOME Files: Scripts > Redact"), (CAJA, "caja", "Caja: Scripts > Redact")):
        if shutil.which(tool) or os.path.isdir(os.path.dirname(path)):
            _write(path, script, 0o755)
            made.append(label)
    if shutil.which("dolphin") or os.path.isdir(os.path.dirname(DOLPHIN)):
        _write(DOLPHIN, "[Desktop Entry]\nType=Service\nName=Redact\n"
                        f"MimeType={';'.join(MIME)};\nActions=redact\nX-KDE-Priority=TopLevel\n\n"
                        "[Desktop Action redact]\nName=Redact\nIcon=document-properties\n"
                        f"Exec={cmd} %F\n", 0o755)    # KDE 6 runs only executable service menus
        made.append("Dolphin: Redact")
    if shutil.which("nemo") or os.path.isdir(os.path.dirname(NEMO)):
        _write(NEMO, "[Nemo Action]\nName=Redact\nComment=Remove personal information\n"
                     f"Exec={cmd} %F\nIcon-Name=document-properties\nSelection=notnone\n"
                     f"Extensions={';'.join(SUPPORTED_EXT)};\n")
        made.append("Nemo: Redact")
    return made


def install():
    link_command()
    watch = _watcher()
    menus = _menus()
    print(f"Installed.\n  drop zone:     {config.INPUT}\n  redacted:      {config.OUTPUT}\n"
          f"  command:       {LINK}\n  folder watch:  {watch}\n  right-click:   {'; '.join(menus)}")
    if os.path.dirname(LINK) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"  note: add {os.path.dirname(LINK)} to your PATH to type `redact` in a terminal")


def uninstall():
    if os.path.exists(UNIT) and shutil.which("systemctl"):
        _systemctl("disable", "--now", "redact-watch.service")
        _systemctl("daemon-reload")
    _stop_watchers()
    for p in FILES + [LINK]:
        if os.path.lexists(p):
            os.remove(p)
    if shutil.which("update-desktop-database"):
        plat.run(["update-desktop-database", os.path.dirname(APP_ENTRY)], capture_output=True, timeout=30)
    print("Removed the folder watcher, the right-click menus and the command.")


def _stop_watchers():
    """End watchers started without systemd, and wait, so a new one can take the lock."""
    import psutil
    me, procs = os.getpid(), []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
            if p.info["pid"] != me and "watch" in cmd and "--forever" in cmd and any("redactor" in c or c.endswith("/redact") for c in cmd):
                p.terminate()
                procs.append(p)
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)
