@echo off
cd /d "%~dp0"
echo Starting iOS Track Simulator on http://127.0.0.1:8765 ...
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8765"
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
pause
