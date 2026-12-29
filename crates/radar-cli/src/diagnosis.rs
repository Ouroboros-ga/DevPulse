//! Evidence for a peak is always taken at that peak. Neighboring activity
//! is reported separately and never used to assign a process as the culprit.
use crate::{detect::millis, system_events::Signal};
use radar_core::{
    models::{MetricTick, UiEvidence},
    scene::classify,
    stutter::{slow_ms, SLOW_MS},
};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

#[derive(Default, Serialize)]
pub struct Counts {
    samples: usize,
    valid: usize,
    slow: usize,
    timeouts: usize,
    pressure: usize,
    low: usize,
    quiet: usize,
}
struct Frame {
    time: i64,
    pressure: f32,
    slow: bool,
    cpu: f32,
    disk: Option<f64>,
    jitter: f64,
    free: Option<f64>,
    app: Option<String>,
}
#[derive(Default)]
pub struct Review {
    frames: Vec<Frame>,
    scenes: BTreeMap<&'static str, Counts>,
    apps: BTreeMap<String, Counts>,
    pub foreground: HashMap<(i64, u32), (f32, f64)>,
    gaps: Vec<(i64, i64, Option<f64>)>,
}

pub fn application(t: &MetricTick, map: &HashMap<u32, (u64, String)>) -> Option<String> {
    t.metrics
        .fg_process
        .clone()
        .or_else(|| {
            t.metrics
                .fg_pid
                .and_then(|p| map.get(&p))
                .map(|x| x.1.clone())
        })
        .filter(|s| !s.is_empty())
}
pub fn scene(t: &MetricTick, app: Option<&str>) -> &'static str {
    classify(app, t.metrics.fg_probe.as_deref())
}
/// Low aggregate pressure may still conceal a saturated core or a short disk stall.
pub fn quiet(t: &MetricTick, threshold: f32) -> bool {
    let m = &t.metrics;
    t.pressure_score.is_some_and(|x| x < threshold)
        && m.cpu_total_pct < 50.
        && m.cpu_max_core_pct < 92.
        && m.disk_avg_latency_ms.is_some_and(|x| x < 8.)
        && m.disk_queue_len.is_some_and(|x| x < 2.)
        && t.commit_headroom_gb.is_some_and(|x| x >= 1.)
        && m.commit_pct < 95.
        && m.sched_jitter_ms < 8.
}
impl Review {
    pub fn observe(&mut self, t: &MetricTick, app: Option<String>, threshold: f32) {
        let now = millis(t);
        if let Some(last) = self.frames.last() {
            if !(0..=10000).contains(&(now - last.time)) {
                self.gaps.push((last.time, now, t.metrics.sample_ms));
            }
        }
        let ui = slow_ms(t);
        let slow = ui.is_some_and(|ms| ms >= SLOW_MS);
        let pressure = t.pressure_score.unwrap_or_default();
        let m = &t.metrics;
        let label = scene(t, app.as_deref());
        for c in [
            self.scenes.entry(label).or_default(),
            self.apps
                .entry(app.clone().unwrap_or_else(|| label.to_string()))
                .or_default(),
        ] {
            c.samples += 1;
            c.valid += usize::from(ui.is_some());
            c.slow += usize::from(slow);
            c.timeouts += usize::from(m.fg_probe.as_deref() == Some("timeout"));
            c.pressure += usize::from(pressure >= threshold);
            c.low += usize::from(slow && pressure < threshold);
            c.quiet += usize::from(slow && quiet(t, threshold));
        }
        self.frames.push(Frame {
            time: now,
            pressure,
            slow,
            cpu: m.cpu_total_pct,
            disk: m.disk_avg_latency_ms,
            jitter: m.sched_jitter_ms,
            free: t.commit_headroom_gb,
            app: if slow { app } else { None },
        });
    }

