"""Shared fixtures. All data used here is synthetic (samples/synthetic)."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples" / "synthetic"
FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    # Never reach a real Ollama during tests unless a test opts in.
    monkeypatch.setenv("IMPACT_RADAR_OLLAMA_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("IMPACT_RADAR_DISABLE_OPTIONAL", raising=False)
    monkeypatch.setenv("IMPACT_RADAR_DATA", str(tmp_path / "default-data"))


@pytest.fixture
def app(tmp_path):
    from impact_radar.app import App
    return App(tmp_path / "data")


@pytest.fixture
def runner(app):
    from impact_radar.jobs import Runner
    return Runner(app)


def sample_inputs(base: Path = SAMPLES, meeting: str = "meeting_transcript.txt") -> list[dict]:
    mapping = json.loads((base / "bim_mapping.json").read_text(encoding="utf-8"))
    return [{"path": str(base / "req_SYN-REQ-001_revA.md"), "kind": "requirement"},
            {"path": str(base / "req_SYN-REQ-001_revB.md"), "kind": "requirement"},
            {"path": str(base / "bim_equipment.csv"), "kind": "asset_table", "mapping": mapping},
            {"path": str(base / meeting), "kind": "meeting"}]


def run_pipeline(app, runner, name="合成驗收專案", inputs=None, **kw):
    from impact_radar.pipeline import create_pipeline_job
    pid = app.project_by_name(name) or app.create_project(name)
    jid = create_pipeline_job(app, runner, pid, inputs or sample_inputs(), **kw)
    status = runner.run(jid)
    return pid, jid, status


@pytest.fixture
def demo(app, runner):
    pid, jid, status = run_pipeline(app, runner)
    assert status == "succeeded"
    return pid


@pytest.fixture
def report(app, demo):
    from impact_radar.report import build_report
    return build_report(app, demo)


def impacts_for(report, clause, tag=None):
    return [i for i in report["impacts"] if i["clause_id"] == clause and (tag is None or i["asset"]["tag"] == tag)]


@pytest.fixture
def copy_samples(tmp_path):
    dst = tmp_path / "samples"
    shutil.copytree(SAMPLES, dst)
    return dst
