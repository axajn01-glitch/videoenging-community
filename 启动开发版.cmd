@echo off
setlocal
chcp 65001 >nul
title videoenging - Development
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0启动工作台.ps1"
if errorlevel 1 pause
