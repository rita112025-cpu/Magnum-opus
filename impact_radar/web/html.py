"""Tiny HTML helpers. Every dynamic value goes through `e()` (HTML escape)."""
from __future__ import annotations

import html
from urllib.parse import quote, urlencode

CSS = """
*{box-sizing:border-box}body{font-family:"Microsoft JhengHei","Noto Sans TC","PingFang TC",sans-serif;margin:0;color:#1f2328;background:#f6f8fa}
header{background:#24292f;color:#fff;padding:10px 20px}header a{color:#fff;text-decoration:none;margin-right:14px}
header .brand{font-weight:bold;margin-right:24px}main{padding:16px 20px;max-width:1400px}
nav.sub a{display:inline-block;margin:0 6px 6px 0;padding:4px 10px;background:#fff;border:1px solid #d0d7de;border-radius:6px;text-decoration:none;color:#0969da}
nav.sub a.on{background:#0969da;color:#fff}
table{border-collapse:collapse;width:100%;background:#fff;font-size:14px}th,td{border:1px solid #d0d7de;padding:6px;vertical-align:top;text-align:left}
th{background:#eaeef2}.card{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:10px 14px;margin-bottom:10px}
.tag{display:inline-block;padding:1px 6px;border-radius:10px;font-size:12px;border:1px solid #aaa;margin-right:4px}
.ev-does_not_meet{background:#ffebe9;border-color:#cf222e}.ev-meets{background:#dafbe1;border-color:#1a7f37}
.ev-undeterminable{background:#fff8c5;border-color:#bf8700}.ev-not_applicable,.ev-requirement_removed{background:#eaeef2}
.lk-A_explicit_id{background:#ddf4ff}.lk-B_user_mapping{background:#dafbe1}.lk-C_text_candidate{background:#fff1e5;border-style:dashed}
.st-confirmed{background:#dafbe1}.st-rejected{background:#eaeef2}.st-pending{background:#fff8c5}
.st-conflicting{background:#ffebe9}.st-needs_review{background:#fff8c5}.st-not_applicable{background:#eaeef2}
pre.src{white-space:pre-wrap;background:#f6f8fa;border-left:3px solid #0969da;padding:6px 10px;margin:4px 0}
.muted{color:#57606a;font-size:13px}.flash{background:#ddf4ff;border:1px solid #54aeff;padding:8px;margin-bottom:12px}
.err{background:#ffebe9;border:1px solid #cf222e;padding:8px;margin-bottom:12px}
b.err{display:inline-block;padding:1px 8px;margin:0 4px}
form.inline{display:inline}input[type=text],textarea,select{font:inherit;padding:4px;border:1px solid #d0d7de;border-radius:4px}
textarea{width:100%}button{font:inherit;padding:3px 10px;border-radius:6px;border:1px solid #d0d7de;background:#f6f8fa;cursor:pointer}
button.primary{background:#1f883d;color:#fff;border-color:#1a7f37}button.danger{color:#cf222e}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.hl{background:#fff8c5}
"""

NAV = [("", "總覽"), ("import", "匯入與執行"), ("documents", "文件與版次"), ("pairs", "版本配對"), ("diff", "新舊版差異"),
       ("impacts", "受影響設備"), ("issues", "衝突與缺證據"), ("requirements", "條文"), ("meetings", "會議紀錄"),
       ("reviews", "確認與撤回紀錄"), ("jobs", "工作進度"), ("search", "搜尋"), ("export", "匯出報告")]


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def url(path: str, **params) -> str:
    params = {k: v for k, v in params.items() if v not in (None, "")}
    return path + ("?" + urlencode(params) if params else "")


def layout(title: str, body: str, pid: str | None = None, project_name: str | None = None, active: str = "",
           flash: str | None = None, error: str | None = None, refresh: int | None = None) -> str:
    sub = ""
    if pid:
        sub = '<nav class="sub">' + "".join(
            f'<a class="{"on" if key == active else ""}" href="/p/{quote(pid)}/{key}">{e(label)}</a>' for key, label in NAV
        ) + "</nav>"
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    msgs = (f'<div class="flash">{e(flash)}</div>' if flash else "") + (f'<div class="err">{e(error)}</div>' if error else "")
    proj = f" ／ {e(project_name)}" if project_name else ""
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">{meta}
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(title)}｜工程變更影響雷達</title>
<style>{CSS}</style></head><body><header><a class="brand" href="/">Magnum Opus｜工程變更影響雷達</a>{proj}</header>
<main>{sub}{msgs}<h1>{e(title)}</h1>{body}</main></body></html>"""


def table(headers: list[str], rows: list[list[str]], raw: bool = True) -> str:
    """rows contain already-escaped HTML fragments (use e() when building them)."""
    h = "".join(f"<th>{e(x)}</th>" for x in headers)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{b}</table>" if rows else '<p class="muted">（無資料）</p>'


def form(action: str, fields: dict, button: str, csrf: str, cls: str = "inline", btn_cls: str = "",
         extra_html: str = "") -> str:
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())
    return (f'<form class="{cls}" method="post" action="{e(action)}"><input type="hidden" name="csrf" value="{e(csrf)}">'
            f'{hidden}{extra_html}<button class="{btn_cls}" type="submit">{e(button)}</button></form>')
