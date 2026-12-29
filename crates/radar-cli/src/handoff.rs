//! Startup-only tray negotiation. No recorder control messages or process termination rights.
use super::{locked, wide, OPEN};
use std::{
    collections::hash_map::DefaultHasher,
    ffi::OsString,
    hash::{Hash, Hasher},
    io,
    os::windows::{
        ffi::OsStringExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::{Path, PathBuf},
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::*,
    Security::{
        Cryptography::{BCryptHash, BCRYPT_SHA256_ALG_HANDLE},
        *,
    },
    System::Threading::*,
    UI::{Shell::*, WindowsAndMessaging::*},
};

// Bump on each incompatible or improved tray release. Legacy WinForms = 1, native = 2.
pub const REVISION: usize = 5;
// Keep the original identifiers so DevPulse can find and replace older trays.
const PROPERTY: &str = "DevPortRadar.TrayRevision";
const PREFIX: &str = "DevPortRadarTray.";

pub fn name(bin: &Path) -> String {
    let mut hash = DefaultHasher::new();
    bin.to_string_lossy().to_lowercase().hash(&mut hash);
    format!("{PREFIX}{:016x}", hash.finish())
}

pub fn root(bin: &Path) -> &Path {
    if bin.ends_with("target/release") && bin.join("../../scripts/start-background.ps1").is_file() {
        bin.parent().unwrap().parent().unwrap()
    } else {
        bin
    }
}

pub struct Gate(OwnedHandle);

impl Gate {
    pub fn acquire() -> io::Result<Self> {
        unsafe {
            let raw = CreateMutexW(null(), 0, wide(r"Local\DevPortRadar.TrayStartup").as_ptr());
            if raw.is_null() {
                return Err(io::Error::last_os_error());
            }
            let guard = OwnedHandle::from_raw_handle(raw);
            match WaitForSingleObject(raw, 10000) {
                WAIT_OBJECT_0 | WAIT_ABANDONED => Ok(Self(guard)),
                _ => Err(io::Error::new(io::ErrorKind::TimedOut, "托盘启动超时")),
            }
        }
    }
}

impl Drop for Gate {
    fn drop(&mut self) {
        unsafe {
            ReleaseMutex(self.0.as_raw_handle());
        }
    }
}

unsafe fn user(process: HANDLE, storage: &mut [usize; 32]) -> Option<PSID> {
    let mut raw = null_mut();
    if OpenProcessToken(process, TOKEN_QUERY, &mut raw) == 0 {
        return None;
    }
    let _token = OwnedHandle::from_raw_handle(raw);
    let mut length = 0;
    if GetTokenInformation(
        raw,
        TokenUser,
        storage.as_mut_ptr().cast(),
        size_of_val(storage) as u32,
        &mut length,
    ) == 0
    {
        return None;
    }
    Some((*(storage.as_ptr().cast::<TOKEN_USER>())).User.Sid)
}

// WinForms has no private window class. Only accept the two shipped builds, and
// only the thread owning their verified notification icon.
fn known_managed(exe: &Path) -> bool {
    use std::io::Read;
    let mut bytes = Vec::new();
    if std::fs::File::open(exe)
        .and_then(|f| f.take(65536).read_to_end(&mut bytes))
        .is_err()
    {
        return false;
    }
    matches!(
        sha256(&bytes).as_deref(),
        Ok(
            "13953EF4C4751DA852B8F4EADBB15488CE29DA85F914F8FC356C5C23A18789C4"
                | "BD5F04704B44079DA086E9AACE8922FB582FEFA9F23CF599FBEFA24D88DE60FD"
        )
    )
}

pub fn sha256(bytes: &[u8]) -> io::Result<String> {
    let mut digest = [0u8; 32];
    if unsafe {
        BCryptHash(
            BCRYPT_SHA256_ALG_HANDLE,
            null(),
            0,
            bytes.as_ptr(),
            bytes.len() as u32,
            digest.as_mut_ptr(),
            digest.len() as u32,
        )
    } != 0
    {
        return Err(io::Error::other("无法校验安装包"));
    }
    let hex = digest
        .iter()
        .map(|v| format!("{v:02X}"))
        .collect::<String>();
    Ok(hex)
}

pub struct Peer {
    hwnd: HWND,
    pid: u32,
    tid: u32,
    process: OwnedHandle,
    bin: PathBuf,
    root: PathBuf,
    revision: usize,
}

unsafe fn inspect(hwnd: HWND) -> Option<Peer> {
    let mut class = [0u16; 128];
    let n = GetClassNameW(hwnd, class.as_mut_ptr(), class.len() as i32);
    let class = String::from_utf16_lossy(&class[..n as usize]);
    let managed = class.starts_with("WindowsForms10.");
    if !managed && !class.starts_with(PREFIX) {
        return None;
    }
    let mut pid = 0;
    let tid = GetWindowThreadProcessId(hwnd, &mut pid);
    if tid == 0 || pid == std::process::id() {
        return None;
    }
    let raw = OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
        0,
        pid,
    );
    if raw.is_null() {
        return None;
    }
    let process = OwnedHandle::from_raw_handle(raw);
    let mut path = vec![0u16; 32768];
    let mut len = path.len() as u32;
    if QueryFullProcessImageNameW(raw, 0, path.as_mut_ptr(), &mut len) == 0 {
        return None;
    }
    let exe = PathBuf::from(OsString::from_wide(&path[..len as usize]));
    let file = exe.file_name()?.to_str()?;
    if !file.eq_ignore_ascii_case("radar-tray.exe")
        && !file.eq_ignore_ascii_case("radar-tray-update.exe")
    {
        return None;
    }
    let mut a = [0usize; 32];
    let mut b = [0usize; 32];
    if EqualSid(user(raw, &mut a)?, user(GetCurrentProcess(), &mut b)?) == 0 {
        return None;
    }

    let bin = exe.parent()?.to_owned();
    let mut folder = root(&bin).to_owned();
    let revision = if managed {
        if !registered(hwnd) || !known_managed(&exe) {
            return None;
        }
        1
    } else {
        if class != name(&bin) {
            return None;
        }
        let rev = GetPropW(hwnd, wide(PROPERTY).as_ptr()) as usize;
        if rev >= 3 {
            let n = GetWindowTextW(hwnd, path.as_mut_ptr(), path.len() as i32);
            let title = String::from_utf16(&path[..n as usize]).ok()?;
            folder = PathBuf::from(title.strip_prefix(&format!("{class}|"))?);
            if !folder.is_absolute() || folder.to_string_lossy().starts_with(r"\\") {
                return None;
            }
        }
        rev.max(2)
    };
    Some(Peer {
        hwnd,
        pid,
        tid,
        process,
        bin,
        root: folder,
        revision,
    })
}

