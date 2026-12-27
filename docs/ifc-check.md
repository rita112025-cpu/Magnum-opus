# IFC 送審前自檢（ifc_check）

唯讀檢查一個 IFC 檔，輸出缺漏資訊與碰撞候選。全程在本機執行，不上傳資料。結果都需要人工判斷。

```mermaid
flowchart TD
    A[IFC 檔] --> B[IDS 檢查必填資訊]
    A --> C[ifcclash 找表面交叉]
    A --> D[取樣檢查找實體重疊]
    B --> E[合併並依規則分類]
    C --> E
    D --> E
    E --> F[列出未檢查範圍]
    F --> G[report.html／review.csv／result.json]
    G --> H[人工在 review.csv 填寫判斷]
```

## 使用（Windows，Python 3.12／3.13）

```bat
setup.bat --with-ifccheck
.venv\Scripts\python -m ifc_check samples\synthetic_ifc\exercise.ifc --out data\ifc_report_1
```

專案資料夾建議放在只含英文與數字的路徑。ifcopenshell 0.9.0 所在路徑若含有系統字碼頁無法表示的字元（例如西歐語系 Windows 上的中文），
程式會直接崩潰且沒有訊息；`setup.bat` 與 `ifc_check` 會先檢查並說明原因。

`--ids 規則.ids` 可換成自己的規則；預設的 `ifc_check/rules/synthetic_mep.ids` 只是合成示範，不是任何專案的要求。
`--out` 內若已有報告會停止，不覆寫。

| 結束代碼 | 意義 |
|---|---|
| 0 | 已檢查的範圍內未發現問題 |
| 1 | 發現缺漏或碰撞候選 |
| 2 | 指令參數錯誤 |
| 3 | 未發現問題，但有未檢查範圍，無法判定通過 |
| 4 | 無法執行（檔案、規則或套件問題） |

## 練習檔（`samples/synthetic_ifc/`，全部為虛構幾何）

| 檔案 | 內容 | 預期 |
|---|---|---|
| `exercise.ifc` | 3 處碰撞、2 個缺漏欄位、4 組誤報誘餌 | 3＋2，誘餌不出現 |
| `exercise_fixed.ifc` | 同一配置修正後 | 0 |
| `blind_spots.ifc` | 3 組 ifcclash 0.9.0 不會回報的重疊 | 3，偵測方法只有「取樣」 |

誘餌：風管下方 10 mm 的管、貼齊梁底的線架、穿過牆開口的管、包圍盒與柱重疊但實體不接觸的斜管。
重新產生：`python tools/make_ifc_check_sample.py 新資料夾`（不覆寫）。

## 為什麼不只用 ifcclash／ifctester 的結果

以 0.9.0 實測：

- 兩個實體重疊、但表面重合而非交叉時，ifcclash 的 intersection 與 collision 模式都回報 0 筆：完全重複的構件、同斷面同軸的部分重疊、管在風管內且端面齊平。因此另做取樣檢查。
- ifcclash 的 `distance` 不等於侵入深度（重疊 5 mm 的案例回報 0.1 m 或 0.3 m），`tolerance` 也沒有濾掉小於容許值的重疊。報告不提供深度。
- IDS 規則沒有任何適用構件時，ifctester 視為通過。這裡改列為「未檢查」。
- 沒有幾何、幾何轉換失敗、GlobalId 重複、網格未封閉的構件都會列出，不會當成通過。

## 限制

- 一次檢查一個 IFC 檔；分專業的多個檔案需先合併。
- 只檢查實體重疊。不檢查淨距、保溫、維修空間、施工順序、負載、管徑或水力。
- 取樣為每組 2,000 個隨機點，極小的重疊可能漏掉。包圍盒重疊 1 mm 以下視為接觸。
- 分類只依 IFC 類別與模型宣告的關係，不判斷嚴重程度。
- 只用合成模型測試過，尚未用 Revit 等軟體匯出的 IFC 驗證。

## 授權

ifcopenshell、ifcclash、ifctester 為 LGPL-3.0-or-later，由使用者從 PyPI 安裝，本專案不夾帶。
ifctester 宣告相依的 `bcf-client` 是 GPL-3.0，本工具用不到，所以以 `--no-deps` 安裝排除；測試會確認執行時沒有載入。散布前仍應自行確認授權義務。
