use std::collections::{HashMap, VecDeque};
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::thread;
use std::time::{Duration, Instant};

use crate::detect::{millis, Detector, Segment};
use crate::storage::{heartbeat, log, Journal};
use anyhow::{Context, Result};
use chrono::Utc;
use radar_core::models::{ForensicEvent, MetricTick, ProcessBrief};
use radar_core::win32::spawn_hotkey_listener;
use radar_core::RadarEngine;
use serde_json::json;

pub struct RecorderConfig {
    pub session_dir: PathBuf,
    pub duration_secs: u64,
    pub spike_threshold: f32,
    pub max_size_mb: u64,
    pub enable_hotkey: bool,
}

/// 读取 marks_inbox.jsonl 中新增的手动打点
fn drain_inbox_marks(inbox_path: &Path, offset: &mut u64) -> Vec<(String, String)> {
    let Ok(meta) = fs::metadata(inbox_path) else {
        return Vec::new();
    };
    if meta.len() <= *offset {
        return Vec::new();
    }
    let Ok(file) = File::open(inbox_path) else {
        return Vec::new();
    };
    let mut reader = BufReader::new(file);
    if reader.seek(SeekFrom::Start(*offset)).is_err() {
        return Vec::new();
    }
    let mut pos = *offset;
    let mut line = String::new();
    let mut out = Vec::new();

    while let Ok(n) = reader.read_line(&mut line) {
        if n == 0 || !line.ends_with('\n') {
            break;
        }
        let next_pos = pos + n as u64;
        if pos >= *offset {
            let trimmed = line.trim();
            if !trimmed.is_empty() {
                if let Ok(v) = serde_json::from_str::<serde_json::Value>(trimmed) {
                    let trigger = v["trigger"].as_str().unwrap_or("manual_cli").to_string();
                    let note = v["note"].as_str().unwrap_or("手动打点").to_string();
                    out.push((trigger, note));
                } else {
                    out.push(("manual_cli".to_string(), trimmed.to_string()));
                }
            }
        }
        pos = next_pos;
        line.clear();
    }
    *offset = pos;
    out
}

pub fn run_recorder(cfg: RecorderConfig) -> Result<()> {
    let dir = cfg.session_dir.clone();
    fs::create_dir_all(&dir)?;
    anyhow::ensure!(
        !dir.join("meta.json").exists(),
        "拒绝覆盖已有会话 {}",
        dir.display()
    );
    fs::create_dir_all("data")?;
    use std::os::windows::fs::OpenOptionsExt;
    let _lock = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .share_mode(0)
        .open("data/record.lock")
        .context("此目录已有记录器，或无法锁定 data/record.lock")?;
    let res = record(cfg);
    if let Err(e) = &res {
        log(&dir, &format!("record failed: {e:#}"));
    }
    res
}

fn snapshot_worker(
    dir: PathBuf,
    cores: usize,
    budget: u64,
    rx: mpsc::Receiver<(MetricTick, Vec<ProcessBrief>)>,
    state: Arc<AtomicU64>,
) -> Result<()> {
    let mut out = Journal::new(&dir, "snapshots.rdz", budget)?;
    for (tick, procs) in rx {
        let mut snap = RadarEngine::snapshot_from(tick, procs, cores);
        for p in snap
            .top_io
            .iter_mut()
            .chain(&mut snap.top_cpu)
            .chain(&mut snap.top_mem)
        {
            p.cmd.clear();
            p.cwd = None;
            p.exe = None;
        }
        for p in &mut snap.ports.entries {
            p.cmd_short.clear();
        }
        for p in &mut snap.agents.orphans {
            p.cmd_short.clear();
        }
        let id = snap.tick.tick;
        out.push(&snap)?;
        state.store(id, Ordering::Release);
    }
    Ok(())
}

