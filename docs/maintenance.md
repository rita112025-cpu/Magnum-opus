# 維護說明

## 目錄結構

| 路徑 | 內容 |
|---|---|
| `impact_radar/db.py` | SQLite 結構（schema version 1） |
| `impact_radar/app.py` | 專案、匯入、來源檔複製、事項／證據寫入 |
| `impact_radar/parsers/` | 解析器 adapter（見 `docs/adapter-contract.md`） |
| `impact_radar/extract.py` | 規則式條文、會議、文件中繼資料抽取 |
| `impact_radar/units.py` | 單位換算與高度基準分類 |
| `impact_radar/assets.py` | 設備表欄位對應 |
| `impact_radar/analysis.py` | 配對、差異、衝突、影響、判定 |
| `impact_radar/review.py` | 只新增的人工審查紀錄 |
| `impact_radar/jobs.py`、`pipeline.py` | 持久化工作與流程步驟 |
| `impact_radar/report.py`、`export.py` | 報告模型與 HTML／MD／CSV／JSON 輸出 |
| `impact_radar/search.py` | 專案／版次範圍內的全文搜尋 |
| `impact_radar/llm.py` | 選配本機 Ollama |
| `impact_radar/web/` | 本機網頁介面 |
| `samples/synthetic/` | 合成測試資料 |
| `tests/` | 單元、整合、驗收、UI 測試 |
| `tools/` | Windows 環境檢查、PDF 測試檔產生器 |

## 流程

```mermaid
flowchart TD
    A[匯入檔案路徑] --> B[計算 SHA-256／複製到 blobs]
    B --> C[解析 adapter]
    C -->|requirement| D[條文抽取]
    C -->|asset_table| E[欄位對應 → 設備]
    C -->|meeting| F[決議／待辦／未決問題]
    D --> G[版本配對（文件編號＋版次）]
    G -->|模糊配對| G2[待人工確認]
    G2 -->|確認| H
    G -->|可排序| H[條文差異]
    H --> I[衝突偵測（同條號、會議 vs 文件）]
    F --> I
    E --> J[設備關聯 A/B/C 與判定]
    I --> J
    J --> K[影響候選]
    K --> L[人工確認／否決／撤回]
    L -->|重新計算| G
    K --> M[匯出 HTML/MD/CSV/JSON]
```

## 工作（Job）生命週期

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> succeeded
    running --> partial: 有單一檔案失敗或缺選配套件
    running --> failed: 分析步驟失敗
    running --> cancelled: 使用者取消
    running --> timed_out: 超過時限
    running --> interrupted: 程式中止後重新啟動時偵測
    partial --> queued: 續跑
    failed --> queued: 續跑
    cancelled --> queued: 續跑
    timed_out --> queued: 續跑
    interrupted --> queued: 續跑
```

- 續跑只執行未完成（pending／failed）的步驟；已完成步驟不重跑。例外：有檔案要重新匯入時，分析與匯出會重跑，否則結果不含補上的檔案。
- 「有 N 個檔案未讀取，結果不完整」的 N（`report.unread_files()`）：專案中解析失敗或不支援的檔案，加上最近一次匯入工作中未能匯入的檔案（例如找不到檔案）。
- 暫時性錯誤（OSError、SQLite busy、TimeoutError）最多重試 `max_retries` 次（預設 2）。
- 取消與逾時於步驟之間檢查；選配解析子程序會拿到剩餘時間作為逾時。
- 限制：`recover_interrupted()` 於服務或 CLI 啟動時，把所有 `running` 工作標為 interrupted。假設同一資料目錄同時只有一個程式在執行工作；若同時開啟 CLI 與網頁服務執行工作，可能誤標。

## 常見維護作業

| 作業 | 指令 |
|---|---|
| 安裝（核心） | `setup.bat` |
| 安裝選配解析器 | `setup.bat --with-optional`、`setup.bat --with-ifc` |
| 安裝測試工具 | `setup.bat --dev`，再執行 `.venv\Scripts\python -m playwright install chromium`（會下載瀏覽器，屬明確的另外一步） |
| 執行測試 | `.venv\Scripts\python -m pytest -q` |
| 重新產生 PDF 測試檔 | `.venv\Scripts\python tools\make_pdf_fixtures.py` |
| 環境檢查 | `.venv\Scripts\python -m impact_radar status` |
| 備份 | 複製整個資料目錄（`radar.db`、`radar.db-wal`、`projects/`）；建議先停止服務 |
| 日誌 | `<資料目錄>/logs/radar.log`（輪替 3 份，每份 2 MB；不記錄文件內文，並遮蔽 token／password 等字樣） |

## 修改規則時的注意事項

- 規則變更（`extract.py`、`analysis.py`）後，執行「重新計算分析」即可套用到既有資料；`EXTRACTOR_VERSION`（`impact_radar/__init__.py`）請一併遞增，條文列會記錄抽取器版本。
- 抽取器變更會改變條文 ID 嗎？條文 ID = hash(版本, 條號, 首段 span)，不含抽取結果本身；只要分段方式不變，ID 與人工審查紀錄就能延續。若修改 `parsers/text.py` 的分段規則，span ID 可能改變，舊的審查紀錄會指向不存在的對象（審查紀錄本身保留，不會刪除）。
- 新增判定條件時，請同時在 `suggestions_for()` 加上對應的建議確認事項，並補測試。
- 不得加入百分比信心分數；不得讓任何自動路徑寫入 `review` 表。

## 已知限制（第一版）

- 只自動比對**高度**；尺寸、其他參數僅顯示差異。
- 條號辨識依「3.2.1」或「第 N 條」格式；無條號的文件無法逐條比對（會產生缺證據事項）。
- 範圍型條文（同時有下限與上限）不自動判定。
- DOCX 不提供頁碼（Word 頁碼取決於排版）。
- 掃描影像 PDF 不做 OCR，結果為「無內容」。
- 不直接解析 DWG／RVT／NWD；IFC 只讀屬性，不讀幾何；不做碰撞或施工可行性判斷。
- Windows 上，程式資料夾路徑若含有系統字碼頁無法表示的字元（例如繁中 Windows 上的簡體字），IFC 匯入會回報失敗並說明原因；IFC 檔與資料目錄的位置不受影響。建議程式放在只含英文與數字的路徑。
- 網頁介面無帳號與權限控管（僅限本機使用）；審查紀錄的 `reviewer` 欄位目前不由介面填入。