    pub fn analyze(&mut self, segments: &mut [Value], signals: &[Signal], threshold: f32) -> Value {
        if self.gaps.iter().any(|(a, b, _)| b < a) {
            self.frames.sort_by_key(|f| f.time);
        }
        let mut categories = BTreeMap::new();
        let mut low = 0;
        let mut quiet_segments = 0;
        for row in segments {
            let center = row["epoch"].as_i64().unwrap();
            let start = row["start_ms"].as_i64().unwrap();
            let end = row["end_ms"].as_i64().unwrap();
            let related = related(signals, start, end, 5000);
            row["signals"] = json!(related);
            if row["kind"] != "slow_ui" && row["kind"] != "manual" {
                continue;
            }
            let idx = self.frames.partition_point(|f| f.time < center - 30_000);
            let window = &self.frames[idx..self
                .frames
                .partition_point(|f| f.time <= center + 30_000)
                .max(idx)];
            let nearby: std::collections::BTreeSet<_> = window
                .iter()
                .filter_map(|f| f.app.as_deref())
                .filter(|s| Some(*s) != row["app"].as_str())
                .collect();
            let mut context = vec![];
            for (phase, a, b) in [("前 5 秒", -5000, -1), ("峰值", 0, 0), ("后 5 秒", 1, 5000)]
            {
                let set: Vec<_> = window
                    .iter()
                    .filter(|f| (a..=b).contains(&(f.time - center)))
                    .collect();
                context.push(
                    json!({"phase":phase,"n":set.len(),"slow":set.iter().filter(|v|v.slow).count(),
                    "cpu":set.iter().map(|v|v.cpu).reduce(f32::max),
                    "max_pressure":set.iter().map(|v|v.pressure).reduce(f32::max),
                    "disk":set.iter().filter_map(|v|v.disk).reduce(f64::max),
                    "free":set.iter().filter_map(|v|v.free).reduce(f64::min),
                    "jitter":set.iter().map(|v|v.jitter).reduce(f64::max)}),
                );
            }
            let is_low = row["pressure"]
                .as_f64()
                .is_some_and(|v| v < f64::from(threshold));
            if row["kind"] == "slow_ui" {
                low += usize::from(is_low);
                quiet_segments += usize::from(row["quiet"] == true);
            }
            row["low_pressure"] = json!(is_low);
            if let Some((cpu, io)) = row["pid"]
                .as_u64()
                .and_then(|pid| self.foreground.get(&(center, pid as u32)))
            {
                if row["fg_cpu"].is_null() {
                    row["fg_cpu"] = json!(cpu);
                }
                if row["fg_io"].is_null() {
                    row["fg_io"] = json!(io);
                }
            }
            let since = window
                .iter()
                .any(|v| v.time.abs_diff(center) <= 5000 && v.pressure >= threshold);
            let (label, why, next) = diagnose(
                row,
                &related
                    .iter()
                    .copied()
                    .filter(|s| s.ms.abs_diff(center) <= 5000)
                    .collect::<Vec<_>>(),
                !nearby.is_empty(),
                since,
            );
            if row["kind"] == "slow_ui" {
                *categories.entry(label).or_insert(0usize) += 1;
            }
            row["diagnosis"] = json!({"label":label,"why":why,"next":next,"context":context,"other_apps":nearby,
                "pressure_within_5s":since,"missing_ui_thread":row["thread"].is_null()});
        }
        let gaps: Vec<_> = self
            .gaps
            .iter()
            .map(|(a, b, sampling)| {
                json!({"start_ms":a,"end_ms":b,"duration_ms":b-a,"sample_ms":sampling,
            "signals":related(signals,*a,*b,0)})
            })
            .collect();
        json!({"scenes":self.scenes,"apps":self.apps,"low_samples":self.scenes.values().map(|v|v.low).sum::<usize>(),
            "quiet_samples":self.scenes.values().map(|v|v.quiet).sum::<usize>(),"low_segments":low,
            "quiet_segments":quiet_segments,"categories":categories,"gap_evidence":gaps})
    }
}
fn related(signals: &[Signal], a: i64, b: i64, pad: i64) -> Vec<&Signal> {
    signals
        .iter()
        .filter(|s| (a - pad..=b + pad).contains(&s.ms))
        .collect()
}

