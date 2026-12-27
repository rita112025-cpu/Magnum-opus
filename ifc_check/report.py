"""Write result.json, report.html and review.csv. Existing files are never overwritten."""
from __future__ import annotations

import csv
import json
from html import escape
from pathlib import Path

STATUS = {"findings": "發現待處理項目", "incomplete": "未發現問題，但有未檢查範圍，無法判定通過",
          "clean": "已檢查的範圍內未發現問題"}
RULE_STATUS = {"pass": "通過", "fail": "不符合", "not_checked": "未檢查"}
LIMITS = [
    "碰撞項目都是候選，需人工判斷。",
    "只檢查實體重疊；未檢查保溫厚度、維修空間、施工順序、坡度或法規淨距。",
    "包圍盒重疊 1 mm 以下視為接觸，不做取樣檢查。取樣為隨機點法，極小的重疊仍可能漏掉。",
    "未檢查負載、管徑、水力與結構承載。未發現碰撞不代表現場可以安裝。",
    "位置是兩構件包圍盒重疊區的中心（公尺，模型座標），不是精確接觸點，也不提供侵入深度。",
]


def _cell(v) -> str:
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # spreadsheet formula injection


def _label(e: dict) -> str:
    return f"{e['name'] or '（未命名）'}（{e['ifc_class']}）"


def write_csv(r: dict, fh) -> None:
    w = csv.writer(fh)
    w.writerow(["類型", "分類／規則", "構件A", "構件A GlobalId", "構件B", "構件B GlobalId", "樓層", "說明",
                "判斷結果", "判斷人", "判斷日期", "備註"])
    rows = []
    for s in r["ids"]:
        if s["status"] == "fail" and not s["failures"]:
            rows.append(["缺漏", s["name"], "", "", "", "", "", s["note"]])
        for f in s["failures"]:
            e = f["element"]
            rows.append(["缺漏", s["name"], _label(e), e["global_id"], "", "", e["storey"], f["reason"]])
    for c in r["clash"]["items"]:
        a, b = c["a"], c["b"]
        rows.append(["碰撞候選", c["category"], _label(a), a["global_id"], _label(b), b["global_id"],
                     "／".join(sorted({a["storey"], b["storey"]} - {""})),
                     f"偵測方法：{'＋'.join(c['methods'])}；位置 {c['location_m']} m"])
    for row in rows:
        w.writerow([_cell(v) for v in row] + ["待判斷", "", "", ""])


def _table(head: list[str], rows: list[list]) -> str:
    if not rows:
        return "<p>無。</p>"
    return ("<div class=t><table><tr>" + "".join(f"<th>{escape(h)}</th>" for h in head) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>" for row in rows)
            + "</table></div>")


def html(r: dict) -> str:
    c = r["clash"]
    missing = [[s["name"], _label(f["element"]), f["element"]["storey"], f["reason"], f["element"]["global_id"]]
               for s in r["ids"] for f in s["failures"]]
    parts = [
        f"<h1>IFC 自檢報告</h1><p class=s>{escape(STATUS[r['status']])}</p>",
        f"<p>缺漏資訊 {len(missing)} 筆，碰撞候選 {len(c['items'])} 筆。"
        f"共 {c['elements']} 個構件，其中 {c['with_geometry']} 個有可用幾何。</p>",
        "<h2>未檢查範圍</h2>",
        "<ul>" + "".join(f"<li>{escape(g)}</li>" for g in r["gaps"]) + "</ul>" if r["gaps"] else "<p>無。</p>",
        "<h2>規則結果</h2>", _table(["規則", "結果", "適用構件數", "說明"],
                                [[s["name"], RULE_STATUS[s["status"]], s["applicable"], s["note"]] for s in r["ids"]]),
        "<h2>缺漏資訊</h2>", _table(["規則", "構件", "樓層", "原因（工具原文）", "GlobalId"], missing),
        "<h2>碰撞候選</h2>", _table(["#", "分類", "構件 A", "構件 B", "偵測方法", "位置 (m)"],
                                [[i["no"], i["category"], _label(i["a"]), _label(i["b"]), "＋".join(i["methods"]),
                                  ", ".join(map(str, i["location_m"]))] for i in c["items"]]),
        "<h2>未能完整納入碰撞檢查的構件</h2>",
        _table(["構件", "樓層", "原因", "GlobalId"],
               [[_label(u), u["storey"], u["reason"], u["global_id"]] for u in c["unchecked"]]),
        "<h2>無法做補充取樣檢查的構件組</h2>",
        _table(["構件 A", "構件 B"], [[_label(a), _label(b)] for a, b in c["sampling_unavailable"]]),
        "<h2>限制</h2><ul>" + "".join(f"<li>{escape(x)}</li>" for x in LIMITS) + "</ul>",
        "<h2>來源</h2>", _table(["項目", "內容"], [
            ["IFC", f"{r['source']['file']}（{r['source']['schema']}）"], ["IFC SHA-256", r["source"]["sha256"]],
            ["IDS", r["rules"]["file"]], ["IDS SHA-256", r["rules"]["sha256"]], ["檢查時間（UTC）", r["checked_at"]],
            ["工具版本", "、".join(f"{k} {v}" for k, v in r["tools"].items())]]),
    ]
    css = ("body{font:16px/1.6 system-ui,'Microsoft JhengHei',sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;"
           "color:#1b1b1b;background:#fff}h2{margin-top:2rem;font-size:1.2rem}.s{font-size:1.2rem;font-weight:600}"
           ".t{overflow-x:auto}table{border-collapse:collapse;width:100%}th,td{border:1px solid #ccc;padding:.4rem .6rem;"
           "text-align:left;vertical-align:top;overflow-wrap:anywhere;min-width:3rem}th{background:#f2f2f2}")
    return ("<!DOCTYPE html><html lang=zh-Hant><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>IFC 自檢報告</title><style>{css}</style><body>" + "".join(parts) + "</body></html>")


def write_all(r: dict, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / n for n in ("result.json", "report.html", "review.csv")]
    clash = [p.name for p in paths if p.exists()]
    if clash:
        raise FileExistsError(f"輸出資料夾已有 {'、'.join(clash)}，不覆寫；請改用新的資料夾")
    with open(paths[0], "x", encoding="utf-8") as fh:
        json.dump(r, fh, ensure_ascii=False, indent=2)
    with open(paths[1], "x", encoding="utf-8") as fh:
        fh.write(html(r))
    with open(paths[2], "x", encoding="utf-8-sig", newline="") as fh:
        write_csv(r, fh)
    return paths
