"""Optional third-party parser adapters.

Each adapter imports its package lazily, reports availability with a reason,
and runs in an isolated subprocess (see worker.py) so that a crash in a
native library or a hang cannot take down the core application.
"""
from __future__ import annotations

import importlib.util
import os

from .base import ParseResult, Span
from .text import split_lines_to_spans


def _disabled(name: str) -> bool:
    # IMPACT_RADAR_DISABLE_OPTIONAL=all  or  =pypdf,markitdown
    v = os.environ.get("IMPACT_RADAR_DISABLE_OPTIONAL", "").strip().lower()
    return v == "all" or name in {x.strip() for x in v.split(",") if x.strip()}


def missing_package(adapter) -> bool:
    """The adapter's package (same name as the adapter) is not installed, and it is not switched off either."""
    return not _disabled(adapter.name) and importlib.util.find_spec(adapter.name) is None


def _pkg_version(dist: str) -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version(dist)
    except PackageNotFoundError:
        return "unknown"


class PypdfAdapter:
    """PDF text via pypdf (BSD-3-Clause, pure Python).

    Locator: physical page index (1-based) + paragraph ordinal within the page
    + line range within the page's extracted text. printed_page is filled only
    when the PDF declares /PageLabels; otherwise NULL. pypdf text extraction
    gives no coordinates, so bbox stays NULL.
    """

    name = "pypdf"
    install_command = "setup.bat --with-optional"
    extensions = (".pdf",)
    optional = True
    isolated = True

    def version(self) -> str:
        return f"pypdf-{_pkg_version('pypdf')}"

    def available(self) -> tuple[bool, str]:
        if _disabled("pypdf"):
            return False, "已由 IMPACT_RADAR_DISABLE_OPTIONAL 停用"
        if importlib.util.find_spec("pypdf") is None:
            return False, "未安裝 pypdf（requirements-optional.txt）"
        return True, "可用"

    def parse(self, path: str) -> ParseResult:
        import pypdf

        ver = self.version()
        try:
            reader = pypdf.PdfReader(path)
            if reader.is_encrypted:
                return ParseResult("failed", self.name, ver, error="PDF 已加密，無法解析")
            root = reader.trailer["/Root"]
            has_labels = "/PageLabels" in root
            labels = reader.page_labels if has_labels else None
            spans: list[Span] = []
            for i, page in enumerate(reader.pages):
                text = page.extract_text() or ""
                for s in split_lines_to_spans(text, locator_kind="pdf_page_paragraph",
                                              pdf_page=i + 1,
                                              printed_page=(labels[i] if labels else None)):
                    spans.append(s)
        except Exception as exc:  # pypdf raises many types on malformed input
            return ParseResult("failed", self.name, ver, error=f"PDF 解析失敗：{type(exc).__name__}: {str(exc)[:200]}")
        if not spans:
            return ParseResult("empty", self.name, ver,
                               meta={"note": "PDF 沒有可抽取文字（可能為掃描影像；第一版不做 OCR）"})
        return ParseResult("parsed", self.name, ver, spans, meta={"page_count": len(reader.pages),
                                                                  "has_page_labels": has_labels})


class MarkItDownAdapter:
    """MarkItDown (MIT). Output is Markdown only: no page / coordinate provenance.

    Locator: block ordinal and line range *within the converted Markdown*, not
    within the original file. Use only when no adapter with page provenance is
    available for the format.
    """

    name = "markitdown"
    install_command = '.venv\\Scripts\\python -m pip install "markitdown[pptx]"'
    extensions = (".pptx", ".xlsx", ".html", ".htm", ".epub")
    optional = True
    isolated = True

    def version(self) -> str:
        return f"markitdown-{_pkg_version('markitdown')}"

    def available(self) -> tuple[bool, str]:
        if _disabled("markitdown"):
            return False, "已由 IMPACT_RADAR_DISABLE_OPTIONAL 停用"
        if importlib.util.find_spec("markitdown") is None:
            return False, "未安裝 markitdown"
        return True, "可用（無頁碼來源位置）"

    def parse(self, path: str) -> ParseResult:
        from markitdown import MarkItDown

        ver = self.version()
        try:
            result = MarkItDown(enable_plugins=False).convert_local(path)
        except Exception as exc:
            return ParseResult("failed", self.name, ver, error=f"MarkItDown 轉換失敗：{type(exc).__name__}: {str(exc)[:200]}")
        spans = split_lines_to_spans(result.markdown or "", locator_kind="markdown_block")
        return ParseResult("parsed" if spans else "empty", self.name, ver, spans,
                           meta={"note": "位置為轉換後 Markdown 的行號，非原檔頁碼"})


