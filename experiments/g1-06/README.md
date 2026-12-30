# DevPulse · 工作树核对体验版

[G1-06](https://github.com/Ouroboros-ga/DevPulse/issues/7) · [隔离验证报告](RESULTS.md) · [验证 Skill](../../.cursor/skills/verify-devpulse/features/preview.md)

在 Windows x64 解压本地体验包，双击 **DevPulse.cmd**。端口或本机 URL → 系统登记的监听实例、已运行时长、当前目录、项目线索、工作树与当前分支。输入 **W 1** 反查第一棵树，或粘贴本地工作树绝对路径。**R** 重新取样，**Q** 退出。无后台任务，不安装服务，无需改变原来的服务启动方式。

支持 localhost、127.0.0.1 和 [::1] 的 HTTP(S) 地址，只取端口，不访问网址、解析 DNS 或读取浏览器。按端口列出多个地址、通配监听及不确定结果，用户自行核对。反查读取本机 TCP 监听者的目录线索，暂不覆盖容器内、远程或被代理隐藏的服务。只在本地进程内处理，退出丢弃，不创建历史库。反查可能因权限缺失而漏项。

**如何读结果**　当前目录是查询时刻的观察。入口目录仅依据可读取的直接 Python 或 Node 绝对脚本参数，可能因路径变动而失效。相对路径、模块和未知参数不拼到当前目录。目录与入口分开显示和反查，冲突保留双方，即使相同也不能证明已加载代码。项目候选来自祖先目录的清单，工作树核实常规主树和附加树的 Git 元数据与指针回链。只读取固定本地盘，遇到不支持的重解析点、子模块或权限限制时可能缺失。拒绝提升权限。过滤部分常见凭证，不回显命令行或 URL 查询串。路径、项目及分支仍可能含私人信息。

## 重建本地体验包

普通用户 CPython 3.13 x64 标准安装，使用与 G1-01 相同的锁定依赖。空目录首次安装依赖需要联网。请在仓库根目录运行，已有可信缓存可省略安装。自建包仅供当前本机体验，不作为可对外发布的正式发行物。

```powershell
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
$deps = 'experiments/g1-01/.local/deps'
& $py -IB -m pip --isolated install --only-binary=:all: --no-deps --no-compile --require-hashes --target $deps -r experiments/g1-01/requirements.txt
& $py -IBS experiments/g1-06/build.py --deps $deps --name preview01
$dir = '.\experiments\g1-06\.local\preview01'
& "$dir\DevPulse.cmd"
& "$dir\runtime\python.exe" -IBS "$dir\runtime\pulse.py" --json 8106
```

构建目标必须全新。仅使用本机 CPython 组件与 psutil 7.2.2，验证 psutil RECORD，附本机许可证。打包 G1-05 端点观察与 G1-04 的只读元数据辅助函数。终端版不依赖仓库、系统 PATH、Git 命令或旧采集器。运行文件和证据不提交。

## 真实使用待验证

在正常工作流中任选一次容易混淆的任务。记录原有方法的步骤与耗时，再用工具查同类问题。用已知的服务响应或独立启动记录确认，不能凭当前分支自证。可直接向主对话提供以下字段，无需提交真实路径或命令行。

| 场景 | 原方法步骤与耗时 | 体验包步骤与耗时 | 选对 / 选错 / 无法确认 | 依据 | 缺失或多余的信息 | 是否愿意并行使用更多工作树 |
| --- | --- | --- | --- | --- | --- | --- |
| 待体验 | — | — | — | — | — | — |
