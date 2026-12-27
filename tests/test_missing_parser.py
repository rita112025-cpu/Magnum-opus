"""Files whose optional parser is not installed: reported, recoverable, and visible next to the results.

Synthetic data only. "Not installed" is simulated by hiding the package from importlib.util.find_spec.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import shutil

import pytest

from impact_radar.report import build_report

from .conftest import FIXTURES, SAMPLES, run_pipeline, sample_inputs

PACKAGES = {"pdf": "pypdf", "xlsx": "openpyxl", "ifc": "ifcopenshell"}
INSTALL = {"pdf": "setup.bat --with-optional", "xlsx": "setup.bat --with-optional", "ifc": "setup.bat --with-ifc"}
NOTE = "有 {} 個檔案未讀取，結果不完整"
_real_find_spec = importlib.util.find_spec


@pytest.fixture
def hide(monkeypatch):
    """hide("pypdf") / hide() → which packages look uninstalled from now on."""
    def _hide(*names):
        monkeypatch.setattr(importlib.util, "find_spec",
                            lambda n, *a: None if n in names or n in ("markitdown", "docling") else _real_find_spec(n, *a))
    _hide()
    return _hide


@pytest.fixture(params=list(PACKAGES))
def case(request, tmp_path):
    """(format, input spec, table that gets rows once the file has been read)"""
    fmt = request.param
    pytest.importorskip(PACKAGES[fmt])
    path = tmp_path / f"合成檔案.{fmt}"
    if fmt == "pdf":
        shutil.copy(FIXTURES / "synthetic_req_2pages.pdf", path)
        return fmt, {"path": str(path), "kind": "requirement"}, "requirement"
    if fmt == "xlsx":
        import openpyxl
        wb = openpyxl.Workbook()
        with open(SAMPLES / "bim_equipment.csv", encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                wb.active.append(row)
        wb.save(path)
        mapping = json.loads((SAMPLES / "bim_mapping.json").read_text(encoding="utf-8"))
    else:
        from .test_ifc import MAPPING as mapping
        from .test_ifc import make_ifc
        make_ifc(path)
    return fmt, {"path": str(path), "kind": "asset_table", "mapping": mapping}, "asset"


def version(app, pid, name="合成檔案.%"):
    return app.db.one("SELECT * FROM document_version WHERE project_id=? AND original_name LIKE ?", (pid, name))


def count(app, pid, table):
    return app.db.one(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (pid,))[0]


def parse_issues(app, pid):
    return app.db.query("SELECT * FROM issue WHERE project_id=? AND category='parse'", (pid,))


# --- rule 2: missing package ---------------------------------------------------

def test_missing_package_is_partial_and_says_what_to_do(app, runner, hide, case):
    fmt, spec, table = case
    hide(PACKAGES[fmt])
    for _ in range(2):  # importing again without installing must not look like a success either
        pid, jid, status = run_pipeline(app, runner, "p", [spec])
        assert status == "partial"
        error = app.db.one("SELECT error FROM job WHERE id=?", (jid,))["error"]
        for text in (f"合成檔案.{fmt}", PACKAGES[fmt], INSTALL[fmt]):
            assert text in error
        assert [f"合成檔案.{fmt}" in i["message"] and INSTALL[fmt] in i["message"] for i in parse_issues(app, pid)] == [True]
    assert count(app, pid, table) == 0


def test_reimport_after_installing_parses_and_clears_the_issue(app, runner, hide, case):
    fmt, spec, table = case
    hide(PACKAGES[fmt])
    pid, _, _ = run_pipeline(app, runner, "p", [spec])
    hide()
    _, _, status = run_pipeline(app, runner, "p", [spec])
    assert status == "succeeded"
    assert version(app, pid)["parse_status"] == "parsed" and count(app, pid, table) > 0
    assert parse_issues(app, pid) == []
    assert count(app, pid, "document_version") == 1


# --- rule 4: rows written by earlier versions ----------------------------------

def test_legacy_rows_recover_without_looking_at_the_message(app, runner, hide, case):
    fmt, spec, table = case
    hide(PACKAGES[fmt])
    pid, _, _ = run_pipeline(app, runner, "p", [spec])
    with app.db.connect() as c:  # what 0.1.0 stored, with an unrecognisable message on purpose
        c.execute("UPDATE document_version SET parse_status='unsupported', parser_name='none', parser_version='-', "
                  "parse_error='zzz' WHERE project_id=?", (pid,))
        c.execute("UPDATE issue SET kind='parse_unsupported', message='zzz', details_json='{}' WHERE project_id=? AND category='parse'", (pid,))
        c.execute("UPDATE job SET status='succeeded', error=NULL")
        c.execute("UPDATE job_step SET status='done', error=NULL")
    hide()
    _, _, status = run_pipeline(app, runner, "p", [spec])
    assert status == "succeeded"
    assert version(app, pid)["parse_status"] == "parsed" and count(app, pid, table) > 0
    assert parse_issues(app, pid) == []


# --- rule 5: the rest of the batch ---------------------------------------------

def test_other_files_in_the_batch_are_processed(app, runner, hide, case):
    fmt, spec, _ = case
    hide(PACKAGES[fmt])
    pid, jid, status = run_pipeline(app, runner, "p", [spec] + sample_inputs())
    assert status == "partial"
    steps = [(s["step"], s["status"]) for s in app.db.query("SELECT * FROM job_step WHERE job_id=? ORDER BY ord", (jid,))]
    assert steps == [("ingest", "failed")] + [("ingest", "done")] * 4 + [("analyze", "done")]
    rep = build_report(app, pid)
    assert rep["impacts"] and rep["completeness_note"] == NOTE.format(1)


# --- rule 3: formats that are never supported ----------------------------------

@pytest.mark.parametrize("ext", ["dwg", "rvt"])
def test_unsupported_format_keeps_its_behaviour(app, runner, hide, tmp_path, ext):
    hide("pypdf", "openpyxl", "ifcopenshell")
    f = tmp_path / f"合成檔案.{ext}"
    f.write_bytes(b"synthetic")
    inputs = [{"path": str(f), "kind": "requirement"}] + sample_inputs()
    outcomes = []
    for _ in range(2):
        pid, jid, status = run_pipeline(app, runner, "p", inputs)
        assert status == "succeeded"
        step = app.db.one("SELECT * FROM job_step WHERE job_id=? AND item='0'", (jid,))
        assert step["status"] == "done" and step["error"] is None
        outcomes.append(json.loads(step["outcome"])["outcome"])
    assert outcomes == ["imported", "duplicate"]
    v = version(app, pid)
    assert v["parse_status"] == "unsupported" and "專有格式，第一版不直接解析；請匯出 CSV" in v["parse_error"]
    assert [i["message"] for i in parse_issues(app, pid)] == [f"不支援的格式：{v['parse_error']}"]


# --- rule 6: the note next to the number of affected equipment -------------------

def read_exports(app, pid):
    from impact_radar.export import export_all
    return {p.name: p.read_text(encoding="utf-8-sig") for p in export_all(app, pid)}


def test_note_is_in_every_export_and_disappears(app, runner, hide, case, tmp_path):
    fmt, spec, _ = case
    bad = tmp_path / "broken.docx"
    bad.write_bytes(b"PK\x03\x04 truncated synthetic docx")
    dwg = tmp_path / "model.dwg"
    dwg.write_bytes(b"AC1032 synthetic")
    inputs = [spec] + sample_inputs()
    hide(PACKAGES[fmt])
    pid, jid, _ = run_pipeline(app, runner, "p", inputs)
    for name, text in read_exports(app, pid).items():
        assert NOTE.format(1) in text, name
    analyze = app.db.one("SELECT outcome FROM job_step WHERE job_id=? AND step='analyze'", (jid,))
    assert NOTE.format(1) in analyze["outcome"]
    hide()
    run_pipeline(app, runner, "p", inputs)
    for name, text in read_exports(app, pid).items():
        assert "未讀取，結果不完整" not in text, name
    # Any unread file counts: a corrupt file and a format that is never supported.
    run_pipeline(app, runner, "p", [{"path": str(bad), "kind": "requirement"}, {"path": str(dwg), "kind": "requirement"}])
    assert build_report(app, pid)["completeness_note"] == NOTE.format(2)


def test_note_counts_files_that_were_not_found(app, runner, hide, tmp_path):
    missing = {"path": str(tmp_path / "gone.md"), "kind": "requirement"}
    pid, _, status = run_pipeline(app, runner, "p", sample_inputs() + [missing])
    assert status == "partial"
    assert build_report(app, pid)["completeness_note"] == NOTE.format(1)
    run_pipeline(app, runner, "p", sample_inputs())  # the latest import read everything
    assert build_report(app, pid)["completeness_note"] is None


def test_resume_after_installing_recomputes_the_analysis(app, runner, hide):
    """"續跑" is offered on partial jobs; it must not leave results computed without the file."""
    pytest.importorskip("openpyxl")
    import openpyxl
    path = app.data_root / "eq.xlsx"
    wb = openpyxl.Workbook()
    with open(SAMPLES / "bim_equipment.csv", encoding="utf-8-sig", newline="") as fh:
        for row in csv.reader(fh):
            wb.active.append(row)
    wb.save(path)
    inputs = sample_inputs()
    inputs[2]["path"] = str(path)
    hide("openpyxl")
    pid, jid, status = run_pipeline(app, runner, "p", inputs)
    assert status == "partial" and count(app, pid, "impact") == 0
    hide()
    assert runner.resume(jid) == "succeeded"
    assert count(app, pid, "impact") > 0


def test_web_pages_show_the_note(app, runner, hide, case):
    from types import SimpleNamespace

    from impact_radar.web import server
    fmt, spec, _ = case
    hide(PACKAGES[fmt])
    pid, _, _ = run_pipeline(app, runner, "p", [spec])
    h = SimpleNamespace(app=app, q={}, form={}, f=lambda *a, **k: "", page=lambda pid, title, body, *a, **k: body)
    for view in (server.v_overview, server.v_impacts, server.v_jobs, server.v_export):
        assert NOTE.format(1) in view(h, pid), view.__name__
    assert "缺少套件" in server.v_documents(h, pid) and "不支援格式" not in server.v_documents(h, pid)
