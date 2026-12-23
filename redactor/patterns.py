"""Deterministic detectors: formats with checksums or strong context.

High precision by design. A 9-digit number is only a routing number if its checksum passes
AND a word like "routing" is nearby; a 16-digit number is only a card if Luhn passes. The
model layer is for everything that needs judgment.
"""
import hashlib, re

from stdnum import iban, luhn
from stdnum.us import ein, rtn

CTX = 48   # characters of look-behind for context words


def _ctx(text, start, words):
    return re.search(words, text[max(0, start - CTX):start], re.I) is not None


def _ssn_ok(a, g, s):
    return a not in ("000", "666") and a[0] != "9" and g != "00" and s != "0000"


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _base58check(s):
    n = 0
    for ch in s:
        n = n * 58 + _B58.index(ch)
    raw = n.to_bytes(25, "big") if n.bit_length() <= 200 else b""
    return len(raw) == 25 and hashlib.sha256(hashlib.sha256(raw[:-4]).digest()).digest()[:4] == raw[-4:]


def _bech32(s):
    hrp, _, data = s.lower().rpartition("1")
    if not hrp or len(data) < 6 or any(c not in _BECH for c in data):
        return False
    chk = 1
    for v in [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp] + [_BECH.index(c) for c in data]:
        top = chk >> 25; chk = (chk & 0x1ffffff) << 5 ^ v
        for i, g in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            chk ^= g if (top >> i) & 1 else 0
    return chk in (1, 0x2bc830a3)          # bech32 (segwit v0) or bech32m (taproot)


def _vin_ok(v):
    """North American VIN check digit (position 9)."""
    tr = {**{str(i): i for i in range(10)}, **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMN", range(1, 6))),
          "P": 7, "R": 9, **dict(zip("STUVWXYZ", range(2, 10)))}
    w = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
    total = sum(tr[c] * k for c, k in zip(v, w))
    return v[8] == ("X" if total % 11 == 10 else str(total % 11))


