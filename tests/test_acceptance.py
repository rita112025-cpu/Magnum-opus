"""Acceptance criteria 1–12 (see docs/acceptance-report.md). Synthetic data only."""
from __future__ import annotations

import csv
import io
import json

import pytest
from pathlib import Path

from impact_radar.ids import sha256_file
from impact_radar.parsers.text import decode_bytes
from impact_radar.report import build_report
from impact_radar.units import to_mm

from .conftest import FIXTURES, impacts_for, run_pipeline, sample_inputs


# 1. 3300 mm → 3600 mm, explicit-ID equipment found
def test_01_height_change_finds_explicit_asset(report):
    ch = next(c for c in report["changes"] if c["clause_id"] == "3.2.1")
    assert ch["change_type"] == "modified" and "value" in ch["aspects"]
    assert "3300 mm" in ch["summary"] and "3600 mm" in ch["summary"]
    imp = impacts_for(report, "3.2.1", "SP-101")
    assert len(imp) == 1
    i = imp[0]
    assert i["link_type"] == "A_explicit_id"
    assert "SP-101" in i["link_basis"]
    assert i["evaluation"] == "does_not_meet"
    assert i["old_evaluation"] == "undeterminable"  # old clause numerically met but was never human-confirmed
    assert i["old_source"]["revision"] == "A" and i["new_source"]["revision"] == "B"


# 2. 330 cm equals 3300 mm
def test_02_unit_equivalence(report):
    assert to_mm("330", "cm") == to_mm("3300", "mm") == to_mm("3.3", "m") == "3300"
    ch = next(c for c in report["changes"] if c["clause_id"] == "3.2.2")
    assert ch["change_type"] == "equivalent" and ch["aspects"] == ["unit_format"]
    assert not impacts_for(report, "3.2.2"), "等值改寫不應產生影響候選"
    sp101 = impacts_for(report, "3.2.1", "SP-101")[0]
    sp102 = impacts_for(report, "3.2.1", "SP-102")[0]  # SP-102 height recorded as 330 cm
    assert sp102["asset"]["height_raw"] == "330" and sp102["asset"]["height_unit_raw"] == "cm"
    assert sp102["asset"]["height_mm"] == sp101["asset"]["height_mm"] == "3300"
    assert sp102["evaluation"] == sp101["evaluation"]


# 3. missing unit / missing datum → refuse to judge
def test_03_missing_unit_or_datum_refuses(report):
    sd = impacts_for(report, "3.2.4", "SD-401")[0]
    assert sd["evaluation"] == "undeterminable"
    assert "條文高度單位" in sd["missing"] and "設備高度單位" in sd["missing"]
    lt = impacts_for(report, "3.2.3", "LT-301")[0]
    assert lt["evaluation"] == "undeterminable"
    assert "條文高度基準" in lt["missing"] and "設備高度基準" in lt["missing"]
    pp = impacts_for(report, "3.3.1", "PP-601")[0]  # ABS clause vs FFL asset: never mixed
    assert pp["evaluation"] == "undeterminable"
    assert any("不互相換算" in r for r in pp["reasons"])
    kinds = {s["kind"] for s in report["issues"]}
    assert {"missing_unit", "missing_datum", "asset_height_problem", "asset_missing_datum"} <= kinds
    assert all(i["evaluation"] != "meets" for i in report["impacts"]), "未經人工確認的條文不可判定符合"


# 4. not-applicable clause never produces non-compliance
def test_04_not_applicable_clause(app, demo, report):
    ahu = impacts_for(report, "3.2.5", "AHU-501")[0]
    assert ahu["evaluation"] == "not_applicable"
    # A human "not applicable" decision on another clause has the same effect.
    from impact_radar.analysis import recompute
    from impact_radar.review import add_review
    sp = impacts_for(report, "3.2.1", "SP-101")[0]
    req_id = app.db.one("SELECT requirement_id FROM impact WHERE id=?", (sp["impact_id"],))[0]
    with app.db.connect() as c:
        add_review(c, demo, "requirement", req_id, "not_applicable", note="合成測試：人工確認不適用")
    recompute(app, demo)
    after = impacts_for(build_report(app, demo), "3.2.1", "SP-101")[0]
    assert after["evaluation"] == "not_applicable"


