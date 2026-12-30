[CmdletBinding(DefaultParameterSetName = 'Suite')]
param(
    [string]$Python,
    [Parameter(ParameterSetName = 'Doctor', Mandatory = $true)][switch]$DoctorOnly,
    [Parameter(ParameterSetName = 'Volumes', Mandatory = $true)][switch]$CrossDrive,
    [Parameter(ParameterSetName = 'Suite')][switch]$InstallCandidate,
    [Parameter(ParameterSetName = 'Suite')][switch]$FollowUp,
    [Parameter(ParameterSetName = 'Suite')][ValidateRange(0, 100)][int]$Rounds = 0,
    [Parameter(ParameterSetName = 'Replay', Mandatory = $true)][string]$Replay
)

$ErrorActionPreference = 'Stop'
if (-not $Python) {
    $Python = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
    if (-not (Test-Path -LiteralPath $Python)) { $Python = 'python.exe' }
}
$Python = (Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$lab = Join-Path $PSScriptRoot '..\..\..\experiments\g1-04'
Push-Location -LiteralPath $lab
try {
    & $Python -IBS -c "import sys,ctypes;sys.exit(not (sys.platform=='win32' and sys.version_info >= (3,12) and sys.maxsize>2**32 and not ctypes.windll.shell32.IsUserAnAdmin()))"
    if ($LASTEXITCODE) { throw 'Use ordinary Windows x64 CPython 3.12+ without elevation.' }
    if ($CrossDrive) {
        & $Python -EBS cross_tests.py -v
        if ($LASTEXITCODE) { throw 'G1-04 C/D worktree checks failed. Retain the run evidence.' }
        return
    }
    if ($Replay) {
        & $Python -EBS series.py --verify $Replay
        if ($LASTEXITCODE) { throw 'G1-04 evidence replay failed.' }
        return
    }
    if ($Rounds % 4) { throw 'Use a multiple of four for balanced measurement orders.' }
    if ($DoctorOnly) {
        & $Python -EBS experiment.py --doctor-only
        if ($LASTEXITCODE) { throw 'G1-04 readiness or cleanup failed. Retain evidence.' }
        return
    }
    & $Python -EBS tests.py -v
    if ($LASTEXITCODE) { throw 'G1-04 scoring tests failed.' }

    # Reuse only the locked wheel and independent controller helpers, never the port adapter.
    $cache = '..\g1-01\.local'
    foreach ($path in @('..\g1-01', $cache, "$cache\deps")) {
        if ((Test-Path -LiteralPath $path) -and ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Refusing redirected dependencies.'
        }
    }
    if ($InstallCandidate -and -not (Test-Path -LiteralPath "$cache\deps")) {
        & $Python -IB -m pip --isolated --disable-pip-version-check --no-cache-dir install --quiet --only-binary=:all: --no-deps --no-compile --require-hashes --target "$cache\deps" -r '..\g1-01\requirements.txt' --index-url https://pypi.org/simple
        if ($LASTEXITCODE) { throw 'Pinned candidate dependency installation failed.' }
    }
    if (-not (Test-Path -LiteralPath "$cache\deps\psutil-7.2.2.dist-info")) {
        throw 'First use requires -InstallCandidate or the existing locked wheel.'
    }
    if ($FollowUp) {
        & $Python -EBS follow_tests.py -v
        if ($LASTEXITCODE) { throw 'G1-04 additional controls failed.' }
        if (-not $Rounds) { $Rounds = 4 }
        & $Python -EBS paired_tests.py $Rounds -v
        if ($LASTEXITCODE) { throw 'G1-04 paired checks or replay failed. Retain all evidence.' }
        return
    }
    & $Python -EBS live_tests.py -v
    if ($LASTEXITCODE) { throw 'G1-04 live checks failed. Retain evidence.' }
    if ($Rounds) {
        & $Python -EBS series_tests.py $Rounds -v
        if ($LASTEXITCODE) { throw 'G1-04 measurements or replay failed. Retain the full series.' }
    }
} finally {
    Pop-Location
}
