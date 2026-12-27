"""The end-to-end pipeline as job steps.

import+parse (one item per input file) → analyze (pairing, diff, conflicts,
impacts) → optional export. Human confirmation happens afterwards in the UI /
CLI and triggers `analysis.recompute`.
"""
from __future__ import annotations

from pathlib import Path

from .analysis import recompute
from .app import App, InputError
from .jobs import Runner
from .parsers import is_supported_format
from .report import completeness_note


def _step_ingest(app: App, ctx, job, params, item):
    spec = params["inputs"][int(item)]
    timeout = max(1.0, min(params.get("parse_timeout_s", 120.0), ctx.remaining()))
    res = app.ingest(job["project_id"], spec["path"], spec["kind"], spec.get("mapping"), timeout_s=timeout)
    out = {"version_id": res.version_id, "outcome": res.outcome, "parse_status": res.parse_status,
           "file": Path(spec["path"]).name}
    if res.parse_status == "failed":
        out.update(failed=True, error=f"解析失敗：{res.error}")
    elif res.parse_status == "unsupported" and is_supported_format(out["file"]):
        out.update(failed=True, error=f"未讀取「{out['file']}」：{res.error}")
    return out


def _step_analyze(app: App, ctx, job, params, item):
    out = recompute(app, job["project_id"])
    note = completeness_note(app.db._conn(), job["project_id"])
    if note:
        out["note"] = note
    return out


def _step_export(app: App, ctx, job, params, item):
    from .export import export_all
    paths = export_all(app, job["project_id"], params.get("export_dir"))
    return {"files": [str(p) for p in paths]}


STEP_IMPLS = {"ingest": _step_ingest, "analyze": _step_analyze, "export": _step_export}


def plan_pipeline(inputs: list[dict], export: bool = False) -> list[tuple[str, str]]:
    for spec in inputs:
        if spec.get("kind") not in ("requirement", "meeting", "asset_table"):
            raise InputError(f"未知的文件類型：{spec.get('kind')}")
    steps = [("ingest", str(i)) for i in range(len(inputs))]
    steps.append(("analyze", "project"))
    if export:
        steps.append(("export", "project"))
    return steps


def create_pipeline_job(app: App, runner: Runner, project_id: str, inputs: list[dict], export: bool = False,
                        timeout_s: float = 1800.0, max_retries: int = 2, parse_timeout_s: float = 120.0) -> str:
    steps = plan_pipeline(inputs, export)
    params = {"inputs": inputs, "parse_timeout_s": parse_timeout_s}
    return runner.create(project_id, "pipeline", params, steps, timeout_s=timeout_s, max_retries=max_retries)
