use std::process::Command;
use std::time::Instant;

use chrono::Utc;

use crate::models::{AgentAnalysis, DoctorCheckItem, DoctorReport, PortReport};
use crate::ports::{check_port_in_excluded, COMMON_DEV_PORTS};

fn measure_cmd_ms(program: &str, args: &[&str]) -> Option<u64> {
    let t0 = Instant::now();
    let status = Command::new(program).args(args).output().ok()?;
    if status.status.success() {
        Some(t0.elapsed().as_millis() as u64)
    } else {
        None
    }
}

fn run_ps_json(script: &str) -> Option<String> {
    let out = Command::new("powershell")
        .args(["-NoProfile", "-Command", script])
        .output()
        .ok()?;
    if out.status.success() {
        Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
    } else {
        None
    }
}

/// 运行 Windows Agent 开发环境体检
pub fn run_doctor(
    cpu_cores: usize,
    total_ram_gb: f64,
    ports: &PortReport,
    agents: &AgentAnalysis,
) -> DoctorReport {
    let mut checks = Vec::new();

    // 1. OS 信息
    let os_info = run_ps_json(
        "$os=Get-CimInstance Win32_OperatingSystem; \"$($os.Caption) $($os.Version) (build $($os.BuildNumber))\"",
    )
    .unwrap_or_else(|| "Windows".to_string());

    // 2. Dev Drive (ReFS) 与 C 盘空间检查
    if let Some(vol_json) = run_ps_json(
        "Get-Volume | Where-Object { $_.DriveLetter } | Select-Object DriveLetter,FileSystem,@{N='SizeGB';E={[math]::Round($_.Size/1GB,1)}},@{N='FreeGB';E={[math]::Round($_.SizeRemaining/1GB,1)}} | ConvertTo-Json -Compress",
    ) {
        if let Ok(val) = serde_json::from_str::<serde_json::Value>(&vol_json) {
            let arr = if let Some(a) = val.as_array() {
                a.clone()
            } else {
                vec![val]
            };

            let has_refs = arr
                .iter()
                .any(|v| v["FileSystem"].as_str().unwrap_or("").eq_ignore_ascii_case("ReFS"));

            checks.push(DoctorCheckItem {
                id: "dev_drive".to_string(),
                title: "Dev Drive (ReFS) 开发盘".to_string(),
                status: if has_refs { "ok" } else { "warn" }.to_string(),
                detail: if has_refs {
                    "已检测到 ReFS 卷（可开启 Defender 异步性能模式）".to_string()
                } else {
                    "当前所有磁盘均为 NTFS，多 Agent 并发 npm/pnpm install 与构建时容易触发 Defender 同步扫描卡顿".to_string()
                },
                recommendation: if has_refs {
                    "确认活跃仓库与包管理器缓存放在 Dev Drive 上".to_string()
                } else {
                    "建议在 Win11 设置 → 系统 → 存储 → 磁盘和卷中创建 50GB+ 的 Dev Drive 并迁移活跃仓库".to_string()
                },
            });

            if let Some(c_vol) = arr
                .iter()
                .find(|v| v["DriveLetter"].as_str().unwrap_or("").eq_ignore_ascii_case("C"))
            {
                let free = c_vol["FreeGB"].as_f64().unwrap_or(0.0);
                let size = c_vol["SizeGB"].as_f64().unwrap_or(1.0);
                let status = if free < 15.0 {
                    "critical"
                } else if free < 35.0 {
                    "warn"
                } else {
                    "ok"
                };
                checks.push(DoctorCheckItem {
                    id: "c_drive_space".to_string(),
                    title: "系统盘 C: 剩余空间".to_string(),
                    status: status.to_string(),
                    detail: format!("剩余 {free:.1} GB / 总共 {size:.1} GB（Windows 页面文件扩容与临时缓存均依赖 C:）"),
                    recommendation: if status == "ok" {
                        "空间充足".to_string()
                    } else {
                        "建议清理 C: 至少保留 40GB 以上空间，避免高内存负载时 pagefile 扩容受阻导致卡顿/提交内存耗尽".to_string()
                    },
                });
            }
        }
    }

    // 3. Pagefile 检查
    if let Some(pf_str) = run_ps_json(
        "Get-CimInstance Win32_PageFileUsage | ForEach-Object { \"$($_.Name): alloc=$($_.AllocatedBaseSize)MB cur=$($_.CurrentUsage)MB peak=$($_.PeakUsage)MB\" }",
    ) {
        let low_alloc = pf_str.contains("alloc=")
            && pf_str
                .split("alloc=")
                .nth(1)
                .and_then(|s| s.split("MB").next())
                .and_then(|n| n.parse::<u64>().ok())
                .map(|mb| mb < 4096)
                .unwrap_or(false);
        checks.push(DoctorCheckItem {
            id: "pagefile".to_string(),
            title: "虚拟内存 Pagefile 状态".to_string(),
            status: if low_alloc { "warn" } else { "ok" }.to_string(),
            detail: pf_str.lines().collect::<Vec<_>>().join(" | "),
            recommendation: if low_alloc {
                "当前页面文件偏小，多 Agent + Docker/WSL 同时运行可能导致提交内存接近上限；建议确保 C: 空间充足或将部分页面文件放到剩余空间大的 NVMe 盘".to_string()
            } else {
                "页面文件大小合理".to_string()
            },
        });
    }

    // 4. WinNAT 保留端口冲突
    let hijacked: Vec<u16> = COMMON_DEV_PORTS
        .iter()
        .copied()
        .filter(|&p| !check_port_in_excluded(p, &ports.excluded_ranges).is_empty())
        .collect();
    checks.push(DoctorCheckItem {
        id: "winnat_ports".to_string(),
        title: "WinNAT/Hyper-V 保留端口段".to_string(),
        status: if hijacked.is_empty() { "ok" } else { "warn" }.to_string(),
        detail: if hijacked.is_empty() {
            format!(
                "{} 条排除段，未命中常见开发端口",
                ports.excluded_ranges.len()
            )
        } else {
            format!(
                "共 {} 条排除段，已劫持常见开发端口：{:?}",
                ports.excluded_ranges.len(),
                hijacked
            )
        },
        recommendation: if hijacked.is_empty() {
            "无冲突".to_string()
        } else {
            "若出现 EACCES(10013)，可管理员执行 net stop winnat && net start winnat，或避开这些端口"
                .to_string()
        },
    });

    // 5. PowerShell 冷启动耗时对比（Agent 每条命令的隐性启动税）
    let ps_profile_ms = measure_cmd_ms("powershell", &["-Command", "1"]);
    let ps_noprofile_ms = measure_cmd_ms("powershell", &["-NoProfile", "-Command", "1"]);
    if let (Some(with_p), Some(no_p)) = (ps_profile_ms, ps_noprofile_ms) {
        let overhead = with_p.saturating_sub(no_p);
        let status = if with_p >= 1200 || overhead >= 400 {
            "warn"
        } else {
            "ok"
        };
        checks.push(DoctorCheckItem {
            id: "powershell_startup".to_string(),
            title: "PowerShell 冷启动耗时".to_string(),
            status: status.to_string(),
            detail: format!(
                "默认启动 {with_p} ms / -NoProfile 启动 {no_p} ms（Profile 额外开销 {overhead} ms）"
            ),
            recommendation: if status == "ok" {
                "启动速度正常".to_string()
            } else {
                "精简 $PROFILE 中的重型模块/Prompt，或让 Agent 工具调用尽量使用 -NoProfile"
                    .to_string()
            },
        });
    }

    // 6. 虚拟显示驱动检查（远程桌面/串流虚拟显卡有时会增加 DWM/合成开销）
    if let Some(gpus) =
        run_ps_json("Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name")
    {
        let virtual_drivers: Vec<&str> = gpus
            .lines()
            .filter(|line| {
                let l = line.to_ascii_lowercase();
                l.contains("virtual")
                    || l.contains("idd")
                    || l.contains("oray")
                    || l.contains("gameviewer")
                    || l.contains("parsec")
            })
            .collect();
        checks.push(DoctorCheckItem {
            id: "display_adapters".to_string(),
            title: "显示适配器与虚拟驱动".to_string(),
            status: if virtual_drivers.is_empty() {
                "ok"
            } else {
                "warn"
            }
            .to_string(),
            detail: if virtual_drivers.is_empty() {
                "未发现第三方虚拟显示驱动".to_string()
            } else {
                format!(
                    "检测到 {} 个虚拟显示驱动：{}",
                    virtual_drivers.len(),
                    virtual_drivers.join("、")
                )
            },
            recommendation: if virtual_drivers.is_empty() {
                "无需处理".to_string()
            } else {
                "非远程串流期间若偶发鼠标微卡，可留意这些虚拟驱动的 DPC/DWM 影响".to_string()
            },
        });
    }

    // 7. 实时重复 MCP 与 conhost 堆积检查
    if !agents.duplicate_mcps.is_empty() {
        let total_dup: u32 = agents
            .duplicate_mcps
            .iter()
            .map(|g| g.instance_count.saturating_sub(1))
            .sum();
        let total_mem: f64 = agents
            .duplicate_mcps
            .iter()
            .map(|g| g.total_memory_mb)
            .sum();
        let summary = agents
            .duplicate_mcps
            .iter()
            .map(|g| {
                format!(
                    "{}(PID {}) × {} [{}] ({:.0} MB)",
                    g.agent_kind,
                    g.agent_root_pid,
                    g.instance_count,
                    g.signature,
                    g.total_memory_mb
                )
            })
            .collect::<Vec<_>>()
            .join("；");
        checks.push(DoctorCheckItem {
            id: "duplicate_mcp".to_string(),
            title: "重复 MCP 服务链检测".to_string(),
            status: "warn".to_string(),
            detail: format!(
                "发现 {total_dup} 条多余重复实例（总计占用 {total_mem:.0} MB）：{summary}"
            ),
            recommendation:
                "在确认对应会话不再使用后，重启相关 Agent 宿主或后续用 radar 清理多余链路"
                    .to_string(),
        });
    } else {
        checks.push(DoctorCheckItem {
            id: "duplicate_mcp".to_string(),
            title: "重复 MCP 服务链检测".to_string(),
            status: "ok".to_string(),
            detail: "未发现同一 Agent 宿主下的重复 MCP 链".to_string(),
            recommendation: "状态健康".to_string(),
        });
    }

    checks.push(DoctorCheckItem {
        id: "conhost_count".to_string(),
        title: "conhost.exe 控制台宿主数量".to_string(),
        status: if agents.total_conhost >= 60 {
            "critical"
        } else if agents.total_conhost >= 35 {
            "warn"
        } else {
            "ok"
        }
        .to_string(),
        detail: format!("当前共 {} 个 conhost.exe", agents.total_conhost),
        recommendation: "数量过高时通常伴随大量 MCP/Agent 子终端挂起，可结合 radar agents 排查归属"
            .to_string(),
    });

    DoctorReport {
        ts: Utc::now().to_rfc3339(),
        os_info,
        cpu_cores,
        total_ram_gb,
        powershell_profile_ms: ps_profile_ms,
        powershell_noprofile_ms: ps_noprofile_ms,
        checks,
    }
}
