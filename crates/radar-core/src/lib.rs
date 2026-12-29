pub mod agents;
pub mod attribution;
pub mod doctor;
pub mod models;
pub mod ports;
pub mod redact;
pub mod scene;
pub mod stutter;
mod ui_evidence;
pub mod win32;

use std::collections::HashMap;
use std::time::{Duration, Instant};

use chrono::Utc;
use sysinfo::{ProcessRefreshKind, ProcessesToUpdate, System, UpdateKind};

use crate::agents::analyze_agents;
use crate::models::{
    AgentAnalysis, DiskIoRate, FullSnapshot, MetricTick, ProcessBrief, SystemMetrics,
};
use crate::ports::scan_ports;
use crate::redact::redact_cmdline;
use crate::stutter::assess;
use crate::win32::{
    get_performance_info, get_process_creation_time_100ns, FastPidTracker, ForegroundUiProbe,
    PdhSampler, SchedulerProbe,
};

/// 持久化系统采集引擎（同时服务 CLI 单次快照与长期后台记录）
pub struct RadarEngine {
    sys: System,
    pdh: Option<PdhSampler>,
    pid_tracker: FastPidTracker,
    sched_probe: SchedulerProbe,
    ui_probe: ForegroundUiProbe,
    /// PID -> (sysinfo_start_time_secs, exact_creation_time_100ns)
    creation_cache: HashMap<u32, (u64, u64)>,
    /// PID -> (read_bytes_total, write_bytes_total)
    disk_cache: HashMap<u32, (u64, u64)>,
    last_refresh: Instant,
    logical_cores: usize,
    tick_index: u64,
    prev_conhost_count: u32,
}

impl RadarEngine {
    pub fn new(enable_scheduler_probe: bool) -> Self {
        let mut sys = System::new();
        let kind = Self::process_refresh_kind();
        sys.refresh_cpu_usage();
        sys.refresh_memory();
        sys.refresh_processes_specifics(ProcessesToUpdate::All, true, kind);

        let logical_cores = sys.cpus().len().max(1);
        let pdh = PdhSampler::new().ok();
        let pid_tracker = FastPidTracker::new();
        let sched_probe = if enable_scheduler_probe {
            SchedulerProbe::start()
        } else {
            SchedulerProbe::disabled()
        };
        let ui_probe = ForegroundUiProbe::new();

        let mut engine = Self {
            sys,
            pdh,
            pid_tracker,
            sched_probe,
            ui_probe,
            creation_cache: HashMap::new(),
            disk_cache: HashMap::new(),
            last_refresh: Instant::now(),
            logical_cores,
            tick_index: 0,
            prev_conhost_count: 0,
        };

        // 初始化基线缓存
        engine.seed_caches();
        engine
    }

    fn process_refresh_kind() -> ProcessRefreshKind {
        ProcessRefreshKind::nothing()
            .with_cpu()
            .with_memory()
            .with_disk_usage()
            .with_cmd(UpdateKind::OnlyIfNotSet)
            .with_cwd(UpdateKind::OnlyIfNotSet)
            .with_exe(UpdateKind::OnlyIfNotSet)
    }

    fn seed_caches(&mut self) {
        let now_disk = &mut self.disk_cache;
        now_disk.clear();
        for (pid, proc_info) in self.sys.processes() {
            let pid_u32 = pid.as_u32();
            let du = proc_info.disk_usage();
            now_disk.insert(pid_u32, (du.total_read_bytes, du.total_written_bytes));
            let st = proc_info.start_time();
            if let Some(ft) = get_process_creation_time_100ns(pid_u32) {
                self.creation_cache.insert(pid_u32, (st, ft));
            }
        }
        let _ = self.pid_tracker.poll();
    }

    pub fn logical_cores(&self) -> usize {
        self.logical_cores
    }

    /// 供短间隔（250ms）调用，捕获 1s 采样之间一闪而过的短命进程
    pub fn poll_short_lived_pids(&mut self) -> Vec<(u32, String)> {
        self.pid_tracker.poll()
    }

