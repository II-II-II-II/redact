"""Turn a Doc into labeled Entities.

Three detectors, one result:
  patterns  checksum/context-validated formats: always trusted
  GLiNER    fast NER: trusted for people and addresses unless Qwen says "not personal"
  Qwen4     reads the text in context: finds what the others can't (name variants,
            family members, identifying employers, health details) and vetoes false hits
Tables get one more step first: Qwen classifies each column from samples, so a
"full_name" column is redacted wholesale and only free-text columns are read cell by cell.
"""
import bisect, re, time, unicodedata
from collections import OrderedDict

from . import config, llm, ner, patterns
from .model import Entity, Unit, Visual

NUMERIC = {"SSN", "TAX_ID", "ACCOUNT", "CARD", "ROUTING", "PHONE", "ID_NUMBER", "MEDICAL_ID"}
CHUNK = 7000            # characters per model call (~2k tokens)
SMALL_TABLE = 400       # cells; smaller tables are read row by row
TITLES = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "dear", "mother", "father", "son", "daughter"}
GLINER_KEEP = {"PERSON": 0.5, "ADDRESS": 0.6, "EMAIL": 0.6, "PHONE": 0.7, "SSN": 0.7, "CARD": 0.7,
               "ACCOUNT": 0.8, "MEDICAL_ID": 0.8, "ID_NUMBER": 0.8}
# No DOB from GLiNER: it calls any date near a name a birth date (an ID's expiry date became
# [DOB_3]). Birth dates come from patterns with "birth/DOB" context, or from Qwen.


def norm(cat, value):
    if cat in NUMERIC and re.search(r"\d", value) and not re.search(r"[A-Za-z]{2,}", value):
        return re.sub(r"\D", "", value)
    return " ".join(t for t in re.split(r"[\s,.]+", value.lower()) if t)


def _name_like(v):
    """A capitalized name, or a lowercase one of two or more words ("lena achterberg" in a
    memo). A single lowercase word is too likely to be an ordinary word ("will", "bill")."""
    if re.search(r"[A-Z]", v):
        return True
    toks = v.split()
    return len(toks) >= 2 and all(re.fullmatch(r"[^\W\d_](?:[^\W\d_]|['’.-])*", t) for t in toks)


def _tokens(v):
    return set(norm("PERSON", v).split()) - TITLES


def _fits(cat, v):
    """Sanity check before redacting a whole column's value as `cat`."""
    v = v.strip()
    if cat in NUMERIC or cat in ("DOB", "IP"):
        return sum(ch.isdigit() for ch in v) >= 4 and len(v) <= 40
    if cat == "EMAIL":
        return "@" in v
    if cat == "PERSON":
        return bool(re.search(r"[A-Z]", v)) and len(v.split()) <= 6 and not re.search(r"\d{3}", v)
    return len(v) <= 200


def _compatible(a_vals, b_vals):
    a = set().union(*map(_tokens, a_vals)); b = set().union(*map(_tokens, b_vals))
    if a & {t for t in b if len(t) > 1}:
        return True
    initials = lambda ts: {t[0] for t in ts}
    return any(len(t) == 1 and t in initials(a) for t in b) and any(len(t) == 1 and t in initials(b) for t in a)


class Groups:
    """Spellings per individual entity. Index by normalized value so the same SSN written
    two ways, or a name found by both GLiNER and Qwen, lands in one group."""
    def __init__(self):
        self.g = OrderedDict()     # key -> {"cat", "values": OrderedDict, "src": set}
        self.idx = {}              # (cat, norm) -> key

    def add(self, cat, value, src, key=None):
        value = value.strip().strip(",;:")
        if len(value) < 2 or (cat == "PERSON" and (norm(cat, value) in TITLES or not _name_like(value))):
            return None
        n = (cat, norm(cat, value))
        key = self.idx.get(n) or key or f"{cat}:{n[1]}"
        grp = self.g.setdefault(key, {"cat": cat, "values": OrderedDict(), "src": set()})
        grp["values"][value] = True; grp["src"].add(src)
        self.idx[n] = key
        return key

    def merge(self, keys):
        keep = keys[0]
        for k in keys[1:]:
            if k in self.g and k != keep:
                for v in self.g[k]["values"]:
                    self.g[keep]["values"][v] = True
                self.g[keep]["src"] |= self.g[k]["src"]
                for n, kk in list(self.idx.items()):
                    if kk == k:
                        self.idx[n] = keep
                del self.g[k]


# ---------- matching: shared by counting, writing and leak checks ----------

