param(
    [string]$Python = (Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'),
    [ValidateRange(1,12)][int]$Rounds = 1,
    [switch]$DoctorOnly,
    [switch]$TestsOnly,
    [ValidatePattern('^\d{8}-\d{6}-[a-f0-9]{8}$')][string]$Audit,
    [switch]$Reuse,
    [switch]$Extended,
    [ValidateRange(1,600)][int]$Limit = 360,
    [ValidatePattern('^reuse-\d{8}-\d{6}-[a-f0-9]{8}$')][string]$ReuseAudit
)
$ErrorActionPreference = 'Stop'
$modes = @($DoctorOnly, $TestsOnly, $Audit, $Reuse, $ReuseAudit) | Where-Object { $_ }
if (@($modes).Count -gt 1 -or (($Extended -or $PSBoundParameters.ContainsKey('Limit')) -and -not $Reuse)) {
    throw 'Choose one verification mode.'
}
Push-Location -LiteralPath (Join-Path $PSScriptRoot '..\..\..\experiments\g1-03')
try {
    if ($Reuse -or $ReuseAudit) {
        if ($Reuse) {
            $trialArgs = @('--limit', "$Limit")
            if ($Extended) { $trialArgs += '--extended' }
            $log = & $Python -EBS reuse/run.py @trialArgs | ForEach-Object { Write-Host $_; $_ }
            if ($LASTEXITCODE) { throw 'Incomplete real PID reuse trial.' }
            $ReuseAudit = $log[0]
        }
        & $Python -EBS reuse/check.py $ReuseAudit
        if ($LASTEXITCODE -eq 3) { throw 'No eligible PID reuse observed. Keep this run as a control only.' }
        if ($LASTEXITCODE) { throw 'Real PID reuse audit failed.' }
        return
    }
    if (-not $Audit) {
        & $Python -IBS replay.py
        if ($LASTEXITCODE) { throw 'Replay failed.' }
        if ($TestsOnly) { return }
        [string[]]$options = if ($DoctorOnly) { @('--doctor') } else { @('--rounds', "$Rounds") }
        $batch = & $Python -EBS batch.py @options | ForEach-Object { Write-Host $_; $_ }
        if ($LASTEXITCODE) { throw 'Incomplete batch. Inspect local evidence.' }
        $Audit = $batch[-1]
    }
    & $Python -EBS audit.py $Audit
    if ($LASTEXITCODE) { throw 'Evidence audit failed.' }
} finally {
    Pop-Location
}