    /// 预热一次 CPU 采样（用于 CLI 单次命令获取准确瞬时值）
    pub fn warm_up(&mut self, wait_ms: u64) {
        std::thread::sleep(Duration::from_millis(wait_ms));
        self.sys.refresh_cpu_usage();
        self.sys.refresh_processes_specifics(
            ProcessesToUpdate::All,
            true,
            Self::process_refresh_kind(),
        );
        let _ = self.pdh.as_mut().map(|p| p.collect());
        let _ = self.pid_tracker.poll();
        self.last_refresh = Instant::now();
    }

    /// 采集当前全部进程快照列表（带精确 100ns 创建时间与 IO 速率）
    pub fn collect_process_briefs(&mut self) -> (Vec<ProcessBrief>, HashMap<u32, DiskIoRate>) {
        let elapsed = self.last_refresh.elapsed().as_secs_f64().max(0.1);
        self.last_refresh = Instant::now();

        self.sys.refresh_cpu_usage();
        self.sys.refresh_memory();
        self.sys.refresh_processes_specifics(
            ProcessesToUpdate::All,
            true,
            Self::process_refresh_kind(),
        );

        let mut alive_pids = std::collections::HashSet::with_capacity(self.sys.processes().len());
        let mut io_rates = HashMap::new();
        let mut briefs = Vec::with_capacity(self.sys.processes().len());

        let cores = self.logical_cores as f32;

        for (pid, p) in self.sys.processes() {
            let pid_u32 = pid.as_u32();
            alive_pids.insert(pid_u32);

            let start_secs = p.start_time();
            let create_ticks = match self.creation_cache.get(&pid_u32) {
                Some(&(cached_st, ft)) if cached_st == start_secs => ft,
                _ => {
                    let ft = get_process_creation_time_100ns(pid_u32).unwrap_or(0);
                    self.creation_cache.insert(pid_u32, (start_secs, ft));
                    ft
                }
            };

            let du = p.disk_usage();
            let (read_bps, write_bps) =
                if let Some(&(prev_r, prev_w)) = self.disk_cache.get(&pid_u32) {
                    let dr = du.total_read_bytes.saturating_sub(prev_r);
                    let dw = du.total_written_bytes.saturating_sub(prev_w);
                    (dr as f64 / elapsed, dw as f64 / elapsed)
                } else {
                    (
                        du.read_bytes as f64 / elapsed,
                        du.written_bytes as f64 / elapsed,
                    )
                };
            self.disk_cache
                .insert(pid_u32, (du.total_read_bytes, du.total_written_bytes));
            io_rates.insert(
                pid_u32,
                DiskIoRate {
                    read_bps,
                    write_bps,
                },
            );

            let cpu_core_pct = p.cpu_usage();
            let cpu_machine_pct = cpu_core_pct / cores;
            let raw_cmd = p
                .cmd()
                .iter()
                .map(|s| s.to_string_lossy().into_owned())
                .collect::<Vec<_>>()
                .join(" ");
            let cmd = redact_cmdline(&raw_cmd);
            let cwd = p.cwd().map(|d| d.to_string_lossy().into_owned());
            let exe = p.exe().map(|e| e.to_string_lossy().into_owned());

            briefs.push(ProcessBrief {
                pid: pid_u32,
                ppid: p.parent().map(|pp| pp.as_u32()).unwrap_or(0),
                create_ticks,
                start_secs,
                name: p.name().to_string_lossy().into_owned(),
                exe,
                cwd,
                cmd,
                memory_mb: p.memory() as f64 / (1024.0 * 1024.0),
                virtual_memory_mb: p.virtual_memory() as f64 / (1024.0 * 1024.0),
                cpu_core_pct,
                cpu_machine_pct,
                disk_read_bps: read_bps,
                disk_write_bps: write_bps,
            });
        }

        // 清理已退出 PID 的缓存，避免内存泄漏
        self.creation_cache.retain(|k, _| alive_pids.contains(k));
        self.disk_cache.retain(|k, _| alive_pids.contains(k));

        (briefs, io_rates)
    }

