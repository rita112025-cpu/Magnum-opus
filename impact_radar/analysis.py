"""Derived analysis: version pairing, clause diff, conflicts and impact candidates.

Everything here is recomputed from (imported versions + human review log),
deterministically, inside one transaction. Running it twice yields identical
rows, which is what makes interrupted jobs safely resumable.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from decimal import Decimal
from itertools import combinations

from .app import add_evidence, add_issue
from .db import dumps, loads
from .ids import make_id
from .review import ReviewState
from .units import DATUM_LABELS

COMPARATOR_LABEL = {"eq": "應為", "min": "不低於", "max": "不高於", None: "（未明確）"}


# ================================================================== pairing
def rev_key(rev: str | None):
    if not rev:
        return None
    r = rev.strip()
    if r.isdigit():
        return ("num", int(r))
    if m := re.fullmatch(r"(?i)r(?:ev)?\.?(\d+)", r):
        return ("num", int(m.group(1)))
    if re.fullmatch(r"[A-Za-z]", r):
        return ("alpha", r.upper())
    return None


def compute_pairs(c: sqlite3.Connection, pid: str, rs: ReviewState) -> list[sqlite3.Row]:
    c.execute("DELETE FROM version_pair WHERE project_id=?", (pid,))
    c.execute("UPDATE document_version SET document_id=NULL WHERE project_id=?", (pid,))
    c.execute("DELETE FROM document WHERE project_id=?", (pid,))
    versions = list(c.execute(
        "SELECT * FROM document_version WHERE project_id=? AND kind='requirement' AND parse_status='parsed' "
        "ORDER BY import_seq", (pid,)))
    clauses = {v["id"]: {r[0] for r in c.execute(
        "SELECT clause_id FROM requirement WHERE version_id=? AND clause_id IS NOT NULL", (v["id"],))}
        for v in versions}

    def insert_pair(old, new, method, basis, auto_status):
        pair_id = make_id("pair", pid, old["id"], new["id"])
        c.execute("""INSERT OR REPLACE INTO version_pair(id, project_id, old_version_id, new_version_id, method,
                     basis_json, auto_status) VALUES (?,?,?,?,?,?,?)""",
                  (pair_id, pid, old["id"], new["id"], method, dumps(basis), auto_status))
        return pair_id

    by_code: dict[str, list] = defaultdict(list)
    no_code = []
    for v in versions:
        (by_code[v["doc_code"]] if v["doc_code"] else no_code).append(v)

    for code, vs in by_code.items():
        doc_id = make_id("doc", pid, code)
        c.execute("INSERT INTO document(id, project_id, kind, doc_code, title, created_at) VALUES (?,?,?,?,?,?)",
                  (doc_id, pid, "requirement", code, vs[-1]["title"], vs[0]["imported_at"]))
        for v in vs:
            c.execute("UPDATE document_version SET document_id=? WHERE id=?", (doc_id, v["id"]))
        if len(vs) < 2:
            continue
        revs = defaultdict(list)
        for v in vs:
            revs[v["revision"]].append(v)
        for rev, same in revs.items():
            if rev and len(same) > 1:
                add_issue(c, pid, "analysis", "same_revision_different_content", "conflict", "document", doc_id,
                          f"文件 {code} 版次 {rev} 有 {len(same)} 個內容不同的檔案，保留全部，需人工確認",
                          {"versions": [s["id"] for s in same], "files": [s["original_name"] for s in same]},
                          discriminator=rev)
        keys = [rev_key(v["revision"]) for v in vs]
        orderable = (all(keys) and len({k[0] for k in keys}) == 1 and len(set(keys)) == len(keys))
        if orderable:
            ordered = [v for _, v in sorted(zip(keys, vs), key=lambda kv: kv[0])]
            for old, new in zip(ordered, ordered[1:]):
                insert_pair(old, new, "doc_code_revision", {
                    "rule": "文件內容中的文件編號相同，且版次可明確排序",
                    "doc_code": code, "old_revision": old["revision"], "new_revision": new["revision"],
                    "shared_clauses": len(clauses[old["id"]] & clauses[new["id"]])}, "confirmed")
        else:
            for old, new in zip(vs, vs[1:]):
                pair_id = insert_pair(old, new, "doc_code_unordered", {
                    "rule": "文件編號相同，但版次缺漏、重複或無法排序；新舊方向依匯入順序暫定",
                    "doc_code": code, "old_revision": old["revision"], "new_revision": new["revision"],
                    "shared_clauses": len(clauses[old["id"]] & clauses[new["id"]])}, "proposed")
                add_issue(c, pid, "analysis", "pairing_needs_confirmation", "pairing", "pair", pair_id,
                          f"文件 {code} 的版次無法自動排序，配對需人工確認", {})

    for v in no_code:
        c.execute("INSERT INTO document(id, project_id, kind, doc_code, title, created_at) VALUES (?,?,?,?,?,?)",
                  (make_id("doc", pid, v["id"]), pid, "requirement", None, v["title"], v["imported_at"]))
        c.execute("UPDATE document_version SET document_id=? WHERE id=?", (make_id("doc", pid, v["id"]), v["id"]))
    for a, b in combinations(no_code, 2):
        ca, cb = clauses[a["id"]], clauses[b["id"]]
        shared, union = len(ca & cb), len(ca | cb)
        if shared >= 3 and shared * 2 >= union:
            pair_id = insert_pair(a, b, "content_similarity", {
                "rule": "文件無文件編號；依條號重疊程度提出候選，需人工確認",
                "shared_clauses": shared, "union_clauses": union,
                "same_title": bool(a["title"] and a["title"] == b["title"]),
                "direction": "新舊方向依匯入順序暫定"}, "proposed")
            add_issue(c, pid, "analysis", "pairing_needs_confirmation", "pairing", "pair", pair_id,
                      "模糊配對（無文件編號），需人工確認是否為同一文件的新舊版", {})

    for r in rs.all("pair", "create"):
        old_id, new_id = (r["value"] or "|").split("|", 1)
        old = c.execute("SELECT * FROM document_version WHERE id=? AND project_id=?", (old_id, pid)).fetchone()
        new = c.execute("SELECT * FROM document_version WHERE id=? AND project_id=?", (new_id, pid)).fetchone()
        if old and new:
            insert_pair(old, new, "user", {"rule": f"使用者建立（審查紀錄 #{r['seq']}）"}, "confirmed")
    return list(c.execute("SELECT * FROM version_pair WHERE project_id=?", (pid,)))


def pair_effective_status(pair, rs: ReviewState) -> str:
    r = rs.status("pair", pair["id"], {"confirm", "reject"})
    if r is not None:
        return "confirmed" if r["action"] == "confirm" else "rejected"
    return pair["auto_status"]


# ================================================================== diff
def _norm_text(t: str) -> str:
    from .units import QTY_RE
    from .extract import CLAUSE_RE
    t = CLAUSE_RE.sub("", t, count=1)
    return re.sub(r"\s+", "", QTY_RE.sub("<Q>", t))


def compare_requirements(old, new) -> list[str]:
    aspects = []
    if old["value_mm"] and new["value_mm"]:
        if Decimal(old["value_mm"]) != Decimal(new["value_mm"]):
            aspects.append("value")
        elif (old["unit_raw"] or "") != (new["unit_raw"] or "") or old["value_raw"] != new["value_raw"]:
            aspects.append("unit_format")
    else:
        if (old["value_raw"] or "") != (new["value_raw"] or ""):
            aspects.append("value")
        if (old["unit_raw"] or "") != (new["unit_raw"] or ""):
            aspects.append("unit")
    if old["comparator"] != new["comparator"]:
        aspects.append("comparator")
    if old["datum"] != new["datum"]:
        aspects.append("datum")
    if (old["applicability_status"], old["applicability_text"]) != (new["applicability_status"], new["applicability_text"]):
        aspects.append("scope")
    if loads(old["asset_tags_json"]) != loads(new["asset_tags_json"]):
        aspects.append("targets")
    if _norm_text(old["text"]) != _norm_text(new["text"]):
        aspects.append("text")
    return aspects


def fmt_value(r) -> str:
    if r is None or r["value_raw"] is None:
        return "（無數值）"
    unit = r["unit_raw"] or "（無單位）"
    s = f"{r['value_raw']} {unit}"
    if r["value_mm"] and (r["unit_raw"] or "").lower() != "mm":
        s += f"（= {r['value_mm']} mm）"
    return s


ASPECT_LABEL = {"value": "數值", "unit": "單位", "unit_format": "單位寫法（等值）", "comparator": "比較方式",
                "datum": "高度基準", "scope": "適用範圍", "targets": "指定設備", "text": "文字"}


def summarize_change(change_type, aspects, old, new) -> str:
    cid = (new or old)["clause_id"]
    if change_type == "added":
        return f"新增條文 {cid}：{COMPARATOR_LABEL[new['comparator']]} {fmt_value(new)}" if new["value_raw"] else f"新增條文 {cid}"
    if change_type == "removed":
        return f"刪除條文 {cid}（舊版：{fmt_value(old)}）"
    parts = []
    if "value" in aspects or "unit" in aspects or "unit_format" in aspects:
        parts.append(f"數值 {fmt_value(old)} → {fmt_value(new)}")
    if "comparator" in aspects:
        parts.append(f"比較方式 {COMPARATOR_LABEL[old['comparator']]} → {COMPARATOR_LABEL[new['comparator']]}")
    if "datum" in aspects:
        parts.append(f"基準 {DATUM_LABELS.get(old['datum'], '未標示')} → {DATUM_LABELS.get(new['datum'], '未標示')}")
    if "scope" in aspects:
        parts.append(f"適用範圍 {old['applicability_text'] or '未載明'} → {new['applicability_text'] or '未載明'}")
    if "targets" in aspects:
        parts.append(f"指定設備 {','.join(loads(old['asset_tags_json'])) or '無'} → {','.join(loads(new['asset_tags_json'])) or '無'}")
    if "text" in aspects and not parts:
        parts.append("文字修改")
    label = "等值改寫" if change_type == "equivalent" else "修改"
    return f"{label}條文 {cid}：" + "；".join(parts)


def compute_diff(c: sqlite3.Connection, pid: str, pair) -> None:
    def reqs(vid):
        d: dict[str, list] = defaultdict(list)
        for r in c.execute("SELECT * FROM requirement WHERE version_id=? AND clause_id IS NOT NULL "
                           "ORDER BY span_id", (vid,)):
            d[r["clause_id"]].append(r)
        return d

    old_r, new_r = reqs(pair["old_version_id"]), reqs(pair["new_version_id"])
    for cid in sorted(set(old_r) | set(new_r), key=_clause_sort_key):
        old = old_r[cid][0] if cid in old_r else None
        new = new_r[cid][0] if cid in new_r else None
        if old is None:
            ctype, aspects = "added", ["added"]
        elif new is None:
            ctype, aspects = "removed", ["removed"]
        else:
            aspects = compare_requirements(old, new)
            if not aspects:
                continue
            ctype = "equivalent" if set(aspects) <= {"unit_format"} else "modified"
        ch_id = make_id("chg", pair["id"], cid)
        c.execute("""INSERT INTO clause_change(id, project_id, pair_id, clause_id, change_type, aspects_json,
                     old_requirement_id, new_requirement_id, summary) VALUES (?,?,?,?,?,?,?,?,?)""",
                  (ch_id, pid, pair["id"], cid, ctype, dumps(aspects), old["id"] if old else None,
                   new["id"] if new else None, summarize_change(ctype, aspects, old, new)))
        if old:
            add_evidence(c, pid, "analysis", "change", ch_id, old["span_id"], "old_source")
        if new:
            add_evidence(c, pid, "analysis", "change", ch_id, new["span_id"], "new_source")


def _clause_sort_key(cid: str):
    nums = re.findall(r"\d+", cid)
    return [int(n) for n in nums] or [0], cid


# ================================================================== conflicts
def current_versions(c, pid, effective_pairs) -> list[str]:
    olds = {p["old_version_id"] for p in effective_pairs}
    return [r["id"] for r in c.execute(
        "SELECT id FROM document_version WHERE project_id=? AND kind='requirement' AND parse_status='parsed'", (pid,))
        if r["id"] not in olds]


def detect_conflicts(c: sqlite3.Connection, pid: str, effective_pairs) -> None:
    c.execute("UPDATE requirement SET status='needs_review' WHERE project_id=?", (pid,))
    # (1) same clause appearing more than once in one version with different content
    for row in c.execute("""SELECT version_id, clause_id FROM requirement WHERE project_id=? AND clause_id IS NOT NULL
                            GROUP BY version_id, clause_id HAVING COUNT(*) > 1""", (pid,)).fetchall():
        dup = list(c.execute("SELECT * FROM requirement WHERE version_id=? AND clause_id=? ORDER BY span_id",
                             (row["version_id"], row["clause_id"])))
        if len({(d["value_mm"] or d["value_raw"], d["comparator"], d["datum"]) for d in dup}) > 1:
            iid = add_issue(c, pid, "analysis", "conflict_duplicate_clause", "conflict", "requirement", dup[0]["id"],
                            f"同一文件版本中條文 {row['clause_id']} 出現 {len(dup)} 次且內容不同，保留全部來源，需人工確認",
                            {"requirements": [d["id"] for d in dup]})
            for n, d in enumerate(dup):
                c.execute("UPDATE requirement SET status='conflicting' WHERE id=?", (d["id"],))
                add_evidence(c, pid, "analysis", "issue", iid, d["span_id"], f"conflict_source_{n + 1}")
    # (2) meeting decision states a different value for a clause of the current version
    current = current_versions(c, pid, effective_pairs)
    if not current:
        return
    qmarks = ",".join("?" * len(current))
    for dec in c.execute("SELECT * FROM decision WHERE project_id=? AND kind='decision'", (pid,)).fetchall():
        qs = [q for q in loads(dec["quantities_json"], []) if q.get("value_mm")]
        refs = loads(dec["clause_refs_json"], [])
        if len(qs) != 1 or not refs:
            continue
        for cid in refs:
            for req in c.execute(f"SELECT * FROM requirement WHERE clause_id=? AND version_id IN ({qmarks}) "
                                 "AND parameter='height'", (cid, *current)).fetchall():
                if not req["value_mm"]:
                    continue
                if Decimal(req["value_mm"]) != Decimal(qs[0]["value_mm"]):
                    iid = add_issue(c, pid, "analysis", "conflict_meeting_vs_document", "conflict", "requirement",
                                    req["id"],
                                    f"條文 {cid} 文件數值 {fmt_value(req)} 與會議決議 {qs[0]['raw']} 不一致；兩者皆保留，需人工確認",
                                    {"decision_id": dec["id"], "requirement_id": req["id"]}, discriminator=dec["id"])
                    c.execute("UPDATE requirement SET status='conflicting' WHERE id=?", (req["id"],))
                    add_evidence(c, pid, "analysis", "issue", iid, req["span_id"], "conflict_source_1", "文件條文")
                    add_evidence(c, pid, "analysis", "issue", iid, dec["span_id"], "conflict_source_2", "會議決議")
                else:
                    add_evidence(c, pid, "analysis", "requirement", req["id"], dec["span_id"], "supporting_decision",
                                 "會議決議數值相同")


def open_conflict_requirements(c, pid, rs: ReviewState) -> set[str]:
    out = set()
    for iss in c.execute("SELECT * FROM issue WHERE project_id=? AND category='conflict' AND subject_type='requirement'",
                         (pid,)):
        if rs.status("issue", iss["id"], {"resolve"}) is None:
            out.add(iss["subject_id"])
            for rid in loads(iss["details_json"], {}).get("requirements", []):
                out.add(rid)
    return out


def effective_requirement_status(req, rs: ReviewState, open_conflicts: set[str]) -> str:
    if req["id"] in open_conflicts:
        return "conflicting"
    r = rs.status("requirement", req["id"], {"confirm", "not_applicable"})
    if r is not None:
        return "confirmed" if r["action"] == "confirm" else "not_applicable"
    # auto status 'conflicting' only holds while a conflict issue is open
    return "needs_review" if req["status"] == "conflicting" else req["status"]


# ================================================================== impacts
def evaluate(req, req_status: str, version, asset, link_type: str, duplicate_count: int) -> tuple[str, list, list]:
    reasons: list[str] = []
    missing: list[str] = []
    if req["applicability_status"] == "not_applicable" or req_status == "not_applicable":
        return "not_applicable", ["條文已標示不適用，不據以判定設備不符合"], []
    if link_type == "C_text_candidate":
        reasons.append("關聯僅為文字推導候選（C），需人工確認對應後才判定")
    if duplicate_count > 1:
        reasons.append(f"設備編號 {asset['asset_tag']} 在設備表有 {duplicate_count} 筆，需確認是哪一筆")
    if req_status == "conflicting":
        reasons.append("條文存在來源衝突，衝突解決前不判定")
    if req["parameter"] != "height":
        reasons.append("第一版僅自動比對高度")
    else:
        if (req["value_raw"] and not req["unit_raw"]):
            missing.append("條文高度單位")
        elif not req["value_mm"]:
            missing.append("條文高度數值")
        if not req["datum"]:
            missing.append("條文高度基準")
        if not req["comparator"]:
            reasons.append("條文未明確比較方式（應為／不低於／不高於）")
        if not asset["height_raw"]:
            missing.append("設備高度")
        elif not asset["height_mm"]:
            missing.append("設備高度單位")
        if not asset["height_datum"]:
            missing.append("設備高度基準")
        if req["datum"] and asset["height_datum"] and req["datum"] != asset["height_datum"]:
            reasons.append(f"條文基準為{DATUM_LABELS[req['datum']]}、設備基準為{DATUM_LABELS.get(asset['height_datum'], asset['height_datum'])}，"
                           "不同基準不互相換算")
        if (req["height_value_count"] or 0) > 1:
            reasons.append("條文含多個高度數值（例如範圍），第一版不自動判定")
    if not version["revision"]:
        missing.append("文件版次")
    if reasons or missing:
        return "undeterminable", reasons, missing
    a, r = Decimal(asset["height_mm"]), Decimal(req["value_mm"])
    ok = {"eq": a == r, "min": a >= r, "max": a <= r}[req["comparator"]]
    if not ok:
        return "does_not_meet", [f"設備高度 {asset['height_mm']} mm，條文{COMPARATOR_LABEL[req['comparator']]} {req['value_mm']} mm"], []
    if req_status != "confirmed":
        return "undeterminable", [f"數值比對通過（設備 {asset['height_mm']} mm），但條文尚未人工確認，不自動判定符合"], []
    return "meets", [f"設備高度 {asset['height_mm']} mm，條文{COMPARATOR_LABEL[req['comparator']]} {req['value_mm']} mm"], []


def suggestions_for(evaluation, reasons, missing, req, asset, link_type) -> list[str]:
    tag = asset["asset_tag"] or f"設備表第 {asset['row_no']} 列"
    s = []
    if link_type == "C_text_candidate":
        s.append(f"確認條文 {req['clause_id']} 是否適用於 {tag}；適用時於「受影響設備」建立使用者對應")
    for m in missing:
        if m.startswith("條文"):
            s.append(f"向文件提供單位確認條文 {req['clause_id']} 的{m[2:]}")
        elif m.startswith("設備"):
            s.append(f"向 BIM 建模單位確認 {tag} 的{m[2:]}")
        elif m == "文件版次":
            s.append("確認要求文件的正式版次")
    if any("基準" in r and "不互相換算" in r for r in reasons):
        s.append(f"取得 {tag} 所在樓層完成面標高後，由人員確認換算方式")
    if any("來源衝突" in r for r in reasons):
        s.append(f"於「衝突與缺證據」確認條文 {req['clause_id']} 應採用的來源")
    if evaluation == "does_not_meet":
        s.append(f"確認 {tag} 是否需依條文 {req['clause_id']} 調整，或取得變更核准")
    if evaluation == "requirement_removed":
        s.append(f"條文 {req['clause_id']} 已刪除，確認 {tag} 原依該條文的設計是否仍需保留")
    return s


def compute_impacts(c: sqlite3.Connection, pid: str, rs: ReviewState, effective_pairs) -> None:
    c.execute("DELETE FROM impact WHERE project_id=?", (pid,))
    proj = c.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
    av = proj["active_asset_version_id"]
    assets = list(c.execute("SELECT * FROM asset WHERE version_id=? ORDER BY row_no", (av,))) if av else []
    by_tag: dict[str, list] = defaultdict(list)
    for a in assets:
        if a["asset_tag"]:
            by_tag[a["asset_tag"].strip().upper()].append(a)
    open_conf = open_conflict_requirements(c, pid, rs)
    pair_ids = [p["id"] for p in effective_pairs]
    if not pair_ids:
        return
    changes = c.execute(f"SELECT * FROM clause_change WHERE pair_id IN ({','.join('?' * len(pair_ids))}) "
                        "AND change_type != 'equivalent'", pair_ids).fetchall()
    for ch in changes:
        req_id = ch["new_requirement_id"] or ch["old_requirement_id"]
        req = c.execute("SELECT * FROM requirement WHERE id=?", (req_id,)).fetchone()
        old_req = c.execute("SELECT * FROM requirement WHERE id=?", (ch["old_requirement_id"],)).fetchone() \
            if ch["old_requirement_id"] else None
        version = c.execute("SELECT * FROM document_version WHERE id=?", (req["version_id"],)).fetchone()
        status = effective_requirement_status(req, rs, open_conf)
        links: dict[str, tuple[str, str]] = {}
        for tag in loads(req["asset_tags_json"], []):
            found = by_tag.get(tag.upper(), [])
            if not found and av:
                add_issue(c, pid, "analysis", "asset_not_found", "missing_evidence", "requirement", req["id"],
                          f"條文 {req['clause_id']} 指定設備 {tag}，但目前設備表找不到此編號", {"tag": tag},
                          span_id=req["span_id"], discriminator=tag)
            for a in found:
                links[a["id"]] = ("A_explicit_id",
                                  f"條文 {req['clause_id']} 原文含設備編號「{tag}」，與設備表第 {a['row_no']} 列設備編號相同")
        for m in rs.all("requirement", "map_asset", req["id"]):
            for a in by_tag.get((m["value"] or "").strip().upper(), []):
                if a["id"] not in links or links[a["id"]][0] != "A_explicit_id":
                    links[a["id"]] = ("B_user_mapping",
                                      f"使用者確認條文 {req['clause_id']} 對應設備 {a['asset_tag']}（審查紀錄 #{m['seq']}）")
        # C candidates only when the clause names no explicit equipment IDs itself.
        if req["parameter"] == "height" and not loads(req["asset_tags_json"], []):
            for a in assets:
                cat = (a["category"] or "").strip()
                if a["id"] not in links and len(cat) >= 2 and cat in req["text"]:
                    links[a["id"]] = ("C_text_candidate",
                                      f"條文文字含「{cat}」，與設備表第 {a['row_no']} 列設備種類相同（推導，未確認）")
        if not links and ch["change_type"] != "removed" and req["parameter"] == "height":
            add_issue(c, pid, "analysis", "change_without_asset", "missing_evidence", "change", ch["id"],
                      f"條文 {ch['clause_id']} 有變更，但未找到任何對應設備（明確編號、使用者對應或文字候選）", {},
                      span_id=req["span_id"])
        for aid, (ltype, basis) in sorted(links.items()):
            a = next(x for x in assets if x["id"] == aid)
            dup = len(by_tag.get((a["asset_tag"] or "").upper(), [])) if a["asset_tag"] else 1
            if ch["change_type"] == "removed":
                ev, reasons, missing = "requirement_removed", ["條文已於新版刪除"], []
            else:
                ev, reasons, missing = evaluate(req, status, version, a, ltype, dup)
            old_ev = None
            if old_req is not None and ch["change_type"] == "modified":
                old_version = c.execute("SELECT * FROM document_version WHERE id=?", (old_req["version_id"],)).fetchone()
                old_ev = evaluate(old_req, effective_requirement_status(old_req, rs, open_conf), old_version, a, ltype, dup)[0]
            imp_id = make_id("imp", ch["id"], aid)
            c.execute("""INSERT INTO impact(id, project_id, change_id, requirement_id, asset_id, link_type, link_basis,
                         evaluation, old_evaluation, reasons_json, missing_json, suggestions_json)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (imp_id, pid, ch["id"], req["id"], aid, ltype, basis, ev, old_ev, dumps(reasons),
                       dumps(missing), dumps(suggestions_for(ev, reasons, missing, req, a, ltype))))
            if old_req is not None:
                add_evidence(c, pid, "analysis", "impact", imp_id, old_req["span_id"], "old_source")
            if ch["new_requirement_id"]:
                add_evidence(c, pid, "analysis", "impact", imp_id, req["span_id"], "new_source")
            if a["span_id"]:
                add_evidence(c, pid, "analysis", "impact", imp_id, a["span_id"], "asset_row")


# ================================================================== orchestration
def recompute(app, pid: str) -> dict:
    """Re-derive all analysis rows for a project in one transaction."""
    with app.db.connect() as c:
        c.execute("DELETE FROM evidence_link WHERE project_id=? AND stage='analysis'", (pid,))
        c.execute("DELETE FROM issue WHERE project_id=? AND stage='analysis'", (pid,))
        c.execute("DELETE FROM clause_change WHERE project_id=?", (pid,))
        rs = ReviewState(c, pid)
        pairs = compute_pairs(c, pid, rs)
        effective = [p for p in pairs if pair_effective_status(p, rs) == "confirmed"]
        for p in effective:
            compute_diff(c, pid, p)
        detect_conflicts(c, pid, effective)
        compute_impacts(c, pid, rs, effective)
        return {"pairs": len(pairs), "effective_pairs": len(effective),
                "changes": c.execute("SELECT COUNT(*) FROM clause_change WHERE project_id=?", (pid,)).fetchone()[0],
                "impacts": c.execute("SELECT COUNT(*) FROM impact WHERE project_id=?", (pid,)).fetchone()[0]}
