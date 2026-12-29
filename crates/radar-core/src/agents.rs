use std::collections::{HashMap, HashSet};

use crate::attribution::attribute_process;
use crate::models::{
    AgentAnalysis, AgentSessionSummary, BloatAlert, DuplicateMcpGroup, OrphanCandidate,
    ProcessBrief, ProcessRole,
};
use crate::redact::truncate_cmd;

/// 判断进程是否是 AI Agent / IDE 的宿主根进程
fn detect_agent_host_kind(p: &ProcessBrief) -> Option<&'static str> {
    let n = p.name.to_ascii_lowercase();
    let c = p.cmd.to_ascii_lowercase();

    if n == "antigravity.exe" {
        // 排除 Chromium 渲染/GPU/工具子进程，以及通过 agy-node.cmd 拉起的插件 Node 进程
        if c.contains("--type=") || c.contains("--import=") {
            return None;
        }
        return Some("Antigravity");
    }
    if n == "codex.exe" || c.contains("@openai/codex") {
        return Some("Codex");
    }
    if n == "claude.exe" || c.contains("@anthropic-ai/claude-code") || c.contains("claude-code") {
        return Some("Claude Code");
    }
    if n == "cursor.exe" {
        if c.contains("--type=") {
            return None;
        }
        return Some("Cursor");
    }
    if n == "code.exe" {
        if c.contains("--type=") {
            return None;
        }
        return Some("VS Code");
    }
    if n == "gemini.exe" || c.contains("@google/gemini-cli") {
        return Some("Gemini CLI");
    }
    None
}

/// 分类单个进程在开发/Agent 生态中的角色
pub fn classify_role(p: &ProcessBrief, listening_pids: &HashSet<u32>) -> ProcessRole {
    let n = p.name.to_ascii_lowercase();

    if n == "msmpeng.exe" || n == "msmpengcp.exe" || n == "nissrv.exe" {
        return ProcessRole::WindowsAmplifier;
    }
    if n == "language_server.exe"
        || n == "language_server_windows_x64.exe"
        || n.contains("tsserver")
        || n.contains("pyright")
        || n.contains("rust-analyzer")
        || n == "gopls.exe"
    {
        return ProcessRole::IdeLanguageServer;
    }
    if n == "rg.exe" || n == "everything.exe" || n == "searchindexer.exe" {
        return ProcessRole::SearchIndexer;
    }
    if n == "com.docker.backend.exe"
        || n == "com.docker.build.exe"
        || n == "wslrelay.exe"
        || n == "wslhost.exe"
        || n == "wslservice.exe"
        || n == "wsl.exe"
        || n.starts_with("vmmem")
    {
        return ProcessRole::ContainerInfra;
    }
    if is_mcp_process(p) {
        return ProcessRole::McpServer;
    }
    if detect_agent_host_kind(p).is_some() {
        return ProcessRole::AgentHost;
    }
    if n == "conhost.exe" || n == "openconsole.exe" || n == "windowsterminal.exe" {
        return ProcessRole::TerminalWrapper;
    }
    if listening_pids.contains(&p.pid)
        && (n.contains("node")
            || n.contains("python")
            || n.contains("bun")
            || n.contains("deno")
            || n.contains("uvicorn")
            || n.contains("go")
            || n.contains("java")
            || n.contains("dotnet"))
    {
        return ProcessRole::DevServer;
    }
    if n == "pwsh.exe" || n == "powershell.exe" || n == "cmd.exe" || n == "bash.exe" {
        return ProcessRole::AgentTaskShell;
    }
    ProcessRole::Other
}

fn is_mcp_process(p: &ProcessBrief) -> bool {
    let n = p.name.to_ascii_lowercase();
    let c = p.cmd.to_ascii_lowercase();

    // 排除 Chromium/Electron 的渲染、GPU、网络等内部子进程
    if c.contains("--type=renderer")
        || c.contains("--type=gpu-process")
        || c.contains("--type=utility")
        || c.contains("--type=crashpad-handler")
    {
        return false;
    }

    // 排除控制台外壳本身
    if n == "conhost.exe" || n == "openconsole.exe" {
        return false;
    }

    c.contains(".dsh-baton")
        || c.contains("dsh-baton")
        || c.contains("mcp.mjs")
        || c.contains("mcp-server")
        || c.contains("mcp_server")
        || c.contains("@modelcontextprotocol")
        || c.contains("agy-node.cmd")
        || c.contains("uvx ")
}

