"""Application core: data directory, projects, and file ingest."""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import EXTRACTOR_VERSION
from .db import Database, dumps, now_iso
from .extract import doc_metadata, extract_meeting, extract_requirements
from .ids import make_id, sha256_file
from .logging_setup import setup_logging
from .parsers import ParseResult, is_supported_format, parse_file

log = logging.getLogger("impact_radar")

KINDS = ("requirement", "meeting", "asset_table")


def default_data_root() -> Path:
    env = os.environ.get("IMPACT_RADAR_DATA")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data"


class InputError(Exception):
    """Bad user input (not retryable)."""


@dataclass
class IngestOutcome:
    version_id: str
    outcome: str        # imported | duplicate | reparsed
    parse_status: str
    error: str | None = None


class App:
    def __init__(self, data_root: Path | str | None = None):
        self.data_root = Path(data_root) if data_root else default_data_root()
        self.data_root.mkdir(parents=True, exist_ok=True)
        setup_logging(self.data_root / "logs")
        self.db = Database(self.data_root / "radar.db")

    # ------------------------------------------------------------ projects
    def project_dir(self, project_id: str) -> Path:
        d = self.data_root / "projects" / project_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def create_project(self, name: str) -> str:
        name = name.strip()
        if not name:
            raise InputError("專案名稱不可空白")
        pid = make_id("prj", name)
        with self.db.connect() as c:
            c.execute("INSERT OR IGNORE INTO project(id, name, created_at) VALUES (?,?,?)",
                      (pid, name, now_iso()))
        self.project_dir(pid)
        return pid

    def project_by_name(self, name: str) -> str | None:
        r = self.db.one("SELECT id FROM project WHERE name=?", (name,))
        return r["id"] if r else None

    # ------------------------------------------------------------ ingest
    def ingest(self, project_id: str, path: str, kind: str, mapping: dict | None = None,
               timeout_s: float = 120.0) -> IngestOutcome:
        if kind not in KINDS:
            raise InputError(f"未知的文件類型：{kind}")
        src = Path(path)
        if not src.is_file():
            raise InputError(f"找不到檔案或不是一般檔案：{src.name}")
        sha = sha256_file(src)
        vid = make_id("ver", project_id, sha)
        existing = self.db.one("SELECT * FROM document_version WHERE id=?", (vid,))
        final = ("parsed", "empty") if is_supported_format(src.name) else ("parsed", "empty", "unsupported")
        if existing and existing["parse_status"] in final:
            if kind == "asset_table" and mapping and not self.db.one(
                    "SELECT 1 FROM asset_mapping WHERE version_id=?", (vid,)):
                from .assets import apply_mapping
                apply_mapping(self, project_id, vid, mapping)
            return IngestOutcome(vid, "duplicate", existing["parse_status"])

        blob = self._store_blob(project_id, src, sha)
        result = parse_file(str(blob), timeout_s=timeout_s)
        with self.db.connect() as c:
            self._write_version(c, project_id, vid, kind, src, blob, sha, result, existing)
        if kind == "asset_table" and result.status == "parsed" and mapping:
            from .assets import apply_mapping
            apply_mapping(self, project_id, vid, mapping)
        elif kind == "asset_table" and result.status == "parsed":
            with self.db.connect() as c:
                add_issue(c, project_id, "ingest", "mapping_required", "missing_evidence", "version", vid,
                          "設備表尚未設定欄位對應，未建立設備資料", {"header": result.meta.get("header")})
        log.info("ingest version=%s kind=%s status=%s spans=%d", vid, kind, result.status, len(result.spans))
        return IngestOutcome(vid, "reparsed" if existing else "imported", result.status, result.error)

    def _store_blob(self, project_id: str, src: Path, sha: str) -> Path:
        """Copy (never move) the source into the content-addressed store."""
        blobs = self.project_dir(project_id) / "blobs"
        blobs.mkdir(exist_ok=True)
        dest = blobs / f"{sha}{src.suffix.lower()}"
        if not dest.exists():
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            shutil.copyfile(src, tmp)
            if sha256_file(tmp) != sha:
                tmp.unlink(missing_ok=True)
                raise InputError("複製過程中檔案內容改變，請重新匯入")
            os.replace(tmp, dest)
            try:
                os.chmod(dest, 0o444)
            except OSError:
                pass
        return dest

    def _write_version(self, c: sqlite3.Connection, project_id, vid, kind, src: Path, blob: Path,
                       sha, result: ParseResult, existing) -> None:
        if existing:
            _delete_version_derived(c, vid)
            seq = existing["import_seq"]
        else:
            seq = (c.execute("SELECT COALESCE(MAX(import_seq),0)+1 FROM document_version WHERE project_id=?",
                             (project_id,)).fetchone()[0])
        span_rows = []
        for i, s in enumerate(result.spans, start=1):
            sid = make_id("spn", vid, i)
            span_rows.append({"id": sid, **s.as_dict()})
        meta = doc_metadata(span_rows) if kind != "asset_table" else {"doc_code": None, "revision": None, "title": None}
        c.execute(
            """INSERT OR REPLACE INTO document_version(id, project_id, document_id, kind, sha256, size_bytes,
               original_name, original_path, blob_path, import_seq, imported_at, doc_code, revision, title,
               encoding, parser_name, parser_version, parse_status, parse_error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (vid, project_id, None, kind, sha, blob.stat().st_size, src.name, str(src.resolve()),
             str(blob), seq, existing["imported_at"] if existing else now_iso(), meta["doc_code"],
             meta["revision"], meta["title"], result.meta.get("encoding"), result.parser_name,
             result.parser_version, result.status, result.error))
        for seq_no, s in enumerate(span_rows, start=1):
            c.execute(
                """INSERT INTO source_span(id, project_id, version_id, seq, text, locator_kind, pdf_page,
                   printed_page, paragraph, line_start, line_end, sheet, cell, csv_row, timestamp, bbox_json,
                   entity_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (s["id"], project_id, vid, seq_no, s["text"], s["locator_kind"], s["pdf_page"],
                 s["printed_page"], s["paragraph"], s["line_start"], s["line_end"], s["sheet"], s["cell"],
                 s["csv_row"], s["timestamp"], dumps(s["bbox"]) if s["bbox"] else None, s["entity_ref"]))
            c.execute("INSERT INTO span_fts(text, span_id, version_id, project_id) VALUES (?,?,?,?)",
                      (s["text"], s["id"], vid, project_id))
        if result.status in ("failed", "unsupported"):
            what = ("解析失敗" if result.status == "failed" else
                    f"未讀取「{src.name}」" if is_supported_format(src.name) else "不支援的格式")
            add_issue(c, project_id, "ingest", f"parse_{result.status}", "parse", "version", vid,
                      f"{what}：{result.error}",
                      {"parser": result.parser_name, "file": src.name})
            return
        if result.status == "empty":
            add_issue(c, project_id, "ingest", "empty_document", "missing_evidence", "version", vid,
                      "檔案已成功讀取但沒有可用文字內容" + (f"（{result.meta['note']}）" if result.meta.get("note") else ""),
                      {"file": src.name})
            return
        if kind == "requirement":
            self._write_requirements(c, project_id, vid, span_rows, meta)
        elif kind == "meeting":
            for rec in extract_meeting(span_rows):
                did = make_id("dec", vid, rec.span_id, rec.kind)
                c.execute(
                    """INSERT OR REPLACE INTO decision(id, project_id, version_id, span_id, kind, text, speaker, owner,
                       due_date, due_raw, timestamp, clause_refs_json, quantities_json)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (did, project_id, vid, rec.span_id, rec.kind, rec.text, rec.speaker, rec.owner,
                     rec.due_date, rec.due_raw, rec.timestamp, dumps(rec.clause_refs), dumps(rec.quantities)))
                add_evidence(c, project_id, "ingest", "decision", did, rec.span_id, "source")
                if rec.kind == "action_item" and rec.due_raw and rec.due_date is None:
                    add_issue(c, project_id, "ingest", "due_date_incomplete", "missing_evidence", "decision", did,
                              f"期限「{rec.due_raw}」未包含完整年月日，未轉為日期", {})

    def _write_requirements(self, c, project_id, vid, span_rows, meta) -> None:
        if not meta["revision"]:
            add_issue(c, project_id, "ingest", "missing_revision", "missing_evidence", "version", vid,
                      "文件內容中找不到版次，無法自動排序版本，且不自動判定符合", {})
        reqs = extract_requirements(span_rows)
        rev = f"（版次 {meta['revision']}）" if meta["revision"] else "（版次未載明）"
        if not reqs:
            add_issue(c, project_id, "ingest", "no_clauses", "missing_evidence", "version", vid,
                      "未偵測到條號（例如 3.2.1 或 第 5 條），無法逐條比對", {})
        for r in reqs:
            rid = make_id("req", vid, r.clause_id, r.span_ids[0])
            c.execute(
                """INSERT OR REPLACE INTO requirement(id, project_id, version_id, span_id, span_ids_json, clause_id,
                   text, parameter, comparator, obligation, value_raw, unit_raw, value_mm, datum, datum_raw,
                   quantities_json, height_value_count, asset_tags_json, applicability_status, applicability_text,
                   status, origin, extractor_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, project_id, vid, r.span_ids[0], dumps(r.span_ids), r.clause_id, r.text, r.parameter,
                 r.comparator, r.obligation, r.value_raw, r.unit_raw, r.value_mm, r.datum, r.datum_raw,
                 dumps(r.quantities), r.height_quantity_count, dumps(r.asset_tags), r.applicability_status, r.applicability_text,
                 "needs_review", "rule", EXTRACTOR_VERSION))
            for sid in r.span_ids:
                add_evidence(c, project_id, "ingest", "requirement", rid, sid, "source")
            if r.parameter == "height":
                if r.value_raw and not r.unit_raw:
                    add_issue(c, project_id, "ingest", "missing_unit", "missing_evidence", "requirement", rid,
                              f"條文 {r.clause_id}{rev} 高度數值「{r.value_raw}」未標示單位", {}, span_id=r.span_ids[0])
                if r.datum is None:
                    add_issue(c, project_id, "ingest", "missing_datum", "missing_evidence", "requirement", rid,
                              f"條文 {r.clause_id}{rev} 未標示高度基準（FFL／絕對標高／相對偏移）"
                              + ("；出現多種基準：" + r.datum_raw if r.datum_ambiguous else ""),
                              {}, span_id=r.span_ids[0])
                if r.height_quantity_count > 1:
                    add_issue(c, project_id, "ingest", "multiple_values", "missing_evidence", "requirement", rid,
                              f"條文 {r.clause_id}{rev} 含多個高度數值，第一版不自動判定", {}, span_id=r.span_ids[0])


def _delete_version_derived(c: sqlite3.Connection, vid: str) -> None:
    subjects = [vid] + [r[0] for t in ("requirement", "decision", "asset")
                        for r in c.execute(f"SELECT id FROM {t} WHERE version_id=?", (vid,))]
    for sid in subjects:
        c.execute("DELETE FROM evidence_link WHERE stage='ingest' AND entity_id IN "
                  "(SELECT id FROM issue WHERE stage='ingest' AND subject_id=?)", (sid,))
        c.execute("DELETE FROM issue WHERE stage='ingest' AND subject_id=?", (sid,))
    for table, col in (("requirement", "version_id"), ("decision", "version_id"), ("asset", "version_id"),
                       ("asset_mapping", "version_id")):
        c.execute(f"DELETE FROM {table} WHERE {col}=?", (vid,))
    c.execute("DELETE FROM span_fts WHERE version_id=?", (vid,))
    c.execute("DELETE FROM evidence_link WHERE stage='ingest' AND span_id IN (SELECT id FROM source_span WHERE version_id=?)", (vid,))
    c.execute("DELETE FROM source_span WHERE version_id=?", (vid,))


def add_issue(c: sqlite3.Connection, project_id: str, stage: str, kind: str, category: str,
              subject_type: str, subject_id: str, message: str, details: dict,
              span_id: str | None = None, discriminator: str = "") -> str:
    iid = make_id("iss", project_id, kind, subject_type, subject_id, discriminator)
    c.execute("""INSERT OR REPLACE INTO issue(id, project_id, stage, kind, category, subject_type, subject_id,
                 message, details_json) VALUES (?,?,?,?,?,?,?,?,?)""",
              (iid, project_id, stage, kind, category, subject_type, subject_id, message, dumps(details)))
    if span_id:
        add_evidence(c, project_id, stage, "issue", iid, span_id, "source")
    return iid


def add_evidence(c: sqlite3.Connection, project_id: str, stage: str, entity_type: str, entity_id: str,
                 span_id: str, role: str, note: str | None = None) -> None:
    eid = make_id("evd", entity_type, entity_id, span_id, role)
    c.execute("""INSERT OR REPLACE INTO evidence_link(id, project_id, entity_type, entity_id, span_id, role,
                 stage, note) VALUES (?,?,?,?,?,?,?,?)""",
              (eid, project_id, entity_type, entity_id, span_id, role, stage, note))
