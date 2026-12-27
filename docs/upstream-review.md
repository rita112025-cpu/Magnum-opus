# 上游專案審查（upstream review）

- 查閱日期：2026-10-14（UTC）
- 查閱方式：以 `git clone --depth 1` 取得各 repo 預設分支最新提交，**僅閱讀**，未在本專案中執行上游程式碼（IfcOpenShell 例外：其 PyPI 0.9.0 版本被安裝為選配 adapter 的測試依賴，見下文）。
- 本審查只使用公開來源；未帶入任何公司文件、程式碼或其他機密內容。
- 不以 GitHub stars 或宣傳文字作為決策依據；以下「可採用／不採用」皆依實際讀到的檔案內容與依賴宣告判斷。
- 本專案未複製任何上游原始碼。

## 總表

| 專案 | 查閱 commit | 版本（來源） | 授權（來源檔） | 本專案採用方式 |
|---|---|---|---|---|
| docling-project/docling | `6fadbae317b09c4dd4051c0f1fc1746c6baf04bc`（2026-10-14） | docling-slim 2.139.0（`pyproject.toml` 第 7 行） | MIT（`LICENSE`） | 選配 adapter，**預設停用**，未於本環境測試 |
| microsoft/markitdown | `4cc9fa17653d695d64fb9eee5b33d4de55ff84e8`（2026-10-03） | 0.1.8（`packages/markitdown/src/markitdown/__about__.py`） | MIT（`LICENSE`） | 選配 adapter，僅作無頁碼來源的後備，未於本專案 venv 測試 |
| langchain-ai/langgraph | `6cd26d0e219cc0d546792b05df6838b0e32c52bd`（2026-10-14） | langgraph 1.2.15、langgraph-checkpoint-sqlite 3.1.2（各自 `pyproject.toml`） | MIT（`LICENSE`） | **不引入**；只借鏡「每個任務的寫入持久化＋中斷續跑」概念，自行以標準函式庫實作 |
| IfcOpenShell/IfcOpenShell | `d41b4fefe38069d4adee29be312bb7cadbf57b7a`（2026-10-14） | repo `VERSION` 為 0.9.1；本專案使用 PyPI `ifcopenshell==0.9.0` | LGPL-3.0-or-later（`README.md` 授權表、`COPYING.LESSER`、`src/ifcopenshell-python/pyproject.toml` 第 14 行） | 選配 IFC adapter（獨立 requirements 檔），已用合成 IFC 測試 |

## docling

**實際查閱檔案**

- `README.md`：功能列表（含「Local execution capabilities for sensitive data and air-gapped environments」）、安裝方式 `pip install docling`、宣稱支援 macOS／Linux／Windows。
- `LICENSE`：MIT。
- `pyproject.toml`：`requires-python = '>=3.10,<4.0'`；基本依賴（pydantic、docling-core、requests 等）；`format-pdf`（pypdfium2、docling-parse）；`models-local`（`torch>=2.2.2`、`torchvision`、`docling-ibm-models`、`accelerate`、`transformers` 等）；`standard` extra 包含 `models-local` 與 `feat-ocr-rapidocr`。
- `packages/docling/pyproject.toml`：`docling` 元套件只依賴 `docling-slim[standard]==2.139.0`，也就是 `pip install docling` 會帶入 `models-local`（torch 等）。
- `docs/usage/advanced_options.md`：「By default, models are downloaded automatically upon first usage」；離線用法為 `docling-tools models download` 預先下載，並以 `PdfPipelineOptions(artifacts_path=...)` 指定本機模型目錄。
- `docling/document_converter.py`：`DocumentConverter`（第 488 行）、`PdfFormatOption`（第 301 行）、`convert(..., raises_on_error=True)`。
- `docling/datamodel/base_models.py`：`ConversionStatus`（pending／started／failure／success／partial_success／skipped）。
- `docling/pipeline/standard_pdf_pipeline.py`：`iterate_items()` 與 `element.prov[0].page_no`、`.bbox` 的使用方式。
- PyPI `docling_core-2.101.1` wheel（解壓閱讀，未安裝）：`types/doc/common/reference.py` 中 `ProvenanceItem(page_no, bbox, charspan)`；`types/doc/base.py` 中 `BoundingBox(l, t, r, b, coord_origin)`；METADATA `License-Expression: MIT`。

