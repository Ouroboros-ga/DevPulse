$ErrorActionPreference = 'Stop'
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"

$Root = Split-Path -Parent $PSScriptRoot
$DistDir = Join-Path $Root "dist"
$StageDir = Join-Path $DistDir ("releases\devpulse-" + (Get-Date -Format "yyyyMMdd-HHmmss-fff"))
$StageScripts = Join-Path $StageDir "scripts"

Write-Host "=== 1/4 静态编译零依赖 radar.exe (+crt-static) ===" -ForegroundColor Cyan
Push-Location $Root
$PreviousFlags = $env:CARGO_ENCODED_RUSTFLAGS
try {
    # Remap source paths embedded in panic messages. Keep paths with spaces intact.
    $CargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $env:USERPROFILE '.cargo' }
    $env:CARGO_ENCODED_RUSTFLAGS = @('-C', 'target-feature=+crt-static',
        "--remap-path-prefix=$CargoHome=/cargo", "--remap-path-prefix=$Root=/devpulse") -join [char]31
    cargo build --release --workspace --locked
    if ($LASTEXITCODE -ne 0) {
        Write-Error "cargo build 失败，退出码 $LASTEXITCODE"
        exit $LASTEXITCODE
    }
    $Metadata = cargo metadata --format-version 1 --locked --filter-platform x86_64-pc-windows-msvc | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or !$Metadata.packages) { throw '无法获取依赖清单' }
} finally {
    $env:CARGO_ENCODED_RUSTFLAGS = $PreviousFlags
    Pop-Location
}

$Version = ($Metadata.packages | Where-Object name -eq 'radar-cli').version
if (!$Version) { throw '未找到 radar-cli 版本号' }
$ZipPath = Join-Path $DistDir "devpulse-$Version-win-x64.zip"

Write-Host "=== 2/4 组装便携目录 ===" -ForegroundColor Cyan
if (Test-Path $StageDir) { throw "打包目录已存在，拒绝覆盖" }
New-Item -ItemType Directory -Force -Path $StageScripts | Out-Null

$BuiltExe = Join-Path $Root "target\release\radar.exe"
Copy-Item -Path $BuiltExe -Destination (Join-Path $StageDir "radar.exe") -Force
Copy-Item -LiteralPath (Join-Path $Root 'target\release\radar-tray.exe') -Destination $StageDir
& (Join-Path $PSScriptRoot 'build-tray.ps1') -Output (Join-Path $StageDir 'radar-panel.exe')

$Utf8Bom = New-Object System.Text.UTF8Encoding($true)
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# 复制 PowerShell 脚本并统一保存为 UTF-8 with BOM（兼容 Windows PowerShell 5.1 中文）
foreach ($Name in @("start-background.ps1", "mark-lag.ps1", "generate-report.ps1", "stop-recording.ps1", "login-start.ps1")) {
    $Src = Join-Path $Root "scripts\$Name"
    $Content = [System.IO.File]::ReadAllText($Src, [System.Text.Encoding]::UTF8)
    [System.IO.File]::WriteAllText((Join-Path $StageScripts $Name), $Content, $Utf8Bom)
}

# 生成双击即用的 .bat 启动器（UTF-8 without BOM + chcp 65001）
$Bat0 = @"
@echo off
if "%~1"=="" (
    start "" "%~dp0radar-tray.exe"
) else (
    start "" "%~dp0radar-tray.exe" --upgrade-dir "%~f1"
)
"@
[IO.File]::WriteAllText((Join-Path $StageDir "0-升级或打开面板.bat"), $Bat0, $Utf8NoBom)

$Bat1 = @"
@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-background.ps1"
echo.
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "1-启动后台监测.bat"), $Bat1, $Utf8NoBom)

$Bat2 = @"
@echo off
chcp 65001 >nul
"%~dp0radar.exe" doctor
echo.
"%~dp0radar.exe" snapshot
echo.
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "2-环境体检与实时快照.bat"), $Bat2, $Utf8NoBom)

$Bat3 = @"
@echo off
chcp 65001 >nul
set /p "NOTE=请输入一句卡顿备注（直接回车使用默认）: "
if "%NOTE%"=="" set NOTE=感到卡顿（手动双击打点）
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\mark-lag.ps1" -Note "%NOTE%"
echo.
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "3-手动记录一次卡顿打点.bat"), $Bat3, $Utf8NoBom)

