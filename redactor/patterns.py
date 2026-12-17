"""Deterministic detectors: formats with checksums or strong context.

High precision by design. A 9-digit number is only a routing number if its checksum passes
AND a word like "routing" is nearby; a 16-digit number is only a card if Luhn passes. The
model layer is for everything that needs judgment.
"""
import re

from stdnum import iban, luhn
from stdnum.us import ein, rtn

CTX = 48   # characters of look-behind for context words


def _ctx(text, start, words):
    return re.search(words, text[max(0, start - CTX):start], re.I) is not None


def _ssn_ok(a, g, s):
    return a not in ("000", "666") and a[0] != "9" and g != "00" and s != "0000"


def find(text):
    """[(start, end, category, matched_text)], non-overlapping, longest first."""
    hits = []
    add = lambda m, cat, g=0: hits.append((m.start(g), m.end(g), cat, m.group(g)))

    for m in re.finditer(r"(?<![\w-])(\d{3})[- ](\d{2})[- ](\d{4})(?![\w-])", text):
        a, g, s = m.groups()
        if _ssn_ok(a, g, s):
            add(m, "SSN")
        elif a[0] == "9" and g[0] in "78":
            add(m, "TAX_ID")   # ITIN
    for m in re.finditer(r"(?<![\w-])\d{9}(?![\w-])", text):
        if _ctx(text, m.start(), r"ssn|social security|soc\.? sec") and _ssn_ok(m.group()[:3], m.group()[3:5], m.group()[5:]):
            add(m, "SSN")
        elif _ctx(text, m.start(), r"routing|aba|rtn|transit") and rtn.is_valid(m.group()):
            add(m, "ROUTING")
    for m in re.finditer(r"[Xx*•]{3}[- ]?[Xx*•]{2}[- ]?(\d{4})\b", text):
        add(m, "SSN")   # masked SSN: the last four still identify
    for m in re.finditer(r"(?:ending in|last (?:four|4)(?: digits)?:?)\s*(\d{4})\b", text, re.I):
        cat = ("SSN" if _ctx(text, m.start() + 1, r"ssn|social security") else
               "CARD" if _ctx(text, m.start() + 1, r"card|visa|mastercard|amex|discover|debit|credit") else
               "ACCOUNT" if _ctx(text, m.start() + 1, r"account|acct") else None)
        if cat:
            add(m, cat, 1)
    for m in re.finditer(r"(?<![\w-])\d{2}-\d{7}(?![\w-])", text):
        if ein.is_valid(m.group()) or _ctx(text, m.start(), r"\bein\b|employer id|tax id|tin\b"):
            add(m, "TAX_ID")
    for m in re.finditer(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])", text):
        d = re.sub(r"\D", "", m.group())
        if 13 <= len(d) <= 19 and d[0] in "3456" and luhn.is_valid(d):
            add(m, "CARD")
    for m in re.finditer(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", text):
        if iban.is_valid(m.group()):
            add(m, "ACCOUNT")
    for m in re.finditer(r"(?<![\w.-])(?:\d[ -]?){5,16}\d(?![\w-])", text):
        if re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?|\d{2}-\d{2}-\d{2,4}", m.group()):
            continue   # a date ("Account closed 2024-08"), not an account number
        if _ctx(text, m.start(), r"account|acct|a/c|acc(?:t)?\.? ?(?:no|#)|member|policy|loan|contract no"):
            add(m, "ACCOUNT")
    for m in re.finditer(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
        add(m, "EMAIL")
    for m in re.finditer(r"(?<![\w-])(?:\+?1[\s.-]?)?\(?([2-9]\d{2})\)?[\s.-]?\d{3}[\s.-]\d{4}(?![\w-])", text):
        add(m, "PHONE")
    for m in re.finditer(r"(?<![\w+])\+(?!1\b)\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}(?![\w.,-])", text):
        if len(re.sub(r"\D", "", m.group())) >= 9 and not re.search(r"\.\d{2}$", m.group()):
            add(m, "PHONE")   # international; not "+925.00" style amounts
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

    # Keep the longest of overlapping hits.
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    out, end = [], -1
    for h in hits:
        if h[0] >= end:
            out.append(h); end = h[1]
        elif h[1] - h[0] > out[-1][1] - out[-1][0] and h[0] >= out[-1][0]:
            out[-1] = h; end = h[1]
    return out
