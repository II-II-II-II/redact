"""Read any supported file into Units (see model.py).

The goal is that nothing the file holds is out of the detectors' sight:
  PDF     every page is read twice: its text layer and OCR of the rendered page (Apple Vision
          on macOS, RapidOCR elsewhere; see ocr.py).
          OCR joins in when it sees text the layer lacks (scans, text drawn as shapes, fonts
          whose characters don't decode). Hidden layers are switched on and crop boxes widened
          to the whole page while reading, so text outside the visible area is read too.
  Office  the body and every other part people forget: headers, footers, comments, tracked
          deletions, properties, glossary, charts, pivot caches, link targets, document
          variables, embedded workbooks, pictures (OCR'd)
  CSV     any encoding Excel writes, including UTF-16
  images  every page of a multi-page TIFF
"""
import atexit, csv, io, os, re, shutil, tempfile, unicodedata, zipfile

import pymupdf
from PIL import Image, ImageOps, ImageSequence

from . import ocr
from .model import Doc, Unit

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".bmp", ".gif"}
SUPPORTED = {".pdf", ".docx", ".xlsx", ".csv", ".tsv"} | IMAGE_EXT
OCR_DPI = 200
# Ligatures as separate letters ("ﬃ" -> "ffi"), and no clipping to the media box.
TEXT_FLAGS = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES & ~pymupdf.TEXT_MEDIABOX_CLIP
RAW_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_LIGATURES & ~pymupdf.TEXT_MEDIABOX_CLIP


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
    # The file name can hold a name the content doesn't ("Delroy taxes.pdf").
    doc.units.append(Unit("filename", os.path.splitext(os.path.basename(path))[0], "file name", "meta"))
    return doc


# ---- scratch files: rendered pages of the original. They hold the same personal data, so
# they live in one private folder that is deleted when the process ends.
_TMP = None


def _tmp_png(im, dpi=None):
    global _TMP
    if _TMP is None:
        _TMP = tempfile.mkdtemp(prefix="redact-")          # 0700
        atexit.register(shutil.rmtree, _TMP, True)
    fd, p = tempfile.mkstemp(suffix=".png", dir=_TMP); os.close(fd)
    im.save(p, dpi=(dpi, dpi)) if dpi else im.save(p)
    return p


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


# ---------------- PDF ----------------

def set_key(pdf, xref, path, value):
    """xref_set_key along a path like "OCProperties/D/OFF" that may pass through indirect
    objects (PyMuPDF follows them when reading a path, not when writing one)."""
    parts = path.split("/")
    for i, part in enumerate(parts[:-1]):
        t, v = pdf.xref_get_key(xref, part)
        if t == "xref":
            xref = int(v.split()[0])
        elif t == "dict":
            pdf.xref_set_key(xref, "/".join(parts[i:]), value)
            return
        else:
            return
    pdf.xref_set_key(xref, parts[-1], value)


def open_pdf(path):
    """Open a PDF the way the redactor reads and writes it: hidden layers on, every crop box
    widened to the media box. Returns (doc, crops, hidden): the original crop boxes and the
    layers that were off, for the writer to put back."""
    with open(path, "rb") as f:     # from memory: Windows can't move a file that is still open
        pdf = pymupdf.open("pdf", f.read())
    if pdf.needs_pass:
        raise ValueError("the PDF is password-protected; remove the password first")
    if pdf.is_pdf:
        cat = pdf.pdf_catalog()
        off = pdf.xref_get_key(cat, "OCProperties/D/OFF")
        hidden = off[1] if off[0] == "array" and off[1].strip("[] ") else None
        if hidden:
            set_key(pdf, cat, "OCProperties/D/OFF", "[]")
            pdf = pymupdf.open("pdf", pdf.tobytes())
    else:
        hidden = None
    crops = []
    for page in pdf:
        crops.append(pymupdf.Rect(page.cropbox))
        if page.cropbox != page.mediabox:
            page.set_cropbox(page.mediabox)
    return pdf, crops, hidden