/// 生成用于去重检测的 MCP 服务签名
fn normalize_mcp_signature(p: &ProcessBrief) -> String {
    let c = p.cmd.to_ascii_lowercase();
    if c.contains(".dsh-baton") {
        return "dsh-baton MCP".to_string();
    }
    if c.contains("agy-node.cmd") {
        return "agy-node plugin".to_string();
    }
    // 尝试提取 .js / .mjs / .py / .exe 关键脚本名
    for tok in p.cmd.split_whitespace() {
        let clean = tok.trim_matches(['"', '\'']);
        let l = clean.to_ascii_lowercase();
        if l.ends_with(".mjs") || l.ends_with(".js") || l.ends_with(".py") {
            let base = clean.rsplit(['\\', '/']).next().unwrap_or(clean);
            return base.to_string();
        }
    }
    truncate_cmd(&p.name, 40)
}

/// 判断父子关系是否真实有效（免疫 Windows PID 复用：父创建时间必须 <= 子创建时间）
pub fn is_valid_parent_child(parent: &ProcessBrief, child: &ProcessBrief) -> bool {
    if parent.pid == child.pid {
        return false;
    }
    if parent.create_ticks > 0 && child.create_ticks > 0 {
        return parent.create_ticks <= child.create_ticks;
    }
    if parent.start_secs > 0 && child.start_secs > 0 {
        return parent.start_secs <= child.start_secs;
    }
    true
}

/// 从给定根 PID 开始 BFS 遍历整棵有效子树（按创建时间校验）
fn collect_subtree<'a>(
    root_pid: u32,
    children_map: &HashMap<u32, Vec<&'a ProcessBrief>>,
) -> Vec<&'a ProcessBrief> {
    let mut visited = HashSet::new();
    let mut stack = vec![root_pid];
    let mut out = Vec::new();

    while let Some(cur) = stack.pop() {
        if !visited.insert(cur) {
            continue;
        }
        if let Some(kids) = children_map.get(&cur) {
            for &kid in kids {
                if !visited.contains(&kid.pid) {
                    out.push(kid);
                    stack.push(kid.pid);
                }
            }
        }
    }
    out
}

/// 构建 Agent 进程森林、检测重复 MCP 链、孤儿候选及宿主膨胀
pub fn analyze_agents(procs: &[ProcessBrief], listening_pids_slice: &[u32]) -> AgentAnalysis {
    analyze_inner(procs, listening_pids_slice, true)
}

// Never touch project files, Git or network drives in the sampling thread.
pub fn analyze_fast(procs: &[ProcessBrief]) -> AgentAnalysis {
    analyze_inner(procs, &[], false)
}

