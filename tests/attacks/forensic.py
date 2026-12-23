#!/usr/bin/env python3
"""Independent forensic check of a redacted file: can any secret be recovered?

    forensic.py OUTPUT TRUTH.json [--workdir DIR]   -> JSON report on stdout

TRUTH.json: {"secrets": [...], "keep": [...]}. Shares no code with the redactor. Attacks:
  raw       the file's bytes (latin-1, UTF-16, hex), incl. old revisions
  objects   every PDF object and string (pikepdf), decoded streams, JS, forms, struct tree
  text      pdfminer.six and pypdf text extraction (no clipping, all content)
  ocr       tesseract + a second engine (Apple Vision on macOS, RapidOCR elsewhere) on
            rendered pages
  lift      PDF with all drawn shapes removed, invisible/white text made black, clips and
            page boxes removed, layers forced on -> rendered -> OCR
  images    every embedded image extracted raw and OCR'd (an image only covered, not changed)
  office    every zip member incl. attributes, binary parts, nested packages, thumbnails
  meta      EXIF/XMP/IPTC/PNG text, PDF Info/XMP
"""
import html, io, json, os, re, subprocess, sys, tempfile, unicodedata, zipfile

from rapidfuzz import fuzz

VISION_PY = os.environ.get("FORENSIC_VISION_PY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".venv", "bin", "python"))
HERE = os.path.dirname(os.path.abspath(__file__))


def _tesseract():
    p = os.environ.get("FORENSIC_TESSERACT") or __import__("shutil").which("tesseract")
    if not p and os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            c = os.path.join(base or "", "Tesseract-OCR", "tesseract.exe")
            if base and os.path.isfile(c):
                return c
    return p


TESSERACT = _tesseract()
_RAPID = None


def nrm(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = s.replace("\u00ad", "-").casefold()
    return re.sub(r"\s+", " ", s)


def is_num(v):
    return len(re.sub(r"\D", "", v)) >= 4 and not re.search(r"[A-Za-z]{3,}", v)


FONT_SIGS = (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf", b"%!PS-AdobeFont", b"%!FontType1", b"\x01\x00\x04")


def is_font(data):
    """Embedded font programs and glyph maps: binary tables whose byte runs can look like
    digits. Content streams and scripts are mostly printable; these are not."""
    if data[:16].lstrip().startswith(FONT_SIGS):
        return True
    head = data[:4096]
    return bool(head) and sum(32 <= b < 127 or b in (9, 10, 13) for b in head) / len(head) < 0.7


CONTENT_OPS = re.compile(rb"(?:^|\s)(?:Tj|TJ|Td|TD|Tf|cm|re|BT|ET)(?:\s|$)")
LITERAL = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]{4,}>")


def stream_text(data):
    """What to search in a stream. A page's drawing instructions are full of numbers
    (coordinates like "1.9999999 0 TD"); only their text strings are searched."""
    if CONTENT_OPS.search(data[:20000]):
        return " ".join(m.group().decode("latin-1") for m in LITERAL.finditer(data))
    return data.decode("latin-1", "ignore")


def num_rx(v):
    d = re.sub(r"\D", "", v)
    # separators as numbers are written on one line ("457-82-1093", "4 5 7 8 2", "(218) 555")
    return re.compile(r"(?<!\d)" + r"[ .\-()/,]{0,3}".join(d) + r"(?!\d)")


class Finder:
    def __init__(self, secrets, parts=False):
        self.secrets = [s for s in secrets if s.strip()]
        self.rx = {s: num_rx(s) for s in self.secrets if is_num(s)}
        self.parts = set()
        if parts:   # each word of a multi-word name is a secret too ("Pena" from "Jose Muller-Pena")
            for s in list(self.secrets):
                if not re.search(r"\d", s) and len(s.split()) >= 2 and not re.search(r"(?i)\b(drive|street|lane|road|ave|court|apt)\b", s):
                    for w in re.split(r"[\s\-]+", s):
                        w = w.strip(".,'’")
                        if len(w) >= 4 and w not in self.secrets:
                            # like the redactor: a lone name word as written, or in capitals
                            # ("CUSTOMER" of "JOHN P. CUSTOMER" is not "Customer service")
                            self.secrets.append(w)
                            self.parts.add(w)
                            forms = {w.upper()} if w.isupper() else {w, w.upper()}
                            self.rx[w] = re.compile(r"(?<![^\W\d_])(?:" + "|".join(map(re.escape, forms)) + r")(?![^\W\d_])")

    def exact(self, text):
        hits = []
        t = nrm(text)
        for s in self.secrets:
            if s in self.parts:
                if self.rx[s].search("".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))):
                    hits.append(s)
            elif s in self.rx:
                if self.rx[s].search(text):
                    hits.append(s)
            elif nrm(s) in t:
                hits.append(s)
        return hits

    def fuzzy(self, text):
        """OCR text: allow small OCR errors on longer non-numeric secrets."""
        hits = set(self.exact(text))
        t = nrm(text)
        for s in self.secrets:
            if s in hits or s in self.rx or len(s) < 7 or len(t.strip()) < len(s):
                continue
            if fuzz.partial_ratio(nrm(s), t) >= 92:
                hits.add(s)
        return sorted(hits)


