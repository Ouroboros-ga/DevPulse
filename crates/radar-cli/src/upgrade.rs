//! Portable installation updates. Only these package files are eligible for replacement.
//! The collector, supervisor, startup link and data directory are never stopped or moved.
use crate::{
    handoff::{self, Peer, REVISION},
    locked,
};
use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    fs, io,
    os::windows::{fs::MetadataExt, process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command},
    thread::sleep,
    time::Duration,
};

const MANIFEST: &str = "radar-release.json";
const PENDING: &str = "radar-next.exe";
const TRAY: &str = "radar-tray.exe";
const LAUNCH: &str = "scripts/start-background.ps1";
const FILES: &[&str] = &[
    "radar.exe",
    "radar-panel.exe",
    "scripts/mark-lag.ps1",
    "scripts/generate-report.ps1",
    "scripts/stop-recording.ps1",
    "scripts/login-start.ps1",
    "0-升级或打开面板.bat",
    "1-启动后台监测.bat",
    "2-环境体检与实时快照.bat",
    "3-手动记录一次卡顿打点.bat",
    "4-生成并打开可视化报告.bat",
    "5-停止后台监测.bat",
    "6-启用登录自启动.bat",
    "7-关闭登录自启动.bat",
    "README-使用说明.txt",
    TRAY,
    LAUNCH,
];

#[derive(Deserialize)]
struct Manifest {
    product: String,
    version: String,
    revision: usize,
    files: BTreeMap<String, String>,
}

fn plain(path: &Path, directory: bool) -> Result<()> {
    let info =
        fs::symlink_metadata(path).with_context(|| format!("无法读取 {}", path.display()))?;
    ensure!(
        info.file_attributes() & 0x400 == 0 && info.is_dir() == directory,
        "不支持链接或异常路径 {}",
        path.display()
    );
    if !directory {
        ensure!(info.len() < 64 * 1024 * 1024, "文件过大 {}", path.display());
    }
    Ok(())
}

fn hash(path: &Path) -> Result<String> {
    plain(path, false)?;
    Ok(handoff::sha256(&fs::read(path)?)?)
}

fn manifest(root: &Path) -> Result<Manifest> {
    let file = root.join(MANIFEST);
    plain(&file, false)?;
    let m: Manifest = serde_json::from_slice(&fs::read(file)?)?;
    ensure!(
        (m.product == "DevPulse" || (m.revision <= 4 && m.product == "DevPort Radar"))
            && m.files.len() == FILES.len()
            && FILES.iter().all(|key| m.files.contains_key(*key)),
        "安装包文件清单不匹配"
    );
    Ok(m)
}

fn validate_target(root: &Path) -> Result<usize> {
    ensure!(
        root.is_absolute() && !root.to_string_lossy().starts_with(r"\\"),
        "请使用本机原安装目录"
    );
    plain(root, true)?;
    plain(&root.join("scripts"), true)?;
    plain(&root.join(LAUNCH), false)?;
    plain(&root.join("scripts/login-start.ps1"), false)?;
    plain(&root.join("radar.exe"), false)?;
    if root.join(MANIFEST).try_exists()? {
        let m = manifest(root)?;
        ensure!(
            hash(&root.join(TRAY))? == m.files[TRAY],
            "原托盘与版本清单不匹配"
        );
        return Ok(m.revision);
    }
    // Packages distributed before there was a release manifest.
    let revision = if root.join(TRAY).try_exists()? {
        match hash(&root.join(TRAY))?.as_str() {
            "13953EF4C4751DA852B8F4EADBB15488CE29DA85F914F8FC356C5C23A18789C4"
            | "BD5F04704B44079DA086E9AACE8922FB582FEFA9F23CF599FBEFA24D88DE60FD" => 1,
            "453FAB5F9D0B0CC803E3E807FF0553340A85913023887FE1A216C3A332FA89E8"
            | "EFEC68269A6C9D751B8A14B7BF306A1C761903FADA96F30D0928F83D15946C4A" => 2,
            "0C187B971FCEB90EF16556BB8FAD086AA36ED4B2A9AFE4C8A73F606303B014DF" => 3,
            _ => bail!("无法确认原托盘版本，未覆盖文件"),
        }
    } else {
        ensure!(
            matches!(
                hash(&root.join("radar.exe"))?.as_str(),
                "1B2A3950FA628D3A13B320EF85BD4F17593B949BE244F4E55722AC1116354024"
                    | "688418C59C4498B87B3A52702A24A825530127DA9FE482A900F11137C0AEF1E1"
            ),
            "无法识别旧版采集目录"
        );
        0
    };
    Ok(revision)
}