fn record(cfg: RecorderConfig) -> Result<()> {
    let dir = &cfg.session_dir;
    let stop = dir.join("stop.signal");
    let inbox = dir.join("marks_inbox.jsonl");
    let mut offset = 0;
    let budget = cfg
        .max_size_mb
        .checked_mul(1024 * 1024)
        .context("invalid size")?;
    anyhow::ensure!(
        budget >= 1024 * 1024 && (0.0..=100.).contains(&cfg.spike_threshold),
        "invalid recording settings"
    );
    let mut metrics = Journal::new(dir, "metrics.jsonl", budget / 2)?;
    let system_budget = (budget / 64).min(4 * 1024 * 1024);
    let mut events = Journal::new(dir, "events.jsonl", budget / 4 - system_budget)?;
    let collector = crate::system_events::Collector::start(dir, system_budget);
    let mut engine = RadarEngine::new(true);
    engine.warm_up(250);
    let cores = engine.logical_cores();
    let (tx, rx) = mpsc::sync_channel(1);
    let state = Arc::new(AtomicU64::new(0));
    let worker_dir = dir.clone();
    let worker_state = state.clone();
    let (finished, finish_rx) = mpsc::channel();
    thread::Builder::new()
        .name("snapshot".into())
        .spawn(move || {
            if let Err(e) = snapshot_worker(worker_dir.clone(), cores, budget / 4, rx, worker_state)
            {
                log(&worker_dir, &format!("snapshots disabled: {e:#}"));
            }
            let _ = finished.send(());
        })?;
    let (hk_tx, hk_rx) = mpsc::channel();
    let hotkey = cfg.enable_hotkey
        && spawn_hotkey_listener(hk_tx)
            .map_err(|e| log(dir, &format!("hotkey: {e}")))
            .is_ok();
    let meta = json!({"started_at":Utc::now(),"logical_cores":cores,"pid":std::process::id(),"duration_secs":cfg.duration_secs,
        "max_size_mb":cfg.max_size_mb,"spike_threshold":cfg.spike_threshold,"hotkey":hotkey,"version":env!("CARGO_PKG_VERSION")});
    fs::write(dir.join("meta.json"), serde_json::to_vec_pretty(&meta)?)?;
    let abs = fs::canonicalize(dir)?
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .to_owned();
    fs::write("data/active_session.txt", abs.as_bytes())?;
    let start = Instant::now();
    let mut next = start;
    let mut next_snap = start;
    let mut detector = Detector::default();
    let mut ring: VecDeque<MetricTick> = VecDeque::new();
    let mut peaks: [Option<ForensicEvent>; 2] = [None, None];
    let mut waiting = Vec::<ForensicEvent>::new();
    let mut seq = 0u64;
    let mut skipped = 0;
    let mut status = json!({});
    let mut last_health = start;
    let mut self_stats = (0f64, 0f64, 0u32, 0u64);
    while !stop.exists() {
        let mut spawns = Vec::new();
        for _ in 0..4 {
            next += Duration::from_millis(250);
            thread::sleep(next.saturating_duration_since(Instant::now()));
            spawns.extend(engine.poll_short_lived_pids());
            if stop.exists() {
                break;
            }
        }
        if next.elapsed() >= Duration::from_millis(250) {
            next = Instant::now();
        }
        let sampling = Instant::now();
        let (mut t, procs, agents) = engine.sample_tick(&spawns);
        t.metrics.sample_ms = Some(sampling.elapsed().as_secs_f64() * 1000.);
        let now = millis(&t);
        let closed = detector.step(&mut t, cfg.spike_threshold);
        metrics.push(&t)?;
        let m = &t.metrics;
        self_stats.0 += m.recorder_cpu_pct.unwrap_or_default() as f64;
        self_stats.1 = self_stats.1.max(m.recorder_ws_mb.unwrap_or_default());
        self_stats.2 = self_stats.2.max(m.recorder_handles.unwrap_or_default());
        self_stats.3 += 1;
        status = json!({"state":"running","pid":std::process::id(),"ts":t.ts,"tick":t.tick,
            "sample_ms":m.sample_ms,"cpu_pct":m.recorder_cpu_pct,"working_set_mb":m.recorder_ws_mb,"handles":m.recorder_handles,
            "snapshot_tick":state.load(Ordering::Acquire),"skipped_snapshots":skipped,"hotkey":hotkey,
            "gaps":detector.gaps,"metrics_bytes":metrics.written,"event_bytes":events.written});
        heartbeat(dir, &status)?;
        if last_health.elapsed() >= Duration::from_secs(60) {
            log(dir,&format!("tick={} cpu_avg={:.3}% ws_peak={:.1}MiB handles_peak={} snapshot={} skipped={} metrics_bytes={} event_bytes={}",
                t.tick,self_stats.0/self_stats.3 as f64,self_stats.1,self_stats.2,state.load(Ordering::Acquire),skipped,metrics.written,events.written));
            last_health = Instant::now();
            self_stats = (0., 0., 0, 0);
        }

        while ring.front().is_some_and(|x| now - millis(x) > 30_000) {
            ring.pop_front();
        }
        ring.push_back(t.clone());
        for ev in peaks.iter_mut().flatten().chain(waiting.iter_mut()) {
            if (1..=15_000).contains(&(now - millis(&ev.current_tick))) {
                ev.following_ticks.push(t.clone());
            }
        }
        let make = |trigger: &str, note: String| {
            let mut h = HashMap::<String, u32>::new();
            for row in ring.iter().filter(|x| now - millis(x) <= 10_000) {
                for (name, n) in &row.top_spawns {
                    *h.entry(name.clone()).or_default() += n;
                }
            }
            let mut top: Vec<_> = h.into_iter().collect();
            top.sort_by_key(|p| std::cmp::Reverse(p.1));
            top.truncate(10);
            let mut cpu = top_by_cpu(&procs, 8);
            let mut io = top_by_io(&procs, 8);
            for p in cpu.iter_mut().chain(io.iter_mut()) {
                p.cmd.clear();
                p.cwd = None;
                p.exe = None;
            }
            ForensicEvent {
                id: String::new(),
                ts: t.ts.clone(),
                trigger: trigger.into(),
                note,
                stutter_score: t.stutter_score,
                dominant_cause: t.dominant_cause.clone(),
                cause_breakdown: t.cause_breakdown.clone(),
                current_tick: t.clone(),
                recent_ticks: ring.iter().cloned().collect(),
                following_ticks: vec![],
                start_ts: None,
                end_ts: None,
                slow_samples: None,
                top_cpu: cpu,
                top_io: io,
                top_spawns_window: top,
                active_sessions: agents.sessions.clone(),
            }
        };
        close_segments(closed, &mut peaks, &mut waiting)?;
        if detector.ui.as_ref().is_some_and(|g| g.peak.tick == t.tick) {
            peaks[0] = Some(make("slow_ui", "前台慢响应".into()));
        }
        if detector
            .pressure
            .as_ref()
            .is_some_and(|g| g.peak.tick == t.tick)
        {
            peaks[1] = Some(make("resource_pressure", "资源压力峰值".into()));
        }
        for _ in hk_rx.try_iter() {
            waiting.push(make("manual_hotkey", "Ctrl+Alt+F9".into()));
        }
        for (trigger, note) in drain_inbox_marks(&inbox, &mut offset) {
            waiting.push(make(&trigger, note));
        }
        flush_events(&mut waiting, &mut events, &mut seq, Some(now))?;
        if Instant::now() >= next_snap {
            next_snap = Instant::now() + Duration::from_secs(30);
            if tx.try_send((t, procs)).is_err() {
                skipped += 1;
                if skipped == 1 {
                    log(dir, "snapshot worker busy or unavailable, metrics continue");
                }
            }
        }
        if cfg.duration_secs > 0 && start.elapsed() >= Duration::from_secs(cfg.duration_secs) {
            break;
        }
    }
    close_segments(detector.finish(), &mut peaks, &mut waiting)?;
    flush_events(&mut waiting, &mut events, &mut seq, None)?;
    drop(tx);
    if let Some(c) = collector {
        c.finish();
    }
    if finish_rx.recv_timeout(Duration::from_secs(3)).is_err() {
        log(dir, "snapshot shutdown timed out");
    }
    status["snapshot_tick"] = json!(state.load(Ordering::Acquire));
    status["state"] = json!("stopped");
    status["event_bytes"] = json!(events.written);
    heartbeat(dir, &status)?;
    Ok(())
}

