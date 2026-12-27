"""Exporters: JSON (complete), CSV (impacts, UTF-8 BOM for Excel), Markdown, HTML.

All outputs are written under <data>/projects/<project>/exports/<timestamp>/.
"""
from __future__ import annotations

import csv
import html
import json
from datetime import datetime
from pathlib import Path

from .report import (CATEGORY_LABEL, CHANGE_LABEL, EVAL_LABEL, LINK_LABEL, REVIEW_LABEL, ROLE_LABEL, build_report,
                     short_ref)

CSV_COLUMNS = ["條號", "變更類型", "變更內容", "舊版來源", "新版來源", "設備編號", "設備位置", "設備種類",
               "設備高度（原值）", "設備高度單位", "設備高度（mm）", "設備高度基準", "設備來源", "關聯類型", "關聯依據",
               "判定", "舊版判定", "判定理由", "缺少資料", "建議確認事項", "確認狀態", "確認備註", "impact_id"]


def impact_flat(i: dict) -> list[str]:
    a = i["asset"]
    return [i["clause_id"], CHANGE_LABEL.get(i["change_type"], i["change_type"]), i["change"],
            short_ref(i["old_source"]), short_ref(i["new_source"]), a["tag"] or "（無編號）", a["location"] or "",
            a["category"] or "", a["height_raw"] or "", a["height_unit_raw"] or "", a["height_mm"] or "",
            a["height_datum"] or "", short_ref(i["asset_source"]), LINK_LABEL[i["link_type"]], i["link_basis"],
            EVAL_LABEL[i["evaluation"]], EVAL_LABEL.get(i["old_evaluation"], "") if i["old_evaluation"] else "",
            "；".join(i["reasons"]), "；".join(i["missing"]), "；".join(i["suggestions"]),
            REVIEW_LABEL[i["review_status"]], i["review_note"] or "", i["impact_id"]]


def write_json(report: dict, path: Path) -> Path:
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def write_csv(report: dict, path: Path) -> Path:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CSV_COLUMNS)
        for i in report["impacts"]:
            w.writerow([_csv_safe(x) for x in impact_flat(i)])
        if report["completeness_note"]:  # last row, so that the header stays the first row
            w.writerow([f"共 {len(report['impacts'])} 筆；{report['completeness_note']}"])
    return path


def _csv_safe(v: str) -> str:
    # Prevent spreadsheet formula injection from document content.
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v


def _md(v) -> str:
    return ("" if v is None else str(v)).replace("|", "\\|").replace("\n", " ")


def write_md(report: dict, path: Path) -> Path:
    L = [f"# 工程變更影響報告｜{_md(report['project']['name'])}", "",
         f"- 產生工具：{report['tool']}", f"- 產生時間（UTC）：{report['generated_at']}", f"- 說明：{report['note']}", "",
         "## 文件與版次", "", "| 檔名 | 類型 | 文件編號 | 版次 | 解析器 | 狀態 | SHA-256 |", "|---|---|---|---|---|---|---|"]
    for v in report["versions"]:
        L.append(f"| {_md(v['original_name'])} | {v['kind']} | {_md(v['doc_code'] or '—')} | {_md(v['revision'] or '未載明')} | "
                 f"{_md(v['parser_name'])} {_md(v['parser_version'])} | {v['parse_status']} | `{v['sha256']}` |")
    L += ["", "## 條文差異", ""]
    for ch in report["changes"]:
        L.append(f"- **{CHANGE_LABEL[ch['change_type']]}** {_md(ch['summary'])}")
        if ch["old_source"]:
            L.append(f"  - 舊：{_md(short_ref(ch['old_source']))}　原文：{_md(ch['old_source']['text'])}")
        if ch["new_source"]:
            L.append(f"  - 新：{_md(short_ref(ch['new_source']))}　原文：{_md(ch['new_source']['text'])}")
    L += ["", "## 受影響設備候選", ""]
    if report["completeness_note"]:
        L += [f"共 {len(report['impacts'])} 筆。**{report['completeness_note']}**：", ""]
        L += [f"- {_md(u['file'])}：{_md(u['reason'])}" for u in report["unread_files"]] + [""]
    for i in report["impacts"]:
        a = i["asset"]
        L += [f"### {_md(i['clause_id'])} × {_md(a['tag'] or '（無編號）')}　{EVAL_LABEL[i['evaluation']]}　［{REVIEW_LABEL[i['review_status']]}］",
              f"- 變更內容：{_md(i['change'])}",
              f"- 舊版來源：{_md(short_ref(i['old_source'])) or '—'}",
              f"- 新版來源：{_md(short_ref(i['new_source'])) or '—'}",
              f"- 設備：{_md(a['tag'])}／{_md(a['location'])}／{_md(a['category'])}；高度原值 {_md(a['height_raw'])} {_md(a['height_unit_raw'])}；基準 {_md(a['height_datum'] or '未提供')}",
              f"- 設備來源：{_md(short_ref(i['asset_source']))}",
              f"- 關聯依據：{LINK_LABEL[i['link_type']]}－{_md(i['link_basis'])}",
              f"- 判定理由：{_md('；'.join(i['reasons'])) or '—'}",
              f"- 缺少資料：{_md('；'.join(i['missing'])) or '—'}",
              f"- 建議確認事項：{_md('；'.join(i['suggestions'])) or '—'}", ""]
    L += ["## 衝突與缺證據", ""]
    for s in report["issues"]:
        L.append(f"- [{'已處理' if s['status'] == 'resolved' else '未處理'}] ({CATEGORY_LABEL.get(s['category'], s['category'])}／{s['kind']}) {_md(s['message'])}")
        for e in s["evidence"]:
            if e["source"]:
                L.append(f"  - {ROLE_LABEL.get(e['role'], e['role'])}：{_md(short_ref(e['source']))}　原文：{_md(e['source']['text'])}")
    L += ["", "## 會議紀錄抽取（原文片段）", ""]
    kind_label = {"decision": "決議", "action_item": "待辦", "open_question": "未決問題"}
    for d in report["meeting_records"]:
        L.append(f"- {kind_label[d['kind']]}：{_md(d['text'])}（負責人：{_md(d['owner'] or '未提及')}；期限：{_md(d['due_date'] or d['due_raw'] or '未提及')}；"
                 f"時間戳：{_md(d['timestamp'] or '無')}；來源：{_md(short_ref(d['source']))}）")
    L += ["", "## 人工確認與撤回紀錄", "", "| # | 對象 | 動作 | 值 | 備註 | 撤回 # | 時間 |", "|---|---|---|---|---|---|---|"]
    for r in report["reviews"]:
        L.append(f"| {r['seq']} | {r['entity_type']}:{_md(r['entity_id'])} | {r['action']} | {_md(r['value'])} | {_md(r['note'])} | "
                 f"{r['revokes_seq'] or ''} | {r['created_at']} |")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path


