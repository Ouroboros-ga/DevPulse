# G1-06 · 工作树核对

## Sub-features

端口和本机 URL 查询、同会话刷新、按目录与入口反查、冲突和未知、只读退出。

## How to get to it (user POV)

按[重建与使用步骤](../../../../experiments/g1-06/README.md)准备独立目录。普通用户双击 DevPulse.cmd，输入本地端口，W 1 反查，R 刷新，Q 退出。不要对真实工作流执行干扰性验证。

## Driving it with PowerShell

从仓库根目录运行，需要 Git、Node、Windows x64 CPython 3.13 与已构建的 preview01。Doctor 用独立仓库、两个真实工作树、绑定及随机响应验证场景。非零退出即停止。

```powershell
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$dir = '.\experiments\g1-06\.local\preview01'
& $py -IBS experiments/g1-06/verify.py $dir --doctor
& $py -IBS experiments/g1-06/verify.py $dir
```

用输出的 run 定位 experiments/g1-06/evidence 下的对应目录。Doctor 应 ready、clean 为真且不报告候选通过。正式验证检查 run.json 的 passed、clean、scratch_removed、包哈希、实际激励、响应、退出和 costs。复算各场景 truth、expected 和 candidate，核对 terminal.json、refresh.json 的输入结果与 launcher.json 的真实启动。使用已知端口集合限制隔离反查。退出后复查工作树和包内容未变，完整证据仍在。

## Gotchas

模拟凭证不得出现在输出。重复使用目标端口失败时保留证据、停止该轮。私有管道 EOF 退出，按原始实例和精确端点复查。禁止终止用户进程或修改系统权限。跨树冲突必须保留两个引用，不能由分支推断版本。隔离结果不能代替用户试用。
