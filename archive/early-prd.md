# DevPort & Agent Radar — 产品需求文档（PRD）

> 面向 AI 编码代理（Agent）时代的 Windows 原生开发资源与端口控制平面。
> 目标：把“看清、定位、管住、清理、编排、Agent 自省”收拢进同一个低开销工具，解决现有工具各自只能覆盖一部分的问题。
> 版本：v1.0 · 日期：2026-12-27

---

## 1. 产品定位与核心目标

**一句话定位**：一个懂 AI Agent 会话、懂开发项目、懂 Windows 底层放大器的本地开发雷达。它替代 `netstat -ano` + `taskkill` 的繁琐操作，解释“CPU/内存没满但鼠标卡”的隐性瓶颈，并让多 Agent 并行开发时不再互相拖垮。

**核心差异化（为什么值得做）**：
- 通用工具（任务管理器、System Informer、Process Lasso、LatencyMon）不懂“Agent 会话”“项目分支”“MCP 服务链”这些语义；
- 端口查杀工具（PortKiller、Portpal、`kill-port`）停留在“端口 → PID → 杀掉”，不管孤儿进程、宿主膨胀、短命进程风暴和磁盘/Defender 卡顿；
- 现有 Agent 监控工具多关注 token 和费用，缺少 Windows 原生的进程树归属、卡顿取证和 Job Object 资源约束。

**六大核心能力**：
1. **看清**：按 Agent 会话和项目目录组织进程树与监听端口；
2. **定位**：量化“卡顿指数”，在卡顿发生时保留现场并给出根因归因；
3. **管住**：通过 Windows Job Object 资源舱、前台保护和重任务排队限制后台争抢；
4. **清理**：安全回收孤儿进程链、重复 MCP 实例和残留代理端口；
5. **编排**：把常用微服务保存为可一键启停的编排组；
6. **Agent 自省**：通过 MCP 工具让 Agent 自己查端口、查系统压力、申请重任务名额。

---

## 2. 目标用户与核心场景

**目标用户**：在 Windows 上高频使用 AI 编码工具（Antigravity、Codex CLI / Desktop、Claude Code、Cursor、VS Code、Gemini CLI）的全栈、前后端和独立开发者，尤其是同时开多个 Agent / Git worktree 的重度用户。

| 场景编号 | 典型场景 | 现有痛点 | 目标体验 |
|---------|---------|---------|---------|
| S1 | `EADDRINUSE` 端口占用 | `netstat -ano` 只给 PID，任务管理器里一堆 `node.exe` | 直接显示项目目录、Git 分支、启动命令（如 `npm run dev`）、运行时长，一键打开或安全结束 |
| S2 | `EACCES` / 10013 端口报错 | 端口没人占，实际被 Hyper-V/WinNAT `excludedportrange` 吃掉 | 自动识别保留端口段，给出原因和释放/改端口建议 |
| S3 | 多 Agent 并行争用 | Git worktree 隔离了代码，但多个 `install`/`tsc`/`build` 同时抢磁盘和端口 | 通过重任务名额排队和动态端口分配，在不卡顿前提下并行跑更多 Agent |
| S4 | “CPU/内存没满但鼠标卡” | 任务管理器 1s 平均采样漏掉短命进程风暴、磁盘延迟、提交内存、硬缺页、单核打满 | 实时卡顿指数 + `Ctrl+Alt+F9` 手动打点 + 自动回放前 30–60s 现场并定位责任进程 |
| S5 | 孤儿进程与重复 MCP 泄漏 | 关闭会话后 `cmd → npx/uvx → node/python` 残留，或同一 Agent 宿主反复拉起多份相同 MCP 服务 | 自动按宿主和签名归组，列出内存/进程数与判定原因，支持一键安全清理 |
| S6 | IDE / language server 膨胀 | `language_server.exe` 吃数 GB 内存、`rg.exe` 风暴、`conhost.exe` 堆积 | 追踪内存增长曲线，超阈值告警并提示保存后重启 |
| S7 | 微服务日常启停 | 每天开多个终端分别 `cd` 和敲命令 | 保存为 YAML 编排组，支持从当前运行服务一键生成 |
| S8 | Agent 自查 | Agent 遇端口冲突或高负载只能盲猜或重试 | Agent 调用 `port_who` / `system_pressure` / `heavy_slot` 自行决策，破坏性操作需带 token 确认 |

---

## 3. 系统架构（一核多端）

```mermaid
flowchart LR
  subgraph Core["共享 Rust 核心"]
    Lib["radar-core<br/>采集 / 归属 / 端口 / Agent / 孤儿 / 卡顿 / 体检"]
  end
  subgraph Runtime["常驻与 CLI"]
    Daemon["radar-daemon (后续阶段)<br/>采样环形缓冲 / Job 资源舱 / 排队信号量"]
    CLI["radar-cli (本期已实现)<br/>snapshot / ports / agents / doctor / record / mark / report"]
  end
  subgraph UI["交互外壳"]
    Tray["radar-tray (Tauri 2)<br/>托盘 + 急救窗口（IDE 卡死时可用）"]
    MCP["radar-mcp (Antigravity MCP App)<br/>侧边栏 ui:// HTML + Agent 工具"]
  end

  Lib --> CLI
  Lib --> Daemon
  Daemon <-- Named Pipe --> Tray
  Daemon <-- Named Pipe --> MCP
  CLI -.直接调用或连 Daemon.-> Lib
```

