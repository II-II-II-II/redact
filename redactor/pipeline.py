"""scan -> (decide) -> write -> verify -> second round -> report + key.

Outputs (see config.py):
  ~/Redact/output/<name>.redacted.<ext>           the copy: safe to share
  ~/Redact/output/<name>.redacted.report.md       what was removed, by label only
  ~/Redact/keys/<name>.<time>.key.json            label -> real value (0600): never share
The file name is redacted too: "Margaret Thornbury W2.pdf" becomes "[PERSON_1] W2.redacted.pdf".
"""
import hashlib, json, os, re, shutil, tempfile, time

from . import apply, config, detect, extract, llm, verify
from .detect import norm
from .model import Entity


class LabelBook:
    """Shares labels across files processed together, so PERSON_1 is the same person in a
    W-2 and a bank statement redacted in one batch."""
    def __init__(self):
        self.by_value, self.next = {}, {}

    def relabel(self, ents):
        for e in ents:
            keys = [(e.category, norm(e.category, v)) for v in e.values]
            strong = keys
            if e.category == "PERSON":
                # A lone name word ("Thornbury", "Emma") can belong to several people, so it
                # links only a person known by nothing longer.
                strong = [k for k in keys if len(detect._tokens(k[1])) > 1] or keys
            label = next((self.by_value[k] for k in strong if k in self.by_value), None)
            if label is None and e.category == "PERSON":
                # "Margaret A. Thornbury" here, "Margaret Thornbury" there: two shared name
                # words make them one person. A shared surname alone does not (Emma vs Margaret).
                mine = set().union(*map(detect._tokens, e.values))
                theirs = {}
                for (cat, n), lbl in self.by_value.items():
                    if cat == "PERSON":
                        theirs.setdefault(lbl, set()).update(detect._tokens(n))
                for lbl, toks in theirs.items():
                    if len({t for t in mine & toks if len(t) > 1}) >= 2:
                        label = lbl; break
            if label is None:
                self.next[e.category] = self.next.get(e.category, 0) + 1
                label = f"{e.category}_{self.next[e.category]}"
            e.label = label
            for k in keys:
                self.by_value[k] = label
        return ents


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def scan(path, think=False, log=print):
    llm.ensure_server()
    doc = extract.read(path)
    ents = detect.detect(doc, think=think, log=log)
    return doc, ents


def _out_name(path, ents, out_dir):
    stem, ext = os.path.splitext(os.path.basename(path))
    stem = apply.replace_text(stem, detect.Matcher([e for e in ents if e.values]))
    base = os.path.join(out_dir, f"{stem}.redacted{ext.lower()}")
    n = 2
    while os.path.exists(base):
        base = os.path.join(out_dir, f"{stem}.redacted ({n}){ext.lower()}"); n += 1
    return base


def finish(doc, ents, keep=(), out_dir=None, use_model=True, log=print):
    """Write the copy for everything not in `keep` (labels), verify, fix, report.

    The copy is built in the private work folder and moved into the output folder only when
    it is finished and checked: a crash never leaves a half-redacted file where copies that
    are safe to share are expected."""
    config.ensure_dirs()
    out_dir = out_dir or config.OUTPUT
    os.makedirs(out_dir, exist_ok=True)
    keep = set(keep)
    chosen = [e for e in ents if e.label not in keep]
    kept = [e for e in ents if e.label in keep]
    kept_values = [v for e in kept for v in e.values]
    final = _out_name(doc.path, chosen, out_dir)
    work = tempfile.mkdtemp(prefix="out-", dir=config.WORK)
    try:
        out = os.path.join(work, os.path.basename(final))
        t = time.time()
        apply.write(doc, chosen, out)
        log(f"  wrote {os.path.basename(final)} in {time.time() - t:.1f}s")
        added = []
        for rnd in (1, 2):
            res = verify.check(out, chosen, kept_values, use_model=use_model, log=log)
            log(f"  check {rnd}: {len(res['leaks'])} leaks, {len(res['suspects'])} new suspects, {len(res['hidden'])} hidden-data issues")
            if not res["suspects"] or rnd == 2:
                break
            n = {}
            for e in chosen:
                n[e.category] = max(n.get(e.category, 0), int(e.label.rsplit("_", 1)[1]))
            for sp in res["suspects"]:
                cat = sp["category"] if sp["category"] in config.CATEGORIES else "OTHER"
                n[cat] = n.get(cat, 0) + 1
                e = Entity(f"{cat}_{n[cat]}", cat, [sp["text"]], 1, [f"second check ({sp['by']})"], [sp["where"]])
                chosen.append(e); added.append(e)
            apply.write(doc, chosen, out)
        if res is not None and added:
            final = _out_name(doc.path, chosen, out_dir)   # the second check may have found a name the file name holds
        shutil.move(out, final)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    key = _write_key(doc, chosen, kept, final)
    report = _write_report(doc, chosen, kept, added, res, final)
    return {"output": final, "key": key, "report": report, "check": res, "entities": chosen, "kept": kept}


