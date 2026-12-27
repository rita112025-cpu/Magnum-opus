"""python -m ifc_check MODEL.ifc --out DIR [--ids RULES.ids]
python -m ifc_check --check-install          (used by setup.bat)

Exit codes: 0 clean, 1 findings, 2 usage error, 3 incomplete check, 4 check could not run.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import install_path_problem

DEFAULT_IDS = Path(__file__).parent / "rules" / "synthetic_mep.ids"
EXIT = {"clean": 0, "findings": 1, "incomplete": 3}


def check_install() -> int:
    try:
        from . import engine

        engine.run(DEFAULT_IDS.parents[2] / "samples" / "synthetic_ifc" / "exercise_fixed.ifc", DEFAULT_IDS)
    except Exception as exc:  # any failure here means the installation is unusable
        print(f"[錯誤] ifc_check 無法使用：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 4
    print("[通過] ifc_check 可以使用（已實際檢查一個練習檔）")
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may default to a legacy code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    problem = install_path_problem()  # must run before ifcopenshell is used: the crash cannot be caught
    if problem:
        print(f"[錯誤] {problem}", file=sys.stderr)
        return 4
    if argv == ["--check-install"]:
        return check_install()
    ap = argparse.ArgumentParser(prog="ifc_check", description="IFC 自檢：IDS 必填資訊＋碰撞候選（唯讀）")
    ap.add_argument("ifc")
    ap.add_argument("--ids", default=str(DEFAULT_IDS), help="IDS 規則檔（預設為合成示範規則）")
    ap.add_argument("--out", required=True, help="輸出資料夾；不覆寫既有報告")
    args = ap.parse_args(argv)
    try:
        from . import engine, report
    except ImportError as exc:
        print(f"[錯誤] 缺少套件：{exc.name}。請執行 setup.bat --with-ifccheck", file=sys.stderr)
        return 4
    try:
        r = engine.run(args.ifc, args.ids)
        paths = report.write_all(r, Path(args.out))
    except (engine.CheckError, OSError) as exc:
        print(f"[錯誤] {exc}", file=sys.stderr)
        return 4
    print(report.STATUS[r["status"]])
    print(f"缺漏資訊 {sum(len(s['failures']) for s in r['ids'])} 筆；碰撞候選 {len(r['clash']['items'])} 筆")
    for g in r["gaps"]:
        print(f"[未檢查] {g}")
    for p in paths:
        print(p)
    return EXIT[r["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
