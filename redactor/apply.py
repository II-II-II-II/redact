"""Write the redacted copy, in the same format as the original.

Every writer replaces every occurrence of every entity value with its label, using the
Matcher from detect.py, so labels stay consistent across the document. Removal is real:
  PDF     text under each box is deleted (PyMuPDF redaction), image pixels under it are
          blanked, text drawn as shapes is removed; form fields and annotations are flattened
          first. Content outside the visible page is cut away. JavaScript, attachments,
          thumbnails, metadata, bookmarks, links, tagged-PDF alt text and form data are
          removed, every remaining string in the file is checked, and fonts are re-subset so
          they no longer hold the glyphs of removed text.
  images  boxes are painted into the pixels (every page of a TIFF); metadata is not copied
  Word    text is replaced in the XML, even when a value is split across formatting runs;
          tracked deletions are dropped, insertions accepted, comments blanked, properties
          and thumbnails removed, pictures inside are redacted like images, embedded
          workbooks are redacted too, file paths in links are cut
  Excel   the same, plus sheet names (as valid names), formulas, pivot caches (emptied),
          headers and footers
  CSV     cell by cell, same delimiter and encoding
"""
import csv, html, io, os, re, shutil, tempfile, zipfile

import pymupdf
from lxml import etree
from PIL import Image, ImageDraw, ImageFont

from .detect import NUMERIC, Matcher
from .extract import PACKAGES, RAW_FLAGS, image_frames, open_pdf, set_key

