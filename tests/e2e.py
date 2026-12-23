#!/usr/bin/env python3
"""End-to-end test: build the fake corpus, redact every file into a throwaway REDACT_HOME,
then read each output with independent readers (not the redactor's own extractors) and
compare against truth.json.

    ./tests/run.sh                    # all documents (Windows: python tests\e2e.py)
    ./tests/run.sh letter.docx w2_2025.pdf

Needs the local model (started if it isn't running). Exit code 1 on any leak or
over-redaction."""
import json, os, re, subprocess, sys, tempfile, time, zipfile

for k, v in (("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "1"), ("HF_HUB_DISABLE_TELEMETRY", "1"),
             ("TOKENIZERS_PARALLELISM", "false")):
    os.environ.setdefault(k, v)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, "tests", "corpus")
TMP = tempfile.mkdtemp(prefix="redact-e2e-")
os.environ["REDACT_HOME"] = os.path.join(TMP, "home")
sys.path.insert(0, ROOT)

if not os.path.exists(os.path.join(CORPUS, "truth.json")):
    subprocess.run([sys.executable, os.path.join(ROOT, "tests", "make_corpus.py"), CORPUS], check=True)

from redactor import pipeline, config, ocr   # noqa: E402  (after REDACT_HOME is set)
import pymupdf                                 # noqa: E402
from PIL import Image                          # noqa: E402

truth = json.load(open(os.path.join(CORPUS, "truth.json"), encoding="utf-8"))
files = sys.argv[1:] or list(truth)
book = pipeline.LabelBook()


def independent_text(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":       # text layer + metadata + OCR of the rendered pages
        d = pymupdf.open(path)
        t = "\n".join(p.get_text() for p in d) + "\n" + json.dumps(d.metadata)
        for i, p in enumerate(d):
            fn = os.path.join(TMP, f"page{i}.png")
            p.get_pixmap(dpi=200).save(fn)
            t += "\n" + "\n".join(l.text for l in ocr.read(fn))
        return t
    if ext in (".docx", ".xlsx"):   # every XML part, text and attribute values
        with zipfile.ZipFile(path) as z:
            parts = [z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".xml", ".rels"))]
        return "\n".join(re.sub(r"<[^>]+>", " ", x) + " " + " ".join(re.findall(r'="([^"]*)"', x)) for x in parts)
    if ext in (".csv", ".tsv"):
        return open(path, encoding="utf-8", errors="replace").read()
    if ext in (".jpg", ".jpeg", ".png"):
        return "\n".join(l.text for l in ocr.read(path)) + "\nEXIF:" + str(dict(Image.open(path).getexif()))
    return open(path, encoding="utf-8", errors="replace").read()


def present(v, text):
    if re.search(r"\d", v) and len(re.sub(r"\D", "", v)) >= 4 and not re.search(r"[A-Za-z]{3,}", v):
        return re.sub(r"\D", "", v) in re.sub(r"\D", "", text)     # numbers: ignore separators
    sq = lambda s: re.sub(r"\s+", " ", s).lower()
    return sq(v) in sq(text)


leaks_total = over_total = 0
for f in files:
    t0 = time.time()
    print(f"\n=== {f}", flush=True)
    doc, ents = pipeline.scan(os.path.join(CORPUS, f), log=lambda *a: None)
    book.relabel(ents)
    r = pipeline.finish(doc, ents, log=print)
    txt = independent_text(r["output"])
    leaks = [p for p in truth[f]["pii"] if present(p, txt)]
    leaks += [f"file name: {p}" for p in truth[f].get("name_pii", []) if p.lower() in os.path.basename(r["output"]).lower()]
    over = [k for k in truth[f]["keep"] if not present(k, txt)]
    if truth[f].get("exif_gps") and ("34853" in txt or "Apple" in txt.split("EXIF:")[-1]):
        leaks.append("EXIF GPS")
    leaks_total += len(leaks)
    over_total += len(over)
    print(f"  -> {os.path.basename(r['output'])}  {time.time() - t0:.0f}s  entities={len(r['entities'])}"
          f"  LEAKS={leaks}  LOST-KEEP={over}", flush=True)

print(f"\nTOTAL leaks={leaks_total} over-redactions={over_total}   (outputs in {config.OUTPUT})")
sys.exit(1 if leaks_total or over_total else 0)
