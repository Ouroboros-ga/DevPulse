use std::collections::HashSet;
use std::ffi::OsString;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use anyhow::{anyhow, Result};
use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Foundation::{
    CloseHandle, GetLastError, SetLastError, ERROR_SUCCESS, ERROR_TIMEOUT, FILETIME, HANDLE,
    LPARAM, WPARAM,
};
use windows::Win32::System::Performance::{
    PdhAddEnglishCounterW, PdhCloseQuery, PdhCollectQueryData, PdhGetFormattedCounterValue,
    PdhOpenQueryW, PDH_CSTATUS_NEW_DATA, PDH_CSTATUS_VALID_DATA, PDH_FMT_COUNTERVALUE,
    PDH_FMT_DOUBLE,
};
use windows::Win32::System::ProcessStatus::{
    K32EnumProcesses, K32GetPerformanceInfo, PERFORMANCE_INFORMATION,
};
use windows::Win32::System::Threading::{
    GetCurrentThread, GetProcessTimes, OpenProcess, QueryFullProcessImageNameW, SetThreadPriority,
    PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION, THREAD_PRIORITY_ABOVE_NORMAL,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    RegisterHotKey, UnregisterHotKey, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_F9,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetForegroundWindow, GetMessageW, GetWindowThreadProcessId, SendMessageTimeoutW, MSG,
    SMTO_ABORTIFHUNG, WM_HOTKEY, WM_NULL,
};

/// RAII Win32 HANDLE 包装，确保长期运行时零句柄泄漏
pub struct OwnedHandle(pub HANDLE);

impl Drop for OwnedHandle {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            unsafe {
                let _ = CloseHandle(self.0);
            }
        }
    }
}

fn to_wide(s: &str) -> Vec<u16> {
    std::ffi::OsStr::new(s)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

fn filetime_to_u64(ft: FILETIME) -> u64 {
    ((ft.dwHighDateTime as u64) << 32) | (ft.dwLowDateTime as u64)
}

/// 获取指定 PID 的 100ns 精确创建时间（用于防范 Windows PID 复用误杀/误判）
pub fn get_process_creation_time_100ns(pid: u32) -> Option<u64> {
    if pid == 0 || pid == 4 {
        return None;
    }
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let _owned = OwnedHandle(h);
        let mut creation = FILETIME::default();
        let mut exit = FILETIME::default();
        let mut kernel = FILETIME::default();
        let mut user = FILETIME::default();
        GetProcessTimes(h, &mut creation, &mut exit, &mut kernel, &mut user).ok()?;
        Some(filetime_to_u64(creation))
    }
}

/// 快速获取进程可执行文件名（短命进程检测用）
pub fn get_process_image_name(pid: u32) -> Option<String> {
    if pid == 0 {
        return Some("Idle".to_string());
    }
    if pid == 4 {
        return Some("System".to_string());
    }
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let _owned = OwnedHandle(h);
        let mut buf = [0u16; 512];
        let mut size = buf.len() as u32;
        QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut size)
            .ok()?;
        let path = OsString::from_wide(&buf[..size as usize])
            .to_string_lossy()
            .into_owned();
        let name = path.rsplit(['\\', '/']).next().unwrap_or(&path).to_string();
        Some(name)
    }
}

pub struct PerfInfoSnapshot {
    pub commit_total: usize,
    pub commit_limit: usize,
    pub page_size: usize,
}

/// 读取系统 Commit Charge 信息
pub fn get_performance_info() -> Option<PerfInfoSnapshot> {
    unsafe {
        let mut info = PERFORMANCE_INFORMATION {
            cb: std::mem::size_of::<PERFORMANCE_INFORMATION>() as u32,
            ..Default::default()
        };
        if !K32GetPerformanceInfo(&mut info, info.cb).as_bool() {
            return None;
        }
        Some(PerfInfoSnapshot {
            commit_total: info.CommitTotal,
            commit_limit: info.CommitLimit,
            page_size: info.PageSize,
        })
    }
}

/// 250ms 级短命进程捕获器：利用低开销 K32EnumProcesses 捕获 1s 轮询漏掉的进程风暴
pub struct FastPidTracker {
    seen_pids: HashSet<u32>,
    buf: Vec<u32>,
}

impl Default for FastPidTracker {
    fn default() -> Self {
        Self::new()
    }
}

impl FastPidTracker {
    pub fn new() -> Self {
        Self {
            seen_pids: HashSet::new(),
            buf: vec![0u32; 4096],
        }
    }