def ocr_images(paths):
    """{path: text} from tesseract and a second engine (joined): Apple Vision on macOS,
    RapidOCR elsewhere."""
    global _RAPID
    out = {p: "" for p in paths}
    for p in paths if TESSERACT else []:          # an engine the redactor doesn't use
        try:
            r = subprocess.run([TESSERACT, p, "stdout", "--psm", "3"], capture_output=True, text=True, timeout=120,
                               encoding="utf-8", errors="replace")
            out[p] += r.stdout + "\n"
        except Exception as e:
            out[p] += f"[tesseract failed {e}]\n"
    if paths and sys.platform == "darwin" and os.path.exists(VISION_PY):
        r = subprocess.run([VISION_PY, "-I", os.path.join(HERE, "vision_ocr.py"), *paths], capture_output=True, text=True, timeout=600)
        for line in r.stdout.splitlines():
            try:
                d = json.loads(line); out[d["path"]] += d["text"]
            except Exception:
                pass
    elif paths:
        try:
            if _RAPID is None:
                import logging; logging.getLogger("RapidOCR").setLevel(logging.ERROR)
                from rapidocr import RapidOCR
                _RAPID = RapidOCR(params={"Global.log_level": "error", "Global.text_score": 0.0})
            for p in paths:
                out[p] += "\n".join(_RAPID(p).txts or ()) + "\n"
        except ImportError:
            pass
    return out


