//! Observe the foreground UI thread while WM_NULL is outstanding. No suspension,
//! stack walks, window titles, object names, or process memory reads.
use crate::{models::UiEvidence, win32::OwnedHandle};
use std::{
    sync::mpsc::{self, Receiver, SyncSender},
    thread,
    time::{Duration, Instant},
};
use windows::Win32::{
    Foundation::{BOOL, FILETIME, HWND},
    Graphics::Dwm::{DwmGetCompositionTimingInfo, DWM_TIMING_INFO},
    System::{
        Diagnostics::Debug::*,
        Threading::{
            GetProcessIdOfThread, GetThreadIOPendingFlag, GetThreadTimes, OpenThread,
            THREAD_QUERY_INFORMATION, THREAD_QUERY_LIMITED_INFORMATION,
        },
    },
};

fn open(tid: u32, pid: u32) -> Option<OwnedHandle> {
    if tid == 0 || pid == 0 {
        return None;
    }
    unsafe {
        let h = OwnedHandle(
            OpenThread(THREAD_QUERY_INFORMATION, false, tid)
                .or_else(|_| OpenThread(THREAD_QUERY_LIMITED_INFORMATION, false, tid))
                .ok()?,
        );
        (GetProcessIdOfThread(h.0) == pid).then_some(h)
    }
}
fn cpu(h: &OwnedHandle) -> Option<u64> {
    let [mut a, mut b, mut k, mut u] = [FILETIME::default(); 4];
    unsafe {
        GetThreadTimes(h.0, &mut a, &mut b, &mut k, &mut u).ok()?;
    }
    let ticks = |v: FILETIME| (u64::from(v.dwHighDateTime) << 32) | u64::from(v.dwLowDateTime);
    Some(ticks(k) + ticks(u))
}
fn compositor() -> Option<(u64, u64)> {
    let mut info = DWM_TIMING_INFO {
        cbSize: std::mem::size_of::<DWM_TIMING_INFO>() as u32,
        ..Default::default()
    };
    unsafe {
        DwmGetCompositionTimingInfo(HWND::default(), &mut info).ok()?;
    }
    Some((info.cFramesMissed, info.cFramesDropped))
}
fn wait_chain(tid: u32, pid: u32, e: &mut UiEvidence) {
    // Concurrent WCT session creation/teardown can crash inside Windows.
    // Serialize only the native calls on evidence workers. The probe never takes this lock.
    static SESSION_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let Ok(_guard) = SESSION_LOCK.lock() else {
        return;
    };
    unsafe {
        let session = OpenThreadWaitChainSession(OPEN_THREAD_WAIT_CHAIN_SESSION_FLAGS(0), None);
        if session.is_null() {
            return;
        }
        let mut nodes = [WAITCHAIN_NODE_INFO::default(); WCT_MAX_NODE_COUNT as usize];
        let mut len = WCT_MAX_NODE_COUNT;
        let mut cycle = BOOL::default();
        let result = GetThreadWaitChain(
            session,
            0,
            WCT_OUT_OF_PROC_FLAG,
            tid,
            &mut len,
            nodes.as_mut_ptr(),
            &mut cycle,
        );
        CloseThreadWaitChainSession(session);
        if result.is_err()
            || len == 0
            || len > WCT_MAX_NODE_COUNT
            || nodes[0].ObjectType != WctThreadType
        {
            return;
        }
        let first = nodes[0].Anonymous.ThreadObject;
        if first.ProcessId != pid || first.ThreadId != tid {
            return;
        }
        e.cycle = Some(cycle.as_bool());
        let list = &nodes[1..len as usize];
        if nodes[0].ObjectStatus == WctStatusRunning {
            e.wait = Some("运行中".into());
            return;
        }
        if nodes[0].ObjectStatus != WctStatusBlocked {
            return;
        }
        let kind = list.first().map(|n| n.ObjectType);
        e.wait = Some(
            if kind == Some(WctCriticalSectionType) {
                "临界区"
            } else if kind == Some(WctMutexType) {
                "互斥锁"
            } else if kind == Some(WctSendMessageType) {
                "同步窗口消息"
            } else if kind == Some(WctAlpcType) {
                "ALPC"
            } else if kind == Some(WctComType) {
                "COM"
            } else if kind == Some(WctSocketIoType) {
                "网络 I/O"
            } else if kind == Some(WctSmbIoType) {
                "SMB I/O"
            } else if kind == Some(WctProcessWaitType) {
                "进程退出"
            } else if kind == Some(WctThreadWaitType) {
                "线程退出"
            } else {
                "阻塞，等待对象未知"
            }
            .into(),
        );
        if let Some(n) = list.iter().find(|n| n.ObjectType == WctThreadType) {
            let owner = n.Anonymous.ThreadObject.ProcessId;
            if owner != 0 {
                e.owner_pid = Some(owner);
            }
        }
    }
}
struct Request {
    tid: u32,
    pid: u32,
    start: Instant,
    cancel: Receiver<()>,
    reply: SyncSender<UiEvidence>,
}
pub struct Observer(Option<SyncSender<Request>>);
pub struct Watch {
    tid: u32,
    thread: Option<OwnedHandle>,
    before: Option<u64>,
    cancel: SyncSender<()>,
    reply: Receiver<UiEvidence>,
}
impl Observer {
    pub fn new() -> Self {
        let (tx, rx) = mpsc::sync_channel::<Request>(1);
        let worker = thread::Builder::new()
            .name("ui-evidence".into())
            .spawn(move || {
                let _ = compositor();
                wait_chain(
                    unsafe { windows::Win32::System::Threading::GetCurrentThreadId() },
                    std::process::id(),
                    &mut UiEvidence::default(),
                );
                for r in rx {
                    // Never wait on this worker on the recorder's critical path.
                    if r.cancel
                        .recv_timeout(Duration::from_millis(15).saturating_sub(r.start.elapsed()))
                        != Err(mpsc::RecvTimeoutError::Timeout)
                    {
                        continue;
                    }
                    let dwm = compositor();
                    if r.cancel.recv_timeout(Duration::from_millis(16))
                        != Err(mpsc::RecvTimeoutError::Timeout)
                    {
                        continue;
                    }
                    let mut result = UiEvidence {
                        sample_ms: Some(r.start.elapsed().as_secs_f64() * 1000.),
                        ..Default::default()
                    };
                    if let Some(h) = open(r.tid, r.pid) {
                        let mut pending = BOOL::default();
                        result.io_pending = unsafe {
                            GetThreadIOPendingFlag(h.0, &mut pending)
                                .ok()
                                .map(|_| pending.as_bool())
                        };
                        let _ = r.reply.try_send(result.clone());
                        wait_chain(r.tid, r.pid, &mut result);
                        let _ = r.reply.try_send(result.clone());
                    }
                    if let (Some((m, d)), Some((m2, d2))) = (dwm, compositor()) {
                        result.dwm_missed = m2.checked_sub(m);
                        result.dwm_dropped = d2.checked_sub(d);
                    }
                    let _ = r.reply.try_send(result);
                }
            });
        Self(worker.ok().map(|_| tx))
    }
    pub fn begin(&self, tid: u32, pid: u32) -> Watch {
        let thread = open(tid, pid);
        let before = thread.as_ref().and_then(cpu);
        let (cancel, done) = mpsc::sync_channel(1);
        let (tx, reply) = mpsc::sync_channel(3);
        if let Some(sender) = &self.0 {
            let _ = sender.try_send(Request {
                tid,
                pid,
                start: Instant::now(),
                cancel: done,
                reply: tx,
            });
        }
        Watch {
            tid,
            thread,
            before,
            cancel,
            reply,
        }
    }
}
impl Watch {
    pub fn finish(self, elapsed_ms: f64, switched: bool) -> Option<UiEvidence> {
        let _ = self.cancel.try_send(());
        if elapsed_ms < 50. && !switched {
            return None;
        }
        let end = self.thread.as_ref().and_then(cpu);
        let mut e = self.reply.try_iter().last().unwrap_or_default();
        e.tid = self.tid;
        e.elapsed_ms = elapsed_ms;
        e.switched = switched;
        e.cpu_ms = self
            .before
            .zip(end)
            .and_then(|(a, b)| b.checked_sub(a))
            .map(|v| v as f64 / 10000.);
        Some(e)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires Windows message queues and a lightly loaded desktop"]
    fn controlled_window_busy_and_waiting() {
        use windows::{
            core::w,
            Win32::{
                Foundation::{LPARAM, WPARAM},
                System::Threading::GetCurrentThreadId,
                UI::WindowsAndMessaging::*,
            },
        };
        let observer = Observer::new();
        // Prime OS bindings before the time-sensitive portion of the experiment.
        let warm = observer.begin(unsafe { GetCurrentThreadId() }, std::process::id());
        warm.reply.recv_timeout(Duration::from_secs(3)).unwrap();
        drop(warm);
        for busy in [false, true] {
            let (send, recv) = mpsc::channel();
            let (go, start) = mpsc::channel();
            let window = thread::spawn(move || unsafe {
                let h = CreateWindowExW(
                    WINDOW_EX_STYLE(0),
                    w!("STATIC"),
                    w!(""),
                    WINDOW_STYLE(0),
                    0,
                    0,
                    0,
                    0,
                    HWND_MESSAGE,
                    None,
                    None,
                    None,
                )
                .unwrap();
                send.send((h.0 as usize, GetCurrentThreadId())).unwrap();
                start.recv_timeout(Duration::from_secs(2)).unwrap();
                let delay = Duration::from_millis(175);
                if busy {
                    let t = Instant::now();
                    while t.elapsed() < delay {
                        std::hint::spin_loop();
                    }
                } else {
                    thread::sleep(delay);
                }
                let _ = PeekMessageW(&mut MSG::default(), h, 0, 0, PM_REMOVE);
                DestroyWindow(h).unwrap();
            });
            let (h, tid) = recv.recv_timeout(Duration::from_secs(2)).unwrap();
            let watch = observer.begin(tid, std::process::id());
            let t = Instant::now();
            go.send(()).unwrap();
            let response = unsafe {
                SendMessageTimeoutW(
                    HWND(h as *mut _),
                    WM_NULL,
                    WPARAM(0),
                    LPARAM(0),
                    SMTO_ABORTIFHUNG,
                    250,
                    None,
                )
            };
            let e = watch
                .finish(t.elapsed().as_secs_f64() * 1000., false)
                .unwrap();
            window.join().unwrap();
            eprintln!("busy={busy} {e:?}");
            assert_ne!(response.0, 0);
            assert!(e.elapsed_ms >= 150. && e.sample_ms.is_some());
            assert_eq!(e.cpu_ms.unwrap() >= 0.65 * e.elapsed_ms, busy);
        }
    }
    #[test]
    fn concurrent_worker_startup() {
        let barrier = std::sync::Barrier::new(2);
        thread::scope(|scope| {
            for _ in 0..2 {
                scope.spawn(|| {
                    barrier.wait();
                    observe_own_thread_on_bounded_worker();
                });
            }
        });
    }

    fn observe_own_thread_on_bounded_worker() {
        let observer = Observer::new();
        let tid = unsafe { windows::Win32::System::Threading::GetCurrentThreadId() };
        let w = observer.begin(tid, std::process::id());
        let mut evidence = w
            .reply
            .recv_timeout(Duration::from_secs(3))
            .expect("no asynchronous sample");
        while let Ok(more) = w.reply.recv_timeout(Duration::from_secs(2)) {
            evidence = more;
        }
        eprintln!("worker result {evidence:?}");
        let e = w.finish(250., false).unwrap();
        assert!(e.cpu_ms.is_some());
        assert!(evidence.sample_ms.is_some());
        assert!(evidence.io_pending.is_some());
    }
}