$Bat4 = @"
@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\generate-report.ps1" -OpenHtml
echo.
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "4-生成并打开可视化报告.bat"), $Bat4, $Utf8NoBom)

$Bat5 = @"
@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-recording.ps1"
echo.
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "5-停止后台监测.bat"), $Bat5, $Utf8NoBom)

foreach ($Action in @('Enable','Disable')) {
    $Name = if ($Action -eq 'Enable') { '6-启用登录自启动.bat' } else { '7-关闭登录自启动.bat' }
    $Bat = "@echo off`r`nchcp 65001 >nul`r`npowershell -NoProfile -File `"%~dp0scripts\login-start.ps1`" -Action $Action`r`npause`r`n"
    [System.IO.File]::WriteAllText((Join-Path $StageDir $Name), $Bat, $Utf8NoBom)
}
$Readme = @"
DevPulse — Windows 绿色便携版
============================================

同时运行多个项目和 AI 编程工具时，DevPulse 帮你查清端口属于哪个项目、哪些后台工具还在运行。
当前版本提供本机只读诊断和可选的性能记录。按项目比较环境变化仍在验证中。
托盘面板按需打开，使用 Windows 自带的 .NET Framework 4.8。
无需安装 Rust / Python / Node.js，解压后双击即可使用。

一、快速开始
------------
1. 双击「2-环境体检与实时快照.bat」查看端口、项目和分支、Agent 宿主资源、重复 MCP 和疑似孤儿进程。
   只查当前状态，到这里即可。Agent 按宿主进程树归组，不读取对话。项目或分支可能无法识别。
   先核对工作目录和相关服务。当前没有连接、父进程已退出或出现重复实例，都不能证明进程可以关闭。
2. 如需记录间歇性资源问题，双击「1-启动后台监测.bat」启动采样、独立守护和托盘。也可以双击 radar-tray.exe 直接打开面板。
   在任务栏右下角（可能在 ∧ 内）找雷达图标。绿色表示正在采集，黄色表示启动、停止中或采样延迟，
   红色表示异常，灰色表示未采集。左键展开或收起，右键可打点、查看报告、打开目录或控制采集。
   点击别处、按 Esc 或关闭面板会释放界面进程，后台采集继续。仅退出托盘也会保留采集。
   若系统隐藏图标菜单仍打开，面板会优先靠左或向上避让。面板停止后可按需生成报告，再次开始会新建会话。
   6、7 号脚本可启用或关闭当前用户登录自启动。关闭自启动不停止本次记录。
   升级时完整解压到新目录，双击「0-升级或打开面板.bat」或 radar-tray.exe。程序通过运行中的托盘或原登录快捷方式识别安装目录。
   升级会备份并更新原目录中的程序、说明和启动脚本。个人数据与登录自启动偏好不变。
   正在运行的采集器继续写入原会话，新采集器在下次启动监测前生效。升级完成后可移除新解压目录。
   多份安装或旧托盘未运行且未开启自启动时，把原便携目录拖到新版「0-升级或打开面板.bat」上即可指定目录。
   独立运行且不升级其他目录可用 radar-tray.exe --local。若提示文件占用，请关闭面板后重试。
3. 采集期间遇到卡顿时，按 Ctrl+Alt+F9 标记时间，或双击「3-手动记录一次卡顿打点.bat」添加备注。
4. 双击「4-生成并打开可视化报告.bat」查看离线报告。双击「5-停止后台监测.bat」停止记录并刷新最终报告。

二、数据存放位置
----------------
默认在本目录下的 data\session-*\ 文件夹中保存本次记录。
  - meta.json        机器配置与记录参数
  - metrics.jsonl    约每秒 1 条指标，含资源压力和前台交互评分
  - snapshots.rdz    约每 30 秒 1 条的压缩端口与 Agent 进程树快照
  - events.jsonl     手动打点、前台慢响应与资源压力峰值前 30 秒、后 15 秒的取证记录
  - report.md        Markdown 总结报告（分享前请检查敏感信息）
  - report.html      完全离线自包含的可视化时间线报告（直接双击用浏览器打开）

  - heartbeat.json   最后一次成功采样时间、进程号、自身开销和快照状态
  - system.jsonl      Windows 系统事件（仅读取相关事件元数据，不保存事件正文）
  - supervisor.json  独立守护心跳、检查间隔、停滞次数和重启次数
  - system-status.json  系统日志覆盖时间和查询失败次数
  - health.log       每分钟健康统计和异常恢复记录
本会话默认滚动预算 768 MiB，指标占一半，快照占四分之一，事件占四分之一（含最多 4 MiB 系统事件）。报告、日志和历史会话另计。
守护进程发现连续 10 次检查无进展会重启自身的采集子进程，恢复后保存到新会话。五分钟最多恢复三次。

三、隐私与安全说明
------------------
- 完全本地运行，不会向任何外部服务器上传数据。
- 默认只做只读观测与诊断，守护仅管理自己创建的采集子进程。
- 后台记录省略窗口标题和进程命令行，仍含本机项目路径、应用名和打点文字，请勿直接对外分享。
- 实时命令输出可能包含命令行片段。分享前请检查截图、报告和附件。

四、进阶命令行用法（可选）
--------------------------
  radar.exe replay --session <历史会话> --out <独立目录>   用新规则回放
  仅对本机的旧会话，可在 replay 命令后加 --local-events 回查对应时段的 Windows System 日志。
  报告按前台程序分类。低负载慢响应可展开查看线程 CPU、等待链、待完成 I/O、桌面合成和前后 5 秒指标。
  缺失的历史线程数据不能回填。进程活跃、桌面合成计数与系统事件均为线索，不能单凭时间认定根因。
  radar.exe status            记录状态、最后心跳和自身开销
  radar.exe snapshot          实时全栈快照（加 --json 输出 JSON）
  radar.exe ports --all       查看全部监听端口及冲突诊断
  radar.exe agents            查看 Agent 进程森林与重复 MCP 检测
  radar.exe doctor            Windows 开发环境体检
"@
$License = [IO.File]::ReadAllText((Join-Path $Root 'LICENSE'))
$Notices = [Text.StringBuilder]::new()
foreach ($Package in ($Metadata.packages | Where-Object source | Sort-Object name,version)) {
    $Dir = Split-Path -Parent $Package.manifest_path
    $Texts = @(Get-ChildItem -LiteralPath $Dir -File | Where-Object Name -Match '^LICENSE(\.txt|-MIT|-UNICODE)?$' | Sort-Object Name)
    if (!$Texts.Count -or $Package.license -notmatch 'MIT') { throw "请检查依赖许可证 $($Package.name)" }
    [void]$Notices.AppendLine("----- $($Package.name) $($Package.version) -----")
    foreach ($Text in $Texts) { [void]$Notices.AppendLine([IO.File]::ReadAllText($Text.FullName)) }
}
# In-place upgrades copy this file. Keep the existing update manifest format compatible.
$Readme += "`r`n`r`n$License`r`nThird-party notices`r`n$Notices"
[System.IO.File]::WriteAllText((Join-Path $StageDir "README-使用说明.txt"), $Readme, $Utf8Bom)

$Hashes = [ordered]@{}
foreach ($File in Get-ChildItem -LiteralPath $StageDir -Recurse -File) {
    $Key = $File.FullName.Substring($StageDir.Length + 1).Replace('\','/')
    $Hashes[$Key] = (Get-FileHash -Algorithm SHA256 -LiteralPath $File.FullName).Hash
}
$Manifest = [ordered]@{product='DevPulse'; revision=5; version=$Version; files=$Hashes} | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path $StageDir 'radar-release.json'), $Manifest, $Utf8NoBom)
Copy-Item -LiteralPath (Join-Path $Root 'LICENSE') -Destination $StageDir
[IO.File]::WriteAllText((Join-Path $StageDir 'THIRD-PARTY-NOTICES.txt'), $Notices.ToString(), $Utf8NoBom)

Write-Host "=== 3/4 生成压缩包 ===" -ForegroundColor Cyan

Compress-Archive -Path (Join-Path $StageDir "*") -DestinationPath $ZipPath -Force

Write-Host "=== 4/4 完成 ===" -ForegroundColor Green
$ExeInfo = Get-Item (Join-Path $StageDir "radar.exe")
$ZipInfo = Get-Item $ZipPath
Write-Host ("  便携目录: {0}" -f $StageDir)
Write-Host ("  radar.exe: {0:N2} MB" -f ($ExeInfo.Length / 1MB))
Write-Host ("  压缩包:   {0} ({1:N2} MB)" -f $ZipPath, ($ZipInfo.Length / 1MB))
