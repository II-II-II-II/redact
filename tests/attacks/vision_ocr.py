"""Apple Vision OCR for the forensic checker (imports Vision directly, not the redactor).
usage: python vision_ocr.py IMG...  -> one JSON object per line: {"path":..., "text":...}"""
import json, sys
import Vision
from Foundation import NSURL

for p in sys.argv[1:]:
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    h = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(p), None)
    ok, err = h.performRequests_error_([req], None)
    lines = [str(o.topCandidates_(1)[0].string()) for o in (req.results() or [])] if ok else []
    print(json.dumps({"path": p, "text": "\n".join(lines)}), flush=True)
