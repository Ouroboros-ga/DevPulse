param(
    [string]$Session = "",
    [switch]$OpenHtml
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
    if ($Session -ne "") {
        $Out = & $Exe report --session $Session
    } else {
        $Out = & $Exe report
    }
    $Out | ForEach-Object { Write-Host $_ }

    if ($OpenHtml) {
        $HtmlLine = $Out | Where-Object { $_ -match 'HTML:\s+(.+)$' } | Select-Object -First 1
        if ($HtmlLine -match 'HTML:\s+(.+)$') {
            $HtmlPath = $Matches[1].Trim()
            if (Test-Path $HtmlPath) {
                Start-Process $HtmlPath
            }
        }
    }
} finally {
    Pop-Location
}
