@echo off
chcp 65001 >nul
setlocal
set "REVIEWDESK_PYTHON=%~dp0..\其它\.venv\Scripts\pythonw.exe"
if not exist "%REVIEWDESK_PYTHON%" (
  echo 找不到开发环境。请打开 其它\安装包，运行最新的 ReviewDeskReading 安装程序。
  pause
  exit /b 1
)
start "" "%REVIEWDESK_PYTHON%" "%~dp0workbench.py" %*
