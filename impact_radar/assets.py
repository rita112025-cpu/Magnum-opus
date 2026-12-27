"""BIM equipment table (CSV/XLSX export) import with explicit column mapping.

Mapping JSON (column names are the table's header strings):
{
  "asset_tag": "設備編號",            # required
  "location": "位置", "category": "設備種類", "size": "尺寸", "height": "安裝高度",
  "height_unit":  {"column": "高度單位"}  or {"declared": "mm"},
  "height_datum": {"column": "高度基準"}  or {"declared": "FFL"}
}
"declared" values are explicit user declarations and are recorded as such.
No unit or datum is ever assumed by default.
"""
from __future__ import annotations

from collections import Counter

from .app import InputError
from .db import dumps
from .ids import make_id
from .parsers import parse_file
from .units import DATUM_LABELS, classify_datum, normalize_unit, parse_cell_length

FIELDS = ("asset_tag", "location", "category", "size", "height", "height_unit", "height_datum")
REQUIRED = ("asset_tag",)


class MappingError(InputError):
    pass


def _spec(v) -> dict | None:
    if v is None or v == "":
        return None
    if isinstance(v, str):
        return {"column": v}
    if isinstance(v, dict) and (("column" in v) ^ ("declared" in v)):
        return v
    raise MappingError(f"欄位對應格式錯誤：{v!r}")


def validate_mapping(mapping: dict, header: list[str]) -> dict:
    unknown = set(mapping) - set(FIELDS)
    if unknown:
        raise MappingError(f"未知的對應欄位：{', '.join(sorted(unknown))}")
    norm = {f: _spec(mapping.get(f)) for f in FIELDS}
    for f in REQUIRED:
        if not norm[f] or "column" not in norm[f]:
            raise MappingError("必須指定「設備編號」對應欄位")
    missing = [s["column"] for s in norm.values() if s and "column" in s and s["column"] not in header]
    if missing:
        raise MappingError(f"設備表找不到欄位：{', '.join(missing)}")
    if norm["height_unit"] and "declared" in norm["height_unit"]:
        if normalize_unit(norm["height_unit"]["declared"]) is None:
            raise MappingError("宣告的高度單位只接受 mm／cm／m")
    if norm["height_datum"] and "declared" in norm["height_datum"]:
        if norm["height_datum"]["declared"] not in DATUM_LABELS:
            raise MappingError("宣告的高度基準只接受 FFL／ABS／REL")
    return norm


