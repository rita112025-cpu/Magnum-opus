"""Local web UI. Binds to 127.0.0.1 only; no external assets, no JavaScript.

Security notes:
- Host header must be a loopback name (mitigates DNS rebinding).
- Every POST requires the per-process CSRF token.
- All dynamic content is HTML-escaped; document text is displayed, never run.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .. import llm
from ..analysis import pair_effective_status, recompute
from ..app import App, InputError
from ..assets import FIELDS, MappingError
from ..db import loads
from ..export import export_all
from ..jobs import Runner
from ..parsers import adapter_status, parse_file
from ..pipeline import create_pipeline_job
from ..report import (APPLIC_LABEL, CATEGORY_LABEL, CHANGE_LABEL, ROLE_LABEL, EVAL_LABEL, LINK_LABEL, REQ_STATUS_LABEL,
                      REVIEW_LABEL, SYNTHETIC_NOTE, completeness_note, format_locator, impact_rows, issue_rows, parse_label,
                      requirement_rows, short_ref, source_ref, unread_files)
from ..review import ReviewError, ReviewState, add_review, revoke_review
from ..search import search
from ..units import DATUM_LABELS
from .html import e, form, layout, table, url

log = logging.getLogger("impact_radar.web")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
FIELD_LABEL = {"asset_tag": "設備編號（必填）", "location": "位置", "category": "設備種類", "size": "尺寸",
               "height": "高度", "height_unit": "高度單位", "height_datum": "高度基準"}
KIND_LABEL = {"requirement": "要求文件", "meeting": "會議紀錄", "asset_table": "設備表"}
MEETING_KIND = {"decision": "決議", "action_item": "待辦", "open_question": "未決問題"}


class Redirect(Exception):
    def __init__(self, location: str):
        self.location = location


class RadarServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App, port: int = 8765, host: str = "127.0.0.1"):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("服務只允許綁定本機位址 127.0.0.1")
        self.app = app
        self.runner = Runner(app)
        self.runner.recover_interrupted()
        self.csrf = secrets.token_urlsafe(24)
        super().__init__((host, port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: RadarServer
    server_version = "ImpactRadar"
    sys_version = ""

    def log_message(self, fmt, *args):  # route to our logger (no query strings with content)
        log.info("%s %s", getattr(self, "command", "-"), urlparse(getattr(self, "path", "")).path)

    # ------------------------------------------------------------ plumbing
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0] if not (self.headers.get("Host") or "").startswith("[") \
            else (self.headers.get("Host") or "").split("]")[0] + "]"
        return host in LOOPBACK_HOSTS

    def _send(self, status: int, body: str | bytes, ctype: str = "text/html; charset=utf-8", headers: dict | None = None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        if not self._host_ok():
            return self._send(HTTPStatus.FORBIDDEN, "Forbidden host", "text/plain; charset=utf-8")
        parsed = urlparse(self.path)
        self.q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        self.form = {}
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Too large", "text/plain; charset=utf-8")
            raw = self.rfile.read(n).decode("utf-8", "replace")
            self.form = {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            if not secrets.compare_digest(self.form.get("csrf", ""), self.server.csrf):
                return self._send(HTTPStatus.FORBIDDEN, "CSRF token invalid", "text/plain; charset=utf-8")
        for m, pattern, fn in ROUTES:
            if m != method:
                continue
            match = re.fullmatch(pattern, parsed.path)
            if match:
                try:
                    out = fn(self, **match.groupdict())
                    if isinstance(out, tuple):
                        return self._send(HTTPStatus.OK, out[0], out[1], out[2] if len(out) > 2 else None)
                    return self._send(HTTPStatus.OK, out)
                except Redirect as r:
                    return self._send(HTTPStatus.SEE_OTHER, "", headers={"Location": r.location})
                except (InputError, ReviewError, MappingError, ValueError) as exc:
                    back = self.form.get("back") or self.headers.get("Referer") or "/"
                    return self._send(HTTPStatus.BAD_REQUEST, layout("操作未完成", f'<p><a href="{e(_safe_back(back))}">返回</a></p>',
                                                                     error=str(exc)))
                except LookupError:
                    return self._send(HTTPStatus.NOT_FOUND, layout("找不到", "<p>找不到指定的資料。</p>"))
                except Exception:
                    log.error("unhandled error: %s", traceback.format_exc(limit=3))
                    return self._send(HTTPStatus.INTERNAL_SERVER_ERROR, layout("系統錯誤", "<p>發生未預期錯誤，詳見日誌。</p>"))
        self._send(HTTPStatus.NOT_FOUND, layout("找不到頁面", "<p>找不到頁面。</p>"))

    # helpers for views
    @property
    def app(self) -> App:
        return self.server.app

    def project(self, pid: str):
        p = self.app.db.one("SELECT * FROM project WHERE id=?", (pid,))
        if p is None:
            raise LookupError(pid)
        return p

    def page(self, pid, title, body, active="", refresh=None):
        p = self.project(pid)
        return layout(title, body, pid, p["name"], active, flash=self.q.get("msg"), refresh=refresh)

    def f(self, action, fields, button, **kw):
        return form(action, fields, button, self.server.csrf, **kw)


def _safe_back(back: str) -> str:
    p = urlparse(back)
    path = p.path if p.path.startswith("/") and not p.path.startswith("//") else "/"
    return path + (f"?{p.query}" if p.query else "")


def _redirect(path: str, msg: str | None = None):
    path = _safe_back(path)
    if msg:
        path += ("&" if "?" in path else "?") + "msg=" + quote(msg)
    raise Redirect(path)


def src_html(pid: str, ref: dict | None, show_text: bool = True) -> str:
    if not ref:
        return '<span class="muted">—</span>'
    link = f'<a href="/p/{e(pid)}/span/{e(ref["span_id"])}">{e(short_ref(ref))}</a>'
    return link + (f'<pre class="src">{e(ref["text"])}</pre>' if show_text else "")


# ================================================================ views
def v_home(h: Handler):
    projects = h.app.db.query("SELECT * FROM project ORDER BY created_at")
    rows = [[f'<a href="/p/{e(p["id"])}/">{e(p["name"])}</a>', e(p["created_at"])] for p in projects]
    st = llm.status()
    adapters = [[e(a["name"]), e(", ".join(a["extensions"])), "選配" if a["optional"] else "內建",
                 ("✔ " if a["available"] else "✘ ") + e(a["reason"])] for a in adapter_status()]
    body = f"""<div class="card"><h2>專案</h2>{table(["專案", "建立時間（UTC）"], rows)}
    <p>{h.f("/projects", {}, "建立專案", extra_html='<input type="text" name="name" placeholder="專案名稱" required> ')}</p></div>
    <div class="card"><h2>執行環境狀態</h2>
    <p>本機 LLM（Ollama，選配）：{"✔ 可用：" + e(", ".join(st["models"])) if st["available"] else "✘ " + e(st["reason"])}</p>
    {table(["解析器", "副檔名", "類型", "狀態"], adapters)}
    <p class="muted">服務僅綁定 127.0.0.1；不上傳資料、不含遙測、不自動下載模型。{e(SYNTHETIC_NOTE)}</p></div>"""
    return layout("專案清單", body, flash=h.q.get("msg"))


def p_create_project(h: Handler):
    pid = h.app.create_project(h.form.get("name", ""))
    _redirect(f"/p/{pid}/", "已建立專案")


def v_overview(h: Handler, pid: str):
    c = h.app.db
    counts = {k: c.one(q, (pid,))[0] for k, q in {
        "文件版次": "SELECT COUNT(*) FROM document_version WHERE project_id=?",
        "條文": "SELECT COUNT(*) FROM requirement WHERE project_id=?",
        "條文變更": "SELECT COUNT(*) FROM clause_change WHERE project_id=?",
        "設備": "SELECT COUNT(*) FROM asset a JOIN project p ON p.active_asset_version_id=a.version_id WHERE p.id=?",
        "影響候選": "SELECT COUNT(*) FROM impact WHERE project_id=?",
        "衝突與缺證據": "SELECT COUNT(*) FROM issue WHERE project_id=?",
        "會議抽取": "SELECT COUNT(*) FROM decision WHERE project_id=?"}.items()}
    note = completeness_note(c._conn(), pid)
    rows = [[e(k), e(v) + (f' <b class="err">{e(note)}</b>' if note and k == "影響候選" else "")] for k, v in counts.items()]
    body = f"""<div class="card">{table(["項目", "數量"], rows)}</div>
    <div class="card"><p>流程：匯入 → 解析 → 版本配對 → 條文差異 → 設備比對 → 影響候選 → 人工確認 → 匯出報告</p>
    <p>{h.f(f"/p/{pid}/recompute", {}, "重新計算分析")}</p>
    <p class="muted">{e(SYNTHETIC_NOTE)}</p></div>"""
    return h.page(pid, "專案總覽", body, "")


def p_recompute(h: Handler, pid: str):
    h.project(pid)
    r = recompute(h.app, pid)
    _redirect(f"/p/{pid}/", f"已重新計算：配對 {r['pairs']}、變更 {r['changes']}、影響候選 {r['impacts']}"
              + (f"（{note}）" if (note := completeness_note(h.app.db._conn(), pid)) else ""))


def v_import(h: Handler, pid: str):
    asset_path = h.q.get("asset_path", "").strip()
    mapping_html = ""
    if asset_path:
        if not Path(asset_path).is_file():
            mapping_html = f'<div class="err">找不到設備表檔案：{e(asset_path)}</div>'
        else:
            res = parse_file(asset_path)
            if res.status != "parsed":
                mapping_html = f'<div class="err">設備表無法讀取（{e(parse_label(res.status, asset_path))}）：{e(res.error)}</div>'
            else:
                header = res.meta.get("header", [])
                opts = lambda sel: "".join(f'<option value="{e(x)}"{" selected" if x == sel else ""}>{e(x)}</option>' for x in header)
                guess = {"asset_tag": ("編號", "ID", "Tag", "Mark"), "location": ("位置", "樓層", "Level"),
                         "category": ("種類", "類別", "Category"), "size": ("尺寸", "Size"),
                         "height": ("高度", "Height", "Elevation"), "height_unit": ("單位", "Unit"),
                         "height_datum": ("基準", "Datum")}
                rows = []
                for f in FIELDS:
                    sel = next((x for x in header if any(g.lower() in x.lower() for g in guess[f]) and
                                not (f == "height" and any(k in x for k in ("單位", "基準")))), "")
                    decl = ""
                    if f == "height_unit":
                        decl = ('<br>或使用者宣告整欄單位：<select name="decl_height_unit"><option value="">（不宣告）</option>'
                                '<option>mm</option><option>cm</option><option>m</option></select>')
                    if f == "height_datum":
                        decl = ('<br>或使用者宣告整欄基準：<select name="decl_height_datum"><option value="">（不宣告）</option>'
                                + "".join(f'<option value="{k}">{e(v)}</option>' for k, v in DATUM_LABELS.items()) + "</select>")
                    rows.append([e(FIELD_LABEL[f]), f'<select name="map_{f}"><option value="">（不對應）</option>{opts(sel)}</select>{decl}'])
                mapping_html = (f'<h3>設備表欄位對應：{e(Path(asset_path).name)}</h3>'
                                '<p class="muted">系統只預先選取名稱相近的欄位供參考，請逐欄確認。未提供單位或基準的資料會標示為無法判定。</p>'
                                + table(["系統欄位", "設備表欄位"], rows)
                                + f'<input type="hidden" name="asset_path" value="{e(asset_path)}">')
    body = f"""<div class="card"><h2>步驟 1：設備表（可選）</h2>
    <form method="get" action="/p/{e(pid)}/import"><input type="text" name="asset_path" size="80" value="{e(asset_path)}"
    placeholder="例：C:\\專案\\bim_equipment.csv"> <button type="submit">讀取欄位</button></form></div>
    <div class="card"><h2>步驟 2：文件與執行</h2>
    <form method="post" action="/p/{e(pid)}/import"><input type="hidden" name="csrf" value="{e(h.server.csrf)}">
    <p>要求文件（每行一個本機檔案路徑；舊版與新版都列出，系統依文件內容的文件編號與版次配對，不依檔名或修改時間）</p>
    <textarea name="requirements" rows="3"></textarea>
    <p>會議逐字稿 TXT 或會議紀錄 Markdown（每行一個路徑）</p><textarea name="meetings" rows="2"></textarea>
    {mapping_html}
    <p><label><input type="checkbox" name="export" value="1"> 完成後自動匯出報告</label></p>
    <p><button class="primary" type="submit">建立工作並執行</button></p></form>
    <p class="muted">來源檔案只會被讀取並複製到專案資料目錄，原檔不會被修改或搬移。</p></div>"""
    return h.page(pid, "匯入與執行", body, "import")


def p_import(h: Handler, pid: str):
    h.project(pid)
    inputs = []
    for kind, key in (("requirement", "requirements"), ("meeting", "meetings")):
        for line in h.form.get(key, "").splitlines():
            if line.strip():
                inputs.append({"path": line.strip().strip('"'), "kind": kind})
    asset_path = h.form.get("asset_path", "").strip()
    if asset_path:
        mapping = {}
        for f in FIELDS:
            col = h.form.get(f"map_{f}", "")
            if col:
                mapping[f] = {"column": col} if f in ("height_unit", "height_datum") else col
        for f in ("height_unit", "height_datum"):
            d = h.form.get(f"decl_{f}", "")
            if d:
                if f in mapping:
                    raise InputError(f"{FIELD_LABEL[f]}不可同時指定欄位與宣告值")
                mapping[f] = {"declared": d}
        inputs.append({"path": asset_path, "kind": "asset_table", "mapping": mapping})
    if not inputs:
        raise InputError("請至少提供一個檔案路徑")
    jid = create_pipeline_job(h.app, h.server.runner, pid, inputs, export=h.form.get("export") == "1")
    h.server.runner.run_in_background(jid)
    _redirect(f"/p/{pid}/jobs", f"已建立工作 {jid}")


def v_documents(h: Handler, pid: str):
    rows = []
    for v in h.app.db.query("SELECT * FROM document_version WHERE project_id=? ORDER BY import_seq", (pid,)):
        n = h.app.db.one("SELECT COUNT(*) FROM source_span WHERE version_id=?", (v["id"],))[0]
        rows.append([e(v["import_seq"]), e(KIND_LABEL.get(v["kind"])), e(v["original_name"]), e(v["doc_code"] or "—"),
                     e(v["revision"] or "未載明"), f'<span class="tag st-{"confirmed" if v["parse_status"] == "parsed" else "conflicting" if v["parse_status"] in ("failed", "unsupported") else "needs_review"}">{e(parse_label(v["parse_status"], v["original_name"]))}</span>'
                     + (f'<br><span class="muted">{e(v["parse_error"])}</span>' if v["parse_error"] else ""),
                     e(f'{v["parser_name"]} {v["parser_version"]}'), e(n), f'<code>{e(v["sha256"])}</code>', e(v["imported_at"])])
    body = table(["#", "類型", "檔名", "文件編號（內容）", "版次（內容）", "解析狀態", "解析器", "片段數", "SHA-256", "匯入時間（UTC）"], rows)
    return h.page(pid, "文件與版次", body, "documents")


def v_pairs(h: Handler, pid: str):
    db = h.app.db
    rs = ReviewState(db._conn(), pid)
    names = {v["id"]: f'{v["original_name"]}（版次 {v["revision"] or "未載明"}）'
             for v in db.query("SELECT * FROM document_version WHERE project_id=?", (pid,))}
    rows = []
    for p in db.query("SELECT * FROM version_pair WHERE project_id=? ORDER BY id", (pid,)):
        st = pair_effective_status(p, rs)
        basis = loads(p["basis_json"], {})
        basis_html = "<br>".join(f"{e(k)}：{e(v)}" for k, v in basis.items())
        acts = (h.f(f"/p/{pid}/review", {"entity_type": "pair", "entity_id": p["id"], "action": "confirm",
                                         "back": f"/p/{pid}/pairs"}, "確認配對") + " " +
                h.f(f"/p/{pid}/review", {"entity_type": "pair", "entity_id": p["id"], "action": "reject",
                                         "back": f"/p/{pid}/pairs"}, "否決", btn_cls="danger"))
        rows.append([e(names.get(p["old_version_id"])), e(names.get(p["new_version_id"])), e(p["method"]), basis_html,
                     f'<span class="tag st-{e(st)}">{e({"confirmed": "已確認", "proposed": "待確認", "rejected": "已否決"}[st])}</span>', acts])
    opts = "".join(f'<option value="{e(k)}">{e(v)}</option>' for k, v in names.items())
    manual = h.f(f"/p/{pid}/pair/create", {}, "建立配對（使用者確認）",
                 extra_html=f'舊版 <select name="old">{opts}</select> 新版 <select name="new">{opts}</select> ')
    body = (table(["舊版", "新版", "方式", "配對依據", "狀態", "人工確認"], rows) +
            f'<div class="card"><h3>手動指定新舊版</h3>{manual}</div>'
            '<p class="muted">僅「已確認」的配對會產生條文差異與影響候選。模糊配對（無文件編號或版次無法排序）一律需人工確認。</p>')
    return h.page(pid, "版本配對", body, "pairs")


def p_pair_create(h: Handler, pid: str):
    old, new = h.form.get("old"), h.form.get("new")
    if not old or not new or old == new:
        raise InputError("請選擇兩個不同的版本")
    with h.app.db.connect() as c:
        add_review(c, pid, "pair", f"{old}|{new}", "create", value=f"{old}|{new}", note=h.form.get("note"))
    recompute(h.app, pid)
    _redirect(f"/p/{pid}/pairs", "已建立配對")


def v_diff(h: Handler, pid: str):
    rep_rows = []
    c = h.app.db._conn()
    ftype = h.q.get("type", "")
    for ch in h.app.db.query("SELECT * FROM clause_change WHERE project_id=? ORDER BY pair_id, clause_id", (pid,)):
        if ftype and ch["change_type"] != ftype:
            continue
        o = c.execute("SELECT span_id FROM requirement WHERE id=?", (ch["old_requirement_id"],)).fetchone()
        n = c.execute("SELECT span_id FROM requirement WHERE id=?", (ch["new_requirement_id"],)).fetchone()
        rep_rows.append([e(ch["clause_id"]), f'<span class="tag">{e(CHANGE_LABEL[ch["change_type"]])}</span>', e(ch["summary"]),
                         src_html(pid, source_ref(c, o["span_id"]) if o else None),
                         src_html(pid, source_ref(c, n["span_id"]) if n else None)])
    filt = " ".join(f'<a href="{e(url(f"/p/{pid}/diff", type=k))}">{e(v)}</a>' for k, v in [("", "全部"), *CHANGE_LABEL.items()])
    body = f"<p>篩選：{filt}</p>" + table(["條號", "類型", "變更內容", "舊版來源與原文", "新版來源與原文"], rep_rows)
    return h.page(pid, "新舊版差異", body, "diff")


def unread_html(c, pid: str) -> str:
    note = completeness_note(c, pid)
    if not note:
        return ""
    return f'<b class="err">{e(note)}</b>（' + "、".join(e(u["file"]) for u in unread_files(c, pid)) + "）"


def v_impacts(h: Handler, pid: str):
    c = h.app.db._conn()
    rows = impact_rows(c, pid)
    fe, fl, fs = h.q.get("evaluation", ""), h.q.get("link", ""), h.q.get("status", "")
    rows = [r for r in rows if (not fe or r["evaluation"] == fe) and (not fl or r["link_type"] == fl)
            and (not fs or r["review_status"] == fs)]
    back = url(f"/p/{pid}/impacts", evaluation=fe, link=fl, status=fs)
    cards = []
    for r in rows:
        a = r["asset"]
        tag = a["tag"] or f"（無編號，{a['source_label']}）"
        acts = (h.f(f"/p/{pid}/review", {"entity_type": "impact", "entity_id": r["impact_id"], "action": "confirm", "back": back},
                    "確認影響", extra_html='<input type="text" name="note" placeholder="確認說明（可選）"> ') + " " +
                h.f(f"/p/{pid}/review", {"entity_type": "impact", "entity_id": r["impact_id"], "action": "reject", "back": back},
                    "否決", btn_cls="danger", extra_html='<input type="text" name="note" placeholder="否決理由"> '))
        if r["review_seq"]:
            acts += " " + h.f(f"/p/{pid}/revoke", {"seq": r["review_seq"], "back": back}, f"撤回確認 #{r['review_seq']}")
        if r["link_type"] == "C_text_candidate" and a["tag"]:
            req_id = (c.execute("SELECT requirement_id FROM impact WHERE id=?", (r["impact_id"],)).fetchone())[0]
            acts += "<br>" + h.f(f"/p/{pid}/review", {"entity_type": "requirement", "entity_id": req_id, "action": "map_asset",
                                                     "value": a["tag"], "back": back},
                                 f"確認條文 {r['clause_id']} 適用於 {a['tag']}（升為 B 使用者確認對應）")
        cards.append(f"""<div class="card"><b>{e(r['clause_id'])} × {e(tag)}</b>
        <span class="tag ev-{e(r['evaluation'])}">{e(EVAL_LABEL[r['evaluation']])}</span>
        <span class="tag lk-{e(r['link_type'])}">{e(LINK_LABEL[r['link_type']])}</span>
        <span class="tag st-{e(r['review_status'])}">{e(REVIEW_LABEL[r['review_status']])}</span>
        <p>變更內容：{e(r['change'])}</p>
        <div class="grid2"><div>舊版來源：{src_html(pid, r['old_source'])}</div><div>新版來源：{src_html(pid, r['new_source'])}</div></div>
        <p>設備：{e(tag)}／{e(a['location'])}／{e(a['category'])}；高度原值 {e(a['height_raw'] or '—')} {e(a['height_unit_raw'] or '（無單位）')}
        {('（= ' + e(a['height_mm']) + ' mm）') if a['height_mm'] and (a['height_unit_raw'] or '').lower() != 'mm' else ''}；基準 {e(DATUM_LABELS.get(a['height_datum'], '未提供'))}
        ｜設備來源：{src_html(pid, r['asset_source'], show_text=False)}</p>
        <p>關聯依據：{e(r['link_basis'])}</p>
        <p>判定理由：{e('；'.join(r['reasons']) or '—')}</p>
        <p>缺少資料：{e('、'.join(r['missing']) or '—')}</p>
        <p>建議確認事項：{e('；'.join(r['suggestions']) or '—')}</p>
        {('<p class="muted">確認備註：' + e(r['review_note']) + '</p>') if r['review_note'] else ''}
        <div>{acts}</div></div>""")
    links = lambda key, d: " ".join(f'<a href="{e(url(f"/p/{pid}/impacts", **{**{"evaluation": fe, "link": fl, "status": fs}, key: k}))}">{e(v)}</a>'
                                     for k, v in [("", "全部"), *d.items()])
    body = (f"<p>判定：{links('evaluation', EVAL_LABEL)}<br>關聯：{links('link', LINK_LABEL)}<br>確認狀態：{links('status', REVIEW_LABEL)}</p>"
            f"<p>共 {len(rows)} 筆。{unread_html(c, pid)}</p><p>只有 A、B 為已確認關聯；C 為推導候選並顯示依據。本頁不使用百分比信心分數。</p>"
            + ("".join(cards) or '<p class="muted">（無資料）</p>'))
    return h.page(pid, "受影響設備候選", body, "impacts")


def v_issues(h: Handler, pid: str):
    c = h.app.db._conn()
    out = []
    for s in issue_rows(c, pid):
        ev = "".join(f'<div>{e(ROLE_LABEL.get(x["role"], x["role"]))}{("（" + e(x["note"]) + "）") if x["note"] else ""}：{src_html(pid, x["source"])}</div>'
                     for x in s["evidence"] if x["source"])
        act = (h.f(f"/p/{pid}/review", {"entity_type": "issue", "entity_id": s["issue_id"], "action": "resolve",
                                        "back": f"/p/{pid}/issues"}, "標記已處理",
                   extra_html='<input type="text" name="note" placeholder="處理說明（必填，例如採用哪個來源與依據）" size="50" required> ')
               if s["status"] == "open" else
               f'已處理：{e(s["resolution_note"])} ' + h.f(f"/p/{pid}/revoke", {"seq": s["resolution_seq"], "back": f"/p/{pid}/issues"},
                                                           f"撤回 #{s['resolution_seq']}"))
        out.append(f'<div class="card"><span class="tag {"st-conflicting" if s["category"] == "conflict" else "st-needs_review"}">'
                   f'{e(CATEGORY_LABEL.get(s["category"], s["category"]))}</span> <b>{e(s["message"])}</b> <span class="muted">({e(s["kind"])})</span>{ev}<div>{act}</div></div>')
    return h.page(pid, "衝突與缺證據", "".join(out) or '<p class="muted">（無）</p>', "issues")


def v_requirements(h: Handler, pid: str):
    c = h.app.db._conn()
    rs = ReviewState(c, pid)
    st = llm.status()
    rows = []
    for r in requirement_rows(c, pid, rs):
        last = rs.status("requirement", r["id"], {"confirm", "not_applicable"})
        back = f"/p/{pid}/requirements"
        acts = (h.f(f"/p/{pid}/review", {"entity_type": "requirement", "entity_id": r["id"], "action": "confirm", "back": back}, "確認條文")
                + " " + h.f(f"/p/{pid}/review", {"entity_type": "requirement", "entity_id": r["id"], "action": "not_applicable",
                                                 "back": back}, "確認不適用"))
        if last:
            acts += " " + h.f(f"/p/{pid}/revoke", {"seq": last["seq"], "back": back}, f"撤回 #{last['seq']}")
        for m in r["mappings"]:
            acts += f'<br>對應 {e(m["tag"])} ' + h.f(f"/p/{pid}/revoke", {"seq": m["seq"], "back": back}, f"撤回 #{m['seq']}")
        acts += "<br>" + h.f(f"/p/{pid}/review", {"entity_type": "requirement", "entity_id": r["id"], "action": "map_asset", "back": back},
                             "建立使用者對應", extra_html='<input type="text" name="value" placeholder="設備編號" size="8"> ')
        src = source_ref(c, r["span_id"])
        val = f'{e(r["value_raw"] or "—")} {e(r["unit_raw"] or ("（無單位）" if r["value_raw"] else ""))}'
        rows.append([e(r["clause_id"] or "—"), e(f'{r["original_name"]} / {r["revision"] or "版次未載明"}'), src_html(pid, src),
                     e(r["parameter"] or "—"), e({"eq": "應為", "min": "不低於", "max": "不高於"}.get(r["comparator"], "—")), val,
                     e(DATUM_LABELS.get(r["datum"], "未標示")), e(APPLIC_LABEL[r["applicability_status"]] + (f'：{r["applicability_text"]}' if r["applicability_text"] else "")),
                     e("規則" if r["origin"] == "rule" else "LLM 候選"),
                     f'<span class="tag st-{e(r["effective_status"])}">{e(REQ_STATUS_LABEL[r["effective_status"]])}</span>', acts])
    llm_html = ""
    if st["available"]:
        vopts = "".join(f'<option value="{e(v["id"])}">{e(v["original_name"])}</option>' for v in
                        h.app.db.query("SELECT * FROM document_version WHERE project_id=? AND kind='requirement'", (pid,)))
        mopts = "".join(f"<option>{e(m)}</option>" for m in st["models"])
        llm_html = h.f(f"/p/{pid}/llm", {}, "以本機 LLM 產生條文候選", extra_html=f'<select name="version">{vopts}</select><select name="model">{mopts}</select> ')
    else:
        llm_html = f'<span class="muted">本機 LLM 不可用：{e(st["reason"])}</span>'
    body = (f'<div class="card">{llm_html}<p class="muted">LLM 只建立候選（需人工確認），不會自動升級為已確認或強制。</p></div>'
            + table(["條號", "文件／版次", "來源", "參數", "比較", "數值", "基準", "適用性", "來源方式", "狀態", "人工確認"], rows))
    return h.page(pid, "條文", body, "requirements")


def p_llm(h: Handler, pid: str):
    r = llm.extract_candidates(h.app, pid, h.form.get("version", ""), h.form.get("model", ""))
    _redirect(f"/p/{pid}/requirements", f"LLM 候選：新增 {r['created']} 筆" + (f"（略過：{r['reason']}）" if r["skipped"] else ""))


def v_meetings(h: Handler, pid: str):
    c = h.app.db._conn()
    rows = []
    for d in h.app.db.query("SELECT * FROM decision WHERE project_id=? ORDER BY version_id, span_id", (pid,)):
        rows.append([e(MEETING_KIND[d["kind"]]), e(d["text"]), e(d["speaker"] or "—"), e(d["owner"] or "（未提及）"),
                     e(d["due_date"] or (f'（原文「{d["due_raw"]}」，未含完整日期）' if d["due_raw"] else "（未提及）")),
                     e(d["timestamp"] or "—"), src_html(pid, source_ref(c, d["span_id"]))])
    body = ('<p class="muted">只抽取明確標示為「決議／待辦／待確認」的內容；建議、討論與提問不改寫為決議。'
            '工具產生的建議只出現在影響候選，不混入會議結論。</p>'
            + table(["類型", "內容", "發言者", "負責人", "期限", "時間戳", "原文與位置"], rows))
    return h.page(pid, "會議紀錄抽取", body, "meetings")


def v_span(h: Handler, pid: str, sid: str):
    c = h.app.db._conn()
    ref = source_ref(c, sid)
    if ref is None:
        raise LookupError(sid)
    span = c.execute("SELECT * FROM source_span WHERE id=? AND project_id=?", (sid, pid)).fetchone()
    if span is None:
        raise LookupError(sid)
    ver = c.execute("SELECT * FROM document_version WHERE id=?", (span["version_id"],)).fetchone()
    ctx = c.execute("SELECT * FROM source_span WHERE version_id=? AND seq BETWEEN ? AND ? ORDER BY seq",
                    (span["version_id"], span["seq"] - 2, span["seq"] + 2)).fetchall()
    ctx_html = "".join(f'<pre class="src{" hl" if s["id"] == sid else ""}">[{e(format_locator(s))}]\n{e(s["text"])}</pre>' for s in ctx)
    raw_html = ""
    if span["locator_kind"] == "text_lines" and Path(ver["blob_path"]).is_file():
        from ..parsers.text import decode_bytes
        text, _ = decode_bytes(Path(ver["blob_path"]).read_bytes())
        lines = text.splitlines()
        a, b = span["line_start"], span["line_end"]
        raw_html = "<h3>原始檔案對應行（自保存副本讀取）</h3><pre class='src'>" + "\n".join(
            f"{n:>5}{' ▶' if a <= n <= b else '  '} {e(lines[n - 1])}" for n in range(max(1, a - 2), min(len(lines), b + 2) + 1)) + "</pre>"
    meta = table(["欄位", "值"], [[e(k), e(v)] for k, v in [
        ("檔名", ref["file"]), ("原始路徑（匯入時）", ver["original_path"]), ("SHA-256", ref["sha256"]),
        ("文件編號", ref["doc_code"] or "—"), ("版次", ref["revision"] or "未載明"), ("解析器", ref["parser"]),
        ("位置", ref["locator_text"]), ("PDF 實體頁", span["pdf_page"] or "—"),
        ("印刷頁碼", span["printed_page"] or ("未辨識" if span["locator_kind"] == "pdf_page_paragraph" else "—")),
        ("座標", json.dumps(ref["bbox"], ensure_ascii=False) if ref["bbox"] else "解析器未提供"), ("片段 ID", sid)]])
    body = f'<div class="card">{meta}</div><div class="card"><h3>片段原文（前後文）</h3>{ctx_html}{raw_html}</div>'
    return h.page(pid, "來源證據", body, "")


def v_reviews(h: Handler, pid: str):
    rows = []
    revoked = {r["revokes_seq"] for r in h.app.db.query("SELECT revokes_seq FROM review WHERE project_id=? AND revokes_seq IS NOT NULL", (pid,))}
    for r in h.app.db.query("SELECT * FROM review WHERE project_id=? ORDER BY seq DESC", (pid,)):
        act = ""
        if r["action"] != "revoke" and r["seq"] not in revoked:
            act = h.f(f"/p/{pid}/revoke", {"seq": r["seq"], "back": f"/p/{pid}/reviews"}, "撤回",
                      extra_html='<input type="text" name="note" placeholder="撤回理由" size="12"> ')
        elif r["seq"] in revoked:
            act = '<span class="muted">已撤回</span>'
        rows.append([e(r["seq"]), e(r["created_at"]), e(r["entity_type"]), f'<code>{e(r["entity_id"])}</code>', e(r["action"]),
                     e(r["value"] or ""), e(r["note"] or ""), e(r["revokes_seq"] or ""), act])
    body = ('<p class="muted">紀錄只新增不修改；撤回會新增一筆指向原紀錄的撤回紀錄。</p>'
            + table(["#", "時間（UTC）", "對象", "ID", "動作", "值", "備註", "撤回 #", ""], rows))
    return h.page(pid, "人工確認與撤回紀錄", body, "reviews")


def p_review(h: Handler, pid: str):
    h.project(pid)
    et, eid, act = h.form.get("entity_type", ""), h.form.get("entity_id", ""), h.form.get("action", "")
    _ensure_entity(h, pid, et, eid)
    with h.app.db.connect() as c:
        seq = add_review(c, pid, et, eid, act, value=h.form.get("value") or None, note=h.form.get("note") or None)
    recompute(h.app, pid)
    _redirect(h.form.get("back") or f"/p/{pid}/", f"已記錄確認 #{seq}")


def _ensure_entity(h: Handler, pid: str, et: str, eid: str):
    table_by = {"impact": "impact", "requirement": "requirement", "pair": "version_pair", "issue": "issue"}
    if et not in table_by or not h.app.db.one(f"SELECT 1 FROM {table_by[et]} WHERE id=? AND project_id=?", (eid, pid)):
        raise InputError("找不到要確認的對象（可能已因重新計算而不存在）")


def p_revoke(h: Handler, pid: str):
    with h.app.db.connect() as c:
        seq = revoke_review(c, pid, int(h.form.get("seq", "0") or 0), note=h.form.get("note") or None)
    recompute(h.app, pid)
    _redirect(h.form.get("back") or f"/p/{pid}/reviews", f"已撤回（紀錄 #{seq}）")


def v_jobs(h: Handler, pid: str):
    jobs = h.app.db.query("SELECT * FROM job WHERE project_id=? ORDER BY created_at DESC", (pid,))
    out, running = [], False
    label = {"queued": "排隊中", "running": "執行中", "succeeded": "完成", "partial": "部分完成（有檔案失敗）", "failed": "失敗",
             "cancelled": "已取消", "interrupted": "已中斷（可續跑）", "timed_out": "逾時"}
    for j in jobs:
        running |= j["status"] in ("running", "queued")
        steps = h.app.db.query("SELECT * FROM job_step WHERE job_id=? ORDER BY ord", (j["id"],))
        done = sum(1 for s in steps if s["status"] == "done")
        srows = []
        params = loads(j["params_json"], {})
        for s in steps:
            what = s["step"]
            if s["step"] == "ingest":
                spec = params["inputs"][int(s["item"])]
                what = f'匯入 {Path(spec["path"]).name}（{KIND_LABEL[spec["kind"]]}）'
            elif s["step"] == "analyze":
                what = "分析（配對／差異／衝突／影響）"
            elif s["step"] == "export":
                what = "匯出報告"
            srows.append([e(what), e(s["status"]), e(s["attempts"]), e(s["error"] or ""), e(s["outcome"] or "")])
        acts = ""
        if j["status"] in ("failed", "partial", "cancelled", "interrupted", "timed_out"):
            acts += h.f(f"/p/{pid}/jobs/{j['id']}/resume", {}, "續跑（略過已完成步驟）", btn_cls="primary")
        if j["status"] in ("running", "queued"):
            acts += h.f(f"/p/{pid}/jobs/{j['id']}/cancel", {}, "取消", btn_cls="danger")
        out.append(f'<div class="card"><b>{e(j["id"])}</b> 狀態：{e(label.get(j["status"], j["status"]))}　進度 {done}/{len(steps)}'
                   f'　建立 {e(j["created_at"])}　時限 {e(int(j["timeout_s"]))} 秒　重試上限 {e(j["max_retries"])}'
                   + (f'<div class="err">{e(j["error"])}</div>' if j["error"] else "")
                   + table(["步驟", "狀態", "嘗試次數", "失敗原因", "結果"], srows) + f"<p>{acts}</p></div>")
    return h.page(pid, "工作進度", "".join(out) or '<p class="muted">（尚無工作）</p>', "jobs", refresh=3 if running else None)


def p_job_resume(h: Handler, pid: str, jid: str):
    job = h.app.db.one("SELECT * FROM job WHERE id=? AND project_id=?", (jid, pid))
    if job is None:
        raise LookupError(jid)
    h.server.runner.requeue(jid)
    h.server.runner.run_in_background(jid)
    _redirect(f"/p/{pid}/jobs", "已續跑")


def p_job_cancel(h: Handler, pid: str, jid: str):
    h.server.runner.cancel(jid)
    _redirect(f"/p/{pid}/jobs", "已要求取消（於目前步驟結束後停止）")


def v_search(h: Handler, pid: str):
    q = h.q.get("q", "")
    ver = h.q.get("version", "")
    versions = h.app.db.query("SELECT * FROM document_version WHERE project_id=? ORDER BY import_seq", (pid,))
    opts = '<option value="">全部版次</option>' + "".join(
        f'<option value="{e(v["id"])}"{" selected" if v["id"] == ver else ""}>{e(v["original_name"])}（版次 {e(v["revision"] or "未載明")}）</option>'
        for v in versions)
    res = search(h.app.db, pid, q, [ver] if ver else None) if q else []
    rows = [[e(r["file"]), e(r["revision"] or "未載明"), f'<a href="/p/{e(pid)}/span/{e(r["span_id"])}">{e(r["text"][:200])}</a>'] for r in res]
    mode = f'（搜尋方式：{e(res[0]["mode"])}）' if res else ""
    body = (f'<form method="get"><input type="text" name="q" value="{e(q)}" size="40"> <select name="version">{opts}</select> '
            f'<button type="submit">搜尋</button></form><p>結果 {len(res)} 筆 {mode}（僅限本專案）</p>'
            + table(["檔名", "版次", "片段"], rows))
    return h.page(pid, "搜尋", body, "search")


def v_export(h: Handler, pid: str):
    base = h.app.project_dir(pid) / "exports"
    rows = []
    if base.is_dir():
        for d in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True):
            links = " ".join(f'<a href="/p/{e(pid)}/exports/{e(d.name)}/{e(f.name)}">{e(f.name)}</a>' for f in sorted(d.iterdir()))
            rows.append([e(d.name), links])
    body = (h.f(f"/p/{pid}/export", {}, "產生報告（HTML／Markdown／CSV／JSON）", btn_cls="primary")
            + (f"<p>{unread}</p>" if (unread := unread_html(h.app.db._conn(), pid)) else "")
            + f'<p class="muted">輸出目錄：{e(base)}</p>' + table(["批次", "檔案"], rows))
    return h.page(pid, "匯出報告", body, "export")


def p_export(h: Handler, pid: str):
    h.project(pid)
    paths = export_all(h.app, pid)
    _redirect(f"/p/{pid}/export", f"已匯出 {len(paths)} 個檔案")


def g_export_file(h: Handler, pid: str, batch: str, name: str):
    h.project(pid)
    base = (h.app.project_dir(pid) / "exports").resolve()
    p = (base / batch / name).resolve()
    if base not in p.parents or not p.is_file():
        raise LookupError(name)
    ctype = {".html": "text/html; charset=utf-8", ".md": "text/markdown; charset=utf-8",
             ".csv": "text/csv; charset=utf-8", ".json": "application/json; charset=utf-8"}.get(p.suffix, "application/octet-stream")
    disp = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(p.name)}"} if p.suffix != ".html" else {}
    return p.read_bytes(), ctype, disp


SEG = r"[A-Za-z0-9_\-]+"
ROUTES = [
    ("GET", r"/", v_home),
    ("POST", r"/projects", p_create_project),
    ("GET", rf"/p/(?P<pid>{SEG})/?", v_overview),
    ("POST", rf"/p/(?P<pid>{SEG})/recompute", p_recompute),
    ("GET", rf"/p/(?P<pid>{SEG})/import", v_import),
    ("POST", rf"/p/(?P<pid>{SEG})/import", p_import),
    ("GET", rf"/p/(?P<pid>{SEG})/documents", v_documents),
    ("GET", rf"/p/(?P<pid>{SEG})/pairs", v_pairs),
    ("POST", rf"/p/(?P<pid>{SEG})/pair/create", p_pair_create),
    ("GET", rf"/p/(?P<pid>{SEG})/diff", v_diff),
    ("GET", rf"/p/(?P<pid>{SEG})/impacts", v_impacts),
    ("GET", rf"/p/(?P<pid>{SEG})/issues", v_issues),
    ("GET", rf"/p/(?P<pid>{SEG})/requirements", v_requirements),
    ("POST", rf"/p/(?P<pid>{SEG})/llm", p_llm),
    ("GET", rf"/p/(?P<pid>{SEG})/meetings", v_meetings),
    ("GET", rf"/p/(?P<pid>{SEG})/span/(?P<sid>{SEG})", v_span),
    ("GET", rf"/p/(?P<pid>{SEG})/reviews", v_reviews),
    ("POST", rf"/p/(?P<pid>{SEG})/review", p_review),
    ("POST", rf"/p/(?P<pid>{SEG})/revoke", p_revoke),
    ("GET", rf"/p/(?P<pid>{SEG})/jobs", v_jobs),
    ("POST", rf"/p/(?P<pid>{SEG})/jobs/(?P<jid>{SEG})/resume", p_job_resume),
    ("POST", rf"/p/(?P<pid>{SEG})/jobs/(?P<jid>{SEG})/cancel", p_job_cancel),
    ("GET", rf"/p/(?P<pid>{SEG})/search", v_search),
    ("GET", rf"/p/(?P<pid>{SEG})/export", v_export),
    ("POST", rf"/p/(?P<pid>{SEG})/export", p_export),
    ("GET", rf"/p/(?P<pid>{SEG})/exports/(?P<batch>{SEG})/(?P<name>[A-Za-z0-9_.\-]+)", g_export_file),
]


def serve(app: App, port: int = 8765, host: str = "127.0.0.1") -> RadarServer:
    return RadarServer(app, port=port, host=host)
