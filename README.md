# StallScope

**[下载 Windows x64 便携包 · v0.3.1](https://github.com/Ouroboros-ga/StallScope/releases/download/v0.3.1/devport-radar-0.3.1-win-x64.zip)** · [更新说明与校验值](https://github.com/Ouroboros-ga/StallScope/releases/tag/v0.3.1) · [MIT 许可证](LICENSE)

Windows 卡顿现场记录器。感觉编辑器、浏览器或桌面突然卡住时，按 **Ctrl + Alt + F9**。稍后打开离线报告，就能沿着时间线查看打点前 30 秒和后 15 秒的采样，比较前台窗口响应、CPU、内存、磁盘和进程活动。

StallScope 是这个项目的仓库名。为兼容已有安装，Windows 托盘和便携包沿用 **DevPort Radar**，命令行程序为 `radar.exe`。

## 从一次卡顿开始

1. 完整解压 Windows x64 便携包，双击 **1-启动后台监测.bat**。任务栏通知区域会出现雷达图标。
2. 遇到卡顿时按 **Ctrl + Alt + F9**，或在托盘面板中选择「标记卡顿」。如果需要备注，可以运行 3 号脚本。
3. 等约 15 秒收集后续样本，再点「查看报告」。报告在本地浏览器中打开，生成报告期间可以继续采集。
4. 结束时选择「停止采集」，或运行 5 号脚本。关闭面板和仅退出托盘都会保留后台采集。

| 角标 | 含义 |
| --- | --- |
| 🟢 绿色 | 采集器持续写入新样本 |
| 🟡 黄色 | 正在启动、停止或采样出现延迟 |
| 🔴 红色 | 采集中断或心跳异常 |
| ⚪ 灰色 | 尚未采集或会话已结束 |

## 如何读报告

先在时间线上定位打点，再看同一时段内哪些指标发生了变化。前台窗口消息响应变慢时，整机 CPU 可能仍然很低。报告会分别列出前台慢响应和资源压力，并在有数据时提供线程 CPU 时间、等待链和相关 Windows 系统事件。

窗口消息响应用时无法直接换算成帧率。多个事件出现在相近时间，也不能单凭这一点认定卡顿原因。

## 从源码构建

在 Windows x64 上准备 Rust 稳定版及 MSVC 工具链、Visual Studio C++ Build Tools、Windows SDK、PowerShell 和 .NET Framework 4.8。请在项目根目录执行以下命令。

```powershell
cargo test --workspace --locked
.\scripts\package-portable.ps1
```

生成的便携目录位于 `dist/releases/`，ZIP 位于 `dist/`。使用便携包无需安装 Rust。只想检查当前环境时，在便携目录打开 PowerShell 即可运行以下命令。

```powershell
.\radar.exe doctor          # 开发环境体检
.\radar.exe ports --all     # 监听端口与占用进程
.\radar.exe agents          # AI Agent 进程树与重复 MCP 实例
.\radar.exe status          # 最近一次采集心跳
.\radar.exe --help
```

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
