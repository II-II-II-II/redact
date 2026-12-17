"""GLiNER-PII: a small local NER model (NVIDIA). Fast, good at names and addresses, no
judgment about which organizations matter -- that is Qwen's job."""
import os, warnings

from . import config

LABELS = {
    "person": "PERSON", "street_address": "ADDRESS", "email": "EMAIL", "phone_number": "PHONE",
    "ssn": "SSN", "account_number": "ACCOUNT", "credit_debit_card": "CARD",
    "date_of_birth": "DOB", "organization": "ORG", "medical_record_number": "MEDICAL_ID",
    "license_plate": "VEHICLE", "national_id": "ID_NUMBER",
}
_MODEL = None


def model():
    global _MODEL
    if _MODEL is None:
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        warnings.filterwarnings("ignore")
        import logging; logging.disable(logging.WARNING)
        from gliner import GLiNER
        _MODEL = GLiNER.from_pretrained(config.GLINER_MODEL)
        logging.disable(logging.NOTSET)
    return _MODEL


def find(text, threshold=0.45):
    """[(start, end, category, text, score)]. GLiNER truncates long inputs, so feed it
    line-aligned windows of ~1200 characters."""
    if not text.strip():
        return []
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + 1200)
        if end < len(text):
            nl = text.rfind("\n", start + 600, end)
            end = nl + 1 if nl > 0 else end
        chunk = text[start:end]
        if chunk.strip():
            for e in model().predict_entities(chunk, list(LABELS), threshold=threshold):
                out.append((start + e["start"], start + e["end"], LABELS[e["label"]], e["text"], e["score"]))
        start = end
    return out