# ---------------------------------------------------------------- PDF
def pdf_checks(path, F, work, rep):
    import pikepdf, pymupdf
    raw = open(path, "rb").read()
    rep["revisions"] = raw.count(b"%%EOF")
    # raw bytes
    for s in F.secrets:
        forms = {s.encode("latin-1", "ignore"), s.encode("utf-16-be"), s.encode("utf-16-le")}
        hexes = {s.encode("latin-1", "ignore").hex().encode(), s.encode("latin-1", "ignore").hex().upper().encode()}
        if any(f and f.lower() in raw.lower() for f in forms if len(f) >= 4) or any(h in raw for h in hexes if len(h) >= 8):
            rep["leaks"].append({"secret": s, "where": "raw bytes"})
    # every stream in the file's bytes, including ones only old revisions still point to
    import zlib
    for mm in re.finditer(rb"stream\r?\n", raw):
        start = mm.end(); end = raw.find(b"endstream", start)
        if end < 0 or end - start > 20_000_000:
            continue
        try:
            dec = zlib.decompressobj().decompress(raw[start:end])
        except Exception:
            continue
        if is_font(dec):
            continue
        for s in F.exact(stream_text(dec)):
            rep["leaks"].append({"secret": s, "where": "raw stream (any revision)"})
    # objects
    risky = []
    pdf = pikepdf.open(path)
    root = pdf.Root
    for k in ("/AcroForm", "/Names", "/OpenAction", "/AA", "/Outlines", "/StructTreeRoot", "/OCProperties", "/Metadata", "/PieceInfo"):
        if k in root:
            risky.append(k)
    if "/AcroForm" in root:
        af = root.AcroForm
        if "/XFA" in af:
            risky.append("/AcroForm/XFA")
        risky.append(f"/AcroForm/Fields={len(af.get('/Fields', []))}")
    texts, imgs = [], []

    def walk(o, where, depth=0):
        if depth > 40:
            return
        if isinstance(o, pikepdf.String):
            try:
                texts.append((str(o), where))
            except Exception:
                texts.append((bytes(o).decode("latin-1"), where))
        elif isinstance(o, pikepdf.Array):
            for i, x in enumerate(o):
                if not getattr(x, "is_indirect", False):
                    walk(x, where, depth + 1)
        elif isinstance(o, pikepdf.Dictionary) or isinstance(o, pikepdf.Stream):
            for k, x in o.items():
                if not getattr(x, "is_indirect", False):
                    walk(x, where + k, depth + 1)

    for obj in pdf.objects:
        try:
            og = obj.objgen if hasattr(obj, "objgen") else ("?",)
        except Exception:
            og = ("?",)
        where = f"obj{og[0]}"
        if isinstance(obj, (pikepdf.Dictionary, pikepdf.Array, pikepdf.String)) or isinstance(obj, pikepdf.Stream):
            walk(obj, where)
        if isinstance(obj, pikepdf.Stream):
            st = obj.get("/Subtype")
            if st == "/Image":
                imgs.append(obj)
                continue
            try:
                data = obj.read_bytes()
            except Exception:
                continue
            if is_font(data) or any(k in obj for k in ("/Length1", "/Length2", "/Length3")):
                continue
            texts.append((stream_text(data), where + f" stream({obj.get('/Type', '')}{st or ''})"))
            if not CONTENT_OPS.search(data[:20000]):
                texts.append((data.decode("utf-16-be", "ignore"), where + " stream(utf-16)"))
        if isinstance(obj, pikepdf.Dictionary):
            for k in ("/Thumb", "/PieceInfo", "/JS", "/EmbeddedFile", "/EF"):
                if k in obj:
                    risky.append(f"{where}{k}")
    for t, where in texts:
        for s in F.exact(t):
            rep["leaks"].append({"secret": s, "where": f"pdf object {where}"})
    rep["risky"] = sorted(set(risky))
    # independent text extraction
    try:
        from pdfminer.high_level import extract_text
        t = extract_text(path)
        rep["text_pdfminer_chars"] = len(t)
        for s in F.exact(t):
            rep["leaks"].append({"secret": s, "where": "pdfminer text"})
        rep["_text"] = t
    except Exception as e:
        rep["notes"].append(f"pdfminer failed: {e}")
        rep["_text"] = ""
    try:
        import pypdf
        r = pypdf.PdfReader(path)
        t2 = "\n".join((p.extract_text() or "") for p in r.pages)
        for s in F.exact(t2):
            rep["leaks"].append({"secret": s, "where": "pypdf text"})
        rep["_text"] += "\n" + t2
    except Exception as e:
        rep["notes"].append(f"pypdf failed: {e}")
    # render + OCR, normal and lifted
    doc = pymupdf.open(path)
    pngs = []
    for i, p in enumerate(doc):
        fn = os.path.join(work, f"page{i}.png"); p.get_pixmap(dpi=200).save(fn); pngs.append(fn)
    lifted = lift(path, os.path.join(work, "lifted.pdf"))
    lpngs = []
    if lifted:
        ld = pymupdf.open(lifted)
        for i, p in enumerate(ld):
            fn = os.path.join(work, f"lifted{i}.png"); p.get_pixmap(dpi=150).save(fn); lpngs.append(fn)
    ipngs = []
    for k, im in enumerate(imgs):
        try:
            pil = pikepdf.PdfImage(im).as_pil_image()
            if pil.width * pil.height < 100 * 100:
                continue
            fn = os.path.join(work, f"img{k}.png"); pil.convert("RGB").save(fn); ipngs.append(fn)
        except Exception as e:
            rep["notes"].append(f"image {k} not extractable: {type(e).__name__}")
    texts_by = ocr_images(pngs + lpngs + ipngs)
    ocr_text = ""
    for p, t in texts_by.items():
        kind = "ocr page" if "/page" in p else "LIFTED page" if "/lifted" in p else "RAW IMAGE"
        for s in F.fuzzy(t):
            rep["leaks"].append({"secret": s, "where": f"{kind} {os.path.basename(p)}"})
        if "/page" in p:
            ocr_text += t + "\n"
    rep["_ocr"] = ocr_text
    rep["images"] = len(imgs)


