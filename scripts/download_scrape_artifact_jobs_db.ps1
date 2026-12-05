# Download the latest successful scrape.yml ("Job Hunter Pipeline") jobs-db artifact to a local SQLite file.
# Requires: GitHub CLI — https://cli.github.com/ — and: gh auth login
#
# Usage (from repo root):
#   .\scripts\download_scrape_artifact_jobs_db.ps1
#   .\venv\Scripts\python.exe -m src.applicant.inspect_jobs_db --db .\jobs.db.scrape-artifact
#
# Manual alternative: GitHub → Actions → Job Hunter Pipeline → latest green run → Artifacts → jobs-db → unzip jobs.db

param(
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $OutputPath) {
    $OutputPath = Join-Path $RepoRoot "jobs.db.scrape-artifact"
}

# Scheduled tasks often get a minimal PATH; gh may not resolve even if it works in an interactive shell.
function Get-GhExe {
    $cmd = Get-Command gh -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        "${env:ProgramFiles}\GitHub CLI\gh.exe",
        "${env:LocalAppData}\Programs\GitHub CLI\gh.exe",
        "${env:ProgramFiles(x86)}\GitHub CLI\gh.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    return $null
}

$gh = Get-GhExe
if (-not $gh) {
    Write-Error "GitHub CLI (gh) not found. Install from https://cli.github.com/ then run: gh auth login"
}

Set-Location $RepoRoot

$runsJson = & $gh run list --workflow scrape.yml --status success --limit 1 --json databaseId,url 2>$null
if (-not $runsJson) {
    Write-Error "gh run list failed. Run from a cloned repo with GitHub remote, or check gh auth."
}

$runs = $runsJson | ConvertFrom-Json
if (-not $runs -or $runs.Count -eq 0) {
    Write-Error "No successful scrape.yml run found."
}

$runId = $runs[0].databaseId
$runUrl = $runs[0].url
# Write-Output so parent scripts (e.g. sync -> logs) can capture this stream; Write-Host is not captured.
Write-Output "Using run $runId"
Write-Output $runUrl

$tmp = Join-Path $env:TEMP "jobs-db-artifact-$runId"
if (Test-Path $tmp) {
    Remove-Item -Recurse -Force $tmp
}
New-Item -ItemType Directory -Path $tmp | Out-Null

& $gh run download $runId -n jobs-db -D $tmp

# The artifact holds jobs.db.enc (encrypted with PRIVATE_FILES_KEY, which this checkout's .env must
# have) or, uploaded before encryption, a plain jobs.db: src/db_artifact.py opens either.
$VenvPy = Join-Path $RepoRoot "venv\Scripts\python.exe"
# Python logs to stderr: under "Stop", Windows PowerShell would turn its first log line into an error.
$ErrorActionPreference = "Continue"
$found = (& $VenvPy -m src.db_artifact open $tmp $OutputPath 2>&1 | Out-String).Trim()
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
Remove-Item -Recurse -Force $tmp
Write-Output $found
if ($code -ne 0) {
    Write-Error "Could not open the scrape DB artifact (is PRIVATE_FILES_KEY in .env?): $found"
}
if ($found -match "Artifact database: none" -or -not (Test-Path -LiteralPath $OutputPath)) {
    Write-Error "jobs.db not found inside downloaded artifact."
}

Write-Output ""
Write-Output "Saved: $OutputPath"
Write-Output "Inspect: .\venv\Scripts\python.exe -m src.applicant.inspect_jobs_db --db `"$OutputPath`""
