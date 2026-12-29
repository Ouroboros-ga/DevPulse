use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy)]
pub struct DiskIoRate {
    pub read_bps: f64,
    pub write_bps: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProcessBrief {
    pub pid: u32,
    pub ppid: u32,
    /// Windows FILETIME 100ns 创建时间戳，用于防止 PID 复用误判
    pub create_ticks: u64,
    pub start_secs: u64,
    pub name: String,
    pub exe: Option<String>,
    pub cwd: Option<String>,
    pub cmd: String,
    pub memory_mb: f64,
    pub virtual_memory_mb: f64,
    /// 100% = 1 个逻辑核心
    pub cpu_core_pct: f32,
    /// 100% = 整机所有逻辑核心
    pub cpu_machine_pct: f32,
    pub disk_read_bps: f64,
    pub disk_write_bps: f64,
}

impl ProcessBrief {
    pub fn safe_token(&self) -> String {
        format!("{}@{}", self.pid, self.create_ticks)
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct UiEvidence {
    pub tid: u32,
    pub elapsed_ms: f64,
    pub cpu_ms: Option<f64>,
    pub switched: bool,
    pub sample_ms: Option<f64>,
    pub io_pending: Option<bool>,
    pub wait: Option<String>,
    pub owner_pid: Option<u32>,
    pub cycle: Option<bool>,
    pub dwm_missed: Option<u64>,
    pub dwm_dropped: Option<u64>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SystemMetrics {
    pub cpu_total_pct: f32,
    pub cpu_max_core_pct: f32,
    pub cpu_kernel_pct: Option<f64>,
    pub dpc_pct: Option<f64>,
    pub interrupt_pct: Option<f64>,
    pub processor_perf_pct: Option<f64>,
    pub processor_queue_len: Option<f64>,
    pub ram_used_gb: f64,
    pub ram_total_gb: f64,
    pub ram_used_pct: f64,
    pub commit_used_gb: f64,
    pub commit_limit_gb: f64,
    pub commit_pct: f64,
    pub hard_page_faults_per_sec: Option<f64>,
    pub disk_avg_latency_ms: Option<f64>,
    pub disk_queue_len: Option<f64>,
    pub disk_bytes_per_sec: Option<f64>,
    pub gpu_util_pct: Option<f64>,
    pub sched_jitter_ms: f64,
    pub fg_ui_latency_ms: Option<f64>,
    pub fg_pid: Option<u32>,
    pub fg_title: Option<String>,
    pub fg_process: Option<String>,
    pub fg_probe: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ui_evidence: Option<UiEvidence>,
    pub scene: Option<String>,
    pub fg_cpu_core_pct: Option<f32>,
    pub fg_io_mib_s: Option<f64>,
    pub recorder_cpu_pct: Option<f32>,
    pub recorder_ws_mb: Option<f64>,
    pub sample_ms: Option<f64>,
    pub recorder_handles: Option<u32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CauseContribution {
    pub cause: String,
    pub points: f32,
    pub detail: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct MetricTick {
    pub ts: String,
    pub tick: u64,
    pub pressure_score: Option<f32>,
    pub interaction_score: Option<f32>,
    pub commit_headroom_gb: Option<f64>,
    pub commit_growth_mb_s: Option<f64>,
    pub pressure_secs: Option<f64>,
    pub stutter_score: f32,
    pub dominant_cause: String,
    pub cause_breakdown: Vec<CauseContribution>,
    pub metrics: SystemMetrics,
    pub process_count: u32,
    pub spawns_per_sec: u32,
    pub top_spawns: Vec<(String, u32)>,
    pub conhost_count: u32,
    pub rg_count: u32,
    pub defender_cpu_pct: f32,
    pub antigravity_ram_mb: f64,
    pub lang_server_ram_mb: f64,
    pub codex_ram_mb: f64,
    pub duplicate_mcp_instances: u32,
    pub orphan_count: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProjectAttribution {
    pub project_name: Option<String>,
    pub project_root: Option<String>,
    pub git_branch: Option<String>,
    pub is_worktree: bool,
    pub runtime: String,
    pub framework: Option<String>,
    pub launch_hint: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PortEntry {
    pub proto: String,
    pub local_addr: String,
    pub port: u16,
    pub pid: u32,
    pub create_ticks: u64,
    pub process_name: String,
    pub memory_mb: f64,
    pub cpu_core_pct: f32,
    pub established_conns: u32,
    pub project: ProjectAttribution,
    pub cmd_short: String,
    pub is_dev_port: bool,
    pub safe_token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ExcludedPortRange {
    pub proto: String,
    pub start: u16,
    pub end: u16,
    pub administered: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PortConflict {
    pub port: u16,
    pub kind: String,
    pub severity: String,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PortReport {
    pub entries: Vec<PortEntry>,
    pub excluded_ranges: Vec<ExcludedPortRange>,
    pub conflicts: Vec<PortConflict>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ProcessRole {
    AgentHost,
    IdeLanguageServer,
    McpServer,
    AgentTaskShell,
    DevServer,
    SearchIndexer,
    TerminalWrapper,
    ContainerInfra,
    WindowsAmplifier,
    Other,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentSessionSummary {
    pub agent_kind: String,
    pub root_pid: u32,
    pub root_create_ticks: u64,
    pub label: String,
    pub total_processes: u32,
    pub conhost_count: u32,
    pub mcp_chain_count: u32,
    pub total_memory_mb: f64,
    pub total_cpu_core_pct: f32,
    pub total_cpu_machine_pct: f32,
    pub total_disk_bps: f64,
    pub language_server_ram_mb: f64,
    pub project_root: Option<String>,
    pub git_branch: Option<String>,
    pub child_role_counts: Vec<(String, u32)>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DuplicateMcpGroup {
    pub agent_kind: String,
    pub agent_root_pid: u32,
    pub signature: String,
    pub instance_count: u32,
    pub total_processes: u32,
    pub total_memory_mb: f64,
    pub pids: Vec<u32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrphanCandidate {
    pub pid: u32,
    pub ppid: u32,
    pub create_ticks: u64,
    pub name: String,
    pub memory_mb: f64,
    pub cpu_core_pct: f32,
    pub score: f32,
    pub reasons: Vec<String>,
    pub cmd_short: String,
    pub safe_token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BloatAlert {
    pub severity: String,
    pub category: String,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentAnalysis {
    pub sessions: Vec<AgentSessionSummary>,
    pub duplicate_mcps: Vec<DuplicateMcpGroup>,
    pub orphans: Vec<OrphanCandidate>,
    pub bloat_alerts: Vec<BloatAlert>,
    pub total_conhost: u32,
    pub total_rg: u32,
    pub defender_cpu_pct: f32,
    pub defender_ram_mb: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FullSnapshot {
    pub ts: String,
    pub logical_cores: usize,
    pub total_ram_gb: f64,
    pub tick: MetricTick,
    pub ports: PortReport,
    pub agents: AgentAnalysis,
    pub top_cpu: Vec<ProcessBrief>,
    pub top_mem: Vec<ProcessBrief>,
    pub top_io: Vec<ProcessBrief>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ForensicEvent {
    pub id: String,
    pub ts: String,
    /// "manual_hotkey" | "manual_cli" | "auto_stutter"
    pub trigger: String,
    pub note: String,
    pub stutter_score: f32,
    pub dominant_cause: String,
    pub cause_breakdown: Vec<CauseContribution>,
    pub current_tick: MetricTick,
    pub recent_ticks: Vec<MetricTick>,
    #[serde(default)]
    pub following_ticks: Vec<MetricTick>,
    pub start_ts: Option<String>,
    pub end_ts: Option<String>,
    pub slow_samples: Option<usize>,
    pub top_cpu: Vec<ProcessBrief>,
    pub top_io: Vec<ProcessBrief>,
    pub top_spawns_window: Vec<(String, u32)>,
    pub active_sessions: Vec<AgentSessionSummary>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DoctorCheckItem {
    pub id: String,
    pub title: String,
    /// "ok" | "warn" | "critical"
    pub status: String,
    pub detail: String,
    pub recommendation: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DoctorReport {
    pub ts: String,
    pub os_info: String,
    pub cpu_cores: usize,
    pub total_ram_gb: f64,
    pub powershell_profile_ms: Option<u64>,
    pub powershell_noprofile_ms: Option<u64>,
    pub checks: Vec<DoctorCheckItem>,
}
