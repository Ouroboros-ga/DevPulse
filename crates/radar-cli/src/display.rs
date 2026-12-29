use radar_core::models::{AgentAnalysis, DoctorReport, FullSnapshot, PortReport};

pub fn print_snapshot(snap: &FullSnapshot) {
    let t = &snap.tick;
    let m = &t.metrics;

    println!("=== DevPort & Agent Radar Snapshot ===");
    println!(
        "时间: {} | 核心: {} 线程 | 物理内存: {:.1} GB",
        t.ts, snap.logical_cores, snap.total_ram_gb
    );
    println!(
        "资源压力: {:.1}/100 ({}) | CPU: {:.1}% (单核最高 {:.1}%) | 内存: {:.1}/{:.1} GB ({:.1}%) | 提交内存: {:.1}/{:.1} GB ({:.1}%)",
        t.pressure_score.unwrap_or_default(),
        t.dominant_cause,
        m.cpu_total_pct,
        m.cpu_max_core_pct,
        m.ram_used_gb,
        m.ram_total_gb,
        m.ram_used_pct,
        m.commit_used_gb,
        m.commit_limit_gb,
        m.commit_pct
    );
    println!(
        "磁盘延迟: {} ms | 队列: {} | 读入页/s: {} | 内核态: {}% | DPC: {}% | 频率比: {}% | 调度抖动: {:.1} ms | 前台UI: {} ms",
        fmt_opt(m.disk_avg_latency_ms, 2),
        fmt_opt(m.disk_queue_len, 1),
        fmt_opt(m.hard_page_faults_per_sec, 0),
        fmt_opt(m.cpu_kernel_pct, 1),
        fmt_opt(m.dpc_pct, 2),
        fmt_opt(m.processor_perf_pct, 0),
        m.sched_jitter_ms,
        fmt_opt(m.fg_ui_latency_ms, 1),
    );
    println!(
        "进程总数: {} | conhost: {} | rg: {} | Defender CPU: {:.1}% | 重复 MCP 多余实例: {} | 孤儿候选: {}",
        t.process_count,
        t.conhost_count,
        t.rg_count,
        t.defender_cpu_pct,
        t.duplicate_mcp_instances,
        t.orphan_count
    );

    println!(
        "前台交互指数 {} / 探针 {} / 提交余量 {} GiB",
        fmt_opt(t.interaction_score.map(f64::from), 1),
        m.fg_probe.as_deref().unwrap_or("未知"),
        fmt_opt(t.commit_headroom_gb, 2)
    );
    if !t.cause_breakdown.is_empty() {
        println!("\n[当前资源压力贡献]");
        for c in &t.cause_breakdown {
            println!("  +{:.1}  {:<24} {}", c.points, c.cause, c.detail);
        }
    }

    println!();
    print_agents(&snap.agents);

    println!();
    print_ports(&snap.ports, false);

    println!("\n[Top 内存进程]");
    for p in snap.top_mem.iter().take(6) {
        println!(
            "  PID {:<6} {:<26} {:>7.1} MB  CPU {:>5.1}% (单核)  {}",
            p.pid,
            p.name,
            p.memory_mb,
            p.cpu_core_pct,
            p.cmd.chars().take(70).collect::<String>()
        );
    }
}

pub fn print_ports(ports: &PortReport, show_all: bool) {
    println!("=== 本地端口与服务雷达 ===");
    let list: Vec<_> = if show_all {
        ports.entries.iter().collect()
    } else {
        ports.entries.iter().filter(|e| e.is_dev_port).collect()
    };

    if list.is_empty() {
        println!("  (未发现匹配的监听端口，可加 --all 查看全部系统端口)");
    } else {
        println!(
            "  {:<5} {:<16} {:<6} {:<24} {:<8} {:<10} {:<20} 项目",
            "协议", "地址", "PID", "进程", "内存MB", "框架/运行", "分支"
        );
        for e in list.iter().take(40) {
            let fw = e.project.framework.as_deref().unwrap_or(&e.project.runtime);
            let branch = e.project.git_branch.as_deref().unwrap_or("-");
            let proj = e.project.project_name.as_deref().unwrap_or("-");
            println!(
                "  {:<5} {:<16} {:<6} {:<24} {:>7.1}  {:<10} {:<20} {}",
                e.proto,
                format!("{}:{}", shorten_addr(&e.local_addr), e.port),
                e.pid,
                truncate_str(&e.process_name, 24),
                e.memory_mb,
                truncate_str(fw, 10),
                truncate_str(branch, 20),
                proj
            );
        }
        if list.len() > 40 {
            println!(
                "  ... 其余 {} 条已省略（使用 --json 查看完整输出）",
                list.len() - 40
            );
        }
    }

    if !ports.conflicts.is_empty() {
        println!("\n[端口冲突 / WinNAT 诊断 ({})]", ports.conflicts.len());
        for c in &ports.conflicts {
            println!(
                "  [{}] :{} ({}) — {}",
                c.severity.to_uppercase(),
                c.port,
                c.kind,
                c.detail
            );
        }
    }
}

