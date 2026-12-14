@echo off
chcp 65001 >nul
setlocal
set "REVIEWDESK_PYTHON=%~dp0..\其它\.venv\Scripts\pythonw.exe"
if exist "%REVIEWDESK_PYTHON%" (
  start "" "%REVIEWDESK_PYTHON%" "%~dp0desktop.py" %*
  exit /b 0
)
if exist "%~dp0..\Windows软件版\ReviewDeskDesktop.exe" (
  start "" "%~dp0..\Windows软件版\ReviewDeskDesktop.exe" %*
  exit /b 0
)
if exist "%~dp0..\其它\运行文件\v0910\ReviewDeskDesktop.exe" (
  start "" "%~dp0..\其它\运行文件\v0910\ReviewDeskDesktop.exe" %*
  exit /b 0
)
echo 请按原生桌面工作台文档配置 Python 环境，或安装桌面版。
pause
exit /b 1