    pub fn poll(&mut self) -> Vec<(u32, String)> {
        let mut needed: u32 = 0;
        let ok = unsafe {
            K32EnumProcesses(
                self.buf.as_mut_ptr(),
                (self.buf.len() * std::mem::size_of::<u32>()) as u32,
                &mut needed,
            )
            .as_bool()
        };
        if !ok {
            return Vec::new();
        }
        let count = (needed as usize) / std::mem::size_of::<u32>();
        if count == self.buf.len() {
            self.buf.resize(self.buf.len() * 2, 0);
        }

        let mut current = HashSet::with_capacity(count);
        let mut spawned = Vec::new();

        for &pid in &self.buf[..count.min(self.buf.len())] {
            if pid == 0 {
                continue;
            }
            current.insert(pid);
            if !self.seen_pids.is_empty() && !self.seen_pids.contains(&pid) {
                let name = get_process_image_name(pid).unwrap_or_else(|| "unknown".to_string());
                spawned.push((pid, name));
            }
        }
        self.seen_pids = current;
        spawned
    }
}

/// 英文 PDH 性能计数器集合（使用 PdhAddEnglishCounterW 兼容中文 Windows 11）
pub struct PdhSampler {
    query: isize,
    cpu_kernel: isize,
    dpc: isize,
    interrupt: isize,
    processor_perf: isize,
    processor_queue: isize,
    disk_latency_sec: isize,
    disk_queue: isize,
    disk_bytes: isize,
    hard_faults: isize,
    gpu_util: isize,
}

#[derive(Debug, Clone, Default)]
pub struct PdhValues {
    pub cpu_kernel_pct: Option<f64>,
    pub dpc_pct: Option<f64>,
    pub interrupt_pct: Option<f64>,
    pub processor_perf_pct: Option<f64>,
    pub processor_queue_len: Option<f64>,
    pub disk_avg_latency_ms: Option<f64>,
    pub disk_queue_len: Option<f64>,
    pub disk_bytes_per_sec: Option<f64>,
    pub hard_page_faults_per_sec: Option<f64>,
    pub gpu_util_pct: Option<f64>,
}

impl PdhSampler {
    pub fn new() -> Result<Self> {
        let mut query: isize = 0;
        let status = unsafe { PdhOpenQueryW(PCWSTR::null(), 0, &mut query) };
        if status != 0 {
            return Err(anyhow!("PdhOpenQueryW failed: 0x{status:x}"));
        }

        let add = |path: &str| -> isize {
            let wide = to_wide(path);
            let mut counter: isize = 0;
            let rc =
                unsafe { PdhAddEnglishCounterW(query, PCWSTR(wide.as_ptr()), 0, &mut counter) };
            if rc == 0 {
                counter
            } else {
                0
            }
        };

        let sampler = Self {
            query,
            cpu_kernel: add(r"\Processor Information(_Total)\% Privileged Time"),
            dpc: add(r"\Processor Information(_Total)\% DPC Time"),
            interrupt: add(r"\Processor Information(_Total)\% Interrupt Time"),
            processor_perf: add(r"\Processor Information(_Total)\% Processor Performance"),
            processor_queue: add(r"\System\Processor Queue Length"),
            disk_latency_sec: add(r"\PhysicalDisk(_Total)\Avg. Disk sec/Transfer"),
            disk_queue: add(r"\PhysicalDisk(_Total)\Current Disk Queue Length"),
            disk_bytes: add(r"\PhysicalDisk(_Total)\Disk Bytes/sec"),
            hard_faults: add(r"\Memory\Pages Input/sec"),
            gpu_util: add(r"\GPU Engine(*engtype_3D)\Utilization Percentage"),
        };

        // 预采集一次建立基线
        unsafe {
            let _ = PdhCollectQueryData(query);
        }

        Ok(sampler)
    }

    pub fn collect(&mut self) -> PdhValues {
        let rc = unsafe { PdhCollectQueryData(self.query) };
        if rc != 0 {
            return PdhValues::default();
        }

        PdhValues {
            cpu_kernel_pct: read_counter(self.cpu_kernel),
            dpc_pct: read_counter(self.dpc),
            interrupt_pct: read_counter(self.interrupt),
            processor_perf_pct: read_counter(self.processor_perf),
            processor_queue_len: read_counter(self.processor_queue),
            disk_avg_latency_ms: read_counter(self.disk_latency_sec).map(|s| s * 1000.0),
            disk_queue_len: read_counter(self.disk_queue),
            disk_bytes_per_sec: read_counter(self.disk_bytes),
            hard_page_faults_per_sec: read_counter(self.hard_faults),
            gpu_util_pct: read_counter(self.gpu_util),
        }
    }
}

fn read_counter(counter: isize) -> Option<f64> {
    if counter == 0 {
        return None;
    }
    unsafe {
        let mut val = PDH_FMT_COUNTERVALUE::default();
        let rc = PdhGetFormattedCounterValue(counter, PDH_FMT_DOUBLE, None, &mut val);
        if rc != 0 {
            return None;
        }
        if val.CStatus != PDH_CSTATUS_VALID_DATA && val.CStatus != PDH_CSTATUS_NEW_DATA {
            return None;
        }
        let d = val.Anonymous.doubleValue;
        if d.is_finite() {
            Some(d)
        } else {
            None
        }
    }
}