fn diagnose(
    row: &Value,
    signals: &[&Signal],
    multi: bool,
    near_pressure: bool,
) -> (&'static str, String, &'static str) {
    let e: Option<UiEvidence> = serde_json::from_value(row["thread"].clone()).ok();
    if row["probe"] == "failed" || row["probe"] == "no_window" || row["ui_ms"].is_null() {
        return (
            "前台探针不可用",
            "该时刻没有有效的窗口响应读数。".into(),
            "查看附近样本及人工备注。",
        );
    }
    if row["ambiguous"].as_u64().unwrap_or(0) > 0 && row["ui_ms"] == 250.0 {
        return (
            "旧探针读数不确定",
            "旧版把超时与发送失败都记为 250 ms。".into(),
            "需用新版捕获等待链和探针状态。",
        );
    }
    if row["kind"] == "manual" && row["ui_ms"].as_f64().unwrap_or_default() < SLOW_MS {
        return (
            "手动打点",
            "打点当次未捕获明显的消息响应延迟。".into(),
            "查看打点之前的时间窗口。",
        );
    }
    if let Some(e) = e {
        if e.switched {
            return (
                "测量中切换前台",
                "发出消息和返回时的前台窗口不同。".into(),
                "在窗口稳定时再次观察。",
            );
        }
        if e.cycle == Some(true) {
            return (
                "UI 等待链成环",
                format!("线程 {} 的 Windows 等待链报告循环依赖。", e.tid),
                "检查锁获取顺序及同步调用链。",
            );
        }
        let blocked = e.wait.as_deref() == Some("阻塞，等待对象未知");
        if let Some(wait) = e
            .wait
            .filter(|w| w != "运行中" && w != "阻塞，等待对象未知")
        {
            let owner = e
                .owner_pid
                .map(|id| format!("，关联 PID {id}"))
                .unwrap_or_default();
            return (
                "UI 线程阻塞",
                format!("线程 {} 等待 {wait}{owner}。", e.tid),
                "检查等待链中的同步消息、锁或外部依赖。",
            );
        }
        if let Some(ms) = e
            .cpu_ms
            .filter(|ms| *ms >= 0.65 * e.elapsed_ms && e.elapsed_ms >= 50.)
        {
            return (
                "UI 线程忙",
                format!(
                    "探测 {:.1} ms 内，UI 线程累计使用约 {ms:.1} ms CPU。",
                    e.elapsed_ms
                ),
                "排查主线程上的同步计算、布局或渲染工作。",
            );
        }
        if e.io_pending == Some(true) {
            return (
                "UI 线程有未完成 I/O",
                "探测期间 Windows 报告了待完成 I/O，异步请求也可能出现此信号。".into(),
                "结合线程等待链核对文件、网络或设备访问。",
            );
        }
        if blocked {
            return (
                "UI 线程等待对象未知",
                format!(
                    "Windows 采样时线程 {} 处于阻塞状态，未能解析具体对象。",
                    e.tid
                ),
                "结合后续等待链和 I/O 记录排查，单次阻塞不代表死锁。",
            );
        }
        if e.dwm_missed.unwrap_or_default() > 0 || e.dwm_dropped.unwrap_or_default() > 0 {
            return (
                "桌面合成异常线索",
                format!(
                    "系统 DWM 计数增加，错过 {} 帧、丢弃 {} 帧。该读数覆盖整个桌面。",
                    e.dwm_missed.unwrap_or(0),
                    e.dwm_dropped.unwrap_or(0)
                ),
                "核对显示驱动和多窗口呈现情况。",
            );
        }
    }
    if let Some(s) = signals.first() {
        return (
            "同期系统事件",
            format!(
                "{} {} · {}，时间相近，尚不能确定因果。",
                s.provider, s.id, s.category
            ),
            "查看系统事件记录号并核对前后指标。",
        );
    }
    if row["low_pressure"] == false {
        return (
            "资源压力伴随",
            "峰值时资源压力达到阈值。".into(),
            "对照贡献项和前后 5 秒变化，确认压力是否先发生。",
        );
    }
    if row["fg_io"].as_f64().unwrap_or_default() >= 50. {
        return (
            "前台进程 I/O 活跃",
            format!(
                "同一 PID 的进程级 I/O 约 {:.1} MiB/s，不能证明 UI 线程在等磁盘。",
                row["fg_io"].as_f64().unwrap()
            ),
            "核对同步文件操作和 UI 等待状态。",
        );
    }
    if row["fg_cpu"].as_f64().unwrap_or_default() >= 90. {
        return (
            "前台进程 CPU 活跃",
            "整个前台进程占用接近或超过一个逻辑核，线程归属未确认。".into(),
            "重点复查 UI 线程 CPU 和后台计算。",
        );
    }
    if row["quiet"] != true || near_pressure {
        return (
            "邻近或局部压力",
            "综合分未达阈值，但单项指标、数据完整性或前后 5 秒不满足低负载条件。".into(),
            "先看单核、提交余量、磁盘队列和前后采样。",
        );
    }
    if multi {
        return (
            "多个应用先后变慢",
            "前后 30 秒内其他前台应用也有慢样本，尚无法定位共同原因。".into(),
            "对照桌面合成、显示驱动和前台切换时间。",
        );
    }
    (
        "原因未定",
        "窗口响应慢，当前证据不足以区分短时等待、应用内部繁忙和呈现延迟。".into(),
        "保留人工打点，结合 UI 线程和桌面合成记录复查。",
    )
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn quiet_requires_complete_metrics_and_headroom() {
        let mut t = MetricTick {
            pressure_score: Some(0.),
            commit_headroom_gb: Some(5.),
            ..Default::default()
        };
        t.metrics.disk_avg_latency_ms = Some(0.1);
        assert!(!quiet(&t, 28.));
        t.metrics.disk_queue_len = Some(0.);
        assert!(quiet(&t, 28.));
        t.metrics.cpu_max_core_pct = 95.;
        assert!(!quiet(&t, 28.));
        t.metrics.cpu_max_core_pct = 12.;
        t.commit_headroom_gb = Some(0.5);
        assert!(!quiet(&t, 28.));
        t.commit_headroom_gb = Some(5.);
        t.pressure_score = Some(28.);
        assert!(!quiet(&t, 28.));
    }
    #[test]
    fn manual_and_secondary_signals_do_not_overclaim() {
        let mut x =
            json!({"kind":"manual","ui_ms":0.1,"fg_io":264.,"low_pressure":true,"quiet":true});
        assert_eq!(diagnose(&x, &[], false, false).0, "手动打点");
        x["ui_ms"] = json!(250.);
        assert_eq!(diagnose(&x, &[], false, false).0, "前台进程 I/O 活跃");
        let mut e = UiEvidence {
            io_pending: Some(true),
            ..Default::default()
        };
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "UI 线程有未完成 I/O");
        e.io_pending = None;
        e.dwm_missed = Some(2);
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "桌面合成异常线索");
        x["probe"] = json!("failed");
        assert_eq!(diagnose(&x, &[], false, false).0, "前台探针不可用");
    }
    #[test]
    fn evidence_takes_precedence() {
        let mut x = json!({"ui_ms":200,"quiet":true,"low_pressure":true});
        assert_eq!(diagnose(&x, &[], false, false).0, "原因未定");
        let mut e = UiEvidence {
            elapsed_ms: 200.,
            cpu_ms: Some(180.),
            ..Default::default()
        };
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "UI 线程忙");
        e.wait = Some("互斥锁".into());
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "UI 线程阻塞");
        e.cycle = Some(true);
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "UI 等待链成环");
        e.switched = true;
        x["thread"] = json!(e);
        assert_eq!(diagnose(&x, &[], false, false).0, "测量中切换前台");
    }
    #[test]
    fn gap_only_matches_inside() {
        let s = Signal {
            ms: 10,
            record: 2,
            provider: "stornvme".into(),
            id: 129,
            category: "存储设备重置".into(),
        };
        let set = [s];
        assert!(related(&set, 11, 20, 0).is_empty());
        assert_eq!(related(&set, 1, 10, 0).len(), 1);
    }
}