pub fn login_root(bin: &Path) -> Option<PathBuf> {
    let out = Command::new(bin.join("radar-panel.exe"))
        .arg("--login-root")
        .creation_flags(0x08000000)
        .output()
        .ok()?;
    let dir = PathBuf::from(String::from_utf8(out.stdout).ok()?);
    (out.status.success() && dir.is_absolute() && dir.join(LAUNCH).is_file()).then_some(dir)
}

fn busy(root: &Path) -> Result<bool> {
    Ok(locked(&root.join("data/record.lock"))? || locked(&root.join("data/supervisor.lock"))?)
}

fn verify_recorder(path: &Path) -> Result<()> {
    let out = Command::new(path)
        .creation_flags(0x08000000)
        .arg("--version")
        .output()?;
    ensure!(
        out.status.success()
            && String::from_utf8_lossy(&out.stdout)
                .trim()
                .ends_with(env!("CARGO_PKG_VERSION")),
        "新版采集器未通过版本检查"
    );
    Ok(())
}

struct Update {
    root: PathBuf,
    work: PathBuf,
    // The boolean records whether the original existed, including during upgrades
    // from pre-panel builds. The backup never contains any session data.
    changes: Vec<(&'static str, bool)>,
    applied: usize,
}

impl Update {
    fn new(root: &Path) -> Result<Self> {
        let work = root.join(format!(
            ".radar-backup-{}-{}",
            chrono::Local::now().format("%Y%m%d-%H%M%S-%3f"),
            std::process::id()
        ));
        fs::create_dir(&work)?;
        fs::create_dir(work.join("scripts"))?;
        fs::create_dir_all(work.join("staged/scripts"))?;
        Ok(Self {
            root: root.to_owned(),
            work,
            changes: Vec::new(),
            applied: 0,
        })
    }

    fn stage(&mut self, from: &Path, name: &'static str, expected: &str) -> Result<()> {
        let target = self.root.join(name);
        let staged = self.work.join("staged").join(name);
        plain(from, false)?;
        fs::copy(from, &staged)?;
        ensure!(
            hash(&staged)? == expected,
            "文件校验失败 {}",
            from.display()
        );
        let existed = target.try_exists()?;
        if existed {
            let old = hash(&target)?;
            if old == expected {
                fs::remove_file(staged)?;
                return Ok(());
            }
            let backup = self.work.join(name);
            fs::copy(&target, &backup)?;
            ensure!(hash(&backup)? == old, "备份校验失败 {name}");
        }
        self.changes.push((name, existed));
        Ok(())
    }

    fn apply(&mut self) -> Result<()> {
        for (name, _) in &self.changes {
            // Staging inside the install directory keeps each rename on one volume.
            fs::rename(self.work.join("staged").join(name), self.root.join(name))
                .with_context(|| format!("无法更新 {name}，请检查占用或目录权限"))?;
            self.applied += 1;
        }
        Ok(())
    }