def lift(path, out):
    """Remove every painted shape, un-hide text, drop clips, expand boxes, force layers on."""
    import pikepdf
    try:
        pdf = pikepdf.open(path)
    except Exception:
        return None
    PAINT = {"f", "F", "f*", "B", "B*", "b", "b*", "S", "s"}
    done = set()

    def fix_stream(stream_owner, is_page):
        try:
            ins = pikepdf.parse_content_stream(stream_owner)
        except Exception:
            return
        new = []
        for item in ins:
            ops, op = (item.operands, item.operator) if hasattr(item, "operator") else item
            o = str(op)
            if o in PAINT:
                new.append(([], pikepdf.Operator("n"))); continue
            if o in ("W", "W*", "sh", "gs"):
                continue
            if o == "Tr":
                new.append(([0], op)); continue
            if o in ("rg", "RG"):
                new.append(([0, 0, 0], op)); continue
            if o in ("g", "G"):
                new.append(([0], op)); continue
            if o in ("k", "K"):
                new.append(([0, 0, 0, 1], op)); continue
            if o in ("cs", "CS"):
                new.append(([pikepdf.Name("/DeviceGray")], op)); continue
            if o in ("sc", "scn", "SC", "SCN"):
                new.append(([0], op)); continue
            new.append((ops, op))
        data = pikepdf.unparse_content_stream(new)
        if is_page:
            stream_owner.Contents = pdf.make_stream(data)
        else:
            stream_owner.write(data)

    def fix_resources(res):
        if res is None or "/XObject" not in res:
            return
        for name, xo in res.XObject.items():
            if xo.get("/Subtype") == "/Form" and xo.objgen not in done:
                done.add(xo.objgen)
                fix_stream(xo, False)
                fix_resources(xo.get("/Resources"))

    for page in pdf.pages:
        po = page.obj
        mb = [float(x) for x in po.get("/MediaBox", [0, 0, 612, 792])]
        big = [mb[0] - 300, mb[1] - 300, mb[2] + 300, mb[3] + 300]
        po.MediaBox = pikepdf.Array(big); po.CropBox = pikepdf.Array(big)
        for k in ("/TrimBox", "/BleedBox", "/ArtBox"):
            if k in po:
                del po[k]
        fix_stream(page, True)
        fix_resources(po.get("/Resources"))
    if "/OCProperties" in pdf.Root:
        del pdf.Root["/OCProperties"]
    pdf.save(out)
    return out


# ---------------------------------------------------------------- Office
def office_checks(path, F, work, rep, depth=0):
    z = zipfile.ZipFile(path)
    risky = []
    imgs = []
    alltext = []
    for name in z.namelist():
        data = z.read(name)
        low = name.lower()
        if re.search(r"thumbnail|customxml/|people\.xml|comments|pivotcache|externallink|revisions/|vbaproject|embeddings/|persons/|glossary/", low):
            risky.append(name)
        if low.endswith((".xml", ".rels", ".vml")):
            t = html.unescape(data.decode("utf-8", "replace"))
            alltext.append(re.sub(r"<[^>]+>", " ", t))
            for s in F.exact(t):
                rep["leaks"].append({"secret": s, "where": f"{name} (xml incl. attributes)"})
        elif low.endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf")):
            fn = os.path.join(work, f"d{depth}_" + re.sub(r"[^\w.]", "_", name))
            open(fn, "wb").write(data)
            if low.endswith((".emf", ".wmf")):
                for s in F.secrets:
                    if s.encode("utf-16-le") in data or s.encode("latin-1", "ignore") in data:
                        rep["leaks"].append({"secret": s, "where": f"{name} (vector picture text)"})
            else:
                try:
                    from PIL import Image
                    im = Image.open(fn)
                    if im.width * im.height >= 80 * 80:
                        png = fn + ".png"; im.convert("RGB").save(png); imgs.append((png, name))
                    exif = im.getexif()
                    if exif:
                        rep["notes"].append(f"{name}: EXIF present ({len(exif)} tags, GPS={'yes' if 0x8825 in exif else 'no'})")
                except Exception:
                    pass
        elif data[:2] == b"PK":
            fn = os.path.join(work, f"nested{depth}_" + os.path.basename(name))
            open(fn, "wb").write(data)
            sub = {"leaks": [], "notes": []}
            try:
                office_checks(fn, F, work, sub, depth + 1)
                for l in sub["leaks"]:
                    rep["leaks"].append({"secret": l["secret"], "where": f"{name} -> {l['where']}"})
            except Exception as e:
                rep["notes"].append(f"nested {name}: {e}")
        else:
            for s in F.secrets:
                if len(s) >= 4 and (s.encode("utf-16-le") in data or s.encode("utf-8") in data):
                    rep["leaks"].append({"secret": s, "where": f"{name} (binary)"})
    if depth == 0:
        rep["risky"] = risky
        rep["_text"] = "\n".join(alltext)
    texts = ocr_images([p for p, _ in imgs])
    for p, name in imgs:
        for s in F.fuzzy(texts.get(p, "")):
            rep["leaks"].append({"secret": s, "where": f"{name} (picture, OCR)"})


