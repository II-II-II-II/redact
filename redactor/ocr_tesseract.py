"""Tesseract OCR: the engine on Linux and Windows (on macOS with REDACT_OCR=tesseract).

Tesseract's hOCR output with character boxes says where each recognized character sits on
its line, so a value inside a longer line ("SSN: 531-74-2286") gets a box of its own, as
with Apple Vision. The recognizer's character positions are approximate, so a box takes the
word's own edge wherever the value ends with the word, and reaches a little past the last
character where it ends inside one."""
import os, shutil, unicodedata

from lxml import etree

from . import plat

LINES = {"ocr_line", "ocr_header", "ocr_caption", "ocr_textfloat"}
TIMEOUT = 300   # seconds per page


def binary():
    p = os.environ.get("REDACT_TESSERACT") or shutil.which("tesseract")
    if not p and plat.WIN:      # the Windows installer doesn't put itself on PATH
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
            c = os.path.join(base or "", "Tesseract-OCR", "tesseract.exe")
            if base and os.path.isfile(c):
                return c
    if not p:
        raise RuntimeError("Tesseract OCR is not installed (see README.md, Install); "
                           "or set REDACT_TESSERACT to the tesseract program")
    return p


class Line:
    def __init__(self, text, conf, bbox, words, chars):
        self.text, self.conf, self.bbox = text, conf, bbox
        self._words = words     # [(x0, y0, x1, y1, start, end)]: normalized box, offsets in text
        self._chars = chars     # per character of text: (x0, x1) normalized, None for spaces

    def span_bbox(self, start, end):
        """Normalized (x0, y0, x1, y1), origin top-left, for characters [start, end)."""
        box = None
        for x0, y0, x1, y1, ws, we in self._words:
            a, b = max(start, ws), min(end, we)
            if a >= b:
                continue
            pad = 0.3 * (x1 - x0) / max(we - ws, 1)       # about a third of a character
            left = x0 if a == ws or self._chars[a] is None else max(x0, self._chars[a][0] - pad)
            right = x1 if b == we or self._chars[b - 1] is None else min(x1, self._chars[b - 1][1] + pad)
            r = (left, y0, max(left, right), y1)
            box = r if box is None else (min(box[0], r[0]), min(box[1], r[1]), max(box[2], r[2]), max(box[3], r[3]))
        return box or self.bbox


def read(image_path):
    """Lines of text, top to bottom. The image goes in on stdin, so no path has to survive
    the Windows code page."""
    lang = os.environ.get("REDACT_OCR_LANG", "eng")
    psm = os.environ.get("REDACT_OCR_PSM", "3")
    with open(image_path, "rb") as f:
        data = f.read()
    r = plat.run([binary(), "stdin", "stdout", "--oem", "1", "--psm", psm, "-l", lang,
                  "-c", "hocr_char_boxes=1", "hocr"], input=data, capture_output=True, timeout=TIMEOUT)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError("OCR failed: " + r.stderr.decode("utf-8", "replace").strip()[-300:])
    return parse(r.stdout)


def _title(el):
    out = {}
    for part in (el.get("title") or "").split(";"):
        bits = part.split()
        if bits:
            out[bits[0]] = bits[1:]
    return out


def _is(el, cls):
    return isinstance(el.tag, str) and (el.get("class") or "") in cls


def parse(hocr):
    root = etree.fromstring(hocr, etree.XMLParser(recover=True, huge_tree=True, no_network=True, resolve_entities=False))
    page = next((el for el in root.iter() if _is(el, {"ocr_page"})), None)
    if page is None:
        return []
    W, H = (max(float(v), 1.0) for v in _title(page)["bbox"][2:4])
    lines = []
    for ln in root.iter():
        if not _is(ln, LINES):
            continue
        vertical = _title(ln).get("textangle", ["0"])[0] in ("90", "270")
        text, chars, words, confs = [], [], [], []
        for w in ln:
            if not _is(w, {"ocrx_word"}):
                continue
            t = _title(w)
            x0, y0, x1, y1 = (float(v) for v in t["bbox"][:4])
            pieces = []        # (character, x0, x1) in pixels
            cinfo = [c for c in w if _is(c, {"ocrx_cinfo"})]
            for c in cinfo:
                xb = _title(c).get("x_bboxes") or []
                cx = (float(xb[0]), float(xb[2])) if len(xb) >= 4 else (None, None)
                pieces += [(k, *cx) for k in unicodedata.normalize("NFKC", "".join(c.itertext()))]
            if not cinfo:      # no character boxes: spread the word's width evenly
                s = unicodedata.normalize("NFKC", "".join(w.itertext()))
                n = max(len(s), 1)
                pieces = [(k, x0 + (x1 - x0) * j / n, x0 + (x1 - x0) * (j + 1) / n) for j, k in enumerate(s)]
            pieces = [p for p in pieces if not p[0].isspace()]
            if not pieces:
                continue
            if words:
                text.append(" "); chars.append(None)
            start = len(text)
            for k, cx0, cx1 in pieces:
                text.append(k)
                chars.append(None if vertical or cx0 is None else (cx0 / W, cx1 / W))
            words.append((x0 / W, y0 / H, x1 / W, y1 / H, start, len(text)))
            confs.append(float((t.get("x_wconf") or ["0"])[0]))
        if not words:
            continue
        bbox = (min(w[0] for w in words), min(w[1] for w in words), max(w[2] for w in words), max(w[3] for w in words))
        lines.append(Line("".join(text), sum(confs) / len(confs) / 100, bbox, words, chars))
    lines.sort(key=lambda l: (round(l.bbox[1], 2), l.bbox[0]))
    return lines