# 5. conflicting sources: keep both, do not choose
def test_05_conflict_keeps_both_sources(app, demo, report):
    iss = [s for s in report["issues"] if s["kind"] == "conflict_meeting_vs_document"]
    assert len(iss) == 1
    roles = {e["role"]: e["source"] for e in iss[0]["evidence"]}
    assert "1500 mm" in roles["conflict_source_1"]["text"]          # document clause 3.4.1 rev B
    assert "1200 mm" in roles["conflict_source_2"]["text"]          # meeting decision
    assert roles["conflict_source_2"]["file"] == "meeting_transcript.txt"
    req = next(r for r in report["requirements"] if r["clause_id"] == "3.4.1")
    assert req["effective_status"] == "conflicting"
    assert req["value_mm"] == "1500"                                 # document value unchanged
    fh = impacts_for(report, "3.4.1", "FH-701")[0]
    assert fh["evaluation"] == "undeterminable" and any("衝突" in r for r in fh["reasons"])


def test_05b_duplicate_clause_in_one_version_is_conflict(app, runner, tmp_path):
    doc = tmp_path / "dup.md"
    doc.write_text("文件編號：SYN-DUP\n版次：1\n\n5.1.1 設備 XX-1 安裝高度距完成面（FFL）應為 2000 mm。\n\n"
                   "5.1.1 設備 XX-1 安裝高度距完成面（FFL）應為 2100 mm。\n", encoding="utf-8")
    pid, _, status = run_pipeline(app, runner, "dup", [{"path": str(doc), "kind": "requirement"}])
    rep = build_report(app, pid)
    iss = [s for s in rep["issues"] if s["kind"] == "conflict_duplicate_clause"]
    assert len(iss) == 1 and len(iss[0]["evidence"]) == 2
    assert {r["effective_status"] for r in rep["requirements"]} == {"conflicting"}


# 6. meeting without deadline → no invented deadline / owner
def test_06_meeting_no_invented_deadline(report):
    recs = report["meeting_records"]
    dup = next(d for d in recs if "SP-103" in d["text"])
    assert dup["kind"] == "action_item" and dup["owner"] is None and dup["due_date"] is None and dup["due_raw"] is None
    full = next(d for d in recs if "圖說" in d["text"])
    assert full["owner"] == "設計單位" and full["due_date"] == "2026-11-30"
    assert all(d["kind"] != "decision" or "建議" not in d["text"] for d in recs)
    assert not any("建議灑水頭" in d["text"] for d in recs), "建議不得改寫為決議"
    assert not any("是否要再確認" in d["text"] for d in recs), "提問不得改寫為決議"
    speakers = {d["speaker"] for d in recs if d["kind"] == "decision"}
    assert speakers == {"主持人"} and all(d["owner"] is None for d in recs if d["kind"] == "decision")


# 7. re-import is idempotent
def test_07_reimport_idempotent(app, runner, demo):
    def counts():
        return {t: app.db.one(f"SELECT COUNT(*) FROM {t}")[0] for t in
                ("document_version", "source_span", "requirement", "asset", "decision", "issue", "impact",
                 "clause_change", "evidence_link")}
    before = counts()
    _, _, status = run_pipeline(app, runner)
    assert status == "succeeded"
    assert counts() == before
    outcomes = [json.loads(r["outcome"])["outcome"] for r in app.db.query(
        "SELECT outcome FROM job_step WHERE step='ingest' AND job_id=(SELECT id FROM job ORDER BY created_at DESC, rowid DESC LIMIT 1)")]
    assert outcomes == ["duplicate"] * 4


# 8. same filename, different content → separate versions
def test_08_same_name_different_content(app, runner, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "spec.md").write_text("文件編號：SYN-S\n版次：1\n\n1.1 高度距完成面（FFL）應為 100 mm。\n", encoding="utf-8")
    (b / "spec.md").write_text("文件編號：SYN-S\n版次：2\n\n1.1 高度距完成面（FFL）應為 200 mm。\n", encoding="utf-8")
    pid, _, _ = run_pipeline(app, runner, "same-name", [{"path": str(a / "spec.md"), "kind": "requirement"},
                                                        {"path": str(b / "spec.md"), "kind": "requirement"}])
    vs = app.db.query("SELECT * FROM document_version WHERE project_id=?", (pid,))
    assert len(vs) == 2 and {v["original_name"] for v in vs} == {"spec.md"}
    assert len({v["sha256"] for v in vs}) == 2
    rep = build_report(app, pid)
    assert rep["pairs"][0]["status"] == "confirmed" and rep["pairs"][0]["method"] == "doc_code_revision"
    assert rep["changes"][0]["change_type"] == "modified"


