@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "slot=dfa94894b08fa281d980f5e9"
set "py=%~dp0.videoengine\step8r-clean-install\%slot%\versions\%slot%\cache\h3-first-frame\runtime\venv\Scripts\python.exe"
if not exist "%py%" (
  echo 未找到原有 8 GB 候选环境。请从本机 VIDEOENGINE 工程根目录运行。不会重新安装。
  pause
  exit /b 1
)
"%py%" -I -B -X utf8 "%~dp0benchmark\step8r\observe_local.py" --record
set "rc=%errorlevel%"
pause
exit /b %rc%
