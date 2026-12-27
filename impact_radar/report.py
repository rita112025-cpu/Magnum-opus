"""Report model shared by the web UI and exporters."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import __version__
from .analysis import effective_requirement_status, open_conflict_requirements, pair_effective_status
from .db import loads, now_iso
from .parsers import is_supported_format
from .review import ReviewState
from .units import DATUM_LABELS

EVAL_LABEL = {
    "does_not_meet": "不符合（候選，待人工確認）",
    "meets": "符合（條文已確認）",
    "undeterminable": "無法判定",
    "not_applicable": "不適用",
    "requirement_removed": "條文已刪除",
}
LINK_LABEL = {
    "A_explicit_id": "A 明確編號對應",
    "B_user_mapping": "B 使用者確認對應",
    "C_text_candidate": "C 文字推導候選（未確認）",
}
REVIEW_LABEL = {"pending": "待確認", "confirmed": "已確認", "rejected": "已否決"}
REQ_STATUS_LABEL = {"confirmed": "已確認", "conflicting": "來源衝突", "needs_review": "待確認",
                    "not_applicable": "已確認不適用"}
CHANGE_LABEL = {"added": "新增", "removed": "刪除", "modified": "修改", "equivalent": "等值改寫"}
PARSE_LABEL = {"parsed": "已解析", "empty": "無內容", "failed": "解析失敗", "unsupported": "不支援格式",
               "pending": "未解析"}
CATEGORY_LABEL = {"conflict": "來源衝突", "missing_evidence": "缺證據", "data_quality": "資料品質", "parse": "解析",
                  "pairing": "版本配對"}
ROLE_LABEL = {"source": "來源", "conflict_source_1": "衝突來源一", "conflict_source_2": "衝突來源二",
              "conflict_source_3": "衝突來源三", "old_source": "舊版來源", "new_source": "新版來源",
              "asset_row": "設備列", "supporting_decision": "支持之會議決議"}
APPLIC_LABEL = {"applies": "條文載明適用", "not_applicable": "條文載明不適用", "unknown": "未載明"}

SYNTHETIC_NOTE = ("本報告由規則式比對產生之「影響候選」，未經人工確認的項目不構成工程結論；"
                  "幾何碰撞與施工可行性不在本工具判定範圍。")


def parse_label(status: str, file_name: str) -> str:
    if status == "unsupported" and is_supported_format(file_name):
        return "未讀取（解析器不可用）"
    return PARSE_LABEL.get(status)


def unread_files(c: sqlite3.Connection, pid: str) -> list[dict]:
    """Files whose content is not part of the results.

    - every imported file that could not be parsed, whatever the reason;
    - files of the latest import job that never got that far (e.g. path not found).
      Only the latest job, so that correcting a path and importing again clears it.
    """
    rows = c.execute("""SELECT original_name, original_path, parse_error FROM document_version
                        WHERE project_id=? AND parse_status IN ('failed','unsupported') ORDER BY import_seq""", (pid,)).fetchall()
    out = [{"file": r["original_name"], "reason": r["parse_error"]} for r in rows]
    seen = {r["original_path"] for r in rows}
    job = c.execute("SELECT * FROM job WHERE project_id=? AND kind='pipeline' ORDER BY rowid DESC LIMIT 1", (pid,)).fetchone()
    if job is None:
        return out
    inputs = loads(job["params_json"], {}).get("inputs", [])
    # While the job is still going, pending files are simply not due yet.
    states = ("failed",) if job["status"] in ("queued", "running") else ("failed", "pending")
    for s in c.execute("SELECT * FROM job_step WHERE job_id=? AND step='ingest' AND outcome IS NULL ORDER BY ord", (job["id"],)):
        path = Path(inputs[int(s["item"])]["path"])
        if s["status"] in states and str(path.resolve()) not in seen:
            seen.add(str(path.resolve()))
            out.append({"file": path.name, "reason": s["error"] or "尚未匯入（工作未完成）"})
    return out


def completeness_note(c: sqlite3.Connection, pid: str) -> str | None:
    n = len(unread_files(c, pid))
    return f"有 {n} 個檔案未讀取，結果不完整" if n else None


def format_locator(span) -> str:
    k = span["locator_kind"]
    if k == "pdf_page_paragraph":
        pp = span["printed_page"] or "未辨識"
        s = f"PDF 實體第 {span['pdf_page']} 頁・第 {span['paragraph']} 段（印刷頁碼：{pp}）"
        if span["line_start"]:
            s += f"・頁內第 {span['line_start']}–{span['line_end']} 行"
        return s
    if k == "text_lines":
        if span["line_start"] == span["line_end"]:
            return f"第 {span['line_start']} 行"
        return f"第 {span['line_start']}–{span['line_end']} 行"
    if k == "docx_paragraph":
        return f"DOCX 第 {span['paragraph']} 段"
    if k == "csv_row":
        return f"CSV 第 {span['csv_row']} 列（標題列為第 1 列）"
    if k == "xlsx_row":
        return f"工作表「{span['sheet']}」儲存格 {span['cell']}"
    if k == "ifc_entity":
        return f"IFC 實體 {span['entity_ref']}"
    if k == "markdown_block":
        return f"轉換後 Markdown 第 {span['line_start']}–{span['line_end']} 行（無原檔頁碼）"
    return k


def source_ref(c: sqlite3.Connection, span_id: str | None) -> dict | None:
    if not span_id:
        return None
    row = c.execute("""SELECT s.*, v.original_name, v.sha256, v.revision, v.doc_code, v.parser_name,
                       v.parser_version, v.kind AS doc_kind FROM source_span s
                       JOIN document_version v ON v.id = s.version_id WHERE s.id=?""", (span_id,)).fetchone()
    if row is None:
        return None
    return {
        "span_id": row["id"], "version_id": row["version_id"], "file": row["original_name"],
        "sha256": row["sha256"], "doc_code": row["doc_code"], "revision": row["revision"], "doc_kind": row["doc_kind"],
        "parser": f"{row['parser_name']} {row['parser_version']}",
        "locator": {k: row[k] for k in ("locator_kind", "pdf_page", "printed_page", "paragraph", "line_start",
                                        "line_end", "sheet", "cell", "csv_row", "timestamp", "entity_ref")},
        "bbox": loads(row["bbox_json"]) if row["bbox_json"] else None,
        "locator_text": format_locator(row), "text": row["text"],
    }


def short_ref(ref: dict | None) -> str:
    if not ref:
        return ""
    if ref.get("doc_kind") in ("asset_table", "meeting"):
        rev = ""
    else:
        rev = f" 版次 {ref['revision']}" if ref.get("revision") else " 版次未載明"
    return f"{ref['file']}{rev}｜{ref['locator_text']}｜SHA-256 {ref['sha256'][:12]}…"


def impact_rows(c: sqlite3.Connection, pid: str, rs: ReviewState | None = None) -> list[dict]:
    rs = rs or ReviewState(c, pid)
    rows = []
    for imp in c.execute("""SELECT i.*, ch.summary, ch.change_type, ch.clause_id, ch.aspects_json,
                            ch.old_requirement_id, ch.new_requirement_id
                            FROM impact i JOIN clause_change ch ON ch.id = i.change_id
                            JOIN asset a ON a.id = i.asset_id
                            WHERE i.project_id=? ORDER BY ch.clause_id, a.row_no, i.id""", (pid,)):
        a = c.execute("SELECT * FROM asset WHERE id=?", (imp["asset_id"],)).fetchone()
        old = c.execute("SELECT span_id FROM requirement WHERE id=?", (imp["old_requirement_id"],)).fetchone() \
            if imp["old_requirement_id"] else None
        new = c.execute("SELECT span_id FROM requirement WHERE id=?", (imp["new_requirement_id"],)).fetchone() \
            if imp["new_requirement_id"] else None
        r = rs.status("impact", imp["id"], {"confirm", "reject"})
        review_status = "pending" if r is None else ("confirmed" if r["action"] == "confirm" else "rejected")
        rows.append({
            "impact_id": imp["id"], "clause_id": imp["clause_id"], "change_type": imp["change_type"],
            "change": imp["summary"], "aspects": loads(imp["aspects_json"], []),
            "old_source": source_ref(c, old["span_id"]) if old else None,
            "new_source": source_ref(c, new["span_id"]) if new else None,
            "asset": {"asset_id": a["id"], "tag": a["asset_tag"], "location": a["location"], "category": a["category"],
                      "height_raw": a["height_raw"], "height_unit_raw": a["height_unit_raw"],
                      "height_unit_source": a["height_unit_source"], "height_mm": a["height_mm"],
                      "height_datum": a["height_datum"], "height_datum_source": a["height_datum_source"],
                      "row_no": a["row_no"], "source_label": a["source_label"]},
            "asset_source": source_ref(c, a["span_id"]),
            "link_type": imp["link_type"], "link_basis": imp["link_basis"],
            "evaluation": imp["evaluation"], "old_evaluation": imp["old_evaluation"],
            "reasons": loads(imp["reasons_json"], []), "missing": loads(imp["missing_json"], []),
            "suggestions": loads(imp["suggestions_json"], []),
            "review_status": review_status,
            "review_seq": r["seq"] if r else None, "review_note": r["note"] if r else None,
        })
    return rows


def issue_rows(c: sqlite3.Connection, pid: str, rs: ReviewState | None = None) -> list[dict]:
    rs = rs or ReviewState(c, pid)
    out = []
    for iss in c.execute("SELECT * FROM issue WHERE project_id=? ORDER BY category, kind, id", (pid,)):
        ev = [dict(role=e["role"], note=e["note"], source=source_ref(c, e["span_id"]))
              for e in c.execute("SELECT * FROM evidence_link WHERE entity_type='issue' AND entity_id=? ORDER BY role",
                                 (iss["id"],))]
        r = rs.status("issue", iss["id"], {"resolve"})
        out.append({"issue_id": iss["id"], "kind": iss["kind"], "category": iss["category"],
                    "subject_type": iss["subject_type"], "subject_id": iss["subject_id"],
                    "message": iss["message"], "details": loads(iss["details_json"], {}),
                    "status": "resolved" if r else "open", "resolution_note": r["note"] if r else None,
                    "resolution_seq": r["seq"] if r else None, "evidence": ev})
    return out


def requirement_rows(c, pid, rs=None) -> list[dict]:
    rs = rs or ReviewState(c, pid)
    oc = open_conflict_requirements(c, pid, rs)
    out = []
    for r in c.execute("""SELECT r.*, v.original_name, v.revision FROM requirement r
                          JOIN document_version v ON v.id=r.version_id WHERE r.project_id=?
                          ORDER BY v.import_seq, r.span_id""", (pid,)):
        out.append({**{k: r[k] for k in r.keys()}, "effective_status": effective_requirement_status(r, rs, oc),
                    "mapped_tags": [m["value"] for m in rs.all("requirement", "map_asset", r["id"])],
                    "mappings": [{"seq": m["seq"], "tag": m["value"]} for m in rs.all("requirement", "map_asset", r["id"])]})
    return out


def build_report(app, pid: str) -> dict:
    db = app.db
    c = db._conn()
    rs = ReviewState(c, pid)
    proj = c.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
    versions = [dict(v) for v in c.execute(
        "SELECT id, kind, original_name, sha256, size_bytes, doc_code, revision, title, parser_name, parser_version, "
        "parse_status, parse_error, import_seq FROM document_version WHERE project_id=? ORDER BY import_seq", (pid,))]
    pairs = []
    for p in c.execute("SELECT * FROM version_pair WHERE project_id=? ORDER BY id", (pid,)):
        pairs.append({"pair_id": p["id"], "old_version_id": p["old_version_id"], "new_version_id": p["new_version_id"],
                      "method": p["method"], "basis": loads(p["basis_json"]), "status": pair_effective_status(p, rs)})
    changes = []
    for ch in c.execute("SELECT * FROM clause_change WHERE project_id=? ORDER BY pair_id, clause_id", (pid,)):
        o = c.execute("SELECT span_id FROM requirement WHERE id=?", (ch["old_requirement_id"],)).fetchone()
        n = c.execute("SELECT span_id FROM requirement WHERE id=?", (ch["new_requirement_id"],)).fetchone()
        changes.append({"change_id": ch["id"], "pair_id": ch["pair_id"], "clause_id": ch["clause_id"],
                        "change_type": ch["change_type"], "aspects": loads(ch["aspects_json"]), "summary": ch["summary"],
                        "old_source": source_ref(c, o["span_id"]) if o else None,
                        "new_source": source_ref(c, n["span_id"]) if n else None})
    decisions = [{"decision_id": d["id"], "kind": d["kind"], "text": d["text"], "speaker": d["speaker"],
                  "owner": d["owner"], "due_date": d["due_date"], "due_raw": d["due_raw"], "timestamp": d["timestamp"],
                  "clause_refs": loads(d["clause_refs_json"]), "source": source_ref(c, d["span_id"])}
                 for d in c.execute("SELECT * FROM decision WHERE project_id=? ORDER BY version_id, span_id", (pid,))]
    reviews = [dict(r) for r in rs.rows]
    return {
        "tool": f"Magnum Opus 工程變更影響雷達 {__version__}",
        "generated_at": now_iso(),
        "project": {"id": proj["id"], "name": proj["name"], "active_asset_version_id": proj["active_asset_version_id"]},
        "note": SYNTHETIC_NOTE,
        "unread_files": unread_files(c, pid), "completeness_note": completeness_note(c, pid),
        "versions": versions, "pairs": pairs, "changes": changes,
        "impacts": impact_rows(c, pid, rs), "issues": issue_rows(c, pid, rs),
        "requirements": [{k: r[k] for k in ("id", "clause_id", "original_name", "revision", "parameter", "comparator",
                                             "value_raw", "unit_raw", "value_mm", "datum", "applicability_status",
                                             "applicability_text", "origin", "effective_status", "mapped_tags")}
                         for r in requirement_rows(c, pid, rs)],
        "meeting_records": decisions, "reviews": reviews,
        "datum_labels": DATUM_LABELS,
    }
