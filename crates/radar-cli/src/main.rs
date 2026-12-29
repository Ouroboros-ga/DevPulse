mod detect;
mod diagnosis;
mod display;
mod recorder;
mod report;
mod storage;
mod supervisor;
mod system_events;

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;

use anyhow::{Context, Result};
use chrono::Utc;
use clap::{Parser, Subcommand};
use radar_core::doctor::run_doctor;
use radar_core::RadarEngine;

#[derive(Parser)]
#[command(
    name = "radar",
    version,
    about = "DevPort & Agent Radar — Windows 本地开发端口与 AI Agent 资源诊断工具"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// 实时全栈快照（卡顿指数 + Agent 会话 + 监听端口 + 重复 MCP / 孤儿）
    Snapshot {
        /// 输出 JSON 格式
        #[arg(long)]
        json: bool,
    },
    /// 本地开发端口与冲突诊断雷达
    Ports {
        /// 显示所有监听端口（默认优先突出开发端口）
        #[arg(long)]
        all: bool,
        #[arg(long)]
        json: bool,
    },
    /// Agent 进程树、重复 MCP 链与宿主膨胀分析
    Agents {
        #[arg(long)]
        json: bool,
    },
    /// Windows 开发环境体检（Dev Drive / C: 空间 / WinNAT / PowerShell 启动耗时 / 重复 MCP）
    Doctor {
        #[arg(long)]
        json: bool,
    },
    /// 启动持续飞行记录器（适合 1~2 天后台监测）
    Record {
        /// 会话输出目录（默认 data/session-<时间戳>）
        #[arg(long)]
        out: Option<PathBuf>,
        /// 最长运行秒数（0 表示持续运行直到 Ctrl+C 或 stop.signal）
        #[arg(long, default_value_t = 0)]
        duration_secs: u64,
        /// 资源压力分段阈值（0..=100）
        #[arg(long, default_value_t = 28.0)]
        spike_threshold: f32,
        /// 当前会话滚动数据预算 MiB
        #[arg(long, default_value_t = 768)]
        max_size_mb: u64,
        /// 禁用全局热键（适合无桌面环境/冒烟测试）
        #[arg(long)]
        no_hotkey: bool,
        /// 使用独立守护进程监测采样心跳
        #[arg(long)]
        supervise: bool,
    },
    /// 检查最后一次采样、心跳时效与自身开销
    Status {
        #[arg(long)]
        session: Option<PathBuf>,
    },
    /// 向当前运行中的记录会话写入一个手动卡顿打点
    Mark {
        /// 可选备注说明（如 "切分支后鼠标卡了 3 秒"）
        note: Option<String>,
        /// 指定会话目录（默认读取 data/active_session.txt）
        #[arg(long)]
        session: Option<PathBuf>,
    },
    /// 从原始指标重新计算，另存报告，不改变原会话
    Replay {
        #[arg(long)]
        session: PathBuf,
        #[arg(long)]
        out: PathBuf,
        /// 仅用于本机历史会话，按记录时间查询本机 Windows System 日志
        #[arg(long)]
        local_events: bool,
    },
    /// 根据记录会话生成 report.md 和离线交互式 report.html
    Report {
        /// 会话目录（默认读取 data/active_session.txt）
        #[arg(long)]
        session: Option<PathBuf>,
    },
}

fn resolve_session_dir(explicit: Option<PathBuf>) -> Result<PathBuf> {
    if let Some(p) = explicit {
        return Ok(p);
    }
    let pointer = PathBuf::from("data").join("active_session.txt");
    if pointer.exists() {
        let raw = fs::read_to_string(&pointer)
            .with_context(|| format!("读取 {} 失败", pointer.display()))?;
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return Ok(PathBuf::from(trimmed));
        }
    }
    // 兜底找 data/ 下最新的 session-* 目录
    let data_dir = PathBuf::from("data");
    if data_dir.is_dir() {
        let mut sessions: Vec<PathBuf> = fs::read_dir(&data_dir)?
            .filter_map(|e| e.ok().map(|e| e.path()))
            .filter(|p| p.is_dir() && p.join("metrics.jsonl").exists())
            .collect();
        sessions.sort();
        if let Some(last) = sessions.pop() {
            return Ok(last);
        }
    }
    anyhow::bail!("未找到活跃的记录会话，请先运行 `radar record` 或用 `--session` 指定目录");
}

