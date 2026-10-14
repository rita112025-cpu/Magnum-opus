"""Append-only human review log and effective-state resolution.

Rows are never updated or deleted. A revocation is a new row pointing to the
revoked row (`revokes_seq`). Effective state = latest non-revoked row.
Only this module writes reviews, and only on an explicit human request
(web form / CLI); no automated path (rules, LLM) calls `add_review`.
"""
from __future__ import annotations

import sqlite3

from .db import now_iso

ALLOWED = {
    "impact": {"confirm", "reject"},
    "requirement": {"confirm", "not_applicable", "map_asset"},
    "pair": {"confirm", "reject", "create"},
    "issue": {"resolve"},
}


class ReviewError(ValueError):
    pass


def add_review(c: sqlite3.Connection, project_id: str, entity_type: str, entity_id: str, action: str,
               value: str | None = None, note: str | None = None, reviewer: str | None = None) -> int:
    if action == "revoke":
        raise ReviewError("請使用 revoke_review")
    if action not in ALLOWED.get(entity_type, set()):
        raise ReviewError(f"不允許的審查動作：{entity_type}/{action}")
    if entity_type == "issue" and action == "resolve" and not (note and note.strip()):
        raise ReviewError("解決衝突或缺證據事項時必須填寫說明（採用哪個來源、依據為何）")
    if entity_type == "requirement" and action == "map_asset" and not (value and value.strip()):
        raise ReviewError("建立對應時必須指定設備編號")
    cur = c.execute(
        """INSERT INTO review(project_id, entity_type, entity_id, action, value, note, reviewer, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (project_id, entity_type, entity_id, action, value, note, reviewer, now_iso()))
    return cur.lastrowid


def revoke_review(c: sqlite3.Connection, project_id: str, seq: int, note: str | None = None,
                  reviewer: str | None = None) -> int:
    row = c.execute("SELECT * FROM review WHERE seq=? AND project_id=?", (seq, project_id)).fetchone()
    if row is None or row["action"] == "revoke":
        raise ReviewError("找不到可撤回的審查紀錄")
    if c.execute("SELECT 1 FROM review WHERE revokes_seq=?", (seq,)).fetchone():
        raise ReviewError("此紀錄已撤回")
    cur = c.execute(
        """INSERT INTO review(project_id, entity_type, entity_id, action, value, note, reviewer, revokes_seq,
           created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
        (project_id, row["entity_type"], row["entity_id"], "revoke", row["value"], note, reviewer, seq, now_iso()))
    return cur.lastrowid


class ReviewState:
    """Snapshot of effective review state for one project."""

    def __init__(self, c: sqlite3.Connection, project_id: str):
        rows = list(c.execute("SELECT * FROM review WHERE project_id=? ORDER BY seq", (project_id,)))
        revoked = {r["revokes_seq"] for r in rows if r["action"] == "revoke"}
        self.rows = rows
        self.effective = [r for r in rows if r["action"] != "revoke" and r["seq"] not in revoked]

    def status(self, entity_type: str, entity_id: str, actions: set[str] | None = None):
        last = None
        for r in self.effective:
            if r["entity_type"] == entity_type and r["entity_id"] == entity_id and (
                    actions is None or r["action"] in actions):
                last = r
        return last

    def all(self, entity_type: str, action: str, entity_id: str | None = None):
        return [r for r in self.effective if r["entity_type"] == entity_type and r["action"] == action
                and (entity_id is None or r["entity_id"] == entity_id)]
