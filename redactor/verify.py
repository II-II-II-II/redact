"""Check a redacted file the way an outsider would see it.

The output is read back with the same extractors (scans and pictures are OCR'd again), and:
  leaks     any removed value still present, in any spelling the matcher knows
  suspects  new pattern hits, and anything Qwen4 still reads as personal
  hidden    metadata, EXIF, comments, authors left behind
Office files are also searched part by part in their XML, beyond what extraction reads.
"""
import re, zipfile

import pymupdf
from lxml import etree
from PIL import Image

from . import extract, llm, patterns
from .detect import Matcher, _chunks, _fits, norm

LABEL = re.compile(r"\[[A-Z_]+_\d+\]|\[comment removed\]")
# OCR reads our own labels back imperfectly: "[PERSON_4]" as "|PERSON_4]", "(PERSON 4)",
# "¡PERSON_T" or "MEDICAL_ ID_1]". Digits can come back as look-alike letters.
_S = r"[\s_.]{0,2}"
_CATS = (r"(?:PERSON|SSN|TAX" + _S + r"ID|ACCOUNT|CARD|ROUTING|ADDRESS|PHONE|EMAIL|DOB|ID" + _S + r"NUMBER|MEDICAL"
         + _S + r"ID|HEALTH|ORG|IP|URL|VEHICLE|OTHER|SIGNATURE|PHOTO)")
FUZZY = re.compile(r"[\[\(|{lI1¡!]?\s?" + _CATS + r"[\s_.,-]{0,2}[\dTIlOoSZB|!]{1,3}\s?[\]\)|}lI1!]?(?![A-Za-z0-9]|\.\d)")
# The second look may only add hard identifiers; organizations and health details are
# judgment calls the first pass made with the whole document in view.
SECOND_LOOK = {"PERSON", "SSN", "TAX_ID", "ACCOUNT", "CARD", "ADDRESS", "PHONE", "EMAIL", "DOB",
               "ID_NUMBER", "MEDICAL_ID", "IP", "VEHICLE"}


def _strip_labels(text):
    text = LABEL.sub(lambda mm: " " * len(mm.group()), text)
    return FUZZY.sub(lambda mm: " " * len(mm.group()), text)


def check(out_path, ents, kept_values=(), use_model=True, log=lambda *a: None):
    m = Matcher([e for e in ents if e.values])
    kept = {norm("PERSON", v) for v in kept_values} | {re.sub(r"\D", "", v) for v in kept_values if re.sub(r"\D", "", v)}
    out = extract.read(out_path)
    res = {"leaks": [], "suspects": [], "hidden": []}
    for u in out.units:
        t = _strip_labels(u.text)
        for s, e, ent in m.find(t):
            res["leaks"].append({"label": ent.label, "where": u.where})
        for s, e, cat, val in patterns.find(t):
            if norm(cat, val) not in kept and norm("PERSON", val) not in kept:
                res["suspects"].append({"text": val, "category": cat, "where": u.where, "by": "pattern"})
    if out.fmt in ("docx", "xlsx"):
        with zipfile.ZipFile(out_path) as z:
            for name in z.namelist():
                if name.endswith((".xml", ".rels")):
                    raw = re.sub(r"<[^>]+>", " ", z.read(name).decode("utf-8", "replace"))
                    for s, e, ent in m.find(_strip_labels(raw)):
                        res["leaks"].append({"label": ent.label, "where": f"inside {name}"})
                    if name == "docProps/core.xml" and re.search(r"<dc:creator>[^<]+<|<cp:lastModifiedBy>[^<]+<", z.read(name).decode()):
                        res["hidden"].append("author still in document properties")
    if out.fmt == "pdf":
        pdf = pymupdf.open(out_path)
        if any(v for k, v in (pdf.metadata or {}).items() if k not in ("format", "encryption", "producer", "creator", "creationDate", "modDate")):
            res["hidden"].append("PDF metadata not empty")
        if pdf.embfile_count():
            res["hidden"].append("attachments still inside the PDF")
        if any(list(p.widgets()) or list(p.annots()) for p in pdf):
            res["hidden"].append("form fields or annotations still present")
    if out.fmt == "image" and not out_path.lower().endswith((".heic", ".heif")):
        if dict(Image.open(out_path).getexif()):
            res["hidden"].append("EXIF metadata still present")
    if use_model:
        text_units = [u for u in out.units if u.kind != "header"]
        for chunk in _chunks(text_units):
            text = "\n\n".join(p for _, p in chunk)
            if not _strip_labels(text).strip():
                continue
            for it in llm.leftovers(text):
                v = it["text"].strip()
                # Only values shaped like their category count: "MRN" is not a medical ID,
                # "Portland" is not an address.
                if (it["category"] not in SECOND_LOOK or FUZZY.search(v) or not _fits(it["category"], v)
                        or (it["category"] == "ADDRESS" and not re.search(r"\d", v))
                        or len(v) < 2 or LABEL.fullmatch(v) or "[" in v or norm("PERSON", v) in kept
                        or norm(it["category"], v) in kept or v.lower() not in _strip_labels(text).lower()):
                    continue
                res["suspects"].append({"text": v, "category": it["category"], "where": chunk[0][0].where, "by": "qwen"})
    seen, uniq = set(), []
    for s in res["suspects"]:
        k = (s["category"], norm(s["category"], s["text"]))
        if k not in seen:
            seen.add(k); uniq.append(s)
    res["suspects"] = uniq
    return res
