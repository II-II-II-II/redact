"""Turn a Doc into labeled Entities.

Three detectors, one result:
  patterns  checksum/context-validated formats: always trusted
  GLiNER    fast NER: trusted for people and addresses unless Qwen says "not personal"
  Qwen4     reads the text in context: finds what the others can't (name variants,
            family members, identifying employers, health details) and vetoes false hits
Tables get one more step first: Qwen classifies each column from samples, so a
"full_name" column is redacted wholesale and only free-text columns are read cell by cell.
"""
import re, time
from collections import OrderedDict

from . import config, llm, ner, patterns
from .model import Entity, Visual

NUMERIC = {"SSN", "TAX_ID", "ACCOUNT", "CARD", "ROUTING", "PHONE", "ID_NUMBER", "MEDICAL_ID"}
CHUNK = 7000            # characters per model call (~2k tokens)
TITLES = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "dear", "mother", "father", "son", "daughter"}
GLINER_KEEP = {"PERSON": 0.5, "ADDRESS": 0.6, "EMAIL": 0.6, "PHONE": 0.7, "SSN": 0.7, "CARD": 0.7,
               "ACCOUNT": 0.8, "MEDICAL_ID": 0.8, "ID_NUMBER": 0.8}
# No DOB from GLiNER: it calls any date near a name a birth date (an ID's expiry date became
# [DOB_3]). Birth dates come from patterns with "birth/DOB" context, or from Qwen.


def norm(cat, value):
    if cat in NUMERIC and re.search(r"\d", value) and not re.search(r"[A-Za-z]{2,}", value):
        return re.sub(r"\D", "", value)
    return " ".join(t for t in re.split(r"[\s,.]+", value.lower()) if t)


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
        if len(value) < 2 or (cat == "PERSON" and (not re.search(r"[A-Z]", value) or norm(cat, value) in TITLES)):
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

def variant_regex(cat, v):
    if cat in NUMERIC and re.search(r"\d", v) and not re.search(r"[A-Za-z]{2,}", v):
        d = re.sub(r"\D", "", v)
        if len(d) >= 4:
            body = r"[\s.\-()/]{0,2}".join(d)
            pre = r"(?:\+?1[\s.\-]?)?\(?" if cat == "PHONE" else ""
            return f"(?<![0-9A-Za-z]){pre}{body}(?![0-9A-Za-z])"
    toks = [t for t in re.split(r"[\s,]+", v) if t]
    body = r"[\s,]+".join(map(re.escape, toks))
    edge_l = r"(?<![0-9A-Za-z])" if re.match(r"\w", toks[0]) else ""
    edge_r = r"(?![0-9A-Za-z])" if re.search(r"\w$", toks[-1]) else ""
    if cat == "PERSON" and len(toks) == 1:
        # one-word names are case-sensitive (so "Will" doesn't eat "will"), plus ALL CAPS
        alt = re.escape(toks[0].upper())
        return f"{edge_l}(?:{body}|{alt}){edge_r}"
    return f"{edge_l}(?i:{body}){edge_r}"


class Matcher:
    def __init__(self, entities):
        pairs = sorted(((v, e) for e in entities for v in e.values), key=lambda p: -len(p[0]))
        self.lookup = {}
        alts = []
        for v, e in pairs:
            self.lookup.setdefault(norm(e.category, v), e)
            self.lookup.setdefault(norm("PERSON", v), e)
            alts.append(variant_regex(e.category, v))
        self.rx = re.compile("|".join(f"(?:{a})" for a in alts)) if alts else None

    def find(self, text):
        """[(start, end, entity)], left to right, longest spelling first."""
        if not self.rx or not text:
            return []
        out = []
        for m in self.rx.finditer(text):
            s = m.group()
            e = None
            for cat_guess in ("SSN", "PERSON"):
                e = self.lookup.get(norm(cat_guess, s))
                if e:
                    break
            if e is None:
                e = self.lookup.get(re.sub(r"\D", "", s)) or self.lookup.get(norm("PERSON", s))
            if e is not None:
                out.append((m.start(), m.end(), e))
        return out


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
                if (len(tok) >= 3 and tok[0].isupper() and tok.lower() not in TITLES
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


def _in_text(value, text):
    squash = lambda s: re.sub(r"\s+", " ", s).lower()
    return squash(value) in squash(text)


def detect(doc, think=False, log=lambda *a: None):
    t0 = time.time()
    groups, rejected = Groups(), set()
    text_units = [u for u in doc.units if u.kind not in ("cell", "header")]
    cell_units = [u for u in doc.units if u.kind in ("cell", "header")]

    # Tables: classify columns, take PII columns wholesale, send free-text cells to the model.
    if cell_units:
        tables = OrderedDict()
        for u in cell_units:
            if u.kind == "cell" and u.ref and u.ref.get("col"):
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
            kinds = llm.classify_columns(name or "table", samples)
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
        # cells outside a named column (no header) still get read
        text_units.extend(u for u in cell_units if u.kind == "cell" and not (u.ref and u.ref.get("col")))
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
            if not _in_text(it["text"], text):
                continue      # not in the document: a made-up value, ignore it
            cat = it["category"]
            if cat in ("PERSON", "ADDRESS", "ORG", "HEALTH", "OTHER"):
                key = whos.setdefault((cat, norm("PERSON", it["who"] or it["text"])), f"{cat}#who:{norm('PERSON', it['who'] or it['text'])}")
                groups.add(cat, it["text"], "qwen", key=key)
            else:
                groups.add(cat, it["text"], "qwen")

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
            for kind, bbox in llm.find_visuals(u.ref.image_path):
                visuals[kind].append((u.where, Visual(u.id, bbox, kind)))
            log(f"  vision on {u.where}: {time.time() - t:.1f}s")

    ents = assign_labels(groups, doc.units, visuals)
    log(f"  detection done in {time.time() - t0:.1f}s: {len(ents)} entities")
    return ents