# For labels drawn on pictures: a system sans-serif if there is one, else Pillow's own.
FONT = next((f for f in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
                         os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf"),
                         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf",
                         "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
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


def replace_text(text, m, fmt=lab):
    out, pos = [], 0
    for s, e, ent in m.find(text):
        out.append(text[pos:s]); out.append(fmt(ent)); pos = e
    out.append(text[pos:])
    return "".join(out)


# ---------------- PDF ----------------

def _page_chars(page):
    """Page text built from characters, with each character's box (None for newlines)."""
    chars, boxes = [], []
    for b in page.get_text("rawdict", flags=RAW_FLAGS)["blocks"]:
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
    rect = pymupdf.Rect(rect) & (page.rect * page.derotation_matrix)     # unrotated page area
    if rect.is_empty or rect.width < 0.5 or rect.height < 0.5:
        return
    fs = min(rect.height * 0.8, rect.width / max(pymupdf.get_text_length(label, "helv", 1), 1))
    page.add_redact_annot(rect, text=label if fs >= 1.5 else "", fontname="helv", fontsize=max(fs, 1.5),
                          fill=(0, 0, 0), text_color=(1, 1, 1), align=pymupdf.TEXT_ALIGN_CENTER, cross_out=False)


def _pdf(doc, m, visuals, out):
    pdf, crops, hidden = open_pdf(doc.path)
    try:
        pdf.bake(annots=True, widgets=True)     # form values and annotations become plain page content
    except Exception:
        doc.warnings.append("form fields could not be flattened; their values were removed instead")
    drawn = set(doc.info.get("drawn_text_pages", []))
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
        for w in list(page.widgets()):          # only left if baking failed: drop, never keep values
            page.delete_widget(w)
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
        # Whatever sits outside the visible area (a crop box hides it, the file still holds
        # it): text, picture pixels and drawings there are removed, not just hidden.
        full, vis = page.rect * page.derotation_matrix, crops[i]
        if vis != page.mediabox:
            for r in (pymupdf.Rect(full.x0, full.y0, full.x1, vis.y0), pymupdf.Rect(full.x0, vis.y1, full.x1, full.y1),
                      pymupdf.Rect(full.x0, vis.y0, vis.x0, vis.y1), pymupdf.Rect(vis.x1, vis.y0, full.x1, vis.y1)):
                if r.width > 0.5 and r.height > 0.5:
                    page.add_redact_annot(r, fill=(1, 1, 1), cross_out=False)
        # Text drawn as shapes: a glyph outline touching a box goes too.
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED if i in drawn
                              else pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
        for a in list(page.annots() or []):
            page.delete_annot(a)
        for ln in page.get_links():
            page.delete_link(ln)
        # Back to the visible area, and nothing kept outside it.
        if crops[i] != page.mediabox:
            page.set_cropbox(crops[i])
        page.clip_to_rect(page.rect)
        _strip_marked_content(pdf, page)
    if hidden:
        set_key(pdf, pdf.pdf_catalog(), "OCProperties/D/OFF", hidden)
    _scrub(pdf)
    _sweep_pdf_strings(pdf, m)
    try:
        pdf.subset_fonts()          # glyphs of removed text leave the embedded fonts
    except Exception:
        pass
    pdf.save(out, garbage=4, deflate=True, clean=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
    pdf.close()


def _scrub(pdf):
    """Everything a PDF can carry besides its pages' visible content."""
    for name in pdf.embfile_names():
        pdf.embfile_del(name)
    pdf.set_metadata({})
    pdf.del_xml_metadata()
    pdf.set_toc([])
    try:
        pdf.scrub(attached_files=True, clean_pages=False, embedded_files=True, hidden_text=False, javascript=True,
                  metadata=True, redactions=False, remove_links=True, reset_fields=True, reset_responses=True,
                  thumbnails=True, xml_metadata=True)
    except Exception:
        pass
    cat = pdf.pdf_catalog()
    for key in ("OpenAction", "AA", "AcroForm", "StructTreeRoot", "MarkInfo", "PieceInfo", "Metadata", "Threads",
                "SpiderInfo", "Perms", "Legal", "Collection", "Names/JavaScript", "Names/EmbeddedFiles"):
        if pdf.xref_get_key(cat, key)[0] != "null":
            set_key(pdf, cat, key, "null")
    for page in pdf:
        for key in ("AA", "Thumb", "PieceInfo", "Metadata", "StructParents"):
            if pdf.xref_get_key(page.xref, key)[0] != "null":
                pdf.xref_set_key(page.xref, key, "null")
    for xref in range(1, pdf.xref_length()):
        try:
            for key in ("Metadata", "PieceInfo"):      # XMP on images and fonts, app private data
                if pdf.xref_get_key(xref, key)[0] != "null":
                    pdf.xref_set_key(xref, key, "null")
        except Exception:
            continue


# PDF string syntax: (literal, with escapes and balanced parentheses) and <hex>.
_ESC = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "(": "(", ")": ")", "\\": "\\"}


def _pdf_strings(src):
    """(start, end, raw bytes) of every string in a PDF object's source."""
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "(":
            depth, j, buf = 1, i + 1, []
            while j < n and depth:
                ch = src[j]
                if ch == "\\" and j + 1 < n:
                    nxt = src[j + 1]
                    if nxt in _ESC:
                        buf.append(_ESC[nxt]); j += 2
                    elif nxt in "01234567":
                        k = j + 1
                        while k < min(j + 4, n) and src[k] in "01234567":
                            k += 1
                        buf.append(chr(int(src[j + 1:k], 8) & 0xFF)); j = k
                    else:
                        j += 2 if nxt in "\r\n" else 1
                    continue
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                buf.append(ch); j += 1
            yield i, j + 1, "".join(buf).encode("latin-1", "replace")
            i = j + 1
        elif c == "<" and src[i + 1:i + 2] != "<":
            j = src.find(">", i)
            if j < 0:
                return
            hx = re.sub(r"\s", "", src[i + 1:j])
            try:
                yield i, j + 1, bytes.fromhex(hx + "0" * (len(hx) % 2))
            except ValueError:
                pass
            i = j + 1
        elif c == "<":
            i += 2
        else:
            i += 1


def _decode_pdf_string(b):
    if b[:2] == b"\xfe\xff":
        return b[2:].decode("utf-16-be", "replace")
    if b[:3] == b"\xef\xbb\xbf":
        return b[3:].decode("utf-8", "replace")
    return b.decode("latin-1")


def _encode_pdf_string(t):
    try:
        b = t.encode("latin-1")
    except UnicodeEncodeError:
        return "<FEFF" + t.encode("utf-16-be").hex().upper() + ">"
    return "(" + "".join("\\" + chr(c) if chr(c) in "()\\" else (chr(c) if 32 <= c < 127 else f"\\{c:03o}") for c in b) + ")"


def _sweep_pdf_strings(pdf, m):
    """Last pass over every object: any string still holding a removed value gets its label
    (page labels, layer names, destinations -- places no reader shows as text)."""
    for xref in range(1, pdf.xref_length()):
        try:
            if pdf.xref_is_stream(xref):      # stream data is handled elsewhere; keep it intact
                continue
            src = pdf.xref_object(xref, compressed=False)
        except Exception:
            continue
        if "(" not in src and "<" not in src:
            continue
        parts, pos, changed = [], 0, False
        for s, e, raw in _pdf_strings(src):
            t = _decode_pdf_string(raw)
            if m.find(t):
                parts.append(src[pos:s]); parts.append(_encode_pdf_string(replace_text(t, m))); pos = e; changed = True
        if changed:
            parts.append(src[pos:])
            try:
                pdf.update_object(xref, "".join(parts))
            except Exception:
                pass


def _strip_marked_content(pdf, page):
    """Tagged-PDF text alternatives inside content streams (/ActualText, /Alt, /E) can repeat
    the very text that was removed; drop them."""
    xrefs = list(page.get_contents()) + [x[0] for x in page.get_xobjects()]
    for xref in xrefs:
        try:
            data = pdf.xref_stream(xref)
        except Exception:
            continue
        if not data or not re.search(rb"/(?:ActualText|Alt|E)\s*[(<]", data):
            continue
        src = data.decode("latin-1")
        out, pos = [], 0
        for mm in re.finditer(r"/(?:ActualText|Alt|E)\s*(?=[(<])", src):
            if mm.start() < pos:
                continue
            for s, e, _ in _pdf_strings(src[mm.end():]):
                out.append(src[pos:mm.start()]); pos = mm.end() + e
                break
        if out:
            out.append(src[pos:])
            pdf.update_stream(xref, "".join(out).encode("latin-1"))


# ---------------- images ----------------

def _font(size):
    return ImageFont.truetype(FONT, max(8, int(size))) if FONT else ImageFont.load_default(size=max(8, int(size)))


def _paint(im, boxes_labels):
    """Black out pixel boxes and print the label inside each."""
    d = ImageDraw.Draw(im)
    W, H = im.size
    black = (0, 0, 0, 255) if im.mode == "RGBA" else (0, 0, 0)
    white = (255, 255, 255, 255) if im.mode == "RGBA" else (255, 255, 255)
    for (x0, y0, x1, y1), label in boxes_labels:
        r = (max(0, x0 * W - 2), max(0, y0 * H - 2), min(W, x1 * W + 2), min(H, y1 * H + 2))
        d.rectangle(r, fill=black)
        if label:
            h, w = r[3] - r[1], r[2] - r[0]
            size = h * 0.7
            f = _font(size)
            while size > 8 and d.textlength(label, font=f) > w - 4:
                size -= 1; f = _font(size)
            d.text(((r[0] + r[2]) / 2, (r[1] + r[3]) / 2), label, fill=white, font=f, anchor="mm")
    return im


def _image_boxes(unit, m, visuals):
    out = []
    for s, e, ent in m.find(unit.text):
        for k, bb in enumerate(unit.ref.boxes(s, e)):
            out.append((bb, lab(ent) if k == 0 else ""))
    out += [(v.bbox, lab(ent)) for ent, v in visuals if v.unit_id == unit.id]
    return out


def _fresh(im):
    """Same pixels, no metadata (EXIF, GPS, XMP, text chunks, embedded thumbnails)."""
    mode = "RGBA" if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info) else "RGB"
    im = im.convert(mode)
    clean = Image.new(mode, im.size); clean.paste(im)
    return clean


def _image(doc, m, visuals, out):
    units = {u.id: u for u in doc.units if u.kind == "ocr"}
    pages = []
    for k, im in enumerate(image_frames(doc.path)):
        im = _fresh(im)
        u = units.get("img" if k == 0 else f"img{k}")
        if u is not None:
            im = _paint(im, _image_boxes(u, m, visuals))
        pages.append(im)
    ext = os.path.splitext(out)[1].lower()
    if ext in (".heic", ".heif"):
        import pillow_heif
        pillow_heif.from_pillow(pages[0]).save(out, quality=90)
    elif ext in (".jpg", ".jpeg"):
        pages[0].convert("RGB").save(out, "JPEG", quality=92)
    elif ext in (".tif", ".tiff"):
        pages[0].save(out, save_all=len(pages) > 1, append_images=pages[1:], compression="tiff_lzw")
    else:
        pages[0].save(out)


def strip_image_metadata(data, ext):
    """Drop EXIF, XMP, IPTC and comments from a JPEG or PNG without re-encoding it."""
    if ext in (".jpg", ".jpeg") and data[:2] == b"\xff\xd8":
        out, i = [data[:2]], 2
        while i + 4 <= len(data) and data[i] == 0xFF:
            marker = data[i + 1]
            if marker == 0xDA:                                   # image data follows; stop at its end
                eoi = data.find(b"\xff\xd9", i)
                out.append(data[i:eoi + 2] if eoi > 0 else data[i:])
                return b"".join(out)
            seg = data[i:i + 2 + int.from_bytes(data[i + 2:i + 4], "big")]
            keep = not (0xE1 <= marker <= 0xEF or marker == 0xFE) \
                or (marker == 0xE2 and seg[4:16] == b"ICC_PROFILE\x00") or (marker == 0xEE and seg[4:9] == b"Adobe")
            if keep:
                out.append(seg)
            i += len(seg)
        return data
    if ext == ".png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        out, i = [data[:8]], 8
        while i + 8 <= len(data):
            n = int.from_bytes(data[i:i + 4], "big")
            if data[i + 4:i + 8] not in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"tIME"):
                out.append(data[i:i + 12 + n])
            i += 12 + n
        return b"".join(out)
    return data