# 9. parse failure vs missing data are distinct
def test_09_failure_vs_missing_distinct(app, runner, tmp_path):
    bad = tmp_path / "broken.docx"  # built-in parser, so this runs without optional packages
    bad.write_bytes(b"PK\x03\x04 truncated synthetic docx")
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    dwg = tmp_path / "model.dwg"
    dwg.write_bytes(b"AC1032 synthetic")
    nounit = tmp_path / "nounit.md"
    nounit.write_text("文件編號：SYN-N\n版次：1\n\n2.1 設備 ZZ-1 安裝高度距完成面（FFL）應為 2500。\n", encoding="utf-8")
    pid, jid, status = run_pipeline(app, runner, "fail-vs-missing", [
        {"path": str(bad), "kind": "requirement"}, {"path": str(empty), "kind": "requirement"},
        {"path": str(dwg), "kind": "requirement"}, {"path": str(nounit), "kind": "requirement"}])
    assert status == "partial"  # one file failed, others continued
    st = {v["original_name"]: v["parse_status"] for v in app.db.query(
        "SELECT original_name, parse_status FROM document_version WHERE project_id=?", (pid,))}
    assert st == {"broken.docx": "failed", "empty.txt": "empty", "model.dwg": "unsupported", "nounit.md": "parsed"}
    kinds = {r["kind"] for r in app.db.query("SELECT kind FROM issue WHERE project_id=?", (pid,))}
    assert {"parse_failed", "empty_document", "parse_unsupported", "missing_unit"} <= kinds
    steps = {r["item"]: r["status"] for r in app.db.query("SELECT item, status FROM job_step WHERE job_id=? AND step='ingest'", (jid,))}
    assert steps == {"0": "failed", "1": "done", "2": "done", "3": "done"}


# 10. citations resolve back to the actual source
def test_10_citations_locate_source(app, demo, report):
    checked = 0
    links = app.db.query("SELECT DISTINCT span_id FROM evidence_link WHERE project_id=?", (demo,))
    assert links
    for ln in links:
        span = app.db.one("SELECT s.*, v.blob_path, v.original_path, v.sha256 FROM source_span s "
                          "JOIN document_version v ON v.id=s.version_id WHERE s.id=?", (ln["span_id"],))
        blob = Path(span["blob_path"])
        assert sha256_file(blob) == span["sha256"] == sha256_file(Path(span["original_path"]))
        text, _ = decode_bytes(blob.read_bytes())
        if span["locator_kind"] == "text_lines":
            lines = text.splitlines()[span["line_start"] - 1: span["line_end"]]
            assert "\n".join(x.rstrip() for x in lines).strip() == span["text"]
        elif span["locator_kind"] == "csv_row":
            rows = list(csv.reader(io.StringIO(text, newline="")))
            assert ",".join(rows[span["csv_row"] - 1]) == span["text"]
        else:
            raise AssertionError(span["locator_kind"])
        checked += 1
    assert checked >= 20
    for i in report["impacts"]:
        for key in ("new_source", "asset_source"):
            if i[key]:
                assert i[key]["sha256"] and i[key]["locator_text"] and i[key]["parser"]


def test_10b_pdf_citations_physical_page(app, runner):
    pytest.importorskip("pypdf")
    pdf = FIXTURES / "synthetic_req_2pages.pdf"
    pid, _, status = run_pipeline(app, runner, "pdf", [{"path": str(pdf), "kind": "requirement"}])
    assert status == "succeeded"
    import pypdf
    reader = pypdf.PdfReader(str(pdf))
    spans = app.db.query("SELECT * FROM source_span WHERE project_id=?", (pid,))
    assert {s["pdf_page"] for s in spans} == {1, 2}
    for s in spans:
        assert s["printed_page"] is None, "PDF 未宣告 PageLabels 時印刷頁碼必須留空"
        assert s["bbox_json"] is None
        page_text = reader.pages[s["pdf_page"] - 1].extract_text()
        assert all(line.strip() in page_text for line in s["text"].splitlines())
    req = app.db.one("SELECT * FROM requirement WHERE project_id=? AND clause_id='4.1.2'", (pid,))
    span = app.db.one("SELECT * FROM source_span WHERE id=?", (req["span_id"],))
    assert span["pdf_page"] == 2 and req["value_mm"] == "2400"


def test_10c_pdf_page_labels_only_when_declared(app, runner):
    pytest.importorskip("pypdf")
    pdf = FIXTURES / "synthetic_req_labeled.pdf"
    pid, _, _ = run_pipeline(app, runner, "pdf-labels", [{"path": str(pdf), "kind": "requirement"}])
    pages = {(s["pdf_page"], s["printed_page"]) for s in app.db.query(
        "SELECT pdf_page, printed_page FROM source_span WHERE project_id=?", (pid,))}
    assert pages == {(1, "i"), (2, "1")}


