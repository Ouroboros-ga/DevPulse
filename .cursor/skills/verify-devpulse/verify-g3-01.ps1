param(
    [switch]$DoctorOnly,
    [switch]$Measure,
    [switch]$Reverse,
    [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Name=('r'+[Guid]::NewGuid().ToString('N').Substring(0,12))
)
$ErrorActionPreference='Stop'
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run without elevation'}
if($DoctorOnly -and $Measure){throw 'Choose doctor OR measurement'}
$lab=(Resolve-Path "$PSScriptRoot/../../../experiments/g3-01").Path
$python="$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
$lockPath=Join-Path $env:TEMP 'DevPulse-benchmark-344f274.lock'
$lock=$null
Push-Location $lab
try {
    & ./build.ps1 -Name $Name
    $dir=New-Item -ItemType Directory "evidence/$Name"
    $build=(Resolve-Path ".local/$Name").Path
    $info=[ordered]@{
        id=$Name; build=[Environment]::OSVersion.Version.ToString(); admin=$false
        framework=Get-ItemPropertyValue 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' Release
        python=(& $python -V); cores=[Environment]::ProcessorCount; reverse=$Reverse.IsPresent
        measure=$Measure.IsPresent; doctor=$DoctorOnly.IsPresent
        hashes=Get-ChildItem ./*.cs,./*.py,./*.xaml,./*.ps1,./app.manifest,"$build/*.exe","$build/demo.tsv",$PSCommandPath |
            ForEach-Object { @($_.Name,$_.Length,(Get-FileHash -LiteralPath $_.FullName).Hash) -join ' ' }
    }
    $info | ConvertTo-Json | Set-Content "$dir/run.json" -Encoding utf8
    Write-Output "Evidence $Name"
    $sizes=500,1000,3000
    if($DoctorOnly){$sizes=@(500)}
    foreach($n in $sizes) {
        foreach($mode in 'fixed','live'){
            $frames=if($mode -eq 'live'){24}else{1}
            & $python -IBS generate.py "$dir/$mode$n.tsv" $n $frames
            if($LASTEXITCODE){throw 'generate'}
        }
    }
    & $python -IBS score.py $dir.FullName prepare
    if($LASTEXITCODE){throw 'truth'}
    if($Measure) {
        try { $lock=[IO.File]::Open($lockPath,'OpenOrCreate','ReadWrite','None') }
        catch [IO.IOException] {throw "Benchmark busy - no measurements started ($Name)"}
    }
    Set-Location $build
    function Invoke-DesktopTrial($app,$mode,$size) {
        $id="$app-$mode-$size"
        $opt=if($Measure){'measure'}else{'drive'}
        $inputName=if($mode -eq 'live'){'live'}else{'fixed'}
        & $python -IBS "$lab/isolated.py" "$build/Check.exe" "$dir/$id.log" $app $mode "$dir/$inputName$size.tsv" $opt
        $result=$LASTEXITCODE
        Write-Output "$id exit=$result"
        if($result){$failed.Add($id)}
    }
    $failed=[Collections.Generic.List[string]]::new()
    $apps='Win32','Wpf'
    if($Reverse){[array]::Reverse($apps)}
    if($Measure){Invoke-DesktopTrial off base 0}
    foreach($app in $apps) {
        if($DoctorOnly){Invoke-DesktopTrial $app doctor 500}
        else {Invoke-DesktopTrial $app hot 500}
    }
    if(!$DoctorOnly){
        foreach($n in $sizes) {
            foreach($mode in 'fixed','live'){
                foreach($app in $apps){Invoke-DesktopTrial $app $mode $n}
                [array]::Reverse($apps)
            }
        }
    }
    if($lock){$lock.Dispose(); $lock=$null}
    Set-Location $lab
    & $python -IBS score.py $dir.FullName
    if($LASTEXITCODE -or $failed.Count){throw "Review $Name $failed"}
} finally {
    if($lock){$lock.Dispose()}
    Pop-Location
}
