"""Search scoping, Chinese queries, and the human review workflow."""
from impact_radar.analysis import recompute
from impact_radar.report import build_report
from impact_radar.review import ReviewError, add_review, revoke_review
from impact_radar.search import search

import pytest

from .conftest import impacts_for, run_pipeline, sample_inputs


def test_chinese_search_measured(app, demo):
    # 3+ chars → FTS5 trigram, matches inside a longer CJK run
    r = search(app.db, demo, "灑水頭")
    assert r and all("灑水頭" in x["text"] for x in r) and r[0]["mode"] == "fts5-trigram"
    # 2 chars (common in Chinese) → LIKE fallback, still finds results
    r2 = search(app.db, demo, "高度")
    assert r2 and r2[0]["mode"] == "like" and all("高度" in x["text"] for x in r2)
    assert search(app.db, demo, "不存在的詞彙") == []


def test_unicode61_would_miss_cjk_substring(app):
    """Documents why trigram is used: default tokenizer misses CJK substrings."""
    c = app.db._conn()
    c.execute("CREATE VIRTUAL TABLE t61 USING fts5(x)")
    c.execute("INSERT INTO t61 VALUES ('灑水頭之安裝高度距完成面')")
    assert c.execute("SELECT COUNT(*) FROM t61 WHERE t61 MATCH '\"灑水頭\"'").fetchone()[0] == 0


def test_search_scoped_by_project_and_version(app, runner, tmp_path):
    pid, _, _ = run_pipeline(app, runner, "P1")
    other = tmp_path / "other.md"
    other.write_text("文件編號：SYN-O\n版次：1\n\n9.9 其他專案的灑水頭高度應為 1 mm（FFL）。\n", encoding="utf-8")
    pid2, _, _ = run_pipeline(app, runner, "P2", [{"path": str(other), "kind": "requirement"}])
    assert all("其他專案" not in x["text"] for x in search(app.db, pid, "灑水頭"))
    assert all("其他專案" in x["text"] for x in search(app.db, pid2, "灑水頭"))
    va = app.db.one("SELECT id FROM document_version WHERE project_id=? AND revision='A'", (pid,))["id"]
    res = search(app.db, pid, "3600", [va])
    assert res == [], "版次 A 不含 3600"
    vb = app.db.one("SELECT id FROM document_version WHERE project_id=? AND revision='B'", (pid,))["id"]
    assert search(app.db, pid, "3600", [vb])
    assert search(app.db, pid, "高度", [va]) and all(x["version_id"] == va for x in search(app.db, pid, "高度", [va]))


def test_c_candidate_promoted_by_user_mapping_and_revoked(app, demo, report):
    em = impacts_for(report, "3.7.1", "EL-801")[0]
    assert em["link_type"] == "C_text_candidate" and em["evaluation"] == "undeterminable"
    req_id = app.db.one("SELECT requirement_id FROM impact WHERE id=?", (em["impact_id"],))[0]
    with app.db.connect() as c:
        seq = add_review(c, demo, "requirement", req_id, "map_asset", value="EL-801", note="合成測試")
    recompute(app, demo)
    em2 = impacts_for(build_report(app, demo), "3.7.1", "EL-801")[0]
    assert em2["link_type"] == "B_user_mapping" and f"#{seq}" in em2["link_basis"]
    # numerically equal but clause unconfirmed → still not "meets"
    assert em2["evaluation"] == "undeterminable" and any("尚未人工確認" in r for r in em2["reasons"])
    with app.db.connect() as c:
        add_review(c, demo, "requirement", req_id, "confirm")
    recompute(app, demo)
    assert impacts_for(build_report(app, demo), "3.7.1", "EL-801")[0]["evaluation"] == "meets"
    with app.db.connect() as c:
        revoke_review(c, demo, seq, note="撤回對應")
    recompute(app, demo)
    assert impacts_for(build_report(app, demo), "3.7.1", "EL-801")[0]["link_type"] == "C_text_candidate"


