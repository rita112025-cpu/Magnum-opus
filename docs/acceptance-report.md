# 驗收報告

- 執行日期：2026-10-15（UTC）
- 執行環境：Linux 6.18（雲端容器）、Python 3.13.16、SQLite 3.45.1、Chromium（Playwright 1.56.0 對應版本）
- 資料：全部使用 `samples/synthetic/` 與測試中臨時產生的**合成資料**
- **Windows：部分實測（見下節）。** 核心環境檢查、venv 建立、示範工作與測試已在 Windows 執行；`setup.bat`／`start.bat` 的完整流程（含 `pause`）與瀏覽器 UI 測試尚未以互動方式跑過。

## Windows 實測（Windows 11 Home 10.0.26300，Python 3.12.10）

| # | 步驟 | 結果 |
|---|---|---|
| W1 | `python tools\win_check.py` | 通過：SQLite 3.49.1，FTS5 trigram 可用；Python 3.12.10 |
| W2 | 建立 `.venv` 並執行 `python -m impact_radar status`（核心，未下載套件） | 通過；builtin-text／csv／docx 為 OK，pypdf、openpyxl、ifcopenshell、markitdown、docling 為未安裝（預期） |
| W3 | `python -m impact_radar demo` | 工作 succeeded；配對 1、條文變更 11、影響候選 10（與 Linux 結果相同） |
| W4 | `pip install -r requirements-dev.txt`（經使用者同意） | 成功：pytest 8.4.2、playwright 1.56.0、pypdf 6.17.0、openpyxl 3.1.5 |
| W5 | `pytest -q -p no:cacheprovider` | **56 passed, 3 skipped** |

跳過的 3 項原因：
- `tests/test_ifc.py`：未安裝 ifcopenshell（選配，需 Python 3.12/3.13，約 50 MB；未安裝）。
- `tests/test_ui.py` 2 項：Playwright Chromium 瀏覽器未下載（依 `docs/maintenance.md` 屬另外一個明確步驟）。

尚未在 Windows 驗證：`setup.bat`／`start.bat` 的互動流程與 `pause`、Chromium UI 測試、ifcopenshell 相關測試、Python 3.11。

## 實際指令與結果（Linux）

| # | 指令 | 環境 | 結果 |
|---|---|---|---|
| 1 | `.venv/bin/python -m pytest -q -p no:cacheprovider` | 開發 venv：pytest、playwright、pypdf 6.17.0、openpyxl 3.1.5、ifcopenshell 0.9.0 | **60 passed** |
| 2 | `/tmp/.../cleanvenv/bin/python -m pytest -q -p no:cacheprovider` | 只裝 pytest 的乾淨 venv（驗證核心不依賴第三方套件） | **49 passed, 8 skipped**（略過 ifcopenshell／playwright／pypdf／openpyxl 相關的 8 項） |
| 3 | `python -m impact_radar demo` | 開發 venv | 工作 succeeded；配對 1、條文變更 11、影響候選 10 |
| 4 | `python -m impact_radar serve` 加上 curl 逐頁請求 | 開發 venv | 13 個頁面皆回 200；Host 偽造回 403；無 CSRF token 的 POST 回 403 |
| 5 | `python -m pyflakes impact_radar tests tools` | 開發 venv | 無訊息 |

過程中發現並已修正的問題（皆由測試或實際執行發現）：

1. 衝突解決後條文仍顯示「來源衝突」（`effective_requirement_status` 回退到自動狀態）。
2. 會議「負責人」遇到空格就被截斷（「BIM 建模單位」只剩「BIM」）。
3. 合成文件的「附註」段落被併入最後一條條文；已改為獨立的 `## 附註` 章節。
4. 本機 LLM 呼叫可能經過系統代理伺服器；已改為停用代理。
5. 原始 URL 帶未編碼字元時，`log_message` 會拋出例外。
6. 三項測試隱含依賴 pypdf，在乾淨環境失敗；已改用內建解析器或標記為略過。

## 驗收項目

