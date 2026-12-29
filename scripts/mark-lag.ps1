param(
    [string]$Note = "感到卡顿（手动脚本打点）"
)

$Root = Split-Path -Parent $PSScriptRoot
$Candidates = @(
    (Join-Path $PSScriptRoot "radar.exe"),
    (Join-Path $Root "radar.exe"),
    (Join-Path $Root "target\release\radar.exe")
)
$Exe = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Exe) {
    Write-Error "未找到 radar.exe"
    exit 1
}

if ($Exe -like "*\target\release\radar.exe") {
    $BaseDir = $Root
} else {
    $BaseDir = Split-Path -Parent $Exe
}

Push-Location $BaseDir
try {
    & $Exe mark $Note
} finally {
    Pop-Location
}
