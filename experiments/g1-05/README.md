# G1-05 · 从本地端点核对 Windows 实例

[验收票 #6](https://github.com/Ouroboros-ga/DevPulse/issues/6) · [复测结果](RESULTS.md) · [验证入口](../../.cursor/skills/verify-devpulse/features/endpoints.md)

在普通用户 Windows x64 使用 CPython 3.13 标准库。候选 endpoints.py 独立运行。验证器另用 G1-01/win.py 读取自己持有的进程句柄。项目根目录 PowerShell 示例如下。

```powershell
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
& $py -IBS experiments/g1-05/endpoints.py 8106
& $py -IBS experiments/g1-05/endpoints.py 8106 --kind tcp4 --address 127.0.0.1
```

参考 [osquery 69a4b049 的 Windows 端点实现](https://github.com/osquery/osquery/blob/69a4b04928a2ca75cb0d1aaa6df7feb264ce28e0/osquery/tables/networking/windows/process_open_sockets.cpp)。核对了四类 OWNER_PID 结构、网络序端口及 OwningPid。这里仅请求 TCP 监听和 UDP 本地绑定，不收远端或载荷。地址按绑定值精确匹配，不将通配符推成一次访问的目标。端口模式列出全部匹配地址，不能据此挑一个唯一进程。

第一次取表后持有限查询与同步句柄，取原始创建 FILETIME，再查表和复核存活。按 PID 与创建时间去重。端点变化标 changed，复数归属标 ambiguous，无法读表或验证实例标 unavailable 或 unknown。成功也仅代表两次采样吻合。两次之间的 ABA 切换、完全错过的短监听、代理背后的进程、真实请求接收者均未解决。无需为本轮按需查询引入系统事件源。

验证场景由 service.py 在私有管道下自报绑定和释放，提供随机标识和回环质询。控制器保留真实启动句柄、实际退出结果，独立构造多地址、同名并发、共享 socket 和交接。进程自行关闭，最后逐端点独占重绑复查。评分仅比较公开输出和控制器记录。每次执行生成独立的忽略目录，失败时保留已有证据。禁止在日常开发环境主动终止进程或接管已有监听。
