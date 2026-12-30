# G1-04 · 从稳定实例反查项目和工作树

用 `-CrossDrive` 单独运行[跨盘 Worktree 目录回归](CROSS-DRIVE.md)。检查真实 Git 工作树和受限路径，不读取用户业务仓库。

新增[确认覆盖率复验](FOLLOWUP.md)与[独立复跑命令](../../.cursor/skills/verify-devpulse/features/projects.md#覆盖率复验)。使用 `-FollowUp -Rounds 12` 启动 25 场景配对验证。下文描述首轮 22 场景，原命令仍然可用。

[产品规格 #1](https://github.com/Ouroboros-ga/DevPulse/issues/1) · [本票 #5](https://github.com/Ouroboros-ga/DevPulse/issues/5) · [G1-01 结论](../g1-01/RESULTS.md)

## 先确定可观察的验收边界

沿用 #1 的黑盒约定和项目 Skill 的四个公开边界，按 #5 把查询键换成进程实例。只验证本轮普通权限 Windows 上稳定存活的 Node、Python 进程。

| 公开边界 | 能发现什么 | 不能证明什么 |
| --- | --- | --- |
| 启动记录、进程私有管道应答、Git 命令结果 | 串轮、错误入口、运行中换目录、分支变化和实际 Git 拓扑 | 候选也能取得这些事实 |
| 只接收实例身份及路线的 CLI JSON，包含工作树反向索引 | 目录、入口、项目、仓库、工作树和当时分支的误配或漏配，引用是否冒充确认 | 已加载代码、系统中未给定的实例、内部实现 |
| 真值与公开输出交给离线评分 CLI | 错配、重复、遗漏、候选、未知、无真值、不适用、分母和反查错误 | 非受控环境准确率 |
| Skill 命令、退出码、原始证据、清理后复查 | 基线差异、取证失败、资源残留、独立见证实例受影响 | 长期驻留开销或全机无影响 |

## 预设真值和比较规则

- 控制器先确定每个入口属于哪个构造好的应用单元。项目按**入口所属项目目录**计，仓库按 Git 公共目录计，工作树按入口所在检出根计。明确归属仅为本实验评分定义，不推断用户意图。另记 cwd 所在项目与工作树，不能互换。
- 真值来自启动计划、原生创建时间、进程应答、Git 建仓和独立查询。候选看不到这些记录。主树及至少两棵附加树同时运行同名双语言脚本。用不同目录同名脚本、跨树、跨仓、嵌套、无 Git、运行时换目录、受限访问及分支变化主动检验误配。
- 分开评估仅当前目录、仅命令行入口、合并证据。冲突或缺证时检查是否保留候选或未知。用实际入口版本标志检验观测时的分支不代表内存里的代码。
- 对每个场景、路线、字段分别计正确确认 / 全部确认、全部确认 / 有效真值、错误确认 / 有效真值。候选命中不算确认。真值不适用和无真值分列，零分母给原因。错误声称非 Git 项目属于某棵树也必须检出。
- 用同一组存活实例比较关闭候选与各条路线，轮换执行顺序。记录 CPU 时间、工作集、峰值、写入及耗时。仅临时、只读、按需查询，不做压力或驻留实验。

## 复现

从仓库根目录按 [G1-04 Skill](../../.cursor/skills/verify-devpulse/features/projects.md) 执行。实测结果见[结论](RESULTS.md)和[逐场景统计](METRICS.md)。Windows x64 普通用户、标准 CPython x64 3.12+、Git for Windows、Node.js x64 和允许目录联接的本地实验目录。首次安装需 pip 和 PyPI。执行环境若额外限制联接或子进程权限，应保留失败记录，回到未提升的普通 Windows 登录会话执行。不得绕过 UAC、改机器策略、借用真实服务或改用户仓库。

~~~powershell
$verify = '.\.cursor\skills\verify-devpulse\verify-projects.ps1'
& $verify -DoctorOnly
& $verify -InstallCandidate
& $verify
& $verify -Rounds 12
& $verify -Replay '<上条输出的 series ID>'
~~~

仅需本目录源码、上述 Skill 入口与 `experiments/g1-01/{win.py,run.py,requirements.txt}`，保留相对位置。复用 G1-01 的原生句柄计量、单次查询与锁定依赖。体检、控制器及评分只用标准库。候选中的目录路线和组合路线实测 psutil 7.2.2，按已锁定的轮子哈希安装到 G1-01 的本地依赖缓存。仅入口路线不加载它。本实验未启动 G1-01 的候选、服务或旧产品。

- 只体检时，控制器完整建仓、启动、质询、改变测试条件并释放资源。不会用候选输出判定就绪。体检通过时 `accepted=null`。
- 完整套件先做离线评分测试，再用真实 Windows 进程完成一轮多路线评估。反例包括运行前校验失败、首次和中途拒收不合规输出、对真实结果的八种离线注错、四种证据篡改。预期拒绝的测试轮也必须核实清理。
- 指定轮数时，再按固定长度顺序实测，每轮均用新仓库和新进程。用轮次偏移平衡四种条件，每组四轮内各条件在每个位置各出现一次，各种相邻有序对也各出现一次。若其中一轮失败则整组不能通过，重试另开一组。

## 一轮里面发生什么

1. `fixtures.py` 禁用用户和系统 Git 配置，在专属临时目录建立测试仓库、两个 linked worktree、另一份独立仓库和只从它本地复制的真实子模块。临时提交只用于制造可检出的历史。控制器用 Git 的 `worktree list --porcelain -z` 核实三棵树，用 `rev-parse` 记录根目录、公共目录、私有目录、提交与分支。临时根是 Git 搜寻上界，非 Git 样本不会被外围 DevPulse 仓库吞掉。
2. `experiment.py` 按预先指定的目录和入口创建八批目标，每批 3 个 Node 和 3 个 Python。首批为三棵树各一对，其余每批三种场景各一对。另有独立见证进程。每个目标稳定运行至本批所有查询结束，不开端口。启动者持有原始 Windows 进程句柄。实例键为 PID 和创建 FILETIME 的精确整数对。
3. `server.js` 和 `server.py` 从私有 stdin 接收随机质询，用 stdout 自报随机身份、PID、解释器、运行时 cwd、实际解析的入口和加载时的随机版本标志。控制器核对启动动作和每次应答。换目录、改指联接及改 HEAD 都在进程存活期间发生。切分支样本还修改脚本标志并产生新提交，Git 查询夹住候选观测，原进程继续应答旧标志。
4. 受限样本只向本轮拥有的进程对象添加拒绝读取的 ACE，保留原启动句柄。另用同一临时仓库中独占打开的 HEAD 检验共享冲突。验证拒绝前后实际返回码，无需改文件 ACL。每次观测以空工作目录、关闭 stdin、只显式传入 SystemRoot 的环境启动。目标真值与响应在控制器内存中，候选退出后才写盘。
5. 三条路线只接收 `<mode> <pid>@<created_ft> ...`，不接收场景、预期路径、版本、Git 清单、答案或回调地址。Python 使用 `-IBS`。每条路线只观察给定实例，向上查找项目标记和 Git 元数据，到本轮隔离根停止。未递归扫盘，也不需要项目清单。受控代码间保持逻辑隔离，同权限进程间没有对抗恶意程序的安全隔离。
6. 每批逐个关闭持有的 stdin，等待 EOF 自行退出，核实原句柄的创建时间和退出时间。复查见证实例，最后让它自行退出。检查临时根路径及文件身份再回收。未按 PID、名称或端口终止进程。超时、身份错误、清理未核实或候选拒收均保留本轮证据。质询超时为 5 秒，候选等待上限为 10 秒，测试进程正常退出等待上限为 8 秒。不要在无法隔离时继续。

## 公开输入输出和离线复核

从 `experiments/g1-04` 运行，按明确的 ID 选取证据。不要从历史中挑最新成功一轮。以下 `$py` 可替换为实际解释器路径。

~~~powershell
$py = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
& $py -EBS experiment.py --offset 0
$d = Join-Path evidence '<上条输出的 run ID>'
& $py -EBS audit.py $d
& $py -IBS score.py "$d\truth.json" "$d\joint.json"
& $py -EBS report.py $d
~~~

- `experiment.py` 可用 `--candidate <文件>` 替换已审查的单进程只读适配器（.py 或 .exe）。禁止对非本轮 PID 做查询。每批向 stdout 写一份 JSON，对象包含 mode、rows、reverse。每行含 pid、created_ft、runtime、observed_ns、fields 和 contexts。PID、创建时间与时间戳按整数保存，客户端须避免浮点舍入。fields 中每项含 status、values 和 reason。confirmed 取一个值，candidate 取一个或多个不重复值，unknown 和 not_applicable 不带值。contexts 区分 cwd 与入口两条证据，记录项目标记、根、公共及私有 Git 目录、分支与时间。reverse 按 worktree 保留实例键和判断状态，只在本批内反查。替换适配器应保持同一实验协议与输出白名单，不能读取控制器内存、其他进程、历史文件或评分答案。
- `audit.py` 验证就绪、权限、同一组目标、时间窗、退出、Git 观测、原始输出与逐字段重算，并检查组合路线的确认及降级。0 表示这组实验符合本票验收，1 表示不符合，2 表示证据不可用。关闭候选及两个单线索对照允许暴露局限。
- `score.py` 只接受独立真值和一路公开 JSON。0 表示适用字段全部明确且正确，1 表示有错误或缺口，2 表示输入不可用。本次三条真实路线均返回 1，包括必须保留未知的已加载版本。不能以审计成功替代能力判定。按实例键配对，缺失与重复单列。分支名即使相同，错误工作树也不能得分。
- `report.py` 可同时给出多个独立目录，拒绝重复实例、版本混杂及无法复算的轮次。批量命令另封存源码与原始文件哈希。哈希用于发现文件变化，不能抵抗同时重写索引和原件的行为。
- 每轮本地保留 `run.json`、`truth.json`、`raw/` 下各次获准保存的原始字节、`cwd.json`、`argv.json`、`joint.json`、三份 `*-score.json`、`audit.json`。套件正例另有 `controls/`。日志的 `*_ns` 为 Unix 纳秒，`*_ft` 为 Windows FILETIME。所有路径、PID、命令和标识仅留在已忽略的 `evidence/` 中。模拟凭证在记录启动参数前替换，导出按受控字段和值检查，stderr 不持久化。不要分享原件。

## 技术路线与来源

**Windows 字段的权限差异。** [osquery 的 processes.cpp](https://github.com/osquery/osquery/blob/daf3dbe7fe86519e144f07bed55bf197e546c68a/osquery/tables/system/windows/processes.cpp#L650-L720) 先请求完全访问，失败后尝试有限查询。它把映像路径、工作目录和命令行分别采集。受保护、安全或虚拟进程会跳过目录查询。[目录读取](https://github.com/osquery/osquery/blob/daf3dbe7fe86519e144f07bed55bf197e546c68a/osquery/tables/system/windows/processes.cpp#L286-L318)经 PEB 与进程参数定位缓冲区，[命令行与 cwd 代码](https://github.com/osquery/osquery/blob/daf3dbe7fe86519e144f07bed55bf197e546c68a/osquery/tables/system/windows/processes.cpp#L355-L456)还显示命令行可先用信息类 60，cwd 的长度需限制，root 在这里取 cwd 的值，不能直接充当仓库根。此处只做源码研究，未运行 osquery。

[Windows 进程访问权限](https://learn.microsoft.com/en-us/windows/win32/procthread/process-security-and-access-rights)区分有限查询与读取进程内存。标准 [Win32_Process 属性列表](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-process#syntax)包含命令行和映像路径，没有直接的当前工作目录字段。仅从解释器路径无法区分同一解释器的工作树。WMI 未作为计时路线。现场权限取自控制器自身的 [TokenElevation 与 TokenIntegrityLevel](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ne-winnt-token_information_class)。未启用调试特权。

| 路线 | Windows 输入 | 怎样归属 | 主要风险 |
| --- | --- | --- | --- |
| cwd · 仅目录 | 核实实例后只读取 psutil 的 cwd | 按最近的对应运行时项目标记和该目录的 Git 上下文直接归属 | 工作目录可能只代表启动位置，或已被进程修改 |
| argv · 仅入口 | 有限查询句柄及信息类 60，不读 cwd | 按已识别的第一个绝对脚本参数，按查询时的路径解析结果找最近项目与 Git 上下文 | 相对入口和模块模式会缺失，目录联接可能已经改指 |
| joint · 组合 | 分别取得 cwd 与入口，保留每一路上下文 | 对项目、仓库、工作树、分支逐项核对。两路线一致可确认，仓库根启动且入口指向同树唯一应用也可确认项目。冲突、标记嵌套、相对、重定向和单侧缺失保留候选或未知 | 更少的确认和更多需要人工核实的引用 |

三条路线都先以有限查询句柄核实创建时间、存活状态和解释器，查询后再核实原句柄。实验不用完全访问或提权。[psutil 7.2.2 的 Windows 实现](https://github.com/giampaolo/psutil/blob/release-7.2.2/psutil/arch/windows/proc_info.c#L150-L162)为 cwd 申请查询及 VM_READ，[同位数读取路径](https://github.com/giampaolo/psutil/blob/release-7.2.2/psutil/arch/windows/proc_info.c#L345-L397)依赖进程参数。命令行候选通过动态链接读取有界缓冲区，再用 Windows 参数拆分，只支持本票的直接脚本形式以及少数 Python 选项。不解析任意启动器、模块搜索路径或求值代码。微软明确提示 [NtQueryInformationProcess 及返回结构可能变化](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntqueryinformationprocess#remarks)，本实验的信息类和 x64 布局不能作为跨版本承诺。

**项目与 Git 证据。** Node 向上查 package.json，Python 查 pyproject.toml，只看标记所在目录。可能项目不等同于配置文件名、包名或业务所有者。遇到最近的 .git 就停止，坏文件不能穿透到外层仓库。普通根核对目录和对象、引用存储。对 linked worktree 核对 gitfile、私有目录、commondir 及反向 gitdir，使用公共目录归仓、检出根区分工作树。读取独立 HEAD 并标时间，分离 HEAD 使用对象 ID。Git 的[仓库布局](https://git-scm.com/docs/gitrepository-layout)和[工作树细节](https://git-scm.com/docs/git-worktree#_details)说明了 gitfile 的多种含义及共享与独立元数据。候选未执行仓库中的程序或 Git 命令。这组有限检查无法覆盖所有 Git 布局、伪造的元数据或变化中的目录。

**测量。** 每批关闭候选与三种路线都做六次独立管道质询。启用时额外启动一次查六个目标的 CLI，含 Python 启动、库加载、文件查找、JSON 输出和退出。基线与整组读数覆盖控制器和六个目标，启用时再加候选。见证者、建仓、改变条件、落盘和评分在窗口外。CPU 为 [GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes) 的用户态与内核态时间之和。写入用 [IO_COUNTERS](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-io_counters) 的 WriteTransferCount。进程峰值用 [PROCESS_MEMORY_COUNTERS](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters) 的 PeakWorkingSetSize。整组工作集在窗口起点、等待 CLI 时约每 5 ms 和每次质询后采样，报告样本中位数及最大值。合计未去重共享页，非时间加权，可能漏掉采样间峰值。P95 用升序后第 ⌈0.95 × 样本数⌉ 项。
