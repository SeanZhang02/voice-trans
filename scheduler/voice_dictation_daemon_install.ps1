# Second Brain — voice_dictation_daemon Task Scheduler installer
#
# Registers the System 1 voice dictation daemon to auto-start at user login,
# so Ctrl+Alt+V is responsive (< 100ms) the moment Sean signs in instead of
# paying the SenseVoice cold-load cost (~5-10s) on every press.
#
# Usage:
#   pwsh -NoProfile -ExecutionPolicy Bypass -File .\scheduler\voice_dictation_daemon_install.ps1
#
# Idempotent — re-running updates the existing task in place. Pass
# -Uninstall to remove the task. Pass -Run to launch the task immediately
# after register (useful first-install verification).
#
# Notes:
#   - Runs at user login under the *current* user's credentials. No admin
#     prompt, no SYSTEM context, no UAC weirdness.
#   - python.exe is resolved from PATH at install time and frozen into the
#     task. If you switch interpreters later, re-run this script.
#   - Logs go to %TEMP%\sb_voice_dict.log (same path the daemon uses).

[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$Run
)

$ErrorActionPreference = 'Stop'

$TaskName = 'SecondBrainVoiceDictation'
$RepoRoot = Split-Path -Parent $PSScriptRoot

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[ok] Removed scheduled task '$TaskName'."
    } else {
        Write-Host "[skip] Task '$TaskName' not present."
    }
    return
}

# Resolve python.exe
$Python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $Python) {
    Write-Error "python.exe not on PATH. Activate your venv or fix PATH first."
    exit 2
}
Write-Host "[info] Using python: $Python"
Write-Host "[info] Repo root:    $RepoRoot"

# Build action: cd to repo root, run daemon as module so package imports work.
# -u disables stdout buffering so the log file streams in real time.
$WorkingDir = $RepoRoot
$Arguments = '-u -m voice.voice_dictation_daemon'
$Action = New-ScheduledTaskAction -Execute $Python -Argument $Arguments -WorkingDirectory $WorkingDir

# Trigger: at user logon (current user)
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

# Settings: keep alive across sleep, don't stop on idle, no time limit.
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

# Run as the interactive user with their normal permissions (no S4U / SYSTEM).
$Principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Limited

# Hidden window (daemon has no UI, only systray output via AHK)
$Settings.Hidden = $true

# Re-register if exists
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[info] Removed existing task to re-register."
}

Register-ScheduledTask -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description 'Second Brain System 1 voice dictation daemon. Loads SenseVoice + silero-vad once at login so Ctrl+Alt+V hotkey responds in < 100ms. Logs to %TEMP%\sb_voice_dict.log.' | Out-Null

Write-Host "[ok] Registered '$TaskName' to start at login for user $env:USERNAME"

if ($Run) {
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 2
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "[info] LastRunTime  = $($info.LastRunTime)"
    Write-Host "[info] LastTaskResult = 0x$([Convert]::ToString($info.LastTaskResult, 16))"
    Write-Host "[info] Tail %TEMP%\sb_voice_dict.log to verify model load"
}