# Accented forms of each plain letter ("n" -> ñ ń ň ņ ...), so matching ignores accents:
# a model's copy may drop them ("Pena"), and PDFs may store them as separate marks.
_ACCENTED = {}
for _cp in range(0xC0, 0x250):
    _c = chr(_cp); _b = unicodedata.normalize("NFD", _c)[0]
    if _b != _c and _b.isascii() and _b.isalpha():
        _ACCENTED.setdefault(_b, set()).add(_c)
_MARKS = "[\u0300-\u036f]*"


def _chars(t):
    """Regex for literal text that ignores accents (é, e + combining accent, or plain e),
    hyphen variants (soft hyphen, non-breaking hyphen) and curly apostrophes."""
    out = []
    for ch in unicodedata.normalize("NFD", t):
        if unicodedata.combining(ch):
            continue
        if ch in "-\u00ad\u2010\u2011":
            out.append("[-\u00ad\u2010\u2011]")
        elif ch in "'\u2019":
            out.append("['\u2019]")
        elif ch.isalpha():
            alts = "".join(sorted(_ACCENTED.get(ch.lower(), set()) | _ACCENTED.get(ch.upper(), set())))
            out.append(f"[{re.escape(ch)}{alts}]{_MARKS}" if alts else re.escape(ch) + _MARKS)
        else:
            out.append(re.escape(ch))
    return "".join(out)


def variant_regex(cat, v):
    if cat in NUMERIC and re.search(r"\d", v) and not re.search(r"[A-Za-z]{2,}", v):
        d = re.sub(r"\D", "", v)
        if re.search(r"[A-Za-z]", v) and len(d) >= 4:
            # An ID with a letter in it (license "A457-882-104-551"): the letter stays part
            # of the value; separators between characters are flexible.
            chars = re.sub(r"[^0-9A-Za-z]", "", v)
            sep = r"[\s.\-()/]{0,2}"
            core = re.search(r"\d.*\d|\d", chars).group()
            lead, trail = chars[:chars.index(core)], chars[chars.index(core) + len(core):]
            body = sep.join(map(re.escape, core))
            if lead:
                body = f"(?:{sep.join(map(re.escape, lead))}{sep})?" + body     # also without its letter
            if trail:
                body += f"(?:{sep}{sep.join(map(re.escape, trail))})?"
            edge = "[0-9]" if len(d) > 5 else "[0-9A-Za-z]"
            return f"(?<!{edge})(?i:{body})(?!{edge})"
        if len(d) >= 4:
            # Short numbers (an account's last four) only as written, with at most a space or
            # dash between digits: "33.77" or "12/34" are amounts and dates, not "3377".
            sep = r"[\s.\-()/]{0,2}" if len(d) > 5 else r"[ \-]?"
            body = sep.join(d)
            pre = r"(?:\+?1[\s.\-]?)?\(?" if cat == "PHONE" else ""
            # OCR can glue a label to a number ("DOB11/02/1981"): a long one only has to
            # stand apart from other digits.
            edge = "[0-9]" if len(d) > 5 else "[0-9A-Za-z]"
            return f"(?<!{edge}){pre}{body}(?!{edge})"
    toks = [t for t in re.split(r"[\s,]+", v) if t]
    # OCR can lose the space between two words ("7720Quillmont Drive"): make it optional.
    body = r"[\s,]*".join(map(_chars, toks))
    # A value that starts or ends with a digit, or one digit-heavy token (a date, an ID like
    # "XKZ884213977"), only has to stand apart from other digits there: OCR glues labels on
    # ("DOB11/02/1981", "MemberXKZ884213977"). So may a name of two or more words at its
    # start ("PatientRosalind K. Achterberg"). Single words keep whole-word edges ("Ann" is
    # not in "Joann").
    idlike = len(toks) == 1 and sum(c.isdigit() for c in toks[0]) >= 4
    several = len(toks) >= 2 and len(v) >= 8
    edge_l = ((r"(?<![0-9])" if toks[0][0].isdigit() or idlike or several else r"(?<![0-9A-Za-z])")
              if re.match(r"\w", toks[0]) else "")
    edge_r = ((r"(?![0-9])" if toks[-1][-1].isdigit() or idlike else r"(?![0-9A-Za-z])")
              if re.search(r"\w$", toks[-1]) else "")
    if cat == "PERSON" and len(toks) == 1:
        # one-word names are case-sensitive (so "Will" doesn't eat "will"), plus ALL CAPS
        alt = _chars(toks[0].upper())
        return f"{edge_l}(?:{body}|{alt}){edge_r}"
    return f"{edge_l}(?i:{body}){edge_r}"


