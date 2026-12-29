//! Minimal, local System-channel evidence. Only allowlisted event metadata is retained.
use crate::storage::{log, read_rows, Journal};
use anyhow::{ensure, Context, Result};
use chrono::{DateTime, SecondsFormat, Utc};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeSet, fs, path::Path, sync::mpsc, thread, time::Duration};
use windows::{
    core::{w, PCWSTR},
    Win32::{Foundation::ERROR_NO_MORE_ITEMS, System::EventLog::*},
};

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
pub struct Signal {
    pub ms: i64,
    pub record: u64,
    pub provider: String,
    pub id: u32,
    pub category: String,
}
fn category(p: &str, id: u32) -> Option<&'static str> {
    Some(match (p.to_ascii_lowercase().as_str(), id) {
        (
            "stornvme"
            | "storahci"
            | "iastora"
            | "iastorac"
            | "iastorvd"
            | "storport"
            | "microsoft-windows-storport",
            129,
        ) => "存储设备重置",
        ("disk", 7 | 11 | 15 | 51 | 153 | 157) => "磁盘 I/O 异常",
        ("ntfs" | "microsoft-windows-ntfs", 55 | 98 | 140) => "文件系统异常",
        ("display", 4101) => "显示驱动恢复",
        ("microsoft-windows-whea-logger", 1 | 17 | 18 | 19 | 20 | 46 | 47) => "硬件错误报告",
        ("microsoft-windows-resource-exhaustion-detector", 2004) => "系统资源耗尽",
        ("microsoft-windows-kernel-power", 41 | 42 | 107) => "电源状态变化",
        ("microsoft-windows-power-troubleshooter", 1) => "系统唤醒",
        _ => return None,
    })
}
fn field<'a>(xml: &'a str, tag: &str) -> Option<&'a str> {
    xml.split_once(&format!("<{tag}"))?
        .1
        .split_once('>')?
        .1
        .split_once('<')
        .map(|r| r.0)
}
fn attr<'a>(xml: &'a str, tag: &str, name: &str) -> Option<&'a str> {
    let part = xml.split_once(&format!("<{tag} "))?.1.split_once('>')?.0;
    let value = part.split_once(&format!("{name}="))?.1;
    let quote = value.chars().next()?;
    if !matches!(quote, '\'' | '"') {
        return None;
    }
    Some(value[1..].split_once(quote)?.0)
}
fn parse(xml: &str) -> Option<Signal> {
    let provider = attr(xml, "Provider", "Name")?;
    let id = field(xml, "EventID")?.parse().ok()?;
    let category = category(provider, id)?;
    let ms = DateTime::parse_from_rfc3339(attr(xml, "TimeCreated", "SystemTime")?)
        .ok()?
        .timestamp_millis();
    Some(Signal {
        ms,
        record: field(xml, "EventRecordID")?.parse().ok()?,
        provider: provider.into(),
        id,
        category: category.into(),
    })
}
struct EventHandle(EVT_HANDLE);
impl Drop for EventHandle {
    fn drop(&mut self) {
        unsafe {
            let _ = EvtClose(self.0);
        }
    }
}
fn iso(t: i64) -> Result<String> {
    Ok(DateTime::from_timestamp_millis(t)
        .context("invalid event time")?
        .to_rfc3339_opts(SecondsFormat::Millis, true))
}
pub fn query(from: i64, to: i64) -> Result<Vec<Signal>> {
    ensure!(from <= to, "invalid range");
    let filter=format!("*[System[TimeCreated[@SystemTime >= '{}' and @SystemTime <= '{}'] and (Level=1 or Level=2 or Level=3 or EventID=42 or EventID=107 or EventID=1)]]",iso(from)?,iso(to)?);
    let wide: Vec<_> = filter.encode_utf16().chain([0]).collect();
    let mut signals = vec![];
    let mut xml = vec![0u16; 65536];
    unsafe {
        let q = EventHandle(EvtQuery(
            EVT_HANDLE(0),
            w!("System"),
            PCWSTR(wide.as_ptr()),
            EvtQueryChannelPath.0,
        )?);
        let mut handle = [0isize; 1];
        let mut n = 0;
        loop {
            match EvtNext(q.0, &mut handle, 1500, 0, &mut n) {
                Err(e) if e.code() == ERROR_NO_MORE_ITEMS.to_hresult() => break,
                Err(e) => return Err(e.into()),
                Ok(()) if n == 0 => break,
                _ => {}
            }
            let row = EventHandle(EVT_HANDLE(handle[0]));
            let (mut used, mut count) = (0, 0);
            EvtRender(
                EVT_HANDLE(0),
                row.0,
                EvtRenderEventXml.0,
                (xml.len() * 2) as u32,
                Some(xml.as_mut_ptr().cast()),
                &mut used,
                &mut count,
            )?;
            if let Some(v) = parse(&String::from_utf16_lossy(&xml[..used as usize / 2])) {
                signals.push(v);
            }
        }
    }
    Ok(signals)
}