    /// 采集一次系统级 MetricTick（供 recorder 1Hz 落盘与实时评分）
    pub fn sample_tick(
        &mut self,
        spawn_events: &[(u32, String)],
    ) -> (MetricTick, Vec<ProcessBrief>, AgentAnalysis) {
        self.tick_index += 1;
        let (procs, _) = self.collect_process_briefs();

        let pdh_vals = self.pdh.as_mut().map(|p| p.collect()).unwrap_or_default();
        let perf = get_performance_info();
        let sched_jitter_ms = self.sched_probe.drain_max_jitter_ms();
        let (fg_ui_latency_ms, fg_pid, evidence, probe) = self.ui_probe.probe();

        let cpu_total_pct = self.sys.global_cpu_usage();
        let cpu_max_core_pct = self
            .sys
            .cpus()
            .iter()
            .map(|c| c.cpu_usage())
            .fold(0.0_f32, f32::max);

        let ram_total_gb = self.sys.total_memory() as f64 / (1024.0 * 1024.0 * 1024.0);
        let ram_used_gb = self.sys.used_memory() as f64 / (1024.0 * 1024.0 * 1024.0);
        let ram_used_pct = if ram_total_gb > 0.0 {
            (ram_used_gb / ram_total_gb) * 100.0
        } else {
            0.0
        };

        let (commit_used_gb, commit_limit_gb, commit_pct) = if let Some(pi) = perf {
            let page = pi.page_size as f64;
            let used = (pi.commit_total as f64 * page) / (1024.0 * 1024.0 * 1024.0);
            let limit = (pi.commit_limit as f64 * page) / (1024.0 * 1024.0 * 1024.0);
            let pct = if limit > 0.0 {
                used / limit * 100.0
            } else {
                0.0
            };
            (used, limit, pct)
        } else {
            (0.0, 0.0, 0.0)
        };

        // 统计 conhost、Defender 与语言服务/Agent 关键内存
        let mut conhost_count = 0u32;
        let mut rg_count = 0u32;
        let mut defender_cpu_pct = 0.0f32;
        let mut antigravity_ram_mb = 0.0f64;
        let mut lang_server_ram_mb = 0.0f64;
        let mut codex_ram_mb = 0.0f64;

        for p in &procs {
            let lower = p.name.to_ascii_lowercase();
            if lower == "conhost.exe" {
                conhost_count += 1;
            } else if lower == "rg.exe" {
                rg_count += 1;
            } else if lower == "msmpeng.exe" {
                defender_cpu_pct += p.cpu_machine_pct;
            } else if lower == "language_server.exe" || lower == "language_server_windows_x64.exe" {
                lang_server_ram_mb += p.memory_mb;
            } else if lower == "antigravity.exe" {
                antigravity_ram_mb += p.memory_mb;
            } else if lower == "codex.exe" {
                codex_ram_mb += p.memory_mb;
            }
        }

        let conhost_delta = if self.tick_index == 1 {
            0
        } else {
            conhost_count as i32 - self.prev_conhost_count as i32
        };
        self.prev_conhost_count = conhost_count;

        let spawns_per_sec = spawn_events.len() as u32;
        let mut spawn_counts: HashMap<String, u32> = HashMap::new();
        for (_, exe_name) in spawn_events {
            *spawn_counts.entry(exe_name.clone()).or_insert(0) += 1;
        }
        let mut top_spawns: Vec<(String, u32)> = spawn_counts.into_iter().collect();
        top_spawns.sort_by_key(|x| std::cmp::Reverse(x.1));
        top_spawns.truncate(5);

        let agent_analysis = agents::analyze_fast(&procs);
        let own = procs.iter().find(|p| p.pid == std::process::id());
        let foreground = fg_pid.and_then(|pid| procs.iter().find(|p| p.pid == pid));
        let fg_process = foreground.map(|p| p.name.clone());
        let sys_metrics = SystemMetrics {
            cpu_total_pct,
            cpu_max_core_pct,
            cpu_kernel_pct: pdh_vals.cpu_kernel_pct,
            dpc_pct: pdh_vals.dpc_pct,
            interrupt_pct: pdh_vals.interrupt_pct,
            processor_perf_pct: pdh_vals.processor_perf_pct,
            processor_queue_len: pdh_vals.processor_queue_len,
            ram_used_gb,
            ram_total_gb,
            ram_used_pct,
            commit_used_gb,
            commit_limit_gb,
            commit_pct,
            hard_page_faults_per_sec: pdh_vals.hard_page_faults_per_sec,
            disk_avg_latency_ms: pdh_vals.disk_avg_latency_ms,
            disk_queue_len: pdh_vals.disk_queue_len,
            disk_bytes_per_sec: pdh_vals.disk_bytes_per_sec,
            gpu_util_pct: pdh_vals.gpu_util_pct,
            sched_jitter_ms,
            fg_ui_latency_ms,
            fg_pid,
            fg_title: None,
            fg_probe: Some(probe.into()),
            scene: Some(scene::classify(fg_process.as_deref(), Some(probe)).to_string()),
            fg_process,
            ui_evidence: evidence,
            fg_cpu_core_pct: foreground.map(|p| p.cpu_core_pct),
            fg_io_mib_s: foreground.map(|p| (p.disk_read_bps + p.disk_write_bps) / 1048576.),
            recorder_cpu_pct: own.map(|p| p.cpu_machine_pct),
            recorder_ws_mb: own.map(|p| p.memory_mb),
            sample_ms: None,
            recorder_handles: win32::own_handles(),
        };

        let mut tick = MetricTick {
            ts: Utc::now().to_rfc3339(),
            tick: self.tick_index,
            stutter_score: 0.,
            pressure_score: None,
            interaction_score: None,
            commit_headroom_gb: None,
            commit_growth_mb_s: None,
            pressure_secs: None,
            dominant_cause: String::new(),
            cause_breakdown: vec![],
            metrics: sys_metrics,
            process_count: procs.len() as u32,
            spawns_per_sec,
            top_spawns,
            conhost_count,
            rg_count,
            defender_cpu_pct,
            antigravity_ram_mb,
            lang_server_ram_mb,
            codex_ram_mb,
            duplicate_mcp_instances: agent_analysis
                .duplicate_mcps
                .iter()
                .map(|g| g.instance_count.saturating_sub(1))
                .sum(),
            orphan_count: agent_analysis.orphans.len() as u32,
        };

        assess(&mut tick, conhost_delta);
        (tick, procs, agent_analysis)
    }

