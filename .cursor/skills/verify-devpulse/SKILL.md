---
name: verify-devpulse
description: 在 Windows 上独立验证 DevPulse 的双工作树、进程生命周期、项目归属、端点易主和 G1-06 工作树查询体验包。核对 CLI、权限、失败样本与清理证据。
---

# DevPulse 独立验证

工作树体验包按 [G1-06](features/preview.md) 运行。端口与实例核对按 [G1-05](features/endpoints.md) 运行。

先读 [场景索引](features/README.md)，只运行当前票的入口。所有 PowerShell 命令从仓库根目录发起。无需启动 radar、托盘或历史采集。

- [G1-04 · 项目与工作树归属](features/projects.md) 用 `verify-projects.ps1`。只查询自建实例，不需端口、UAC 或生命周期采集。分开核对工作目录、入口、项目、仓库、工作树、分支及版本未知的证据。
- [G1-02 · 运行实例与生命周期](features/lifecycle.md) 用 `verify-lifecycle.ps1`。普通权限启动，只有明确选择 `-Enhanced` 才请求 UAC 运行限时的只读 ETW 候选。控制器不得提权。按场景页复算，实验能执行与捕获完整性分别判断。
- [G1-01 · 双工作树](features/two-worktrees.md) 用原有 `verify.ps1`。以下 Launch 至 Helpers 仅适用于 [#2](https://github.com/Ouroboros-ga/DevPulse/issues/2)。

## Launch

需要 Windows x64 普通用户、Git for Windows、标准 x64 CPython 3.12+ 和 pip，允许访问 127.0.0.1。已实测 CPython 3.13。首次使用 `-InstallCandidate` 时，仅下载 [指定的 Windows 轮子](https://pypi.org/project/psutil/7.2.2/) 到实验目录，按 `requirements.txt` 校验 SHA-256。评分和 Doctor 只用标准库。

```powershell
$verify = '.\.cursor\skills\verify-devpulse\verify.ps1'
$lab = '.\experiments\g1-01'
& $verify -DoctorOnly
```

脚本优先找当前用户的 Python313 安装，其次找 PATH 中的 python.exe。其他路径可用 `-Python` 指定解释器绝对路径。不得以管理员权限执行。每次命令自建空目录，独占随机端口，自动取证并收尾。无需种子数据、登录或手动启动进程。

## Doctor

上面的 `-DoctorOnly` 可独立重跑。每轮驱动也会对**本轮**新服务重新检查。Git 必须查到两棵共享 common dir 的不同工作树。服务自报的 PID、解释器、实际目录与启动记录一致，两个回环端口在监听。只读 GET 必须返回 200、对应的随机标识和本次随机质询，原进程句柄仍有效。

只跑 Doctor 预期退出 0，`ready=true`、`passed=null`、`clean=true`。这仅证明环境可用。出现拒绝、标识不符或不能隔离时，停止该轮，先查 `run.json`。不要借用用户正在运行的服务、改防火墙、提权或跳过检查。

## Drive

```powershell
& $verify -InstallCandidate
# 依赖已经就绪后，可断网复跑
& $verify
```

脚本先跑离线评分测试，再运行 [双工作树场景](features/two-worktrees.md)。实测包含只读检查、两种失败路径、先测基线和先查候选两种顺序。候选只收到两个端口。实测正例必须来自真实 CLI，负例在隔离目录或清理后的副本上执行。套件退出 0 且两组测试均为 OK，才可报告这组检查通过。负例自身必须失败。

## Evidence

每行 JSON 的 `run` 对应 `experiments/g1-01/evidence/<run>/`。按输出记录本次 ID，不能挑最新的成功目录。读取 `run.json` 中的动作、请求响应、成本和退出状态。对照 `truth.json`、原样的 `candidate.json`、`score.json` 与 `controls/`。独立复算方法见[实验说明](../../../experiments/g1-01/README.md)。保留本地原件，仅共享脱敏汇总。无真值、漏采、重复或清理未核实的轮次不可作为能力通过的证据。

## Cleanup

控制器只关闭自己持有的私有输入管道。先复查见证服务，再让它自行退出。检查 `clean=true`、`listeners_after=[]`、启动和退出身份一一匹配、临时目录消失且证据可重新读取。失败也检查这些条件。端口若被接管，只记录复查失败，不操作新监听者。中断时先查证据和本次启动身份，禁止按进程名、端口或裸 PID 清理。不要清空 `evidence/`。

## Helpers

`verify.ps1` 是本 Skill 的执行入口。它调用 `tests.py`、`live_tests.py` 和 `run.py`。评分器可单独离线使用，示例见场景页。不同轮次不复用工作目录或服务。依赖只安装一次，勿并行安装。
