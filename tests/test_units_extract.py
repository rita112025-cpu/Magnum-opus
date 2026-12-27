"""Unit tests: units, datums, clause & meeting extraction (synthetic strings)."""
from impact_radar.extract import analyze_clause_text, extract_meeting, extract_requirements, parse_due
from impact_radar.units import classify_datum, find_quantities, parse_cell_length, same_mm, to_mm


def test_to_mm_explicit_units_only():
    assert to_mm("3300", "mm") == "3300"
    assert to_mm("330", "公分") == "3300"
    assert to_mm("3.3", "公尺") == "3300"
    assert to_mm("0.05", "m") == "50"
    assert to_mm("3300", None) is None
    assert to_mm("3300", "in") is None
    assert same_mm("3300", "3300.0") is True


def test_find_quantities_does_not_confuse_m_and_mm():
    qs = find_quantities("高度 3.3m，寬 600mm，管徑 DN100")
    assert [(q.value, q.unit, q.value_mm) for q in qs] == [("3.3", "m", "3300"), ("600", "mm", "600")]


def test_parse_cell_length():
    assert parse_cell_length("3300", "mm")["mm"] == "3300"
    assert parse_cell_length("3.3 m", None)["mm"] == "3300"
    assert parse_cell_length("3300", None)["problem"] == "missing_unit"
    assert parse_cell_length("3.3 m", "mm")["problem"] == "unit_conflict"
    assert parse_cell_length("約三米", "mm")["problem"] == "not_a_number"
    assert parse_cell_length("", "mm")["problem"] == "missing_value"


def test_datum_classification_never_merges():
    assert classify_datum("距完成面（FFL）")[0] == "FFL"
    assert classify_datum("EL+12500 mm")[0] == "ABS"
    assert classify_datum("相對偏移 +200")[0] == "REL"
    d, raw, amb = classify_datum("FFL 或 EL 皆可")
    assert d is None and amb
    assert classify_datum("安裝高度 2800 mm")[0] is None


def test_asset_tags_not_read_as_datum():
    # "EL-801" is an equipment tag, not an absolute-elevation marker.
    a = analyze_clause_text("3.7.1 緊急照明 EL-801 安裝高度應為 2400 mm")
    assert a["asset_tags"] == ["EL-801"] and a["datum"] is None


def test_comparators():
    assert analyze_clause_text("1.1 高度不得低於 2500 mm（FFL）")["comparator"] == "min"
    assert analyze_clause_text("1.1 高度 2500 mm 以上（FFL）")["comparator"] == "min"
    assert analyze_clause_text("1.1 高度不得高於 1500 mm（FFL）")["comparator"] == "max"
    assert analyze_clause_text("1.1 高度應為 1500 mm（FFL）")["comparator"] == "eq"


def test_range_counts_multiple_heights():
    a = analyze_clause_text("1.1 安裝高度不得低於 2400 mm 且不得高於 3000 mm（FFL）")
    assert a["height_quantity_count"] == 2


def _spans(text):
    from impact_radar.parsers.text import split_lines_to_spans
    return [{"id": f"s{i}", **s.as_dict()} for i, s in enumerate(split_lines_to_spans(text))]


def test_clause_grouping_and_applicability():
    spans = _spans("## 3 章\n3.1 本條不適用於本案。設備高度應為 100 mm（FFL）。\n"
                   "3.2 設備高度應為 200 mm（FFL）。\n\n續行說明：適用範圍：三樓辦公區\n"
                   "3.3 本條不適用於機房。高度應為 300 mm（FFL）。\n第 5 條 高度應為 400 mm（FFL）。")
    reqs = {r.clause_id: r for r in extract_requirements(spans)}
    assert set(reqs) == {"3.1", "3.2", "3.3", "第5條"}
    assert reqs["3.1"].applicability_status == "not_applicable"
    assert reqs["3.2"].applicability_status == "applies" and "三樓辦公區" in reqs["3.2"].applicability_text
    assert len(reqs["3.2"].span_ids) == 2
    # partial exclusion is NOT whole-clause not-applicable
    assert reqs["3.3"].applicability_status == "unknown" and reqs["3.3"].applicability_text.startswith("排除")


def test_meeting_rules():
    spans = _spans("[00:01] 甲：建議高度改為 3600 mm。\n[00:02] 乙：是否需要再確認？\n"
                   "[00:03] 主持人：決議：3.2.1 高度 3600 mm（FFL）。\n[00:04] 待辦：更新圖面，負責人：王，期限：10/30\n"
                   "[00:05] 待辦：通知廠商\n[00:06] 待確認：範圍界定\n")
    recs = extract_meeting(spans)
    kinds = [r.kind for r in recs]
    assert kinds == ["decision", "action_item", "action_item", "open_question"]
    dec = recs[0]
    assert dec.speaker == "主持人" and dec.owner is None and dec.clause_refs == ["3.2.1"] and dec.timestamp == "00:03"
    assert recs[1].owner == "王" and recs[1].due_raw == "10/30" and recs[1].due_date is None
    assert recs[2].owner is None and recs[2].due_date is None


def test_meeting_markdown_sections():
    spans = _spans("# 會議\n## 討論\n- 建議改為 2500 mm\n## 決議事項\n- 3.2.1 依新版辦理\n## 待辦事項\n- 更新設備表（負責人：BIM 建模單位）\n")
    recs = extract_meeting(spans)
    assert [(r.kind, r.text) for r in recs] == [("decision", "3.2.1 依新版辦理"), ("action_item", "更新設備表（負責人：BIM 建模單位）")]
    assert recs[1].owner == "BIM 建模單位"  # kept exactly as written


def test_parse_due():
    assert parse_due("2026-11-30") == "2026-11-30"
    assert parse_due("2026年1月5日") == "2026-01-05"
    assert parse_due("10/30") is None
    assert parse_due("2026-02-30") is None
