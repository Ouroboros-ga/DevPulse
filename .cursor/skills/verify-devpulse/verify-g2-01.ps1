[CmdletBinding(DefaultParameterSetName='Suite')]
param(
    [string]$Python,
    [Parameter(ParameterSetName='Doctor',Mandatory)][switch]$DoctorOnly,
    [Parameter(ParameterSetName='Replay',Mandatory)][ValidatePattern('^[0-9a-f]{12}$')][string]$Replay,
    [Parameter(ParameterSetName='Suite')][ValidateRange(1,10)][int]$Rounds = 3,
    [Parameter(ParameterSetName='Soak',Mandatory)][switch]$Soak,
    [Parameter(ParameterSetName='Checks',Mandatory)][switch]$ChecksOnly
)
$ErrorActionPreference = 'Stop'
if (-not $Python) {
    $Python = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
    if (-not (Test-Path -LiteralPath $Python)) { $Python = 'python.exe' }
}
$Python = (Get-Command $Python -CommandType Application | Select-Object -First 1).Source
Push-Location -LiteralPath (Join-Path $PSScriptRoot '..\..\..\experiments\g2-01')
try {
    & $Python -ISB -c "import sys,ctypes;sys.exit(not (sys.platform=='win32' and sys.version_info >= (3,12) and sys.maxsize>2**32 and not ctypes.windll.shell32.IsUserAnAdmin()))"
    if ($LASTEXITCODE) { throw 'Use ordinary Windows x64 CPython 3.12+.' }
    if ($DoctorOnly) {
        & $Python -ISB checks.py --doctor
        if ($LASTEXITCODE) { throw 'G2-01 doctor failed' }
        return
    }
    if (!$Replay) {
        & $Python -ISB checks.py --live
        if ($LASTEXITCODE) { throw 'G2-01 checks failed' }
        if ($ChecksOnly) { return }
        $options = @('--rounds', $Rounds)
        if ($Soak) { $options = @('--rounds', 1, '--soak') }
        $batch = & $Python -ISB bench.py @options | ForEach-Object { Write-Host $_; $_ }
        if ($LASTEXITCODE) { throw 'Batch failed or lock busy. Retain evidence and retry later.' }
        $Replay = @($batch)[0]
    }
    & $Python -ISB grade.py $Replay
    if ($LASTEXITCODE) { throw 'Raw evidence or invariant failed' }
    Write-Host "Review evidence/$Replay/score.json including misses and outliers."
}
finally {
    Pop-Location
}