def test_impact_confirm_reject_revoke_history(app, demo, report):
    imp = impacts_for(report, "3.2.1", "SP-101")[0]["impact_id"]
    with app.db.connect() as c:
        s1 = add_review(c, demo, "impact", imp, "confirm", note="需調整")
    assert impacts_for(build_report(app, demo), "3.2.1", "SP-101")[0]["review_status"] == "confirmed"
    with app.db.connect() as c:
        revoke_review(c, demo, s1, note="誤按")
        with pytest.raises(ReviewError):
            revoke_review(c, demo, s1)
    rep = build_report(app, demo)
    assert impacts_for(rep, "3.2.1", "SP-101")[0]["review_status"] == "pending"
    assert [r["action"] for r in rep["reviews"]] == ["confirm", "revoke"]
    # review survives full recompute (deterministic impact IDs)
    with app.db.connect() as c:
        add_review(c, demo, "impact", imp, "reject", note="非本案")
    recompute(app, demo)
    assert impacts_for(build_report(app, demo), "3.2.1", "SP-101")[0]["review_status"] == "rejected"


def test_conflict_requires_explicit_human_resolution(app, demo, report):
    iss = next(s for s in report["issues"] if s["kind"] == "conflict_meeting_vs_document")
    with app.db.connect() as c:
        with pytest.raises(ReviewError):
            add_review(c, demo, "issue", iss["issue_id"], "resolve", note="")
        add_review(c, demo, "issue", iss["issue_id"], "resolve", note="合成測試：採用新版文件 1500 mm，會議紀錄待更正")
    recompute(app, demo)
    rep = build_report(app, demo)
    req = next(r for r in rep["requirements"] if r["clause_id"] == "3.4.1")
    assert req["effective_status"] == "needs_review"  # resolved conflict does not auto-confirm
    assert next(s for s in rep["issues"] if s["issue_id"] == iss["issue_id"])["status"] == "resolved"


def test_fuzzy_pair_needs_confirmation(app, runner, tmp_path):
    body = "\n\n".join(f"{n}.1 設備 QQ-{n} 安裝高度距完成面（FFL）應為 {1000 + n} mm。" for n in range(1, 6))
    a, b = tmp_path / "x_old.md", tmp_path / "x_new.md"
    a.write_text(body + "\n", encoding="utf-8")
    b.write_text(body.replace("1001 mm", "1101 mm") + "\n", encoding="utf-8")
    pid, _, _ = run_pipeline(app, runner, "fuzzy", [{"path": str(a), "kind": "requirement"}, {"path": str(b), "kind": "requirement"}])
    rep = build_report(app, pid)
    assert len(rep["pairs"]) == 1 and rep["pairs"][0]["status"] == "proposed"
    assert rep["pairs"][0]["method"] == "content_similarity" and rep["pairs"][0]["basis"]["shared_clauses"] == 5
    assert rep["changes"] == [], "未確認的模糊配對不產生差異"
    with app.db.connect() as c:
        add_review(c, pid, "pair", rep["pairs"][0]["pair_id"], "confirm")
    recompute(app, pid)
    rep = build_report(app, pid)
    assert [c["clause_id"] for c in rep["changes"]] == ["1.1"]


def test_pairing_ignores_filenames(app, runner, tmp_path):
    # file names suggest the opposite order; content revision decides
    old = tmp_path / "NEW_final.md"
    new = tmp_path / "OLD_draft.md"
    old.write_text("文件編號：SYN-F\n版次：1\n\n1.1 高度距完成面（FFL）應為 100 mm。\n", encoding="utf-8")
    new.write_text("文件編號：SYN-F\n版次：2\n\n1.1 高度距完成面（FFL）應為 200 mm。\n", encoding="utf-8")
    pid, _, _ = run_pipeline(app, runner, "names", [{"path": str(new), "kind": "requirement"}, {"path": str(old), "kind": "requirement"}])
    rep = build_report(app, pid)
    p = rep["pairs"][0]
    assert p["basis"]["old_revision"] == "1" and p["basis"]["new_revision"] == "2"
    assert "100 mm → 200 mm" in rep["changes"][0]["summary"]
