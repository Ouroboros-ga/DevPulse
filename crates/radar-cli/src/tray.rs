#![windows_subsystem = "windows"]

mod handoff;
mod upgrade;

use chrono::{DateTime, Local, Utc};
use serde::Deserialize;
use std::{
    fs::File,
    io::{self, Read},
    os::windows::{fs::MetadataExt, process::CommandExt},
    path::{Path, PathBuf},
    process::Command,
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::*,
    System::{LibraryLoader::GetModuleHandleW, Threading::CreateMutexW},
    UI::{Shell::*, WindowsAndMessaging::*},
};

const ICON: u32 = WM_APP + 1;
const OPEN: u32 = WM_APP + 2;
const REBUILD: u32 = WM_APP + 3;
const CLICK: u32 = WM_APP + 4;

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum State {
    Idle,
    Starting,
    Live,
    Late,
    Stopping,
    Stopped,
    Error,
}

impl State {
    fn title(self) -> &'static str {
        match self {
            Self::Idle => "未开始采集",
            Self::Starting => "等待采样",
            Self::Live => "采集中",
            Self::Late => "采样延迟",
            Self::Stopping => "正在停止",
            Self::Stopped => "已停止",
            Self::Error => "采集中断或心跳异常",
        }
    }
    fn color(self) -> u32 {
        match self {
            Self::Live => 0x42e697,
            Self::Idle | Self::Stopped => 0xb2beca,
            Self::Error => 0xff6365,
            _ => 0xffc758,
        }
    }
}

#[derive(Deserialize)]
struct Beat {
    state: String,
    pid: u32,
    tick: u64,
    ts: DateTime<Utc>,
}

fn classify(b: &Beat, locked: bool, stopping: bool, age_ms: i64) -> State {
    if b.state == "stopped" {
        return State::Stopped;
    }
    if !locked || b.state != "running" || b.pid == 0 || b.tick == 0 {
        return State::Error;
    }
    if stopping {
        return State::Stopping;
    }
    match age_ms {
        -1000..=3999 => State::Live,
        4000..=10000 => State::Late,
        _ => State::Error,
    }
}

fn locked(path: &Path) -> io::Result<bool> {
    match File::open(path) {
        Ok(_) => Ok(false),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) if e.raw_os_error() == Some(ERROR_SHARING_VIOLATION as i32) => Ok(true),
        Err(e) => Err(e),
    }
}

struct Status {
    state: State,
    session: Option<PathBuf>,
    last: String,
    can_start: bool,
    can_stop: bool,
}

fn poll(data: &Path) -> Status {
    let mut s = Status {
        state: State::Error,
        session: None,
        last: String::new(),
        can_start: false,
        can_stop: false,
    };
    let mut read = || -> io::Result<State> {
        let active = locked(&data.join("record.lock"))?;
        s.can_start = !active && !locked(&data.join("supervisor.lock"))?;
        let pointer = data.join("active_session.txt");
        if !pointer.try_exists()? {
            return Ok(if s.can_start {
                State::Idle
            } else {
                State::Starting
            });
        }
        let mut raw = String::new();
        File::open(pointer)?.take(16384).read_to_string(&mut raw)?;
        let dir = PathBuf::from(raw.trim());
        if dir.parent() != Some(data) || dir.metadata()?.file_attributes() & 0x400 != 0 {
            return Ok(State::Error);
        }
        let file = dir.join("heartbeat.json");
        let stopping = dir.join("stop.signal").exists();
        s.session = Some(dir);
        if !file.try_exists()? && active {
            return Ok(State::Starting);
        }
        let mut bytes = Vec::with_capacity(512);
        File::open(file)?.take(16384).read_to_end(&mut bytes)?;
        let b: Beat = serde_json::from_slice(&bytes)?;
        s.can_stop = active && !stopping && b.state == "running" && b.pid != 0 && b.tick != 0;
        let state = classify(&b, active, stopping, (Utc::now() - b.ts).num_milliseconds());
        // A healthy sample needs no per-second tooltip update in Explorer.
        if state != State::Live {
            s.last = format!(
                "\n最后采样  {}",
                b.ts.with_timezone(&Local).format("%m/%d %H:%M:%S")
            );
        }
        Ok(state)
    };
    s.state = read().unwrap_or(State::Error);
    s
}

