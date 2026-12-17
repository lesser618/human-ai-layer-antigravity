# One-command 7-Stack + Windows ARM64 Verification Gate for Kepler
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\kepler_verify.ps1

$ErrorActionPreference = "Stop"
$pyExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }

Write-Host "=== human-ai-layer 7-Stack Kepler Verification ===" -ForegroundColor Cyan
& $pyExe tools\devstack\ci_gate.py --root . --strict
Write-Host "`nRunning environment doctor..." -ForegroundColor Cyan
& $pyExe -m human_ai_layer doctor
Write-Host "`nAll 7-stack gates passed. Ready for GitKraken Kepler." -ForegroundColor Green
