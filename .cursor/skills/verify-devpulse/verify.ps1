[CmdletBinding()]
param(
    [string]$Python,
    [switch]$DoctorOnly,
    [switch]$InstallCandidate
)

$ErrorActionPreference = 'Stop'
if (-not $Python) {
    $Python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    if (-not (Test-Path -LiteralPath $Python)) { $Python = 'python.exe' }
}
$Python = (Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$lab = Join-Path $PSScriptRoot '..\..\..\experiments\g1-01'
Push-Location -LiteralPath $lab
try {
    & $Python -IBS -c "import sys, ctypes; sys.exit(not (sys.platform=='win32' and sys.version_info >= (3,12) and sys.maxsize > 2**32 and not ctypes.windll.shell32.IsUserAnAdmin()))"
    if ($LASTEXITCODE) { throw 'Use ordinary Windows x64 CPython 3.12+ without elevation.' }
    if ($DoctorOnly) {
        & $Python -EBS run.py --doctor-only
        if ($LASTEXITCODE) { throw 'G1-01 readiness or cleanup failed.' }
        return
    }

    & $Python -EBS tests.py -v
    if ($LASTEXITCODE) { throw 'G1-01 scorer tests failed.' }

    if ($InstallCandidate -and -not (Test-Path -LiteralPath '.local\deps')) {
        if ((Test-Path -LiteralPath '.local') -and ((Get-Item -Force -LiteralPath '.local').Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Refusing a redirected dependency directory.'
        }
        & $Python -IB -m pip --isolated --disable-pip-version-check --no-cache-dir install --quiet --only-binary=:all: --no-deps --no-compile --require-hashes --target .local/deps -r requirements.txt --index-url https://pypi.org/simple
        if ($LASTEXITCODE) { throw 'Candidate dependency setup failed.' }
    }
    if (-not (Test-Path -LiteralPath '.local\deps\psutil-7.2.2.dist-info')) {
        throw 'Run once with -InstallCandidate from a clean checkout.'
    }
    & $Python -EBS live_tests.py -v
    if ($LASTEXITCODE) { throw 'G1-01 live verification failed. Retain local evidence.' }
} finally {
    Pop-Location
}