// A 32-bit icon DIB with a transparent mask. Only created on a state change.
fn badge(state: State) -> HICON {
    let mut dib = [0u32; 10 + 32 * 32 + 32];
    dib[..5].copy_from_slice(&[40, 32, 64, 0x200001, 0]);
    for y in 0..32 {
        for x in 0..32 {
            let a = x as i32 - 15;
            let b = y as i32 - 15;
            let r = a * a + b * b;
            let d = (a - 8).pow(2) + (b - 8).pow(2);
            let color = if d <= 49 {
                if (state == State::Error && a == 8 && b != 10 && (4..=12).contains(&b))
                    || (matches!(state, State::Stopped | State::Idle)
                        && (7..=8).contains(&b)
                        && (4..=12).contains(&a))
                {
                    0x132d3d
                } else {
                    state.color()
                }
            } else if d <= 75 {
                0x132d3d
            } else if !(1..=28).contains(&x) || !(1..=28).contains(&y) || r > 310 {
                continue;
            } else if r < 7 {
                0xffffff
            } else if (a >= 0 && b <= 0 && (a + b).abs() <= 1)
                || ((25..=49).contains(&r) || (100..=151).contains(&r))
                    && !(a > 0 && b < 0 && (a + b).abs() < 5)
            {
                0x52e5c1
            } else {
                0x132d3d
            };
            dib[10 + (31 - y) * 32 + x] = 0xff000000 | color;
        }
    }
    unsafe {
        CreateIconFromResourceEx(
            dib.as_ptr().cast(),
            size_of_val(&dib) as u32,
            1,
            0x30000,
            32,
            32,
            0,
        )
    }
}

struct Tray {
    info: NOTIFYICONDATAW,
    shown: Option<State>,
    panel: PathBuf,
    data: PathBuf,
}

impl Tray {
    fn update(&mut self) {
        let s = poll(&self.data);
        if self.shown == Some(s.state) {
            return;
        }
        let mut info = self.info;
        info.hIcon = badge(s.state);
        if info.hIcon.is_null() {
            return;
        }
        info.szTip.fill(0);
        let tip = wide(&format!("DevPort Radar · {}{}", s.state.title(), s.last));
        info.szTip[..tip.len()].copy_from_slice(&tip);
        unsafe {
            let cmd = if self.shown.is_some() {
                NIM_MODIFY
            } else {
                NIM_ADD
            };
            if Shell_NotifyIconW(cmd, &info) == 0 {
                DestroyIcon(info.hIcon);
                self.shown = None;
                return;
            }
            if !self.info.hIcon.is_null() {
                DestroyIcon(self.info.hIcon);
            }
        }
        self.info = info;
        self.shown = Some(s.state);
    }

    fn launch(&self, action: &str, session: Option<&Path>) {
        let mut command = Command::new(&self.panel);
        command
            .creation_flags(0x08000000)
            .arg(action)
            .env("DEVPORT_RADAR_SESSION_ROOT", self.data.parent().unwrap());
        if let Some(dir) = session {
            command.arg(dir);
        }
        unsafe {
            // Move focus away from the shell flyout before the on-demand UI starts.
            SetForegroundWindow(self.info.hWnd);
            match command.spawn() {
                Ok(child) => {
                    AllowSetForegroundWindow(child.id());
                }
                Err(_) => {
                    MessageBoxW(
                        null_mut(),
                        wide("无法打开 radar-panel.exe，请检查便携目录。").as_ptr(),
                        wide("DevPort Radar").as_ptr(),
                        MB_ICONERROR,
                    );
                }
            }
        }
    }