fn registered(hwnd: HWND) -> bool {
    let id = NOTIFYICONIDENTIFIER {
        cbSize: size_of::<NOTIFYICONIDENTIFIER>() as u32,
        hWnd: hwnd,
        uID: 1,
        ..Default::default()
    };
    unsafe { Shell_NotifyIconGetRect(&id, &mut RECT::default()) >= 0 }
}

unsafe extern "system" fn collect(hwnd: HWND, context: LPARAM) -> i32 {
    if let Some(peer) = inspect(hwnd) {
        (*(context as *mut Vec<Peer>)).push(peer);
    }
    1
}

pub fn discover() -> Vec<Peer> {
    let mut peers = Vec::new();
    unsafe {
        EnumWindows(Some(collect), (&mut peers as *mut Vec<Peer>) as LPARAM);
    }
    peers
}

pub fn same(a: &Path, b: &Path) -> bool {
    a.to_string_lossy().to_lowercase() == b.to_string_lossy().to_lowercase()
}

fn active(folder: &Path) -> bool {
    let data = folder.join("data");
    locked(&data.join("record.lock")).unwrap_or(false)
        || locked(&data.join("supervisor.lock")).unwrap_or(false)
}

pub fn choose(bin: &Path, peers: &[Peer], local: bool) -> io::Result<PathBuf> {
    let own = root(bin);
    if local || own != bin || active(own) {
        return Ok(own.to_owned());
    }
    // A package that already has a bound tray must keep that binding across launches.
    if let Some(p) = peers.iter().find(|p| same(&p.bin, bin)) {
        return Ok(p.root.clone());
    }
    if own.join("data/active_session.txt").exists() {
        return Ok(own.to_owned());
    }
    let mut candidates = peers.iter().filter(|p| active(&p.root));
    if let Some(first) = candidates.next() {
        if candidates.all(|p| same(&p.root, &first.root)) {
            return Ok(first.root.clone());
        }
        return Err(io::Error::other(
            "存在多个采集目录，未自动接管。请从目标目录启动托盘。",
        ));
    }
    if bin.join("radar-release.json").is_file() {
        if let Some(first) = peers.first() {
            if peers.iter().all(|p| same(&p.root, &first.root)) {
                return Ok(first.root.clone());
            }
            return Err(io::Error::other("发现多个托盘，无法确定要升级的目录。"));
        }
        if let Some(installed) = crate::upgrade::login_root(bin) {
            return Ok(installed);
        }
    }
    Ok(own.to_owned())
}

