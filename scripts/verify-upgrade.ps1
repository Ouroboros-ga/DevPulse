param(
    [Parameter(Mandatory=$true)][string]$Package,
    [Parameter(Mandatory=$true)][string]$Legacy
)
$ErrorActionPreference = 'Stop'
if (!('TrayProbe' -as [type])) { Add-Type -Path (Join-Path $PSScriptRoot 'TrayProbe.cs') }
$Work = Join-Path (Split-Path -Parent $PSScriptRoot) ('target\upgrade-' + [guid]::NewGuid().ToString('N'))
$App = Join-Path $Work '原目录 old'
$New = Join-Path $Work '新目录 new'
$Session = Join-Path $App 'data\session-test'
New-Item -ItemType Directory -Path $Work | Out-Null
Copy-Item -LiteralPath $Legacy -Destination $App -Recurse
Expand-Archive -LiteralPath $Package -DestinationPath $New
if (Test-Path "$App\data") { throw 'Use an unused release as Legacy' }
$Manifest = Get-Content "$New\radar-release.json" -Raw -Encoding utf8 | ConvertFrom-Json
function Get-InstalledTray {
    Get-Process radar-tray -ErrorAction SilentlyContinue | Where-Object Path -eq "$App\radar-tray.exe"
}
function Close-InstalledTray {
    foreach ($process in Get-InstalledTray) {
        $hwnd = [TrayProbe]::Find($process.Id, $true)
        if ($hwnd -eq [IntPtr]::Zero) { throw "No tray for $($process.Id)" }
        $tid = [TrayProbe]::GetWindowThreadProcessId($hwnd, [IntPtr]::Zero)
        [void][TrayProbe]::PostThreadMessage($tid, 0x12, 0, 0)
        if (!$process.WaitForExit(4000)) { throw 'Test tray still running' }
    }
}
function Invoke-UpgradeTest([bool]$Success) {
    $process = Start-Process -FilePath "$New\radar-tray.exe" -WindowStyle Hidden -WorkingDirectory $New -ArgumentList '--background','--upgrade-dir',('"' + $App + '"') -PassThru
    if (!$process.WaitForExit(15000) -or (($process.ExitCode -eq 0) -ne $Success)) { throw "Unexpected update result $($process.ExitCode)" }
}
function Assert-Package([bool]$Pending) {
    foreach ($entry in $Manifest.files.psobject.Properties) {
        $name = if ($Pending -and $entry.Name -eq 'radar.exe') { 'radar-next.exe' } else { $entry.Name }
        if ((Get-FileHash -LiteralPath (Join-Path $App $name)).Hash -ne $entry.Value) { throw "Unexpected content $name" }
    }
}
$Before = @{}
foreach ($file in Get-ChildItem $App -Recurse -File) { $Before[$file.FullName]=(Get-FileHash $file.FullName).Hash }
$rec = Start-Process -FilePath "$App\radar.exe" -ArgumentList 'record','--supervise','--out','data\session-test','--no-hotkey','--duration-secs','60' -WorkingDirectory $App -WindowStyle Hidden -PassThru
$tray = Start-Process -FilePath "$App\radar-tray.exe" -ArgumentList '--background','--local' -WindowStyle Hidden -WorkingDirectory $App -PassThru
try {
    for ($n=0; $n -lt 70 -and !(Test-Path "$Session\heartbeat.json"); $n++) { Start-Sleep -Milliseconds 100 }
    $initial = Get-Content "$Session\heartbeat.json" -Raw | ConvertFrom-Json
    [IO.File]::WriteAllText("$App\data\history.keep",'retained')
    [IO.File]::WriteAllText("$App\personal.keep",'retained')
    $file = "$New\scripts\mark-lag.ps1"
    $bytes = [IO.File]::ReadAllBytes($file)
    [IO.File]::AppendAllText($file, '#corrupt')
    Invoke-UpgradeTest $false
    if ($tray.HasExited) {throw 'Damaged package stopped the old tray'}
    [IO.File]::WriteAllBytes($file,$bytes)
    'PASS: rejected damaged package before handoff'
    $held = [IO.File]::Open("$App\scripts\start-background.ps1",'Open','Read','Read')
    try { Invoke-UpgradeTest $false } finally { $held.Dispose() }
    Start-Sleep -Milliseconds 1200
    if (!$tray.HasExited -or @(Get-InstalledTray).Count -ne 1) {throw 'Old tray was not restored'}
    foreach ($file in $Before.Keys) {
        if ((Get-FileHash -LiteralPath $file).Hash -ne $Before[$file]) {throw "Rollback failed $file"}
    }
    # A previous release may already have a manifest. Its contents are checked above.
    foreach ($name in @('radar-next.exe','radar-release.json')) {
        if (!$Before.ContainsKey("$App\$name") -and (Test-Path -LiteralPath "$App\$name")) {throw "Partial install: $name"}
    }
    'PASS: late file lock rolled back all changes and restarted previous tray'
    Invoke-UpgradeTest $true
    Assert-Package $true
    $installed = Get-InstalledTray
    if (@($installed).Count -ne 1 -or ![TrayProbe]::Find($installed.Id,$true).ToInt64()) { throw 'Missing upgraded tray' }
    Invoke-UpgradeTest $true
    if ((Get-InstalledTray).Id -ne $installed.Id) {throw 'Existing version not reused'}
    Start-Sleep -Milliseconds 1200
    $current = Get-Content "$Session\heartbeat.json" -Raw | ConvertFrom-Json
    $guard = Get-Content "$Session\supervisor.json" -Raw | ConvertFrom-Json
    if ($current.pid -ne $initial.pid -or $current.tick -le $initial.tick -or $guard.restarts -ne 0 -or $guard.pid -ne $rec.Id -or (Test-Path "$Session\stop.signal") -or $Before["$App\radar.exe"] -ne (Get-FileHash "$App\radar.exe").Hash) {throw 'Collector was disturbed'}
    "PASS: upgraded in original directory, PID $($current.pid), tick $($initial.tick) -> $($current.tick), repeated launch reused tray"
    Close-InstalledTray
    New-Item -ItemType File -Path "$Session\stop.signal" | Out-Null
    if (!$rec.WaitForExit(12000)) {throw 'Test recorder still active'}
    # Keep the unpacked source unavailable for the simulated next login.
    Rename-Item -LiteralPath $New -NewName 'unavailable'
    $login = Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -WorkingDirectory $App -ArgumentList '-NoProfile','-NonInteractive','-File',('"' + $App + '\scripts\start-background.ps1"'),'-DurationSecs','6','-NoHotkey' -PassThru
    if (!$login.WaitForExit(22000) -or $login.ExitCode -ne 0) { throw 'Next login failed' }
    Assert-Package $false
    $next = [IO.File]::ReadAllText("$App\data\active_session.txt").Trim()
    if ($next -eq $Session -or (Get-Content "$next\meta.json" -Raw | ConvertFrom-Json).version -ne $Manifest.version -or (Test-Path "$App\radar-next.exe")) {throw 'Pending recorder not activated'}
    if (@(Get-InstalledTray).Count -ne 1) {throw 'Missing tray after login'}
    if ([IO.File]::ReadAllText("$App\data\history.keep") -ne 'retained' -or [IO.File]::ReadAllText("$App\personal.keep") -ne 'retained') {throw 'Personal data changed'}
    "PASS: login launcher activated version $($Manifest.version) with unpack directory unavailable; personal and history files preserved"
} finally {
    if (!$rec.HasExited -and (Test-Path $Session) -and !(Test-Path "$Session\stop.signal")) {
        New-Item -ItemType File -Path "$Session\stop.signal" | Out-Null
    }
    Close-InstalledTray
}