    unsafe fn menu(&self) {
        let s = poll(&self.data);
        let hwnd = self.info.hWnd;
        let menu = CreatePopupMenu();
        if menu.is_null() {
            return;
        }
        let item = |id, label: &str, enabled| {
            AppendMenuW(
                menu,
                if enabled { MF_STRING } else { MF_GRAYED },
                id,
                wide(label).as_ptr(),
            );
        };
        item(1, &format!("DevPort Radar · {}", s.state.title()), true);
        SetMenuDefaultItem(menu, 1, 0);
        AppendMenuW(menu, MF_SEPARATOR, 0, null());
        item(2, "标记卡顿", matches!(s.state, State::Live | State::Late));
        item(
            3,
            "生成并查看报告",
            s.session.is_some() && !matches!(s.state, State::Starting | State::Stopping),
        );
        item(4, "打开会话目录", s.session.is_some());
        AppendMenuW(menu, MF_SEPARATOR, 0, null());
        item(
            5,
            if s.can_start {
                "开始采集"
            } else {
                "停止采集…"
            },
            s.can_start || s.can_stop,
        );
        item(6, "仅退出托盘（不停止采集）", true);
        let mut p = POINT::default();
        GetCursorPos(&mut p);
        SetForegroundWindow(hwnd);
        let selected = TrackPopupMenu(
            menu,
            TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RIGHTALIGN,
            p.x,
            p.y,
            0,
            hwnd,
            null(),
        );
        DestroyMenu(menu);
        PostMessageW(hwnd, WM_NULL, 0, 0);
        match selected {
            1 => self.launch("open", None),
            2 => self.launch("mark", s.session.as_deref()),
            3 => self.launch("report", s.session.as_deref()),
            4 => self.launch("folder", s.session.as_deref()),
            5 if s.can_start => self.launch("start", None),
            5 => self.launch("stop", s.session.as_deref()),
            6 => {
                DestroyWindow(hwnd);
            }
            _ => {}
        }
    }
}

unsafe extern "system" fn proc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    match msg {
        WM_DESTROY => {
            PostQuitMessage(0);
        }
        ICON => {
            PostMessageW(hwnd, CLICK, w, l);
        }
        _ if msg >= 0xc000 && msg == RegisterWindowMessageW(wide("TaskbarCreated").as_ptr()) => {
            PostMessageW(hwnd, REBUILD, 0, 0);
        }
        _ => return DefWindowProcW(hwnd, msg, w, l),
    }
    0
}

fn main() {
    if let Err(error) = run() {
        if !std::env::args().any(|v| {
            matches!(
                v.as_str(),
                "--probe" | "--background" | "--apply-pending" | "--upgrade-child"
            )
        }) {
            unsafe {
                MessageBoxW(
                    null_mut(),
                    wide(&format!("{error:#}")).as_ptr(),
                    wide("DevPort Radar").as_ptr(),
                    MB_ICONWARNING,
                );
            }
        }
        std::process::exit(1);
    }
}