class DoclingAdapter:
    """Docling (MIT). Provides page_no and bbox per item.

    Model weights are NOT downloaded by this application: the adapter is
    available only when IMPACT_RADAR_DOCLING_ARTIFACTS points to a local model
    directory prepared by the user, and HF_HUB_OFFLINE=1 is forced.
    Not exercised by the automated tests in this repository (docling is not
    installed in the test environment).
    """

    name = "docling"
    extensions = (".pdf",)
    optional = True
    isolated = True

    def version(self) -> str:
        return f"docling-{_pkg_version('docling')}"

    def available(self) -> tuple[bool, str]:
        if _disabled("docling"):
            return False, "已由 IMPACT_RADAR_DISABLE_OPTIONAL 停用"
        if importlib.util.find_spec("docling") is None:
            return False, "未安裝 docling"
        art = os.environ.get("IMPACT_RADAR_DOCLING_ARTIFACTS")
        if not art or not os.path.isdir(art):
            return False, "未設定本機模型目錄 IMPACT_RADAR_DOCLING_ARTIFACTS（避免自動下載模型）"
        return True, "可用"

    def parse(self, path: str) -> ParseResult:
        os.environ["HF_HUB_OFFLINE"] = "1"
        from docling.datamodel.base_models import ConversionStatus, InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        ver = self.version()
        try:
            opts = PdfPipelineOptions(artifacts_path=os.environ["IMPACT_RADAR_DOCLING_ARTIFACTS"])
            conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
            res = conv.convert(path, raises_on_error=False)
        except Exception as exc:
            return ParseResult("failed", self.name, ver, error=f"Docling 轉換失敗：{type(exc).__name__}: {str(exc)[:200]}")
        if res.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            return ParseResult("failed", self.name, ver, error=f"Docling 狀態：{res.status}")
        spans: list[Span] = []
        para_by_page: dict[int, int] = {}
        for item, _level in res.document.iterate_items():
            text = getattr(item, "text", None)
            if not text or not text.strip():
                continue
            prov = item.prov[0] if getattr(item, "prov", None) else None
            page = prov.page_no if prov else None
            bbox = None
            if prov is not None:
                b = prov.bbox
                bbox = {"l": b.l, "t": b.t, "r": b.r, "b": b.b, "origin": str(b.coord_origin)}
            para_by_page[page or 0] = para_by_page.get(page or 0, 0) + 1
            spans.append(Span(text=text.strip(), locator_kind="pdf_page_paragraph", pdf_page=page,
                              paragraph=para_by_page[page or 0], bbox=bbox))
        return ParseResult("parsed" if spans else "empty", self.name, ver, spans,
                           meta={"partial": res.status == ConversionStatus.PARTIAL_SUCCESS})


class OpenpyxlAdapter:
    """XLSX via openpyxl (MIT). Locator: sheet name + cell range of the row.

    Only the first worksheet is treated as a table (header in row 1); other
    sheets are listed in meta and ignored. Formulas are read as cached values
    (data_only=True); a formula cell never calculated by Excel yields None.
    """

    name = "openpyxl"
    install_command = "setup.bat --with-optional"
    extensions = (".xlsx",)
    optional = True
    isolated = True

    def version(self) -> str:
        return f"openpyxl-{_pkg_version('openpyxl')}"

    def available(self) -> tuple[bool, str]:
        if _disabled("openpyxl"):
            return False, "已由 IMPACT_RADAR_DISABLE_OPTIONAL 停用"
        if importlib.util.find_spec("openpyxl") is None:
            return False, "未安裝 openpyxl"
        return True, "可用"

    def parse(self, path: str) -> ParseResult:
        import openpyxl
        from openpyxl.utils import get_column_letter

        ver = self.version()
        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            return ParseResult("failed", self.name, ver, error=f"XLSX 無法開啟：{type(exc).__name__}")
        try:
            ws = wb.worksheets[0]
            rows = list(ws.iter_rows(values_only=True))
            other = [s.title for s in wb.worksheets[1:]]
            title = ws.title
        finally:
            wb.close()
        if not rows or not any(c not in (None, "") for c in rows[0]):
            return ParseResult("empty", self.name, ver)
        header = [("" if h is None else str(h)).strip() for h in rows[0]]
        spans, records = [], []
        for idx, row in enumerate(rows[1:], start=2):
            cells = ["" if c is None else str(c) for c in row]
            if not any(c.strip() for c in cells):
                continue
            rec = {header[i] if i < len(header) and header[i] else f"_col{i+1}": cells[i] for i in range(len(cells))}
            last = get_column_letter(max(1, len(cells)))
            spans.append(Span(text=",".join(cells), locator_kind="xlsx_row", sheet=title,
                              cell=f"A{idx}:{last}{idx}", csv_row=idx))
            records.append({"csv_row": idx, "cells": rec, "label": f"工作表「{title}」第 {idx} 列"})
        return ParseResult("parsed" if spans else "empty", self.name, ver, spans,
                           meta={"header": header, "records": records, "sheet": title, "ignored_sheets": other})


