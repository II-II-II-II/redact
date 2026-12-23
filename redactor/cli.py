"""redact: remove personal information from documents, on this computer.

  redact scan FILE                       find personal info, list it, save the findings
  redact apply FILE --findings ID [--keep PERSON_2,ADDRESS_1] [--keep-category ADDRESS]
  redact auto FILE...                    redact everything, no questions; prints labels only (agents use this)
  redact review FILE...                  scan, show a checklist, redact (right-click menus)
  redact watch [--forever]               process ~/Redact/input (the folder watcher)
  redact restore FILE|- (--doc REDACTED_FILE | --key KEY)   put real values back into text
  redact server start|stop|status        the local model server
  redact install | uninstall             folders, folder watcher, right-click menu, the command
"""
import os, sys

# Offline, quiet: the NER model comes from the local Hugging Face cache; the only network
# call is to the local model server on 127.0.0.1. (The shell wrapper sets these too.)
for _k, _v in (("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "1"), ("HF_HUB_DISABLE_TELEMETRY", "1"),
               ("TOKENIZERS_PARALLELISM", "false"), ("PYTHONWARNINGS", "ignore")):
    os.environ.setdefault(_k, _v)
import warnings
warnings.filterwarnings("ignore")

import argparse, glob, json, re, shutil, time, traceback, uuid   # noqa: E402

from . import config, plat   # noqa: E402


def say(*a):
    print(*a, flush=True)


def _summary(path, ents, values=True):
    say(f"\nFound {len(ents)} item(s) in {os.path.basename(path)}:")
    if not values:
        # Labels only: `auto` is what cloud agents run, and anything printed here reaches them.
        cats = {}
        for e in ents:
            cats.setdefault(e.category, []).append(e)
        for c, es in cats.items():
            say(f"  {c:11s} {len(es)}: " + ", ".join(f"{e.label} ({e.count}x)" for e in es[:12]) + (" ..." if len(es) > 12 else ""))
        return
    for e in ents:
        if e.values:
            v = e.values[0].replace("\n", " ")
            more = f"  (also: {', '.join(x.replace(chr(10), ' ') for x in e.values[1:4])})" if len(e.values) > 1 else ""
            say(f"  {e.label:14s} {v[:60]}{more}  [{e.count}x, {', '.join(e.where[:2])}]")
        else:
            say(f"  {e.label:14s} {e.category.lower()} on {', '.join(e.where[:2])}")


def _done(r):
    c = r["check"]
    say(f"\nRedacted copy: {r['output']}")
    say(f"Report:        {r['report']}")
    say(f"Key (private): {r['key']}")
    if c["leaks"] or c["suspects"] or c["hidden"]:
        say(f"CHECK: {len(c['leaks'])} leak(s), {len(c['suspects'])} item(s) to review, {len(c['hidden'])} hidden-data issue(s) -- see the report")
    else:
        say("Check: none of the removed values appear in the copy; hidden data removed.")


def cmd_scan(a):
    from . import pipeline
    config.ensure_dirs()
    doc, ents = pipeline.scan(a.file, think=a.think, log=say if a.verbose else (lambda *x: None))
    fid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    path = os.path.join(config.WORK, fid + ".json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"source": os.path.abspath(a.file), "sha256": pipeline.sha(a.file),
                   "entities": [e.to_json() for e in ents], "warnings": doc.warnings}, f, indent=1)
    _summary(a.file, ents)
    for w in doc.warnings:
        say(f"  note: {w}")
    say(f"\nFindings saved as: {fid}")
    say(f"Redact everything:   redact apply \"{a.file}\" --findings {fid}")
    say(f"Keep some items:     redact apply \"{a.file}\" --findings {fid} --keep LABEL,LABEL")


