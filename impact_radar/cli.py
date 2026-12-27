"""Command line interface.

  python -m impact_radar serve [--port 8765] [--no-browser]
  python -m impact_radar demo                 # synthetic end-to-end run
  python -m impact_radar run --project P --requirement OLD --requirement NEW
                             [--assets CSV --mapping JSON] [--meeting TXT] [--export]
  python -m impact_radar jobs --project P
  python -m impact_radar resume JOB_ID
  python -m impact_radar export --project P [--out DIR]
  python -m impact_radar status
"""
from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from . import __version__, llm
from .app import App, InputError
from .jobs import Runner
from .parsers import adapter_status
from .pipeline import create_pipeline_job

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "synthetic"


def _app(args) -> App:
    return App(args.data_dir) if args.data_dir else App()


def _project(app: App, name: str) -> str:
    return app.project_by_name(name) or app.create_project(name)


def cmd_status(args) -> int:
    print(f"Magnum Opus 工程變更影響雷達 {__version__}")
    for a in adapter_status():
        print(f"  [{'OK' if a['available'] else '--'}] {a['name']:<14} {','.join(a['extensions']):<28} {a['reason']}")
    st = llm.status()
    print(f"  [{'OK' if st['available'] else '--'}] ollama         {st['reason']}")
    return 0


def cmd_run(args) -> int:
    app = _app(args)
    runner = Runner(app)
    runner.recover_interrupted()
    pid = _project(app, args.project)
    inputs = [{"path": p, "kind": "requirement"} for p in args.requirement]
    inputs += [{"path": p, "kind": "meeting"} for p in args.meeting]
    if args.assets:
        if not args.mapping:
            raise InputError("設備表需搭配 --mapping 欄位對應 JSON")
        mapping = json.loads(Path(args.mapping).read_text(encoding="utf-8"))
        inputs.append({"path": args.assets, "kind": "asset_table", "mapping": mapping})
    jid = create_pipeline_job(app, runner, pid, inputs, export=args.export, timeout_s=args.timeout)
    status = runner.run(jid)
    _print_job(app, jid)
    return 0 if status == "succeeded" else 2


def _print_job(app: App, jid: str) -> None:
    job = app.db.one("SELECT * FROM job WHERE id=?", (jid,))
    print(f"工作 {jid}：{job['status']}" + (f"（{job['error']}）" if job["error"] else ""))
    for s in app.db.query("SELECT * FROM job_step WHERE job_id=? ORDER BY ord", (jid,)):
        print(f"  - {s['step']}[{s['item']}] {s['status']} 嘗試 {s['attempts']} {s['error'] or ''}")
        if s["outcome"]:
            print(f"      {s['outcome']}")


def cmd_jobs(args) -> int:
    app = _app(args)
    pid = app.project_by_name(args.project)
    if not pid:
        print("找不到專案", file=sys.stderr)
        return 1
    for j in app.db.query("SELECT * FROM job WHERE project_id=? ORDER BY created_at", (pid,)):
        print(f"{j['id']}  {j['status']:<12} {j['created_at']}  {j['error'] or ''}")
    return 0


def cmd_resume(args) -> int:
    app = _app(args)
    runner = Runner(app)
    runner.recover_interrupted()
    status = runner.resume(args.job_id)
    _print_job(app, args.job_id)
    return 0 if status == "succeeded" else 2


def cmd_export(args) -> int:
    from .export import export_all
    app = _app(args)
    pid = app.project_by_name(args.project)
    if not pid:
        print("找不到專案", file=sys.stderr)
        return 1
    for p in export_all(app, pid, args.out):
        print(p)
    return 0


def cmd_demo(args) -> int:
    app = _app(args)
    runner = Runner(app)
    runner.recover_interrupted()
    name = "合成示範專案（非真實資料）"
    pid = _project(app, name)
    mapping = json.loads((SAMPLES / "bim_mapping.json").read_text(encoding="utf-8"))
    inputs = [{"path": str(SAMPLES / "req_SYN-REQ-001_revA.md"), "kind": "requirement"},
              {"path": str(SAMPLES / "req_SYN-REQ-001_revB.md"), "kind": "requirement"},
              {"path": str(SAMPLES / "bim_equipment.csv"), "kind": "asset_table", "mapping": mapping},
              {"path": str(SAMPLES / "meeting_transcript.txt"), "kind": "meeting"}]
    jid = create_pipeline_job(app, runner, pid, inputs, export=True)
    runner.run(jid)
    _print_job(app, jid)
    print(f"\n專案「{name}」已建立。執行 start.bat 或 `python -m impact_radar serve` 後於瀏覽器檢視。")
    return 0


def cmd_serve(args) -> int:
    from .web.server import serve
    app = _app(args)
    try:
        srv = serve(app, port=args.port)
    except OSError as exc:
        print(f"錯誤：無法在 127.0.0.1:{args.port} 啟動服務（{exc.strerror or exc}）。"
              f"連接埠可能已被使用，請改用其他連接埠，例如 start.bat {args.port + 1}", file=sys.stderr)
        return 1
    addr = f"http://127.0.0.1:{args.port}/"
    print(f"工程變更影響雷達已啟動：{addr}（僅本機可連線；按 Ctrl+C 結束）")
    print(f"資料目錄：{app.data_root}")
    if not args.no_browser:
        try:
            webbrowser.open(addr)
        except Exception as exc:
            print(f"無法自動開啟瀏覽器（{type(exc).__name__}），請手動開啟 {addr}", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("已停止")
    finally:
        srv.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="impact_radar", description="Magnum Opus｜工程變更影響雷達")
    p.add_argument("--data-dir", help="資料目錄（預設：程式目錄下 data，或環境變數 IMPACT_RADAR_DATA）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    r = sub.add_parser("run")
    r.add_argument("--project", required=True)
    r.add_argument("--requirement", action="append", default=[])
    r.add_argument("--meeting", action="append", default=[])
    r.add_argument("--assets")
    r.add_argument("--mapping")
    r.add_argument("--export", action="store_true")
    r.add_argument("--timeout", type=float, default=1800.0)
    r.set_defaults(fn=cmd_run)
    j = sub.add_parser("jobs")
    j.add_argument("--project", required=True)
    j.set_defaults(fn=cmd_jobs)
    rs = sub.add_parser("resume")
    rs.add_argument("job_id")
    rs.set_defaults(fn=cmd_resume)
    ex = sub.add_parser("export")
    ex.add_argument("--project", required=True)
    ex.add_argument("--out")
    ex.set_defaults(fn=cmd_export)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except InputError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1
