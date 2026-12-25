@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -Command "$s=New-Object -ComObject WScript.Shell; $l=$s.CreateShortcut([IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'Dhanlaxmi Tally Connector.lnk')); $l.TargetPath=(Resolve-Path -LiteralPath '.\Open_Connector.bat').Path; $l.WorkingDirectory=(Get-Location).Path; $l.Save()"
if errorlevel 1 pause
