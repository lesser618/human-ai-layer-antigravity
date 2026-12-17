# Windows ARM64 One-Command Bootstrap for human-ai-layer
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\setup_win_arm64.ps1

$ErrorActionPreference = "Stop"

Write-Host "=== human-ai-layer setup (Windows ARM64) ===" -ForegroundColor Cyan

# Prefer Python 3.11+ ARM64
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Error "Python 3.11+ not found. Install Python (ARM64) from python.org or 'winget install Python.Python.3.12'."
}

python -c "import platform, sys; print(f'Python {sys.version.split()[0]} | OS={platform.system()} | Arch={platform.machine()}')"

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment in .venv..."
    python -m venv .venv
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e .

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example. Add GEMINI_API_KEY if using Gemini." -ForegroundColor Yellow
}

Write-Host "`nRunning environment doctor..." -ForegroundColor Cyan
.\.venv\Scripts\python.exe -m human_ai_layer doctor

Write-Host "`nSetup complete! Start the daemon with: .\scripts\run_daemon.ps1" -ForegroundColor Green
