# G2-01 · Windows 全机资源观察器

[#14](https://github.com/Ouroboros-ga/DevPulse/issues/14) · [验收和局限](RESULTS.md) · [预先约定](PROTOCOL.md) · [复验](../../.cursor/skills/verify-devpulse/features/g2-01.md) · [合成样例](example.json)

从独立工作树根目录直接运行。普通权限、单处理器组、x64 Python 3.12+，只用标准库。默认 3 帧，到期自行关闭句柄。按 Ctrl+C 可提前结束。没有 GUI、守护进程、落盘、历史查询、项目识别或网络依赖。

~~~powershell
$py = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
& $py -ISB experiments/g2-01/observe.py --ms 1000 --count 3
~~~

## 给可选消费端

每行一帧，按 version=g2.1 和 columns/gone_columns 解码数组。example.json 仅用虚构值展示一次正常窗口、同帧新实例及失联。QPC 纳秒只在同机本次流内比较。wall_ft、created_ft、exit_ft 为自 1601 UTC 起的 100 ns 十进制字符串，保留全部位，勿用 JS Number 转换。时间刻度不同于测量精度。

- 启动新流时清空旧窗口。只按本次主机范围内 (pid, created_ft) 核对实例。first_ns 是本段首次看见，gone 的 last_ns 是末次看见。退出以匹配句柄的信号与时间为准，lost 仅表示表中不再可见。帧结束时可能已经退出，展示不能用作操作授权。
- start_ns 至 end_ns 是取数窗，at_ns 为中点。ready_ns 是完成装配、尚未序列化的时刻。wall_ft 接近取数结束，age_ms 是它与创建时刻之差，负值置空。uptime_ms 为系统启动以来计数。跨墙钟调整的年龄没有额外校准。
- 首帧即可显示可见的瞬时与累计量。仅 state=ok 使用 from_ns 到 at_ns 的差分。first、paused、gap、rollback、inconsistent、unavailable、discovery 和 no_key 不填零。PID 0 等缺原始键的行不作实例。exit_watch=denied/unavailable/conflict 只限制退出核对，已可见的表计数仍可用。首样缺的是差分，实际零保持数值零。
- 建议由可选适配器后台消费。版本不识别、流断开、序号跳跃、query_failed 或超过 1.5 个周期未到，立即标为未知或过期，清除差分基线。暂停时显式标记。恢复先呈现新快照，等两帧相邻且同键、窗口相合再展示速率。若只有消费端丢帧，同样跳过恢复首窗。没有数据源时保留原有界面能力。#15 无需等待、导入或绑定本实验。
- 每行序列化的是所有可见行，面板绘制可独立节流。不建议直接长期保存完整流。阻塞 stdout 会推迟采样，持续阻塞需由消费端判断超时。--pause-after 2 在第二帧后额外停 2 秒，用于可重复演练。--discover 保持相同进程表入口、实例与退出核对，仅跳过性能字段和整机读取。

## 计量与可见性

进程表来自 [NtQuerySystemInformation](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntquerysysteminformation) 的 [系统进程记录](https://ntdoc.m417z.com/system_process_information)，按 x64 布局读取必要的数字，未解析映像名或命令行。原始缓冲区不进入输出。新实例尝试取只读查询和等待句柄，用创建时间复核。结构布局属内部接口，有版本风险。大小、步长、重复键和查询失败防护不能替代新系统上的重新验证。仅在本次 Windows 环境验过。

- 进程 cpu_100ns 为内核加用户累计时间。cpu_pct = Δcpu_100ns × 100 ns × 100 / (实际窗 ns × 活动逻辑核数)。整机 [GetSystemTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getsystemtimes) 的内核时间含空闲，total=内核+用户，busy=total−空闲，cpu_pct=100×Δbusy/Δtotal。整机满载为 100%，单线程跑满在 32 核分母下约 3.125%。不代表频率加权性能。异常计数回退废弃该窗口。
- ws_B 为含共享驻留页的工作集，private_B 为进程私有提交，申请未触页也可能增加。两者不能相加，工作集之和可能重复计算共享页，不能当作可释放内存。整机取 [GetPerformanceInfo](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-performance_information) 的物理总量、可用量、提交与上限，按页大小换算为字节。整机提交并非各进程私有量之和。
- read_B/write_B 为进程生存期或[系统计数](https://ntdoc.m417z.com/system_performance_information)累计传输字节。相邻差为 *_delta_B，除以实际窗秒数得 *_Bps。包括缓存与非磁盘设备等影响，进程和系统来源不保证相加一致。未测物理设备吞吐、文件归属或网络去向。报告 1 MiB=1,048,576 B。
- 主机级表项可能受权限或 OS 特殊对象影响。只读表可见与逐进程可打开是两件事。没有每个非受控对象的独立计数真值。未收集路径、环境、命令行、标题、项目或用户名。样例可分享，本机实际输出含 PID 与时间，应仅留本地。