def _words(text):
    return {w for w in re.findall(r"[^\W_]{3,}", unicodedata.normalize("NFKC", text).casefold())}


def ocr_adds_text(ocr_text, layer_text):
    """True when the printed page shows words its text layer doesn't have: text drawn as
    shapes, or a font whose characters don't decode."""
    seen, layer = _words(ocr_text), _words(layer_text)
    missing = seen - layer
    bad = sum(1 for c in layer_text if c == "�" or unicodedata.category(c) in ("Cc", "Co")) - layer_text.count("\n") - layer_text.count("\t")
    return (len(missing) >= 3 and len(missing) >= 0.15 * max(len(seen), 1)) or bad > 0.05 * max(len(layer_text), 1)


def _pdf(doc):
    pdf, crops, hidden = open_pdf(doc.path)
    doc.info["pages"] = len(pdf)
    if hidden:
        doc.warnings.append("hidden layers were read too")
    if any(c != p.mediabox for c, p in zip(crops, pdf)):
        doc.warnings.append("content outside the visible page area was read; it is removed from the copy")
    md = {k: v for k, v in (pdf.metadata or {}).items() if v and k not in ("format", "encryption")}
    if md:
        doc.units.append(Unit("meta", "\n".join(f"{k}: {v}" for k, v in md.items()), "document properties", "meta"))
    toc = pdf.get_toc(simple=True)
    if toc:
        doc.units.append(Unit("toc", "\n".join(t[1] for t in toc), "bookmarks", "meta"))
    for i, page in enumerate(pdf):
        text = page.get_text("text", flags=TEXT_FLAGS)
        widgets = [w for w in page.widgets() if w.field_value not in (None, "", "Off")]
        if widgets:
            text += "\n" + "\n".join(f"{w.field_name}: {w.field_value}" for w in widgets)
        img_area = sum(r.get_area() for img in page.get_images(full=True)
                       for r in page.get_image_rects(img[0])) / max(page.rect.get_area(), 1)
        pix = page.get_pixmap(dpi=OCR_DPI)
        op = OcrPage(_tmp_png(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), OCR_DPI), (pix.width, pix.height))
        if len(text.strip()) < 25 and op.text.strip():
            doc.units.append(Unit(f"p{i}", op.text, f"page {i + 1} (scanned)", "ocr", ref=op))
            if text.strip():
                doc.units.append(Unit(f"p{i}t", text, f"page {i + 1}", "text"))
        else:
            doc.units.append(Unit(f"p{i}", text, f"page {i + 1}", "text"))
            drawn = ocr_adds_text(op.text, text)
            if img_area > 0.15 or drawn:
                doc.units.append(Unit(f"p{i}img", op.text, f"page {i + 1} (as printed)", "ocr", ref=op))
            if drawn:
                doc.info.setdefault("drawn_text_pages", []).append(i)
                doc.warnings.append(f"page {i + 1}: some text is only readable as an image (drawn as shapes or an undecodable font); it was OCR'd")
        low = [ln for ln in op.lines if ln.conf < 0.5]
        if low and img_area > 0.15:
            doc.warnings.append(f"page {i + 1}: {len(low)} line(s) were hard to read (handwriting or poor scan); check them")
        for a in page.annots() or []:
            c = (a.info or {}).get("content") or ""
            if c.strip():
                doc.units.append(Unit(f"p{i}a{a.xref}", c, f"page {i + 1} comment", "meta"))
    if pdf.embfile_count():
        doc.warnings.append(f"{pdf.embfile_count()} attached file(s) inside the PDF will be removed")
    pdf.close()


# ---------------- images ----------------

