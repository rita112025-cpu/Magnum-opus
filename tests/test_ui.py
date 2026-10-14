"""Browser UI test: drives the real server with Chromium via Playwright.

Skipped when Playwright (dev dependency) or a Chromium build is unavailable.
"""
from __future__ import annotations

import threading
import time

import pytest

from .conftest import SAMPLES

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def server(app):
    from impact_radar.web.server import RadarServer
    srv = RadarServer(app, port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def page():
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # no browser build available
            pytest.skip(f"Chromium 無法啟動：{exc}")
        pg = browser.new_page()
        yield pg
        browser.close()


def _wait_job(page, base_url, pid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        page.goto(f"{base_url}/p/{pid}/jobs")
        txt = page.inner_text("main")
        if "執行中" not in txt and "排隊中" not in txt:
            return txt
        time.sleep(0.5)
    raise AssertionError("job did not finish")


def test_ui_end_to_end(app, server, page, tmp_path):
    page.goto(server + "/")
    assert "專案清單" in page.inner_text("h1")
    assert "Ollama" in page.inner_text("main") and "核心功能不受影響" in page.inner_text("main")
    page.fill("input[name=name]", "UI 合成測試")
    page.click("text=建立專案")
    pid = page.url.split("/p/")[1].split("/")[0]

    # import: read CSV header, check suggested mapping, submit pipeline
    page.click("nav.sub >> text=匯入與執行")
    page.fill("input[name=asset_path]", str(SAMPLES / "bim_equipment.csv"))
    page.click("text=讀取欄位")
    assert page.input_value("select[name=map_asset_tag]") == "設備編號"
    assert page.input_value("select[name=map_height]") == "安裝高度"
    assert page.input_value("select[name=map_height_unit]") == "高度單位"
    assert page.input_value("select[name=map_height_datum]") == "高度基準"
    page.fill("textarea[name=requirements]",
              f"{SAMPLES / 'req_SYN-REQ-001_revA.md'}\n{SAMPLES / 'req_SYN-REQ-001_revB.md'}\n{tmp_path / 'missing.md'}")
    page.fill("textarea[name=meetings]", str(SAMPLES / "meeting_transcript.txt"))
    page.click("text=建立工作並執行")
    txt = _wait_job(page, server, pid)
    assert "部分完成" in txt and "找不到檔案" in txt and "續跑" in txt  # one missing file, batch continued

    # documents & pairs
    page.click("nav.sub >> text=文件與版次")
    assert "SYN-REQ-001" in page.inner_text("main") and "已解析" in page.inner_text("main")
    page.click("nav.sub >> text=版本配對")
    assert "已確認" in page.inner_text("main") and "版次可明確排序" in page.inner_text("main")

    # diff
    page.click("nav.sub >> text=新舊版差異")
    assert "3300 mm → 3600 mm" in page.inner_text("main")
    assert "等值改寫" in page.inner_text("main")

    # impacts: confirm then revoke
    page.click("nav.sub >> text=受影響設備")
    card = page.locator("div.card", has_text="3.2.1 × SP-101")
    assert "不符合" in card.inner_text() and "A 明確編號對應" in card.inner_text()
    card.locator("input[name=note]").first.fill("UI 測試確認")
    card.locator("button", has_text="確認影響").click()
    card = page.locator("div.card", has_text="3.2.1 × SP-101")
    assert "已確認" in card.inner_text()
    card.locator("button", has_text="撤回確認").click()
    assert "待確認" in page.locator("div.card", has_text="3.2.1 × SP-101").inner_text()

    # C candidate → B
    page.locator("div.card", has_text="3.7.1 × EL-801").locator("button", has_text="升為 B").click()
    assert "B 使用者確認對應" in page.locator("div.card", has_text="3.7.1 × EL-801").inner_text()

    # review log shows confirm + revoke + map
    page.click("nav.sub >> text=確認與撤回紀錄")
    log = page.inner_text("main")
    assert "confirm" in log and "revoke" in log and "map_asset" in log

    # conflicts with both sources
    page.click("nav.sub >> text=衝突與缺證據")
    conflict = page.locator("div.card", has_text="會議決議 1200 mm")
    assert "衝突來源一" in conflict.inner_text() and "衝突來源二" in conflict.inner_text()

    # evidence viewer
    page.click("nav.sub >> text=受影響設備")
    page.locator("div.card", has_text="3.2.1 × SP-101").locator("a", has_text="版次 B").first.click()
    ev = page.inner_text("main")
    assert "SHA-256" in ev and "▶" in ev and "3600 mm" in ev

    # meetings: no invented deadline
    page.click("nav.sub >> text=會議紀錄")
    row = page.locator("tr", has_text="確認 SP-103 重複編號")
    assert "（未提及）" in row.inner_text()

    # search (Chinese)
    page.click("nav.sub >> text=搜尋")
    page.fill("input[name=q]", "灑水頭")
    page.click("button:has-text('搜尋')")
    assert "fts5-trigram" in page.inner_text("main")

    # export
    page.click("nav.sub >> text=匯出報告")
    page.click("text=產生報告")
    assert page.locator("a", has_text="report.html").count() == 1
    with page.expect_download() as dl:
        page.locator("a", has_text="impacts.csv").click()
    assert dl.value.suggested_filename == "impacts.csv"
    page.locator("a", has_text="report.html").click()
    assert "工程變更影響報告" in page.inner_text("h1")


def test_ui_escapes_document_content(app, server, page, tmp_path):
    from .conftest import run_pipeline
    from impact_radar.jobs import Runner
    doc = tmp_path / "x.md"
    doc.write_text("文件編號：SYN-X\n版次：1\n\n1.1 <img src=x onerror=alert(1)> 高度應為 1 mm（FFL）。\n", encoding="utf-8")
    pid, _, _ = run_pipeline(app, Runner(app), "esc", [{"path": str(doc), "kind": "requirement"}])
    page.goto(f"{server}/p/{pid}/requirements")
    assert page.locator("img").count() == 0
    assert "<img src=x onerror=alert(1)>" in page.inner_text("main")
