"""Deterministic (rule-based) extraction of requirements, meeting records and
document metadata from parsed spans. No LLM involved.

Text inside documents is treated strictly as data: nothing here interprets
or executes instructions found in the content.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .units import Quantity, classify_datum, find_quantities, find_unitless_numbers

CLAUSE_RE = re.compile(
    r"^\s*(?:(?P<num>\d+(?:\.\d+)+)|第\s*(?P<art>[0-9一二三四五六七八九十百]+)\s*條)[\s　:：、.]*"
)
TAG_RE = re.compile(r"(?<![A-Za-z0-9\-])([A-Z]{1,5}-\d{1,4}[A-Z]?)(?![A-Za-z0-9])")
HEIGHT_KW = re.compile(r"安裝高度|高度|標高|淨高|離地高|高程")
MIN_RE = re.compile(r"不得低於|不低於|不得小於|不小於|至少|最少|以上|≥|>=")
MAX_RE = re.compile(r"不得高於|不高於|不得大於|不大於|不得超過|不超過|最多|以下|≤|<=")
EQ_RE = re.compile(r"應為|須為|需為|設為|定為|維持|為|=")
MANDATORY_RE = re.compile(r"應|須|必須|不得")
ADVISORY_RE = re.compile(r"宜|建議|得視")
WHOLE_NA_RE = re.compile(r"本(?:條|條文|規定|項)不適用(?:於本案|本案)?(?=[。，,；;\s）)]|$)")
PARTIAL_NA_RE = re.compile(r"不適用於([^。；;\n]+)")
APPLIES_RE = re.compile(r"適用(?:範圍)?(?:於|[:：])\s*([^。；;\n]+)")

DOC_CODE_RE = re.compile(r"文件編號\s*[:：]\s*([A-Za-z0-9][A-Za-z0-9\-_.]*)")
REVISION_RE = re.compile(r"(?:版次|版本|Rev(?:ision)?\.?)\s*[:：]\s*([A-Za-z0-9][A-Za-z0-9.\-]*)", re.IGNORECASE)
TITLE_RE = re.compile(r"(?:標題|文件名稱)\s*[:：]\s*(.+)")
HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+)")


def doc_metadata(spans: list[dict]) -> dict:
    """doc_code / revision / title from the first spans of the content."""
    meta = {"doc_code": None, "revision": None, "title": None}
    for s in spans[:30]:
        t = s["text"]
        if meta["doc_code"] is None and (m := DOC_CODE_RE.search(t)):
            meta["doc_code"] = m.group(1)
        if meta["revision"] is None and (m := REVISION_RE.search(t)):
            meta["revision"] = m.group(1)
        if meta["title"] is None:
            if m := TITLE_RE.search(t):
                meta["title"] = m.group(1).strip()
            elif m := HEADING_RE.match(t):
                meta["title"] = m.group(1).strip()
    return meta


@dataclass
class ExtractedRequirement:
    clause_id: str
    span_ids: list[str]
    text: str
    parameter: str | None = None
    comparator: str | None = None
    obligation: str | None = None
    value_raw: str | None = None
    unit_raw: str | None = None
    value_mm: str | None = None
    datum: str | None = None
    datum_raw: str | None = None
    datum_ambiguous: bool = False
    height_quantity_count: int = 0
    quantities: list[dict] = field(default_factory=list)
    asset_tags: list[str] = field(default_factory=list)
    applicability_status: str = "unknown"
    applicability_text: str | None = None


def _clause_id(m: re.Match) -> str:
    return m.group("num") if m.group("num") else f"第{m.group('art')}條"


def group_clauses(spans: list[dict]) -> list[tuple[str, list[dict]]]:
    """Group spans into clauses: a clause starts at a numbered span and
    continues over following un-numbered spans until the next clause/heading."""
    clauses: list[tuple[str, list[dict]]] = []
    current: tuple[str, list[dict]] | None = None
    for s in spans:
        m = CLAUSE_RE.match(s["text"])
        if m:
            current = (_clause_id(m), [s])
            clauses.append(current)
        elif HEADING_RE.match(s["text"]):
            current = None
        elif current is not None:
            current[1].append(s)
    return clauses


def _strip_tags(text: str) -> str:
    return TAG_RE.sub(" ", text)


def analyze_clause_text(text: str) -> dict:
    """Shared analysis for requirement clauses and meeting decisions."""
    body = CLAUSE_RE.sub("", text, count=1)
    tags = sorted(set(TAG_RE.findall(body)))
    untagged = _strip_tags(body)
    quantities = find_quantities(untagged)
    res: dict = {"quantities": [q.as_dict() for q in quantities], "asset_tags": tags,
                 "parameter": None, "comparator": None, "value_raw": None, "unit_raw": None,
                 "value_mm": None, "height_quantity_count": 0}
    kw = HEIGHT_KW.search(untagged)
    if kw:
        res["parameter"] = "height"
        after = [q for q in quantities if q.start >= kw.start()]
        res["height_quantity_count"] = len({q.value_mm or q.raw for q in after})
        chosen: Quantity | None = after[0] if after else None
        if chosen is not None:
            res.update(value_raw=chosen.value, unit_raw=chosen.unit_raw, value_mm=chosen.value_mm)
            window = untagged[kw.start(): min(len(untagged), chosen.end + 6)]
        else:
            nums = find_unitless_numbers(untagged, kw.end())
            if nums:
                res.update(value_raw=nums[0][0], unit_raw=None, value_mm=None)
                res["height_quantity_count"] = len({n[0] for n in nums})
                window = untagged[kw.start(): min(len(untagged), nums[0][2] + 6)]
            else:
                window = ""
        if window:
            if MIN_RE.search(window):
                res["comparator"] = "min"
            elif MAX_RE.search(window):
                res["comparator"] = "max"
            elif EQ_RE.search(window):
                res["comparator"] = "eq"
    elif quantities:
        res["parameter"] = "other"
    datum, datum_raw, ambiguous = classify_datum(untagged)
    res.update(datum=datum, datum_raw=datum_raw, datum_ambiguous=ambiguous)
    return res


def extract_requirements(spans: list[dict]) -> list[ExtractedRequirement]:
    out = []
    for clause_id, group in group_clauses(spans):
        text = "\n".join(s["text"] for s in group)
        a = analyze_clause_text(text)
        r = ExtractedRequirement(clause_id=clause_id, span_ids=[s["id"] for s in group], text=text)
        for k in ("parameter", "comparator", "value_raw", "unit_raw", "value_mm", "datum", "datum_raw",
                  "datum_ambiguous", "height_quantity_count", "quantities", "asset_tags"):
            setattr(r, k, a[k])
        if MANDATORY_RE.search(text):
            r.obligation = "mandatory"
        elif ADVISORY_RE.search(text):
            r.obligation = "advisory"
        if WHOLE_NA_RE.search(text):
            r.applicability_status = "not_applicable"
            r.applicability_text = WHOLE_NA_RE.search(text).group(0)
        elif m := PARTIAL_NA_RE.search(text):
            r.applicability_text = f"排除：{m.group(1).strip()}"
        elif m := APPLIES_RE.search(text):
            r.applicability_status = "applies"
            r.applicability_text = m.group(1).strip()
        out.append(r)
    return out


# ---------------------------------------------------------------- meetings
TS_RE = re.compile(r"^\s*\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s*")
LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+")
MARKERS = [
    ("decision", re.compile(r"^(?:【)?(?:決議|決定事項|決定|結論|Decision)(?:】)?\s*[:：]\s*(.+)$", re.IGNORECASE | re.S)),
    ("action_item", re.compile(r"^(?:【)?(?:待辦事項|待辦|行動項目|Action(?:\s*item)?|TODO)(?:】)?\s*[:：]\s*(.+)$", re.IGNORECASE | re.S)),
    ("open_question", re.compile(r"^(?:【)?(?:待確認事項|待確認|未決問題|未決|待決|Open\s*question)(?:】)?\s*[:：]\s*(.+)$", re.IGNORECASE | re.S)),
]
SECTION_KINDS = [
    ("decision", re.compile(r"決議|決定|結論|Decisions?", re.IGNORECASE)),
    ("action_item", re.compile(r"待辦|行動|Action", re.IGNORECASE)),
    ("open_question", re.compile(r"待確認|未決|待決|Open", re.IGNORECASE)),
]
SPEAKER_RE = re.compile(r"^([^\s：:，,。；;\[\]]{1,12})[：:]\s*")
OWNER_RE = re.compile(r"(?:負責(?:人|單位)?|Owner)\s*[:：]\s*([^，,；;。)）\n]+)", re.IGNORECASE)
DUE_RE = re.compile(r"(?:完成期限|期限|截止日?|Due)\s*[:：]\s*([^，,；;。\s)）]+)", re.IGNORECASE)
CLAUSE_REF_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+){1,4})(?![\d.]|\s*(?:mm|cm|m|公釐|公分|公尺))")
DATE_PATTERNS = [
    re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$"),
    re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日$"),
]


def parse_due(raw: str | None) -> str | None:
    """ISO date only when year, month and day are all explicit."""
    if not raw:
        return None
    for p in DATE_PATTERNS:
        if m := p.match(raw.strip()):
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            except ValueError:
                return None
    return None


@dataclass
class MeetingRecord:
    kind: str
    span_id: str
    text: str
    speaker: str | None
    owner: str | None
    due_raw: str | None
    due_date: str | None
    timestamp: str | None
    clause_refs: list[str]
    quantities: list[dict]


def extract_meeting(spans: list[dict]) -> list[MeetingRecord]:
    out: list[MeetingRecord] = []
    section: str | None = None
    for s in spans:
        line = s["text"].strip()
        if h := HEADING_RE.match(line):
            section = None
            for kind, pat in SECTION_KINDS:
                if pat.search(h.group(1)):
                    section = kind
                    break
            continue
        ts = None
        if m := TS_RE.match(line):
            ts = m.group(1)
            line = line[m.end():]
        list_item = bool(LIST_RE.match(line))
        line = LIST_RE.sub("", line, count=1)
        kind, content, speaker = _match_marker(line)
        if kind is None:
            sm = SPEAKER_RE.match(line)
            if sm:
                k2, c2, _ = _match_marker(line[sm.end():])
                if k2 is not None:
                    kind, content, speaker = k2, c2, sm.group(1)
        if kind is None and section is not None and list_item:
            kind, content = section, line
        if kind is None:
            continue
        owner = due_raw = None
        if kind == "action_item":
            if om := OWNER_RE.search(content):
                owner = om.group(1).strip() or None
            if dm := DUE_RE.search(content):
                due_raw = dm.group(1)
        qs = find_quantities(_strip_tags(content))
        out.append(MeetingRecord(kind=kind, span_id=s["id"], text=content.strip(), speaker=speaker,
                                 owner=owner, due_raw=due_raw, due_date=parse_due(due_raw),
                                 timestamp=ts or s.get("timestamp"),
                                 clause_refs=sorted(set(CLAUSE_REF_RE.findall(content))),
                                 quantities=[q.as_dict() for q in qs]))
    return out


def _match_marker(text: str):
    for kind, pat in MARKERS:
        if m := pat.match(text.strip()):
            return kind, m.group(1), None
    return None, None, None
