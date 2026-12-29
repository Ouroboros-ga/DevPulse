use crate::models::{CauseContribution, MetricTick};

pub struct StutterInputs {
    pub cpu_total_pct: f32,
    pub cpu_max_core_pct: f32,
    pub cpu_kernel_pct: Option<f64>,
    pub dpc_pct: Option<f64>,
    pub interrupt_pct: Option<f64>,
    pub processor_perf_pct: Option<f64>,
    pub disk_avg_latency_ms: Option<f64>,
    pub disk_queue_len: Option<f64>,
    pub hard_page_faults_per_sec: Option<f64>,
    pub commit_pct: f64,
    pub spawns_per_sec: u32,
    pub defender_cpu_pct: f32,
    pub sched_jitter_ms: f64,
    pub headroom: Option<f64>,
    pub gpu_3d_pct: Option<f64>,
    pub processor_queue_len: Option<f64>,
    pub ram_used_pct: f64,
    pub conhost_count: u32,
    pub conhost_delta: i32,
}

/// 计算资源压力，与前台响应独立
pub fn compute_pressure(inp: &StutterInputs) -> (f32, String, Vec<CauseContribution>) {
    let mut causes = Vec::new();

    // 1. 调度抖动（高优先级线程睡 10ms 实际多睡了多久）
    if inp.sched_jitter_ms >= 8.0 {
        let pts = (((inp.sched_jitter_ms - 8.0) / 35.0) * 30.0).clamp(0.0, 30.0) as f32;
        if pts >= 1.0 {
            causes.push(CauseContribution {
                cause: "scheduler_jitter".to_string(),
                points: pts,
                detail: format!("线程调度抖动 {:.1} ms", inp.sched_jitter_ms),
            });
        }
    }

    if inp.cpu_total_pct >= 70. {
        causes.push(CauseContribution {
            cause: "machine_cpu".into(),
            points: ((inp.cpu_total_pct - 60.) * 0.9).min(35.),
            detail: format!("整机 CPU {:.1}%", inp.cpu_total_pct),
        });
    }

    // 3. 磁盘延迟与队列（多 Agent 同时 install/build/git 常见主因）
    let disk_lat = inp.disk_avg_latency_ms.unwrap_or(0.0);
    let disk_q = inp.disk_queue_len.unwrap_or(0.0);
    if disk_lat >= 8.0 || disk_q >= 2.0 {
        let lat_pts = ((disk_lat / 50.0) * 22.0).clamp(0.0, 22.0);
        let q_pts = ((disk_q / 6.0) * 14.0).clamp(0.0, 14.0);
        let pts = (lat_pts + q_pts).min(28.0) as f32;
        if pts >= 1.0 {
            causes.push(CauseContribution {
                cause: "disk_queue_stall".to_string(),
                points: pts,
                detail: format!("磁盘平均延迟 {:.1} ms / 队列深度 {:.1}", disk_lat, disk_q),
            });
        }
    }

    // 4. 短命进程风暴
    if inp.spawns_per_sec >= 10 || inp.conhost_delta >= 6 {
        let pts = (((inp.spawns_per_sec as f32 - 4.0) / 20.0) * 22.0).clamp(0.0, 22.0)
            + (inp.conhost_delta.max(0) as f32 * 1.5).min(6.0);
        let pts = pts.min(24.0);
        if pts >= 1.0 {
            causes.push(CauseContribution {
                cause: "process_spawn_storm".to_string(),
                points: pts,
                detail: format!(
                    "本窗口观测到新建 {} 个进程（conhost 增量 {:+}）",
                    inp.spawns_per_sec, inp.conhost_delta
                ),
            });
        }
    }

    // 5. Defender 实时扫描压力
    if inp.defender_cpu_pct >= 5.0 {
        let pts = (((inp.defender_cpu_pct - 4.0) / 30.0) * 20.0).clamp(0.0, 20.0);
        causes.push(CauseContribution {
            cause: "defender_scan_tax".to_string(),
            points: pts,
            detail: format!(
                "MsMpEng.exe (Defender) 占整机 CPU {:.1}%",
                inp.defender_cpu_pct
            ),
        });
    }

    // Pages Input/sec counts pages, not faults. High commit alone does not imply thrashing.
    let pages = inp.hard_page_faults_per_sec.unwrap_or(0.);
    let free = inp.headroom;
    let reserve = free.map_or(0., |g| ((2. - g) * 18.).clamp(0., 32.));
    let ratio = ((inp.commit_pct - 90.) * 2.).clamp(0., 20.);
    let io = ((pages - 200.) / 250.).clamp(0., 10.);
    let pts = (reserve.max(ratio) + io).min(40.) as f32;
    if pts >= 1. {
        causes.push(CauseContribution {
            cause: if reserve.max(ratio) >= 1. {
                "commit_pressure"
            } else {
                "page_input"
            }
            .into(),
            points: pts,
            detail: format!("提交 {:.1}% / 读入 {:.0} 页每秒", inp.commit_pct, pages),
        });
    }

    // 7. 单核打满（即使整机 CPU 很低）
    if inp.cpu_max_core_pct >= 92.0 {
        let pts = if inp.cpu_total_pct < 50.0 { 14.0 } else { 10.0 };
        causes.push(CauseContribution {
            cause: "single_core_saturation".to_string(),
            points: pts,
            detail: format!(
                "单核最高 {:.0}%（整机 {:.1}%）",
                inp.cpu_max_core_pct, inp.cpu_total_pct
            ),
        });
    }

    // 8. 内核态 / DPC / 中断延迟
    let dpc = inp.dpc_pct.unwrap_or(0.0);
    let intr = inp.interrupt_pct.unwrap_or(0.0);
    let kern = inp.cpu_kernel_pct.unwrap_or(0.0);
    if dpc >= 2.0 || intr >= 2.0 || kern >= 25.0 {
        let pts = (dpc * 3.0 + intr * 3.0 + ((kern - 20.0).max(0.0) * 0.4)).clamp(0.0, 22.0) as f32;
        if pts >= 1.0 {
            causes.push(CauseContribution {
                cause: "kernel_dpc_latency".to_string(),
                points: pts,
                detail: format!("内核态 {:.1}% / DPC {:.1}% / 中断 {:.1}%", kern, dpc, intr),
            });
        }
    }

    // 9. GPU 3D/合成压力
    if let Some(gpu) = inp.gpu_3d_pct {
        if gpu >= 70.0 {
            let pts = (((gpu - 65.0) / 35.0) * 14.0).clamp(0.0, 14.0) as f32;
            causes.push(CauseContribution {
                cause: "gpu_dwm_pressure".to_string(),
                points: pts,
                detail: format!("GPU 3D/合成占用 {:.1}%", gpu),
            });
        }
    }

    // 10. CPU 降频（散热/功耗墙）
    if let Some(perf) = inp.processor_perf_pct {
        if perf > 5.0 && perf < 75.0 && inp.cpu_total_pct >= 20.0 {
            let pts = (((75.0 - perf) / 35.0) * 12.0).clamp(0.0, 12.0) as f32;
            causes.push(CauseContribution {
                cause: "cpu_thermal_throttle".to_string(),
                points: pts,
                detail: format!("CPU 性能频率比仅 {:.0}%", perf),
            });
        }
    }

    causes.sort_by(|a, b| {
        b.points
            .partial_cmp(&a.points)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let total: f32 = causes
        .iter()
        .map(|c| c.points)
        .fold(0_f32, |sum, v| sum + v)
        .clamp(0.0, 100.0);
    let dominant = causes
        .first()
        .map(|c| c.cause.clone())
        .unwrap_or_else(|| "smooth".to_string());

    (total, dominant, causes)
}

pub const SLOW_MS: f64 = 50.;

pub fn slow_ms(t: &MetricTick) -> Option<f64> {
    match t.metrics.fg_probe.as_deref() {
        Some("timeout") => Some(250.), // threshold lower bound, never stored as a measured RTT
        Some("ok") | None => t.metrics.fg_ui_latency_ms,
        _ => None,
    }
}

// Single scoring path for live samples and historical replay.
pub fn assess(t: &mut MetricTick, delta: i32) {
    let m = &t.metrics;
    let headroom = (m.commit_limit_gb > 0.).then(|| (m.commit_limit_gb - m.commit_used_gb).max(0.));
    t.commit_headroom_gb = headroom;
    let inputs = StutterInputs {
        cpu_total_pct: m.cpu_total_pct,
        cpu_max_core_pct: m.cpu_max_core_pct,
        cpu_kernel_pct: m.cpu_kernel_pct,
        dpc_pct: m.dpc_pct,
        interrupt_pct: m.interrupt_pct,
        processor_perf_pct: m.processor_perf_pct,
        disk_avg_latency_ms: m.disk_avg_latency_ms,
        disk_queue_len: m.disk_queue_len,
        hard_page_faults_per_sec: m.hard_page_faults_per_sec,
        commit_pct: m.commit_pct,
        spawns_per_sec: t.spawns_per_sec,
        defender_cpu_pct: t.defender_cpu_pct,
        sched_jitter_ms: m.sched_jitter_ms,
        headroom,
        gpu_3d_pct: m.gpu_util_pct,
        processor_queue_len: m.processor_queue_len,
        ram_used_pct: m.ram_used_pct,
        conhost_count: t.conhost_count,
        conhost_delta: delta,
    };
    let (pressure, cause, parts) = compute_pressure(&inputs);
    t.pressure_score = Some(pressure);
    t.dominant_cause = cause;
    t.cause_breakdown = parts;
    t.interaction_score = slow_ms(t).map(|ms| ((ms - 10.) / 2.4).clamp(0., 100.) as f32);
    // Kept for old readers. An unavailable probe has no interaction_score.
    t.stutter_score = t.interaction_score.unwrap_or_default();
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base_idle() -> StutterInputs {
        StutterInputs {
            cpu_total_pct: 8.0,
            cpu_max_core_pct: 35.0,
            cpu_kernel_pct: Some(3.0),
            dpc_pct: Some(0.3),
            interrupt_pct: Some(0.2),
            processor_perf_pct: Some(115.0),
            disk_avg_latency_ms: Some(0.5),
            disk_queue_len: Some(0.0),
            hard_page_faults_per_sec: Some(10.0),
            commit_pct: 45.0,
            spawns_per_sec: 1,
            defender_cpu_pct: 0.5,
            sched_jitter_ms: 1.5,
            headroom: Some(8.0),
            gpu_3d_pct: Some(10.0),
            processor_queue_len: Some(0.0),
            ram_used_pct: 50.0,
            conhost_count: 15,
            conhost_delta: 0,
        }
    }

    #[test]
    fn idle_machine_has_zero_stutter() {
        let (score, cause, _) = compute_pressure(&base_idle());
        assert!(score < 5.0);
        assert_eq!(cause, "smooth");
    }

    #[test]
    fn disk_stall_and_spawn_storm_spike_score() {
        let mut inp = base_idle();
        inp.disk_avg_latency_ms = Some(60.0);
        inp.disk_queue_len = Some(6.0);
        inp.spawns_per_sec = 22;
        inp.defender_cpu_pct = 20.0;
        let (score, cause, breakdown) = compute_pressure(&inp);
        assert!(score >= 50.0);
        assert_eq!(cause, "disk_queue_stall");
        assert!(breakdown.len() >= 3);
    }
}
