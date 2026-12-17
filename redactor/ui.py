"""Native macOS pieces: the review checklist, notifications, revealing files in Finder.

The checklist is AppleScript's `choose from list`: every finding is pre-selected, so OK means
"redact all" and you untick what to keep. If nobody answers within REDACT_DIALOG_TIMEOUT
seconds (or there is no screen, e.g. over SSH), everything is redacted -- the same rule as
unattended runs."""
import subprocess

from . import config


def _as(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def item_text(e):
    if e.category in config.VISUAL:
        return f"{e.label}  ·  {e.category.lower()} on {e.where[0] if e.where else 'the page'}"
    v = e.values[0].replace("\n", " ")
    v = v if len(v) <= 48 else v[:45] + "..."
    more = f"  (+{len(e.values) - 1} spellings)" if len(e.values) > 1 else ""
    return f"{e.label}  ·  {v}{more}  ·  {e.count}x"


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
    prompt = (f"Found in {filename}:\n\nEverything selected will be redacted. Cmd-click to deselect anything "
              f"you want to KEEP. No answer in {timeout // 60 or 1} min = redact all.")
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
        print(f"  review: no answer in {timeout}s, redacting everything", flush=True)
        notify("Redact", f"No answer for {filename}: redacting everything")
        return set()
    if p.returncode != 0:
        print(f"  review: no dialog possible ({p.stderr.strip()[:120]}), redacting everything", flush=True)
        return set()          # no GUI session: unattended rule
    print(f"  review: answered", flush=True)
    out = p.stdout.strip()
    if out == "__CANCEL__":
        return None
    chosen = set(out.splitlines()) if out else set()
    if big:
        keep_cats = {it.split("  ·  ")[0] for it in items if it not in chosen}
        return {e.label for e in ents if e.category in keep_cats}
    return {e.label for e, it in zip(ents, items) if it not in chosen}


def notify(title, text):
    subprocess.run(["osascript", "-e", f"display notification {_as(text)} with title {_as(title)}"],
                   capture_output=True, timeout=10)


def reveal(path):
    subprocess.run(["open", "-R", path], capture_output=True, timeout=10)