**可採用部分**：每個文字項目帶 `page_no` 與 `bbox` 的來源位置模型，正好符合「頁面座標僅在解析器實際提供時保存」的需求。`impact_radar/parsers/optional.py` 的 `DoclingAdapter` 依上述 API 撰寫。

**授權義務**：MIT──散布 docling 時須保留其版權與授權聲明。本專案不散布 docling，由使用者自行安裝。

**依賴成本**：標準安裝會帶入 torch／transformers 等大型套件，首次使用預設自動下載模型。

**Windows 限制**：README 宣稱支援 Windows。【無法驗證】本次未在 Windows 實測，也未在本環境安裝 docling。

**不採用為核心的理由**

1. 預設會自動下載模型，違反「不自動下載模型」。因此 adapter 只在使用者設定 `IMPACT_RADAR_DOCLING_ARTIFACTS`（本機模型目錄）時才啟用，並強制 `HF_HUB_OFFLINE=1`。
2. 依賴量大，不適合「核心功能無重型依賴即可運作」的要求。
3. adapter 在獨立子程序中執行並設有逾時，失敗時回報為「解析失敗」，不影響核心。

**未驗證**：`DoclingAdapter` 沒有任何自動化測試（未安裝 docling），屬於「部分完成」。

## markitdown

**實際查閱檔案**

- `README.md`：開頭安全提示（「MarkItDown performs I/O with the privileges of the current process」）與 Security Considerations（不信任的輸入需先限制路徑、URI 與網路目標）。
- `LICENSE`：MIT。
- `packages/markitdown/pyproject.toml`：核心依賴 `beautifulsoup4`、`requests`、`markdownify`、`magika~=0.6.1`、`charset-normalizer`、`defusedxml`；extras：`pdf = ["pdfminer.six>=20251230", "pdfplumber>=0.11.9"]`、`docx = ["mammoth~=1.11.0", "lxml"]`、`xlsx = ["pandas", "openpyxl"]`。
- `src/markitdown/_base_converter.py`：`DocumentConverterResult` 只有 `markdown` 與選用的 `title`。
- `src/markitdown/converters/_pdf_converter.py`：以 pdfminer／pdfplumber 逐頁擷取，但輸出合併成單一 Markdown。
- `src/markitdown/_markitdown.py`：`convert_local()`。
- PyPI `magika 0.6.3` 的 `requires_dist`：Windows 需 `onnxruntime<=1.20.1`（原生依賴）。

**可採用部分**：作為 PPTX／HTML／EPUB 等格式的後備文字轉換。`MarkItDownAdapter` 以 `convert_local()` 呼叫，並設 `enable_plugins=False`。

**授權義務**：MIT──散布時保留授權聲明。本專案不散布。

**依賴成本**：核心依賴就包含 magika，而 magika 會帶入 onnxruntime（原生 DLL）。

**Windows 限制**：onnxruntime 在 Windows 有版本上限（magika 的依賴宣告）。【無法驗證】本次未在 Windows 實測。

**不採用為主要解析器的理由**：輸出只有 Markdown，沒有頁碼、段落或座標等來源位置，無法滿足「證據必須可追溯到 PDF 實體頁／段落」。因此只排在所有具來源位置的 adapter 之後，且其位置一律標示為「轉換後 Markdown 的行號，非原檔頁碼」。

**未驗證**：系統 Python 有 markitdown 0.1.7，但本專案 venv 未安裝，`MarkItDownAdapter` 沒有自動化測試，屬於「部分完成」。

## langgraph

**實際查閱檔案**

- `README.md`：Durable execution、Human-in-the-loop 的描述。
- `LICENSE`：MIT。
- `libs/langgraph/pyproject.toml`：依賴 `langchain-core>=1.4.7,<2`、`langgraph-checkpoint`、`langgraph-sdk`、`langgraph-prebuilt`、`xxhash`、`pydantic`。
- `libs/checkpoint-sqlite/pyproject.toml`：依賴 `aiosqlite`、`sqlite-vec`。
- `libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/__init__.py`：`checkpoints` 表（thread_id、checkpoint_ns、checkpoint_id、parent_checkpoint_id）與 `writes` 表（以 task_id＋idx 為主鍵的待寫入資料）。

