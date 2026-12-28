# pdf2excelsummary — 合約 PDF 基本資料擷取與 Excel 彙整系統

完全獨立（含獨立 `.venv`）的本機網頁工具，沿用 `pdf2md` 的三層混合本地優先解析架構（**PyMuPDF 向量文字 -> RapidOCR 繁體中文 ONNX -> 選用 VLM 補救**），提供左右雙欄視覺化對照介面與單一固定 Excel 主檔彙整功能。

## 快速啟動

直接雙擊 **`start.bat`**（或在終端機執行 `.\start.bat` / `.\start.ps1`）：

1. 首次執行會自動建立 `.venv` 並安裝 `requirements.txt`。
2. 自動尋找可用本機埠號（預設 `8765` 起）啟動 FastAPI 服務。
3. 服務就緒後自動開啟瀏覽器介面；關閉黑色視窗或按 `Ctrl+C` 即停止服務。

可附加啟動參數：

```powershell
.\start.bat --port 9000 --no-browser
```

## 建置免安裝可攜版（給同事使用）

執行打包腳本即可產生獨立的 Windows x64 免安裝執行檔與壓縮包（使用隔離的 `.build_venv_cpu`，不會更動本機 CUDA `.venv`）：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_portable.ps1
```

產出檔案：

- `dist\pdf2excelsummary\pdf2excelsummary.exe`（內建繁體中文 RapidOCR 離線模型與 CPU 執行引擎）
- `dist\pdf2excelsummary-win64-portable.zip`（直接寄給同事，解壓縮後雙擊 `pdf2excelsummary.exe` 即可使用）

> 若目標機器有 AMD / Intel / NVIDIA 顯卡並希望打包 GPU 版，可加參數 `-Runtime directml` 或 `-Runtime cuda`（檔案體積會較大）。

### 透過 GitHub Actions 自動打包與發佈 Release

推送 `v*` 版本標籤後，GitHub Actions 會自動執行測試、在乾淨的 `windows-latest` 環境打包免安裝版並做啟動 smoke test，最後將 ZIP 與 `SHA256SUMS.txt` 上架至 GitHub Releases：

```powershell
git tag v1.0.0
git push origin v1.0.0
```

如需在不打 tag 的情況下測試打包，也可至 GitHub repo 的 **Actions → Release - Windows Portable** 手動觸發（`workflow_dispatch`），完成後可從 Artifact 下載。

## 啟用本地 GPU OCR（NVIDIA CUDA / DirectML）

頂部工具列提供兩個本地 OCR 選項：

- **OCR 裝置**：可切換 `自動（GPU 優先）`、`本地 GPU OCR`、`本地 CPU OCR`（亦可於 `.env` 設定 `OCR_DEVICE=auto|gpu|cpu`）。
- **強制本地 OCR**：勾選後，所有非空白頁皆直接使用本地 RapidOCR 辨識（不讀取 PDF 內嵌文字層；可於 `.env` 設定 `OCR_FORCE_LOCAL=true`）。

本機已驗證可在 **NVIDIA GeForce GTX 1650 (CUDA)** 使用 `onnxruntime-gpu[cuda,cudnn]==1.32.0` 加速。若重新建立 `.venv` 後要啟用 GPU 加速，**務必先移除 CPU 版 `onnxruntime`** 再安裝 `requirements-gpu.txt`：

```powershell
.\.venv\Scripts\pip.exe uninstall -y onnxruntime
.\.venv\Scripts\pip.exe install -r requirements-gpu.txt
```

> 若使用 AMD / Intel 顯卡或無 CUDA 環境，可改裝 `onnxruntime-directml`（同樣需先移除 CPU 版 `onnxruntime`）。系統會自動偵測 `CUDAExecutionProvider` 或 `DmlExecutionProvider` 並顯示於右上角下拉選單。

## 設定雙模式抽取（選用 LLM / Ollama）

預設為 **自動模式**：若未設定 `.env`，會自動使用純本地繁中規則抽取（\$0、完全離線）。

如需啟用高準度 LLM 結構化抽取（支援 Gemini / OpenAI / 本地 Ollama / 自訂端點）或 Tier 3 低信心 VLM 補救，複製 `.env.example` 為 `.env` 並填入設定：

```powershell
Copy-Item .env.example .env
```

- **Gemini**：填入 `GEMINI_API_KEY`（預設模型 `gemini-2.5-flash`）
- **OpenAI**：填入 `OPENAI_API_KEY` 並設 `DEFAULT_PROVIDER=openai`
- **本地 Ollama**：啟動 Ollama 後填入 `OLLAMA_MODEL`（如 `qwen2.5:7b`）並設 `DEFAULT_PROVIDER=ollama`
- 若 LLM 呼叫失敗或未設金鑰，自動模式會無縫降級為純本地規則抽取並顯示提示。

## Excel 固定主檔與 14 個欄位

主檔固定存放於 `output_excel/contracts_summary.xlsx`（工作表 `合約彙整`）：

| 欄位 | 說明 |
| :--- | :--- |
| 合約編號 | 契約編號／案號 |
| 合約名稱 | 合約標題原文 |
| 合約類型 | 採購／委外承攬／租賃／保密協議(NDA)／維護服務等 |
| 甲方名稱 / 甲方統編 | 委託方／我方名稱與 8 碼統編 |
| 乙方名稱 / 乙方統編 | 廠商／受託方名稱與 8 碼統編 |
| 簽約日期 / 合約起日 / 合約迄日 | 統一轉西元 `YYYY-MM-DD`（自動換算台灣民國年與國字數字） |
| 自動續約條款 | `是（簡短條件說明）` 或 `否` |
| 人工備註 | 核對時手動補充 |
| 來源 PDF 檔名 | 上傳原始檔名 |
| 建檔／更新時間 | `YYYY-MM-DD HH:MM:SS` |

## 使用流程

1. 拖拉或選取單檔／多份 PDF 合約上傳至上方佇列。
2. 系統依序解析並抽取基本資料，切換不同檔案即可檢視。
3. **點擊或 focus 右側任一欄位**，左側 PDF 會自動捲動至來源頁碼並高亮框選原文位置，方便直接比對 OCR 是否正確。
4. 確認無誤後點擊「**寫入 Excel 並歸檔 PDF**」：
   - 若 `合約編號` 或 `來源 PDF 檔名` 已存在 Excel 中，會彈出並排比較視窗，可選擇「**更新覆蓋原列**」或「**仍新增一列**」。
   - 寫入成功後，原 PDF 自動搬移歸檔至 `completed_pdf/`（同名自動加時間戳防覆蓋），左側預覽仍可正常檢視。
5. 頂部工具列可隨時「**檢視 Excel 彙整表**」、「**下載 Excel**」或「**開啟 Excel**」。

## 目錄結構

- `pdf2excelsummary/`：核心解析、座標定位、雙模式抽取、Excel 存取與 FastAPI 伺服器
- `pdf2excelsummary/static/`：離線可用單頁雙欄對照前端（無外部 CDN 依賴）
- `output_excel/contracts_summary.xlsx`：單一固定彙整主檔
- `completed_pdf/`：核對寫入完成後自動歸檔的原始 PDF
- `uploads/`：尚未存檔的暫存上傳 PDF
- `sample_contracts/`：內含測試合約標準答案 `expected_cases.json`；6 份繁中測試合約 PDF 未納入 Git，請先執行 `python scripts/generate_test_cases.py` 產生
- `scripts/generate_test_cases.py`：可重現產生純文字、全掃描、混合頁、低對比 NDA、5 頁壓測與重複編號測試合約
- `tests/`：自動化單元測試與端到端驗證