fn run() -> anyhow::Result<()> {
    let exe = std::env::current_exe()?;
    let bin = exe.parent().unwrap();
    let background = std::env::args().any(|v| v == "--background");
    let local = std::env::args().any(|v| v == "--local");
    let child = local && std::env::args().any(|v| v == "--upgrade-child");
    // The updating parent owns the startup lock until this child's shell icon is ready.
    let gate = if child {
        None
    } else {
        Some(handoff::Gate::acquire()?)
    };
    if std::env::args().any(|v| v == "--apply-pending") {
        return upgrade::activate_recorder(bin);
    }
    let peers = handoff::discover();
    let mut args = std::env::args_os();
    let root = if !local && args.any(|v| v == "--upgrade-dir") {
        let path = PathBuf::from(
            args.next()
                .ok_or_else(|| anyhow::anyhow!("请指定原安装目录"))?,
        );
        anyhow::ensure!(path.is_absolute(), "请提供原安装目录的绝对路径");
        path
    } else {
        handoff::choose(bin, &peers, local)?
    };
    if std::env::args().any(|v| v == "--probe") {
        drop(gate);
        std::process::exit(if !handoff::same(&root, handoff::root(bin)) {
            10
        } else {
            0
        });
    }
    if handoff::reuse(&peers, &root, background) {
        return Ok(());
    }
    if !handoff::same(&root, handoff::root(bin)) {
        return upgrade::install(bin, &root, &peers, background);
    }
    let panel = bin.join("radar-panel.exe");
    if !panel.is_file() {
        anyhow::bail!("缺少 radar-panel.exe，保留原托盘");
    }
    let class_name = handoff::name(bin);
    let name = wide(&class_name);
    let title = wide(&format!("{class_name}|{}", root.display()));
    unsafe {
        // Retain the v2 mutex so a legacy launch from this folder defers to us.
        let mutex = CreateMutexW(null(), 0, name.as_ptr());
        if mutex.is_null() {
            return Err(io::Error::last_os_error().into());
        }
        let instance = GetModuleHandleW(null());
        let class = WNDCLASSW {
            hInstance: instance,
            lpszClassName: name.as_ptr(),
            lpfnWndProc: Some(proc),
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return Err(io::Error::last_os_error().into());
        }
        let hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW,
            name.as_ptr(),
            title.as_ptr(),
            WS_POPUP,
            0,
            0,
            0,
            0,
            null_mut(),
            null_mut(),
            instance,
            null(),
        );
        if hwnd.is_null() {
            return Err(io::Error::last_os_error().into());
        }
        let mut tray = Tray {
            info: NOTIFYICONDATAW {
                cbSize: size_of::<NOTIFYICONDATAW>() as u32,
                hWnd: hwnd,
                uID: 1,
                uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP,
                uCallbackMessage: ICON,
                ..Default::default()
            },
            shown: None,
            panel,
            data: root.join("data"),
        };
        handoff::publish(hwnd)?;
        if SetTimer(hwnd, 1, 2500, None) == 0 {
            return Err(io::Error::last_os_error().into());
        }
        tray.update();
        if tray.shown.is_none() && (child || !peers.is_empty()) {
            anyhow::bail!("新托盘注册失败，保留旧托盘");
        }
        let retired = handoff::retire(&peers, &root);
        drop(peers);
        drop(gate);
        if !retired {
            let mut notice = tray.info;
            notice.uFlags = NIF_INFO;
            notice.dwInfoFlags = NIIF_WARNING;
            let text = wide("旧托盘未响应，已保留旧进程。采集继续运行。");
            notice.szInfo[..text.len()].copy_from_slice(&text);
            Shell_NotifyIconW(NIM_MODIFY, &notice);
        }
        if !background {
            tray.launch("open", None);
        }
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            match msg.message {
                WM_TIMER if msg.hwnd == hwnd => tray.update(),
                REBUILD => {
                    tray.shown = None;
                    tray.update();
                }
                OPEN => tray.launch("open", None),
                CLICK => match msg.lParam as u32 {
                    WM_LBUTTONUP => tray.launch("open", None),
                    WM_RBUTTONUP => tray.menu(),
                    _ => {}
                },
                _ => {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
        Shell_NotifyIconW(NIM_DELETE, &tray.info);
        DestroyIcon(tray.info.hIcon);
        CloseHandle(mutex);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lifecycle() {
        let mut b = Beat {
            state: "running".into(),
            pid: 1,
            tick: 1,
            ts: Utc::now(),
        };
        assert_eq!(classify(&b, true, false, 0), State::Live);
        assert_eq!(classify(&b, false, false, 0), State::Error);
        assert_eq!(classify(&b, true, false, 4000), State::Late);
        assert_eq!(classify(&b, true, false, 10001), State::Error);
        assert_eq!(classify(&b, true, true, 0), State::Stopping);
        b.state = "stopped".into();
        assert_eq!(classify(&b, false, true, 0), State::Stopped);
    }

    #[test]
    fn icons_load_and_release() {
        for state in [State::Live, State::Late, State::Error, State::Stopped] {
            let icon = badge(state);
            assert!(!icon.is_null());
            assert_ne!(unsafe { DestroyIcon(icon) }, 0);
        }
    }
}
