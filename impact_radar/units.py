"""Quantities, length units and height datums.

Only explicit mm / cm / m (and their Chinese names) are converted. A number
without a unit is kept as raw text and never normalized. Height datums
(FFL / absolute elevation / relative offset) are classified separately and are
never converted into each other.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

UNIT_ALIASES = {
    "mm": "mm", "公釐": "mm", "毫米": "mm",
    "cm": "cm", "公分": "cm", "釐米": "cm", "厘米": "cm",
    "m": "m", "公尺": "m", "米": "m",
}
TO_MM = {"mm": Decimal(1), "cm": Decimal(10), "m": Decimal(1000)}

_UNIT_ALT = "mm|cm|公釐|毫米|公分|釐米|厘米|公尺|m|米"
# number (optionally signed, e.g. EL+12500) followed by an explicit unit
QTY_RE = re.compile(
    r"(?<![\w.])([+\-]?\d+(?:\.\d+)?)\s*(" + _UNIT_ALT + r")(?![A-Za-z])",
    re.IGNORECASE,
)
NUM_RE = re.compile(r"(?<![\w.])([+\-]?\d+(?:\.\d+)?)(?![\w.])")

DATUM_LABELS = {"FFL": "完成面（FFL）", "ABS": "絕對標高", "REL": "相對偏移"}

_DATUM_PATTERNS = [
    ("FFL", re.compile(r"(?<![A-Za-z])F?FL(?![A-Za-z])|完成面|樓板面", re.IGNORECASE)),
    ("ABS", re.compile(r"(?<![A-Za-z])(EL|ABS)(?![A-Za-z])|絕對標高|海拔", re.IGNORECASE)),
    ("REL", re.compile(r"(?<![A-Za-z])(REL|OFFSET)(?![A-Za-z])|相對|偏移", re.IGNORECASE)),
]


def normalize_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    u = unit.strip()
    if not u:
        return None
    return UNIT_ALIASES.get(u.lower()) or UNIT_ALIASES.get(u)


def fmt_decimal(d: Decimal) -> str:
    s = format(d.normalize(), "f")
    return s


def to_mm(value: str | None, unit: str | None) -> str | None:
    """Return normalized mm as a decimal string, or None if not derivable."""
    if value is None:
        return None
    nu = normalize_unit(unit)
    if nu is None:
        return None
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return fmt_decimal(d * TO_MM[nu])


def same_mm(a: str | None, b: str | None) -> bool | None:
    if a is None or b is None:
        return None
    return Decimal(a) == Decimal(b)


@dataclass
class Quantity:
    raw: str
    value: str
    unit_raw: str | None
    unit: str | None
    value_mm: str | None
    start: int
    end: int

    def as_dict(self) -> dict:
        return asdict(self)


def find_quantities(text: str) -> list[Quantity]:
    out = []
    for m in QTY_RE.finditer(text):
        unit = normalize_unit(m.group(2))
        out.append(Quantity(m.group(0), m.group(1), m.group(2), unit,
                            to_mm(m.group(1), m.group(2)), m.start(), m.end()))
    return out


def find_unitless_numbers(text: str, after: int = 0) -> list[tuple[str, int, int]]:
    """Numbers after position `after` that are not part of a unit quantity."""
    covered = [(q.start, q.end) for q in find_quantities(text)]
    out = []
    for m in NUM_RE.finditer(text, after):
        if any(s <= m.start() < e for s, e in covered):
            continue
        out.append((m.group(1), m.start(), m.end()))
    return out


def classify_datum(text: str | None) -> tuple[str | None, str | None, bool]:
    """Return (datum, raw_match, ambiguous). ambiguous=True when >1 datum kind found."""
    if not text:
        return None, None, False
    found: list[tuple[str, str]] = []
    for code, pat in _DATUM_PATTERNS:
        m = pat.search(text)
        if m:
            found.append((code, m.group(0)))
    if not found:
        return None, None, False
    if len({c for c, _ in found}) > 1:
        return None, "、".join(r for _, r in found), True
    return found[0][0], found[0][1], False


def parse_cell_length(value: str | None, unit_hint: str | None) -> dict:
    """Parse a table cell such as '3300', '3.3 m', '330cm'.

    unit_hint is the unit coming from a unit column or an explicit user
    declaration. Returns raw value, unit used, source and normalized mm, plus a
    `problem` string when the value cannot be normalized.
    """
    raw = (value or "").strip()
    res = {"raw": raw or None, "unit_raw": None, "unit_source": None, "mm": None, "problem": None}
    if not raw:
        res["problem"] = "missing_value"
        return res
    qs = find_quantities(raw)
    if len(qs) == 1 and qs[0].start == 0 and qs[0].end == len(raw):
        inline = qs[0]
        hint = normalize_unit(unit_hint) if unit_hint else None
        if hint and hint != inline.unit:
            res.update(unit_raw=f"{inline.unit_raw} / {unit_hint}", problem="unit_conflict")
            return res
        res.update(unit_raw=inline.unit_raw, unit_source="inline", mm=inline.value_mm)
        return res
    try:
        Decimal(raw)
    except InvalidOperation:
        res["problem"] = "not_a_number"
        return res
    if unit_hint is None or not str(unit_hint).strip():
        res["problem"] = "missing_unit"
        return res
    if normalize_unit(unit_hint) is None:
        res.update(unit_raw=unit_hint, problem="unknown_unit")
        return res
    res.update(unit_raw=unit_hint, unit_source="hint", mm=to_mm(raw, unit_hint))
    return res
