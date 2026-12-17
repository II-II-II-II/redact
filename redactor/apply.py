"""Write the redacted copy, in the same format as the original.

Every writer replaces every occurrence of every entity value with its label, using the
Matcher from detect.py, so labels stay consistent across the document. Removal is real:
  PDF     text under each box is deleted (PyMuPDF redaction), image pixels under it are
          blanked, form fields and annotations are flattened first, metadata, bookmarks,
          links and attachments are removed
  images  boxes are painted into the pixels; EXIF (GPS, camera, dates) is not copied
  Word    text is replaced in the XML, even when a value is split across formatting runs;
          tracked deletions are dropped, insertions accepted, comments blanked, properties
          cleared, pictures inside are redacted like images
  Excel   shared strings, inline strings, numbers, formulas, sheet names and properties;
          comments blanked, pictures redacted
  CSV     cell by cell, same delimiter and encoding
"""
import csv, io, os, re, shutil, zipfile

import pymupdf
from lxml import etree
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .detect import Matcher
from .extract import IMAGE_EXT, _open_heic

FONT = next((f for f in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc")
             if os.path.exists(f)), None)


def lab(ent):
    return f"[{ent.label}]"


def write(doc, ents, out_path):
    text_ents = [e for e in ents if e.values]
    m = Matcher(text_ents)
    visuals = [(e, v) for e in ents for v in e.visuals]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    {"pdf": _pdf, "image": _image, "docx": _docx, "xlsx": _xlsx, "csv": _csv}[doc.fmt](doc, m, visuals, out_path)
    os.chmod(out_path, 0o644)
    return out_path


def replace_text(text, m):
    out, pos = [], 0
    for s, e, ent in m.find(text):
        out.append(text[pos:s]); out.append(lab(ent)); pos = e
    out.append(text[pos:])
    return "".join(out)


# ---------------- PDF ----------------

def _page_chars(page):
    """Page text built from characters, with each character's box (None for newlines)."""
    chars, boxes = [], []
    for b in page.get_text("rawdict")["blocks"]:
        for ln in b.get("lines", []):
            for sp in ln["spans"]:
                for ch in sp["chars"]:
                    chars.append(ch["c"]); boxes.append(pymupdf.Rect(ch["bbox"]))
            chars.append("\n"); boxes.append(None)
        chars.append("\n"); boxes.append(None)
    return "".join(chars), boxes


def _rects(boxes, s, e):
    """One rect per text line covered by [s, e)."""
    out, cur = [], None
    for b in boxes[s:e]:
        if b is None:
            if cur: out.append(cur); cur = None
            continue
        if cur and abs(b.y0 - cur.y0) < 2:
            cur |= b
        else:
            if cur: out.append(cur)
            cur = pymupdf.Rect(b)
    if cur: out.append(cur)
    return out


def _redact(page, rect, label):
    rect = pymupdf.Rect(rect) & page.rect
    if rect.is_empty or rect.width < 0.5 or rect.height < 0.5:
        return
    fs = min(rect.height * 0.8, rect.width / max(pymupdf.get_text_length(label, "helv", 1), 1))
    page.add_redact_annot(rect, text=label if fs >= 1.5 else "", fontname="helv", fontsize=max(fs, 1.5),
                          fill=(0, 0, 0), text_color=(1, 1, 1), align=pymupdf.TEXT_ALIGN_CENTER, cross_out=False)


def _pdf(doc, m, visuals, out):
    pdf = pymupdf.open(doc.path)
    try:
        pdf.bake(annots=True, widgets=True)     # form values and annotations become plain page content
    except Exception:
        pass
    ocr_by_page, vis_by_page = {}, {}
    for u in doc.units:
        mm = re.match(r"p(\d+)(img)?$", u.id)
        if mm and u.kind == "ocr":
            ocr_by_page.setdefault(int(mm.group(1)), []).append(u)
    for e, v in visuals:
        mm = re.match(r"p(\d+)", v.unit_id)
        if mm:
            vis_by_page.setdefault(int(mm.group(1)), []).append((e, v))
    for i, page in enumerate(pdf):
        text, boxes = _page_chars(page)
        for s, e, ent in m.find(text):
            for k, r in enumerate(_rects(boxes, s, e)):
                _redact(page, r, lab(ent) if k == 0 else "")
        to_page = lambda bb: pymupdf.Rect(bb[0] * page.rect.width, bb[1] * page.rect.height,
                                          bb[2] * page.rect.width, bb[3] * page.rect.height) * page.derotation_matrix
        for u in ocr_by_page.get(i, []):
            for s, e, ent in m.find(u.text):
                for k, bb in enumerate(u.ref.boxes(s, e)):
                    r = to_page(bb)
                    _redact(page, pymupdf.Rect(r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1), lab(ent) if k == 0 else "")
        for ent, v in vis_by_page.get(i, []):
            _redact(page, to_page(v.bbox), lab(ent))
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
        for a in list(page.annots() or []):
            page.delete_annot(a)
        for ln in page.get_links():
            page.delete_link(ln)
    for name in pdf.embfile_names():
        pdf.embfile_del(name)
    pdf.set_metadata({})
    pdf.del_xml_metadata()
    pdf.set_toc([])
    pdf.save(out, garbage=4, deflate=True, clean=True)


