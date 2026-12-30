# G1-05 · 端点核对

## Sub-features

多端点按实例去重，TCP 监听、UDP 绑定、共享 socket、停止与复用、观察历史和缺口。

## How to get to it (user POV)

Windows x64 普通用户，按 [说明](../../../../experiments/g1-05/README.md) 查询指定端口。只读、无安装、输出后退出。

## Driving it with PowerShell

从项目根目录执行，任何一步非零即停止。Doctor 仅用自己的回环服务核验随机响应。正式验证每次另建空目录，驱动真实 CLI。读 run.json 的 ready、passed、clean、scratch_removed 和 costs，逐个比对场景 JSON 的 truth 与 candidate，检查独立证据留存。

```powershell
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $py -IBS experiments/g1-05/verify.py --doctor
& $py -IBS experiments/g1-05/tests.py
& $py -IBS experiments/g1-05/verify.py
```

用打印的 run 标识定位 experiments/g1-05/evidence 下对应文件夹。要回查历史，将该轮 before.json 的 truth 中端口和 timeline.jsonl 路径作为 endpoints.py 的端口与 --history 参数，同时指定 --kind tcp4 --address 127.0.0.1。应看到原实例、未观察到、中间实例、下一实例。

## Gotchas

端口冲突、系统拒绝绑定、身份或质询失败时保留失败轮，不改系统。私有管道 EOF 退出，逐原始句柄及独占重绑复核。共享监听的实际应答者与登记者不同。禁止按端口或名称清理，禁止提交原始证据。