- **为什么需要独立常驻核心**：卡顿往往恰恰发生在 IDE 本身卡死的时候，把采样、资源舱和急救窗口放在 IDE 外部才能真正兜底。
- **为什么需要 MCP App**：平时写代码时不用切窗口，侧边栏一点就能看清端口和服务，Agent 也能直接调用工具。

---

## 4. 功能模块需求（M1–M6）

### M1：本地端口与服务雷达
- **P0**：TCP Listen / UDP 绑定扫描（IPv4/IPv6）；关联 PID、进程名、内存、运行时长。
- **P0**：项目归属引擎：优先用 cwd，缺失或位于系统目录时解析命令行路径（兼容带空格路径，自动剥离 `node_modules` / `.venv` / `target` / `dist`），向上查找 `.git` / `package.json` / `pyproject.toml` / `Cargo.toml` / `go.mod`。
- **P0**：Git 分支与 worktree 解析：直接读取 `.git/HEAD` 与 `.git` 文件 `gitdir:`，不反复 spawn `git`。
- **P0**：框架与运行时识别（Vite / Next / Nuxt / Django / Uvicorn / Flask / Go / Cargo / Docker 等）与启动命令还原。
- **P1**：冲突与 Windows 特有诊断：同端口多监听、IPv4/IPv6 拆分监听、WinNAT/Hyper-V `excludedportrange` 劫持检测、Docker/WSL relay 映射与无容器残留 relay 识别。
- **P1**：一键在侧边栏 `browserView` 或外部浏览器打开 `http://localhost:<port>`。
- **P2**：编排组（YAML 子集，借鉴 process-compose）：依赖顺序、就绪探测、日志落盘、从当前运行服务一键捕获生成。

### M2：Agent 进程树与会话归属
- **P0**：识别主流 Agent 宿主：
  - Antigravity：`Antigravity.exe`（排除 `--type=` / `--import=` 子进程）与 `language_server.exe` / `language_server_windows_x64.exe`；
  - OpenAI Codex：`codex.exe`、`OpenAI.CodexPrimaryRuntime`、`@openai/codex`；
  - Claude Code：`claude.exe`、`@anthropic-ai/claude-code`；
  - Cursor / VS Code：`Cursor.exe` / `Code.exe`；
  - Gemini CLI：`gemini.exe`、`@google/gemini-cli`。
- **P0**：进程角色标注：`AgentHost`、`IdeLanguageServer`、`McpServer`、`AgentTaskShell`、`DevServer`、`SearchIndexer`、`TerminalWrapper`、`ContainerInfra`、`WindowsAmplifier`、`Other`。
- **P0**：按 Agent 宿主汇总 CPU（同时记录单核百分比和整机百分比）、内存、磁盘读写速率、`conhost.exe` 数量、近期新建进程数。

### M3：孤儿进程、重复 MCP 链与宿主膨胀治理
- **P0**：使用 **PID + 100ns 创建时间（`FILETIME`）** 构建进程森林，免疫 Windows PID 复用误判。
- **P0**：多信号孤儿评分（父进程已退出 / 父 PID 创建时间晚于子进程、开发运行时且无活跃连接、目录已删除等），每条判定附带人类可读原因。
- **P0**：**重复 MCP 链检测**：按 `(agent_root_pid, normalized_mcp_signature)` 聚合，同一宿主下出现 ≥2 条同类 MCP 链时告警，给出实例数、总内存、总进程数和 PID 列表。
- **P1**：宿主膨胀检测：`language_server` 内存增长速率、`rg.exe` 高核占用/数量、`conhost.exe` 堆积。
- **P1**：安全结束进程树：必须传入 `pid@create_ticks` token；先校验创建时间与保护名单（系统进程、当前雷达自身、宿主关键进程），先尝试优雅退出，超时再强制结束，最后回查端口是否释放。

### M4：卡顿取证引擎（解释“CPU/内存没满但鼠标卡”）
- **P0**：综合卡顿指数 `stutter_score`（0–100），融合：
  - 调度延迟探针：高优先级线程每 10ms 唤醒，测超时抖动；
  - 前台 UI 响应探针：对前台窗口发 `SendMessageTimeoutW(WM_NULL)`，测往返延迟；
  - 短命进程风暴检测：250ms 频率 `K32EnumProcesses` + `QueryFullProcessImageNameW` 捕捉 1s 采样漏掉的短命进程；
  - 英文 PDH 计数器（使用 `PdhAddEnglishCounterW` 兼容中文系统）：磁盘平均延迟（ms）、磁盘队列长度、硬缺页/s、提交内存占比、内核态 CPU%、DPC/中断%、CPU 实际频率%、单核最大占用%；
  - Defender（`MsMpEng.exe`）CPU 与开发进程磁盘写入相关性。
