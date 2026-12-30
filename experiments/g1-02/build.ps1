[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath '.local')) {
        New-Item -ItemType Directory -Path '.local' | Out-Null
    }
    if ((Get-Item -Force -LiteralPath '.local').Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unsafe build directory.'
    }
    $flags = @('-O2','-static','-Wall','-Wextra','-Werror','-Wl,--no-insert-timestamp')
    & g++.exe @flags -std=c++17 -municode observer.cpp -o .local/observer.exe -ladvapi32 -ltdh -lntdll -lole32
    if ($LASTEXITCODE) { throw 'Observer build failed.' }
    & gcc.exe @flags -std=c17 target.c -o .local/target.exe
    if ($LASTEXITCODE) { throw 'Target build failed.' }
    # Same source and pipe protocol, without the console subsystem startup.
    & gcc.exe @flags -std=c17 -mwindows target.c -o .local/target-windowless.exe
    if ($LASTEXITCODE) { throw 'Windowless target build failed.' }
} finally {
    Pop-Location
}
