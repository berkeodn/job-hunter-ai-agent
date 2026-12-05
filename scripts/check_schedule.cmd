@echo off
rem Double-click: is the background Telegram polling running, or did Windows block it? (see check_schedule.ps1)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0check_schedule.ps1" %*
echo.
pause
