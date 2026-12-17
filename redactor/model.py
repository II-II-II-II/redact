"""The shapes every stage shares.

A document becomes a list of Units: pieces of text with a location (a PDF page, an OCR'd
image, a Word paragraph, a spreadsheet cell). Detection reads Units and produces Entities.
Each writer then replaces every occurrence of every Entity value in its own format. Matching
by value, not by detected position, is what makes labels consistent: the fifth mention of a
name is replaced even if no detector flagged that particular mention.
"""
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Unit:
    id: str
    text: str
    where: str                 # human-readable: "page 2", "row 14, column notes"
    kind: str = "text"         # text | ocr | cell | header | meta
    ref: Any = None            # format-specific handle; never serialized


@dataclass
class Visual:
    """A region with no text to match: a signature or photo, found by the vision model."""
    unit_id: str               # page or image unit it sits on
    bbox: tuple                # normalized (x0, y0, x1, y1), origin top-left, 0..1
    kind: str                  # SIGNATURE | PHOTO


@dataclass
class Doc:
    path: str
    fmt: str                   # pdf | image | docx | xlsx | csv
    units: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    info: dict = field(default_factory=dict)


@dataclass
class Entity:
    label: str                 # PERSON_1
    category: str              # PERSON
    values: list               # every spelling to replace; values[0] is the display form
    count: int = 0             # occurrences in the document
    sources: list = field(default_factory=list)   # pattern | gliner | qwen | vision | column
    where: list = field(default_factory=list)     # up to 3 locations
    visuals: list = field(default_factory=list)   # Visual regions (SIGNATURE / PHOTO)

    def to_json(self):
        return {"label": self.label, "category": self.category, "values": self.values,
                "count": self.count, "sources": self.sources, "where": self.where,
                "visuals": [{"unit_id": v.unit_id, "bbox": list(v.bbox), "kind": v.kind} for v in self.visuals]}

    @staticmethod
    def from_json(d):
        return Entity(d["label"], d["category"], d["values"], d.get("count", 0), d.get("sources", []),
                      d.get("where", []), [Visual(v["unit_id"], tuple(v["bbox"]), v["kind"]) for v in d.get("visuals", [])])