def cmd_apply(a):
    from . import extract, pipeline
    from .model import Entity
    p = a.findings if os.path.exists(a.findings) else os.path.join(config.WORK, a.findings + ".json")
    data = json.load(open(p, encoding="utf-8"))
    if pipeline.sha(a.file) != data["sha256"]:
        sys.exit("the file changed since it was scanned; run `redact scan` again")
    ents = [Entity.from_json(d) for d in data["entities"]]
    keep = {k.strip() for k in (a.keep or "").split(",") if k.strip()}
    cats = {k.strip().upper() for k in (a.keep_category or "").split(",") if k.strip()}
    unknown = keep - {e.label for e in ents}
    if unknown:
        sys.exit(f"no such label(s): {', '.join(sorted(unknown))}")
    keep |= {e.label for e in ents if e.category in cats}
    doc = extract.read(a.file)
    r = pipeline.finish(doc, ents, keep, out_dir=a.out, log=say if a.verbose else (lambda *x: None))
    _done(r)


def cmd_auto(a):
    """Exit status: 0 all clean, 3 a copy needs a look (see its report), 1 a file failed."""
    from . import pipeline
    book, status = pipeline.LabelBook(), 0
    for f in a.files:
        say(f"\n== {os.path.basename(f)}")
        try:
            doc, ents = pipeline.scan(f, think=a.think, log=say if a.verbose else (lambda *x: None))
            book.relabel(ents)
            _summary(f, ents, values=a.show_values)
            r = pipeline.finish(doc, ents, out_dir=a.out, log=say if a.verbose else (lambda *x: None))
            _done(r)
            c = r["check"]
            if c["leaks"] or c["suspects"] or c["hidden"]:
                status = max(status, 3)
        except Exception as e:
            say(f"FAILED: {type(e).__name__}: {e} -- no copy written")
            _log_error(f, e)
            status = 1
    sys.exit(status)


def _process(path, book, interactive=True, out_dir=None):
    from . import pipeline, ui
    name = os.path.basename(path)
    ui.notify("Redact", f"Reading {name}...")
    doc, ents = pipeline.scan(path)
    book.relabel(ents)
    keep = ui.review(name, ents) if interactive else set()
    if keep is None:
        ui.notify("Redact", f"Cancelled: {name} was not redacted")
        return None
    r = pipeline.finish(doc, ents, keep, out_dir=out_dir)
    c = r["check"]
    flag = "" if not (c["leaks"] or c["suspects"]) else " -- check the report"
    ui.notify("Redact", f"Done: {os.path.basename(r['output'])} ({len(r['entities'])} items){flag}")
    return r


def _review_files(files, book):
    from . import extract, ui
    last = None
    for f in files:
        try:
            if extract.fmt_of(f) is None:
                ui.notify("Redact", f"Can't redact {os.path.basename(f)}: unsupported type"); continue
            r = _process(f, book)
            last = r["output"] if r else last
        except Exception as e:
            ui.notify("Redact", f"Failed on {os.path.basename(f)}: {e}")
            _log_error(f, e)
    return last


def cmd_review(a):
    from . import pipeline, ui
    book = pipeline.LabelBook()
    last = _review_queued(a.files, book) if a.queue else _review_files(a.files, book)
    if last:
        ui.reveal(last)


def _review_queued(files, book):
    """File managers that start one process per selected file (File Explorer, some Linux
    ones) pass --queue: every process adds its file to a queue, and whichever gets the lock
    first works through all of them with one set of labels; the others just leave."""
    config.ensure_dirs()
    q = os.path.join(config.WORK, "review-queue")       # file names can be personal: keep it private
    os.makedirs(q, mode=0o700, exist_ok=True)
    for n in os.listdir(q):      # left by a run that crashed: not what anyone is waiting for now
        try:
            if time.time() - os.path.getmtime(os.path.join(q, n)) > 3600:
                os.remove(os.path.join(q, n))
        except OSError:
            pass
    for f in files:
        tmp = os.path.join(q, f"{time.time_ns()}-{uuid.uuid4().hex[:8]}")
        with open(tmp + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"path": os.path.abspath(f)}, fh)
        os.replace(tmp + ".tmp", tmp + ".json")
    time.sleep(0.5)          # let the rest of a multi-file selection arrive
    last = None
    while True:
        lock = plat.try_lock(os.path.join(config.LOGS, ".review.lock"))
        if lock is None:
            return last      # the process holding it will take ours too
        try:
            while True:
                names = sorted(n for n in os.listdir(q) if n.endswith(".json"))
                if not names:
                    break
                batch = []
                for n in names:
                    try:
                        with open(os.path.join(q, n), encoding="utf-8") as fh:
                            batch.append(json.load(fh)["path"])
                    except (OSError, ValueError, KeyError):
                        pass
                    try:
                        os.remove(os.path.join(q, n))
                    except OSError:
                        pass
                last = _review_files(list(dict.fromkeys(batch)), book) or last
        finally:
            plat.unlock(lock)
        if not any(n.endswith(".json") for n in os.listdir(q)):
            return last      # nothing arrived while letting go of the lock


