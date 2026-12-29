param(
    [string]$Output = (Join-Path (Split-Path -Parent $PSScriptRoot) 'target\release\radar-panel.exe'),
    [switch]$Test
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$Sources = @('Recording.cs','Panel.cs','Program.cs') | ForEach-Object { Join-Path $Root "tray\$_" }
$Options = @('/target:winexe', '/main:RadarTray.Program')
if ($Test) {
    $Sources += Join-Path $Root 'tray\Tests.cs'
    $Options = @('/target:exe', '/main:RadarTray.Tests')
    $Output = Join-Path $Root 'target\tray-tests.exe'
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Output) | Out-Null
& $Compiler /nologo /codepage:65001 /platform:x64 /optimize+ /warnaserror+ /r:System.Web.Extensions.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll "/out:$Output" @Options @Sources
if ($LASTEXITCODE -ne 0) { throw 'Tray build failed' }
if ($Test) {
    & $Output $Root
    if ($LASTEXITCODE -ne 0) { throw 'Tray tests failed' }
}
