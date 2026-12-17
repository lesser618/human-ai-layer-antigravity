# Start the human-ai-layer multi-surface daemon on Windows ARM64
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\run_daemon.ps1

$ErrorActionPreference = "Stop"

$pyExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }

Write-Host "Starting human-ai-layer daemon on http://127.0.0.1:8787 ..." -ForegroundColor Cyan
& $pyExe -m human_ai_layer daemon