**可採用部分（僅概念）**：以「工作 ID＋步驟＋項目」為主鍵持久化每個步驟的狀態與結果，中斷後只重跑未完成項目。本專案的 `job_step` 表（`impact_radar/db.py`、`impact_radar/jobs.py`）採用相同概念，但完全自行實作。

**授權義務**：未引入、未複製程式碼，不產生義務。

**依賴成本**：需 langchain-core、pydantic、xxhash 等；SQLite checkpointer 另需 aiosqlite、sqlite-vec。

**不採用的理由**

1. 本專案流程是固定的線性步驟（匯入→分析→匯出），不需要圖狀狀態機或 LLM agent 執行框架。
2. 核心必須在無 LLM、無第三方套件下運作；引入 langchain-core 等依賴沒有對應的效益。
3. 「人工確認」以只增不改的審查紀錄表實作，比框架內的 interrupt 機制更容易稽核與匯出。

## IfcOpenShell

**實際查閱檔案**

- `README.md`：授權表（ifcopenshell-python、ifccsv、ifcdiff 等為 LGPL-3.0-or-later；Bonsai 為 GPL-3.0-or-later）。
- `COPYING`（GPL-3.0）、`COPYING.LESSER`（LGPL-3.0）。
- `VERSION`：0.9.1。
- `src/ifcopenshell-python/README.md`、`pyproject.toml`：`requires-python = ">=3.11,<3.16"`、`license = "LGPL-3.0-or-later"`；依賴 shapely、numpy、isodate、python-dateutil、lark、pyparsing。
- `src/ifcopenshell-python/ifcopenshell/__init__.py`：`open()`。
- `src/ifcopenshell-python/ifcopenshell/util/element.py`：`get_psets()`。
- 已安裝的 `ifcopenshell==0.9.0`：以 `inspect.signature` 確認 `api.root.create_entity`、`api.unit.add_si_unit`／`assign_unit`、`api.pset.add_pset`／`edit_pset`、`api.aggregate.assign_object`、`api.spatial.assign_container`、`util.element.get_container`、`util.unit.calculate_unit_scale` 的實際簽章。
- PyPI JSON：0.9.0 有 py310–py315 的 win_amd64 wheel；numpy 2.5.4 的 win_amd64 wheel 只有 cp312 以上，shapely 2.2.0 從 cp311 起。

**可採用部分**：讀取 IFC 中的 `IfcElement`（GlobalId、Tag、Name、ObjectType、所屬樓層）及直接附掛的 `IfcPropertySingleValue`。只有 `IfcLengthMeasure` 型別才套用專案長度單位。

**授權義務**：LGPL-3.0-or-later。本專案以 `import` 動態使用、不修改也不隨附 ifcopenshell，由使用者自行從 PyPI 安裝（`requirements-ifc.txt`）。若日後要「隨附散布」，必須提供 LGPL 授權文本，並保留使用者替換該函式庫的能力。【推測】目前的使用方式不會使本專案程式碼受 LGPL 傳染，但此為授權解讀，建議由法務確認。

**依賴成本**：約 50 MB 原生 wheel 加上 numpy、shapely。

**Windows 限制**：依上述 wheel 清單，`requirements-ifc.txt` 的固定版本只適用 Python 3.12／3.13。【無法驗證】本次未在 Windows 實測。

**不採用的部分**：幾何、碰撞（ifcclash）與差異（ifcdiff）不在第一版範圍，不使用；也不從 IFC 推導高度基準。

## 其他引入的套件（非指定審查對象）

| 套件 | 版本 | 授權（查證來源） | 用途 |
|---|---|---|---|
| pypdf | 6.17.0 | BSD-3-Clause（PyPI `license_expression`） | 選配 PDF 文字（實體頁＋/PageLabels） |
| openpyxl | 3.1.5 | MIT（PyPI `license` 欄位與 classifier） | 選配 XLSX 設備表（工作表／儲存格） |
| pytest | 8.4.2 | MIT（PyPI `license` 欄位與 classifier） | 測試 |
| playwright | 1.56.0 | Apache-2.0（已安裝 wheel 的 METADATA `License-Expression`） | UI 測試（瀏覽器另行安裝） |

各套件的間接依賴（如 et_xmlfile、greenlet、numpy、shapely）授權未逐一查證；正式散布前請以 `pip-licenses` 或各套件 METADATA 再確認。
