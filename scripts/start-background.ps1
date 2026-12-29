param(
    [int]$DurationSecs = 0,
    [double]$SpikeThreshold = 28.0,
    [switch]$NoTray,
    [switch]$NoHotkey,
    [string]$StorageRoot
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Candidates = @(
    (Join-Path $PSScriptRoot "radar.exe"),
    (Join-Path $Root "radar.exe"),
    (Join-Path $Root "target\release\radar.exe")
)
$Exe = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Exe) {
    Write-Error "未找到 radar.exe，请确保与脚本同目录、在上级目录或已编译 target\release\radar.exe"
    exit 1
}

if ($Exe -like "*\target\release\radar.exe") {
    $BaseDir = $Root
} else {
    $BaseDir = Split-Path -Parent $Exe
}

if ($NoTray -and $StorageRoot) { $BaseDir = (Resolve-Path -LiteralPath $StorageRoot).Path }
$DataDir = Join-Path $BaseDir "data"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$Tray = Join-Path (Split-Path -Parent $Exe) 'radar-tray.exe'
if ((Test-Path -LiteralPath (Join-Path $BaseDir 'radar-next.exe')) -and (Test-Path -LiteralPath $Tray)) {
    $Apply = Start-Process -FilePath $Tray -ArgumentList '--apply-pending' -WorkingDirectory $BaseDir -WindowStyle Hidden -PassThru
    if (!$Apply.WaitForExit(15000) -or $Apply.ExitCode -ne 0) {
        Write-Warning "新版采集器尚未通过检查，继续使用原版。"
    }
}
if (!$NoTray) {
    if (Test-Path -LiteralPath $Tray) {
        try {
            $Probe = Start-Process -FilePath $Tray -ArgumentList '--probe' -WorkingDirectory $BaseDir -WindowStyle Hidden -PassThru
            if (!$Probe.WaitForExit(12000) -or $Probe.ExitCode -notin @(0, 10)) {
                Write-Warning "无法确认已有采集状态，暂不重复启动。"
                return
            }
            if ($Probe.ExitCode -eq 10) {
                $Upgrade = Start-Process -FilePath $Tray -ArgumentList '--background' -WorkingDirectory $BaseDir -WindowStyle Hidden -PassThru
                if (!$Upgrade.WaitForExit(20000) -or $Upgrade.ExitCode -ne 0) {
                    Write-Warning "升级未确认，请双击 radar-tray.exe 查看原因。"
                } else {
                    Write-Host "托盘已在原目录运行。原有采集和登录设置保持不变。"
                }
                return
            }
            Start-Process -FilePath $Tray -ArgumentList '--background','--local' -WorkingDirectory $BaseDir -WindowStyle Hidden
        } catch {
            Write-Warning "托盘启动失败，后台采集仍会继续。$_"
        }
    }
}

$Stamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
$SessionDir = Join-Path $DataDir "session-$Stamp"
$LogOut = Join-Path $DataDir "radar-$Stamp.out.log"
$LogErr = Join-Path $DataDir "radar-$Stamp.err.log"

$Pointer = Join-Path $DataDir "active_session.txt"
if (Test-Path -LiteralPath $Pointer) {
    $Current = [IO.File]::ReadAllText($Pointer).Trim()
    $Heartbeat = Join-Path $Current 'heartbeat.json'
    if (Test-Path -LiteralPath $Heartbeat) {
        $State = [IO.File]::ReadAllText($Heartbeat) | ConvertFrom-Json
        $Live = Get-Process -Id $State.pid -ErrorAction SilentlyContinue
        if ($Live -and ($Live.Path -eq $Exe) -and ($State.state -eq 'running')) {
            Write-Host "DevPulse 正在采集，PID $($Live.Id)，最后采样 $($State.ts)"
            return
        }
    }
}
$ArgsList = @("record", "--supervise", "--out", ('"' + $SessionDir + '"'), "--spike-threshold", $SpikeThreshold.ToString([Globalization.CultureInfo]::InvariantCulture))
if ($DurationSecs -gt 0) {
    $ArgsList += @("--duration-secs", "$DurationSecs")
}
if ($NoHotkey) { $ArgsList += '--no-hotkey' }

$Proc = Start-Process -FilePath $Exe -ArgumentList $ArgsList -WorkingDirectory $BaseDir -WindowStyle Hidden -RedirectStandardOutput $LogOut -RedirectStandardError $LogErr -PassThru
$Heartbeat = Join-Path $SessionDir "heartbeat.json"
for ($i=0; $i -lt 50; $i++) {
    if ((Test-Path -LiteralPath $Heartbeat) -or $Proc.HasExited) { break }
    Start-Sleep -Milliseconds 250
}
if ($Proc.HasExited -or !(Test-Path -LiteralPath $Heartbeat)) {
    throw "未确认记录器心跳，请检查 $LogErr 和 $SessionDir\health.log"
}
$State = [IO.File]::ReadAllText($Heartbeat) | ConvertFrom-Json
Write-Host "DevPulse 已开始后台采集。" -ForegroundColor Green
Write-Host "  PID:       $($State.pid)  (supervisor $($Proc.Id))"
Write-Host "  程序路径:  $Exe"
Write-Host "  会话目录:  $SessionDir"
if (!$NoTray -and (Test-Path -LiteralPath $Tray)) {
    Write-Host "  托盘面板:  单击右下角雷达图标（可能在 ∧ 内），关闭面板后继续采集。"
}
Write-Host "  手动打点:  按 Ctrl+Alt+F9 或双击 3-手动记录一次卡顿打点.bat"
Write-Host "  生成报告:  双击 4-生成并打开可视化报告.bat"
Write-Host "  停止记录:  双击 5-停止后台监测.bat"
