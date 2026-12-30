# G1-02 · 运行实例与生命周期

依据 [产品规格 #1](https://github.com/Ouroboros-ga/DevPulse/issues/1) 的独立黑盒约定、
[任务 #3](https://github.com/Ouroboros-ga/DevPulse/issues/3) 的时间语义和
[G1-01](../g1-01/RESULTS.md) 的验证方式。本目录仅供技术实验。候选可替换，不指定产品依赖。

[本机结果与选型](RESULTS.md) · [每桶、每场景及成本](BREAKDOWN.md) · [复跑步骤与预期](../../.cursor/skills/verify-devpulse/features/lifecycle.md)

**补测**　[系统 ETW 与精简快照、句柄并行](HYBRID.md) · [同批轮询对照与逐轮差值](HYBRID-BREAKDOWN.md)

G1-01 的 20/20 仅支持按需查双端口。本票只复用它的 Windows 句柄测量函数、先验质询、
独立 CLI 评分和本地取证约定。控制器、测试程序和观察器均不依赖旧版采集器、端口或 psutil。

## 先约定公开测试边界

| 入口 | 能检出 | 不能证明 |
| --- | --- | --- |
| 启动控制器的创建结果、原始进程句柄、时间及实际退出码 | 启动失败、实测寿命、重启与并发是否成立、清理遗漏 | 候选发现了谁 |
| 只给随机同名测试映像和观察指令的候选，公开事件及区间查询 JSON | 创建与发现混淆、失联冒充退出、空档补造、跨代拼接 | 其他用户的可见性、候选内部实现 |
| 离线评分的两份独立输入、逐项差异及退出码 | 漏采、误关联、重复、空分母、延迟计算错误 | 回放曾在实机发生 |
| 项目 Skill 的运行结果、成本、权限及资源复查 | 同等负载相对基线的差异、不可用、残留 | 长期成本、无关程序健康状态 |

实机只启动本轮短期、低负载、自然退出的测试进程。不同轮次使用独立空目录和随机映像名。
无压力测试、无按名称清理、无强制终止、无常驻安装。只允许本轮创建且持有句柄的 ETW 会话，
不接管已有会话。真实结果、故障注入和回放分开保存。

## 从空目录复跑

在 Windows x64 普通令牌下，保留本目录源码、`../g1-01/win.py` 和项目
[`verify-lifecycle.ps1`](../../.cursor/skills/verify-devpulse/verify-lifecycle.ps1) 的相对位置。
需要 CPython x64 3.12+ 和 MinGW-w64 x64 的 gcc、g++，具体版本见结果。无需第三方 Python 包。
从项目根目录执行，保留每次输出的 run 和 batch 标识。

```powershell
$verify = '.\.cursor\skills\verify-devpulse\verify-lifecycle.ps1'
& $verify -DoctorOnly
& $verify -TestsOnly
& $verify -Rounds 6
& $verify -Light -Rounds 6
& $verify -Timer -Rounds 6
# 普通令牌确实无法开启 ETW 时，单独运行增强对照，需要人工确认 UAC
& $verify -Enhanced -Rounds 6
# 订阅自测与第二种系统事件源，单次最多 6 轮
& $verify -Enhanced -TraceDiagnostics -Rounds 6
```

同一目录的入口依次运行。每次编译覆盖本目录下的实验二进制。普通和增强入口采用相同计划，
增强入口仅提升临时原生观察器，普通控制器保留真值和所有启动操作。不更改策略或组成员。
拒绝时保留错误，无法以同一令牌实测的组留空。普通能力探针与健康检查都不产生捕获分数。

## 被比较的方案

| 代号 | 如何发现 | 如何确认退出 |
| --- | --- | --- |
| baseline | 不启动观察器，控制器照常运行相同目标 | 只保留真值 |
| poll1000 / 100 / 25 | 相应毫秒间隔读取全量进程表，取得 PID 与创建时间 | 保持未知。两次快照间消失无法给出退出时间和状态 |
| watch100 / 25 | 同一全量表。仅对匹配目标打开只读句柄，逐个核对创建时间 | 轮询已核实的句柄，等有信号后读取退出时间和状态 |
| lite100 / 25 / 10 | 精简表的 PID 和序列号，加上句柄的序列号复核，随后从句柄取创建时间 | 与 watch 相同。无法核实时不按裸 PID 合并 |
| timer10 / 5 | 相同精简表和身份复核，改用高分辨率等待计时器，请求 10 或 5 ms | 与 lite 相同，控制计时方式对漏采的影响 |
| etw | 实时会话，自动刷新周期设 1 s | 启动和结束独立解码，停止事件自带 PID、创建、退出、退出码 |
| etw100 | 同一提供程序，额外约每 100 ms 请求刷新 | 与 etw 相同 |
| mix | 同一 ETW 自动刷新会话，加 100 ms 全量快照 | 依赖停止事件，快照可发现观测前实例或补足错失的启动 |
| etwWide / etwWide100 | 128 KiB 缓冲，每轮独立会话 GUID，先启动实时消费线程再启用同一提供程序。自动刷新或约 100 ms 主动刷新 | 同 etw，另有不参与评分的自测事件 |
| mixWide | 同 etwWide，并加 100 ms 精简表与序列号复核 | 句柄和停止事件分别核对，相互矛盾则标未知 |
| kernel100 | 单独创建系统记录器，限进程类，64 KiB 缓冲，约 100 ms 主动刷新 | 仅保留启停通知，事件时间不足以确认创建身份或实际退出时间 |
| kernelMix10 / 25 / 100 | 同一系统事件源并行运行精简快照，计时器请求 10、25 或 100 ms | 以序列号与句柄核对实例，通知另列。同窗口移除通知后复查实例与缺口 |

etw、etw100 和 mix 申请分处理器缓冲，每个 32 KiB，全会话 64–80 个。与两种共享缓冲配置
（4–16 和 64–80 个）用相反顺序各试一次。每次诊断有 1 个先存和 3 个新目标，独立于主表。
第二批诊断另开 etwProbe，在 32 KiB 配置上注册一次临时提供程序，写入一条无载荷标记。
宽缓冲三档也各做同一自测，计数涵盖请求、写入结果和实际接收。标记有独立的随机 GUID，不计入进程启停。
宽缓冲同时改动了会话 GUID 与消费顺序，若有差异也不能仅归功于缓冲大小。

普通节拍使用 Sleep(8)。timer 两档使用本次观察器自己的
[高分辨率计时器](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-createwaitabletimerexw)，
按[相对等待时间](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-setwaitabletimer)
单次设置，既不忙等，也不调用 timeBeginPeriod。档名是请求值，实测采样间隔另列。频繁唤醒的耗电未测。
ETW 交付延迟取过滤、解码后的本机时间。快照发现时间取读到并处理目标的时间。
二者都在采集端打点，结束时统一导出。用户真正能在面板看到的时间尚未测量。

## 谁知道答案

1. [run.py](run.py) 通过新建目录中的 [target.c](target.c) 程序启动服务，与服务交换私有质询。
   每次独立启动都核对程序回送的 PID 和随机数，保留创建时拿到的原始进程句柄。按
   [win.py](../g1-01/win.py) 在同一句柄上读创建时间，等实际返回后复核创建时间、退出时间和退出码。
   计划休眠时长仅用于重放工作负载。目标间不共享句柄。
2. [observer.cpp](observer.cpp) 只获得本轮随机映像名的标记、路线和暂停、恢复、结束指令。
   不传 PID、创建、目标数量、种子、等待时长或预期退出码。它没有获取真值的协议。
   [bridge.py](bridge.py) 仅为增强组建立一次本地管道，绑定启动的辅助进程，限制为预定义测量。
   单次会话限时，最多 36 次，辅助进程主循环上限 15 分钟。控制端退出后关闭管道。
3. 观察器退出或该会话确认已关闭后，[query.py](query.py) 仅从公开流构造历史视图。
   真值和候选文件分开写。[score.py](score.py) 接受这两份导出，逐例给出差异。
   同一账号下的进程没有恶意代码隔离，替换候选需先审阅。
4. [audit.py](audit.py) 从批次索引重读所有轮次，验证启动与清理、轮次配对、映像哈希、
   顺序重启和实际并发，通过 CLI 重放查询和评分。它还从原始记录独立重算首末观测与退出，
   记录文件 SHA-256，避免只复读候选结论。[controls.py](controls.py) 对副本故意删改，禁止写回原件。

## 对照计划与时间语义

- 每轮同一种子、同一程序，约 12.1 秒。先有一个可应答的服务，再启动 32 个错峰目标、
  2 个长任务、6 个依次退出再启动的同名实例、4 个连续创建的目标和 3 个同时存活的同名实例。
  其中一次重启请求返回 7。目标只等待或应答，最多同时保留 10 个。本轮未退出则按原始句柄
  额外等至多 12 秒，留出 1.15 秒交付时间，越界即记失败。路线每轮轮换顺序，种子从 10200 开始。
- 每条路线另测一个暂停窗口。有的目标在暂停前已存在，有的在暂停内新建或消失，有的活到观察结束之后。
  暂停时释放保留的句柄、停用提供程序并刷新，恢复后重新观察。完全落在空档内的实例仅由控制器知晓。
  若只有最终丢失计数，整个所查区间均有不确定性，不能定位到某个实例。
- 扩展实测 `continuity` 在一个窗口内逐个创建自然退出的目标，碰到 PID 重用就结束。
  `transient` 等目标应答后立刻关闭其私有输入，测不主动休眠的短任务。
  `boundary` 从同一份 C 源码另编译 Windows 子系统目标，仍用原来的私有管道，不创建任何界面。
  控制器等待应答后立即或再约 6 ms 关闭输入，按种子打乱两组顺序，各 24 次，一次仅一个目标。
  按原始句柄实测时长分桶。这些补测的程序或计划不同，各自统计，不并入主表和故障回放。
- 查询采用半开区间，按**收到证据的时间**截取。`--pid` 可重复，默认全部。本窗口内用 PID 加
  完整创建 FILETIME 区分实例。区间内没有证据时不猜测它是否仍在运行。切片不借用后来的退出，
  已关闭会话的完整性标记会裁剪到查询区间。所有 `*_ft` 都是整数，单位 100 ns，不能用浮点数存储。
- `created_ft` 是系统创建时间。`first_ft`、`last_ft` 分别是正向快照或启动事件的最早和最晚接收时刻。
  `start_event` 单列真正的启动事件。`exit_ft`、`exit_seen_ft`、`exit_code` 分别表示真实退出、
  收到退出证据和退出状态。只有停止事件时可以确认实例和退出，首末观测依旧为空。退出冲突保留未知。
  `origin` 区分先存、窗口内和缺口。缺少创建时间时累加 `unlinked`。系统进程通知另存到
  `signals`，不会用裸 PID 串接两次运行。
- `kernel100` 及 `kernelMix` 各档的原始通知另做外部核对。测试映像需匹配，本轮真值中 PID 仅一次，且同类通知仅一条。
  核对启动事件时间在创建请求至首次应答之间，停止时间在应答至控制器验收退出之间，退出码也要吻合。
  到达不能早于事件和相应真值。不符合的保留计数。另计算事件时间戳减句柄时间的有符号偏移，
  与收到通知时的延迟分列，保留完全相等的条数。即使满足所有约束，实际观察器也拿不到控制器真值，
  因此只报告通知到达率。只有弱证据的唯一 PID 记为身份未知，存在多代时不分配给任何一代。

## 分母和成本

- 寿命为同一真值句柄的退出时间减创建时间，按 10、100、1,000、10,000 ms 左闭右开分桶。
  主表以观测就绪后创建的实例为分母，另列先存服务。启动捕获要求有可核实的快照或启动事件。
  仅知退出无法算作捕获启动。退出捕获要求退出时间和退出码都相符。未确认退出不填零时间。
  发现与退出延迟分别以创建和退出为起点，样本只含正确命中。P50 取中位数，P95 取排序第 ⌈0.95n⌉ 个。
- 另在含先存服务的主试验里比较末次观测与实际退出。分母只计有匹配身份和正向记录的实例。
  处理时间可能晚于真实退出，单次快照不能替代对当下存活状态的复核。
- 正确率 = 正确确认 / 所有明确确认。覆盖率 = 明确确认 / 有效真值。误关联率 = 错误确认 / 有效真值。
  对身份或时间证据有明确错误的确认均按错计。重复组剔出确认数，另外计多出的行。漏采指整个实例缺失。
  身份明确而退出未知不算整例未知。无真值、未匹配输出、候选、未知和不适用另记。空分母不出比率。
- `run.py` 成功退出仅表示完成试验。权限受阻返回 3，运行故障返回 1。`score.py` 只有所有有效目标
  的两端均正确、非空且没有多出记录时返回 0，不完整返回 1，输入错误返回 2。故意缺失的场景必须能失败。
- 使用 [GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)
  的用户态加内核态时间和 [WriteTransferCount](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-io_counters)。
  候选计时从进入测量到输出最后一条记录，末行按实长补写入计数，逐轮核对原始流字节数。
  控制器另外落一份原始流，管道、临时文件的进程写入都计入组成本。不能等同物理磁盘流量或长期存储。
  计量止于原始流存盘，不含离线查询和评分。目标计入完整生命周期，包括先存服务的准备。
- 控制器加活动目标约每 25 ms 取一次工作集，观察器以至少 50 ms 间距自测，分别取各轮中位和最大值。
  进程之间可能共享页，采样间隔可能漏过峰值。组 CPU 和写入含双方，组工作集与观察器工作集分列。
  增强测量复用一个进程，单轮为增量 CPU 与写入，工作集含先前保留的内存。CPU 占比按逻辑处理器总数归一。
  基线、候选和配对差值均分别取各轮中位数。各次均为独立执行，不能消除机器负载与授权时机的影响。

## 参照与限制

2026-12-29 UTC 查看下列源码和文档。括号里的提交号固定了查阅版本。本实验没有链接这些项目。

| 参照 | 对实验的影响与适用限制 |
| --- | --- |
| [System Informer · procprv.c](https://github.com/winsiderss/systeminformer/blob/b53101b2477d99fc5eb7876a5ff744b2326b5082/SystemInformer/procprv.c#L2727-L2744)（b53101b2） | 查 PID 后还会比较序列号或创建时间。本实验取同一观察窗口内的 PID 与完整创建 FILETIME。没有证明这个键能跨主机、重启或系统时间回拨保持唯一。 |
| [KrabsETW · trace.hpp](https://github.com/microsoft/krabsetw/blob/d71d74e12ae7df09f6353e664bade9328fe09031/krabs/krabs/trace.hpp#L47-L67)（d71d74e1） | 分开看处理数、丢事件与丢缓冲。整个会话的丢失数不能直接当作本轮目标的遗漏数，也无法定位丢了哪个 PID。 |
| [PerfView / TraceEvent · TraceEventSession](https://github.com/microsoft/perfview/blob/60db56b23ebf8995fcd202012c5ff070f1fb52ef/src/TraceEvent/TraceEventSession.cs#L26-L41)（60db56b2） | 实时消费与会话管理分开。只关闭 StartTrace 成功返回的自有句柄，停止后再查同名会话。异常结束时不能假设系统代为回收。 |
| [Perfetto SQL · 实例与时间](https://github.com/google/perfetto/blob/9de9f42ebeb788bb29a7b9bbd012a50d3c9f3064/docs/analysis/perfetto-sql-getting-started.md#L244-L269)（9de9f42e） | 借鉴 upid 和区分时钟域的做法。这里的绝对时间用 Windows FILETIME 的 100 ns 刻度，调度及总耗时另用单调时钟，不直接套用其纳秒时间轴。 |

Windows 接口以本机 x64 头文件和提供程序清单为准。快照取
[SystemProcessInformation](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntquerysysteminformation)，
这是可能变化的原生接口。精简组实测了 SystemBasicProcessInformation。当前编译头文件缺少定义，
对照了固定版本的 [phnt 系统信息类](https://github.com/winsiderss/systeminformer/blob/b53101b2477d99fc5eb7876a5ff744b2326b5082/phnt/include/ntexapi.h#L3168)
和 [进程序列号查询](https://github.com/winsiderss/systeminformer/blob/b53101b2477d99fc5eb7876a5ff744b2326b5082/phnt/include/ntpsapi.h#L360)。
仅验证本机 x64，未验证旧系统或其他 ABI。句柄组只申请查询受限信息和同步权限，
核对创建时间再保留句柄，等到[句柄有信号](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-waitforsingleobject)
才读[实际退出时间](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)。

事件组对 Microsoft-Windows-Kernel-Process 只启用进程关键字 0x10，实时接收 ID 1 和 2，
用 [TDH](https://learn.microsoft.com/en-us/windows/win32/api/tdh/nf-tdh-tdhgetproperty) 读取载荷内的映像和数值字段。
提供程序有系统范围，内存中可能收到无关事件。仅对随机映像名输出目标数据，不写 ETL、命令行、环境或其他进程标识。
会话权限取决于 [StartTraceW](https://learn.microsoft.com/en-us/windows/win32/api/evntrace/nf-evntrace-starttracew)
和提供程序授权。本票不修改 ACL、组成员或系统记录器。
[实时缓冲参数](https://learn.microsoft.com/en-us/windows/win32/etw/event-trace-properties)
可能由系统调整，进程工作集不含完整内核缓冲成本。

另一条路线按 [SystemTraceProvider 会话规则](https://learn.microsoft.com/en-us/windows/win32/etw/configuring-and-starting-a-systemtraceprovider-session)
新建一次性会话，只取 [Process 类型 1 / 2](https://learn.microsoft.com/en-us/windows/win32/etw/process-v2-typegroup1)
的映像名、目标 PID、时间戳和退出状态。通过 [ControlTraceW](https://learn.microsoft.com/en-us/windows/win32/api/evntrace/nf-evntrace-controltracew)
刷新、停用及复查。不会启动或接管 NT Kernel Logger。额外的普通令牌权限探针仅临时订阅
[Win32_ProcessStartTrace](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/krnlprov/win32-processstarttrace)
和 [Win32_ProcessStopTrace](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/krnlprov/win32-processstoptrace)，
没有持久订阅，也没有用 WMI 输出替代独立真值。
