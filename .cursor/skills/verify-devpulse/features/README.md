# DevPulse 验证场景索引

每张票单独执行。原型的托盘、采集和未来产品功能均不在这张表内。

| 场景 | 执行入口 | 验证对象 |
| --- | --- | --- |
| [G1-06 · 工作树体验包](preview.md) | `experiments/g1-06/verify.py` | 终端查询、刷新、反查、歧义、隐私与退出 |
| [G1-05 · 端点与实例](endpoints.md) | `experiments/g1-05/verify.py` | 绑定、共享、易主与历史 |
| [G1-01 · 双工作树端口核验](two-worktrees.md) | `verify.ps1` | 两个监听实例及其工作树 |
| [G1-02 · 运行实例与生命周期](lifecycle.md) | `verify-lifecycle.ps1` | 快照、ETW、混合方案、时间证据和空档 |
| [G1-04 · 项目与工作树归属](projects.md) | `verify-projects.ps1` | 稳定 Node、Python 实例的双向核对、冲突降级、可见性与配对开销 |

从仓库根目录按[对应场景](../SKILL.md)的 Launch 和 Doctor 建立条件。每次记录命令、退出码、run ID、实际请求、响应、候选原始输出与清理复查。入口未跑到时写明原因，不用另一条入口的成功代替。原始路径、端口、PID 和服务标识只保留在本机。

场景或公开接口变化后，可用 `/maintain-verification-skill` 核对入口与证据要求。本票没有启用任何自动维护。
