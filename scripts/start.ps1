# One-click Windows launcher for iOS Realistic Track Simulator
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at $VenvPython. Please run installation first."
    exit 1
}

Set-Location $ProjectRoot
Write-Host "Starting iOS Realistic Track Simulator on http://127.0.0.1:8765 ..." -ForegroundColor Cyan
Start-Job -ScriptBlock {
    Start-Sleep -Seconds 2
    Start-Process "http://127.0.0.1:8765"
} | Out-Null

& $VenvPython -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