def find(text):
    """[(start, end, category, matched_text)], non-overlapping, longest first. Numbers only
    have to stand apart from other digits: OCR can glue a label to one ("SSN457-82-1093")."""
    hits = []
    add = lambda m, cat, g=0: hits.append((m.start(g), m.end(g), cat, m.group(g)))

    for m in re.finditer(r"(?<![\d-])(\d{3})[- ](\d{2})[- ](\d{4})(?![\d-])", text):
        a, g, s = m.groups()
        if _ssn_ok(a, g, s):
            add(m, "SSN")
        elif a[0] == "9" and g[0] in "78":
            add(m, "TAX_ID")   # ITIN
    for m in re.finditer(r"(?<![\d-])\d{9}(?![\d-])", text):
        if _ctx(text, m.start(), r"ssn|social security|soc\.? sec") and _ssn_ok(m.group()[:3], m.group()[3:5], m.group()[5:]):
            add(m, "SSN")
        elif _ctx(text, m.start(), r"routing|aba|rtn|transit") and rtn.is_valid(m.group()):
            add(m, "ROUTING")
    for m in re.finditer(r"(?<![\d-])\d(?:[ -]{1,3}\d){8}(?![\d-])", text):
        d = re.sub(r"\D", "", m.group())
        if re.search(r"\d {1,3}\d", m.group()) and _ctx(text, m.start(), r"ssn|social security|soc\.? sec|taxpayer id|\btin\b") \
                and _ssn_ok(d[:3], d[3:5], d[5:]):
            add(m, "SSN")   # comb boxes on forms: one digit per box
    for m in re.finditer(r"[Xx*•]{3}[- ]?[Xx*•]{2}[- ]?(\d{4})\b", text):
        add(m, "SSN")   # masked SSN: the last four still identify
    for m in re.finditer(r"(?:ending in|last (?:four|4)(?: digits)?:?)\s*(\d{4})\b", text, re.I):
        cat = ("SSN" if _ctx(text, m.start() + 1, r"ssn|social security") else
               "CARD" if _ctx(text, m.start() + 1, r"card|visa|mastercard|amex|discover|debit|credit") else
               "ACCOUNT" if _ctx(text, m.start() + 1, r"account|acct") else None)
        if cat:
            add(m, cat, 1)
    for m in re.finditer(r"(?<![\d-])\d{2}-\d{7}(?![\d-])", text):
        if ein.is_valid(m.group()) or _ctx(text, m.start(), r"\bein\b|employer id|tax id|tin\b"):
            add(m, "TAX_ID")
    for m in re.finditer(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])", text):
        d = re.sub(r"\D", "", m.group())
        if 13 <= len(d) <= 19 and d[0] in "3456" and luhn.is_valid(d):
            add(m, "CARD")
    for m in re.finditer(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", text):
        if iban.is_valid(m.group()):
            add(m, "ACCOUNT")
    for m in re.finditer(r"(?<![\d.-])(?:\d[ -]?){5,16}\d(?![\d-])", text):
        if re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?|\d{2}-\d{2}-\d{2,4}", m.group()):
            continue   # a date ("Account closed 2024-08"), not an account number
        if _ctx(text, m.start(), r"account|acct|a/c|acc(?:t)?\.? ?(?:no|#)|member|policy|loan|contract no"):
            add(m, "ACCOUNT")
    for m in re.finditer(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
        add(m, "EMAIL")
    for m in re.finditer(r"(?<![\d-])(?:\+?1[\s.-]?)?\(?([2-9]\d{2})\)?[\s.-]?\d{3}[\s.-]\d{4}(?![\d-])", text):
        if m.group(1) not in ("800", "833", "844", "855", "866", "877", "888", "900"):
            add(m, "PHONE")      # toll-free numbers belong to businesses; the model judges those
    for m in re.finditer(r"(?<![\w+])\+(?!1\b)\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}(?![\w.,-])", text):
        if len(re.sub(r"\D", "", m.group())) >= 9 and not re.search(r"\.\d{2}$", m.group()):
            add(m, "PHONE")   # international; not "+925.00" style amounts
    # A capitalized name after a title ("Dear Ms. Halvorsen"): a person, whatever the model
    # makes of it. One name word only, so "Dr. Smith Medical" doesn't make "Medical" a name;
    # and not "Dr" after a capitalized word, which is a street ("Oak Dr. Suite 4").
    for m in re.finditer(r"\b(Mr|Mrs|Ms|Mx|Miss|Dr|Prof)\.?[ \t]+(?:[A-Z]\.[ \t]?)?[A-Z](?:[a-z]|['\u2019][A-Z])[A-Za-z'\u2019-]*\b", text):
        if m.group(1) == "Dr" and re.search(r"[A-Z][A-Za-z]*\.?[ \t]+$", text[max(0, m.start() - 40):m.start()]):
            continue
        add(m, "PERSON")
    date = (r"(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|"
            r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? \d{4}|"
            r"\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]* \d{4})")
    for m in re.finditer(date, text):
        if _ctx(text, m.start(), r"\bdob\b|d\.o\.b|birth|born|birthday"):
            add(m, "DOB")
    for m in re.finditer(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])", text):
        add(m, "IP")
    for m in re.finditer(r"(?:\bMRN|medical record (?:number|no\.?|#)|patient (?:id|number|no\.?))[\s:#]*([A-Z0-9][A-Z0-9-]{4,})", text, re.I):
        add(m, "MEDICAL_ID", 1)
    for m in re.finditer(r"(?:\bDL\b|driver'?s? licen[cs]e(?: (?:no|number|#))?|licen[cs]e (?:no|number|#)|passport(?: (?:no|number|#))?)[\s:#.]*([A-Z]{0,2}[\s-]?\d[A-Z0-9-]{4,14})", text, re.I):
        add(m, "ID_NUMBER", 1)

    for m in re.finditer(r"\b[A-Z0-9]{17}\b", text):
        v = m.group()
        if re.search(r"\d", v) and re.search(r"[A-Z]", v) and (
                (not re.search(r"[IOQ]", v) and _vin_ok(v)) or _ctx(text, m.start(), r"\bvin\b|vehicle id")):
            add(m, "VEHICLE")   # with the label nearby, also VINs a scan misread (O for 0)
    # Crypto wallets: they tie a person to their whole transaction history.
    for m in re.finditer(r"\b0x[0-9a-fA-F]{40}\b(?![0-9a-fA-F])", text):
        add(m, "ACCOUNT")
    for m in re.finditer(r"\b(?:bc|tb|ltc)1[02-9ac-hj-np-z]{8,87}\b", text, re.I):
        if _bech32(m.group()):
            add(m, "ACCOUNT")
    for m in re.finditer(r"(?<![\w])[13LM][1-9A-HJ-NP-Za-km-z]{25,34}(?![\w])", text):
        try:
            if _base58check(m.group()):
                add(m, "ACCOUNT")
        except ValueError:
            pass

    # Keep the longest of overlapping hits.
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    out, end = [], -1
    for h in hits:
        if h[0] >= end:
            out.append(h); end = h[1]
        elif h[1] - h[0] > out[-1][1] - out[-1][0] and h[0] >= out[-1][0]:
            out[-1] = h; end = h[1]
    return out
