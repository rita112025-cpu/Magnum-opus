"""DOCX parser using only zipfile + ElementTree.

Locator: paragraph ordinal of <w:p> elements in word/document.xml body order
(1-based, counting empty paragraphs and table-cell paragraphs). Word's own
page numbers are layout-dependent and are not available, so pages stay NULL.
"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET

from .base import ParseResult, Span

VERSION = "docx-0.1.0"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_XML_BYTES = 64 * 1024 * 1024


class DocxAdapter:
    name = "builtin-docx"
    extensions = (".docx",)
    optional = False
    isolated = False

    def version(self) -> str:
        return VERSION

    def available(self) -> tuple[bool, str]:
        return True, "內建"

    def parse(self, path: str) -> ParseResult:
        try:
            with zipfile.ZipFile(path) as zf:
                info = zf.getinfo("word/document.xml")
                if info.file_size > MAX_XML_BYTES:
                    return ParseResult("failed", self.name, VERSION, error="document.xml 過大，拒絕解析")
                root = ET.fromstring(zf.read(info))
        except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
            return ParseResult("failed", self.name, VERSION, error=f"DOCX 結構無法讀取：{type(exc).__name__}")
        body = root.find(f"{W}body")
        spans = []
        if body is not None:
            for n, p in enumerate(body.iter(f"{W}p"), start=1):
                parts = []
                for node in p.iter():
                    if node.tag == f"{W}t" and node.text:
                        parts.append(node.text)
                    elif node.tag == f"{W}tab":
                        parts.append("\t")
                text = "".join(parts).strip()
                if text:
                    spans.append(Span(text=text, locator_kind="docx_paragraph", paragraph=n))
        return ParseResult("parsed" if spans else "empty", self.name, VERSION, spans)
