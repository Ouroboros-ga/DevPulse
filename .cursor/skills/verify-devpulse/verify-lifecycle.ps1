[CmdletBinding(DefaultParameterSetName='Measure')]
param(
    [string]$Python,
    [Parameter(ParameterSetName='Doctor')][switch]$DoctorOnly,
    [Parameter(ParameterSetName='Tests')][switch]$TestsOnly,
    [Parameter(ParameterSetName='Measure')][ValidateRange(1, 8)][int]$Rounds = 1,
    [Parameter(ParameterSetName='Measure')][switch]$Light,
    [Parameter(ParameterSetName='Measure')][switch]$Timer,
    [Parameter(ParameterSetName='Measure')][switch]$TraceDiagnostics,
    [Parameter(ParameterSetName='Measure')][switch]$Hybrid,
    [Parameter(ParameterSetName='Measure')][switch]$Enhanced
)
$ErrorActionPreference = 'Stop'
if ($Hybrid -and ($Timer -or $Light -or $TraceDiagnostics -or $Rounds -gt 6)) {
    throw 'Hybrid requires a separate batch of at most six rounds.'
}
if ($TraceDiagnostics -and (-not $Enhanced -or $Rounds -gt 6)) {
    throw 'Trace diagnostics require -Enhanced and at most six rounds.'
}
if (($Light -and $Timer) -or ($Enhanced -and ($Light -or $Timer))) {
    throw 'Choose one batch type. Lightweight and timer trials use ordinary permissions only.'
}
if (-not $Python) {
    $Python = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
    if (-not (Test-Path -LiteralPath $Python)) { $Python = 'python.exe' }
}
$Python = (Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$lab = Join-Path $PSScriptRoot '..\..\..\experiments\g1-02'
Push-Location -LiteralPath $lab
try {
    & $Python -IBS -c "import sys,ctypes; sys.exit(not (sys.platform=='win32' and sys.version_info >= (3,12) and sys.maxsize > 2**32 and not ctypes.windll.shell32.IsUserAnAdmin()))"
    if ($LASTEXITCODE) { throw 'Use an ordinary Windows account and x64 CPython 3.12+.' }
    & .\build.ps1
    & $Python -EBS run.py --doctor
    if ($LASTEXITCODE) { throw 'G1-02 fixture check failed.' }
    if ($DoctorOnly) {
        & $Python -EBS batch.py --permissions
        if ($LASTEXITCODE) { throw 'G1-02 permission checks failed.' }
        return
    }
    & $Python -EBS tests.py -v
    if ($LASTEXITCODE) { throw 'G1-02 offline checks failed.' }
    if ($TestsOnly) {
        & $Python -EBS live_tests.py -v
        if ($LASTEXITCODE) { throw 'G1-02 live checks failed.' }
        return
    }
    $options = @('--rounds', "$Rounds")
    if ($Hybrid) {
        if ($Enhanced) { $options += '--enhanced' }
        & $Python -EBS hybrid.py @options
        if ($LASTEXITCODE) { throw 'Hybrid batch incomplete. Inspect batch.json.' }
        return
    }
    if ($TraceDiagnostics) { $options += '--diagnostics' }
    elseif ($Enhanced) { $options += '--enhanced' }
    if ($Light) { $options += '--light' }
    if ($Timer) { $options += '--timer' }
    & $Python -EBS batch.py @options
    if ($LASTEXITCODE) { throw 'G1-02 batch interrupted. Retain the incomplete evidence.' }
} finally {
    Pop-Location
}