def write_html(report: dict, path: Path) -> Path:
    e = html.escape
    rows = []
    for i in report["impacts"]:
        a = i["asset"]
        rows.append("<tr>" + "".join(f"<td>{e(str(x))}</td>" for x in [
            i["clause_id"], i["change"], short_ref(i["old_source"]), short_ref(i["new_source"]),
            f"{a['tag'] or '（無編號）'} {a['location'] or ''} {a['category'] or ''}",
            f"{LINK_LABEL[i['link_type']]}：{i['link_basis']}", EVAL_LABEL[i["evaluation"]],
            "；".join(i["missing"]) or "—", "；".join(i["suggestions"]) or "—", REVIEW_LABEL[i["review_status"]]]) + "</tr>")
    issues = "".join(f"<li>[{'已處理' if s['status'] == 'resolved' else '未處理'}] {e(s['message'])}"
                     + "".join(f"<br><small>{e(ROLE_LABEL.get(x['role'], x['role']))}：{e(short_ref(x['source']))}｜{e(x['source']['text'])}</small>"
                               for x in s["evidence"] if x["source"]) + "</li>" for s in report["issues"])
    unread = ""
    if report["completeness_note"]:
        unread = (f'<div class="note"><b>{e(report["completeness_note"])}</b><ul>'
                  + "".join(f"<li>{e(u['file'])}：{e(str(u['reason']))}</li>" for u in report["unread_files"]) + "</ul></div>")
    doc = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>工程變更影響報告｜{e(report['project']['name'])}</title>
<style>body{{font-family:"Microsoft JhengHei","Noto Sans TC",sans-serif;margin:24px;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border:1px solid #bbb;padding:4px;vertical-align:top}}
th{{background:#eee}}.note{{background:#fff7d6;padding:8px;border:1px solid #e0c96b}}</style></head><body>
<h1>工程變更影響報告｜{e(report['project']['name'])}</h1>
<p class="note">{e(report['note'])}</p>
<p>產生工具：{e(report['tool'])}；產生時間（UTC）：{e(report['generated_at'])}</p>
<h2>受影響設備候選（{len(report['impacts'])}）</h2>{unread}
<table><tr><th>條號</th><th>變更內容</th><th>舊版來源</th><th>新版來源</th><th>設備</th><th>關聯依據</th><th>判定</th>
<th>缺少資料</th><th>建議確認事項</th><th>確認狀態</th></tr>{''.join(rows)}</table>
<h2>衝突與缺證據（{len(report['issues'])}）</h2><ul>{issues}</ul>
</body></html>"""
    path.write_text(doc, encoding="utf-8")
    return path


def export_all(app, pid: str, out_dir: str | None = None) -> list[Path]:
    report = build_report(app, pid)
    base = Path(out_dir) if out_dir else app.project_dir(pid) / "exports" / datetime.now().strftime("%Y%m%d-%H%M%S")
    base.mkdir(parents=True, exist_ok=True)
    return [write_json(report, base / "report.json"), write_csv(report, base / "impacts.csv"),
            write_md(report, base / "report.md"), write_html(report, base / "report.html")]
