"""Parser adapter contract.

An adapter turns one source file into a list of `Span`s. Every span carries a
locator that can be resolved back to the original file. Adapters must never
invent locators: fields the underlying tool does not provide stay None.

Result statuses (distinct on purpose):
  parsed       spans were produced
  empty        the file was read successfully but contains no text
  failed       the parser raised / crashed / timed out (NOT "no data")
  unsupported  no available adapter can read this format
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


@dataclass
class Span:
    text: str
    locator_kind: str
    pdf_page: int | None = None
    printed_page: str | None = None
    paragraph: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    sheet: str | None = None
    cell: str | None = None
    csv_row: int | None = None
    timestamp: str | None = None
    bbox: dict | None = None
    entity_ref: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParseResult:
    status: str
    parser_name: str
    parser_version: str
    spans: list[Span] = field(default_factory=list)
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ParseResult":
        spans = [Span(**s) for s in d.get("spans", [])]
        return cls(d["status"], d["parser_name"], d["parser_version"], spans,
                   d.get("error"), d.get("meta") or {})


class ParserAdapter(Protocol):
    name: str
    extensions: tuple[str, ...]
    optional: bool        # requires a third-party package
    isolated: bool        # run in a subprocess with timeout

    def version(self) -> str: ...

    def available(self) -> tuple[bool, str]: ...

    def parse(self, path: str) -> ParseResult: ...


class ParserError(Exception):
    pass
