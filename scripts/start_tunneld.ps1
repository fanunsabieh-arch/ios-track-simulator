# Launch pymobiledevice3 remote tunneld with Administrator privileges (required on iOS 17+)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at $VenvPython."
    exit 1
}

Write-Host "Requesting Administrator privileges to run pymobiledevice3 remote tunneld..." -ForegroundColor Yellow
Start-Process -FilePath $VenvPython `
    -ArgumentList "-m", "pymobiledevice3", "remote", "tunneld", "--host", "127.0.0.1", "--port", "49151" `
    -Verb RunAs