pub fn ready(pid: u32, root: &Path) -> bool {
    let class = wide(&name(root));
    unsafe {
        let hwnd = FindWindowW(class.as_ptr(), null());
        let mut owner = 0;
        !hwnd.is_null()
            && GetWindowThreadProcessId(hwnd, &mut owner) != 0
            && owner == pid
            && GetPropW(hwnd, wide(PROPERTY).as_ptr()) as usize == REVISION
            && registered(hwnd)
    }
}

pub fn has_peer(peers: &[Peer], root: &Path) -> bool {
    peers.iter().any(|p| same(&p.root, root))
}

pub fn close_child(pid: u32, root: &Path) {
    unsafe {
        let hwnd = FindWindowW(wide(&name(root)).as_ptr(), null());
        let mut owner = 0;
        if !hwnd.is_null() && GetWindowThreadProcessId(hwnd, &mut owner) != 0 && owner == pid {
            PostMessageW(hwnd, WM_CLOSE, 0, 0);
        }
    }
}

pub fn reuse(peers: &[Peer], root: &Path, background: bool) -> bool {
    let current = peers
        .iter()
        .filter(|p| same(&p.root, root))
        .max_by_key(|p| p.revision);
    if let Some(p) = current.filter(|p| p.revision >= REVISION) {
        // A legacy program may have been started again after a successful upgrade.
        if registered(p.hwnd) {
            retire(peers, root);
        }
        if !background {
            unsafe {
                PostMessageW(p.hwnd, OPEN, 0, 0);
            }
        }
        return true;
    }
    false
}

pub fn publish(hwnd: HWND) -> io::Result<()> {
    if unsafe { SetPropW(hwnd, wide(PROPERTY).as_ptr(), REVISION as HANDLE) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

pub fn retire(peers: &[Peer], root: &Path) -> bool {
    let mut ok = true;
    for p in peers
        .iter()
        .filter(|p| same(&p.root, root) && p.revision < REVISION)
    {
        unsafe {
            let handle = p.process.as_raw_handle();
            if WaitForSingleObject(handle, 0) == WAIT_OBJECT_0 {
                continue;
            }
            let mut pid = 0;
            if GetWindowThreadProcessId(p.hwnd, &mut pid) != p.tid || pid != p.pid {
                ok = false;
                continue;
            }
            let sent = if p.revision == 1 {
                PostThreadMessageW(p.tid, WM_QUIT, 0, 0)
            } else {
                PostMessageW(p.hwnd, WM_CLOSE, 0, 0)
            };
            if sent == 0 || WaitForSingleObject(handle, 3000) != WAIT_OBJECT_0 {
                ok = false;
            }
        }
    }
    ok
}
