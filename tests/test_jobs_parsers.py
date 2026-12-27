"""Job runner reliability and parser adapters."""
import time
import zipfile

import pytest

from impact_radar.jobs import Runner
from impact_radar.parsers import parse_file
from impact_radar.pipeline import STEP_IMPLS, create_pipeline_job

from .conftest import sample_inputs


def test_timeout_marks_job_timed_out_and_resumable(app):
    def slow(app_, ctx, job, params, item):
        time.sleep(0.3)
        return STEP_IMPLS["ingest"](app_, ctx, job, params, item)
    r = Runner(app, dict(STEP_IMPLS, ingest=slow))
    pid = app.create_project("t")
    jid = create_pipeline_job(app, r, pid, sample_inputs(), timeout_s=0.5)
    assert r.run(jid) == "timed_out"
    done = app.db.one("SELECT COUNT(*) FROM job_step WHERE job_id=? AND status='done'", (jid,))[0]
    assert 0 < done < 5
    app.db._conn().execute("UPDATE job SET timeout_s=60 WHERE id=?", (jid,))
    assert Runner(app).resume(jid) == "succeeded"


def test_cancel_between_items(app):
    holder = {}

    def cancelling(app_, ctx, job, params, item):
        out = STEP_IMPLS["ingest"](app_, ctx, job, params, item)
        holder["r"].cancel(job["id"])
        return out
    r = Runner(app, dict(STEP_IMPLS, ingest=cancelling))
    holder["r"] = r
    pid = app.create_project("c")
    jid = create_pipeline_job(app, r, pid, sample_inputs())
    assert r.run(jid) == "cancelled"
    assert app.db.one("SELECT COUNT(*) FROM job_step WHERE job_id=? AND status='done'", (jid,))[0] == 1
    assert Runner(app).resume(jid) == "succeeded"


def test_bounded_retry_for_transient_errors(app):
    calls = {"n": 0}

    def flaky(app_, ctx, job, params, item):
        calls["n"] += 1
        raise OSError("磁碟暫時無法存取（合成）")
    r = Runner(app, dict(STEP_IMPLS, ingest=flaky))
    pid = app.create_project("r")
    jid = create_pipeline_job(app, r, pid, sample_inputs()[:1], max_retries=2)
    assert r.run(jid) == "partial"
    st = app.db.one("SELECT * FROM job_step WHERE job_id=? AND step='ingest'", (jid,))
    assert calls["n"] == 3 and st["attempts"] == 3 and "已重試 2 次" in st["error"]


def test_missing_file_does_not_abort_batch(app, runner, tmp_path):
    pid = app.create_project("m")
    inputs = [{"path": str(tmp_path / "nope.md"), "kind": "requirement"}] + sample_inputs()
    jid = create_pipeline_job(app, runner, pid, inputs)
    assert runner.run(jid) == "partial"
    st = {r["item"]: r["status"] for r in app.db.query("SELECT item,status FROM job_step WHERE job_id=?", (jid,))}
    assert st["0"] == "failed" and st["project"] == "done"
    assert app.db.one("SELECT COUNT(*) FROM impact WHERE project_id=?", (pid,))[0] > 0


def test_source_files_untouched(app, runner, copy_samples):
    import os
    from impact_radar.ids import sha256_file
    before = {p.name: (sha256_file(p), os.stat(p).st_mtime_ns) for p in copy_samples.iterdir()}
    pid = app.create_project("ro")
    jid = create_pipeline_job(app, runner, pid, sample_inputs(copy_samples), export=True)
    assert runner.run(jid) == "succeeded"
    after = {p.name: (sha256_file(p), os.stat(p).st_mtime_ns) for p in copy_samples.iterdir()}
    assert before == after
    exports = list((app.data_root / "projects" / pid / "exports").rglob("*"))
    assert {p.name for p in exports if p.is_file()} == {"report.json", "impacts.csv", "report.md", "report.html"}


def test_text_parser_cp950(tmp_path):
    p = tmp_path / "big5.txt"
    p.write_bytes("1.1 灑水頭高度應為 3300 mm（FFL）\n".encode("cp950"))
    r = parse_file(str(p))
    assert r.status == "parsed" and r.meta["encoding"] == "cp950" and "灑水頭" in r.spans[0].text


def test_docx_builtin(tmp_path):
    p = tmp_path / "req.docx"
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    xml = (f'<w:document {W}><w:body>'
           '<w:p><w:r><w:t>文件編號：SYN-D</w:t></w:r></w:p><w:p/>'
           '<w:p><w:r><w:t>2.1 設備 DD-1 安裝高度距完成面（FFL）</w:t></w:r><w:r><w:t>應為 900 mm。</w:t></w:r></w:p>'
           '</w:body></w:document>')
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", xml)
    r = parse_file(str(p))
    assert r.status == "parsed"
    assert [(s.paragraph, s.text) for s in r.spans] == [(1, "文件編號：SYN-D"), (3, "2.1 設備 DD-1 安裝高度距完成面（FFL）應為 900 mm。")]


def test_docx_corrupt_is_failed(tmp_path):
    p = tmp_path / "bad.docx"
    p.write_bytes(b"not a zip")
    assert parse_file(str(p)).status == "failed"


def test_isolated_parser_timeout(tmp_path, monkeypatch):
    """A hanging optional parser is killed and reported as failed (not empty)."""
    pytest.importorskip("pypdf")  # needs an available isolated adapter for .pdf
    from impact_radar import parsers
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(parsers, "sys", type("S", (), {"executable": parsers.sys.executable})())
    import subprocess
    real = subprocess.run

    def fake_run(cmd, **kw):
        return real([parsers.sys.executable, "-c", "import time; time.sleep(5)"], **kw)
    monkeypatch.setattr(parsers.subprocess, "run", fake_run)
    r = parse_file(str(p), timeout_s=1)
    assert r.status == "failed" and "逾時" in r.error


def test_isolated_parser_crash(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    from impact_radar import parsers
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4")
    import subprocess
    real = subprocess.run
    monkeypatch.setattr(parsers.subprocess, "run",
                        lambda cmd, **kw: real([parsers.sys.executable, "-c", "import os; os._exit(3)"], **kw))
    r = parse_file(str(p))
    assert r.status == "failed" and "exit 3" in r.error


def test_xlsx_adapter_cell_locator(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "設備"
    ws.append(["設備編號", "安裝高度", "高度單位", "高度基準"])
    ws.append(["SP-101", 3300, "mm", "FFL"])
    p = tmp_path / "eq.xlsx"
    wb.save(p)
    r = parse_file(str(p))
    assert r.status == "parsed" and r.spans[0].sheet == "設備" and r.spans[0].cell == "A2:D2"


def test_corrupt_pdf_is_failed_not_empty(tmp_path):
    pytest.importorskip("pypdf")
    p = tmp_path / "broken.pdf"
    p.write_bytes(b"%PDF-1.4\n this is not a real pdf \n%%EOF")
    r = parse_file(str(p))
    assert r.status == "failed" and r.error