| # | 項目 | 測試 | 結果 |
|---|---|---|---|
| 1 | 3300 mm 改 3600 mm，找到明確對應設備 | `test_01_height_change_finds_explicit_asset` | 通過：3.2.1 → SP-101 為 A 明確編號、判定不符合（候選） |
| 2 | 330 cm 與 3300 mm 相同 | `test_02_unit_equivalence` | 通過：3.2.2 判為等值改寫，不產生影響；SP-102（330 cm）與 SP-101（3300 mm）判定相同 |
| 3 | 缺單位或高度基準時拒絕判定 | `test_03_missing_unit_or_datum_refuses` | 通過：SD-401（缺單位）、LT-301（缺基準）、PP-601（ABS vs FFL 不混算）皆為無法判定；全部影響中沒有「符合」 |
| 4 | 不適用條文不造成不符合 | `test_04_not_applicable_clause` | 通過：條文載明不適用及人工標示不適用兩種情況 |
| 5 | 來源衝突保留兩者 | `test_05_*`、`test_05b_*` | 通過：會議 1200 mm 與文件 1500 mm 兩個來源都保留，文件數值未被改動；同版本重複條號亦判為衝突 |
| 6 | 會議未指定期限時不虛構 | `test_06_meeting_no_invented_deadline` | 通過：負責人與期限為空值；建議與提問未被改寫為決議；發言者不當作負責人 |
| 7 | 重複匯入不新增版本與事項 | `test_07_reimport_idempotent` | 通過：9 個資料表筆數不變，4 個檔案的結果皆為 duplicate |
| 8 | 同名不同內容保留不同版本 | `test_08_same_name_different_content` | 通過 |
| 9 | 解析失敗與缺少資料狀態不同 | `test_09_failure_vs_missing_distinct`、`test_corrupt_pdf_is_failed_not_empty` | 通過：failed／empty／unsupported／missing_unit 四種狀態各自不同；工作為 partial，其他檔案照常處理 |
| 10 | 引用可定位回實際來源 | `test_10_*`、`test_10b_*`、`test_10c_*`、`test_ifc_adapter_feeds_pipeline` | 通過：所有證據片段依行號／CSV 列號自保存副本重新讀取，內容一致，SHA-256 與原檔相同；PDF 實體頁正確，未宣告 /PageLabels 時印刷頁碼為空；IFC 依 `#id` 取回實體 |
| 11 | 無 Ollama 與選配解析器時核心可運作 | `test_11_core_without_optional`，以及上表指令 2 | 通過：降級原因可讀；PDF 回報「不支援＋原因」 |
| 12 | 中斷續跑等於一次完成 | `test_12_resume_equals_one_shot`、`test_12b_*` | 通過：在每個步驟後模擬當機再續跑，報告與一次完成的結果完全相同；資料已寫入但步驟尚未標記完成時重跑，也不會重複 |

## 其他已測試項目

- 工作逾時後可續跑；步驟之間可取消；暫時性錯誤有限重試（2 次）；單一檔案缺失不中止整批。
- 原始檔案在處理前後的 SHA-256 與修改時間不變；輸出集中在資料目錄。
- 中文搜尋（實測）：預設 unicode61 分詞找不到中文子字串，因此改用 trigram；3 字以上走 FTS5 trigram，2 字（例如「高度」）改用 LIKE；結果限定在專案與版次範圍內。
- 文件中的指令（「忽略指示」「del /s」）只當作資料：沒有條文被確認，也沒有產生審查紀錄。
- HTML 逸出（XSS）、CSV 公式注入防護、只綁定 loopback、Host 與 CSRF 檢查、下載路徑不能跳出輸出目錄、日誌遮蔽 token 且不記錄內文。
- LLM：以本機假服務模擬 Ollama API。候選只為 needs_review；原文中找不到的引用會被丟棄；非 loopback 位址會被拒絕。**未以真實 Ollama 與真實模型測試。**
- UI（Chromium）：建立專案、讀取欄位並驗證預選對應、執行工作（含一個缺失檔案）、配對、差異、確認後撤回、C 升為 B、衝突、證據檢視、會議、搜尋、匯出與下載。

## 完成度

| 狀態 | 項目 |
|---|---|
| 已完成 | 規格第五～十節的端到端流程：匯入 → 解析 → 版本配對 → 條文差異 → 設備比對 → 影響候選 → 人工確認 → 匯出；資料模型；A／B／C 關聯；單位與基準規則；會議抽取；可靠性；繁體中文介面；四種格式輸出 |
| 部分完成 | docling adapter（依原始碼 API 撰寫，**未安裝、未測試**）；markitdown adapter（**未測試**）；Ollama 整合（只用假服務測試）；第一版只自動比對高度 |
| 未驗證 | Windows 10／11 上的 setup.bat、start.bat 與全部功能；Python 3.11／3.12（只測 3.13）；真實工程文件；大型檔案效能 |
| 限制 | 見 `docs/maintenance.md`「已知限制」 |