class Matcher:
    """One regex for every spelling of every entity. Each spelling is its own named group, so
    a match maps straight to its entity -- also when the text writes it differently from the
    spelling found ("+1 (541) 555-0187" for "(541) 555-0187")."""
    def __init__(self, entities):
        pairs = sorted(((v, e) for e in entities for v in e.values), key=lambda p: -len(p[0]))
        self.ents, self.values, alts = [], [], []
        for v, e in pairs:
            alts.append(f"(?P<g{len(self.ents)}>{variant_regex(e.category, v)})")
            self.ents.append(e); self.values.append(v)
        self.rx = re.compile("|".join(alts)) if alts else None

    def find(self, text):
        """[(start, end, entity)], left to right, longest spelling first."""
        if not self.rx or not text:
            return []
        return [(m.start(), m.end(), self.ents[int(m.lastgroup[1:])]) for m in self.rx.finditer(text)]


# Name parts that are also everyday words in financial and insurance papers ("Will Price":
# not every "Price" column header is him). They are still redacted where a detector lists
# them on their own ("Dear Will"); they are just not added automatically.
COMMON_WORDS = {"will", "may", "june", "april", "august", "grant", "price", "bill", "mark", "bank", "banks", "cash",
                "gold", "silver", "rose", "hope", "faith", "summer", "winter", "page", "king", "young", "rich",
                "sterling", "major", "chase", "case", "day", "long", "best", "field", "hill", "park", "lake", "street",
                "lane", "west", "north", "south", "east", "hall", "stone", "wells", "bond", "charge", "fair", "penny",
                "rate", "value", "money", "branch", "story", "short", "little", "small", "free", "love", "ward", "fee",
                "due", "net", "total", "balance", "credit", "power", "trust", "joy", "dean", "ray", "frank", "guy"}


def add_name_parts(ents):
    """Every person also covers the parts of their name, so "Ms. Thornbury", a lone
    "Thornbury" (or a file name with it) is caught even when no detector listed it. Full
    spellings still win: the matcher tries longest first. A surname two people share goes
    to the first of them -- either way it is redacted."""
    taken = {norm("PERSON", v) for e in ents for v in e.values}
    for e in ents:
        if e.category != "PERSON":
            continue
        for v in list(e.values):
            for tok in re.split(r"[\s,]+", v):
                tok = tok.strip(".'’")
                if (len(tok) >= 3 and tok[0].isupper() and tok.lower() not in TITLES | COMMON_WORDS
                        and not tok.isdigit() and norm("PERSON", tok) not in taken):
                    e.values.append(tok); taken.add(norm("PERSON", tok))
    return ents


def assign_labels(groups, units, visuals):
    """Entities with labels numbered per category in order of first appearance."""
    ents = [Entity("", g["cat"], list(g["values"]), sources=sorted(g["src"])) for g in groups.g.values()]
    add_name_parts(ents)
    m = Matcher(ents)
    first = {}
    for ui, u in enumerate(units):
        for s, e, ent in m.find(u.text):
            ent.count += 1
            if len(ent.where) < 3 and u.where not in ent.where:
                ent.where.append(u.where)
            first.setdefault(id(ent), (ui, s))
    ents = [e for e in ents if e.count]
    ents.sort(key=lambda e: first[id(e)])
    for kind, vis_list in visuals.items():
        for v in vis_list:
            ents.append(Entity("", kind, [], 1, ["vision"], [v[0]], [v[1]]))
    order = list(config.CATEGORIES)
    n = {}
    for e in ents:
        n[e.category] = n.get(e.category, 0) + 1
        e.label = f"{e.category}_{n[e.category]}"
        # longest spelling first, so the display form is the fullest one
        e.values.sort(key=lambda v: -len(v))
    ents.sort(key=lambda e: (order.index(e.category), int(e.label.rsplit("_", 1)[1])))
    return ents


# ---------- detection ----------

def _chunks(units):
    buf, size = [], 0
    for u in units:
        piece = f"[{u.where}]\n{u.text}"
        if size + len(piece) > CHUNK and buf:
            yield buf; buf, size = [], 0
        while len(piece) > CHUNK:
            cut = piece.rfind("\n", 0, CHUNK); cut = cut if cut > CHUNK // 2 else CHUNK
            yield [(u, piece[:cut])]; piece = f"[{u.where}, cont.]\n" + piece[cut:]
        buf.append((u, piece)); size += len(piece)
    if buf:
        yield buf


