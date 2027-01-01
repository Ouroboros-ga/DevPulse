param([string]$Image, [int]$Owner, [string]$Born, [int]$Count, [string]$Plan)
$ErrorActionPreference = 'Stop'
if ([Console]::ReadLine() -ne 'go') { exit 2 }
$children = foreach ($i in 1..$Count) {
    $info = [Diagnostics.ProcessStartInfo]::new($Image, "relay $Owner $Born $i $Plan")
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $request = [DateTime]::UtcNow.ToFileTimeUtc()
    $p = [Diagnostics.Process]::Start($info)
    $null = $p.Handle
    [PSCustomObject]@{proc=$p; request=$request; created=$p.StartTime.ToUniversalTime().ToFileTimeUtc()}
}
foreach ($item in $children) {
    $p = $item.proc
    if (-not $p.WaitForExit(20000)) { exit 3 }
    $end = $p.ExitTime.ToUniversalTime().ToFileTimeUtc()
    "$PID $($item.request) $($p.Id) $($item.created) $end $($p.ExitCode) $($p.TotalProcessorTime.Ticks)"
    $p.Dispose()
}
