"""Apple Vision text recognition (macOS; the engine behind Live Text): accurate, on-device,
and it can return the exact box of any character range -- which is what lets us black out
just "531-74-2286" inside a longer line."""
import Quartz, Vision
from Foundation import NSMakeRange, NSURL


class Line:
    def __init__(self, text, conf, bbox, cand):
        self.text, self.conf, self.bbox, self._cand = text, conf, bbox, cand

    def span_bbox(self, start, end):
        """Normalized (x0, y0, x1, y1), origin top-left, for characters [start, end)."""
        obs, err = self._cand.boundingBoxForRange_error_(NSMakeRange(start, end - start), None)
        if obs is None:
            return self.bbox
        return _flip(obs.boundingBox())


def _flip(r):
    x, y, w, h = r.origin.x, r.origin.y, r.size.width, r.size.height
    return (x, 1 - (y + h), x + w, 1 - y)


def read(image_path):
    """Lines of text, top to bottom."""
    url = NSURL.fileURLWithPath_(image_path)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f"OCR failed: {err}")
    lines = []
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)[0]
        lines.append(Line(str(cand.string()), float(cand.confidence()), _flip(obs.boundingBox()), cand))
    lines.sort(key=lambda l: (round(l.bbox[1], 2), l.bbox[0]))
    return lines