    /// 采集一次完整快照（含端口归属、Agent 森林、孤儿与重复 MCP）
    pub fn capture_full_snapshot(&mut self, spawn_events: &[(u32, String)]) -> FullSnapshot {
        let (tick, procs, _) = self.sample_tick(spawn_events);
        Self::snapshot_from(tick, procs, self.logical_cores)
    }

    pub fn snapshot_from(
        tick: MetricTick,
        procs: Vec<ProcessBrief>,
        logical_cores: usize,
    ) -> FullSnapshot {
        let port_report = scan_ports(&procs);
        let listening_pids: Vec<u32> = port_report.entries.iter().map(|e| e.pid).collect();
        let agents = analyze_agents(&procs, &listening_pids);
        let total_mem_gb = tick.metrics.ram_total_gb;

        let mut top_cpu = procs.clone();
        top_cpu.sort_by(|a, b| {
            b.cpu_core_pct
                .partial_cmp(&a.cpu_core_pct)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        top_cpu.truncate(12);

        let mut top_mem = procs.clone();
        top_mem.sort_by(|a, b| {
            b.memory_mb
                .partial_cmp(&a.memory_mb)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        top_mem.truncate(12);

        let mut top_io = procs;
        top_io.sort_by(|a, b| {
            (b.disk_read_bps + b.disk_write_bps)
                .partial_cmp(&(a.disk_read_bps + a.disk_write_bps))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        top_io.truncate(10);

        FullSnapshot {
            ts: tick.ts.clone(),
            logical_cores,
            total_ram_gb: total_mem_gb,
            tick,
            ports: port_report,
            agents,
            top_cpu,
            top_mem,
            top_io,
        }
    }
}
