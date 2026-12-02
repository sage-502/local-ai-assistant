@echo off
rem Local AI assistant uninstaller - asks before removing each item.
rem Practice mode (removes nothing): uninstall.bat -DryRun
cd /d "%TEMP%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %*