    fn rollback(&self) -> Result<()> {
        let mut failed = Vec::new();
        for &(name, existed) in self.changes[..self.applied].iter().rev() {
            let target = self.root.join(name);
            let result = if existed {
                fs::rename(self.work.join(name), target)
            } else {
                fs::remove_file(target)
            };
            if result.is_err() {
                failed.push(name);
            }
        }
        ensure!(
            failed.is_empty(),
            "文件恢复失败 {failed:?}，备份保留在 {}",
            self.work.display()
        );
        Ok(())
    }
}

// Called from the installed launcher before it starts the supervisor. Never try to
// rename either live collector process, even when the filesystem would permit it.
pub fn activate_recorder(root: &Path) -> Result<()> {
    let pending = root.join(PENDING);
    if !pending.try_exists()? || busy(root)? {
        return Ok(());
    }
    let m = manifest(root)?;
    ensure!(
        m.revision == REVISION
            && m.version == env!("CARGO_PKG_VERSION")
            && hash(&pending)? == m.files["radar.exe"],
        "待更新采集器校验失败"
    );
    verify_recorder(&pending)?;
    let mut tx = Update::new(root)?;
    tx.stage(&pending, "radar.exe", &m.files["radar.exe"])?;
    if busy(root)? {
        return Ok(());
    }
    if let Err(error) = tx
        .apply()
        .and_then(|_| verify_recorder(&root.join("radar.exe")))
    {
        tx.rollback()?;
        return Err(error);
    }
    fs::remove_file(pending)?;
    Ok(())
}

fn spawn(root: &Path, background: bool, child: bool) -> io::Result<Child> {
    let mut command = Command::new(root.join(TRAY));
    command.current_dir(root).creation_flags(0x08000000);
    if background {
        command.arg("--background");
    }
    if child {
        command.args(["--local", "--upgrade-child"]);
    } else {
        command.arg("--local");
    }
    command.spawn()
}

fn start_installed(root: &Path, background: bool) -> Result<()> {
    let mut child = spawn(root, background, true)?;
    for _ in 0..80 {
        if handoff::ready(child.id(), root) {
            return Ok(());
        }
        if child.try_wait()?.is_some() {
            bail!("新托盘启动失败");
        }
        sleep(Duration::from_millis(50));
    }
    // Only this newly spawned tray is eligible for cleanup. Never touch radar.exe.
    handoff::close_child(child.id(), root);
    for _ in 0..30 {
        if child.try_wait()?.is_some() {
            break;
        }
        sleep(Duration::from_millis(50));
    }
    bail!("未确认新托盘图标")
}

pub fn install(bin: &Path, root: &Path, peers: &[Peer], background: bool) -> Result<()> {
    let previous = validate_target(root)?;
    ensure!(previous <= REVISION, "原目录版本更新，禁止降级");
    if previous == REVISION {
        return start_installed(root, background);
    }
    plain(&bin.join("scripts"), true)?;
    let m = manifest(bin)?;
    ensure!(
        m.revision == REVISION && m.version == env!("CARGO_PKG_VERSION"),
        "新版托盘与文件清单不匹配"
    );
    let mut tx = Update::new(root)?;
    let running = busy(root)?;
    for &name in FILES {
        let target = if name == "radar.exe" && running {
            if hash(&root.join(name))? == m.files[name] {
                ensure!(
                    hash(&bin.join(name))? == m.files[name],
                    "新版采集器校验失败"
                );
                continue;
            }
            PENDING
        } else {
            name
        };
        tx.stage(&bin.join(name), target, &m.files[name])?;
    }
    tx.stage(&bin.join(MANIFEST), MANIFEST, &hash(&bin.join(MANIFEST))?)?;
    verify_recorder(&bin.join("radar.exe"))?;
    ensure!(running || !busy(root)?, "采集状态已变化，请重试升级");
    let restart = handoff::has_peer(peers, root);
    ensure!(handoff::retire(peers, root), "旧托盘未退出，未替换文件");
    if let Err(error) = tx.apply().and_then(|_| start_installed(root, background)) {
        tx.rollback().context(format!("升级失败 {error:#}"))?;
        if restart && root.join(TRAY).exists() {
            spawn(root, true, false).context("旧版已恢复，托盘未能重新启动")?;
        }
        bail!("升级失败，已恢复原文件。{error:#}");
    }
    Ok(())
}
