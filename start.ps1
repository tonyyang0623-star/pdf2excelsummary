[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"

$Root = $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Pip = Join-Path $Root ".venv\Scripts\pip.exe"
$Req = Join-Path $Root "requirements.txt"

Push-Location -LiteralPath $Root
try {
    if (-not (Test-Path -LiteralPath $Python)) {
        Write-Host "[1/2] 首次啟動，正在建立獨立虛擬環境 .venv ..."
        python -m venv (Join-Path $Root ".venv")
        if ($LASTEXITCODE -ne 0) {
            Write-Error "建立虛擬環境失敗，請確認系統已安裝 Python 3.10+ 並加入 PATH。"
            exit 1
        }
        Write-Host "[2/2] 正在安裝必要套件 ..."
        & $Python -m pip install --upgrade pip | Out-Null
        & $Pip install -r $Req
        if ($LASTEXITCODE -ne 0) {
            Write-Error "套件安裝失敗，請檢查網路連線與錯誤訊息。"
            exit 1
        }
    }

    & $Python -m pdf2excelsummary @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
