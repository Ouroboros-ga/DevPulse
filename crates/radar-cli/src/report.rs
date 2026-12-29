use crate::diagnosis::{self, Review};
use crate::{
    detect::{millis, Detector, Segment},
    storage::read_rows,
};
use anyhow::{ensure, Result};
use chrono::{DateTime, Local};
use radar_core::{
    models::{ForensicEvent, FullSnapshot, MetricTick, ProcessBrief},
    stutter::{assess, slow_ms, SLOW_MS},
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fmt::Write,
    fs,
    path::Path,
};

fn local(ts: &str) -> String {
    DateTime::parse_from_rfc3339(ts)
        .map(|d| {
            d.with_timezone(&Local)
                .format("%Y-%m-%d %H:%M:%S")
                .to_string()
        })
        .unwrap_or_else(|_| ts.into())
}
fn names(map: &mut HashMap<u32, (u64, String)>, p: &ProcessBrief) {
    let entry = map
        .entry(p.pid)
        .or_insert_with(|| (p.create_ticks, p.name.clone()));
    if entry.0 != p.create_ticks || entry.1 != p.name {
        entry.1.clear();
    }
}
fn section(g: Segment, kind: &str, threshold: f32, map: &HashMap<u32, (u64, String)>) -> Value {
    let t = &g.peak;
    let m = &t.metrics;
    let inferred = diagnosis::application(t, map);
    let scene = diagnosis::scene(t, inferred.as_deref());
    let app = inferred.unwrap_or_else(|| {
        m.fg_pid
            .map_or_else(|| scene.into(), |pid| format!("PID {pid}"))
    });
    let at = |s: &str| DateTime::parse_from_rfc3339(s).map_or(millis(t), |d| d.timestamp_millis());
    json!({"kind":kind,"start":local(&g.start),"end":local(&g.end),"peak":local(&t.ts),"epoch":millis(t),"start_ms":at(&g.start),"end_ms":at(&g.end),
        "scene":scene,"pid":m.fg_pid,"fg_cpu":m.fg_cpu_core_pct,"fg_io":m.fg_io_mib_s,
        "thread":m.ui_evidence,"quiet":diagnosis::quiet(t,threshold),"latency_measured":m.fg_ui_latency_ms,
        "jitter":m.sched_jitter_ms,"queue":m.disk_queue_len,"gpu":m.gpu_util_pct,
        "count":g.count,"app":app,"probe":m.fg_probe,"ui_ms":slow_ms(t),"ambiguous":g.ambiguous,
        "pressure":t.pressure_score,"interaction":t.interaction_score,"cause":t.dominant_cause,"parts":t.cause_breakdown,
        "cpu":m.cpu_total_pct,"core":m.cpu_max_core_pct,"commit":m.commit_pct,"free":t.commit_headroom_gb,
        "growth":t.commit_growth_mb_s,"spawns":t.top_spawns,"disk":m.disk_avg_latency_ms})
}

#[derive(Default, Clone, Copy)]
struct Point {
    ms: i64,
    ui: Option<f64>,
    pressure: f32,
    cpu: f32,
    core: f32,
    commit: f64,
    disk: f64,
    spawns: u32,
    ag: f64,
    ls: f64,
    codex: f64,
}
fn rounded(n: f64) -> f64 {
    (n * 100.).round() / 100.
}
fn chart(points: &[Point]) -> Vec<Value> {
    // Keep separate maxima for each signal. Split at gaps even inside a bucket.
    let size = points.len().div_ceil(2100).max(1);
    let mut result = vec![];
    for chunk in points.chunk_by(|x, y| (0..=10000).contains(&(y.ms - x.ms))) {
        if !result.is_empty() {
            result.push(Value::Null);
        }
        for b in chunk.chunks(size) {
            let mut p = b[0];
            for v in &b[1..] {
                p.ui = match (p.ui, v.ui) {
                    (Some(x), Some(y)) => Some(x.max(y)),
                    (a, b) => a.or(b),
                };
                p.pressure = p.pressure.max(v.pressure);
                p.cpu = p.cpu.max(v.cpu);
                p.core = p.core.max(v.core);
                p.commit = p.commit.max(v.commit);
                p.disk = p.disk.max(v.disk);
                p.spawns = p.spawns.max(v.spawns);
                p.ag = p.ag.max(v.ag);
                p.ls = p.ls.max(v.ls);
                p.codex = p.codex.max(v.codex);
            }
            result.push(json!([
                p.ms,
                p.ui.map(rounded),
                rounded(p.pressure.into()),
                rounded(p.cpu.into()),
                rounded(p.core.into()),
                rounded(p.commit),
                rounded(p.disk),
                p.spawns,
                rounded(p.ag),
                rounded(p.ls),
                rounded(p.codex),
                b.last().unwrap().ms
            ]));
        }
    }
    result
}