def _mask_binary(data, m):
    """Same-length masking of known values inside binary parts (OLE objects, vector
    pictures): the structure stays valid, the text is gone."""
    for v in m.values:
        if len(v) < 4:
            continue
        for form in {v, v.upper()}:
            for enc in ("utf-16-le", "utf-8", "cp1252"):
                try:
                    b = form.encode(enc)
                except UnicodeEncodeError:
                    continue
                if b in data:
                    data = data.replace(b, ("X" * len(form)).encode(enc).ljust(len(b), b"X")[:len(b)])
    return data


# ---------------- Office XML (Word, Excel) ----------------

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
# Attributes that hold human text: any value found there is replaced, numbers included.
SWEEP_ATTRS = {"descr", "title", "Target", "alt", "tooltip", "name", "tgtFrame", "display", "displayName", "userId"}
# Attributes that are identifiers: never touched (a number could collide with a revision id).
ID_ATTRS = re.compile(r"^(?:rsid.*|id|Id|paraId|textId|durableId|storeItemID|uri|embed|link|cx|cy|x|y|r|ref|sqref|spid|uid|guid)$")
THUMB = re.compile(r"^docProps/thumbnail\.\w+$")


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
        if len(spans) == 1:
            return


def _sweep(root, m):
    """Last pass over every element: text, tail and attribute values. Names, emails and
    addresses are replaced in any attribute except identifiers; numbers only in attributes
    that hold human text (a number could collide with a revision id)."""
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.text and m.find(el.text):
            el.text = replace_text(el.text, m)
        if el.tail and m.find(el.tail):
            el.tail = replace_text(el.tail, m)
        for k, v in el.attrib.items():
            ln = etree.QName(k).localname
            if ID_ATTRS.match(ln):
                continue
            hits = m.find(v)
            if not hits:
                continue
            if ln not in SWEEP_ATTRS:
                hits = [h for h in hits if h[2].category not in NUMERIC and re.search(r"[^\W\d_]", v[h[0]:h[1]])]
                if not hits:
                    continue
            out, pos = [], 0
            for s, e, ent in hits:
                out.append(v[pos:s]); out.append(lab(ent)); pos = e
            out.append(v[pos:])
            el.set(k, "".join(out))


