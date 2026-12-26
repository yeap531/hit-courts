#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('enable', 'disable')]
    [string]$Action
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or -not $env:LOCALAPPDATA) {
    throw '请在 Windows 当前用户的 PowerShell 中执行。'
}
$base = Join-Path $env:LOCALAPPDATA 'HIT-Courts'
$python = Join-Path $base 'runtime\Scripts\pythonw.exe'
$entry = Join-Path $base 'app\qc.py'
$arguments = '-IB -X utf8 "' + $entry + '" tick'
$name = 'HIT-Courts-Tick'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$marker = "HIT Courts - per-user tick v1 ($sid)"

# Task Scheduler 2.0. Interactive token only, no account password or elevation.
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$folder = $service.GetFolder('\')
$existing = $null
try {
    $existing = $folder.GetTask($name)
} catch {
    # Only ERROR_FILE_NOT_FOUND indicates a missing task.
    if ($_.Exception.GetBaseException().HResult -ne -2147024894) { throw }
}

if ($existing) {
    $old = $existing.Definition
    $owner = $old.Principal.UserId
    if ($owner -ne $sid) {
        $owner = ([System.Security.Principal.NTAccount]::new($owner)).Translate(
            [System.Security.Principal.SecurityIdentifier]).Value
    }
    if ($owner -ne $sid -or $old.RegistrationInfo.Description -ne $marker -or
        $old.Principal.LogonType -ne 3 -or $old.Principal.RunLevel -ne 0 -or
        $old.Actions.Count -ne 1 -or $old.Actions.Item(1).Type -ne 0 -or
        $old.Actions.Item(1).Path -ne $python -or $old.Actions.Item(1).Arguments -ne $arguments) {
        throw '同名计划任务与当前用户安装不匹配，未修改。'
    }
}

if ($Action -eq 'disable') {
    if ($existing) { $folder.DeleteTask($name, 0) }
    Write-Host '已关闭后续后台调度。登录会话及预约记录已保留。'
    return
}

foreach ($file in @($python, $entry)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw '未找到程序，请先执行 .\install.ps1'
    }
}
if ($existing) {
    if (-not $existing.Enabled) { $existing.Enabled = $true }
    Write-Host '当前用户的约场计划任务已启用。'
    return
}

$task = $service.NewTask(0)
$task.RegistrationInfo.Description = $marker
$task.Principal.UserId = $sid
$task.Principal.LogonType = 3
$task.Principal.RunLevel = 0
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.MultipleInstances = 2
$task.Settings.StartWhenAvailable = $true
$task.Settings.ExecutionTimeLimit = 'PT10M'
$task.Settings.Enabled = $true

# One recurring minute timer with no end date, plus a single immediate logon check.
$timer = $task.Triggers.Create(1)
$timer.StartBoundary = (Get-Date).AddSeconds(5).ToString('s', [Globalization.CultureInfo]::InvariantCulture)
$timer.Repetition.Interval = 'PT1M'
$timer.Enabled = $true
$logon = $task.Triggers.Create(9)
$logon.UserId = $sid
$logon.Enabled = $true
$exec = $task.Actions.Create(0)
$exec.Path = $python
$exec.Arguments = $arguments
$exec.WorkingDirectory = $base

# TASK_CREATE (2) fails if a same-named job appeared after the initial check.
$null = $folder.RegisterTaskDefinition($name, $task, 2, $sid, $null, 3)
Write-Host '已启用 HIT-Courts-Tick。仅在本人登录 Windows 后运行，每分钟检查本机任务。'