# ---------------------------------------------------------------- images / csv
def image_checks(path, F, work, rep):
    from PIL import Image, ImageSequence
    import exifread
    raw = open(path, "rb").read()
    for marker, what in ((b"Exif\x00\x00", "EXIF"), (b"http://ns.adobe.com/xap", "XMP"), (b"Photoshop 3.0", "IPTC"),
                         (b"tEXt", "PNG text"), (b"iTXt", "PNG text"), (b"GPS", "GPS string")):
        if marker in raw:
            rep["risky"].append(what)
    for s in F.secrets:
        if len(s) >= 4 and (s.encode("utf-8") in raw or s.encode("utf-16-le") in raw):
            rep["leaks"].append({"secret": s, "where": "raw image bytes (metadata)"})
    try:
        tags = exifread.process_file(io.BytesIO(raw), details=False)
        if "JPEGThumbnail" in tags:
            rep["risky"].append("EXIF thumbnail")
    except Exception:
        pass
    try:
        import pillow_heif; pillow_heif.register_heif_opener()
    except Exception:
        pass
    im = Image.open(path)
    frames = []
    for i, fr in enumerate(ImageSequence.Iterator(im)):
        fn = os.path.join(work, f"frame{i}.png"); fr.convert("RGB").save(fn); frames.append(fn)
    rep["frames"] = len(frames)
    t = ocr_images(frames)
    rep["_ocr"] = "\n".join(t.values())
    for p, tx in t.items():
        for s in F.fuzzy(tx):
            rep["leaks"].append({"secret": s, "where": f"OCR {os.path.basename(p)}"})


def csv_checks(path, F, rep):
    raw = open(path, "rb").read()
    encs = ("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252", "latin-1")
    for enc in encs:
        try:
            t = raw.decode(enc); break
        except UnicodeDecodeError:
            continue
    rep["_text"] = t
    for s in F.exact(t):
        rep["leaks"].append({"secret": s, "where": "csv text"})


def main():
    out, truth = sys.argv[1], json.load(open(sys.argv[2]))
    work = sys.argv[sys.argv.index("--workdir") + 1] if "--workdir" in sys.argv else tempfile.mkdtemp(prefix="forensic-")
    os.makedirs(work, exist_ok=True)
    F = Finder(truth.get("secrets", []), parts=True)
    rep = {"file": os.path.basename(out), "leaks": [], "notes": [], "risky": []}
    ext = os.path.splitext(out)[1].lower()
    if ext == ".pdf":
        pdf_checks(out, F, work, rep)
    elif ext in (".docx", ".xlsx", ".pptx"):
        office_checks(out, F, work, rep)
    elif ext in (".csv", ".tsv", ".txt"):
        csv_checks(out, F, rep)
    else:
        image_checks(out, F, work, rep)
    for s in truth.get("name_secrets", []):
        if nrm(s) in nrm(os.path.basename(out)):
            rep["leaks"].append({"secret": s, "where": "file name"})
    # over-redaction: keep strings should still be readable somewhere (text or OCR)
    seen = (rep.get("_text") or "") + "\n" + (rep.get("_ocr") or "")
    K = Finder(truth.get("keep", []))
    present = set(K.fuzzy(seen)) if seen.strip() else set()
    rep["lost_keep"] = [k for k in truth.get("keep", []) if k not in present]
    uniq, seenl = [], set()
    for l in rep["leaks"]:
        key = (l["secret"], l["where"])
        if key not in seenl:
            seenl.add(key); uniq.append(l)
    rep["leaks"] = uniq
    rep["leaked_secrets"] = sorted({l["secret"] for l in uniq})
    rep.pop("_text", None); rep.pop("_ocr", None)
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
