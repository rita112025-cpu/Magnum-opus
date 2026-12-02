"""Full-text search over source spans, always scoped by project (and optionally versions).

SQLite FTS5 'trigram' tokenizer is used because the default unicode61
tokenizer treats a run of CJK characters as one token, so a query like
「灑水頭」 would not match 「灑水頭之安裝高度」. Trigram needs >= 3 characters;
shorter queries (common in Chinese, e.g. 「高度」) fall back to a LIKE scan
within the same project/version filter. Both paths are covered by tests.
"""
from __future__ import annotations


def search(db, project_id: str, query: str, version_ids: list[str] | None = None, limit: int = 100) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    params: list = [project_id]
    vfilter = ""
    if version_ids:
        vfilter = f" AND s.version_id IN ({','.join('?' * len(version_ids))})"
        params += list(version_ids)
    if len(q) >= 3:
        phrase = '"' + q.replace('"', '""') + '"'
        sql = (f"""SELECT s.id, s.version_id, s.text, v.original_name, v.revision FROM span_fts f
                   JOIN source_span s ON s.id = f.span_id JOIN document_version v ON v.id = s.version_id
                   WHERE span_fts MATCH ? AND f.project_id = ? {vfilter.replace('s.version_id', 'f.version_id')}
                   ORDER BY v.import_seq, s.seq LIMIT ?""")
        rows = db.query(sql, (phrase, *params, limit))
        mode = "fts5-trigram"
    else:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql = (f"""SELECT s.id, s.version_id, s.text, v.original_name, v.revision FROM source_span s
                   JOIN document_version v ON v.id = s.version_id
                   WHERE s.project_id = ? {vfilter} AND s.text LIKE ? ESCAPE '\\'
                   ORDER BY v.import_seq, s.seq LIMIT ?""")
        rows = db.query(sql, (*params, f"%{esc}%", limit))
        mode = "like"
    return [{"span_id": r["id"], "version_id": r["version_id"], "text": r["text"], "file": r["original_name"],
             "revision": r["revision"], "mode": mode} for r in rows]
