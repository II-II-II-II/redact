"""Read any supported file into Units (see model.py).

PDF pages with real text use the text layer. Pages that are images (scans), and image
files, are read with Apple Vision OCR; their Units keep the OCR lines so a match can be
mapped back to a box. Word and Excel are read from their XML, including the places people
forget: headers, footers, comments, tracked deletions, document properties.
"""
import csv, io, os, re, tempfile, zipfile

import pymupdf
from PIL import Image, ImageOps

from . import ocr
from .model import Doc, Unit

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".bmp", ".gif"}
SUPPORTED = {".pdf", ".docx", ".xlsx", ".csv", ".tsv"} | IMAGE_EXT
OCR_DPI = 200


def fmt_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXT:
        return "image"
    return {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".csv": "csv", ".tsv": "csv"}.get(ext)


def read(path):
    fmt = fmt_of(path)
    if fmt is None:
        raise ValueError(f"unsupported file type: {os.path.basename(path)} "
                         f"(supported: {', '.join(sorted(SUPPORTED))})")
    doc = Doc(path=path, fmt=fmt)
    {"pdf": _pdf, "image": _image, "docx": _docx, "xlsx": _xlsx, "csv": _csv}[fmt](doc)
    return doc


class OcrPage:
    """OCR lines for one page or image, joined into text with an offset for each line."""
    def __init__(self, image_path, size):
        self.image_path, self.size = image_path, size      # size = (w, h) in pixels
        self.lines = ocr.read(image_path)
        self.offsets, parts, pos = [], [], 0
        for ln in self.lines:
            self.offsets.append(pos); parts.append(ln.text); pos += len(ln.text) + 1
        self.text = "\n".join(parts)

    def boxes(self, start, end):
        """Normalized boxes covering text[start:end] (one per OCR line touched)."""
        out = []
        for ln, off in zip(self.lines, self.offsets):
            a, b = max(start, off), min(end, off + len(ln.text))
            if a < b:
                out.append(ln.span_bbox(a - off, b - off))
        return out


def _tmp_png(im):
    fd, p = tempfile.mkstemp(suffix=".png", prefix="redact-"); os.close(fd)
    im.save(p); return p


