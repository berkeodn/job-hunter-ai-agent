# Poll Telegram (getUpdates) and write Apply / Send / Cancel presses -> jobs.db; after a press that
# queues an apply, the Python ingest starts apply.yml with gh.
# Requires no bot webhook (Telegram getWebhookInfo url empty) so getUpdates receives updates.
#
# Before the ingest, `git pull --ff-only` keeps this checkout current, at most every 30 minutes
# (timestamp: logs/last-git-pull.txt). A failed pull is logged and the ingest runs anyway.
#
# Schedule (sync + ingest): .\scripts\register_sync_then_ingest_schedule.ps1
# Log: logs/telegram-ingest-latest.log (overwritten each run — only last run kept).
#
# Examples:
#   .\scripts\run_telegram_ingest.ps1
#   .\scripts\run_telegram_ingest.ps1 -AlsoRun   # ingest then applicant runner
#   .\scripts\run_telegram_ingest.ps1 -VerboseLog   # full Python stdout every run (larger logs)

param(
    [switch]$AlsoRun,
    # If set, always append full ingest/runner output. Default: one-line "idle" when nothing to do.
    [switch]$VerboseLog
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPy = Join-Path $RepoRoot "venv\Scripts\python.exe"
$LogDir = Join-Path $RepoRoot "logs"
$LogFile = Join-Path $LogDir "telegram-ingest-latest.log"
$PullStampFile = Join-Path $LogDir "last-git-pull.txt"
$PullEveryMinutes = 30

if (-not (Test-Path $VenvPy)) {
    Write-Error "venv not found: $VenvPy"
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$env:PYTHONIOENCODING = "utf-8"
Set-Location $RepoRoot

function Invoke-VenvPythonCapturing {
    param([string]$Python, [string[]]$Arguments, [string]$WorkDir)
    Push-Location $WorkDir
    try {
        $lines = @(& $Python @Arguments 2>&1)
        $exit = $LASTEXITCODE
        if ($null -eq $exit) { $exit = 0 }
        $text = ($lines | ForEach-Object {
                if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { "$_" }
            }) -join "`r`n"
        return @{ Text = $text; ExitCode = $exit }
    } finally {
        Pop-Location
    }
}

# git pull --ff-only when the timestamp file is missing or older than $EveryMinutes.
# Returns $null when not due, else @{ Text; ExitCode }. Never throws; writes the timestamp either way.
function Invoke-GitPullIfDue {
    param([string]$RepoRoot, [string]$StampFile, [int]$EveryMinutes)
    # git writes progress ("From github.com:...") to stderr. Under Windows PowerShell 5.1 with
    # ErrorActionPreference Stop, a redirected stderr line throws; relax it in this function only.
    $ErrorActionPreference = "Continue"
    if ((Test-Path $StampFile) -and ((Get-Item $StampFile).LastWriteTime -gt (Get-Date).AddMinutes(-$EveryMinutes))) {
        return $null
    }
    # A scheduled task cannot answer a credential prompt: fail instead of hanging.
    $env:GIT_TERMINAL_PROMPT = "0"
    $env:GCM_INTERACTIVE = "never"
    # Nor a passphrase or host-key prompt (ssh remotes), nor wait on a stalled connection: a hung pull
    # would stop the ingest, and Telegram drops presses nobody fetches within 24 hours.
    if (-not $env:GIT_SSH_COMMAND) { $env:GIT_SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=15" }
    $text = "git not found on PATH"
    $exit = 1
    try {
        if (Get-Command git -ErrorAction SilentlyContinue) {
            # https: give up when under 1 KB/s for 30 s.
            $lines = @(& git -C $RepoRoot -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=30 pull --ff-only 2>&1)
            $exit = $LASTEXITCODE
            if ($null -eq $exit) { $exit = 0 }
            $text = ($lines | ForEach-Object {
                    if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { "$_" }
                }) -join "`r`n"
        }
    } catch {
        $exit = 1
        $text = "git pull could not run: " + $_.Exception.Message
    }
    $pulledAt = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    try {
        Set-Content -Path $StampFile -Value $pulledAt -Encoding utf8
    } catch {
        $text += "`r`n(could not write " + $StampFile + ": " + $_.Exception.Message + ")"
    }
    return @{ Text = $text; ExitCode = $exit }
}

$stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")

$code = 0
try {
    # Pull first so this run already uses the new code. $null = not due this run.
    $pull = Invoke-GitPullIfDue -RepoRoot $RepoRoot -StampFile $PullStampFile -EveryMinutes $PullEveryMinutes

    $r1 = Invoke-VenvPythonCapturing -Python $VenvPy -Arguments @("-m", "src.applicant.telegram_ingest") -WorkDir $RepoRoot
    $code = $r1.ExitCode

    $r2 = $null
    if ($AlsoRun -and $code -eq 0) {
        $r2 = Invoke-VenvPythonCapturing -Python $VenvPy -Arguments @("-m", "src.applicant.runner") -WorkDir $RepoRoot
        $code = $r2.ExitCode
    }

    # Parse "Telegram ingest finished: N callback(s) -> DB" so non-zero runs always get full log, not one-line idle.
    $ingestCount = $null
    if ($r1.Text -match 'Telegram ingest finished:\s*(\d+)\s*callback') {
        $ingestCount = [int]$Matches[1]
    }
    $ingestIdle = ($r1.ExitCode -eq 0) -and ($ingestCount -eq 0)
    # If telegram_poll logged anything (queue ack, duplicate apply, etc.), keep full stdout in the log file.
    # Otherwise idle mode would only write one line and drop those INFO lines.
    $hasTelegramPollDetail = $r1.Text -match 'telegram_poll: Ingest:'
    # Warnings (features file not written, getUpdates failed, ...) keep the full log too.
    $hasWarning = $r1.Text -match '\[(WARNING|ERROR)\]'
    # A pull that changed nothing stays out of the full log; an update or a failure is kept.
    $pullQuiet = ($null -eq $pull) -or (($pull.ExitCode -eq 0) -and ($pull.Text -match 'Already up.to.date'))
    $runnerIdle = $false
    if ($AlsoRun -and $null -ne $r2) {
        $runnerIdle = ($r2.ExitCode -eq 0) -and ($r2.Text -match "No pending applications")
    }
    $useOneLine = (-not $VerboseLog) -and $ingestIdle -and ((-not $AlsoRun) -or $runnerIdle) -and (-not $hasTelegramPollDetail) -and (-not $hasWarning) -and $pullQuiet

    if ($useOneLine) {
        $line = "[$stamp] idle ingest=0 callbacks"
        if ($null -ne $pull) { $line += " git-pull=up-to-date" }
        if ($AlsoRun) { $line += " runner=no pending" }
        $line += " exit=$code"
        Set-Content -Path $LogFile -Value $line -Encoding utf8
        Write-Output $line
    } else {
        $parts = [System.Collections.Generic.List[string]]::new()
        $parts.Add("===== $stamp run_telegram_ingest AlsoRun=$AlsoRun =====")
        if ($null -ne $pull) {
            $parts.Add("----- git pull --ff-only (exit $($pull.ExitCode)) -----")
            if ($pull.Text) {
                $parts.Add($pull.Text)
                Write-Output $pull.Text
            }
        }
        if (($null -ne $ingestCount) -and ($ingestCount -gt 0)) {
            $parts.Add("[ingest] $ingestCount callback(s) processed - full output below")
        }
        if ($r1.Text) {
            $parts.Add($r1.Text)
            Write-Output $r1.Text
        }
        if ($AlsoRun -and $null -ne $r2) {
            $parts.Add("----- runner -----")
            if ($r2.Text) {
                $parts.Add($r2.Text)
                Write-Output $r2.Text
            }
        }
        $parts.Add("===== exit code: $code =====")
        Set-Content -Path $LogFile -Value ($parts -join "`r`n") -Encoding utf8
    }
} catch {
    Set-Content -Path $LogFile -Value ("[$stamp] ERROR: " + ($_ | Out-String)) -Encoding utf8
    throw
}

exit $code
