# G1-04 · 从同名实例核对项目和工作树

只执行 [#5](https://github.com/Ouroboros-ga/DevPulse/issues/5)。从仓库根目录使用本页命令。完整口径见[实验说明](../../../../experiments/g1-04/README.md)。

## Launch

Windows x64 普通用户，标准 x64 CPython 3.12+，Node.js x64，Git for Windows。使用可创建临时目录联接的本地文件系统。须能在自建进程上收紧读权限。无需端口、用户仓库、管理员令牌或原型。默认尝试用户目录下的 Python313，可传 `-Python` 指定解释器绝对路径。

```powershell
$verify = '.\.cursor\skills\verify-devpulse\verify-projects.ps1'
& $verify -DoctorOnly
```

## Doctor

这一步建立空的临时仓库、主树、两棵附加树、独立同名分支仓库及本地子模块。每批六个目标，另有独立见证进程。检查进程挑战应答、Git 独立记录、运行中换目录、换分支、联接改指、受限访问与 HEAD 共享冲突。退出 0 且 `ready=true`、`accepted=null`、`clean=true` 才证明条件就绪。失败时保留该轮证据，检查受限执行环境和路径，勿提权或用模拟输出替代。

## Drive

```powershell
& $verify -InstallCandidate
& $verify
& $verify -Rounds 12
```

- 首次没有缓存时，第一条按 G1-01 的锁定哈希下载 psutil 7.2.2 到共享实验依赖目录。已有依赖可直接用第二条。两条只跑本票离线测试和真实验证，不执行端口或生命周期票。
- 真实套件在一轮有效输出上检查 22 种场景，另跑体检、故意错认身份、首次违规导出与中途违规导出。三个反例应退出 1 且 `clean=true`，外层套件应为 OK。候选只得到路线与本批 PID 和创建时间。不得提供真值目录或服务应答。
- 第三条另做连续配对测量，轮数取 4 的正倍数以平衡顺序。核实每一轮通过验收，并以末行 `verified=true` 和所有测试通过为准。若一轮失败，查原件，不从中挑好轮拼表。

### 跨盘目录回归

```powershell
& $verify -CrossDrive
```

此入口单独运行目录检查，使用 Windows x64 普通用户、Python 3.12+ 和 Git。要求实验目录在 D 盘、C 盘有可写的临时位置。若系统临时位置实际位于其他盘，使用本机 C 盘 LocalAppData 下新建的随机临时根。还需要能够在自建目录创建联接。无需安装 psutil 或启动服务。

核对三条输出均为 `accepted=true`、`clean=true`，套件为 OK。按本轮 volumes 标识打开本地 evidence 中的 run.json、query 文件和 index.json。核对 D 盘 22 个目录两种方式都命中，C 盘 14 个目录从未命中到全部命中，另两组共 7 个负例均拒绝。详见[回归结论](../../../../experiments/g1-04/CROSS-DRIVE.md)。目录回归不使用进程批次的 Replay 参数。

## Evidence

### 覆盖率复验

首次使用仍按上文准备依赖。下列命令独立重建原 22 个场景，再增加联接换为旧真目录、跨树嵌套和无关文件写入三种挑战。仅用于 G1-04。

```powershell
& $verify -FollowUp -Rounds 12
# 用本轮输出的 series 标识替换占位符
$series = '<series-id>'
& $verify -Replay $series
$python = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'
& $python -IBS experiments/g1-04/checks/test_contrast.py $series
& $python -IBS experiments/g1-04/checks/contrast.py $series
```

要求每轮 54 个实例、27 次查询、9 个关闭候选窗口，全部通过审计和清理，重放与独立计数相符。原场景与新增场景必须分列。旧组合在新增目录替换上应出现两次错误入口确认，增强结果须拦截两次，原有严格冲突候选不得被覆盖。入口所属项目只读 links 字段，进程归属读 strict 或 links 中保留的 association。拒绝有限查询时全部未知。离线放宽策略只作反例。见[复验报告](../../../../experiments/g1-04/FOLLOWUP.md)。

### 原始记录

在 `experiments/g1-04/evidence/` 下按命令实际输出的 run 或 series ID 找原件。对照 `run.json`、`truth.json`、`raw/`、三份路线合并结果及评分、`audit.json` 和正例附带的 `controls/`。批次另有源码、哈希索引、汇总和脱敏表。仅可公开复查过的汇总。

```powershell
& $verify -Replay '<本轮 series ID>'
```

复算应退出 0 并返回同样的对象、查询与文件数量。单轮用 `audit.py`，逐字段用 `score.py`。严格评分中任何未知都不算完整确认，真实候选的严格评分退出 1，已加载版本必须未知。切勿把实验验收当作所有字段都能识别。

## Cleanup

各批只关闭控制器持有的本轮 stdin，依原句柄核实退出。逐一检查创建与退出身份、查询退出、见证应答和临时目录消失。收紧的权限只属于本轮子进程，独占的测试 HEAD 句柄应已释放。若超时、身份不符、导出未获准或清理未核实，停止该轮并检查原始记录。禁止按名称、端口或裸 PID 清理，禁止手工递归删除联接目标。保留所有证据。