pub fn print_agents(agents: &AgentAnalysis) {
    println!("=== Agent 进程森林与泄漏检测 ===");
    if agents.sessions.is_empty() {
        println!("  (未检测到活跃的 Agent 宿主进程)");
    } else {
        println!(
            "  {:<22} {:<6} {:<6} {:<7} {:<9} {:<9} 语言服务MB / 项目",
            "Agent 会话", "进程数", "MCP链", "conhost", "内存MB", "CPU整机%"
        );
        for s in &agents.sessions {
            let ls_proj = if s.language_server_ram_mb > 0.0 {
                format!("LS {:.0}MB", s.language_server_ram_mb)
            } else if let Some(ref p) = s.project_root {
                format!("{} ({})", p, s.git_branch.as_deref().unwrap_or("-"))
            } else {
                "-".to_string()
            };
            println!(
                "  {:<22} {:<6} {:<6} {:<7} {:>8.1}  {:>7.1}%  {}",
                s.label,
                s.total_processes,
                s.mcp_chain_count,
                s.conhost_count,
                s.total_memory_mb,
                s.total_cpu_machine_pct,
                ls_proj
            );
        }
    }

    if !agents.duplicate_mcps.is_empty() {
        println!("\n[⚠ 重复 MCP 链告警]");
        for g in &agents.duplicate_mcps {
            println!(
                "  {} (PID {}) -> [{}] × {} 实例（共 {} 进程 / {:.0} MB） PIDs: {:?}",
                g.agent_kind,
                g.agent_root_pid,
                g.signature,
                g.instance_count,
                g.total_processes,
                g.total_memory_mb,
                g.pids
            );
        }
    }

    if !agents.orphans.is_empty() {
        println!("\n[孤儿候选进程 ({})]", agents.orphans.len());
        for o in agents.orphans.iter().take(10) {
            println!(
                "  PID {:<6} {:<18} {:>6.1} MB  评分 {:.2}  {} | token={}",
                o.pid,
                truncate_str(&o.name, 18),
                o.memory_mb,
                o.score,
                o.reasons.join("；"),
                o.safe_token
            );
        }
    }

    if !agents.bloat_alerts.is_empty() {
        println!("\n[膨胀/异常告警]");
        for a in &agents.bloat_alerts {
            println!("  [{}] {}", a.severity.to_uppercase(), a.detail);
        }
    }
}

pub fn print_doctor(report: &DoctorReport) {
    println!("=== Windows Agent 开发环境体检 (radar doctor) ===");
    println!(
        "系统: {} | {} 逻辑核心 | {:.1} GB RAM",
        report.os_info, report.cpu_cores, report.total_ram_gb
    );
    println!();

    for item in &report.checks {
        let badge = match item.status.as_str() {
            "ok" => "[OK]  ",
            "warn" => "[WARN]",
            _ => "[CRIT]",
        };
        println!("{badge} {}", item.title);
        println!("       详情: {}", item.detail);
        if item.status != "ok" {
            println!("       建议: {}", item.recommendation);
        }
    }
}

fn fmt_opt(v: Option<f64>, decimals: usize) -> String {
    match v {
        Some(x) => format!("{x:.decimals$}"),
        None => "-".to_string(),
    }
}

fn shorten_addr(addr: &str) -> &str {
    if addr == "0.0.0.0" {
        "*"
    } else if addr == "::" {
        "[::]"
    } else {
        addr
    }
}

fn truncate_str(s: &str, max_chars: usize) -> String {
    let mut it = s.chars();
    let out: String = it.by_ref().take(max_chars).collect();
    if it.next().is_some() {
        format!("{out}..")
    } else {
        out
    }
}