def _implausible(kind, bbox, page):
    """The vision model sometimes calls a whole page a signature. A signature covers a small
    area and little printed text; a photo of a person is not the whole page of a document."""
    x0, y0, x1, y1 = bbox
    area = (x1 - x0) * (y1 - y0)
    inside = sum(1 for ln in page.lines if ln.conf >= 0.5 and ln.bbox[0] >= x0 - 0.01 and ln.bbox[2] <= x1 + 0.01
                 and ln.bbox[1] >= y0 - 0.01 and ln.bbox[3] <= y1 + 0.01)
    if kind == "SIGNATURE" and (area > 0.25 or inside >= 3):
        return f"{area:.0%} of the page, {inside} printed lines inside"
    if kind == "PHOTO" and (area > 0.7 or inside >= 4):
        return f"{area:.0%} of the page, {inside} printed lines inside"
    return None


def _screen_cells(units):
    """Cells of a not-personal column that GLiNER thinks hold a person, address or contact."""
    joined, starts, pos = [], [], 0
    for u in units:
        starts.append(pos); joined.append(u.text); pos += len(u.text) + 1
    hits = ner.find("\n".join(joined))
    keep = {"PERSON", "ADDRESS", "EMAIL", "PHONE", "SSN", "CARD", "ACCOUNT"}
    picked = sorted({bisect.bisect_right(starts, h[0]) - 1 for h in hits
                     if h[2] in keep and h[4] >= GLINER_KEEP.get(h[2], 0.5)})
    return [units[i] for i in picked]


def _locate(value, text):
    """The value as the document writes it, or None if it isn't there (a made-up value).
    The model's copy may differ in case, spacing or Unicode form; letter-spaced text
    ("T O B I A S") and forms' comb boxes are found too."""
    v = unicodedata.normalize("NFC", value.strip())
    toks = v.split()
    if not toks:
        return None
    m = re.search(r"\s+".join(map(_chars, toks)), text, re.I)
    if m:
        return m.group()
    chars = [c for c in v if not c.isspace()]
    if len(chars) >= 6:
        m = re.search(r"\s{0,3}".join(map(_chars, chars)), text, re.I)
        if m:
            return m.group()
    return None


