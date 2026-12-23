"""RapidOCR (PaddleOCR's PP-OCR models on ONNX Runtime): the engine on Linux and Windows.
The models ship inside the Python package, so it needs no download and no network. It
reports a box for every character, so a value inside a longer line ("SSN: 531-74-2286")
gets a box of its own, as with Apple Vision."""
import logging, os

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        from rapidocr import RapidOCR
        _ENGINE = RapidOCR(params={
            "Global.log_level": "error",
            "Global.text_score": 0.0,          # keep hard-to-read lines too: they may be personal
            "Global.max_side_len": int(os.environ.get("REDACT_OCR_MAX_SIDE", "3000")),
            # Line boxes hug the text: the default padding (1.6) reaches into the lines above
            # and below, and their black boxes would cover neighbouring text. 1.3 reads the
            # test scans as well as 1.6 does.
            "Det.unclip_ratio": 1.3,
        })
    return _ENGINE


class Line:
    def __init__(self, text, conf, bbox, chars):
        self.text, self.conf, self.bbox = text, conf, bbox
        self._chars = chars     # per character of text: normalized box, None for spaces
        ink = [i for i, b in enumerate(chars) if b]
        self._first, self._last = (ink[0], ink[-1]) if ink else (0, len(text) - 1)
        self._cw = (bbox[2] - bbox[0]) / max(len(ink), 1)

    def span_bbox(self, start, end):
        """Normalized (x0, y0, x1, y1), origin top-left, for characters [start, end). The
        recognizer's character edges run a little inside the ink, so a box takes the line's
        own edge where the value ends with the line, and half a character more elsewhere."""
        boxes = [b for b in self._chars[start:end] if b]
        if not boxes:
            return self.bbox
        x0, x1 = min(b[0] for b in boxes), max(b[2] for b in boxes)
        x0 = self.bbox[0] if start <= self._first else max(self.bbox[0], x0 - self._cw / 2)
        x1 = self.bbox[2] if end > self._last else min(self.bbox[2], x1 + self._cw / 2)
        return (x0, self.bbox[1], x1, self.bbox[3])


def _box(quad, W, H):
    xs, ys = [float(p[0]) for p in quad], [float(p[1]) for p in quad]
    return (max(min(xs) / W, 0.0), max(min(ys) / H, 0.0), min(max(xs) / W, 1.0), min(max(ys) / H, 1.0))


def read(image_path):
    """Lines of text, top to bottom."""
    from PIL import Image
    with Image.open(image_path) as im:
        W, H = im.size
    r = _engine()(image_path, return_word_box=True, return_single_char_box=True)
    lines = []
    for k, text in enumerate(r.txts or ()):
        if not text.strip():
            continue
        bbox = _box(r.boxes[k], W, H)
        cboxes = [_box(c[2], W, H) for c in (r.word_results[k] if r.word_results and k < len(r.word_results) else ())]
        chars, it = [], iter(cboxes)
        if len(cboxes) == sum(1 for ch in text if not ch.isspace()):
            chars = [None if ch.isspace() else next(it) for ch in text]
        else:       # no usable character boxes: spread the line's width evenly
            n = max(len(text), 1)
            chars = [None if ch.isspace() else (bbox[0] + (bbox[2] - bbox[0]) * j / n, bbox[1],
                                                 bbox[0] + (bbox[2] - bbox[0]) * (j + 1) / n, bbox[3])
                     for j, ch in enumerate(text)]
        lines.append(Line(text, float(r.scores[k]), bbox, chars))
    lines.sort(key=lambda l: (round(l.bbox[1], 2), l.bbox[0]))
    return lines
