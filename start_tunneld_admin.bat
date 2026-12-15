@echo off
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
echo Starting pymobiledevice3 remote tunneld (keep this window open)...
".venv\Scripts\python.exe" -m pymobiledevice3 remote tunneld --host 127.0.0.1 --port 49151
pause
