# G1-02 · 运行实例与生命周期

从 Windows 上的真实创建、退出和观测动作核对每次运行。只执行 [#3](https://github.com/Ouroboros-ga/DevPulse/issues/3)。
[实验设计与指标](../../../../experiments/g1-02/README.md) 和 [脱敏结果](../../../../experiments/g1-02/RESULTS.md) 单独维护。

## Launch

普通用户启动 PowerShell，准备标准 x64 CPython 3.12+、x64 MinGW-w64 的 gcc、g++ 及 Windows 头文件和导入库。本机验证过 GCC 16.1。
无需安装 Python 依赖、访问网络或打开端口。干净目录只需保留本 Skill、`experiments/g1-02` 源码及
`experiments/g1-01/win.py` 的相对位置。不要复制原有证据和可执行文件。下面从项目根目录开始。

```powershell
$verify = '.\.cursor\skills\verify-devpulse\verify-lifecycle.ps1'
$py = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
& $verify -Python $py -DoctorOnly
```

## Doctor

每次入口均重新编译，勿并行运行。测试服务必须用私有管道回答本轮随机质询，原始句柄的身份、实际退出码和目录复查要一致。
只跑体检应见 `ready=true`、`clean=true` 和 `complete=null`。权限探针在各自的 run.json 里另记 open。
`blocked` 与 Win32 代码 5 表示该令牌无法启动该条路线，检查本身可以完成。不能据此填零或宣称 ETW 捕获通过。

## Drive

```powershell
& $verify -Python $py -TestsOnly
& $verify -Python $py -Rounds 6
& $verify -Python $py -Light -Rounds 6
& $verify -Python $py -Timer -Rounds 6
& $verify -Python $py -Enhanced -Rounds 6
& $verify -Python $py -Enhanced -TraceDiagnostics -Rounds 6
```

- 测试入口分别跑公开查询、评分、回放和实机控制器。用例预期见 `tests.py` 和 `live_tests.py`。
- 常规批次有未启用候选的基线、三档全量快照和两档快照加句柄。若已具备 ETW 权限也在普通批次运行。
- 精简快照批次独立配对基线，需 Windows 11 26100.4770 或更新版本且相应原生查询可用。失败时保留错误。
- `-Timer` 只改变精简表的唤醒方式。按 10 和 5 毫秒分别测试高分辨率等待计时器，另配相同计划的普通基线。
- 增强入口都先用普通令牌探测。确有权限缺口时每批只给本地编译的 observer.exe 一次 Windows UAC 授权，控制器与所有目标保持非管理员。拒绝或中断则保留本批原件，不尝试改组、关闭 UAC 或复用外部会话。
- `-Enhanced` 先对照共享和分处理器缓冲，正反各一次。随后比较自动刷新、主动刷新、ETW 加快照。
- `-Enhanced -TraceDiagnostics` 最多 6 轮。先验证自测标记，再比较宽缓冲两档、精简快照混合及独立的系统进程事件。权限允许时用普通令牌。单个诊断配置受阻时保留错误，不计入实测组。各个自测事件既不表示进程交付，也不计入捕获率。
- `-Rounds 1` 是短复跑。每档正式测量后另开暂停场景。每次保留输出中的 batch ID，一起复算的批次轮数要一致。只跑普通批次也能复核。

### 系统 ETW 与精简快照同时观察

只复跑[这组对照](../../../../experiments/g1-02/HYBRID.md)时，在 Launch 之后独立执行下面的命令。
省去 `-Enhanced` 时只允许普通令牌。若普通探针均返回 5，该次批次会保留探针并以未完成结束。
正式组轮换六条路线的执行顺序，常规六轮、短进程四轮和一次暂停组，合计 68 次含三次探针。
短跑可用 `-Rounds 1`。不同批次不混算。普通控制器需保持运行到输出 finished 和 helper_exit。

```powershell
$lines = & $verify -Python $py -Hybrid -Enhanced -Rounds 6
if (-not $?) { throw 'Review the failed batch before proceeding' }
$lines
$index = $lines | Select-Object -Last 1 | ConvertFrom-Json
if (-not $index.finished) { throw 'Incomplete hybrid batch' }
Push-Location -LiteralPath '.\experiments\g1-02'
try {
    $summary = & $py -EBS hybrid_review.py $index.batch
    if ($LASTEXITCODE) { throw 'Hybrid review failed' }
    $summary
    $auditName = ($summary -split ' ')[0]
    & $py -IBS audit.py --verify $auditName
    if ($LASTEXITCODE) { throw 'Evidence has changed' }
    & $py -EBS hybrid_tables.py $auditName
    if ($LASTEXITCODE) { throw 'Table generation failed' }
} finally {
    Pop-Location
}
```

复核先重跑公开 query 和 score，再从同一原始流移除 kstart、kstop，要求实例、端点和缺口完全相同。
禁止用裸 PID 或近似时间把系统通知拼成已确认实例。按同轮唯一 PID、事件时间、到达时间及退出码独立核对线索。
核查 cases 下的 deliveries、trace 和分桶，分别报告仅有线索、退出前到达、误关联及完全漏采。
常规和短进程各自用同种子的空白基线和 timer10 作对照，按轮求差后再汇总。批次完成只说明执行和清理成功。
存在未关联通知时，即使所有目标均另有完整句柄证据，单次 score 的 complete 仍会为 false。

### 事件交付为零时的权限对照

在本机普通用户 PowerShell 下只读检查提供程序清单。下面的 WMI 探针只用本次生成的随机映像名测试临时订阅权限。
它不启动目标，不读取其他程序的事件内容，成功时立即停止，失败时也释放对象。结果单列，不参加负载比较。

```powershell
$provider = Get-WinEvent -ListProvider 'Microsoft-Windows-Kernel-Process'
$provider.Id
$provider.Events | Where-Object { $_.Id -in @(1,2) } |
    Select-Object Id, Version, @{Name='Level'; Expression={$_.Level.Value}},
        @{Name='Keywords'; Expression={($_.Keywords | ForEach-Object { $_.Value }) -join ','}}
$probeName = 'dp' + [guid]::NewGuid().ToString('N').Substring(0,9) + '.exe'
foreach ($kind in 'Start','Stop') {
    $watcher = [System.Management.ManagementEventWatcher]::new(
        "SELECT * FROM Win32_Process${kind}Trace WHERE ProcessName='$probeName'")
    try {
        $watcher.Start()
        $watcher.Stop()
        "$kind available"
    } catch {
        $failure = $_.Exception.GetBaseException()
        "$kind $($failure.GetType().Name) $($failure.ErrorCode)"
    } finally {
        $watcher.Dispose()
    }
}
```

## Evidence

以下在 `experiments/g1-02` 目录运行。将普通、精简、计时器、增强和事件诊断命令末行 JSON 的 batch 值分别赋给下列变量。
只跑了部分批次时删掉对应参数。审阅增强批次时同时提供同一组种子的普通基线。复核既有报告可直接用
[结果页的批次索引](../../../../experiments/g1-02/RESULTS.md)。

```powershell
$review = & $py -EBS audit.py $ordinaryBatch $lightBatch $timerBatch $enhancedBatch $diagnosticBatch | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Review failed' }
& $py -IBS audit.py --verify $review.audit
& $py -IBS tables.py "evidence\$($review.audit)"
$index = Get-Content -Raw "evidence\$ordinaryBatch\batch.json" | ConvertFrom-Json
$run = ($index.trials | Where-Object { $_.mode -eq 'watch25' -and $_.case -eq 'matrix' } | Select-Object -First 1).run
& $py -EBS audit.py --run $run
& $py -IBS query.py "evidence\$run\stream.jsonl"
& $py -IBS score.py "evidence\$run\truth.json" "evidence\$run\candidate.json"
& $py -EBS controls.py $run
```

- 用可重复的 `--pid` 选择一组进程，`--since-ft`、`--until-ft` 指定左闭右开的 FILETIME 区间。查不到时先读原始 stream.jsonl、观察窗口和缺口，再核对同 PID 的每个创建时间。
- 查看汇总中的 `traces` 和 `notifications`。按诊断、常规和暂停窗口依次核对自测、全部回调、提供程序、启停类型、映像过滤后的通知与会话丢失。没有自测计数的旧版本用空值。系统通知只有 PID 和事件时间时，必须留在 `signals`，独立时间核对只统计通知到达，不能替代实例身份。不要用会话级丢失数推算目标漏采数。
- 批次审计重读真值、回放原始输出、重算逐实例评分、核查配对计划，保存各文件哈希和分桶汇总。`--verify` 也可直接传入已有的 audit 文件名，检查原件在归档后是否变化。审计退出 0 表示证据可复算。完整捕获由 score 的 `complete` 表示，缺少任何一端都不能算完整。评分器返回 0 为完整，1 为不完整，2 为输入不可用。
- 从正式 watch25 轮复制两次有完整证据的快速重启作为回放。查看 controls 目录的 index.json、每组的真值、副本和评分。预期只有受控重用正例完整，两个删事件和三个违规导出都被识别。

### 按两个 PID 和时间段查实机暂停窗口

在计时器批次完成后执行。下面只用真值选择要查询的两个 PID，查询程序仅接收公开流和过滤条件。
暂停前发现、暂停内退出的实例应没有退出时间。暂停内创建并活到恢复后的实例应有正确创建时间，
首次观测不早于恢复。只查暂停区间应返回空实例列表和一段明确的空档。

```powershell
$timerIndex = Get-Content -Raw "evidence\$timerBatch\batch.json" | ConvertFrom-Json
$gapRun = ($timerIndex.trials | Where-Object { $_.mode -eq 'timer10' -and $_.case -eq 'gap' }).run
$targets = Get-Content -Raw "evidence\$gapRun\truth.json" | ConvertFrom-Json
$log = Get-Content -Raw "evidence\$gapRun\run.json" | ConvertFrom-Json
$lost = $targets | Where-Object scenario -eq 'lost_in_pause'
$late = $targets | Where-Object scenario -eq 'born_in_pause'
$both = & $py -IBS query.py "evidence\$gapRun\stream.jsonl" --pid $lost.pid --pid $late.pid --since-ft $log.open.at --until-ft $log.close.at | ConvertFrom-Json
if ($LASTEXITCODE -or $both.instances.Count -ne 2) { throw 'Expected two observed instances' }
$first = $both.instances | Where-Object created_ft -eq $lost.created_ft
$next = $both.instances | Where-Object created_ft -eq $late.created_ft
if (-not $first -or -not $next -or $null -ne $first.exit_ft -or $next.origin -ne 'gap' -or
    $next.exit_ft -ne $late.exited_ft -or $next.exit_code -ne $late.code -or
    $next.first_ft -lt $log.resume.at) { throw 'Incorrect pause evidence' }
$pause = & $py -IBS query.py "evidence\$gapRun\stream.jsonl" --since-ft $log.pause.at --until-ft $log.resume.at | ConvertFrom-Json
if ($LASTEXITCODE -or $pause.instances.Count -or $pause.gaps.Count -ne 1 -or $pause.gaps[0].reason -ne 'pause') {
    throw 'Blind interval has unexpected evidence'
}
```

### 实机补充样本

下列命令在支持精简表的主机上执行。连续观测每秒至多创建一个测试目标，见到自然 PID 重用即止。
确认 `natural_reuse` 与 `reuse.verified`，并核对整段和前后两段的行数、两个创建时间和各自退出。
未出现重用时标未验证。`transient` 使用私有输入 EOF，无额外休眠，只比较 24 个新目标。
`boundary` 使用同一 C 源码的 Windows 子系统版，逐个交错运行 48 个短目标，区分实际小于 10 ms 与 10–100 ms。
各组单独统计，不与回放或主表混算。

```powershell
$c = & $py -EBS run.py --mode lite25 --case continuity --limit 540 | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Incomplete continuity run' }
& $py -EBS audit.py --run $c.run
$t = & $py -EBS run.py --mode timer10 --case continuity --limit 240 | ConvertFrom-Json
if ($LASTEXITCODE) { throw 'Incomplete timer continuity run' }
& $py -EBS audit.py --run $t.run
function Invoke-DevPulseShortTrials($case, $first, $second) {
    $shortRuns = foreach ($seed in 10200..10203) {
        $modes = if ($seed % 2) { $second, $first } else { $first, $second }
        foreach ($mode in $modes) {
            $s = & $py -EBS run.py --mode $mode --case $case --seed $seed | ConvertFrom-Json
            if ($LASTEXITCODE) { throw 'Incomplete short trial' }
            $s.run
        }
    }
    $shortRuns
    & $py -EBS audit.py "--$case" @shortRuns
    if ($LASTEXITCODE) { throw 'Short cohort review failed' }
}
Invoke-DevPulseShortTrials transient lite10 lite25
Invoke-DevPulseShortTrials boundary lite10 lite25
Invoke-DevPulseShortTrials boundary timer10 timer5
```

## Cleanup

退出靠定时自然结束、仅本轮持有的私有管道 EOF 或观察器的 X 指令。核对每项的 created_ft、final_created_ft、
exited_ft、code 以及工作目录已消失。ETW 要核实 stop_rc 和 process_rc 为 0、check_rc 为 4201，
增强批次还要核实 helper_exit 为 0。异常时查本轮证据，不能按名称、端口、裸 PID 强杀，也不得停止已有会话。
本地 evidence/、.local/ 不进版本库，保留失败样本。只有脱敏汇总可对外分享。
