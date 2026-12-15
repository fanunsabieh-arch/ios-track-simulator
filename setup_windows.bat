@echo off
cd /d "%~dp0"
echo === iOS Track Simulator - First Time Setup ===
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [Error] Python 3.10+ not found in PATH.
    echo Please install Python 3.12 from https://www.python.org/downloads/ and check "Add python.exe to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment (.venv)...
    python -m venv .venv
)

echo Installing dependencies from requirements.txt...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt

echo.
echo Setup complete! You can now run start_app.bat (and start_tunneld_admin.bat for iOS 17+).
pause
