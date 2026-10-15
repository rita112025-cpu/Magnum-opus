"""SQLite storage. Single file per data directory, WAL mode, stdlib only."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS project (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    active_asset_version_id TEXT,
    created_at TEXT NOT NULL
);

-- Logical document (a family of versions). Assigned by version pairing.
CREATE TABLE IF NOT EXISTS document (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(id),
    kind TEXT NOT NULL,              -- requirement | meeting | asset_table
    doc_code TEXT,                   -- from document content, never from filename
    title TEXT,
    created_at TEXT NOT NULL
);

-- One immutable imported content (identified by SHA-256 within a project).
CREATE TABLE IF NOT EXISTS document_version (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(id),
    document_id TEXT REFERENCES document(id),
    kind TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    original_name TEXT NOT NULL,
    original_path TEXT NOT NULL,
    blob_path TEXT NOT NULL,
    import_seq INTEGER NOT NULL,
    imported_at TEXT NOT NULL,
    doc_code TEXT,
    revision TEXT,
    title TEXT,
    encoding TEXT,
    parser_name TEXT,
    parser_version TEXT,
    parse_status TEXT NOT NULL DEFAULT 'pending', -- pending|parsed|empty|failed|unsupported
    parse_error TEXT,
    UNIQUE (project_id, sha256)
);

CREATE TABLE IF NOT EXISTS source_span (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL REFERENCES document_version(id),
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    locator_kind TEXT NOT NULL,      -- text_lines|pdf_page_paragraph|docx_paragraph|csv_row|xlsx_cell|markdown_block|ifc_entity
    pdf_page INTEGER,                -- physical (1-based) page index in the PDF file
    printed_page TEXT,               -- only when the file declares page labels; else NULL
    paragraph INTEGER,
    line_start INTEGER,
    line_end INTEGER,
    sheet TEXT,
    cell TEXT,
    csv_row INTEGER,
    timestamp TEXT,                  -- meeting transcript timestamp, as written
    bbox_json TEXT,                  -- only when the parser provided coordinates
    entity_ref TEXT
);
CREATE INDEX IF NOT EXISTS ix_span_version ON source_span(version_id, seq);

CREATE VIRTUAL TABLE IF NOT EXISTS span_fts USING fts5(
    text, span_id UNINDEXED, version_id UNINDEXED, project_id UNINDEXED,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS requirement (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    span_ids_json TEXT NOT NULL,
    clause_id TEXT,
    text TEXT NOT NULL,
    parameter TEXT,                  -- height | other | NULL
    comparator TEXT,                 -- eq | min | max | NULL
    obligation TEXT,                 -- mandatory | advisory | candidate | NULL
    value_raw TEXT,
    unit_raw TEXT,
    value_mm TEXT,                   -- normalized decimal string (mm); NULL if not derivable
    datum TEXT,                      -- FFL | ABS | REL | NULL
    datum_raw TEXT,
    quantities_json TEXT NOT NULL,
    height_value_count INTEGER NOT NULL DEFAULT 0,
    asset_tags_json TEXT NOT NULL,
    applicability_status TEXT NOT NULL, -- applies | not_applicable | unknown
    applicability_text TEXT,
    status TEXT NOT NULL,            -- confirmed | conflicting | needs_review | not_applicable (auto part)
    origin TEXT NOT NULL,            -- rule | llm_candidate
    extractor_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_req_version ON requirement(version_id, clause_id);

CREATE TABLE IF NOT EXISTS version_pair (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    old_version_id TEXT NOT NULL,
    new_version_id TEXT NOT NULL,
    method TEXT NOT NULL,            -- doc_code_revision | content_similarity
    basis_json TEXT NOT NULL,
    auto_status TEXT NOT NULL,       -- confirmed | proposed
    UNIQUE (project_id, old_version_id, new_version_id)
);

CREATE TABLE IF NOT EXISTS clause_change (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    pair_id TEXT NOT NULL,
    clause_id TEXT NOT NULL,
    change_type TEXT NOT NULL,       -- added | removed | modified | equivalent
    aspects_json TEXT NOT NULL,
    old_requirement_id TEXT,
    new_requirement_id TEXT,
    summary TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    row_no INTEGER NOT NULL,
    source_label TEXT NOT NULL,      -- human-readable locator, e.g. 設備表第 5 列 / IFC 實體 #12 ...
    asset_tag TEXT,
    location TEXT,
    category TEXT,
    size_raw TEXT,
    height_raw TEXT,
    height_unit_raw TEXT,
    height_unit_source TEXT,         -- column | inline | user_declared | NULL
    height_mm TEXT,
    height_datum TEXT,
    height_datum_raw TEXT,
    height_datum_source TEXT,
    extra_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_asset_tag ON asset(version_id, asset_tag);

CREATE TABLE IF NOT EXISTS asset_mapping (
    version_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    mapping_json TEXT NOT NULL
);

-- Records extracted from meetings. kind: decision | action_item | open_question
CREATE TABLE IF NOT EXISTS decision (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    speaker TEXT,
    owner TEXT,
    due_date TEXT,
    due_raw TEXT,
    timestamp TEXT,
    clause_refs_json TEXT NOT NULL,
    quantities_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS impact (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    change_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    link_type TEXT NOT NULL,         -- A_explicit_id | B_user_mapping | C_text_candidate
    link_basis TEXT NOT NULL,
    evaluation TEXT NOT NULL,        -- does_not_meet | meets | undeterminable | not_applicable | requirement_removed
    old_evaluation TEXT,
    reasons_json TEXT NOT NULL,
    missing_json TEXT NOT NULL,
    suggestions_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS issue (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    stage TEXT NOT NULL,             -- ingest | analysis (analysis rows are re-derived)
    kind TEXT NOT NULL,
    category TEXT NOT NULL,          -- conflict | missing_evidence | parse | data_quality | pairing
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_link (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    role TEXT NOT NULL,
    stage TEXT NOT NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS ix_evidence_entity ON evidence_link(entity_type, entity_id);

-- Append-only human review log. Never updated or deleted; revocation is a new row.
CREATE TABLE IF NOT EXISTS review (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,       -- impact | requirement | pair | issue | mapping
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,            -- confirm | reject | not_applicable | resolve | map_asset | revoke
    value TEXT,
    note TEXT,
    reviewer TEXT,
    revokes_seq INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL,
    status TEXT NOT NULL,            -- queued|running|succeeded|partial|failed|cancelled|interrupted|timed_out
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    timeout_s REAL NOT NULL,
    max_retries INTEGER NOT NULL,
    error TEXT
);

CREATE TABLE IF NOT EXISTS job_step (
    job_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    step TEXT NOT NULL,
    item TEXT NOT NULL,
    status TEXT NOT NULL,            -- pending | running | done | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    outcome TEXT,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (job_id, step, item)
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    """Thread-safe-ish wrapper: one sqlite connection per thread."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        conn = self._conn()
        conn.executescript(SCHEMA)  # executescript manages its own transaction
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            self._local.conn = conn
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside an IMMEDIATE transaction (commit/rollback)."""
        conn = self._conn()
        if conn.in_transaction:  # nested use joins the outer transaction
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return list(self._conn().execute(sql, params))

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self._conn().execute(sql, params).fetchone()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None:
        return default
    return json.loads(text)
