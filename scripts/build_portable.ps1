param(
    [ValidateSet("cpu", "directml", "cuda")]
    [string]$Runtime = "cpu",
    [switch]$Clean,
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

$BuildVenv = Join-Path $ProjectRoot ".build_venv_$Runtime"
$VenvPython = Join-Path $BuildVenv "Scripts\python.exe"
$VenvPip = Join-Path $BuildVenv "Scripts\pip.exe"
$PyInstaller = Join-Path $BuildVenv "Scripts\pyinstaller.exe"
$DistDir = Join-Path $ProjectRoot "dist\pdf2excelsummary"
$BuildDir = Join-Path $ProjectRoot "build"

$ZipName = if ($Runtime -eq "cpu") {
    "pdf2excelsummary-win64-portable.zip"
} else {
    "pdf2excelsummary-win64-portable-$Runtime.zip"
}
$ZipPath = Join-Path $ProjectRoot "dist\$ZipName"

Write-Host "=== pdf2excelsummary Portable Build ($Runtime) ===" -ForegroundColor Cyan

if ($Clean -and (Test-Path $BuildVenv)) {
    Write-Host "[1/6] Cleaning existing build venv: $BuildVenv"
    Remove-Item -Recurse -Force $BuildVenv
}

if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/6] Creating isolated build venv: $BuildVenv"
    python -m venv $BuildVenv
    if ($LASTEXITCODE -ne 0) { throw "Failed to create build venv." }
} else {
    Write-Host "[1/6] Reusing build venv: $BuildVenv"
}

Write-Host "[2/6] Installing build dependencies ($Runtime)..."
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }

& $VenvPip install -r (Join-Path $ProjectRoot "requirements.txt") pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Failed to install requirements/pyinstaller." }

if ($Runtime -eq "directml") {
    & $VenvPip uninstall -y onnxruntime
    & $VenvPip install onnxruntime-directml
    if ($LASTEXITCODE -ne 0) { throw "Failed to install onnxruntime-directml." }
} elseif ($Runtime -eq "cuda") {
    & $VenvPip uninstall -y onnxruntime
    & $VenvPip install -r (Join-Path $ProjectRoot "requirements-gpu.txt")
    if ($LASTEXITCODE -ne 0) { throw "Failed to install CUDA onnxruntime-gpu." }
}

Write-Host "[3/6] Pre-warming RapidOCR Traditional Chinese ONNX models..."
$SrcModelsDir = Join-Path $ProjectRoot ".venv\Lib\site-packages\rapidocr\models"
$DstModelsDir = Join-Path $BuildVenv "Lib\site-packages\rapidocr\models"
if (Test-Path $SrcModelsDir) {
    New-Item -ItemType Directory -Force -Path $DstModelsDir | Out-Null
    Get-ChildItem -Path $SrcModelsDir -Filter "*.onnx" -File | ForEach-Object {
        $target = Join-Path $DstModelsDir $_.Name
        if (-not (Test-Path $target)) {
            Copy-Item -Path $_.FullName -Destination $target -Force
        }
    }
}

& $VenvPython -c "from pdf2excelsummary.pdf_pipeline import LocalOcrEngine; e = LocalOcrEngine(device='cpu'); e._ensure_engine(); print('Pre-warmed OCR backend:', e.active_backend)"
if ($LASTEXITCODE -ne 0) { throw "Failed to pre-warm RapidOCR models." }

Write-Host "[4/6] Running PyInstaller (--onedir)..."
if (Test-Path $DistDir) { Remove-Item -Recurse -Force $DistDir }
if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
& $PyInstaller --clean --noconfirm (Join-Path $ProjectRoot "pdf2excelsummary.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

Write-Host "[5/6] Finalizing portable folder..."
Copy-Item -Path (Join-Path $ProjectRoot ".env.example") -Destination (Join-Path $DistDir ".env.example") -Force

$ReadmeLines = @(
    "pdf2excelsummary — 合約 PDF 基本資料擷取與 Excel 彙整（免安裝可攜版）",
    "======================================================================",
    "",
    "【使用方式】",
    "1. 請將整個 pdf2excelsummary 資料夾解壓縮到任意本機位置（請勿直接從 ZIP 內雙擊執行）。",
    "2. 雙擊 pdf2excelsummary.exe 啟動服務。",
    "3. 啟動後會自動開啟預設瀏覽器（未自動開啟時，請手動開啟黑色視窗顯示的 http://127.0.0.1:8765 網址）。",
    "4. 使用完畢後，直接關閉黑色視窗或在視窗內按 Ctrl+C 即可停止服務。",
    "",
    "【資料存放位置】（皆自動建立於 pdf2excelsummary.exe 同層目錄）",
    "- output_excel\contracts_summary.xlsx：單一固定合約彙整 Excel 主檔",
    "- completed_pdf\：確認寫入 Excel 後自動歸檔的原始 PDF",
    "- uploads\：尚在佇列中未歸檔的暫存 PDF",
    "",
    "【離線 OCR 說明】",
    "- 此版本已內建繁體中文 RapidOCR（PP-OCRv6）離線模型與 CPU 執行引擎，免安裝 Python 或顯卡驅動即可執行。",
    "- 未設定 .env 時，系統預設以純本地規則抽取（完全離線、無費用）。",
    "",
    "【選用：啟用 LLM / Ollama 抽取】",
    "- 將同目錄的 .env.example 複製並重新命名為 .env，填入對應的 API Key 或 Ollama 模型設定後重啟程式即可。",
    "",
    "【選用啟動參數】",
    "- pdf2excelsummary.exe --port 9000       指定起始連接埠",
    "- pdf2excelsummary.exe --no-browser      啟動後不自動開啟瀏覽器"
)
$Utf8Bom = New-Object System.Text.UTF8Encoding($true)
[System.IO.File]::WriteAllLines((Join-Path $DistDir "使用說明.txt"), $ReadmeLines, $Utf8Bom)

# Ensure no stray runtime data or secrets exist in dist folder
foreach ($rel in @("uploads", "output_excel", "completed_pdf", ".env")) {
    $p = Join-Path $DistDir $rel
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}

$FolderBytes = (Get-ChildItem -Path $DistDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
$FolderMB = [math]::Round($FolderBytes / 1MB, 1)
Write-Host "    Portable folder: $DistDir ($FolderMB MB)" -ForegroundColor Green

if (-not $SkipZip) {
    Write-Host "[6/6] Packaging archive: $ZipPath ..."
    if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $DistDir,
        $ZipPath,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $true
    )
    $ZipMB = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
    Write-Host "    Archive ready: $ZipPath ($ZipMB MB)" -ForegroundColor Green
} else {
    Write-Host "[6/6] Skipping ZIP packaging (-SkipZip)."
}

Write-Host "=== Build completed successfully ===" -ForegroundColor Cyan