def _pdf(doc):
    pdf = pymupdf.open(doc.path)
    if pdf.needs_pass:
        raise ValueError("the PDF is password-protected; remove the password first")
    doc.info["pages"] = len(pdf)
    md = {k: v for k, v in (pdf.metadata or {}).items() if v and k not in ("format", "encryption")}
    if md:
        doc.units.append(Unit("meta", "\n".join(f"{k}: {v}" for k, v in md.items()), "document properties", "meta"))
    for i, page in enumerate(pdf):
        text = page.get_text("text")
        widgets = [w for w in page.widgets() if w.field_value not in (None, "", "Off")]
        if widgets:
            text += "\n" + "\n".join(f"{w.field_name}: {w.field_value}" for w in widgets)
        img_area = sum(r.get_area() for img in page.get_images(full=True)
                       for r in page.get_image_rects(img[0])) / max(page.rect.get_area(), 1)
        if len(text.strip()) < 25 and img_area > 0.3 or img_area > 0.15:
            # A scan, or a page with a big picture that may hold text: OCR the rendered page.
            pix = page.get_pixmap(dpi=OCR_DPI)
            path = _tmp_png(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
            op = OcrPage(path, (pix.width, pix.height))
            if len(text.strip()) < 25:
                doc.units.append(Unit(f"p{i}", op.text, f"page {i + 1} (scanned)", "ocr", ref=op))
            else:
                doc.units.append(Unit(f"p{i}", text, f"page {i + 1}", "text"))
                doc.units.append(Unit(f"p{i}img", op.text, f"page {i + 1} (images)", "ocr", ref=op))
            low = [ln for ln in op.lines if ln.conf < 0.5]
            if low:
                doc.warnings.append(f"page {i + 1}: {len(low)} line(s) were hard to read (handwriting or poor scan); check them")
        else:
            doc.units.append(Unit(f"p{i}", text, f"page {i + 1}", "text"))
        for a in page.annots() or []:
            c = (a.info or {}).get("content") or ""
            if c.strip():
                doc.units.append(Unit(f"p{i}a{a.xref}", c, f"page {i + 1} comment", "meta"))
    if pdf.embfile_count():
        doc.warnings.append(f"{pdf.embfile_count()} attached file(s) inside the PDF will be removed")


def _image(doc):
    im = Image.open(doc.path) if not doc.path.lower().endswith((".heic", ".heif")) else _open_heic(doc.path)
    im = ImageOps.exif_transpose(im).convert("RGB")
    exif = Image.open(doc.path).getexif() if not doc.path.lower().endswith((".heic", ".heif")) else {}
    if exif and (0x8825 in exif or 0x010F in exif or 0x9003 in exif):
        doc.info["had_exif"] = True
    path = _tmp_png(im)
    op = OcrPage(path, im.size)
    doc.units.append(Unit("img", op.text, "image", "ocr", ref=op))


def _open_heic(p):
    import pillow_heif
    pillow_heif.register_heif_opener()
    return Image.open(p)


# ---- Office files: text lives in XML, split into runs ----

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _xml_paragraph_texts(xml, para_tag, text_tags):
    from lxml import etree
    root = etree.fromstring(xml)
    out = []
    for p in root.iter(para_tag):
        t = "".join(n.text or "" for n in p.iter(*text_tags))
        if t.strip():
            out.append(t)
    return out


def _docx(doc):
    with zipfile.ZipFile(doc.path) as z:
        names = z.namelist()
        order = (["word/document.xml"] + sorted(n for n in names if re.match(r"word/(header|footer)\d*\.xml", n))
                 + [n for n in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml") if n in names])
        for part in order:
            where = os.path.basename(part)[:-4]
            paras = _xml_paragraph_texts(z.read(part), W + "p", (W + "t", W + "instrText"))
            deleted = _xml_paragraph_texts(z.read(part), W + "del", (W + "delText",))
            if deleted:   # tracked deletions: removed from the copy, but listed in the key
                doc.units.append(Unit(f"{where}-deleted", "\n".join(deleted), f"{where} (tracked deletions)", "meta"))
            # Group paragraphs into units of ~3000 chars so the model sees context.
            buf, n = [], 0
            for t in paras:
                buf.append(t)
                if sum(map(len, buf)) > 3000:
                    doc.units.append(Unit(f"{where}{n}", "\n".join(buf), where, "text")); buf, n = [], n + 1
            if buf:
                doc.units.append(Unit(f"{where}{n}", "\n".join(buf), where, "meta" if where == "comments" else "text"))
        _props(z, doc)
        if "word/comments.xml" in names:
            doc.warnings.append("comments will be removed from the copy")
        if b"<w:del " in z.read("word/document.xml"):
            doc.warnings.append("tracked changes: deleted text will be removed, insertions accepted")
        _office_media(z, doc, "word/media/")


def _props(z, doc):
    for part in ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml"):
        if part in z.namelist():
            txt = re.sub(r"<[^>]+>", "\n", z.read(part).decode("utf-8", "replace"))
            txt = "\n".join(l.strip() for l in txt.splitlines() if l.strip())
            if txt:
                doc.units.append(Unit(part, txt, "document properties", "meta"))


def _office_media(z, doc, prefix):
    for name in z.namelist():
        if name.startswith(prefix) and os.path.splitext(name)[1].lower() in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff"):
            try:
                im = Image.open(io.BytesIO(z.read(name))).convert("RGB")
            except Exception:
                continue
            if im.width * im.height < 120 * 120:
                continue
            op = OcrPage(_tmp_png(im), im.size)
            op.member = name
            if op.text.strip():
                doc.units.append(Unit("media:" + name, op.text, f"picture {os.path.basename(name)}", "ocr", ref=op))
            doc.info.setdefault("media", []).append(name)


def _xlsx(doc):
    import openpyxl
    wb = openpyxl.load_workbook(doc.path, data_only=False)
    for ws in wb.worksheets:
        doc.units.append(Unit(f"sheet:{ws.title}", ws.title, f"sheet name '{ws.title}'", "header"))
        rows = list(ws.iter_rows(values_only=False))
        header = [str(c.value) if c.value is not None else "" for c in rows[0]] if rows else []
        for r in rows:
            for c in r:
                if c.value is not None and str(c.value).strip():
                    col = header[c.column - 1] if c.row > 1 and c.column - 1 < len(header) else ""
                    doc.units.append(Unit(f"{ws.title}!{c.coordinate}", str(c.value),
                                          f"sheet '{ws.title}' {c.coordinate}" + (f" ({col})" if col else ""),
                                          "cell", ref={"sheet": ws.title, "col": col, "row": c.row}))
                if c.comment and c.comment.text.strip():
                    doc.units.append(Unit(f"{ws.title}!{c.coordinate}#comment", c.comment.text,
                                          f"comment on '{ws.title}' {c.coordinate}", "meta"))
        doc.info.setdefault("sheets", []).append(ws.title)
    with zipfile.ZipFile(doc.path) as z:
        _props(z, doc)
        if any(n.startswith("xl/comments") or n.startswith("xl/threadedComments") for n in z.namelist()):
            doc.warnings.append("cell comments will be removed from the copy")
        _office_media(z, doc, "xl/media/")


def _csv(doc):
    raw = open(doc.path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc); break
        except UnicodeDecodeError:
            continue
    doc.info["encoding"] = enc
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if doc.path.lower().endswith(".tsv") else csv.excel
    doc.info["delimiter"] = dialect.delimiter
    rows = list(csv.reader(io.StringIO(text), dialect))
    header = rows[0] if rows else []
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row):
            if v.strip():
                col = header[c_i] if r_i > 0 and c_i < len(header) else ""
                doc.units.append(Unit(f"r{r_i}c{c_i}", v, f"row {r_i + 1}" + (f", column {col}" if col else ""),
                                      "cell" if r_i else "header", ref={"sheet": "", "col": col, "row": r_i + 1}))