def _rels_part(name, root, m):
    """External links: file paths name the author's computer and user account; cut them."""
    for rel in root:
        t = rel.get("Target") or ""
        if rel.get("TargetMode") == "External" and re.match(r"(?i)file:|[a-z]:\\|\\\\|/Users/|/home/", t):
            rel.set("Target", "file:///redacted")


def _drop_thumbnail_refs(name, data):
    if name == "_rels/.rels":
        return re.sub(rb'<Relationship\b[^>]*Target="/?docProps/thumbnail\.\w+"[^>]*/>', b"", data)
    if name == "[Content_Types].xml":
        return re.sub(rb'<Override\b[^>]*PartName="/docProps/thumbnail\.\w+"[^>]*/>', b"", data)
    return data


def _office(doc_path, m, visuals, out, edit_part, media=None):
    media = media or {}
    with zipfile.ZipFile(doc_path) as zin, zipfile.ZipFile(out + ".tmp", "w", zipfile.ZIP_DEFLATED) as zout:
        ctx = {"sheets": _sheet_map(zin, m) if "xl/workbook.xml" in zin.namelist() else {}}
        for item in zin.infolist():
            name = item.filename
            if THUMB.match(name):
                continue                                         # a picture of the original first page
            data = _drop_thumbnail_refs(name, zin.read(name))
            ext = os.path.splitext(name)[1].lower()
            if name in media:
                u = media[name]
                im = Image.open(io.BytesIO(data)); fmt = im.format or "PNG"
                im = _paint(_fresh(im), _image_boxes(u, m, visuals))
                if fmt == "JPEG":
                    im = im.convert("RGB")
                buf = io.BytesIO(); im.save(buf, fmt); data = buf.getvalue()
            elif ext in (".jpg", ".jpeg", ".png"):
                data = strip_image_metadata(data, ext)
            elif ext in (".xml", ".rels", ".vml"):
                try:
                    root = etree.fromstring(data)
                except etree.XMLSyntaxError:
                    data = replace_text(data.decode("utf-8", "replace"), m).encode("utf-8")
                    zout.writestr(item, data); continue
                if ext == ".rels":
                    _rels_part(name, root, m)
                edit_part(name, root, m, ctx)
                _sweep(root, m)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            elif ext in PACKAGES:
                data = _nested(data, ext, m)
            elif ext not in (".gif", ".bmp", ".tif", ".tiff", ".odttf", ".ttf"):
                data = _mask_binary(data, m)                     # OLE objects, EMF/WMF pictures, ...
            zout.writestr(item, data)
    os.replace(out + ".tmp", out)