def apply_mapping(app, project_id: str, version_id: str, mapping: dict) -> dict:
    from .app import add_issue

    ver = app.db.one("SELECT * FROM document_version WHERE id=?", (version_id,))
    if ver is None or ver["kind"] != "asset_table":
        raise MappingError("指定的版本不是設備表")
    result = parse_file(ver["blob_path"])
    if result.status != "parsed":
        raise MappingError(f"設備表無法解析：{result.error or result.status}")
    header = result.meta.get("header") or []
    norm = validate_mapping(mapping, header)
    spans = {r["csv_row"]: r["id"] for r in app.db.query(
        "SELECT id, csv_row FROM source_span WHERE version_id=?", (version_id,))}

    def cell(rec, field):
        s = norm[field]
        if not s:
            return None, None
        if "declared" in s:
            return s["declared"], "user_declared"
        v = rec["cells"].get(s["column"])
        v = v.strip() if isinstance(v, str) else v
        return (v or None), "column"

    rows = []
    for rec in result.meta["records"]:
        tag, _ = cell(rec, "asset_tag")
        unit, unit_src = cell(rec, "height_unit")
        height_raw, _ = cell(rec, "height")
        datum_raw, datum_src = cell(rec, "height_datum")
        h = parse_cell_length(height_raw, unit) if norm["height"] else None
        datum = None
        if datum_raw:
            d, _, amb = classify_datum(datum_raw)
            datum = None if amb else d
            if datum_src == "user_declared":
                datum = datum_raw
        rows.append({"rec": rec, "tag": tag, "h": h, "unit_src": unit_src, "datum": datum,
                     "datum_raw": datum_raw, "datum_src": datum_src if datum_raw else None})

    counts = Counter(r["tag"] for r in rows if r["tag"])
    stats = {"rows": len(rows), "missing_tag": 0, "duplicate_tags": sorted(t for t, n in counts.items() if n > 1)}
    with app.db.connect() as c:
        c.execute("DELETE FROM asset WHERE version_id=?", (version_id,))
        c.execute("DELETE FROM evidence_link WHERE stage='ingest' AND entity_id IN "
                  "(SELECT id FROM issue WHERE stage='ingest' AND subject_id=? AND kind LIKE 'asset_%')", (version_id,))
        c.execute("DELETE FROM issue WHERE stage='ingest' AND subject_id=? AND kind IN "
                  "('mapping_required','asset_missing_tag','asset_duplicate_tag','asset_height_problem','asset_missing_datum')",
                  (version_id,))
        c.execute("INSERT OR REPLACE INTO asset_mapping(version_id, project_id, mapping_json) VALUES (?,?,?)",
                  (version_id, project_id, dumps(norm)))
        for r in rows:
            rec, h = r["rec"], r["h"]
            row_no = rec["csv_row"]
            span_id = spans.get(row_no)
            aid = make_id("ast", version_id, row_no)
            unit_src = None
            if h and h["unit_source"] == "inline":
                unit_src = "inline"
            elif h and h["unit_source"] == "hint":
                unit_src = r["unit_src"]
            where = rec.get("label") or f"設備表第 {row_no} 列"
            c.execute(
                """INSERT INTO asset(id, project_id, version_id, span_id, row_no, source_label, asset_tag, location,
                   category, size_raw, height_raw, height_unit_raw, height_unit_source, height_mm, height_datum,
                   height_datum_raw, height_datum_source, extra_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (aid, project_id, version_id, span_id, row_no, where, r["tag"], cell(rec, "location")[0],
                 cell(rec, "category")[0], cell(rec, "size")[0], h["raw"] if h else None,
                 h["unit_raw"] if h else None, unit_src, h["mm"] if h else None, r["datum"], r["datum_raw"],
                 r["datum_src"], dumps(rec["cells"])))
            if not r["tag"]:
                stats["missing_tag"] += 1
                add_issue(c, project_id, "ingest", "asset_missing_tag", "data_quality", "version", version_id,
                          f"{where}缺少設備編號，無法建立明確對應", {"row": row_no}, span_id=span_id,
                          discriminator=str(row_no))
            if h and h["problem"] and h["problem"] != "missing_value":
                label = {"missing_unit": "高度缺少單位", "unknown_unit": "高度單位無法辨識",
                         "unit_conflict": "高度欄內單位與單位欄不一致", "not_a_number": "高度不是數值"}[h["problem"]]
                add_issue(c, project_id, "ingest", "asset_height_problem", "missing_evidence", "version", version_id,
                          f"{where}（{r['tag'] or '無編號'}）{label}：{h['raw']}", {"row": row_no, "problem": h["problem"]},
                          span_id=span_id, discriminator=str(row_no))
            if h and h["raw"] and not r["datum"]:
                add_issue(c, project_id, "ingest", "asset_missing_datum", "missing_evidence", "version", version_id,
                          f"{where}（{r['tag'] or '無編號'}）未提供可辨識的高度基準", {"row": row_no},
                          span_id=span_id, discriminator=str(row_no))
        for tag in stats["duplicate_tags"]:
            add_issue(c, project_id, "ingest", "asset_duplicate_tag", "data_quality", "version", version_id,
                      f"設備編號 {tag} 在設備表出現 {counts[tag]} 筆", {"tag": tag}, discriminator=tag)
        c.execute("UPDATE project SET active_asset_version_id=? WHERE id=?", (version_id, project_id))
    return stats
