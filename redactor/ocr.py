"""Text recognition with character-level boxes: Apple Vision on macOS, RapidOCR on Linux and
Windows, Tesseract as an alternative anywhere (REDACT_OCR=vision|rapidocr|tesseract). Each
returns the same thing: lines with text, a confidence and a box, and the box of any
character range in a line."""
import os

from . import plat


def engine():
    return (os.environ.get("REDACT_OCR") or ("vision" if plat.MAC else "rapidocr")).lower()


def read(image_path):
    """Lines of text, top to bottom. Each has .text, .conf (0-1), .bbox (normalized x0, y0,
    x1, y1, origin top-left) and .span_bbox(start, end) for characters [start, end)."""
    name = engine()
    if name == "vision":
        from . import ocr_vision as eng
    elif name == "rapidocr":
        from . import ocr_rapid as eng
    elif name == "tesseract":
        from . import ocr_tesseract as eng
    else:
        raise ValueError(f"unknown OCR engine {name!r} (REDACT_OCR: vision, rapidocr or tesseract)")
    return eng.read(image_path)