def _nested(data, ext, m):
    """An embedded Word/Excel/PowerPoint file (a chart's data, an inserted object)."""
    editor = {".docx": _docx_part, ".docm": _docx_part, ".xlsx": _xlsx_part, ".xlsm": _xlsx_part}.get(ext, _props)
    d = tempfile.mkdtemp(prefix="redact-nested-")
    try:
        src, dst = os.path.join(d, "in" + ext), os.path.join(d, "out" + ext)
        open(src, "wb").write(data)
        _office(src, m, [], dst, editor)
        return open(dst, "rb").read()
    except (zipfile.BadZipFile, KeyError):
        return _mask_binary(data, m)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _props(name, root, m, ctx=None):
    if name == "docProps/core.xml":
        for el in root:
            tag = etree.QName(el).localname
            if tag in ("creator", "lastModifiedBy", "description", "keywords", "category", "contentStatus"):
                el.text = ""
    elif name == "docProps/app.xml":
        for el in root:
            if etree.QName(el).localname in ("Company", "Manager", "HyperlinkBase"):
                el.text = ""
    elif name == "docProps/custom.xml":                          # user-defined metadata: values cleared
        for prop in root:
            for v in prop:
                v.text = ""


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_part(name, root, m, ctx=None):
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
        instr = list(p.iter(w("instrText")))              # field codes, e.g. HYPERLINK "mailto:...", often split
        if instr:
            _replace_in_nodes(instr, m)


