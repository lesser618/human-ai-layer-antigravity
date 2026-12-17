# Create an isolated worktree for a SAFO board.yaml issue and launch Antigravity
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\antigravity_dispatch.ps1 -IssueId 2 -BranchSlug local-compactor

param(
    [int]$IssueId = 2,
    [string]$BranchSlug = "local-compactor"
)

$ErrorActionPreference = "Stop"
$pyExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }
$wtPath = ".shadow\worktrees\issue-$IssueId-$BranchSlug"
$branch = "feat/issue-$IssueId-$BranchSlug"

Write-Host "Refreshing Graphify knowledge graph..." -ForegroundColor Cyan
& $pyExe tools\devstack\graphify_repo_map.py --root . --out-dir graphify-out

if (-not (Test-Path $wtPath)) {
    New-Item -ItemType Directory -Force -Path ".shadow\worktrees" | Out-Null
    Write-Host "Creating isolated worktree $wtPath on branch $branch..." -ForegroundColor Cyan
    git worktree add $wtPath -b $branch
} else {
    Write-Host "Worktree already exists: $wtPath" -ForegroundColor Yellow
}

$agy = Get-Command agy -ErrorAction SilentlyContinue
if ($agy) {
    Write-Host "Launching Google Antigravity in $wtPath..." -ForegroundColor Green
    & agy $wtPath
} else {
    Write-Host "Open '$wtPath' in Google Antigravity and paste the kickoff prompt from ANTIGRAVITY_HANDOFF.md." -ForegroundColor Green
}
