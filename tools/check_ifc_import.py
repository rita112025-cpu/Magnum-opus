"""CI helper: import a synthetic IFC with the real (isolated) impact_radar parser.

python tools/check_ifc_import.py parsed|failed
"failed" also requires the status list and the error to explain the unsupported folder.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from impact_radar.parsers import adapter_status, parse_file  # noqa: E402


def main() -> int:
    expected = sys.argv[1]
    r = parse_file(str(ROOT / "samples" / "synthetic_ifc" / "exercise.ifc"))
    st = next(a for a in adapter_status() if a["name"] == "ifcopenshell")
    print("import:", r.status, r.error or "", "rows:", len(r.spans))
    print("status:", st["available"], st["reason"])
    ok = r.status == expected and st["available"] == (expected == "parsed")
    if expected == "failed":
        ok = ok and "字碼頁" in (r.error or "") and "字碼頁" in st["reason"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