def _docx(doc, m, visuals, out):
    _office(doc.path, m, visuals, out, _docx_part, {u.ref.member: u for u in doc.units if u.id.startswith("media:")})


S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _plain(ent):
    return ent.label


def _sheet_map(zin, m):
    """Sheet names holding personal data -> valid replacement names ([ ] are not allowed in
    a sheet name, so labels go in without brackets: "PERSON_2 K PERSON_1")."""
    x = zin.read("xl/workbook.xml").decode("utf-8", "replace")
    names = [html.unescape(n) for n in re.findall(r'<sheet\b[^>]*?\bname="([^"]*)"', x)]
    used, out = set(names), {}
    for n in names:
        new = replace_text(n, m, _plain)
        if new != n:
            new = re.sub(r"[\[\]:*?/\\]", "", new)[:31] or "Sheet"
            base, k = new, 2
            while new in used:
                new = f"{base[:28]}~{k}"; k += 1
            used.add(new); out[n] = new
    return out


def _sheet_refs(text, sheets):
    for old, new in sheets.items():
        q = old.replace("'", "''")
        text = text.replace(f"'{q}'!", f"'{new}'!")
        if re.fullmatch(r"[\w.]+", old):
            text = re.sub(rf"(?<![\w.']){re.escape(old)}!", f"'{new}'!", text)
    return text


def _xlsx_part(name, root, m, ctx=None):
    _props(name, root, m)
    sheets = (ctx or {}).get("sheets", {})
    s = lambda t: f"{{{S}}}{t}"
    if sheets:                                            # renamed sheets: names, references, formulas
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            ln = etree.QName(el).localname
            if ln == "sheet" and el.get("name") in sheets:
                el.set("name", sheets[el.get("name")])
            if ln in ("f", "formula", "formula1", "formula2", "definedName") and el.text:
                el.text = _sheet_refs(el.text, sheets)
            if ln == "worksheetSource" and el.get("sheet") in sheets:
                el.set("sheet", sheets[el.get("sheet")])
            if ln == "lpstr" and el.text in sheets:
                el.text = sheets[el.text]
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
    elif re.match(r"xl/comments\d*\.xml|xl/comments/comment\d+\.xml", name):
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
    elif name.startswith("xl/pivotCache/pivotCacheRecords"):
        for r in list(root):                              # a copy of the source rows: emptied,
            root.remove(r)                                # Excel rebuilds it on open
        root.set("count", "0")
    elif name.startswith("xl/pivotCache/pivotCacheDefinition"):
        root.set("refreshOnLoad", "1")
        for el in root.iter():
            if isinstance(el.tag, str) and etree.QName(el).localname in ("s", "n") and el.get("v") is not None:
                hits = m.find(el.get("v"))
                if hits:
                    el.tag = s("s")
                    el.set("v", replace_text(el.get("v"), m))


def _xlsx(doc, m, visuals, out):
    _office(doc.path, m, visuals, out, _xlsx_part, {u.ref.member: u for u in doc.units if u.id.startswith("media:")})


# ---------------- CSV ----------------

def _csv(doc, m, visuals, out):
    enc = doc.info.get("encoding", "utf-8")
    text = open(doc.path, "rb").read().decode(enc)
    delim = doc.info.get("delimiter", ",")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    rows = [[replace_text(v, m) for v in r] for r in rows]
    nl = "\r\n" if "\r\n" in text[:5000] else "\n"
    with open(out, "w", encoding=enc, newline="") as f:
        csv.writer(f, delimiter=delim, lineterminator=nl).writerows(rows)