def image_frames(path):
    """The pages of an image file, upright (EXIF orientation applied). Only TIFF keeps
    several pages; other formats are read as one picture."""
    with (Image.open(path) if not path.lower().endswith((".heic", ".heif")) else _open_heic(path)) as src:
        many = src.format == "TIFF" and getattr(src, "n_frames", 1) > 1
        frames = [f.copy() for f in ImageSequence.Iterator(src)] if many else [src.copy()]
        exif = src.getexif()
    out = []
    for f in frames:
        if not many and exif:
            f.info["exif"] = exif.tobytes()     # copy() keeps the pixels; orientation lives in EXIF
        out.append(ImageOps.exif_transpose(f))
    return out


def _image(doc):
    frames = image_frames(doc.path)
    if not doc.path.lower().endswith((".heic", ".heif")):
        with Image.open(doc.path) as im:
            exif = im.getexif()
        if exif and (0x8825 in exif or 0x010F in exif or 0x9003 in exif):
            doc.info["had_exif"] = True
    for k, im in enumerate(frames):
        im = im.convert("RGB")
        op = OcrPage(_tmp_png(im), im.size)
        doc.units.append(Unit("img" if k == 0 else f"img{k}", op.text, "image" if len(frames) == 1 else f"page {k + 1}", "ocr", ref=op))


def _open_heic(p):
    import pillow_heif
    pillow_heif.register_heif_opener()
    return Image.open(p)


# ---- Office files: text lives in XML, split into runs ----

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
# Parts with no free text worth reading (formatting, fonts, numbering, bookkeeping).
_NO_TEXT = re.compile(r"(?:^|/)(?:styles|stylesWithEffects|theme\d*|fontTable|numbering|webSettings|settings|"
                      r"commentsIds|commentsExtensible|calcChain|itemProps\d*|pivotCacheRecords\d*|"
                      r"printerSettings\d*|vbaData)\.xml$|^\[Content_Types\]\.xml$")
PACKAGES = (".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm")


def _xml_paragraph_texts(xml, para_tag, text_tags):
    from lxml import etree
    root = etree.fromstring(xml)
    out = []
    for p in root.iter(para_tag):
        t = "".join(n.text or "" for n in p.iter(*text_tags))
        if t.strip():
            out.append(t)
    return out


def _part_text(data, name):
    """Free text of any XML part: text nodes, plus attribute values that hold data (pivot
    cache items, document variables, people's names)."""
    from lxml import etree
    try:
        root = etree.fromstring(data)
    except etree.XMLSyntaxError:
        return re.sub(r"<[^>]+>", " ", data.decode("utf-8", "replace"))
    bits = [t.strip() for t in root.itertext() if t.strip()]
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for k, v in el.attrib.items():
            ln = etree.QName(k).localname
            if (ln == "v" and "pivotCache" in name) or ln in ("displayName", "userId", "author") \
                    or (ln == "val" and etree.QName(el).localname == "docVar"):
                bits.append(v)
    return "\n".join(bits)


def _links(z):
    """External link targets (mailto:, web addresses, file paths) from every relationship part."""
    out = []
    for name in z.namelist():
        if name.endswith(".rels"):
            for t, mode in re.findall(r'Target="([^"]*)"[^>]*?TargetMode="([^"]*)"', z.read(name).decode("utf-8", "replace")):
                if mode == "External":
                    out.append(t)
    return out


