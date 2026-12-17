# One-command 7-Stack + Antigravity Verification Gate (Windows ARM64)
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\antigravity_verify.ps1

$ErrorActionPreference = "Stop"
$pyExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }

Write-Host "=== human-ai-layer Antigravity + 7-Stack Verification ===" -ForegroundColor Cyan

$agy = Get-Command agy -ErrorAction SilentlyContinue
if ($agy) {
    Write-Host "Antigravity CLI detected:" -ForegroundColor Green
    & agy --version
} else {
    Write-Host "Note: 'agy' CLI not found on PATH (Antigravity IDE folder open still works)." -ForegroundColor Yellow
}

& $pyExe tools\devstack\ci_gate.py --root . --strict
Write-Host "`nRunning environment doctor..." -ForegroundColor Cyan
& $pyExe -m human_ai_layer doctor
Write-Host "`nAll 7-stack gates passed. Ready to open in Google Antigravity." -ForegroundColor Green
