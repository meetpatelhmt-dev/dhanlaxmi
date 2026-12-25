@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0Run_Office.ps1"
pause
