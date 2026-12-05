# Is the background Telegram polling (scheduled task) running, or did Windows block it?
# Double-click scripts\check_schedule.cmd. Prints the task's state and last result, whether
# VBScript / Windows Script Host can run (the task starts through a .vbs), Defender blocks,
# policy, gh login and the last logs, then sends the same report to your Telegram chat so it
# can be copied on another device. .env values are never read out.
param(
    [string]$TaskName = "job_finder-sync-then-telegram-ingest",
    [switch]$NoTelegram
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPy = Join-Path $RepoRoot "venv\Scripts\python.exe"
$Report = [System.Collections.Generic.List[string]]::new()
Set-Location $RepoRoot

# Task Scheduler "Last Run Result" codes.
$ResultMeaning = @{
    "0x0" = "success"
    "0x1" = "the script ended with an error (see the logs below)"
    "0x41301" = "running right now"
    "0x41303" = "has not run yet"
    "0x41306" = "stopped by the user"
    "0x8004131F" = "skipped: the previous run was still going"
    "0x800710E0" = "refused: a condition (battery, idle, network) was not met"
    "0x80070002" = "a file was not found (folder moved?)"
    "0x8007010B" = "the working folder is invalid (folder moved?)"
    "0xC000013A" = "killed (shutdown or Ctrl+C)"
    "0x80041326" = "the task is disabled"
}

function Add-Line([string]$Text) {
    $Report.Add($Text)
    Write-Host $Text
}

function Show-Task {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Add-Line "Task '$TaskName': NOT REGISTERED. Fix: .\scripts\register_sync_then_ingest_schedule.ps1 -AlsoRun"
        return
    }
    $info = $task | Get-ScheduledTaskInfo
    $code = "0x{0:X}" -f [uint32]$info.LastTaskResult
    $meaning = $ResultMeaning[$code]
    if (-not $meaning) { $meaning = "unknown code" }
    Add-Line "Task state: $($task.State)"
    Add-Line "Last run: $($info.LastRunTime), result $code ($meaning)"
    Add-Line "Next run: $($info.NextRunTime), missed runs: $($info.NumberOfMissedRuns)"
    $minutes = 0
    if ($info.LastRunTime) { $minutes = [int]((Get-Date) - $info.LastRunTime).TotalMinutes }
    if ($task.State -ne "Disabled" -and $minutes -gt 15) {
        Add-Line "WARNING: last run was $minutes min ago; it should run every few minutes."
    }
    $action = ($task.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join "; "
    Add-Line "Runs: $action"
    if ($action -match "-AlsoRun") { Add-Line "Applies by itself after Apply is pressed: yes" }
    else { Add-Line "Applies by itself after Apply is pressed: NO (only reads Telegram; register with -AlsoRun)" }
    if ($task.Principal.LogonType -eq "Interactive") { Add-Line "Runs only while you are logged in to Windows." }
}

function Test-ScriptHost {
    $vbs = Join-Path $env:TEMP "job_finder_vbs_check.vbs"
    Set-Content -Path $vbs -Value 'WScript.Echo "ok"' -Encoding ascii
    try { $out = (& cscript.exe //Nologo $vbs 2>&1 | Out-String).Trim() }
    catch { $out = $_.Exception.Message }
    Remove-Item $vbs -ErrorAction SilentlyContinue
    if ($out -eq "ok") { Add-Line "VBScript / Windows Script Host: works" }
    else { Add-Line "VBScript / Windows Script Host: BLOCKED -> $out" }
    foreach ($root in "HKCU:", "HKLM:") {
        $key = "$root\Software\Microsoft\Windows Script Host\Settings"
        $enabled = (Get-ItemProperty $key -Name Enabled -ErrorAction SilentlyContinue).Enabled
        if ("$enabled" -eq "0") { Add-Line "Windows Script Host is turned off in $root (Settings\Enabled = 0)" }
    }
}

function Show-Policy {
    foreach ($scope in "MachinePolicy", "UserPolicy") {
        $policy = Get-ExecutionPolicy -Scope $scope
        if ("$policy" -ne "Undefined") { Add-Line "Group policy sets PowerShell execution policy ($scope): $policy" }
    }
}

function Show-Defender {
    try {
        $hits = @(Get-MpThreatDetection -ErrorAction Stop |
            Where-Object { ($_.Resources -join " ") -match "job_finder|sync_then_ingest|wscript|cscript" })
    } catch {
        Add-Line "Defender history: could not be read (needs admin?)"
        return
    }
    if ($hits.Count -eq 0) { Add-Line "Defender: nothing from job_finder was blocked"; return }
    foreach ($hit in ($hits | Select-Object -Last 5)) {
        Add-Line "Defender BLOCKED at $($hit.InitialDetectionTime): $($hit.Resources -join ', ')"
    }
}

function Test-Tools {
    if (-not (Test-Path $VenvPy)) { Add-Line "venv: MISSING ($VenvPy)" }
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        Add-Line "gh: NOT INSTALLED (the sync downloads the jobs DB with gh)"
        return
    }
    & gh auth status *> $null
    if ($LASTEXITCODE -eq 0) { Add-Line "gh login: ok" }
    else { Add-Line "gh login: NOT LOGGED IN or expired. Fix: gh auth login" }
}

function Get-BotToken {
    $envPath = Join-Path $RepoRoot ".env"
    if (Test-Path $envPath) {
        foreach ($line in Get-Content $envPath) {
            if ($line -match '^\s*TELEGRAM_BOT_TOKEN\s*=\s*(.*)$') { return $Matches[1].Trim().Trim('"').Trim("'") }
        }
    }
    return [Environment]::GetEnvironmentVariable("TELEGRAM_BOT_TOKEN")
}

# Telegram keeps an unread Apply press for 24 hours. Presses that vanish within minutes were
# read by something else: a webhook on the bot, or another copy of the ingest.
function Show-TelegramQueue {
    $token = Get-BotToken
    if (-not $token) { Add-Line "Telegram: no TELEGRAM_BOT_TOKEN in .env"; return }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    try { $info = (Invoke-RestMethod -Uri "https://api.telegram.org/bot$token/getWebhookInfo" -TimeoutSec 20).result }
    catch { Add-Line "Telegram: could not reach the Bot API"; return }
    if ($info.url) {
        Add-Line "Telegram WEBHOOK IS SET (host $(([uri]$info.url).Host)): presses go there, this PC cannot read them"
    } else {
        Add-Line "Telegram webhook: none (good)"
    }
    Add-Line "Telegram updates waiting to be read: $($info.pending_update_count)"
    if ($info.last_error_message) { Add-Line "Telegram last delivery error: $($info.last_error_message)" }
}

function Show-OtherReaders {
    $others = @(Get-ScheduledTask | Where-Object {
            $text = $_.TaskName + " " + (($_.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments) $($_.WorkingDirectory)" }) -join " ")
            $_.TaskName -ne $TaskName -and $text -match "job_finder|telegram|ingest|sync_then"
        })
    foreach ($task in $others) {
        $action = ($task.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join "; "
        Add-Line "OTHER task that may read Telegram: $($task.TaskName) [$($task.State)] -> $action"
    }
    if ($others.Count -eq 0) { Add-Line "Other job_finder scheduled tasks: none" }
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match "telegram|src\.main|runner" })
    foreach ($proc in $procs) { Add-Line "Running now: $($proc.CommandLine)" }
}

function Show-Log([string]$Name) {
    $path = Join-Path $RepoRoot "logs\$Name"
    if (-not (Test-Path $path)) { Add-Line "${Name}: missing (never written)"; return }
    Add-Line "${Name}: written $((Get-Item $path).LastWriteTime)"
    Get-Content $path -Tail 8 | ForEach-Object {
        $line = "$_"
        if ($line.Length -gt 200) { $line = $line.Substring(0, 200) + "..." }
        Add-Line "  $line"
    }
}

function Send-Report {
    if ($NoTelegram -or -not (Test-Path $VenvPy)) { return }
    $file = Join-Path $RepoRoot "logs\schedule-check.txt"
    New-Item -ItemType Directory -Force -Path (Split-Path $file) | Out-Null
    Set-Content -Path $file -Value ("job_finder schedule check`n" + ($Report -join "`n")) -Encoding utf8
    $code = "from src.notifier.telegram import send_alert; import sys; " +
        "sys.exit(0 if send_alert(open(r'$file', encoding='utf-8-sig').read()[:3900]) else 1)"
    & $VenvPy -c $code
    if ($LASTEXITCODE -eq 0) { Write-Host "`nReport sent to Telegram." }
    else { Write-Host "`nCould not send the report to Telegram (bot token / chat id in .env?)." }
}

Write-Host "== job_finder background polling check ==" -ForegroundColor Cyan
Show-Task
Test-ScriptHost
Show-Policy
Show-Defender
Test-Tools
Show-TelegramQueue
Show-OtherReaders
Show-Log "sync-then-ingest-latest.log"
Show-Log "telegram-ingest-latest.log"
Send-Report
