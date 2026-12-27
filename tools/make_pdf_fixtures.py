"""Regenerate synthetic PDF test fixtures (tests/fixtures/*.pdf).

Requires: playwright (Python) with a Chromium build, and pypdf.
Contents are synthetic test data, not real engineering documents.
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright
import pypdf

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"

HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
body{font-family:"Noto Sans CJK TC","Noto Sans TC","Microsoft JhengHei",sans-serif;font-size:14px}
.pb{page-break-after:always}</style></head><body>
<div class="pb">
<p>【合成測試資料】PDF 版要求文件</p>
<p>文件編號：SYN-PDF-001</p>
<p>版次：1</p>
<p>4.1.1 灑水頭 SP-101 之安裝高度距完成面（FFL）應為 3600 mm。</p>
</div>
<div>
<p>4.1.2 緊急照明 EL-801 之安裝高度距完成面（FFL）應為 240 cm。</p>
</div></body></html>"""


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    plain = OUT / "synthetic_req_2pages.pdf"
    kw = {}
    if len(sys.argv) > 1:
        kw["executable_path"] = sys.argv[1]
    with sync_playwright() as p:
        b = p.chromium.launch(**kw)
        page = b.new_page()
        page.set_content(HTML)
        page.pdf(path=str(plain), format="A4")
        b.close()
    reader = pypdf.PdfReader(str(plain))
    writer = pypdf.PdfWriter()
    for pg in reader.pages:
        writer.add_page(pg)
    # Declare page labels: physical page 1 → "i" (roman), page 2 → "1".
    writer.set_page_label(0, 0, "/r", start=1)
    writer.set_page_label(1, 1, "/D", start=1)
    with open(OUT / "synthetic_req_labeled.pdf", "wb") as fh:
        writer.write(fh)
    print("written:", plain, OUT / "synthetic_req_labeled.pdf")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
