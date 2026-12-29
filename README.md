# DevPulse

**给 Windows 开发者用的本地端口、服务和 AI Agent 资源管理工具。**

开着几个项目和 AI 编程助手时，任务管理器里可能排着十几个 `node.exe`。哪个占着 5173 端口？它跑的是哪个项目、哪个 Git 分支？关掉编辑器后，哪些 MCP 服务还留在后台？DevPulse 把端口、项目归属和进程资源放在一起，帮你判断该检查哪个服务、哪个 Agent 会话。

**[下载 Windows x64 便携包 · v0.3.2](https://github.com/Ouroboros-ga/DevPulse/releases/download/v0.3.2/devpulse-0.3.2-win-x64.zip)** · [更新说明与校验值](https://github.com/Ouroboros-ga/DevPulse/releases/tag/v0.3.2) · [MIT 许可证](LICENSE)

从 [v0.3.1](https://github.com/Ouroboros-ga/DevPulse/releases/tag/v0.3.1) 升级时，把新包解压到新目录，双击 **0-升级或打开面板.bat** 即可。DevPulse 会接管旧托盘，正在进行的采集会继续写入原会话。原有的 `radar.exe` 命令和登录自启动设置仍然有效。

## 第一次使用

完整解压后，双击 **2-环境体检与实时快照.bat**。它会检查 Windows 开发环境，列出开发端口、Agent 会话、重复 MCP 实例和疑似残留进程。只查当前状态时，无需开启后台监测。

也可以在解压目录打开 PowerShell，按问题选择命令。

| 开发时遇到的问题 | 命令 | 重点看什么 |
| --- | --- | --- |
| 启动开发服务器时报 `EADDRINUSE` | `.\radar.exe ports` | 监听地址、PID、进程名、框架、项目和分支 |
| 同一个端口用 IPv4 和 IPv6 访问时结果不同 | `.\radar.exe ports --all` | 是否有多个进程分别监听不同地址 |
| 端口看似空闲，绑定时却报 10013 | `.\radar.exe doctor` | 常用开发端口是否落在 Windows 的系统保留范围内 |
| 同时跑了几个 Agent，想知道资源花在哪里 | `.\radar.exe agents` | 按宿主汇总的进程数、CPU、内存、语言服务和 MCP 链 |
| 关掉 IDE 后仍有后台进程 | `.\radar.exe agents` | 重复 MCP 实例、疑似孤儿进程及判断依据 |
| 编译、搜索和测试同时运行，机器变慢 | `.\radar.exe snapshot` | 进程与端口、单核负载、磁盘延迟、提交内存和前台响应 |

### 查清 5173 端口属于哪个项目

表格默认只显示部分结果。下面的命令从完整列表里筛选 5173，展开项目目录和 Git 分支。

```powershell
$ports = .\radar.exe ports --json | ConvertFrom-Json
$ports.entries | Where-Object port -eq 5173 |
    Select-Object proto, local_addr, pid, process_name, memory_mb,
        @{Name='Project'; Expression={$_.project.project_root}},
        @{Name='Branch'; Expression={$_.project.git_branch}}
```

项目归属依赖可读取的工作目录、命令行及项目文件。信息不足时，项目或分支可能为空。孤儿进程标记只供排查，v0.3.2 不会自动结束你的开发进程。

## 产品方向与当前进度

项目的目标是让开发者按项目和 Agent 会话管理本机服务，尤其是在多个 Git worktree、IDE 和 Agent 并行运行时。

**v0.3.2 是第一阶段的诊断工具。** 端口与进程分析目前通过命令行和 2 号脚本提供。托盘面板负责后台采集、打点和报告。

### 规划中的功能

- 在**统一管理面板**中从端口追到项目、分支、启动命令和进程树，直接打开本地服务。
- **清理残留进程**前展示判断依据和影响范围，经用户确认后结束指定进程树，并检查端口是否释放。
- **按 Agent 分配资源**，排队执行构建和测试，在资源紧张时保护前台交互。
- 将常用服务保存为**一键启停的编排组**，通过 MCP 让 IDE 中的 Agent 自查端口与系统压力。

## 记录间歇性资源问题（可选）

1. 双击 **1-启动后台监测.bat**。任务栏通知区域会出现雷达图标。
2. 遇到卡顿时按 **Ctrl + Alt + F9**，或在托盘面板中选择「标记卡顿」。如果需要备注，可以运行 3 号脚本。
3. 等约 15 秒收集后续样本，再点「查看报告」。报告在本地浏览器中打开，生成报告期间可以继续采集。
4. 结束时选择「停止采集」，或运行 5 号脚本。关闭面板和仅退出托盘都会保留后台采集。

| 角标 | 含义 |
| --- | --- |
| 🟢 绿色 | 采集器持续写入新样本 |
| 🟡 黄色 | 正在启动、停止或采样出现延迟 |
| 🔴 红色 | 采集中断或心跳异常 |
| ⚪ 灰色 | 尚未采集或会话已结束 |

报告可回看打点前 30 秒和后 15 秒的采样。对照前台响应和资源压力，有助于判断值得进一步排查的进程。仅凭时间重合无法确定因果关系。

## 从源码构建

在 Windows x64 上准备 Rust 稳定版及 MSVC 工具链、Visual Studio C++ Build Tools、Windows SDK、PowerShell 和 .NET Framework 4.8。请在项目根目录执行以下命令。

```powershell
cargo test --workspace --locked
.\scripts\package-portable.ps1
```

生成的便携目录位于 `dist/releases/`，ZIP 位于 `dist/`。使用便携包无需安装 Rust。运行 `./radar.exe --help` 可查看全部命令。

## 升级已有安装

将新包完整解压到新目录，双击 **0-升级或打开面板.bat**。升级程序通过托盘或原登录快捷方式查找安装目录。找不到旧版或有多个安装时，把原目录拖到这个批处理文件上。需要独立运行时使用 `radar-tray.exe --local`。

升级会备份原目录中需要替换的文件，并保留原有登录启动设置。正在运行的采集器会继续写入同一会话，新版采集器在下次启动监测时启用。6 号和 7 号脚本分别启用和关闭当前用户的登录自启动。

## 数据与隐私

会话默认保存在便携目录的 `data/session-*/` 下。后台记录省略窗口标题和进程命令行，但应用名、项目路径、端口、进程信息和手动备注仍可能出现在记录或报告中。提交 Issue 前请检查截图和附件，避免直接上传完整会话。

## 代码结构

| 目录 | 内容 |
| --- | --- |
| [radar-core](crates/radar-core) | Windows 采集、前台响应探针、端口和进程分析 |
| [radar-cli](crates/radar-cli) | 命令行、采集守护、报告、原生托盘和升级 |
| [tray](tray) | 按需启动的 C# 交互面板 |
| [scripts](scripts) | 构建、便携包、启动和验证脚本 |