- **P0**：60s 滚动环形缓冲（或事件前 30s 窗口）+ `Ctrl+Alt+F9` 全局热键手动打点 + 自动尖峰抓取 + 根因排序归因。
- **P0**：离线自包含报告：`report.md` + 零外部依赖的交互式 `report.html`（时间线图 + 打点标记 + 事件卡片）。

### M5：并行 Agent 资源舱与前台保护（P1/P2）
- **资源舱**：将 Agent 宿主挂接至嵌套 Windows Job Object（**严禁对外部宿主设置 `KILL_ON_JOB_CLOSE`**），按需配置 CPU 权重/硬上限和内存上限。
- **前台保护**：卡顿指数超阈值时，临时将后台 Agent 非 UI 构建/测试进程调至 `Below Normal`（或对无 UI 进程开启 EcoQoS），负载恢复后自动还原。
- **重任务排队**：全局 `heavy_slot` 信号量，支持 `radar run --heavy -- <cmd>` 和 MCP 调用。
- **动态端口段分配**：为并行 worktree 分配互不冲突的端口范围。

### M6：Windows 开发环境体检（`radar doctor`）
- 检查项目盘是否为 Dev Drive（ReFS）；
- 检查系统盘 `C:` 剩余空间与 `pagefile.sys` 比例；
- 检查常见开发端口（3000、5000、5173、5432、6379、8000、8080、8081、8090、9000、9229 等）是否落在 WinNAT `excludedportrange` 中；
- 实测 PowerShell 启动耗时（带 profile vs `-NoProfile`），评估每条 Agent 命令的冷启动税；
- 检查虚拟显示驱动（如 GameViewer / OrayIddDriver）、重复 MCP 链、孤儿进程与 `conhost.exe` 堆积；
- 给出可执行的修复建议（不未经同意擅自改系统设置）。

---

## 5. MCP 工具契约草案

| 工具名 | 可见性 | 作用 |
|-------|-------|------|
| `radar_scan(filter?, group_by?)` | model + app（带 `aux_pane` / `global` 入口） | 打开或刷新侧边栏雷达面板，并返回给模型可读的摘要 |
| `port_who(port)` | model | 返回占用端口的项目、Git 分支、命令、孤儿评分与 kill token |
| `port_check(ports[])` | model | 批量检查端口可用性与 WinNAT 保留冲突 |
| `port_diagnose(port)` | model | 深度诊断（IPv4/IPv6 拆分、excludedportrange、Docker relay） |
| `system_pressure()` | model | 返回当前卡顿指数、主要瓶颈和建议并行度 |
| `heavy_slot(action, label?)` | model | 申请/释放重任务名额（`install`/`build`/`test`/`tsc`） |
| `my_processes()` | model | 列出当前 Agent 会话拉起的进程与残留 |
| `process_kill(token, tree?)` | model + app（`destructiveHint`） | 仅凭 `pid@create_ticks` 安全结束进程树 |
| `app_snapshot` / `app_save_group` / `app_settings` | app-only | 仅 UI 面板调用，不暴露给模型 |

---

## 6. 非功能指标与安全红线

- **自身开销预算**：常驻采样时 CPU < 1%、Working Set 内存 < 60 MB、句柄数长期稳定不泄漏（所有 Win32 `HANDLE` 必须 RAII 释放）。
- **隐私安全**：完全本地运行，不上传任何数据；命令行中出现 `token` / `password` / `secret` / `api_key` / `Authorization` / `Bearer` 等敏感值时自动脱敏。
- **操作安全**：默认只观测和建议，**不自动杀进程**；所有结束操作需校验 `pid@create_ticks` 并避开保护名单。
- **权限边界**：普通用户权限即可运行核心监控与诊断；不绕过 UAC，遇到管理员进程如实标注“受保护/需提权”。

---

## 7. 分阶段路线图与验收指标

| 阶段 | 目标 | 关键交付 | 验收指标 |
|------|------|---------|---------|
| **Phase 0（本期）** | 需求定稿 + 飞行记录诊断器 | `docs/PRD.md`、`radar-core`、`radar-cli`、辅助脚本、本机 1–2 天真实采样 | `cargo test` 全过；`snapshot`/`ports`/`agents`/`doctor` 准确识别本机进程与端口；后台记录稳定低开销并能生成 `report.html` |
| **Phase 1** | Antigravity MCP App 只读雷达 + 安全清理 | `radar-mcp` + 单文件 React 面板 | 侧边栏一键看清端口与 Agent 森林；Agent 可调 `port_who`/`system_pressure`；安全结束带 token 校验 |
| **Phase 2** | 常驻 Daemon + Tauri 托盘 + 资源保护 | `radar-daemon` + `radar-tray` + 前台保护 + `heavy_slot` | IDE 卡死时托盘仍可用；同机不卡顿前提下并行 Agent 数提升 |
| **Phase 3** | 编排组 + Docker/WSL 深度集成 | YAML 编排运行器 + 容器端口反查 + WSL 端口扫描 | 常用微服务一键启停与日志查看 |