fn close_segments(
    done: [Option<Segment>; 2],
    peaks: &mut [Option<ForensicEvent>; 2],
    waiting: &mut Vec<ForensicEvent>,
) -> Result<()> {
    for (i, s) in done.into_iter().enumerate() {
        if let Some(g) = s {
            let mut e = peaks[i].take().context("missing event peak")?;
            e.start_ts = Some(g.start);
            e.end_ts = Some(g.end);
            if i == 0 {
                e.slow_samples = Some(g.count);
            }
            waiting.push(e);
        }
    }
    Ok(())
}
fn flush_events(
    waiting: &mut Vec<ForensicEvent>,
    out: &mut Journal,
    seq: &mut u64,
    now: Option<i64>,
) -> Result<()> {
    let mut i = 0;
    while i < waiting.len() {
        if now.is_none_or(|n| n - millis(&waiting[i].current_tick) >= 15_000) {
            let mut e = waiting.remove(i);
            *seq += 1;
            e.id = format!("ev-{:04}", *seq);
            out.push(&e)?;
        } else {
            i += 1;
        }
    }
    Ok(())
}
fn top_by_cpu(procs: &[ProcessBrief], limit: usize) -> Vec<ProcessBrief> {
    let mut v = procs.to_vec();
    v.sort_by(|a, b| {
        b.cpu_core_pct
            .partial_cmp(&a.cpu_core_pct)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    v.truncate(limit);
    v
}

fn top_by_io(procs: &[ProcessBrief], limit: usize) -> Vec<ProcessBrief> {
    let mut v = procs.to_vec();
    v.sort_by(|a, b| {
        (b.disk_read_bps + b.disk_write_bps)
            .partial_cmp(&(a.disk_read_bps + a.disk_write_bps))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    v.truncate(limit);
    v
}
