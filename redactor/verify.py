"""Check a redacted file the way an outsider would see it.

The output is read back with the same extractors (scans and pictures are OCR'd again), and:
  leaks     any removed value still present, in any spelling the matcher knows
  suspects  new pattern hits, and anything Qwen4 still reads as personal
  hidden    metadata, EXIF, comments, authors left behind
Office files are also searched part by part in their XML, beyond what extraction reads.
"""
import io, re, zipfile

import pymupdf
from lxml import etree
from PIL import Image

from . import extract, llm, patterns
from .detect import NUMERIC, Matcher, _chunks, _fits, norm
from .extract import PACKAGES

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


def _toll_free(v):
    """1-800 and similar numbers belong to businesses (the first pass leaves them too)."""
    d = re.sub(r"\D", "", v)
    d = d[1:] if len(d) == 11 and d.startswith("1") else d
    return len(d) == 10 and d[:3] in ("800", "833", "844", "855", "866", "877", "888", "900")


def _xml_leaks(data, m):
    """Removed values still in an XML part: element text, and attribute values the way the
    writer reads them (identifiers skipped, numbers only where attributes hold text)."""
    from .apply import ID_ATTRS, SWEEP_ATTRS
    try:
        root = etree.fromstring(data)
    except etree.XMLSyntaxError:
        return [ent for _, _, ent in m.find(_strip_labels(data.decode("utf-8", "replace")))]
    out = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for t in (el.text, el.tail):
            if t:
                out += [ent for _, _, ent in m.find(_strip_labels(t))]
        for k, v in el.attrib.items():
            ln = etree.QName(k).localname
            if ID_ATTRS.match(ln):
                continue
            for s, e, ent in m.find(_strip_labels(v)):
                if ln in SWEEP_ATTRS or (ent.category not in NUMERIC and re.search(r"[^\W\d_]", v[s:e])):
                    out.append(ent)
    return out


def _check_package(z, m, res, prefix):
    for name in z.namelist():
        where = f"{prefix}{name}"
        data = z.read(name)
        if re.match(r"docProps/thumbnail\.", name):
            res["hidden"].append(f"thumbnail picture still inside ({where})")
        if name.endswith((".xml", ".rels", ".vml")):
            for ent in _xml_leaks(data, m):
                res["leaks"].append({"label": ent.label, "where": f"inside {where}"})
            if name == "docProps/core.xml" and re.search(rb"<dc:creator>[^<]+<|<cp:lastModifiedBy>[^<]+<", data):
                res["hidden"].append("author still in document properties")
            if name.endswith(".rels") and re.search(rb'TargetMode="External"', data) and re.search(rb'Target="(?:file:(?!///redacted)|[A-Za-z]:[\\/]|\\\\)', data):
                res["hidden"].append(f"a file path still in links ({where})")
        elif name.lower().endswith(PACKAGES):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    _check_package(inner, m, res, f"{where} > ")
            except zipfile.BadZipFile:
                pass
        elif not name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".odttf", ".ttf")):
            for v, ent in zip(m.values, m.ents):
                if len(v) >= 4 and any(b in data for b in (v.encode("utf-16-le"), v.encode("utf-8"))):
                    res["leaks"].append({"label": ent.label, "where": f"inside {where}"})


def _check_pdf(path, m, res):
    """The file's own structure, beyond what a reader shows: strings in any object, text left
    in content streams, and the parts that should be gone."""
    from .apply import _decode_pdf_string, _pdf_strings
    with open(path, "rb") as f:
        pdf = pymupdf.open("pdf", f.read())
    if any(v for k, v in (pdf.metadata or {}).items() if k not in ("format", "encryption", "producer", "creator", "creationDate", "modDate")):
        res["hidden"].append("PDF metadata not empty")
    if pdf.embfile_count():
        res["hidden"].append("attachments still inside the PDF")
    if any(list(p.widgets()) or list(p.annots()) for p in pdf):
        res["hidden"].append("form fields or annotations still present")
    cat = pdf.pdf_catalog()
    for key, what in (("OpenAction", "an action that runs on open"), ("AcroForm", "form data"), ("StructTreeRoot", "tagged-PDF text"),
                      ("Names/JavaScript", "JavaScript")):
        if pdf.xref_get_key(cat, key)[0] != "null":
            res["hidden"].append(f"{what} still in the PDF")
    if any(pdf.xref_get_key(p.xref, "Thumb")[0] != "null" for p in pdf):
        res["hidden"].append("page thumbnails still in the PDF")
    for xref in range(1, pdf.xref_length()):
        try:
            stream = pdf.xref_is_stream(xref)
            if stream and pdf.xref_get_key(xref, "Subtype")[1] in ("/Image", "/Type1C", "/CIDFontType0C", "/OpenType"):
                continue
            src = pdf.xref_stream(xref).decode("latin-1") if stream else pdf.xref_object(xref, compressed=False)
        except Exception:
            continue
        if not src or ("(" not in src and "<" not in src):
            continue
        for s, e, raw in _pdf_strings(src):
            for _, _, ent in m.find(_strip_labels(_decode_pdf_string(raw))):
                res["leaks"].append({"label": ent.label, "where": f"inside the PDF structure (object {xref})"})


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
            _check_package(z, m, res, "")
    if out.fmt == "pdf":
        _check_pdf(out_path, m, res)
    if out.fmt == "image" and not out_path.lower().endswith((".heic", ".heif")):
        # Privacy tags only: a TIFF always carries size and compression tags.
        with Image.open(out_path) as im:
            exif = im.getexif()
        if any(t in exif for t in (0x010F, 0x0110, 0x013B, 0x8825, 0x9003, 0x010E, 0x8298, 0x9C9D, 0xA430, 0xA431, 0x0131)):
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
                        or (it["category"] == "PHONE" and _toll_free(v))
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
