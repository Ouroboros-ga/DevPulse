param(
    [Parameter(Mandatory=$true)]
    [ValidateSet('Enable','Disable')]
    [string]$Action
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $PSScriptRoot 'start-background.ps1'
$Startup = [Environment]::GetFolderPath('Startup')
$Path = Join-Path $Startup 'DevPulse.lnk'
$Legacy = Join-Path $Startup 'DevPort Radar.lnk'
# Reuse an existing shortcut so an upgrade never registers two launchers.
if (!(Test-Path -LiteralPath $Path) -and (Test-Path -LiteralPath $Legacy)) { $Path = $Legacy }
$PowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -File "' + $Launcher + '"'
$Shell = New-Object -ComObject WScript.Shell
$Link = $Shell.CreateShortcut($Path)
if (Test-Path -LiteralPath $Path) {
    if ($Link.TargetPath -ne $PowerShell -or $Link.Arguments -ne $Arguments) {
        throw "A different shortcut already exists at $Path"
    }
}
if ($Action -eq 'Disable') {
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path }
    Write-Output "Disabled login startup: $Path"
    return
}
if (!(Test-Path -LiteralPath (Join-Path $Root 'radar.exe'))) { throw 'Use the unpacked portable directory.' }
$Link.TargetPath = $PowerShell
$Link.Arguments = $Arguments
$Link.WorkingDirectory = $Root
$Link.WindowStyle = 7
$Link.Description = 'DevPulse - local recording for the current user'
$Link.IconLocation = (Join-Path $Root 'radar.exe') + ',0'
$Link.Save()
$Saved = $Shell.CreateShortcut($Path)
if ($Saved.Arguments -ne $Arguments -or $Saved.TargetPath -ne $PowerShell -or $Saved.WorkingDirectory -ne $Root) { throw "Shortcut verification failed: $Path" }
Write-Output "Enabled login startup: $Path"