def _hidden_parts(z, doc, covered):
    """Every XML part not read as body text, every link target, every embedded package."""
    for name in sorted(z.namelist()):
        if name in covered:
            continue
        if name.endswith((".xml", ".vml")) and not _NO_TEXT.search(name):
            t = _part_text(z.read(name), name)
            if t.strip():
                doc.units.append(Unit(f"part:{name}", t, f"inside {name}", "meta"))
        elif name.lower().endswith(PACKAGES):
            try:
                with zipfile.ZipFile(io.BytesIO(z.read(name))) as inner:
                    t = "\n".join(_part_text(inner.read(n), n) for n in inner.namelist()
                                  if n.endswith(".xml") and not _NO_TEXT.search(n))
            except zipfile.BadZipFile:
                continue
            if t.strip():
                doc.units.append(Unit(f"emb:{name}", t, f"embedded file {os.path.basename(name)}", "meta"))
    if "word/settings.xml" in z.namelist():
        t = _part_text(z.read("word/settings.xml"), "word/settings.xml")
        vars_ = re.findall(r'w:docVar w:name="[^"]*" w:val="([^"]*)"', z.read("word/settings.xml").decode("utf-8", "replace"))
        if vars_:
            doc.units.append(Unit("docvars", "\n".join(vars_), "document variables", "meta"))
    links = _links(z)
    if links:
        doc.units.append(Unit("links", "\n".join(links), "link targets", "meta"))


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
        _hidden_parts(z, doc, set(order))
        if "word/comments.xml" in names:
            doc.warnings.append("comments will be removed from the copy")
        if b"<w:del " in z.read("word/document.xml"):
            doc.warnings.append("tracked changes: deleted text will be removed, insertions accepted")
        _office_media(z, doc, "word/media/")


def _office_media(z, doc, prefix):
    for name in z.namelist():
        if name.startswith(prefix) and os.path.splitext(name)[1].lower() in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".tif"):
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
        doc.units.append(Unit(f"sheet:{ws.title}", ws.title, "a sheet name", "meta"))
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
        covered = {n for n in z.namelist() if re.match(r"xl/(worksheets/sheet\d+|sharedStrings|comments\d*|comments/comment\d+)\.xml$", n)}
        for n in sorted(covered):
            if n.startswith("xl/worksheets/"):
                x = z.read(n).decode("utf-8", "replace")
                hf = re.findall(r"<(?:odd|even|first)(?:Header|Footer)>(.*?)</", x, re.S)
                extra = [re.sub(r"&[LCR]|&\"[^\"]*\"|&[A-Z]|&\d+", " ", h) for h in hf]
                extra += re.findall(r"<(?:x14:)?formula1>(?:<xm:f>)?([^<]*)<", x)
                if any(e.strip() for e in extra):
                    doc.units.append(Unit(f"hf:{n}", "\n".join(e for e in extra if e.strip()), f"headers, footers and lists in {os.path.basename(n)}", "meta"))
        _hidden_parts(z, doc, covered)
        if any(n.startswith("xl/comments") or n.startswith("xl/threadedComments") for n in z.namelist()):
            doc.warnings.append("cell comments will be removed from the copy")
        if any(n.startswith("xl/pivotCache/") for n in z.namelist()):
            doc.warnings.append("pivot table caches: emptied; Excel rebuilds them from the redacted data")
        _office_media(z, doc, "xl/media/")


# ---------------- CSV ----------------

def csv_encoding(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    head = raw[:4000]
    if head and head.count(b"\x00") > len(head) // 4:      # UTF-16 without a byte-order mark
        return "utf-16-le" if head[1:2] == b"\x00" else "utf-16-be"
    for enc in ("utf-8-sig", "cp1252"):
        try:
            raw.decode(enc); return enc
        except UnicodeDecodeError:
            continue
    return "latin-1"


def _csv(doc):
    raw = open(doc.path, "rb").read()
    enc = csv_encoding(raw)
    text = raw.decode(enc)
    doc.info["encoding"] = enc
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if doc.path.lower().endswith(".tsv") else csv.excel
    doc.info["delimiter"] = dialect.delimiter
    rows = list(csv.reader(io.StringIO(text, newline=""), dialect))
    header = rows[0] if rows else []
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row):
            if v.strip():
                col = header[c_i] if r_i > 0 and c_i < len(header) else ""
                doc.units.append(Unit(f"r{r_i}c{c_i}", v, f"row {r_i + 1}" + (f", column {col}" if col else ""),
                                      "cell" if r_i else "header", ref={"sheet": "", "col": col, "row": r_i + 1}))
