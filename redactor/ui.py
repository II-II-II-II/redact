"""The review checklist, notifications, and showing a finished file -- on each platform.

  macOS    AppleScript's `choose from list`, Notification Center, Finder
  Linux    zenity / kdialog / Tk (see dialog.py), notify-send, the file manager
  Windows  Tk (see dialog.py), a toast notification, File Explorer

Every finding starts selected, so OK means "redact all" and you deselect what to keep. If
nobody answers within REDACT_DIALOG_TIMEOUT seconds (or there is no screen, e.g. over SSH),
everything is redacted -- the same rule as unattended runs."""
import base64, os, shutil, subprocess
from xml.sax.saxutils import escape

from . import config, plat


def _as(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def item_text(e):
    if e.category in config.VISUAL:
        return f"{e.label}  ·  {e.category.lower()} on {e.where[0] if e.where else 'the page'}"
    v = e.values[0].replace("\n", " ")
    v = v if len(v) <= 48 else v[:45] + "..."
    more = f"  (+{len(e.values) - 1} spellings)" if len(e.values) > 1 else ""
    return f"{e.label}  ·  {v}{more}  ·  {e.count}x"


def _ask_mac(items, prompt, timeout):
    script = (f"set theItems to {{{', '.join(map(_as, items))}}}\n"
              f"activate\n"
              f"set r to choose from list theItems with title \"Redact\" with prompt {_as(prompt)} "
              f"default items theItems OK button name \"Redact selected\" cancel button name \"Cancel\" "
              f"with multiple selections allowed and empty selection allowed\n"
              f"if r is false then return \"__CANCEL__\"\n"
              f"set AppleScript's text item delimiters to linefeed\n"
              f"return r as text")
    try:
        p = subprocess.run(["osascript", "-"], input=script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", None
    if p.returncode != 0:
        return "nogui", p.stderr.strip()[:120]
    out = p.stdout.strip()
    if out == "__CANCEL__":
        return "cancel", None
    return "ok", out.splitlines() if out else []


def review(filename, ents, timeout=None):
    """Returns the set of labels to KEEP, None if cancelled, or set() on timeout / no GUI."""
    timeout = timeout or config.DIALOG_TIMEOUT
    if not ents:
        return set()
    big = len(ents) > 60
    if big:   # long tables: choose by category instead of by value
        cats = {}
        for e in ents:
            cats.setdefault(e.category, []).append(e)
        items = [f"{c}  ·  {len(es)} found  ·  e.g. {es[0].values[0][:30] if es[0].values else c.lower()}" for c, es in cats.items()]
    else:
        items = [item_text(e) for e in ents]
    how = "Cmd-click to deselect" if plat.MAC else "Untick"
    prompt = (f"Found in {filename}:\n\nEverything selected will be redacted. {how} anything "
              f"you want to KEEP. No answer in {timeout // 60 or 1} min = redact all.")
    if plat.MAC:
        kind, data = _ask_mac(items, prompt, timeout)
    else:
        from . import dialog
        kind, data = dialog.ask(items, prompt, timeout)
    if kind == "timeout":
        print(f"  review: no answer in {timeout}s, redacting everything", flush=True)
        notify("Redact", f"No answer for {filename}: redacting everything")
        return set()
    if kind == "nogui":
        print(f"  review: no dialog possible ({data}), redacting everything", flush=True)
        return set()          # no GUI session: unattended rule
    if kind == "cancel":
        return None
    print(f"  review: answered", flush=True)
    chosen = set(data)
    if big:
        keep_cats = {it.split("  ·  ")[0] for it in items if it not in chosen}
        return {e.label for e in ents if e.category in keep_cats}
    return {e.label for e, it in zip(ents, items) if it not in chosen}


_TOAST = """$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{title}</text><text>{text}</text></binding></visual></toast>')
$app = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(title, text):
    """A desktop notification; never fails the job if the desktop can't show one."""
    try:
        if plat.MAC:
            subprocess.run(["osascript", "-e", f"display notification {_as(text)} with title {_as(title)}"],
                           capture_output=True, timeout=10)
        elif plat.WIN:
            q = lambda s: escape(s).replace("'", "''")
            script = _TOAST.format(title=q(title), text=q(text))
            plat.spawn(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                        "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()])
        elif shutil.which("notify-send") and plat.has_display():
            plat.run(["notify-send", "-a", "Redact", title, text], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def reveal(path):
    """Show the file in Finder / File Explorer / the file manager."""
    path = os.path.abspath(path)
    try:
        if plat.MAC:
            subprocess.run(["open", "-R", path], capture_output=True, timeout=10)
        elif plat.WIN:
            subprocess.Popen(f'explorer /select,"{path}"')
        elif plat.has_display():
            from pathlib import Path
            uri = Path(path).as_uri()
            r = None
            if shutil.which("dbus-send"):
                r = plat.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                              "--type=method_call", "/org/freedesktop/FileManager1",
                              "org.freedesktop.FileManager1.ShowItems", f"array:string:{uri}", "string:"],
                             capture_output=True, timeout=10)
            if (r is None or r.returncode != 0) and shutil.which("xdg-open"):
                plat.spawn(["xdg-open", os.path.dirname(path)])
    except (OSError, subprocess.SubprocessError):
        pass
