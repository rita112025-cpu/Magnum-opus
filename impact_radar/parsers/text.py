"""Plain text / Markdown parser (stdlib). Locator: 1-based line range."""
from __future__ import annotations

import re

from .base import ParseResult, Span

VERSION = "text-0.1.0"

# A line starting with one of these begins a new span even without a blank line.
BLOCK_START = re.compile(
    r"^\s*("
    r"#{1,6}\s"                                  # markdown heading
    r"|[-*+]\s"                                  # list item
    r"|\d+(?:\.\d+)+[\s　]"                  # clause 3.2.1
    r"|\d+[.)、][\s　]"                      # 1. / 1) / 1、
    r"|第\s*[0-9一二三四五六七八九十百]+\s*條"
    r"|\[?\d{1,2}:\d{2}(?::\d{2})?\]?"           # transcript timestamp
    r"|[（(]\s*[0-9一二三四五六七八九十]+\s*[)）]"
    r"|\|"                                       # markdown table row
    r"|(文件編號|版次|版本|標題|文件名稱|日期)\s*[:：]"
    r")"
)

ENCODINGS = ("utf-8-sig", "cp950", "big5hkscs")


def decode_bytes(data: bytes) -> tuple[str, str]:
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("unknown", data[:1], 0, 1, "無法以 UTF-8 / CP950 / Big5-HKSCS 解碼")


def split_lines_to_spans(text: str, locator_kind: str = "text_lines", **extra) -> list[Span]:
    spans: list[Span] = []
    cur: list[str] = []
    cur_start = 0
    last_line = 0

    def flush():
        nonlocal cur
        if cur:
            spans.append(Span(text="\n".join(cur).strip(), locator_kind=locator_kind,
                              line_start=cur_start, line_end=last_line, **extra))
        cur = []

    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            flush()
            continue
        if cur and BLOCK_START.match(line):
            flush()
        if not cur:
            cur_start = i
        cur.append(line.rstrip())
        last_line = i
    flush()
    for n, s in enumerate(spans, start=1):
        s.paragraph = n
    return spans


class TextAdapter:
    name = "builtin-text"
    extensions = (".txt", ".md", ".markdown")
    optional = False
    isolated = False

    def version(self) -> str:
        return VERSION

    def available(self) -> tuple[bool, str]:
        return True, "內建"

    def parse(self, path: str) -> ParseResult:
        with open(path, "rb") as fh:
            data = fh.read()
        try:
            text, enc = decode_bytes(data)
        except UnicodeDecodeError as exc:
            return ParseResult("failed", self.name, VERSION, error=f"文字編碼無法辨識：{exc.reason}")
        spans = split_lines_to_spans(text)
        status = "parsed" if spans else "empty"
        return ParseResult(status, self.name, VERSION, spans, meta={"encoding": enc})