# ---------------- images ----------------

def _font(size):
    return ImageFont.truetype(FONT, max(8, int(size))) if FONT else ImageFont.load_default()


def _paint(im, boxes_labels):
    """Black out pixel boxes and print the label inside each."""
    d = ImageDraw.Draw(im)
    W, H = im.size
    for (x0, y0, x1, y1), label in boxes_labels:
        r = (max(0, x0 * W - 2), max(0, y0 * H - 2), min(W, x1 * W + 2), min(H, y1 * H + 2))
        d.rectangle(r, fill=(0, 0, 0))
        if label:
            h, w = r[3] - r[1], r[2] - r[0]
            size = h * 0.7
            f = _font(size)
            while size > 8 and d.textlength(label, font=f) > w - 4:
                size -= 1; f = _font(size)
            d.text(((r[0] + r[2]) / 2, (r[1] + r[3]) / 2), label, fill=(255, 255, 255), font=f, anchor="mm")
    return im


def _image_boxes(unit, m, visuals):
    out = []
    for s, e, ent in m.find(unit.text):
        for k, bb in enumerate(unit.ref.boxes(s, e)):
            out.append((bb, lab(ent) if k == 0 else ""))
    out += [(v.bbox, lab(ent)) for ent, v in visuals if v.unit_id == unit.id]
    return out


def _save_like(im, out, fmt_hint):
    ext = os.path.splitext(out)[1].lower()
    if ext in (".heic", ".heif"):
        import pillow_heif
        pillow_heif.from_pillow(im).save(out, quality=90)
    elif ext in (".jpg", ".jpeg"):
        im.convert("RGB").save(out, "JPEG", quality=92)        # no exif= : EXIF is dropped
    else:
        im.save(out)


def _image(doc, m, visuals, out):
    u = doc.units[0]
    src = Image.open(doc.path) if not doc.path.lower().endswith((".heic", ".heif")) else _open_heic(doc.path)
    im = ImageOps.exif_transpose(src).convert("RGB")
    im = _paint(im, _image_boxes(u, m, visuals))
    clean = Image.new(im.mode, im.size); clean.paste(im)       # fresh image: no metadata carried over
    _save_like(clean, out, doc.fmt)


# ---------------- Office XML (Word, Excel) ----------------

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
SWEEP_ATTRS = {"descr", "title", "Target", "alt", "tooltip", "name", "tgtFrame"}


def _replace_in_nodes(nodes, m):
    """Replace matches in the concatenated text of nodes, even across node boundaries."""
    while True:
        text = "".join(n.text or "" for n in nodes)
        spans = [sp for sp in m.find(text) if not text[sp[0]:sp[1]].startswith("[")]
        if not spans:
            return
        s, e, ent = spans[-1]
        pos, first = 0, True
        for n in nodes:
            t = n.text or ""; a, b = pos, pos + len(t); pos = b
            if b <= s or a >= e:
                continue
            cs, ce = max(s, a) - a, min(e, b) - a
            n.text = t[:cs] + (lab(ent) if first else "") + t[ce:]
            n.set(XML_SPACE, "preserve") if n.tag.endswith("}t") else None
            first = False
        # loop: positions before s are unchanged, so continue with the remaining matches
        if not any(True for _ in spans[:-1]):
            return


def _sweep(root, m):
    """Last pass over every element: text, tail and attribute values (alt text, link targets)."""
    for el in root.iter():
        if isinstance(el.tag, str):
            if el.text and m.find(el.text):
                el.text = replace_text(el.text, m)
            if el.tail and m.find(el.tail):
                el.tail = replace_text(el.tail, m)
            for k, v in el.attrib.items():
                # only attributes that hold human text: alt text, titles, link targets, sheet
                # names -- never ids or hex rsids, which a number could collide with
                if etree.QName(k).localname in SWEEP_ATTRS and m.find(v):
                    el.set(k, replace_text(v, m))