fn main() -> Result<()> {
    let cli = Cli::parse();

    match cli.command {
        Commands::Snapshot { json } => {
            let mut engine = RadarEngine::new(false);
            engine.warm_up(300);
            let spawns = engine.poll_short_lived_pids();
            let snap = engine.capture_full_snapshot(&spawns);
            if json {
                println!("{}", serde_json::to_string_pretty(&snap)?);
            } else {
                display::print_snapshot(&snap);
            }
        }
        Commands::Ports { all, json } => {
            let mut engine = RadarEngine::new(false);
            engine.warm_up(250);
            let spawns = engine.poll_short_lived_pids();
            let snap = engine.capture_full_snapshot(&spawns);
            if json {
                println!("{}", serde_json::to_string_pretty(&snap.ports)?);
            } else {
                display::print_ports(&snap.ports, all);
            }
        }
        Commands::Agents { json } => {
            let mut engine = RadarEngine::new(false);
            engine.warm_up(300);
            let spawns = engine.poll_short_lived_pids();
            let snap = engine.capture_full_snapshot(&spawns);
            if json {
                println!("{}", serde_json::to_string_pretty(&snap.agents)?);
            } else {
                display::print_agents(&snap.agents);
            }
        }
        Commands::Doctor { json } => {
            let mut engine = RadarEngine::new(false);
            engine.warm_up(250);
            let spawns = engine.poll_short_lived_pids();
            let snap = engine.capture_full_snapshot(&spawns);
            let report = run_doctor(
                snap.logical_cores,
                snap.total_ram_gb,
                &snap.ports,
                &snap.agents,
            );
            if json {
                println!("{}", serde_json::to_string_pretty(&report)?);
            } else {
                display::print_doctor(&report);
            }
        }
        Commands::Record {
            out,
            duration_secs,
            spike_threshold,
            max_size_mb,
            no_hotkey,
            supervise,
        } => {
            let session_dir = out.unwrap_or_else(|| {
                let stamp = chrono::Local::now().format("%Y%m%d-%H%M%S");
                PathBuf::from("data").join(format!("session-{stamp}"))
            });
            let cfg = recorder::RecorderConfig {
                session_dir,
                duration_secs,
                spike_threshold,
                max_size_mb,
                enable_hotkey: !no_hotkey,
            };
            if supervise {
                supervisor::run(cfg)?;
            } else {
                recorder::run_recorder(cfg)?;
            }
        }
        Commands::Status { session } => {
            let dir = resolve_session_dir(session)?;
            let mut info = supervisor::status(&dir).context("会话无心跳，无法确认正在记录")?;
            let age = supervisor::age_secs(&info)?;
            if info["state"] == "running" && !(0..=10).contains(&age) {
                info["state"] = "stale".into();
            }
            info["age_secs"] = age.into();
            for (key, file) in [
                ("supervisor", "supervisor.json"),
                ("system", "system-status.json"),
            ] {
                if let Some(mut state) = fs::read(dir.join(file))
                    .ok()
                    .and_then(|buf| serde_json::from_slice::<serde_json::Value>(&buf).ok())
                {
                    if key == "supervisor" {
                        state["age_secs"] = supervisor::age_secs(&state).ok().into();
                    }
                    info[key] = state;
                }
            }
            info["session"] = dir.display().to_string().into();
            println!("{}", serde_json::to_string_pretty(&info)?);
        }
        Commands::Mark { note, session } => {
            let session_dir = resolve_session_dir(session)?;
            let info = supervisor::status(&session_dir).context("没有可用的采集心跳")?;
            anyhow::ensure!(
                info["state"] == "running" && (0..=10).contains(&supervisor::age_secs(&info)?),
                "记录已停止或心跳过期"
            );
            let inbox = session_dir.join("marks_inbox.jsonl");
            let mut f = OpenOptions::new().create(true).append(true).open(&inbox)?;
            let line = serde_json::json!({
                "ts": Utc::now().to_rfc3339(),
                "trigger": "manual_cli",
                "note": note.unwrap_or_else(|| "手动打点：感到卡顿".to_string()),
            });
            writeln!(f, "{line}")?;
            println!("已写入打点到 {}", inbox.display());
        }
        Commands::Replay {
            session,
            out,
            local_events,
        } => {
            fs::create_dir_all(&out)?;
            anyhow::ensure!(
                fs::canonicalize(&session)? != fs::canonicalize(&out)?,
                "请指定独立回放目录"
            );
            report::generate(&session, &out, local_events)?;
            println!("回放结果 {}", out.display());
        }
        Commands::Report { session } => {
            let session_dir = resolve_session_dir(session)?;
            report::generate(&session_dir, &session_dir, false)?;
            let (md_path, html_path) = (
                session_dir.join("report.md"),
                session_dir.join("report.html"),
            );
            println!("报告已生成：");
            println!("  Markdown: {}", md_path.display());
            println!("  HTML:     {}", html_path.display());
        }
    }

    Ok(())
}
