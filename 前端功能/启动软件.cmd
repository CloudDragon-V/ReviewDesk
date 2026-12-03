@echo off
chcp 65001 >nul
setlocal
set "REVIEWDESK_PYTHON=%~dp0..\其它\.venv\Scripts\pythonw.exe"
if not exist "%REVIEWDESK_PYTHON%" (
  echo 找不到开发环境。请双击 其它\运行文件\v063\ReviewDeskReading.exe，或安装 其它\安装包\ReviewDeskReading-0.6.3-Setup-win-x64.exe。
  pause
  exit /b 1
)
start "" "%REVIEWDESK_PYTHON%" "%~dp0workbench.py" %*
