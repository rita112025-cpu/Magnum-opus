# Magnum Opus｜工程變更影響雷達

將「要求文件改版」「BIM 設備表」「會議決議」連結起來，產出**可追溯**的變更影響候選清單與待確認事項。

- 每項影響都附上：變更內容、舊版／新版來源（檔名、版次、行號或頁碼、SHA-256）、設備、關聯依據、確認狀態、缺少的資料，以及建議確認事項。
- 判定是規則式且保守的：資料不足（單位、高度基準、版次、適用範圍、來源衝突）時判為「無法判定」，不會自動判為符合。
- 所有影響都只是**候選**，需要人工確認。不使用百分比信心分數。
- 範例與測試只使用 `samples/synthetic/` 的**合成資料**，示範結果不代表任何現場結論。

## 部署條件

- Windows 10／11，不需系統管理員權限，不需 Docker、WSL、雲端 API 或付費服務。
- Python 3.11 以上（python.org 安裝程式可選「僅為目前使用者安裝」）。
- 核心功能只用 Python 標準函式庫，安裝時不下載任何套件。
- 服務只綁定 `127.0.0.1`；不上傳資料、不含遙測、不自動下載模型。
- 原始檔案只讀取，並**複製**到專案資料目錄（不搬移、不修改）；輸出集中在資料目錄。

> 【部分驗證】自動化測試在 Linux（Python 3.13.16）與 Windows 11（Python 3.12.10，56 passed／3 skipped）上執行過；核心示範與環境檢查也已在 Windows 通過。`setup.bat`／`start.bat` 的互動流程、Chromium UI 測試與 ifcopenshell 測試尚未在 Windows 驗證。詳見 `docs/acceptance-report.md`。

## 快速開始（Windows）

```bat
setup.bat                 :: 建立 .venv 並檢查 Python／SQLite（不下載套件）
setup.bat --with-optional :: 選配：PDF（pypdf）、XLSX（openpyxl），會從 PyPI 下載
setup.bat --with-ifc      :: 選配：IFC（ifcopenshell，約 50 MB，需 Python 3.12/3.13）
start.bat                 :: 啟動 http://127.0.0.1:8765/（可加連接埠：start.bat 8766）
```

## 合成資料端到端操作

```mermaid
flowchart LR
    A[建立專案] --> B[匯入與執行：輸入 CSV 路徑 → 讀取欄位 → 確認欄位對應]
    B --> C[填入舊版／新版要求文件與會議逐字稿路徑 → 建立工作]
    C --> D[工作進度：看到「完成」或失敗原因／續跑]
    D --> E[版本配對：確認依據]
    E --> F[新舊版差異]
    F --> G[受影響設備：確認／否決／撤回；C 候選可升為 B]
    G --> H[衝突與缺證據：填寫處理說明]
    H --> I[匯出報告：HTML／Markdown／CSV／JSON]
```

1. 一鍵建立示範專案（CLI）：`.venv\Scripts\python -m impact_radar demo`，再執行 `start.bat`。
2. 或在網頁上操作：
   1. 首頁 → 建立專案。
   2. 「匯入與執行」→ 設備表路徑填 `samples\synthetic\bim_equipment.csv` → 按「讀取欄位」→ 逐欄確認對應。
   3. 要求文件填兩行：`samples\synthetic\req_SYN-REQ-001_revA.md`、`samples\synthetic\req_SYN-REQ-001_revB.md`；會議填 `samples\synthetic\meeting_transcript.txt` → 建立工作並執行。
   4. 依上圖檢視各頁。
3. 用合成資料應看到以下結果（對應驗收項目）：
   - 3.2.1：3300 mm → 3600 mm。SP-101／SP-102 為 A 明確編號對應，判定「不符合（候選）」；SP-102 原值為 330 cm，等於 3300 mm。
   - 3.2.2：330 cm → 3300 mm，判為「等值改寫」，不產生影響。
   - 3.2.3（缺基準）、3.2.4（缺單位）、3.3.1（絕對標高 vs FFL）：無法判定，並列出缺少的資料。
   - 3.2.5：條文載明不適用，判為不適用。
   - 3.4.1：文件 1500 mm 與會議決議 1200 mm 衝突，兩個來源都保留。
   - 3.7.1：緊急照明為 C 文字候選；確認對應後升為 B。

## CLI

```text
python -m impact_radar status                      # 解析器／Ollama 狀態與降級原因
python -m impact_radar demo                        # 合成資料端到端
python -m impact_radar run --project P --requirement OLD.md --requirement NEW.md \
       --assets eq.csv --mapping mapping.json --meeting m.txt [--export]
python -m impact_radar jobs --project P
python -m impact_radar resume JOB_ID
python -m impact_radar export --project P [--out DIR]
python -m impact_radar serve [--port 8765] [--no-browser]
```

共用選項：`--data-dir DIR`（或環境變數 `IMPACT_RADAR_DATA`）。

## 選配元件

| 元件 | 用途 | 未安裝／未啟動時 |
|---|---|---|
| pypdf | PDF（實體頁、/PageLabels 印刷頁碼） | 工作為「部分完成」，列出缺少的套件與安裝指令；補裝後重新匯入同一檔案即可 |
| openpyxl | XLSX 設備表 | 同上 |
| ifcopenshell | IFC 設備屬性 | 同上 |
| docling | PDF 版面與座標（需自行準備本機模型目錄 `IMPACT_RADAR_DOCLING_ARTIFACTS`） | 預設停用 |
| markitdown | PPTX／HTML 等的後備轉換（無頁碼） | 匯入這些格式時同 pypdf |
| Ollama | 本機 LLM，只產生條文**候選**（位址 `IMPACT_RADAR_OLLAMA_URL`，限 loopback） | 首頁顯示降級原因；核心功能不受影響 |

## 文件

- `docs/upstream-review.md`：docling／markitdown／langgraph／IfcOpenShell 審查
- `docs/data-model.md`：資料結構、狀態與判定規則
- `docs/adapter-contract.md`：解析器、欄位對應、LLM 的契約
- `docs/maintenance.md`：維護、流程圖、已知限制
- `docs/ifc-check.md`：IFC 送審前自檢（獨立指令 `python -m ifc_check`）
- `docs/acceptance-report.md`：驗收報告（實際指令與結果）