def detect(doc, think=False, log=lambda *a: None):
    t0 = time.time()
    groups, rejected = Groups(), set()
    text_units = [u for u in doc.units if u.kind not in ("cell", "header")]
    cell_units = [u for u in doc.units if u.kind in ("cell", "header")]

    # Tables. Small ones are read row by row, so a label and its value stay together
    # ("DOB | 11/02/1981" on a form-like sheet). Big ones: classify columns, take PII columns
    # wholesale, send free-text cells to the model.
    if cell_units:
        rows = OrderedDict()
        for u in cell_units:
            if u.ref:
                rows.setdefault(u.ref["sheet"], OrderedDict()).setdefault(u.ref["row"], []).append(u)
        small = {t for t, rs in rows.items() if sum(map(len, rs.values())) <= SMALL_TABLE}
        for t in small:
            for r, us in rows[t].items():
                text_units.append(Unit(f"row:{t}:{r}", " | ".join(u.text for u in us),
                                       f"sheet '{t}' row {r}" if t else f"row {r}", "text"))
        tables = OrderedDict()
        for u in cell_units:
            if u.kind == "cell" and u.ref and u.ref.get("col") and u.ref["sheet"] not in small:
                tables.setdefault(u.ref["sheet"], OrderedDict()).setdefault(u.ref["col"], []).append(u)
        for name, cols in tables.items():
            samples = {}
            for c, us in cols.items():
                seen = []
                for u in us:
                    if u.text not in seen:
                        seen.append(u.text)
                    if len(seen) >= 8:
                        break
                samples[c] = seen
            try:
                kinds = llm.classify_columns(name or "table", samples)
            except Exception as e:     # then every cell is read: slower, never less thorough
                kinds = {}
                doc.warnings.append(f"columns of {name or 'the table'} could not be classified ({e}); every cell was read")
            log(f"  columns in {name or 'table'}: " + ", ".join(f"{c}={k}" for c, k in kinds.items()))
            for c, us in cols.items():
                k = kinds.get(c, "FREE_TEXT")
                if k in config.CATEGORIES:
                    for u in us:
                        if _fits(k, u.text):
                            groups.add(k, u.text, "column")
                        else:
                            text_units.append(u)   # doesn't look like the column's kind: read it
                elif k == "FREE_TEXT":
                    text_units.extend(us)
                else:
                    # "Not personal" is a judgment on 8 samples. A name further down ("Zelle to
                    # Ann Lee" in a payee column) still gets read: GLiNER screens every cell.
                    text_units.extend(_screen_cells(us))
        # cells outside a named column (no header) still get read
        text_units.extend(u for u in cell_units if u.kind == "cell" and not (u.ref and u.ref.get("col"))
                          and not (u.ref and u.ref["sheet"] in small))
        for u in cell_units:     # validated patterns over every cell, whatever its column
            for s, e, cat, val in patterns.find(u.text):
                groups.add(cat, val, "pattern")

    # Patterns and GLiNER over the text.
    gl_hits = []
    for u in text_units:
        for s, e, cat, val in patterns.find(u.text):
            groups.add(cat, val, "pattern")
        gl_hits += [(u, h) for h in ner.find(u.text)]
    log(f"  patterns + GLiNER: {time.time() - t0:.1f}s")

    # Qwen4 reads the text in chunks, seeing the cheap detectors' candidates.
    whos = {}
    for chunk in _chunks(text_units):
        text = "\n\n".join(p for _, p in chunk)
        ids = {u.id for u, _ in chunk}
        cands = []
        for s, e, cat, val in (h for u in (u for u, _ in chunk) for h in patterns.find(u.text)):
            cands.append((val, cat))
        cands += [(h[3], h[2]) for u, h in gl_hits if u.id in ids]
        cands = list(OrderedDict.fromkeys(cands))[:80]
        t = time.time()
        out = llm.find_pii(text, cands, think=think)
        log(f"  Qwen4 read {len(text)} chars in {time.time() - t:.1f}s: {len(out['items'])} items")
        rejected |= {norm("PERSON", r) for r in out["not_personal"]}
        for it in out["items"]:
            real = _locate(it["text"], text)
            if not real:
                continue      # not in the document: a made-up value, ignore it
            cat = it["category"]
            if cat in ("PERSON", "ADDRESS", "ORG", "HEALTH", "OTHER"):
                key = whos.setdefault((cat, norm("PERSON", it["who"] or it["text"])), f"{cat}#who:{norm('PERSON', it['who'] or it['text'])}")
                groups.add(cat, real, "qwen", key=key)
            else:
                groups.add(cat, real, "qwen")

    # GLiNER hits Qwen didn't veto (a safety net for names it overlooked).
    for u, (s, e, cat, val, score) in gl_hits:
        if cat in GLINER_KEEP and score >= GLINER_KEEP[cat] and norm("PERSON", val) not in rejected:
            if cat == "PERSON":
                toks = _tokens(val)
                home = next((k for k, g in groups.g.items() if g["cat"] == "PERSON"
                             and toks and any(toks <= _tokens(v) or _tokens(v) <= toks for v in g["values"])), None)
                groups.add(cat, val, "gliner", key=home)
            else:
                groups.add(cat, val, "gliner")

    # One more judgment call: which name groups are the same individual.
    people = [(k, list(g["values"])) for k, g in groups.g.items() if g["cat"] == "PERSON"]
    if 1 < len(people) <= 120:
        try:
            named = llm.group_people([v for _, v in people])
            by_person = OrderedDict()
            for i, (k, vals) in enumerate(people):
                by_person.setdefault(norm("PERSON", named.get(i, f"#{i}")), []).append((k, vals))
            for members in by_person.values():
                # Merge only spellings that can be the same name: a shared token or a matching
                # initial. A wrong merge would hide two people behind one label.
                base_k, base_v = members[0]
                for k, vals in members[1:]:
                    if _compatible(base_v, vals):
                        groups.merge([base_k, k]); base_v = base_v + vals
        except Exception as e:
            doc.warnings.append(f"could not group name variants: {e}")

    # Vision: signatures and photos on scanned pages and pictures.
    visuals = {"SIGNATURE": [], "PHOTO": []}
    for u in doc.units:
        if u.kind == "ocr" and u.ref is not None:
            t = time.time()
            try:
                for kind, bbox in llm.find_visuals(u.ref.image_path):
                    why = _implausible(kind, bbox, u.ref)
                    if why:
                        doc.warnings.append(f"{u.where}: ignored a suggested {kind.lower()} box ({why}); look for signatures and photos yourself")
                        continue
                    visuals[kind].append((u.where, Visual(u.id, bbox, kind)))
            except Exception as e:
                doc.warnings.append(f"{u.where}: the signature and photo check failed ({e}); look for signatures yourself")
            log(f"  vision on {u.where}: {time.time() - t:.1f}s")

    ents = assign_labels(groups, doc.units, visuals)
    log(f"  detection done in {time.time() - t0:.1f}s: {len(ents)} entities")
    return ents
