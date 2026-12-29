use crate::{recorder::RecorderConfig, storage::log};
use anyhow::{ensure, Context, Result};
use std::{
    fs::{self, OpenOptions},
    os::windows::{fs::OpenOptionsExt, process::CommandExt},
    path::Path,
    process::Command,
    thread,
    time::{Duration, Instant},
};

#[derive(Default)]
struct Watch {
    tick: u64,
    stale: u32,
}
impl Watch {
    // Count actual checks rather than elapsed wall time: a sleeping laptop
    // does not lose its active session on resume.
    fn check(&mut self, value: Option<u64>) -> bool {
        if let Some(t) = value.filter(|v| *v > self.tick) {
            self.tick = t;
            self.stale = 0;
        } else {
            self.stale += 1;
        }
        self.stale >= if self.tick == 0 { 25 } else { 10 }
    }
}
pub fn status(dir: &Path) -> Option<serde_json::Value> {
    serde_json::from_slice(&fs::read(dir.join("heartbeat.json")).ok()?).ok()
}
pub fn age_secs(status: &serde_json::Value) -> Result<i64> {
    let t =
        chrono::DateTime::parse_from_rfc3339(status["ts"].as_str().context("invalid heartbeat")?)?;
    Ok(chrono::Utc::now().timestamp() - t.timestamp())
}

pub fn run(cfg: RecorderConfig) -> Result<()> {
    fs::create_dir_all("data")?;
    let _owner = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .share_mode(0)
        .open("data/supervisor.lock")
        .context("已有后台守护进程")?;
    let base = cfg.session_dir;
    let mut dir = base.clone();
    let start = Instant::now();
    let mut restarts = 0;
    let mut recent = std::collections::VecDeque::<Instant>::new();
    loop {
        ensure!(
            !dir.join("meta.json").exists(),
            "会话已存在 {}",
            dir.display()
        );
        fs::create_dir_all(&dir)?;
        if dir.join("stop.signal").exists() {
            return Ok(());
        }
        let mut command = Command::new(std::env::current_exe()?);
        command
            .creation_flags(0x08000000)
            .arg("record")
            .arg("--out")
            .arg(&dir)
            .arg("--spike-threshold")
            .arg(cfg.spike_threshold.to_string())
            .arg("--max-size-mb")
            .arg(cfg.max_size_mb.to_string());
        if cfg.duration_secs > 0 {
            let left = cfg.duration_secs.saturating_sub(start.elapsed().as_secs());
            if left == 0 {
                return Ok(());
            }
            command.arg("--duration-secs").arg(left.to_string());
        }
        if !cfg.enable_hotkey {
            command.arg("--no-hotkey");
        }
        let mut child = command.spawn()?;
        log(
            &dir,
            &format!(
                "supervisor={} recorder={} restart={restarts}",
                std::process::id(),
                child.id()
            ),
        );
        let mut watch = Watch::default();
        let mut stop_wait = 0;
        let mut previous = Instant::now();
        let mut reported = false;
        loop {
            thread::sleep(Duration::from_secs(1));
            let stop = dir.join("stop.signal").exists() || base.join("stop.signal").exists();
            if let Some(result) = child.try_wait()? {
                if result.success() || stop {
                    return Ok(());
                }
                log(&dir, &format!("unexpected exit: {result}"));
                break;
            }
            if stop {
                stop_wait += 1;
                if !dir.join("stop.signal").exists() {
                    let _ = fs::write(dir.join("stop.signal"), "");
                }
            }
            let tick = status(&dir)
                .filter(|v| v["pid"] == child.id())
                .and_then(|v| v["tick"].as_u64());
            let stalled = watch.check(tick);
            let elapsed = previous.elapsed().as_millis();
            previous = Instant::now();
            if elapsed > 4000 || watch.stale == 4 {
                log(
                    &dir,
                    &format!(
                        "supervisor interval_ms={elapsed} stale_checks={} last_tick={}",
                        watch.stale, watch.tick
                    ),
                );
            }
            let beat = serde_json::json!({"ts":chrono::Utc::now().to_rfc3339(),"pid":std::process::id(),
                "recorder":child.id(),"tick":watch.tick,"stale_checks":watch.stale,"interval_ms":elapsed,"restarts":restarts});
            if let Err(err) = crate::storage::write_state(&dir, "supervisor", &beat) {
                if !reported {
                    log(&dir, &format!("supervisor heartbeat failed: {err}"));
                    reported = true;
                }
            }
            if stalled || stop_wait >= 10 {
                log(
                    &dir,
                    &format!(
                        "no progress or stop timeout; last tick={}; stopping own child {}",
                        watch.tick,
                        child.id()
                    ),
                );
                // The Child owns a Windows process handle. Never look up or kill a PID from disk.
                child.kill()?;
                child.wait()?;
                if stop {
                    return Ok(());
                }
                break;
            }
        }
        recent.retain(|t| t.elapsed() < Duration::from_secs(300));
        if recent.len() >= 3 {
            log(&dir, "restart limit reached (3/5min)");
            anyhow::bail!("多次异常退出，请检查 health.log")
        }
        recent.push_back(Instant::now());
        thread::sleep(Duration::from_secs(2));
        if dir.join("stop.signal").exists() || base.join("stop.signal").exists() {
            return Ok(());
        }
        restarts += 1;
        let next = base.with_file_name(format!(
            "{}-recovered-{restarts}",
            base.file_name().unwrap_or_default().to_string_lossy()
        ));
        log(&dir, &format!("recovering to {}", next.display()));
        dir = next;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stalled_tick_and_resume() {
        let mut w = Watch::default();
        assert!(!w.check(Some(7)));
        for _ in 0..9 {
            assert!(!w.check(None));
        }
        assert!(!w.check(Some(8)));
        for _ in 0..9 {
            assert!(!w.check(Some(8)));
        }
        assert!(w.check(Some(8)));
    }
}
