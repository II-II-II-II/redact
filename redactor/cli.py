"""redact: remove personal information from documents, on this Mac.

  redact scan FILE                       find personal info, list it, save the findings
  redact apply FILE --findings ID [--keep PERSON_2,ADDRESS_1] [--keep-category ADDRESS]
  redact auto FILE...                    redact everything, no questions; prints labels only (agents use this)
  redact review FILE...                  scan, show a checklist, redact (Finder Quick Action)
  redact watch                           process ~/Redact/input once (the folder watcher)
  redact restore FILE|- (--doc REDACTED_FILE | --key KEY)   put real values back into text
  redact install | uninstall             folders, folder watcher, Finder Quick Action
"""
import argparse, fcntl, glob, json, os, shutil, sys, time, traceback, uuid

from . import config, extract, pipeline, ui
from .model import Entity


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
    config.ensure_dirs()
    doc, ents = pipeline.scan(a.file, think=a.think, log=say if a.verbose else (lambda *x: None))
    fid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    path = os.path.join(config.WORK, fid + ".json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"source": os.path.abspath(a.file), "sha256": pipeline.sha(a.file),
                   "entities": [e.to_json() for e in ents], "warnings": doc.warnings}, f, indent=1)
    _summary(a.file, ents)
    for w in doc.warnings:
        say(f"  note: {w}")
    say(f"\nFindings saved as: {fid}")
    say(f"Redact everything:   redact apply \"{a.file}\" --findings {fid}")
    say(f"Keep some items:     redact apply \"{a.file}\" --findings {fid} --keep LABEL,LABEL")


def cmd_apply(a):
    p = a.findings if os.path.exists(a.findings) else os.path.join(config.WORK, a.findings + ".json")
    data = json.load(open(p))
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


def cmd_review(a):
    book, last = pipeline.LabelBook(), None
    for f in a.files:
        try:
            if extract.fmt_of(f) is None:
                ui.notify("Redact", f"Can't redact {os.path.basename(f)}: unsupported type"); continue
            r = _process(f, book)
            last = r["output"] if r else last
        except Exception as e:
            ui.notify("Redact", f"Failed on {os.path.basename(f)}: {e}")
            _log_error(f, e)
    if last:
        ui.reveal(last)


def _log_error(path, e):
    os.makedirs(config.LOGS, exist_ok=True)
    with open(os.path.join(config.LOGS, "errors.log"), "a") as f:
        f.write(f"{time.strftime('%F %T')} {os.path.basename(path)}: {type(e).__name__}: {e}\n")
        f.write("".join(traceback.format_tb(e.__traceback__)[-3:]) + "\n")


def _move_original(path, sub=""):
    dest_dir = os.path.join(config.ORIGINALS, sub) if sub else config.ORIGINALS
    os.makedirs(dest_dir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    dest, n = os.path.join(dest_dir, stem + ext), 2
    while os.path.exists(dest):
        dest = os.path.join(dest_dir, f"{stem} ({n}){ext}"); n += 1
    shutil.move(path, dest)


def cmd_watch(a):
    """One pass over the input folder; launchd runs this whenever the folder changes."""
    config.ensure_dirs()
    lock = open(os.path.join(config.LOGS, ".watch.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return   # another pass is running and will pick up new files
    book = pipeline.LabelBook()
    while True:
        files = sorted(f for f in glob.glob(os.path.join(config.INPUT, "*"))
                       if os.path.isfile(f) and not os.path.basename(f).startswith("."))
        if not files:
            return
        f = files[0]
        s1 = os.path.getsize(f); time.sleep(1.5)
        if os.path.getsize(f) != s1:
            continue      # still being copied
        if extract.fmt_of(f) is None:
            ui.notify("Redact", f"Can't redact {os.path.basename(f)}: unsupported type (moved to originals/unsupported)")
            _move_original(f, "unsupported"); continue
        try:
            r = _process(f, book, interactive=not a.no_dialog)
            _move_original(f, "" if r else "skipped")
        except Exception as e:
            _log_error(f, e)
            ui.notify("Redact", f"Failed on {os.path.basename(f)} (moved to originals/failed): {e}")
            _move_original(f, "failed")


def cmd_restore(a):
    key = a.key or pipeline.find_key(a.doc)
    if not key:
        sys.exit("no key found for that redacted file (keys are in ~/Redact/keys)")
    text = sys.stdin.read() if a.file == "-" else open(a.file).read()
    out = pipeline.restore(text, key)
    if a.out:
        fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(out)
        say(f"wrote {a.out}")
    else:
        sys.stdout.write(out)


def main():
    ap = argparse.ArgumentParser(prog="redact", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("file"); s.add_argument("--think", action="store_true"); s.add_argument("-v", "--verbose", action="store_true"); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("apply"); s.add_argument("file"); s.add_argument("--findings", required=True)
    s.add_argument("--keep"); s.add_argument("--keep-category"); s.add_argument("--out"); s.add_argument("-v", "--verbose", action="store_true"); s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("auto"); s.add_argument("files", nargs="+"); s.add_argument("--out"); s.add_argument("--think", action="store_true"); s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument("--show-values", action="store_true", help="also print the values found (for a person at a terminal; never for a cloud agent)"); s.set_defaults(fn=cmd_auto)
    s = sub.add_parser("review"); s.add_argument("files", nargs="+"); s.set_defaults(fn=cmd_review)
    s = sub.add_parser("watch"); s.add_argument("--no-dialog", action="store_true"); s.set_defaults(fn=cmd_watch)
    s = sub.add_parser("restore"); s.add_argument("file"); g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--doc"); g.add_argument("--key"); s.add_argument("-o", "--out"); s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("install"); s.set_defaults(fn=lambda a: __import__("redactor.install", fromlist=["x"]).install())
    s = sub.add_parser("uninstall"); s.set_defaults(fn=lambda a: __import__("redactor.install", fromlist=["x"]).uninstall())
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
