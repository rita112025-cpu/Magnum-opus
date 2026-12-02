"""CSV parser (stdlib). Locator: CSV record row number (header = row 1)."""
from __future__ import annotations

import csv
import io

from .base import ParseResult, Span
from .text import decode_bytes

VERSION = "csv-0.1.0"


class CsvAdapter:
    name = "builtin-csv"
    extensions = (".csv",)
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
            return ParseResult("failed", self.name, VERSION, error=f"CSV 編碼無法辨識：{exc.reason}")
        try:
            sample = text[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            reader = csv.reader(io.StringIO(text, newline=""), dialect)
            rows = list(reader)
        except csv.Error as exc:
            return ParseResult("failed", self.name, VERSION, error=f"CSV 格式錯誤：{exc}")
        rows = [r for r in rows]
        if not rows or not any(c.strip() for c in rows[0]):
            return ParseResult("empty", self.name, VERSION, meta={"encoding": enc})
        header = [h.strip() for h in rows[0]]
        spans: list[Span] = []
        records = []
        for idx, row in enumerate(rows[1:], start=2):
            if not any(c.strip() for c in row):
                continue
            rec = {header[i] if i < len(header) else f"_col{i+1}": (row[i] if i < len(row) else "")
                   for i in range(max(len(header), len(row)))}
            spans.append(Span(text=",".join(row), locator_kind="csv_row", csv_row=idx))
            records.append({"csv_row": idx, "cells": rec})
        status = "parsed" if spans else "empty"
        return ParseResult(status, self.name, VERSION, spans,
                           meta={"encoding": enc, "header": header, "records": records,
                                 "delimiter": getattr(dialect, "delimiter", ",")})
