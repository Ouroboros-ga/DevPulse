$Root = Split-Path -Parent $PSScriptRoot
$Candidates = @(
    (Join-Path $PSScriptRoot "radar.exe"),
    (Join-Path $Root "radar.exe"),
    (Join-Path $Root "target\release\radar.exe")
)
$Exe = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($Exe -and ($Exe -notlike "*\target\release\radar.exe")) {
    $BaseDir = Split-Path -Parent $Exe
} else {
    $BaseDir = $Root
}

$Pointer = Join-Path $BaseDir "data\active_session.txt"
if (-not (Test-Path $Pointer)) {
    Write-Host "未找到活跃会话指针：$Pointer"
    exit 0
}

$SessionDir = [IO.File]::ReadAllText($Pointer).Trim() -replace '^\\\\\?\\', ''
if ($SessionDir -and (Test-Path $SessionDir)) {
    $StopFile = Join-Path $SessionDir "stop.signal"
    New-Item -ItemType File -Force -Path $StopFile | Out-Null
    Write-Host "已发送停止信号到 $StopFile，等待记录器安全退出..."
    $Heartbeat = Join-Path $SessionDir 'heartbeat.json'
    for ($i=0; $i -lt 26; $i++) {
        Start-Sleep -Milliseconds 500
        if (!(Test-Path -LiteralPath $Heartbeat)) {break}
        $State = [IO.File]::ReadAllText($Heartbeat) | ConvertFrom-Json
        if ($State.state -eq 'stopped') {break}
        if (!(Get-Process -Id $State.pid -ErrorAction SilentlyContinue)) {break}
    }
    if ($State.state -eq 'stopped') { Write-Host '记录已保存。' -ForegroundColor Green }
    else { Write-Warning '未收到正常结束心跳，请查看 health.log。' }

    if ($Exe) {
        Write-Host "正在刷新最终分析报告..."
        Push-Location $BaseDir
        try {
            & $Exe report --session $SessionDir
        } finally {
            Pop-Location
        }
    }
} else {
    Write-Host "会话目录不存在：$SessionDir"
}