fn analyze_inner(
    procs: &[ProcessBrief],
    listening_pids_slice: &[u32],
    projects: bool,
) -> AgentAnalysis {
    let listening_pids: HashSet<u32> = listening_pids_slice.iter().copied().collect();
    let proc_map: HashMap<u32, &ProcessBrief> = procs.iter().map(|p| (p.pid, p)).collect();

    // 构建创建时间校验后的 children_map
    let mut children_map: HashMap<u32, Vec<&ProcessBrief>> = HashMap::new();
    let mut valid_parent: HashMap<u32, u32> = HashMap::new();
    for p in procs {
        if p.ppid != 0 {
            if let Some(parent) = proc_map.get(&p.ppid) {
                if is_valid_parent_child(parent, p) {
                    children_map.entry(p.ppid).or_default().push(p);
                    valid_parent.insert(p.pid, p.ppid);
                }
            }
        }
    }

    // 找到顶层 Agent 宿主（如果祖先也是同类宿主，比如 codex.exe -> codex.exe，则只取最顶层）
    let mut host_candidates: Vec<(&ProcessBrief, &'static str)> = procs
        .iter()
        .filter_map(|p| detect_agent_host_kind(p).map(|k| (p, k)))
        .collect();

    let host_pids: HashSet<u32> = host_candidates.iter().map(|(p, _)| p.pid).collect();
    host_candidates.retain(|(p, _)| {
        let mut cur = valid_parent.get(&p.pid).copied();
        let mut seen = HashSet::new();
        while let Some(pp) = cur {
            if !seen.insert(pp) {
                break;
            }
            if host_pids.contains(&pp) {
                return false;
            }
            cur = valid_parent.get(&pp).copied();
        }
        true
    });

    let mut sessions = Vec::new();
    let mut duplicate_mcps = Vec::new();
    let mut bloat_alerts = Vec::new();
    let mut assigned_pids = HashSet::new();

    for (root, kind) in host_candidates {
        let descendants = collect_subtree(root.pid, &children_map);
        assigned_pids.insert(root.pid);
        for d in &descendants {
            assigned_pids.insert(d.pid);
        }

        let mut total_mem = root.memory_mb;
        let mut total_cpu_core = root.cpu_core_pct;
        let mut total_cpu_machine = root.cpu_machine_pct;
        let mut total_disk = root.disk_read_bps + root.disk_write_bps;
        let mut conhost_count = 0u32;
        let mut ls_ram = 0.0f64;
        let mut role_counts: HashMap<&'static str, u32> = HashMap::new();
        let mut best_project: Option<(String, Option<String>)> = None;

        for d in &descendants {
            total_mem += d.memory_mb;
            total_cpu_core += d.cpu_core_pct;
            total_cpu_machine += d.cpu_machine_pct;
            total_disk += d.disk_read_bps + d.disk_write_bps;

            let role = classify_role(d, &listening_pids);
            let role_key = match role {
                ProcessRole::AgentHost => "AgentHost",
                ProcessRole::IdeLanguageServer => "LanguageServer",
                ProcessRole::McpServer => "McpServer",
                ProcessRole::AgentTaskShell => "TaskShell",
                ProcessRole::DevServer => "DevServer",
                ProcessRole::SearchIndexer => "SearchIndexer",
                ProcessRole::TerminalWrapper => "Conhost/Term",
                ProcessRole::ContainerInfra => "Docker/WSL",
                ProcessRole::WindowsAmplifier => "Defender",
                ProcessRole::Other => "Other",
            };
            *role_counts.entry(role_key).or_insert(0) += 1;

            if d.name.eq_ignore_ascii_case("conhost.exe") {
                conhost_count += 1;
            }
            if role == ProcessRole::IdeLanguageServer {
                ls_ram += d.memory_mb;
            }
            if projects
                && best_project.is_none()
                && (role == ProcessRole::DevServer || role == ProcessRole::AgentTaskShell)
            {
                let attr = attribute_process(d);
                if let Some(pr) = attr.project_root {
                    best_project = Some((pr, attr.git_branch));
                }
            }
        }

        // 检测该宿主下的重复 MCP 链（按直接挂在宿主或 language_server 下的 MCP 根进程聚合）
        let mut mcp_roots: Vec<&ProcessBrief> = Vec::new();
        let mut mcp_root_set: HashSet<u32> = HashSet::new();
        for d in &descendants {
            if is_mcp_process(d) {
                let parent_is_mcp = valid_parent
                    .get(&d.pid)
                    .and_then(|pp| proc_map.get(pp))
                    .map(|parent| is_mcp_process(parent))
                    .unwrap_or(false);
                if !parent_is_mcp && mcp_root_set.insert(d.pid) {
                    mcp_roots.push(d);
                }
            }
        }

        let mut sig_groups: HashMap<String, Vec<&ProcessBrief>> = HashMap::new();
        for mr in &mcp_roots {
            sig_groups
                .entry(normalize_mcp_signature(mr))
                .or_default()
                .push(mr);
        }

        for (sig, items) in sig_groups {
            if items.len() >= 2 {
                let mut total_procs = 0u32;
                let mut mem = 0.0f64;
                let mut pids = Vec::new();
                for item in &items {
                    let sub = collect_subtree(item.pid, &children_map);
                    total_procs += 1 + sub.len() as u32;
                    mem += item.memory_mb + sub.iter().map(|s| s.memory_mb).sum::<f64>();
                    pids.push(item.pid);
                }
                duplicate_mcps.push(DuplicateMcpGroup {
                    agent_kind: kind.to_string(),
                    agent_root_pid: root.pid,
                    signature: sig.clone(),
                    instance_count: items.len() as u32,
                    total_processes: total_procs,
                    total_memory_mb: mem,
                    pids,
                });
                bloat_alerts.push(BloatAlert {
                    severity: "warn".to_string(),
                    category: "duplicate_mcp".to_string(),
                    detail: format!(
                        "{kind}(PID {}) 下存在 {} 条重复 [{sig}] 链路，共 {} 个进程，占用 {:.0} MB",
                        root.pid,
                        items.len(),
                        total_procs,
                        mem
                    ),
                });
            }
        }

        if ls_ram > 2048.0 {
            bloat_alerts.push(BloatAlert {
                severity: if ls_ram > 4096.0 { "critical" } else { "warn" }.to_string(),
                category: "language_server_bloat".to_string(),
                detail: format!(
                    "{kind}(PID {}) 的 language_server 占用 {:.1} GB 内存",
                    root.pid,
                    ls_ram / 1024.0
                ),
            });
        }

        let mut role_vec: Vec<(String, u32)> = role_counts
            .into_iter()
            .map(|(k, v)| (k.to_string(), v))
            .collect();
        role_vec.sort_by_key(|x| std::cmp::Reverse(x.1));

        let label = format!("{kind} #{}", root.pid);
        sessions.push(AgentSessionSummary {
            agent_kind: kind.to_string(),
            root_pid: root.pid,
            root_create_ticks: root.create_ticks,
            label,
            total_processes: 1 + descendants.len() as u32,
            conhost_count,
            mcp_chain_count: mcp_roots.len() as u32,
            total_memory_mb: total_mem,
            total_cpu_core_pct: total_cpu_core,
            total_cpu_machine_pct: total_cpu_machine,
            total_disk_bps: total_disk,
            language_server_ram_mb: ls_ram,
            project_root: best_project.as_ref().map(|(r, _)| r.clone()),
            git_branch: best_project.and_then(|(_, b)| b),
            child_role_counts: role_vec,
        });
    }

    sessions.sort_by(|a, b| {
        b.total_memory_mb
            .partial_cmp(&a.total_memory_mb)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    // 全局统计与孤儿候选识别
    let mut total_conhost = 0u32;
    let mut total_rg = 0u32;
    let mut defender_cpu_pct = 0.0f32;
    let mut defender_ram_mb = 0.0f64;
    let mut orphans = Vec::new();

    for p in procs {
        let lower = p.name.to_ascii_lowercase();
        if lower == "conhost.exe" {
            total_conhost += 1;
        } else if lower == "rg.exe" {
            total_rg += 1;
        } else if lower == "msmpeng.exe" {
            defender_cpu_pct += p.cpu_machine_pct;
            defender_ram_mb += p.memory_mb;
        }

        // 只对开发运行时 / MCP / 控制台外壳评估孤儿候选
        let is_dev_runtime = lower == "node.exe"
            || lower == "python.exe"
            || lower == "bun.exe"
            || lower == "deno.exe"
            || lower == "uv.exe"
            || lower == "uvx.exe"
            || lower == "conhost.exe"
            || lower == "rg.exe"
            || lower == "language_server.exe"
            || lower == "language_server_windows_x64.exe";

        // No listener inventory on the fast path. Never infer inactivity from missing data.
        if !projects
            || !is_dev_runtime
            || assigned_pids.contains(&p.pid)
            || listening_pids.contains(&p.pid)
        {
            continue;
        }

        let mut score = 0.0f32;
        let mut reasons = Vec::new();

        match proc_map.get(&p.ppid) {
            None if p.ppid != 0 => {
                score += 0.55;
                reasons.push(format!("父进程 PID {} 已退出", p.ppid));
            }
            Some(parent) if !is_valid_parent_child(parent, p) => {
                score += 0.65;
                reasons.push(format!(
                    "父进程 PID {} 创建时间晚于子进程（疑似 PID 复用）",
                    p.ppid
                ));
            }
            _ => {}
        }

        if is_mcp_process(p) {
            score += 0.25;
            reasons.push("未归属到活跃 Agent 宿主的 MCP 链路".to_string());
        }

        if p.cpu_core_pct < 0.2 && score > 0.0 {
            score += 0.15;
            reasons.push("无监听端口且当前 CPU 空闲".to_string());
        }

        if score >= 0.5 {
            orphans.push(OrphanCandidate {
                pid: p.pid,
                ppid: p.ppid,
                create_ticks: p.create_ticks,
                name: p.name.clone(),
                memory_mb: p.memory_mb,
                cpu_core_pct: p.cpu_core_pct,
                score: score.min(1.0),
                reasons,
                cmd_short: truncate_cmd(&p.cmd, 110),
                safe_token: p.safe_token(),
            });
        }
    }

    orphans.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| {
                b.memory_mb
                    .partial_cmp(&a.memory_mb)
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
    });

    if total_conhost >= 35 {
        bloat_alerts.push(BloatAlert {
            severity: if total_conhost >= 60 { "critical" } else { "warn" }.to_string(),
            category: "conhost_accumulation".to_string(),
            detail: format!("当前系统存在 {total_conhost} 个 conhost.exe，偏多（可能由 Agent/MCP 频繁拉起终端导致）"),
        });
    }
    if total_rg >= 4 {
        bloat_alerts.push(BloatAlert {
            severity: "warn".to_string(),
            category: "rg_storm".to_string(),
            detail: format!("同时存在 {total_rg} 个 rg.exe 搜索进程，可能争抢多核 CPU 与磁盘 IO"),
        });
    }

    AgentAnalysis {
        sessions,
        duplicate_mcps,
        orphans,
        bloat_alerts,
        total_conhost,
        total_rg,
        defender_cpu_pct,
        defender_ram_mb,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_proc(pid: u32, ppid: u32, ticks: u64, name: &str, cmd: &str, mem: f64) -> ProcessBrief {
        ProcessBrief {
            pid,
            ppid,
            create_ticks: ticks,
            start_secs: ticks / 10_000_000,
            name: name.to_string(),
            exe: None,
            cwd: None,
            cmd: cmd.to_string(),
            memory_mb: mem,
            virtual_memory_mb: mem,
            cpu_core_pct: 0.0,
            cpu_machine_pct: 0.0,
            disk_read_bps: 0.0,
            disk_write_bps: 0.0,
        }
    }

    #[test]
    fn untrusted_parent_cycle_is_bounded() {
        let ps = [
            mk_proc(1, 2, 0, "a", "", 0.),
            mk_proc(2, 1, 0, "b", "", 0.),
            mk_proc(3, 1, 0, "codex.exe", "", 0.),
        ];
        assert_eq!(analyze_fast(&ps).sessions.len(), 1);
    }

    #[test]
    fn protects_listening_and_unchecked_services() {
        let ps = [mk_proc(200, 100, 1000, "node.exe", "node server.js", 120.)];
        assert!(analyze_agents(&ps, &[200]).orphans.is_empty());
        assert!(analyze_fast(&ps).orphans.is_empty());
        assert_eq!(analyze_agents(&ps, &[]).orphans.len(), 1);
    }

    #[test]
    fn detects_pid_reuse_as_orphan() {
        let procs = vec![
            // "父" PID 100 实际上创建时间晚于子进程 200（PID 复用）
            mk_proc(100, 1, 5000, "explorer.exe", "explorer.exe", 50.0),
            mk_proc(200, 100, 1000, "node.exe", "node server.js", 120.0),
        ];
        let analysis = analyze_agents(&procs, &[]);
        assert_eq!(analysis.orphans.len(), 1);
        assert_eq!(analysis.orphans[0].pid, 200);
        assert!(analysis.orphans[0]
            .reasons
            .iter()
            .any(|r| r.contains("PID 复用")));
    }

    #[test]
    fn detects_duplicate_mcp_chains_under_codex() {
        let procs = vec![
            mk_proc(10, 1, 100, "codex.exe", "codex.exe", 300.0),
            mk_proc(
                11,
                10,
                200,
                "node.exe",
                r"node C:\Users\Example\.dsh-baton\app\src\server.mjs",
                60.0,
            ),
            mk_proc(
                12,
                11,
                210,
                "node.exe",
                r"node C:\Users\Example\.dsh-baton\app\src\mcp.mjs",
                60.0,
            ),
            mk_proc(
                13,
                10,
                300,
                "node.exe",
                r"node C:\Users\Example\.dsh-baton\app\src\server.mjs",
                65.0,
            ),
            mk_proc(
                14,
                13,
                310,
                "node.exe",
                r"node C:\Users\Example\.dsh-baton\app\src\mcp.mjs",
                65.0,
            ),
        ];
        let analysis = analyze_agents(&procs, &[]);
        assert_eq!(analysis.sessions.len(), 1);
        assert_eq!(analysis.duplicate_mcps.len(), 1);
        assert_eq!(analysis.duplicate_mcps[0].instance_count, 2);
        assert_eq!(analysis.duplicate_mcps[0].total_processes, 4);
    }
}