impl Drop for PdhSampler {
    fn drop(&mut self) {
        if self.query != 0 {
            unsafe {
                let _ = PdhCloseQuery(self.query);
            }
        }
    }
}

/// 调度抖动探针：独立高优先级线程每 10ms 唤醒一次，测量系统调度延迟上限
pub struct SchedulerProbe {
    max_jitter_us: Arc<AtomicU64>,
    stop: Arc<AtomicBool>,
    handle: Option<thread::JoinHandle<()>>,
}

impl SchedulerProbe {
    pub fn disabled() -> Self {
        Self {
            max_jitter_us: Arc::new(AtomicU64::new(0)),
            stop: Arc::new(AtomicBool::new(true)),
            handle: None,
        }
    }

    pub fn start() -> Self {
        let max_jitter_us = Arc::new(AtomicU64::new(0));
        let stop = Arc::new(AtomicBool::new(false));
        let j = Arc::clone(&max_jitter_us);
        let s = Arc::clone(&stop);

        let handle = thread::Builder::new()
            .name("radar-sched-probe".to_string())
            .spawn(move || {
                unsafe {
                    let _ = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL);
                }
                let target = Duration::from_millis(10);
                while !s.load(Ordering::Relaxed) {
                    let t0 = Instant::now();
                    thread::sleep(target);
                    let elapsed = t0.elapsed();
                    let jitter_us = elapsed.saturating_sub(target).as_micros() as u64;
                    j.fetch_max(jitter_us, Ordering::Relaxed);
                }
            })
            .ok();

        Self {
            max_jitter_us,
            stop,
            handle,
        }
    }

    pub fn drain_max_jitter_ms(&self) -> f64 {
        let us = self.max_jitter_us.swap(0, Ordering::Relaxed);
        us as f64 / 1000.0
    }
}

impl Drop for SchedulerProbe {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

/// 前台 UI 响应延迟探针：向当前焦点窗口发送 WM_NULL 探测消息泵卡顿
pub fn own_handles() -> Option<u32> {
    use windows::Win32::System::Threading::{GetCurrentProcess, GetProcessHandleCount};
    let mut count = 0;
    unsafe {
        GetProcessHandleCount(GetCurrentProcess(), &mut count).ok()?;
    }
    Some(count)
}

pub struct ForegroundUiProbe(crate::ui_evidence::Observer);

impl Default for ForegroundUiProbe {
    fn default() -> Self {
        Self::new()
    }
}

impl ForegroundUiProbe {
    pub fn new() -> Self {
        Self(crate::ui_evidence::Observer::new())
    }

    pub fn probe(
        &self,
    ) -> (
        Option<f64>,
        Option<u32>,
        Option<crate::models::UiEvidence>,
        &'static str,
    ) {
        unsafe {
            let hwnd = GetForegroundWindow();
            if hwnd.0.is_null() {
                return (None, None, None, "no_window");
            }
            let mut pid = 0u32;
            let tid = GetWindowThreadProcessId(hwnd, Some(&mut pid));
            let watch = self.0.begin(tid, pid);
            let t0 = Instant::now();
            let mut result: usize = 0;
            SetLastError(ERROR_SUCCESS);
            let rc = SendMessageTimeoutW(
                hwnd,
                WM_NULL,
                WPARAM(0),
                LPARAM(0),
                SMTO_ABORTIFHUNG,
                250,
                Some(&mut result),
            );
            let error = GetLastError();
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            let (latency, status) = if rc.0 != 0 {
                (Some(elapsed_ms), "ok")
            } else if error == ERROR_TIMEOUT || (error == ERROR_SUCCESS && elapsed_ms >= 249.) {
                (None, "timeout")
            } else {
                (None, "failed")
            };
            let evidence = watch.finish(elapsed_ms, GetForegroundWindow() != hwnd);
            (latency, (pid != 0).then_some(pid), evidence, status)
        }
    }
}

/// 全局热键监听器（Ctrl+Alt+F9），用于用户感到卡顿时一键打点
pub fn spawn_hotkey_listener(tx: std::sync::mpsc::Sender<()>) -> Result<()> {
    let (ready_tx, ready_rx) = std::sync::mpsc::channel::<Result<()>>();
    thread::Builder::new()
        .name("radar-hotkey".to_string())
        .spawn(move || unsafe {
            let ok = RegisterHotKey(
                None,
                1,
                MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                VK_F9.0 as u32,
            );
            if let Err(e) = ok {
                let _ = ready_tx.send(Err(anyhow!("RegisterHotKey Ctrl+Alt+F9 失败: {e}")));
                return;
            }
            let _ = ready_tx.send(Ok(()));

            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
                if msg.message == WM_HOTKEY && msg.wParam.0 == 1 && tx.send(()).is_err() {
                    break;
                }
            }
            let _ = UnregisterHotKey(None, 1);
        })?;

    ready_rx
        .recv()
        .unwrap_or_else(|_| Err(anyhow!("hotkey thread exited")))
}
