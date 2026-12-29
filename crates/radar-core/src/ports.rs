use std::collections::HashMap;
use std::os::windows::process::CommandExt;
use std::process::Command;

use netstat2::{get_sockets_info, AddressFamilyFlags, ProtocolFlags, ProtocolSocketInfo, TcpState};

use crate::attribution::attribute_process;
use crate::models::{ExcludedPortRange, PortConflict, PortEntry, PortReport, ProcessBrief};
use crate::redact::truncate_cmd;

pub const COMMON_DEV_PORTS: &[u16] = &[
    80, 443, 1420, 3000, 3001, 3306, 4000, 4200, 5000, 5173, 5174, 5432, 6379, 8000, 8080, 8081,
    8088, 8090, 8443, 8888, 9000, 9229, 27017,
];

/// 解析 `netsh interface ipv4/ipv6 show excludedportrange protocol=tcp` 输出
pub fn parse_excluded_port_ranges(proto: &str, output: &str) -> Vec<ExcludedPortRange> {
    let mut ranges = Vec::new();
    for line in output.lines() {
        let trimmed = line.trim();
        let parts: Vec<&str> = trimmed.split_whitespace().collect();
        if parts.len() >= 2 {
            if let (Ok(start), Ok(end)) = (parts[0].parse::<u16>(), parts[1].parse::<u16>()) {
                if start <= end {
                    let administered = parts.get(2).map(|s| *s == "*").unwrap_or(false);
                    ranges.push(ExcludedPortRange {
                        proto: proto.to_string(),
                        start,
                        end,
                        administered,
                    });
                }
            }
        }
    }
    ranges
}

pub fn query_excluded_port_ranges() -> Vec<ExcludedPortRange> {
    let mut all = Vec::new();
    for (family, proto) in [("ipv4", "tcp-v4"), ("ipv6", "tcp-v6")] {
        if let Ok(out) = Command::new("netsh")
            .creation_flags(0x08000000)
            .args([
                "interface",
                family,
                "show",
                "excludedportrange",
                "protocol=tcp",
            ])
            .output()
        {
            let text = String::from_utf8_lossy(&out.stdout);
            all.extend(parse_excluded_port_ranges(proto, &text));
        }
    }
    all
}

pub fn check_port_in_excluded(port: u16, ranges: &[ExcludedPortRange]) -> Vec<&ExcludedPortRange> {
    ranges
        .iter()
        .filter(|r| port >= r.start && port <= r.end)
        .collect()
}

fn is_likely_dev_entry(port: u16, process_name: &str, project_has_root: bool) -> bool {
    if COMMON_DEV_PORTS.contains(&port) || project_has_root {
        return true;
    }
    let n = process_name.to_ascii_lowercase();
    n.contains("node")
        || n.contains("bun")
        || n.contains("deno")
        || n.contains("python")
        || n.contains("uvicorn")
        || n.contains("go")
        || n.contains("cargo")
        || n.contains("java")
        || n.contains("dotnet")
        || n.contains("docker")
        || n.contains("wslrelay")
        || n.contains("nginx")
        || n.contains("postgres")
        || n.contains("redis")
        || n.contains("mysql")
}