pub fn generate(dir: &Path, out: &Path, local_events: bool) -> Result<()> {
    let mut known = HashMap::new();
    let mut review = Review::default();
    let mut marks = vec![];
    let mut tree: BTreeMap<String, (f64, String, u32)> = BTreeMap::new();
    let mut snaps = 0;
    let mut protected = BTreeMap::<u16, usize>::new();
    let mut max_sample = None::<f64>;
    let mut bad = 0;
    for file in ["snapshots.jsonl", "snapshots.rdz"] {
        bad += read_rows(dir, file, |x: FullSnapshot| {
            snaps += 1;
            // Historical data may contain listening services in the old orphan list.
            for port in x
                .ports
                .entries
                .iter()
                .filter(|entry| {
                    x.agents
                        .orphans
                        .iter()
                        .any(|o| o.pid == entry.pid && o.create_ticks == entry.create_ticks)
                })
                .map(|entry| entry.port)
                .collect::<HashSet<_>>()
            {
                *protected.entry(port).or_default() += 1;
            }
            for p in x.top_mem.iter().chain(&x.top_cpu).chain(&x.top_io) {
                names(&mut known, p);
            }
            for a in x.agents.sessions {
                let key = format!("{} #{} · {}", a.agent_kind, a.root_pid, a.root_create_ticks);
                let v = tree.entry(key).or_default();
                if a.total_memory_mb > v.0 {
                    *v = (a.total_memory_mb, local(&x.ts), a.total_processes);
                }
            }
        })?;
    }
    let mut events = Vec::new();
    let mut old = HashSet::new();
    let mut manual = 0;
    bad += read_rows(dir, "events.jsonl", |e: ForensicEvent| {
        for p in e.top_cpu.iter().chain(&e.top_io) {
            names(&mut known, p);
            if e.current_tick.metrics.fg_pid == Some(p.pid) {
                review.foreground.insert(
                    (millis(&e.current_tick), p.pid),
                    (
                        p.cpu_core_pct,
                        (p.disk_read_bps + p.disk_write_bps) / 1048576.,
                    ),
                );
            }
        }
        if e.trigger == "auto_stutter" {
            old.insert(e.ts.clone());
        }
        if e.trigger.starts_with("manual") {
            manual += 1;
            marks.push((e.current_tick.clone(), e.note.clone()));
        }
        events.push(json!({"kind":e.trigger,"time":local(&e.ts),"epoch":millis(&e.current_tick),"note":e.note,
            "cpu":e.top_cpu.iter().take(3).map(|p|format!("{} · {:.1}%",p.name,p.cpu_machine_pct)).collect::<Vec<_>>(),
            "io":e.top_io.iter().take(3).map(|p|format!("{} · {:.1} MiB/s",p.name,(p.disk_read_bps+p.disk_write_bps)/1048576.)).collect::<Vec<_>>(),
            "before":e.recent_ticks.len().saturating_sub(1),"after":e.following_ticks.len()}));
    })?;
    let threshold = fs::read(dir.join("meta.json"))
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .and_then(|m| m["spike_threshold"].as_f64())
        .unwrap_or(28.) as f32;
    let mut d = Detector::default();
    let mut previous = None;
    let mut points = vec![];
    let mut segments = vec![];
    let mut slow = 0;
    let mut invalid = 0;
    let mut legacy = 0;
    let mut old_hits = 0;
    let mut ambiguous = 0;
    let mut pressure_samples = 0;
    let mut min_free = f64::INFINITY;
    let mut min_time = String::new();
    let mut first = String::new();
    let mut last = String::new();
    let mut gaps = vec![];
    let mut add = |done: [Option<Segment>; 2]| {
        for (kind, row) in ["slow_ui", "resource_pressure"].into_iter().zip(done) {
            if let Some(g) = row {
                segments.push(section(g, kind, threshold, &known));
            }
        }
    };
    bad += read_rows(dir, "metrics.jsonl", |mut t: MetricTick| {
        if first.is_empty() {
            first = local(&t.ts);
        }
        if t.metrics.fg_probe.is_none() {
            legacy += 1;
            if t.metrics.fg_ui_latency_ms == Some(250.) {
                ambiguous += 1;
            }
        }
        let delta = t.conhost_count as i32 - previous.unwrap_or(t.conhost_count as i32);
        previous = Some(t.conhost_count as i32);
        assess(&mut t, delta);
        review.observe(&t, diagnosis::application(&t, &known), threshold);
        let n = d.gaps;
        add(d.step(&mut t, threshold));
        if n != d.gaps {
            gaps.push(format!("{} → {}", last, local(&t.ts)));
        }
        last = local(&t.ts);
        let ui = slow_ms(&t);
        if ui.is_none() {
            invalid += 1;
        }
        if ui.is_some_and(|v| v >= SLOW_MS) {
            slow += 1;
            if old.contains(&t.ts) {
                old_hits += 1;
            }
        }
        if let Some(gb) = t.commit_headroom_gb.filter(|v| *v < min_free) {
            min_free = gb;
            min_time = last.clone();
        }
        let pressure = t.pressure_score.unwrap_or_default();
        if pressure >= threshold {
            pressure_samples += 1;
        }
        let m = &t.metrics;
        if let Some(ms) = m.sample_ms {
            max_sample = Some(ms.max(max_sample.unwrap_or_default()));
        }
        points.push(Point {
            ms: millis(&t),
            ui,
            pressure,
            cpu: m.cpu_total_pct,
            core: m.cpu_max_core_pct,
            commit: m.commit_pct,
            disk: m.disk_avg_latency_ms.unwrap_or_default(),
            spawns: t.spawns_per_sec,
            ag: t.antigravity_ram_mb / 1024.,
            ls: t.lang_server_ram_mb / 1024.,
            codex: t.codex_ram_mb / 1024.,
        });
    })?;
    ensure!(!points.is_empty(), "没有可读样本，跳过 {} 条损坏记录", bad);
    add(d.finish());
    let mut manual_rows = vec![];
    for (mut peak, note) in marks {
        if peak.pressure_score.is_none() {
            assess(&mut peak, 0);
        }
        let mut row = section(
            Segment {
                start: peak.ts.clone(),
                end: peak.ts.clone(),
                last: millis(&peak),
                peak,
                count: 1,
                ambiguous: 0,
            },
            "manual",
            threshold,
            &known,
        );
        row["note"] = json!(note);
        manual_rows.push(row);
    }
    segments.sort_by_key(|s| s["epoch"].as_i64());
    let ui_segments = segments.iter().filter(|s| s["kind"] == "slow_ui").count();
    let pressure_segments = segments.len() - ui_segments;
    let free = if min_free.is_finite() {
        format!("{min_free:.3} GiB · {min_time}")
    } else {
        "未知".into()
    };
    let (system, source) =
        crate::system_events::load(dir, points[0].ms, points.last().unwrap().ms, local_events)?;
    let analysis = review.analyze(&mut segments, &system, threshold);
    review.analyze(&mut manual_rows, &system, threshold);
    let summary = json!({"sample_max_ms":max_sample,"protected_ports":protected,"analysis":analysis,"system":system,"system_source":source,"from":first,"to":last,"samples":points.len(),"snapshots":snaps,"gaps":gaps,
        "bad_rows":bad,"legacy_samples":legacy,"legacy_auto":old.len(),"legacy_matches":old_hits,"manual":manual,
        "slow_samples":slow,"slow_segments":ui_segments,"pressure_samples":pressure_samples,
        "pressure_segments":pressure_segments,"pressure_threshold":threshold,"unknown":invalid,"legacy_250":ambiguous,
        "min_headroom":free,"tree_peaks":tree,"source_last_ms":points.last().unwrap().ms});
    let mut md=format!("# DevPort & Agent Radar · 采样复盘\n\n{first} 至 {last}（本地时间），{} 条指标，{snaps} 份快照，{manual} 次打点，{} 处采样间隔异常，跳过 {bad} 条损坏记录。\n\n前台探针 ≥50 ms 或超时共 {slow} 个样本，合并为 {ui_segments} 段。不可用 {invalid} 条。资源压力 ≥{threshold} 分共 {pressure_samples} 个样本，合并为 {pressure_segments} 段。最小提交余量 {free}。\n\n",points.len(),d.gaps);
    if legacy > 0 {
        writeln!(md,"旧版自动告警 {} 次，与慢响应同点 {old_hits} 次。旧版有 {ambiguous} 个 250 ms 读数可能是探测失败，按历史口径保留。\n",old.len())?;
    }
    if let Some(ms) = max_sample {
        writeln!(md, "采集函数最长用时 {ms:.2} ms，不含计划等待和文件写入。")?;
    }
    for (port, n) in &protected {
        writeln!(md,"- 历史快照中端口 {port} 对应的服务同时被列为孤儿候选，共 {n} 份。新版对监听服务予以保护。")?;
    }
    for gap in &gaps {
        writeln!(md, "- 采样间隔异常 {gap}")?;
    }
    writeln!(md,"\n## 低压力慢响应与系统事件\n\n{} 个慢样本低于压力阈值，其中 {} 个同时满足低负载检查。按每段最慢点统计，共 {} 段低压力慢响应，{} 段满足低负载检查。\n\n{source}。",analysis["low_samples"],analysis["quiet_samples"],analysis["low_segments"],analysis["quiet_segments"])?;
    for e in &system {
        let time = DateTime::from_timestamp_millis(e.ms)
            .unwrap()
            .with_timezone(&Local);
        writeln!(
            md,
            "- {} · {} {} · {}（记录 {}）",
            time.format("%m-%d %H:%M:%S"),
            e.provider,
            e.id,
            e.category,
            e.record
        )?;
    }
    for gap in analysis["gap_evidence"].as_array().unwrap() {
        writeln!(
            md,
            "- 采样间隔 {} ms，期间匹配 {} 条事件",
            gap["duration_ms"],
            gap["signals"].as_array().unwrap().len()
        )?;
    }
    writeln!(md,"\n## 场景分布\n\n| 场景 | 样本 | 可用 | 慢样本 | 超时 | 低负载慢样本 |\n|---|---:|---:|---:|---:|---:|")?;
    for (label, c) in analysis["scenes"].as_object().unwrap() {
        writeln!(
            md,
            "| {label} | {} | {} | {} | {} | {} |",
            c["samples"], c["valid"], c["slow"], c["timeouts"], c["quiet"]
        )?;
    }
    writeln!(md,"\n## 低负载重点排查\n\n以每段峰值判断。历史记录缺少 UI 线程和桌面合成数据时，只列关联线索。\n")?;
    for v in segments
        .iter()
        .filter(|s| s["kind"] == "slow_ui" && s["quiet"] == true)
    {
        let text = |x: &Value| x.as_str().unwrap_or_default().to_string();
        let d = &v["diagnosis"];
        writeln!(
            md,
            "- {} · {} · **{}**　{} {}",
            text(&v["peak"]),
            text(&v["app"]),
            text(&d["label"]),
            text(&d["why"]),
            text(&d["next"])
        )?;
    }
    writeln!(md, "\n## 宿主树峰值\n")?;
    for (k, (mem, time, n)) in &tree {
        writeln!(
            md,
            "- {} · {time} · {n} 个进程 · {mem:.0} MiB",
            k.split(" · ").next().unwrap_or(k)
        )?;
    }
    writeln!(md,"\n## 前台慢响应\n\n同一前台 PID 的相邻慢样本间隔不超过 15 秒时合并，记录首个最慢点。前台应用是观察对象，不能据此判定责任。\n\n| 开始 | 结束 | 峰值时间 | 前台 | 探针 ms | 样本 | 资源压力 |\n|---|---|---|---|---:|---:|---:|")?;
    for s in segments.iter().filter(|s| s["kind"] == "slow_ui") {
        writeln!(
            md,
            "| {} | {} | {} | {} | {:.1}{} | {} | {:.1} |",
            s["start"].as_str().unwrap(),
            s["end"].as_str().unwrap(),
            s["peak"].as_str().unwrap(),
            s["app"].as_str().unwrap().replace('|', "/"),
            s["ui_ms"].as_f64().unwrap_or_default(),
            if s["probe"] == "timeout" {
                "（超时下限）"
            } else if s["ambiguous"] != 0 {
                "*"
            } else {
                ""
            },
            s["count"],
            s["pressure"].as_f64().unwrap_or_default()
        )?;
    }
    writeln!(md, "\n## 手动打点\n")?;
    for e in events
        .iter()
        .filter(|e| e["kind"].as_str().unwrap_or_default().starts_with("manual"))
    {
        writeln!(md, "- {} · {}", e["time"], e["note"])?;
    }
    let data = json!({"summary":summary,"segments":segments,"manual":manual_rows,"events":events,"points":chart(&points)});
    fs::write(
        out.join("summary.json"),
        serde_json::to_vec_pretty(&summary)?,
    )?;
    fs::write(
        out.join("segments.json"),
        serde_json::to_vec_pretty(&segments)?,
    )?;
    fs::write(
        out.join("manual.json"),
        serde_json::to_vec_pretty(&manual_rows)?,
    )?;
    fs::write(out.join("report.md"), md)?;
    let html = include_str!("report.html").replace(
        "__DATA__",
        &serde_json::to_string(&data)?.replace('<', r"\u003c"),
    );
    fs::write(out.join("report.html"), html)?;
    Ok(())
}