class IfcAdapter:
    """IFC equipment export via IfcOpenShell (LGPL-3.0-or-later, optional, not bundled).

    Produces a table like a CSV export so the same column mapping applies:
    fixed columns GlobalId / Tag / Name / IfcClass / ObjectType / Storey, plus one
    column per property "PsetName.PropName" from property sets attached directly
    to the element (type-inherited psets are not read in v1).

    A "<column>__unit" column is emitted only when the property value is a typed
    IfcLengthMeasure without its own unit and the project length unit is exactly
    m / cm / mm. Untyped numbers (e.g. IfcReal) get no unit. No geometry is read;
    height datums are never inferred from IFC and must come from a column or an
    explicit user declaration. Locator: IFC entity "#<step id> <GlobalId>".
    """

    name = "ifcopenshell"
    install_command = "setup.bat --with-ifc"
    extensions = (".ifc",)
    optional = True
    isolated = True

    def version(self) -> str:
        return f"ifcopenshell-{_pkg_version('ifcopenshell')}"

    def available(self) -> tuple[bool, str]:
        if _disabled("ifcopenshell"):
            return False, "已由 IMPACT_RADAR_DISABLE_OPTIONAL 停用"
        if importlib.util.find_spec("ifcopenshell") is None:
            return False, "未安裝 ifcopenshell（選配，LGPL-3.0）"
        return True, "可用（僅讀屬性，不讀幾何）"

    def install_problem(self) -> str:
        """Why the installed package cannot work here, or "".

        Kept apart from available(): the package is installed, so the advice to install it
        that comes with an unavailable adapter would be wrong.
        """
        from ifc_check import install_path_problem  # light module: does not import ifcopenshell
        return install_path_problem()

    def parse(self, path: str) -> ParseResult:
        problem = self.install_problem()  # must come first: the crash cannot be caught
        if problem:
            return ParseResult("failed", self.name, self.version(), error=problem)
        import ifcopenshell
        import ifcopenshell.util.element as ue
        import ifcopenshell.util.unit as uu

        ver = self.version()
        try:
            f = ifcopenshell.open(path)
            scale = uu.calculate_unit_scale(f)
        except Exception as exc:
            return ParseResult("failed", self.name, ver, error=f"IFC 無法開啟：{type(exc).__name__}: {str(exc)[:200]}")
        unit = {1.0: "m", 0.01: "cm", 0.001: "mm"}.get(round(scale, 9))
        fixed = ["GlobalId", "Tag", "Name", "IfcClass", "ObjectType", "Storey"]
        rows, pset_cols = [], set()
        for el in f.by_type("IfcElement"):
            container = ue.get_container(el)
            cells = {"GlobalId": el.GlobalId, "Tag": getattr(el, "Tag", None) or "", "Name": el.Name or "",
                     "IfcClass": el.is_a(), "ObjectType": getattr(el, "ObjectType", None) or "",
                     "Storey": (container.Name if container is not None else "") or ""}
            for rel in getattr(el, "IsDefinedBy", []) or []:
                if not rel.is_a("IfcRelDefinesByProperties"):
                    continue
                pdef = rel.RelatingPropertyDefinition
                if not pdef.is_a("IfcPropertySet"):
                    continue
                for prop in pdef.HasProperties or []:
                    if not prop.is_a("IfcPropertySingleValue") or prop.NominalValue is None:
                        continue
                    col = f"{pdef.Name}.{prop.Name}"
                    cells[col] = str(prop.NominalValue.wrappedValue)
                    pset_cols.add(col)
                    if prop.NominalValue.is_a("IfcLengthMeasure") and prop.Unit is None and unit:
                        cells[col + "__unit"] = unit
                        pset_cols.add(col + "__unit")
            rows.append((el.id(), el.GlobalId, cells))
        if not rows:
            return ParseResult("empty", self.name, ver, meta={"note": "IFC 中沒有 IfcElement"})
        header = fixed + sorted(pset_cols)
        spans, records = [], []
        for n, (sid, gid, cells) in enumerate(rows, start=2):
            rec = {h: cells.get(h, "") for h in header}
            ref = f"#{sid} {gid}"
            spans.append(Span(text=" | ".join(f"{h}={rec[h]}" for h in header if rec[h]),
                              locator_kind="ifc_entity", csv_row=n, entity_ref=ref))
            records.append({"csv_row": n, "cells": rec, "label": f"IFC 實體 {ref}"})
        return ParseResult("parsed", self.name, ver, spans,
                           meta={"header": header, "records": records, "project_length_unit": unit or f"scale={scale}"})