/// 扫描当前监听端口并完成项目/Git 归属与冲突检测
pub fn scan_ports(procs: &[ProcessBrief]) -> PortReport {
    let proc_map: HashMap<u32, &ProcessBrief> = procs.iter().map(|p| (p.pid, p)).collect();
    let excluded_ranges = query_excluded_port_ranges();

    let mut entries = Vec::new();
    let mut established_counts: HashMap<u16, u32> = HashMap::new();
    let mut seen_keys = std::collections::HashSet::new();

    if let Ok(sockets) = get_sockets_info(
        AddressFamilyFlags::IPV4 | AddressFamilyFlags::IPV6,
        ProtocolFlags::TCP | ProtocolFlags::UDP,
    ) {
        // 先统计 Established 连接数
        for si in &sockets {
            if let ProtocolSocketInfo::Tcp(ref tcp) = si.protocol_socket_info {
                if tcp.state == TcpState::Established {
                    *established_counts.entry(tcp.local_port).or_insert(0) += 1;
                }
            }
        }

        for si in sockets {
            let (proto, local_addr, port) = match si.protocol_socket_info {
                ProtocolSocketInfo::Tcp(tcp) if tcp.state == TcpState::Listen => {
                    ("TCP", tcp.local_addr.to_string(), tcp.local_port)
                }
                ProtocolSocketInfo::Udp(udp) if udp.local_port < 49152 => {
                    ("UDP", udp.local_addr.to_string(), udp.local_port)
                }
                _ => continue,
            };

            let pid = si.associated_pids.first().copied().unwrap_or(0);
            if pid == 0 {
                continue;
            }
            let dedup_key = (proto.to_string(), local_addr.clone(), port, pid);
            if !seen_keys.insert(dedup_key) {
                continue;
            }

            if let Some(p) = proc_map.get(&pid) {
                let project = attribute_process(p);
                let is_dev_port =
                    is_likely_dev_entry(port, &p.name, project.project_root.is_some());
                entries.push(PortEntry {
                    proto: proto.to_string(),
                    local_addr,
                    port,
                    pid,
                    create_ticks: p.create_ticks,
                    process_name: p.name.clone(),
                    memory_mb: p.memory_mb,
                    cpu_core_pct: p.cpu_core_pct,
                    established_conns: established_counts.get(&port).copied().unwrap_or(0),
                    project,
                    cmd_short: truncate_cmd(&p.cmd, 110),
                    is_dev_port,
                    safe_token: p.safe_token(),
                });
            } else {
                entries.push(PortEntry {
                    proto: proto.to_string(),
                    local_addr,
                    port,
                    pid,
                    create_ticks: 0,
                    process_name: "System/Protected".to_string(),
                    memory_mb: 0.0,
                    cpu_core_pct: 0.0,
                    established_conns: established_counts.get(&port).copied().unwrap_or(0),
                    project: crate::models::ProjectAttribution {
                        project_name: None,
                        project_root: None,
                        git_branch: None,
                        is_worktree: false,
                        runtime: "unknown".to_string(),
                        framework: None,
                        launch_hint: None,
                    },
                    cmd_short: String::new(),
                    is_dev_port: COMMON_DEV_PORTS.contains(&port),
                    safe_token: format!("{pid}@0"),
                });
            }
        }
    }

    entries.sort_by_key(|e| (if e.is_dev_port { 0 } else { 1 }, e.port, e.pid));

    // 冲突诊断：同端口多 PID、IPv4/IPv6 拆分、常见开发端口落入 WinNAT 排除段
    let mut conflicts = Vec::new();
    let mut by_tcp_port: HashMap<u16, Vec<&PortEntry>> = HashMap::new();
    for e in &entries {
        if e.proto == "TCP" {
            by_tcp_port.entry(e.port).or_default().push(e);
        }
    }

    for (port, list) in by_tcp_port {
        let distinct_pids: std::collections::HashSet<u32> = list.iter().map(|e| e.pid).collect();
        if distinct_pids.len() > 1 {
            let has_v4 = list.iter().any(|e| !e.local_addr.contains(':'));
            let has_v6 = list.iter().any(|e| e.local_addr.contains(':'));
            let desc = list
                .iter()
                .map(|e| format!("{}({})@{}", e.process_name, e.pid, e.local_addr))
                .collect::<Vec<_>>()
                .join(" vs ");
            if has_v4 && has_v6 {
                conflicts.push(PortConflict {
                    port,
                    kind: "ipv4_ipv6_split".to_string(),
                    severity: "warn".to_string(),
                    detail: format!("IPv4/IPv6 拆分监听，localhost 可能命中意外进程：{desc}"),
                });
            } else {
                conflicts.push(PortConflict {
                    port,
                    kind: "multi_listener".to_string(),
                    severity: "warn".to_string(),
                    detail: format!("同端口存在多个监听进程：{desc}"),
                });
            }
        }
    }

    for &dev_port in COMMON_DEV_PORTS {
        let hits = check_port_in_excluded(dev_port, &excluded_ranges);
        if !hits.is_empty() {
            let ranges_str = hits
                .iter()
                .map(|r| format!("{}-{} ({})", r.start, r.end, r.proto))
                .collect::<Vec<_>>()
                .join(", ");
            conflicts.push(PortConflict {
                port: dev_port,
                kind: "winnat_excluded".to_string(),
                severity: "warn".to_string(),
                detail: format!(
                    "常用开发端口 :{dev_port} 落在 WinNAT/Hyper-V 保留段 [{ranges_str}]，可能导致 EACCES(10013)"
                ),
            });
        }
    }

    conflicts.sort_by_key(|c| c.port);

    PortReport {
        entries,
        excluded_ranges,
        conflicts,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_netsh_excluded_port_ranges() {
        let sample = r#"
Protocol tcp Port Exclusion Ranges

Start Port    End Port
----------    --------
      5357        5357
      8242        8341
     50000       50059     *

* - Administered port exclusions.
"#;
        let ranges = parse_excluded_port_ranges("tcp-v4", sample);
        assert_eq!(ranges.len(), 3);
        assert_eq!(ranges[1].start, 8242);
        assert_eq!(ranges[1].end, 8341);
        assert!(!ranges[1].administered);
        assert!(ranges[2].administered);

        let hits = check_port_in_excluded(8250, &ranges);
        assert_eq!(hits.len(), 1);
        assert!(check_port_in_excluded(3000, &ranges).is_empty());
    }
}
