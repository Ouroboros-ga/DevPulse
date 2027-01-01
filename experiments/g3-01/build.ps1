param([ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Name='demo')
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$oldTemp=$env:TEMP
$oldTmp=$env:TMP
try {
$framework="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$out=New-Item -ItemType Directory ".local/$Name"
$env:TMP=$env:TEMP=$out.FullName
function Build-Window($Name,$Source,$References) {
    & "$framework\csc.exe" /nologo /codepage:65001 /platform:x64 /target:winexe /optimize+ /win32manifest:app.manifest "/out:$out\$Name.exe" $References Model.cs $Source
    if($LASTEXITCODE){throw 'compile'}
}
Build-Window Win32 Forms.cs @('/r:System.Drawing.dll','/r:System.Windows.Forms.dll')
$wpf="$framework\WPF"
Build-Window Wpf Wpf.cs @('/resource:Panel.xaml',"/r:$wpf\WindowsBase.dll","/r:$wpf\PresentationCore.dll","/r:$wpf\PresentationFramework.dll","/r:$framework\System.Xaml.dll")
& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -IBS generate.py "$out\demo.tsv" 500 60
if($LASTEXITCODE){throw 'input'}
$w="$framework\WPF"
& "$framework\csc.exe" /nologo /codepage:65001 /platform:x64 /target:exe /optimize+ /win32manifest:app.manifest "/out:$out\Check.exe" "/r:$w\WindowsBase.dll" "/r:$w\UIAutomationClient.dll" "/r:$w\UIAutomationTypes.dll" Check.cs
if($LASTEXITCODE){throw 'check'}
Get-ChildItem $out.FullName | Select-Object Name,Length
} finally {
    $env:TEMP=$oldTemp
    $env:TMP=$oldTmp
}