def _office(doc, m, visuals, out, edit_part):
    media = {u.ref.member: u for u in doc.units if u.id.startswith("media:")}
    with zipfile.ZipFile(doc.path) as zin, zipfile.ZipFile(out + ".tmp", "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            if name in media:
                u = media[name]
                im = Image.open(io.BytesIO(data)); fmt = im.format or "PNG"
                im = _paint(im.convert("RGB"), _image_boxes(u, m, visuals))
                buf = io.BytesIO(); im.save(buf, fmt); data = buf.getvalue()
            elif name.endswith((".xml", ".rels", ".vml")):
                try:
                    root = etree.fromstring(data)
                except etree.XMLSyntaxError:
                    zout.writestr(item, data); continue
                edit_part(name, root, m)
                _sweep(root, m)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(item, data)
    os.replace(out + ".tmp", out)


def _props(name, root, m):
    if name == "docProps/core.xml":
        for el in root:
            tag = etree.QName(el).localname
            if tag in ("creator", "lastModifiedBy", "description", "keywords", "category", "contentStatus"):
                el.text = ""
    elif name == "docProps/app.xml":
        for el in root:
            if etree.QName(el).localname in ("Company", "Manager", "HyperlinkBase"):
                el.text = ""


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_part(name, root, m):
    _props(name, root, m)
    if not name.startswith("word/"):
        return
    w = lambda t: f"{{{W}}}{t}"
    for tag in ("del", "moveFrom"):                       # tracked deletions: gone
        for el in list(root.iter(w(tag))):
            el.getparent().remove(el)
    for tag in ("ins", "moveTo"):                         # tracked insertions: accepted
        for el in list(root.iter(w(tag))):
            parent, i = el.getparent(), el.getparent().index(el)
            for k, child in enumerate(list(el)):
                parent.insert(i + k, child)
            parent.remove(el)
    for tag in ("rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "trPrChange", "tcPrChange", "numberingChange"):
        for el in list(root.iter(w(tag))):
            el.getparent().remove(el)
    for el in root.iter():                                # change and comment authors
        for a in (w("author"), w("initials")):
            if a in el.attrib:
                el.set(a, "")
    if name.endswith("comments.xml") or "commentsExtended" in name:
        for p in root.iter(w("p")):
            ts = list(p.iter(w("t")))
            for k, t in enumerate(ts):
                t.text = "[comment removed]" if k == 0 else ""
    if name.endswith("people.xml"):
        for el in list(root):
            root.remove(el)
    for p in root.iter(w("p")):
        nodes = list(p.iter(w("t")))
        if nodes:
            _replace_in_nodes(nodes, m)
    for instr in root.iter(w("instrText")):               # field codes, e.g. HYPERLINK "mailto:..."
        if instr.text:
            instr.text = replace_text(instr.text, m)


def _docx(doc, m, visuals, out):
    _office(doc, m, visuals, out, _docx_part)


S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _xlsx_part(name, root, m):
    _props(name, root, m)
    s = lambda t: f"{{{S}}}{t}"
    if name == "xl/sharedStrings.xml":
        for si in root.iter(s("si")):
            for rph in list(si.iter(s("rPh"))):
                rph.getparent().remove(rph)
            _replace_in_nodes(list(si.iter(s("t"))), m)
    elif name.startswith("xl/worksheets/sheet"):
        for c in root.iter(s("c")):
            for isel in c.iter(s("is")):
                _replace_in_nodes(list(isel.iter(s("t"))), m)
            v = c.find(s("v"))
            if v is not None and v.text and c.get("t") in (None, "n", "str"):
                hits = m.find(v.text)
                if hits and hits[0][0] == 0 and hits[0][1] == len(v.text):
                    # a number that is PII (an SSN stored as a number): becomes a text label
                    c.remove(v)
                    f = c.find(s("f"))
                    if f is not None:
                        c.remove(f)
                    c.set("t", "inlineStr")
                    isel = etree.SubElement(c, s("is")); t = etree.SubElement(isel, s("t")); t.text = lab(hits[0][2])
    elif re.match(r"xl/comments\d*\.xml", name):
        for comment in root.iter(s("comment")):
            ts = list(comment.iter(s("t")))
            for k, t in enumerate(ts):
                t.text = "[comment removed]" if k == 0 else ""
        for a in root.iter(s("author")):
            a.text = ""
    elif name.startswith("xl/threadedComments") or name.startswith("xl/persons"):
        for el in list(root):
            if name.startswith("xl/persons"):
                root.remove(el)
            else:
                for t in el.iter():
                    if etree.QName(t).localname == "text":
                        t.text = "[comment removed]"


def _xlsx(doc, m, visuals, out):
    _office(doc, m, visuals, out, _xlsx_part)


# ---------------- CSV ----------------

def _csv(doc, m, visuals, out):
    enc = doc.info.get("encoding", "utf-8")
    text = open(doc.path, "rb").read().decode(enc)
    delim = doc.info.get("delimiter", ",")
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    rows = [[replace_text(v, m) for v in r] for r in rows]
    nl = "\r\n" if "\r\n" in text[:5000] else "\n"
    with open(out, "w", encoding=enc, newline="") as f:
        csv.writer(f, delimiter=delim, lineterminator=nl).writerows(rows)
