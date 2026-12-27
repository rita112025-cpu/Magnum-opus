# 資料結構

儲存位置：`<資料目錄>/radar.db`（SQLite，WAL 模式）。資料表定義見 `impact_radar/db.py`。
資料目錄預設為程式目錄下的 `data/`，也可用環境變數 `IMPACT_RADAR_DATA` 或 `--data-dir` 指定。

```mermaid
erDiagram
    project ||--o{ document_version : has
    document ||--o{ document_version : "versions (by doc_code)"
    document_version ||--o{ source_span : "parsed into"
    source_span ||--o{ requirement : "clause text"
    source_span ||--o{ asset : "table row / IFC entity"
    source_span ||--o{ decision : "meeting line"
    document_version ||--o{ version_pair : "old / new"
    version_pair ||--o{ clause_change : diff
    clause_change ||--o{ impact : "x linked asset"
    asset ||--o{ impact : ""
    evidence_link }o--|| source_span : cites
    review }o--|| impact : "human decisions (append-only)"
    job ||--o{ job_step : "persisted progress"
```

## 實體對照（規格名稱 → 資料表）

| 規格實體 | 資料表 | 說明 |
|---|---|---|
| Document | `document` | 同一文件編號（取自文件**內容**）的版本群組，由分析步驟重新產生 |
| DocumentVersion | `document_version` | 一份匯入內容；主鍵 = hash(專案, SHA-256)，所以相同內容重新匯入不會新增版本，同名不同內容則會成為新版本 |
| SourceSpan | `source_span` | 可定位的原文片段（見下方「證據可追溯欄位」） |
| Requirement | `requirement` | 條文；`status` 為自動狀態，有效狀態要再疊加人工審查（見下文） |
| Asset | `asset` | 設備表的一列，或 IFC 的一個實體 |
| Decision | `decision` | 會議抽取結果；`kind` = decision（決議）／action_item（待辦）／open_question（未決問題） |
| Issue | `issue` | 衝突與缺證據；`category` = conflict／missing_evidence／data_quality／parse／pairing |
| EvidenceLink | `evidence_link` | 任一實體與 SourceSpan 的引用關係，含角色（source、old_source、new_source、asset_row、conflict_source_N、supporting_decision） |
| Job | `job`、`job_step` | 長時間工作與每個步驟的持久化狀態 |
| （人工確認） | `review` | 只新增、不修改的審查紀錄；撤回是另一筆指向原紀錄的資料 |

## 證據可追溯欄位

| 欄位 | 位置 | 規則 |
|---|---|---|
| 來源檔案 ID | `source_span.version_id` → `document_version.id` | |
| SHA-256 | `document_version.sha256` | 匯入時計算；複製到 `projects/<id>/blobs/<sha256><副檔名>` 後再次核對 |
| 版次 | `document_version.revision` | 只取自文件內容（例如「版次：B」），找不到就留空並產生缺證據事項 |
| 解析器版本 | `document_version.parser_name`／`parser_version` | |
| PDF 實體頁 | `source_span.pdf_page` | 檔案中的第幾頁（從 1 起算） |
| 印刷頁碼 | `source_span.printed_page` | **只在 PDF 宣告 /PageLabels 時填入**，否則留空；不以實體頁冒充 |
| 段落 | `source_span.paragraph` | PDF 為頁內第幾段；DOCX 為 `<w:p>` 的序號 |
| 行號 | `line_start`／`line_end` | TXT／MD 為原檔行號；PDF 為該頁抽取文字的行號 |
| 工作表／儲存格 | `sheet`／`cell` | XLSX |
| CSV 列號 | `csv_row` | 標題列為第 1 列 |
| IFC 實體 | `entity_ref` | `#<STEP id> <GlobalId>` |
| 座標 | `bbox_json` | 只在解析器實際提供時保存（目前只有 docling adapter 會提供） |

## 條文狀態與適用性（分開記錄）

- 適用性：`requirement.applicability_status` = applies／not_applicable／unknown，另存原文 `applicability_text`。「本條不適用於本案」判為 not_applicable；「不適用於機房」只是部分排除，維持 unknown 並記為「排除：機房」。
- 狀態（有效值）：
  - `confirmed`：人工確認（`review` action = confirm），且沒有未解決的衝突
  - `conflicting`：有未解決的衝突事項（同版本同條號內容不同，或會議決議數值與文件不同）
  - `needs_review`：預設值；規則與 LLM 抽取都從這裡開始
  - `not_applicable`：人工確認不適用
- LLM 候選（`origin = llm_candidate`）的 `obligation` 固定為 `candidate`。程式中沒有任何自動路徑會寫入 confirm 或 mandatory。

## 設備關聯與判定

| 關聯 | 條件 | 是否視為已確認 |
|---|---|---|
| A 明確編號 | 條文原文出現的設備編號，與設備表的設備編號完全相同（不分大小寫） | 是 |
| B 使用者確認 | `review`：requirement／map_asset，未撤回 | 是 |
| C 文字候選 | 條文沒有列出任何設備編號，但條文文字包含設備表的「設備種類」字串 | 否，只顯示推導依據 |

判定值：`does_not_meet`（不符合候選）、`meets`、`undeterminable`、`not_applicable`、`requirement_removed`。

- 判 `meets`（符合）必須同時成立：關聯為 A 或 B、條文已人工確認、條文與設備都有數值與單位、高度基準相同、文件有版次、沒有衝突、條文只有單一高度數值。
- 判 `does_not_meet` 需要相同的數值條件，但不要求條文已確認。它只是候選，必須經人工確認。
- 任一條件不足時判 `undeterminable`，並在 `missing_json` 列出缺少的資料、在 `reasons_json` 說明原因。
- 不使用百分比信心分數。

## 衍生資料與冪等性

`analysis.recompute()` 在單一交易內刪除後重建以下資料：配對、差異、衝突、影響，以及 stage = analysis 的事項與證據連結。重建的依據只有已匯入的版本與 `review` 紀錄。所有 ID 都由輸入內容決定，因此：

- 重新計算的結果完全相同。
- 審查紀錄以這些固定 ID 指向對象，重新計算後仍然有效。
- 中斷後續跑，與一次完成的結果相同（驗收第 12 項有測試）。
