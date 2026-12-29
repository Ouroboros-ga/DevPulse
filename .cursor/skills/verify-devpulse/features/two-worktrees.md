# G1-01 · 从两个端口核对各自的工作树

验证者只给出两个测试端口，确认候选能否分清同一解释器下运行的两个服务，并判断结果能否复核。

## Sub-features

- `G1-01a` 在真实 Git 工作树中创建两份相同的服务，核对各自身份。
- `G1-01b` 只用端口查询，比较监听实例、解释器、工作目录和工作树。
- `G1-01c` 注入反例，复查拒绝原因、证据和资源释放。

## How to get to it (user POV)

从项目根目录用 PowerShell 运行 `.\.cursor\skills\verify-devpulse\verify.ps1`。第一次加 `-InstallCandidate`。只检查环境加 `-DoctorOnly`。单轮实验及离线评分也可以直接从 `experiments/g1-01` 运行。

## Driving it with verify.ps1

**Preconditions**

当前账号未提权，已按 [Launch](../SKILL.md#launch) 准备 Git、Python 和可写的本地实验目录。以下 `$py` 是同一解释器的绝对路径，默认安装时可用 `$py = Join-Path $HOME 'AppData\Local\Programs\Python\Python313\python.exe'`。

- **检查环境。** `& $verify -DoctorOnly` 创建和释放一组真实服务。查 `requests` 中两个 doctor 动作的状态、质询和标识。
- **完整驱动。** `& $verify` 输出两个正例、单独体检、反向身份检查和异常输出检查的 run ID。两个正例的 `ready`、`passed`、`clean` 都应为 true，且成本表的顺序相反。
- **单轮复查。** 在实验目录运行 `& $py -EBS run.py` 或 `& $py -EBS run.py --candidate-first`。比较 `score.json` 的两行差异。一个端口只允许一行，两个原始进程身份须不同。
- **拒绝错认。** `& $py -EBS run.py --wrong-id` 必须退出 1，即使服务响应 200。没有候选文件，见证服务仍能回答新请求。完整套件还使用临时违规适配器检查多余字段在落盘前被拒绝。
- **离线复算。** 在输出的正例目录执行 `& $py -IBS ..\..\score.py truth.json candidate.json`。有 `controls` 的那一轮另执行 `& $py -IBS ..\..\score.py controls\wrong\truth.json controls\wrong\candidate.json`。前者退出 0，后者退出 1 且显示工作树差异。其余目录为 missing、duplicate、reused、empty。

## Gotchas

- 子目录 app 是实际工作目录。工作树根目录高一级。不得用分支名或当前文件推断加载版本。
- 健康检查、身份错配和隐私反例均不纳入候选准确率。只在有有效真值的查询轮计算分母。
- 不可直接对任意端口执行示例候选。替换适配器限已审查的、单进程、一次性只读命令。它与控制器以同一普通用户运行，不具备对抗恶意程序的安全隔离。
- 失败时保留原有证据，再用全新轮次重试。缺少依赖或回环权限时不能用模拟输出补齐。
