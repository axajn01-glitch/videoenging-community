@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0Restore-Zip.ps1"
set "restoreResult=%errorlevel%"
pause
exit /b %restoreResult%