def _write_key(doc, chosen, kept, out):
    os.makedirs(config.KEYS, mode=0o700, exist_ok=True)
    stem = os.path.splitext(os.path.basename(out))[0].replace(".redacted", "")
    path = os.path.join(config.KEYS, f"{stem}.{time.strftime('%Y%m%d-%H%M%S')}.key.json")
    data = {"version": 1, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": os.path.abspath(doc.path), "output": os.path.abspath(out), "output_sha256": sha(out),
            "entities": [{"label": e.label, "category": e.category, "values": e.values} for e in chosen],
            "kept": [{"category": e.category, "values": e.values} for e in kept]}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return path


def _write_report(doc, chosen, kept, added, res, out):
    # Locations can hold personal data too (a sheet or column named after someone).
    m = detect.Matcher([e for e in chosen if e.values])
    safe = lambda w: apply.replace_text(w, m)
    lines = [f"# Redaction report: {os.path.basename(out)}", "",
             f"Made {time.strftime('%Y-%m-%d %H:%M')} on this computer by the local redactor (Qwen4 + GLiNER + patterns).",
             "Labels are consistent: the same label always means the same person or value.", ""]
    by_cat = {}
    for e in chosen:
        by_cat.setdefault(e.category, []).append(e)
    lines.append("| Label | Kind | Times | Found by | Where |")
    lines.append("|---|---|---:|---|---|")
    for cat in config.CATEGORIES:
        for e in by_cat.get(cat, []):
            lines.append(f"| {e.label} | {config.CATEGORIES[cat]} | {e.count} | {', '.join(e.sources)} | {safe(', '.join(e.where[:3]))} |")
    if kept:
        lines += ["", "Kept on request (not redacted): " + ", ".join(
            f"{sum(1 for e in kept if e.category == c)} {c.lower().replace('_', ' ')}" for c in sorted({e.category for e in kept}))]
    if added:
        lines += ["", f"The second check found {len(added)} more item(s), now redacted: " + ", ".join(e.label for e in added)]
    lines += ["", "## Check of the finished file"]
    if res["leaks"]:
        lines.append(f"- **{len(res['leaks'])} removed value(s) still visible**: " + "; ".join(f"{l['label']} ({safe(l['where'])})" for l in res["leaks"][:10]))
    else:
        lines.append("- None of the removed values appear anywhere in the file, including hidden parts.")
    if res["suspects"]:
        lines.append(f"- {len(res['suspects'])} possible item(s) still to look at: " + "; ".join(f"{s['category']} ({safe(s['where'])})" for s in res["suspects"][:10]))
    lines += [f"- {h}" for h in res["hidden"]] or ["- Hidden data removed: metadata, authors, comments, tracked changes, attachments, EXIF/GPS."]
    if doc.warnings:
        lines += ["", "## Notes"] + [f"- {safe(w)}" for w in dict.fromkeys(doc.warnings)]
    lines += ["", "No redaction tool is perfect. Skim the copy before sharing anything highly sensitive."]
    path = os.path.splitext(out)[0] + ".report.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def restore(text, key_path):
    """Put real values back into text that uses this file's labels (e.g. an AI's answer)."""
    with open(key_path, encoding="utf-8") as f:
        data = json.load(f)
    table = {e["label"]: e["values"][0] for e in data["entities"] if e["values"]}
    return re.sub(r"\[([A-Z_]+_\d+)\]", lambda mm: table.get(mm.group(1), mm.group(0)), text)


def find_key(redacted_path):
    h, ap = sha(redacted_path), os.path.abspath(redacted_path)
    best = None
    for f in sorted(os.listdir(config.KEYS), reverse=True):
        if f.endswith(".key.json"):
            with open(os.path.join(config.KEYS, f), encoding="utf-8") as fh:
                d = json.load(fh)
            if d.get("output_sha256") == h:
                return os.path.join(config.KEYS, f)
            if d.get("output") == ap and best is None:
                best = os.path.join(config.KEYS, f)
    return best