# 11. core works without Ollama and optional parsers
def test_11_core_without_optional(app, runner, monkeypatch, tmp_path):
    monkeypatch.setenv("IMPACT_RADAR_DISABLE_OPTIONAL", "all")
    monkeypatch.setenv("IMPACT_RADAR_OLLAMA_URL", "http://127.0.0.1:9")
    from impact_radar import llm
    from impact_radar.parsers import adapter_status
    st = llm.status()
    assert st["available"] is False and "核心功能不受影響" in st["reason"]
    assert all(not a["available"] for a in adapter_status() if a["optional"])
    pid, _, status = run_pipeline(app, runner, "no-optional",
                                  sample_inputs() + [{"path": str(FIXTURES / "synthetic_req_2pages.pdf"), "kind": "requirement"}])
    assert status == "succeeded"
    pdf = app.db.one("SELECT * FROM document_version WHERE project_id=? AND original_name LIKE '%.pdf'", (pid,))
    assert pdf["parse_status"] == "unsupported" and "選配解析器不可用" in pdf["parse_error"]
    rep = build_report(app, pid)
    assert impacts_for(rep, "3.2.1", "SP-101")[0]["evaluation"] == "does_not_meet"


# 12. interrupted + resumed == one-shot
def _normalized(report: dict) -> str:
    report = dict(report)
    report.pop("generated_at")
    return json.dumps(report, ensure_ascii=False, sort_keys=True, default=str)



def test_12_resume_equals_one_shot(tmp_path):
    from impact_radar.app import App
    from impact_radar.jobs import Runner, SimulatedCrash
    from impact_radar.pipeline import create_pipeline_job

    one = App(tmp_path / "one")
    pid1, _, st = run_pipeline(one, Runner(one), "resume-test")
    assert st == "succeeded"
    expected = build_report(one, pid1)

    n_steps = len(sample_inputs()) + 1
    for crash_after in range(1, n_steps):
        app = App(tmp_path / f"crash{crash_after}")
        r = Runner(app)
        pid = app.create_project("resume-test")
        jid = create_pipeline_job(app, r, pid, sample_inputs())
        try:
            r.run(jid, crash_after=crash_after)
            raise AssertionError("expected simulated crash")
        except SimulatedCrash:
            pass
        assert app.db.one("SELECT status FROM job WHERE id=?", (jid,))["status"] == "running"
        r2 = Runner(app)                       # "restart" the process
        assert jid in r2.recover_interrupted()
        assert app.db.one("SELECT status FROM job WHERE id=?", (jid,))["status"] == "interrupted"
        assert r2.resume(jid) == "succeeded"
        got = build_report(app, pid)
        a, b = _normalized(expected), _normalized(got)
        # Paths of the per-project blob store differ between data dirs; compare everything else.
        assert a.replace(str(tmp_path / "one"), "<D>") == b.replace(str(tmp_path / f"crash{crash_after}"), "<D>")
        done = app.db.query("SELECT step, attempts FROM job_step WHERE job_id=?", (jid,))
        assert all(d["attempts"] == 1 for d in done), "已完成步驟不應重跑"


def test_12b_crash_after_commit_before_done_is_idempotent(tmp_path):
    """Data committed but step not yet marked done → rerun must not duplicate."""
    from impact_radar.app import App
    from impact_radar.jobs import Runner, SimulatedCrash
    from impact_radar.pipeline import STEP_IMPLS, create_pipeline_job

    app = App(tmp_path / "d")
    calls = {"n": 0}

    def flaky_ingest(app_, ctx, job, params, item):
        out = STEP_IMPLS["ingest"](app_, ctx, job, params, item)
        calls["n"] += 1
        if calls["n"] == 2:
            raise SimulatedCrash()
        return out

    impls = dict(STEP_IMPLS, ingest=flaky_ingest)
    r = Runner(app, impls)
    pid = app.create_project("x")
    jid = create_pipeline_job(app, r, pid, sample_inputs())
    try:
        r.run(jid)
    except SimulatedCrash:
        pass
    r2 = Runner(app)
    r2.recover_interrupted()
    assert r2.resume(jid) == "succeeded"
    assert app.db.one("SELECT COUNT(*) FROM document_version")[0] == 4
    one = App(tmp_path / "ref")
    pid1, _, _ = run_pipeline(one, Runner(one), "x")
    for t in ("source_span", "requirement", "asset", "impact", "issue", "evidence_link"):
        assert app.db.one(f"SELECT COUNT(*) FROM {t}")[0] == one.db.one(f"SELECT COUNT(*) FROM {t}")[0], t
