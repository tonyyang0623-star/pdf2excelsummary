@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"

pushd "%~dp0" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Failed to switch to project directory.
    pause
    exit /b 1
)

set "ROOT=%CD%\"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
set "PIP=%ROOT%.venv\Scripts\pip.exe"

if exist "%PYTHON%" goto :run_app

echo [1/2] 首次啟動，正在建立獨立虛擬環境 .venv ...
python -m venv "%ROOT%.venv"
if errorlevel 1 goto :venv_err

echo [2/2] 正在安裝必要套件（首次安裝約需 1~3 分鐘）...
"%PYTHON%" -m pip install --upgrade pip >nul
"%PIP%" install -r "%ROOT%requirements.txt"
if errorlevel 1 goto :pip_err

:run_app
"%PYTHON%" -m pdf2excelsummary %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] 服務異常結束，錯誤代碼：%EXIT_CODE%
    pause
)
popd
exit /b %EXIT_CODE%

:venv_err
echo [ERROR] 建立虛擬環境失敗，請確認系統已安裝 Python 3.10+ 並加入 PATH。
pause
popd
exit /b 1

:pip_err
echo [ERROR] 套件安裝失敗，請檢查網路連線與錯誤訊息。
pause
popd
exit /b 1