pub struct Collector {
    stop: mpsc::Sender<()>,
    done: mpsc::Receiver<()>,
}
impl Collector {
    pub fn start(dir: &Path, budget: u64) -> Option<Self> {
        let path = dir.to_owned();
        let (stop, rx) = mpsc::channel();
        let (tx, done) = mpsc::channel();
        let start = Utc::now().timestamp_millis();
        let result = thread::Builder::new()
            .name("system-events".into())
            .spawn(move || {
                if let Err(e) = poll(&path, start, budget, rx) {
                    log(&path, &format!("system events unavailable: {e:#}"));
                }
                let _ = tx.send(());
            });
        if let Err(e) = result {
            log(dir, &e.to_string());
            return None;
        }
        Some(Self { stop, done })
    }
    pub fn finish(self) {
        let _ = self.stop.send(());
        let _ = self.done.recv_timeout(Duration::from_secs(2));
    }
}
fn poll(dir: &Path, start: i64, budget: u64, rx: mpsc::Receiver<()>) -> Result<()> {
    let mut journal = Journal::new(dir, "system.jsonl", budget)?;
    let mut recent = BTreeSet::new();
    let mut last = start;
    let mut errors = 0;
    let mut final_pass = false;
    loop {
        let now = Utc::now().timestamp_millis();
        match query(start.max(last - 60_000), now) {
            Ok(rows) => {
                for row in rows {
                    if recent.insert((row.ms, row.record)) {
                        journal.push(&row)?;
                    }
                }
                last = now;
                recent.retain(|(t, _)| *t >= last - 60_000);
            }
            Err(e) => {
                errors += 1;
                if errors == 1 {
                    log(dir, &format!("System channel query failed: {e:#}"));
                }
            }
        }
        let status = serde_json::json!({"through_ms":last,"errors":errors,"checked_ms":now});
        crate::storage::write_state(dir, "system-status", &status)?;
        if final_pass {
            return Ok(());
        }
        final_pass = !matches!(
            rx.recv_timeout(Duration::from_secs(60)),
            Err(mpsc::RecvTimeoutError::Timeout)
        );
    }
}
pub fn load(dir: &Path, from: i64, to: i64, local: bool) -> Result<(Vec<Signal>, String)> {
    let mut rows = BTreeSet::new();
    let bad = read_rows(dir, "system.jsonl", |e: Signal| {
        if e.ms >= from && e.ms <= to && category(&e.provider, e.id) == Some(&e.category) {
            rows.insert(e);
        }
    })?;
    let mut note = if local {
        rows.extend(query(from, to).context("无法回查本机 System 日志")?);
        "会话记录与本机 System 日志（按采样时间回查）".to_string()
    } else if let Some(status) = fs::read(dir.join("system-status.json"))
        .ok()
        .and_then(|v| serde_json::from_slice::<serde_json::Value>(&v).ok())
    {
        format!(
            "会话内 System 采集，查询失败 {} 次，日志末次覆盖到 {}",
            status["errors"],
            iso(status["through_ms"].as_i64().unwrap_or_default())?
        )
    } else {
        "本次未获得系统日志，不能排除系统事件".to_string()
    };
    if bad != 0 {
        note.push_str(&format!("，跳过 {bad} 条损坏记录"));
    }
    Ok((rows.into_iter().collect(), note))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn allowlist_requires_both_provider_and_number() {
        let xml = r#"<System><Provider Name='stornvme'/><EventID Qualifiers="0">129</EventID><TimeCreated SystemTime="2026-12-27T20:50:31.0100000Z"/><EventRecordID>91</EventRecordID></System>"#;
        let v = parse(xml).unwrap();
        assert_eq!(v.category, "存储设备重置");
        assert_eq!(v.record, 91);
        assert!(parse(&xml.replace("stornvme", "unrelated")).is_none());
    }
}