def _log_error(path, e):
    os.makedirs(config.LOGS, exist_ok=True)
    with open(os.path.join(config.LOGS, "errors.log"), "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%F %T')} {os.path.basename(path)}: {type(e).__name__}: {e}\n")
        f.write("".join(traceback.format_tb(e.__traceback__)[-3:]) + "\n")


# ---- the drop folder ----

# Downloads still in progress, Office lock files and the files Windows and macOS make on
# their own: not documents, and not to be moved away.
_NOT_YET = re.compile(r"(?i)^(~\$|\.)|\.(part|partial|crdownload|download|tmp|opdownload)$|^(desktop\.ini|thumbs\.db)$")


def _skips_path():
    return os.path.join(config.LOGS, ".watch-skip.json")


def _skips():
    """Files the watcher could not move out of input/ (open in another program): left alone
    until they change."""
    try:
        with open(_skips_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _stamp(path):
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def _inbox(skips=None):
    skips = _skips() if skips is None else skips
    try:
        names = os.listdir(config.INPUT)
    except FileNotFoundError:
        return []
    out = []
    for n in sorted(names):
        p = os.path.join(config.INPUT, n)
        try:
            if _NOT_YET.search(n) or not os.path.isfile(p) or skips.get(p) == _stamp(p):
                continue
        except OSError:
            continue
        out.append(p)
    return out


def _move_original(path, sub=""):
    dest_dir = os.path.join(config.ORIGINALS, sub) if sub else config.ORIGINALS
    os.makedirs(dest_dir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    dest, n = os.path.join(dest_dir, stem + ext), 2
    while os.path.exists(dest):
        dest = os.path.join(dest_dir, f"{stem} ({n}){ext}"); n += 1
    for attempt in range(6):      # Windows: a virus scanner or preview can hold it a moment
        try:
            shutil.move(path, dest)
            return
        except PermissionError:
            time.sleep(1 + attempt)
    # Still open in another program: keep a copy with the originals, leave it in place, and
    # don't take it again until it changes.
    try:
        shutil.copy2(path, dest)
        kept = "copied to originals/"
    except OSError:
        kept = "not copied"
    skips = {p: s for p, s in _skips().items() if os.path.exists(p)}
    skips[path] = _stamp(path)
    with open(_skips_path(), "w", encoding="utf-8") as f:
        json.dump(skips, f)
    from . import ui
    ui.notify("Redact", f"{os.path.basename(path)} is open in another program, so it stays in input/ ({kept})")


def cmd_watch(a):
    """One pass over the input folder: launchd runs it whenever the folder changes (macOS);
    `watch --forever` runs it whenever files are waiting (Linux, Windows)."""
    if a.forever:
        return _watch_forever(a)
    from . import extract, pipeline, ui
    config.ensure_dirs()
    lock = plat.try_lock(os.path.join(config.LOGS, ".watch.lock"))
    if lock is None:
        return   # another pass is running and will pick up new files
    book = pipeline.LabelBook()
    while True:
        files = _inbox()
        if not files:
            return
        sizes = {f: os.path.getsize(f) for f in files if os.path.exists(f)}
        time.sleep(1.5)
        ready = [f for f in sizes if os.path.exists(f) and os.path.getsize(f) == sizes[f] and not plat.in_use(f)]
        if not ready:
            continue      # still being copied
        f = ready[0]
        if extract.fmt_of(f) is None:
            ui.notify("Redact", f"Can't redact {os.path.basename(f)}: unsupported type (moved to originals/unsupported)")
            _move_original(f, "unsupported"); continue
        try:
            r = _process(f, book, interactive=not a.no_dialog)
            _move_original(f, "" if r else "skipped")
        except Exception as e:
            _log_error(f, e)
            ui.notify("Redact", f"Failed on {os.path.basename(f)} (moved to originals/failed): {e}")
            try:
                _move_original(f, "failed")
            except Exception as e2:       # can't even look at it: leave it until it changes
                _log_error(f, e2)
                try:
                    skips = _skips()
                    skips[f] = _stamp(f)
                    with open(_skips_path(), "w", encoding="utf-8") as fh:
                        json.dump(skips, fh)
                except OSError:
                    return


def _watch_forever(a):
    """The folder watcher on Linux and Windows: a small loop that starts a pass (a separate,
    short-lived process, so the models are not kept in memory) whenever files are waiting."""
    config.ensure_dirs()
    lock = plat.try_lock(os.path.join(config.LOGS, ".watcher.lock"))
    if lock is None:
        say("a folder watcher is already running")
        return
    say(f"{time.strftime('%F %T')} watching {config.INPUT}")
    cmd = [sys.executable, "-m", "redactor.cli", "watch"] + (["--no-dialog"] if a.no_dialog else [])
    while True:
        try:
            if _inbox():
                r = plat.run(cmd, env=plat.session_env())
                if r.returncode != 0:
                    say(f"{time.strftime('%F %T')} a pass ended with status {r.returncode}")
                    time.sleep(10)
        except Exception as e:
            say(f"{time.strftime('%F %T')} watcher: {type(e).__name__}: {e}")
            time.sleep(10)
        time.sleep(2)


def cmd_restore(a):
    from . import pipeline
    key = a.key or pipeline.find_key(a.doc)
    if not key:
        sys.exit(f"no key found for that redacted file (keys are in {config.KEYS})")
    text = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
    out = pipeline.restore(text, key)
    if a.out:
        fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out)
        say(f"wrote {a.out}")
    else:
        sys.stdout.write(out)


def cmd_server(a):
    from . import server
    sys.exit(server.main(a.action))


def main():
    cmd = next((x for x in sys.argv[1:] if not x.startswith("-")), "")
    plat.fix_streams(os.path.join(config.LOGS, {"watch": "watch.log", "review": "quick-action.log"}.get(cmd, "redact.log")))
    ap = argparse.ArgumentParser(prog="redact", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("file"); s.add_argument("--think", action="store_true"); s.add_argument("-v", "--verbose", action="store_true"); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("apply"); s.add_argument("file"); s.add_argument("--findings", required=True)
    s.add_argument("--keep"); s.add_argument("--keep-category"); s.add_argument("--out"); s.add_argument("-v", "--verbose", action="store_true"); s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("auto"); s.add_argument("files", nargs="+"); s.add_argument("--out"); s.add_argument("--think", action="store_true"); s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument("--show-values", action="store_true", help="also print the values found (for a person at a terminal; never for a cloud agent)"); s.set_defaults(fn=cmd_auto)
    s = sub.add_parser("review"); s.add_argument("files", nargs="+")
    s.add_argument("--queue", action="store_true", help="join the files other `review --queue` processes are working on"); s.set_defaults(fn=cmd_review)
    s = sub.add_parser("watch"); s.add_argument("--no-dialog", action="store_true")
    s.add_argument("--forever", action="store_true", help="keep watching (the Linux and Windows folder watcher)"); s.set_defaults(fn=cmd_watch)
    s = sub.add_parser("restore"); s.add_argument("file"); g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--doc"); g.add_argument("--key"); s.add_argument("-o", "--out"); s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("server"); s.add_argument("action", choices=["start", "stop", "status"], nargs="?", default="status"); s.set_defaults(fn=cmd_server)
    s = sub.add_parser("install"); s.set_defaults(fn=lambda a: __import__("redactor.install", fromlist=["x"]).install())
    s = sub.add_parser("uninstall"); s.set_defaults(fn=lambda a: __import__("redactor.install", fromlist=["x"]).uninstall())
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
