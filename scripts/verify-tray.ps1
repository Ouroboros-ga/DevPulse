param([Parameter(Mandatory=$true)][string]$Stage, [string[]]$Legacy = @())
$ErrorActionPreference = 'Stop'
$Stage = (Resolve-Path -LiteralPath $Stage).Path
$Exe = Join-Path $Stage 'radar-tray.exe'
$Panel = Join-Path $Stage 'radar-panel.exe'
if (Get-Process radar-tray -ErrorAction SilentlyContinue | Where-Object Path -eq $Exe) { throw 'Use a staging copy' }

if (!('TrayProbe' -as [type])) { Add-Type -Path (Join-Path $PSScriptRoot 'TrayProbe.cs') }
foreach ($previous in $Legacy) {
    # Only use disposable copies. A duration limit guarantees recorder cleanup on test failure.
    $work = Join-Path (Split-Path -Parent $PSScriptRoot) ("target\handoff-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    Copy-Item -LiteralPath $previous -Destination "$work\radar-tray.exe"
    Copy-Item -LiteralPath $Exe -Destination "$work\radar-tray-update.exe"
    Copy-Item -LiteralPath "$Stage\radar.exe" -Destination $work
    $recorder = Start-Process -FilePath "$work\radar.exe" -ArgumentList 'record','--supervise','--out','data\session-test','--no-hotkey','--duration-secs','19' -WorkingDirectory $work -WindowStyle Hidden -PassThru
    $old = Start-Process -FilePath "$work\radar-tray.exe" -ArgumentList '--background' -WorkingDirectory $work -WindowStyle Hidden -PassThru
    $instances = @()
    try {
        $session = "$work\data\session-test"
        for ($i=0; $i -lt 60 -and !(Test-Path "$session\heartbeat.json"); $i++) { Start-Sleep -Milliseconds 100 }
        $before = Get-Content "$session\heartbeat.json" -Raw | ConvertFrom-Json
        $oldIcon = [TrayProbe]::Find($old.Id, $true)
        if (!$oldIcon.ToInt64()) { throw 'Missing legacy icon' }
        $broken = Start-Process -FilePath "$work\radar-tray-update.exe" -ArgumentList '--background','--local' -WorkingDirectory $work -WindowStyle Hidden -PassThru
        if (!$broken.WaitForExit(3000) -or !$broken.ExitCode -or $old.HasExited) { throw 'Missing panel should preserve old tray' }
        Copy-Item -LiteralPath $Panel -Destination $work
        $instances = @(1..4 | ForEach-Object {
            Start-Process -FilePath "$work\radar-tray-update.exe" -ArgumentList '--background','--local' -WorkingDirectory $work -WindowStyle Hidden -PassThru
        })
        if (!$old.WaitForExit(5000)) { throw "Legacy tray did not exit: $previous" }
        Start-Sleep -Milliseconds 1700
        $remaining = @($instances | Where-Object { !$_.HasExited })
        if ($remaining.Count -ne 1 -or ![TrayProbe]::Find($remaining[0].Id, $true).ToInt64()) { throw 'Expected exactly one replacement icon' }
        $after = Get-Content "$session\heartbeat.json" -Raw | ConvertFrom-Json
        $guard = Get-Content "$session\supervisor.json" -Raw | ConvertFrom-Json
        if ($before.pid -ne $after.pid -or $after.tick -le $before.tick -or $after.state -ne 'running' -or
            $guard.pid -ne $recorder.Id -or $guard.restarts -ne 0 -or (Test-Path "$session\stop.signal") -or
            [IO.File]::ReadAllText("$work\data\active_session.txt").Trim() -ne $session) { throw 'Session continuity failed' }
        "PASS: $previous -> 1 tray from 4 launches; recorder $($after.pid) tick $($before.tick) -> $($after.tick)"
    } finally {
        foreach ($instance in @($old) + $instances) {
            if (!$instance.HasExited) {
                $h = [TrayProbe]::Find($instance.Id, $true)
                if ($h.ToInt64()) {
                    $tid = [TrayProbe]::GetWindowThreadProcessId($h, [IntPtr]::Zero)
                    [void][TrayProbe]::PostThreadMessage($tid, 0x12, 0, 0)
                }
            }
        }
        if (Test-Path "$work\data\session-test\heartbeat.json") {
            New-Item -ItemType File -Path "$work\data\session-test\stop.signal" | Out-Null
        }
        [void]$recorder.WaitForExit(5000)
    }
}
$tray = Start-Process -FilePath $Exe -ArgumentList '--background','--local' -WindowStyle Hidden -WorkingDirectory $Stage -PassThru
try {
    Start-Sleep -Milliseconds 1200
    $icon = [TrayProbe]::Find($tray.Id, $true)
    if (!$icon.ToInt64()) { throw 'Icon missing' }
    "PASS: icon registered"
    foreach ($msg in @(0x0010, 0x0006)) {
        if (![TrayProbe]::PostMessage($icon,0x8001,1,0x0202)) { throw 'Click callback failed' }
        Start-Sleep -Milliseconds 1400
        $ui = Get-Process radar-panel -ErrorAction SilentlyContinue | Where-Object Path -eq $Panel
        if (!$ui) { throw 'Panel not running' }
        $hwnd = [TrayProbe]::Find($ui.Id, $false)
        if (!$hwnd.ToInt64()) { throw 'Panel missing' }
        if (![TrayProbe]::PostMessage($hwnd,$msg,0,0)) { throw 'Dismiss failed' }
        if (!$ui.WaitForExit(3000)) {
            [void][TrayProbe]::PostMessage($hwnd,0x10,0,0)
            throw "Panel still running after $msg"
        }
        "PASS: panel released after message $msg"
    }
    $tray.Refresh()
    "Tray WS {0:F2} MiB, private {1:F2} MiB, handles {2}" -f ($tray.WorkingSet64/1MB), ($tray.PrivateMemorySize64/1MB), $tray.Handles
} finally {
    if ($icon) { [void][TrayProbe]::PostMessage($icon,0x10,0,0) }
}
