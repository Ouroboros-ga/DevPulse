// Transient G1-02 observer. Never attach to or stop an existing trace.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <evntrace.h>
#include <evntcons.h>
#include <tdh.h>
#include <evntprov.h>
#include <objbase.h>
#include <winternl.h>
#include <psapi.h>
#include <algorithm>
#include <atomic>
#include <vector>
#include <cstdio>
#include <string>
#include <thread>

static const GUID process_provider = {0x22fb2cd6, 0x0e7b, 0x422b,
    {0xa0, 0xc7, 0x2f, 0xad, 0x1f, 0xd0, 0xe7, 0x16}};
static const GUID classic_process = {0x3d6fa8d0, 0xfe05, 0x11d0,
    {0x9d, 0xda, 0x00, 0xc0, 0x4f, 0xd7, 0xba, 0x7c}};

static int elevated() {
    HANDLE token;
    TOKEN_ELEVATION value{};
    DWORD size;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return -1;
    BOOL ok = GetTokenInformation(token, TokenElevation, &value, sizeof(value), &size);
    CloseHandle(token);
    return ok ? int(value.TokenIsElevated) : -1;
}

struct Properties {
    EVENT_TRACE_PROPERTIES p{};
    wchar_t space[1024]{};
    Properties() {
        p.Wnode.BufferSize = sizeof(*this);
        p.Wnode.Flags = WNODE_FLAG_TRACED_GUID;
        p.Wnode.ClientContext = 1; // QPC
        p.LoggerNameOffset = sizeof(p);
        p.LogFileMode = EVENT_TRACE_REAL_TIME_MODE;
        p.BufferSize = 32; // KiB
        p.MinimumBuffers = 64;
        p.MaximumBuffers = 80;
        p.FlushTimer = 1;
    }
};

struct Trace {
    TRACEHANDLE session{};
    TRACEHANDLE reader = INVALID_PROCESSTRACE_HANDLE;
    EVENT_TRACE_LOGFILEW file{};
    std::wstring name = L"DevPulse-G102-" + std::to_wstring(GetCurrentProcessId());
    const char* stage = "start";
    ULONG rc{}, stop_rc{}, process_rc{}, lost{}, buffers_lost{}, check_rc{};
    ULONG allocated{}, buffer_kb{}, written{};
    bool common = false, small = false, wide = false, classic = false;
    GUID session_id{};
    std::thread consumer;
    bool owned = false;

    ULONG provider(bool enable) {
        if (classic) {
            Properties update;
            update.p.LogFileMode = EVENT_TRACE_REAL_TIME_MODE;
            update.p.Wnode.Guid = session_id;
            update.p.FlushTimer = update.p.MaximumBuffers = 0;
            update.p.EnableFlags = enable ? EVENT_TRACE_FLAG_PROCESS | EVENT_TRACE_FLAG_NO_SYSCONFIG : 0;
            return ControlTraceW(session, nullptr, &update.p, EVENT_TRACE_CONTROL_UPDATE);
        }
        return EnableTraceEx2(session, &process_provider, enable ? EVENT_CONTROL_CODE_ENABLE_PROVIDER :
                              EVENT_CONTROL_CODE_DISABLE_PROVIDER, TRACE_LEVEL_INFORMATION,
                              0x10, 0, 2000, nullptr);
    }

    // One event from a new, private provider distinguishes a working real-time
    // transport from delivery of process events. It is never a lifecycle record.
    ULONG marker(const GUID& guid) const {
        REGHANDLE registration{};
        ULONG status = EventRegister(&guid, nullptr, nullptr, &registration);
        if (status) return status;
        status = EnableTraceEx2(session, &guid, EVENT_CONTROL_CODE_ENABLE_PROVIDER,
                                TRACE_LEVEL_INFORMATION, 1, 0, 2000, nullptr);
        EVENT_DESCRIPTOR desc{};
        desc.Id = 731;
        desc.Level = TRACE_LEVEL_INFORMATION;
        desc.Keyword = 1;
        if (!status && !EventEnabled(registration, &desc)) status = ERROR_NOT_READY;
        if (!status) status = EventWrite(registration, &desc, 0, nullptr);
        EventUnregister(registration);
        return status;
    }

    ULONG flush() {
        Properties properties;
        properties.p.Wnode.Guid = session_id;
        return ControlTraceW(session, nullptr, &properties.p, EVENT_TRACE_CONTROL_FLUSH);
    }

    void start(PEVENT_RECORD_CALLBACK callback = nullptr, void* context = nullptr) {
        Properties properties;
        if (classic || wide) {
            // A fresh session GUID, never NT Kernel Logger or any existing ID.
            if (FAILED(CoCreateGuid(&properties.p.Wnode.Guid))) {
                rc = ERROR_INVALID_DATA;
                return;
            }
            properties.p.BufferSize = classic ? 64 : 128;
        }
        if (classic) {
            properties.p.LogFileMode |= EVENT_TRACE_SYSTEM_LOGGER_MODE;
            properties.p.EnableFlags = EVENT_TRACE_FLAG_PROCESS | EVENT_TRACE_FLAG_NO_SYSCONFIG;
        }
        if (common) properties.p.LogFileMode |= EVENT_TRACE_NO_PER_PROCESSOR_BUFFERING;
        if (small) {
            properties.p.MinimumBuffers = 4;
            properties.p.MaximumBuffers = 16;
        }
        rc = StartTraceW(&session, name.c_str(), &properties.p);
        if (rc) return;
        owned = true;
        session_id = properties.p.Wnode.Guid;
        Properties active;
        active.p.Wnode.Guid = session_id;
        if (!ControlTraceW(session, nullptr, &active.p, EVENT_TRACE_CONTROL_QUERY)) {
            allocated = active.p.NumberOfBuffers;
            buffer_kb = active.p.BufferSize;
        }
        if (!wide && !classic) {
            stage = "enable";
            rc = provider(true);
            if (rc) return;
        }
        stage = "open";
        file.LoggerName = name.data();
        file.ProcessTraceMode = PROCESS_TRACE_MODE_REAL_TIME | PROCESS_TRACE_MODE_EVENT_RECORD;
        file.Context = context;
        file.EventRecordCallback = callback ? callback : +[](PEVENT_RECORD) {};
        reader = OpenTraceW(&file);
        if (reader == INVALID_PROCESSTRACE_HANDLE) {
            rc = GetLastError();
            return;
        }
        stage = "ready";
        if (callback) consumer = std::thread([this] {
            process_rc = ProcessTrace(&reader, 1, nullptr, nullptr);
        });
        if (wide) {
            stage = "enable";
            rc = provider(true);
            if (!rc) stage = "ready";
        }
    }
    void finish() {
        if (owned) {
            Properties result;
            result.p.Wnode.Guid = session_id;
            stop_rc = ControlTraceW(session, nullptr, &result.p, EVENT_TRACE_CONTROL_STOP);
            lost = result.p.EventsLost;
            written = result.p.BuffersWritten;
            buffers_lost = result.p.RealTimeBuffersLost;
            Properties check;
            check_rc = ControlTraceW(0, name.c_str(), &check.p, EVENT_TRACE_CONTROL_QUERY);
            owned = false;
            if (!stop_rc && consumer.joinable()) consumer.join();
        }
        if (reader != INVALID_PROCESSTRACE_HANDLE) {
            CloseTrace(reader);
            if (consumer.joinable()) consumer.join();
            reader = INVALID_PROCESSTRACE_HANDLE;
        }
    }
    ~Trace() { finish(); }
};

using Tick = unsigned long long;

static Tick ticks(FILETIME t) {
    return Tick(t.dwHighDateTime) << 32 | t.dwLowDateTime;
}

static Tick now() {
    FILETIME t;
    GetSystemTimePreciseAsFileTime(&t);
    return ticks(t);
}

// Same accounting window for a fresh process or one trial on the consented helper.
struct Cost {
    Tick cpu{}, io{}, next{};
    std::vector<Tick> rss;
    bool counters() {
        FILETIME born, end, kernel, user;
        IO_COUNTERS written;
        if (!GetProcessTimes(GetCurrentProcess(), &born, &end, &kernel, &user)
            || !GetProcessIoCounters(GetCurrentProcess(), &written)) return false;
        cpu = ticks(kernel) + ticks(user) - cpu;
        io = written.WriteTransferCount - io;
        return true;
    }
    bool sample() {
        Tick t = GetTickCount64();
        if (t < next) return true;
        PROCESS_MEMORY_COUNTERS pm{};
        if (!GetProcessMemoryInfo(GetCurrentProcess(), &pm, sizeof(pm))) return false;
        rss.push_back(pm.WorkingSetSize);
        next = t + 50;
        return true;
    }
};

struct Channel {
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    template<typename... Args> bool send(const char* format, Args... args) {
        char line[1024];
        int n = snprintf(line, sizeof(line), format, args...);
        DWORD written;
        return n > 0 && size_t(n) < sizeof(line)
            && WriteFile(out, line, n, &written, nullptr) && written == DWORD(n);
    }
    char command() const {
        DWORD n;
        if (!PeekNamedPipe(in, nullptr, 0, nullptr, &n, nullptr)) return '!';
        if (!n) return 0;
        char c;
        return ReadFile(in, &c, 1, &n, nullptr) && n == 1 ? c : '!';
    }
};

struct Record {
    const char* op;
    Tick at;
    DWORD pid;
    Tick born;
    Tick end{};
    DWORD code{};
    Tick stamp{};
    bool send(Channel& channel) const {
        if (stamp) {
            if (!strcmp(op, "kstart"))
                return channel.send("{\"op\":\"kstart\",\"at\":%llu,\"pid\":%lu,\"stamp\":%llu}\n",
                                    at, pid, stamp);
            return channel.send("{\"op\":\"kstop\",\"at\":%llu,\"pid\":%lu,\"stamp\":%llu,"
                                "\"code\":%lu}\n", at, pid, stamp, code);
        }
        if (end)
            return channel.send("{\"op\":\"%s\",\"at\":%llu,\"pid\":%lu,\"born\":%llu,"
                                "\"end\":%llu,\"code\":%lu}\n", op, at, pid, born, end, code);
        return channel.send("{\"op\":\"%s\",\"at\":%llu,\"pid\":%lu,\"born\":%llu}\n",
                            op, at, pid, born);
    }
};

// Read only the image discriminator and numeric lifecycle fields. Event header
// process identity can describe the emitter, not the new process.
struct Events {
    std::wstring image;
    std::atomic_bool active{true};
    std::vector<Record> rows; // touched only by the consumer until join
    ULONG decode_errors{}, delivered{};
    ULONG callbacks{}, provider_records{}, markers{};
    GUID marker_id{};
    bool classic = false;
    static bool get(PEVENT_RECORD e, const wchar_t* name, void* value, ULONG size) {
        PROPERTY_DATA_DESCRIPTOR field{ULONGLONG(name), ULONG_MAX, 0};
        return TdhGetProperty(e, 0, nullptr, 1, &field, size, PBYTE(value)) == ERROR_SUCCESS;
    }
    static void WINAPI callback(PEVENT_RECORD e) {
        auto& self = *static_cast<Events*>(e->UserContext);
        ++self.callbacks;
        const auto& header = e->EventHeader;
        if (header.EventDescriptor.Id == 731 && IsEqualGUID(header.ProviderId, self.marker_id)) {
            ++self.markers;
            return;
        }
        if (!IsEqualGUID(header.ProviderId, self.classic ? classic_process : process_provider)) return;
        ++self.provider_records;
        const USHORT id = self.classic ? header.EventDescriptor.Opcode : header.EventDescriptor.Id;
        if (id != 1 && id != 2) return;
        ++self.delivered;
        if (self.active && !self.read(e, id)) ++self.decode_errors;
    }
    bool read(PEVENT_RECORD e, USHORT id) {
        if (id == 1 && !classic) {
            wchar_t path[4096]{};
            if (!get(e, L"ImageName", path, sizeof(path) - sizeof(wchar_t))) return false;
            const wchar_t* tail = wcsrchr(path, L'\\');
            if (_wcsicmp(tail ? tail + 1 : path, image.c_str())) return true;
        } else {
            char path[4096]{};
            if (!get(e, classic ? L"ImageFileName" : L"ImageName", path, sizeof(path) - 1)) return false;
            const char* tail = strrchr(path, '\\');
            if (_stricmp(tail ? tail + 1 : path, std::string(image.begin(), image.end()).c_str()))
                return true;
        }
        if (classic) {
            Record signal{id == 1 ? "kstart" : "kstop", 0, 0, 0};
            signal.stamp = Tick(e->EventHeader.TimeStamp.QuadPart);
            if (!signal.stamp || !get(e, L"ProcessId", &signal.pid, sizeof(signal.pid))
                || (id == 2 && !get(e, L"ExitStatus", &signal.code, sizeof(signal.code)))) return false;
            if (rows.size() >= 8000) return false;
            signal.at = now();
            rows.push_back(signal);
            return true;
        }
        Record row{id == 1 ? "start" : "stop", 0, 0, 0};
        if (!get(e, L"ProcessID", &row.pid, sizeof(row.pid))
            || !get(e, L"CreateTime", &row.born, sizeof(row.born))) return false;
        if (id == 2 && (!get(e, L"ExitTime", &row.end, sizeof(row.end)) || !row.end
                       || !get(e, L"ExitCode", &row.code, sizeof(row.code)))) return false;
        row.at = now();
        if (rows.size() >= 8000) return false;
        rows.push_back(row);
        return true;
    }
};

// x64 Windows 11 26100.4770+. This MinGW SDK predates the basic process list.
struct BasicProcess {
    ULONG next;
    HANDLE pid;
    HANDLE parent;
    ULONG64 sequence;
    UNICODE_STRING name;
};
static_assert(sizeof(BasicProcess) == 48);

struct Snapshots {
    std::vector<BYTE> buffer;
    ULONG count{};
    struct Watch { DWORD pid; Tick born; HANDLE handle; Tick sequence{}; };
    std::vector<Watch> watched;
    ULONG inaccessible{};
    bool watch = false;
    bool light = false;

    // The fast table contains a sequence, not a creation time. Recheck the
    // sequence on the handle before accepting a PID observed in that table.
    void basic(DWORD pid, Tick seq, std::vector<Record>& records) {
        for (auto item : watched) {
            if (item.pid == pid && item.sequence == seq) {
                records.push_back({"sample", now(), pid, item.born});
                return;
            }
        }
        HANDLE h = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
        FILETIME born, end, kernel, user;
        Tick verified = 0;
        if (h && seq && NtQueryInformationProcess(h, PROCESSINFOCLASS(92), &verified,
                                                 sizeof(verified), nullptr) == 0
            && verified == seq && GetProcessTimes(h, &born, &end, &kernel, &user)) {
            records.push_back({"sample", now(), pid, ticks(born)});
            watched.push_back({pid, ticks(born), h, seq});
        } else {
            if (h) CloseHandle(h);
            ++inaccessible;
        }
    }

    void release() {
        for (auto item : watched) CloseHandle(item.handle);
        watched.clear();
    }
    ~Snapshots() { release(); }

    void retain(const Record& sample) {
        for (auto item : watched)
            if (item.pid == sample.pid && item.born == sample.born) return;
        HANDLE handle = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
                                    FALSE, sample.pid);
        FILETIME created, end, kernel, user;
        if (handle && GetProcessTimes(handle, &created, &end, &kernel, &user)
            && ticks(created) == sample.born) {
            watched.push_back({sample.pid, sample.born, handle});
        } else {
            if (handle) CloseHandle(handle);
            ++inaccessible;
        }
    }

    void collect(std::vector<Record>& records) {
        for (auto it = watched.begin(); it != watched.end();) {
            DWORD state = WaitForSingleObject(it->handle, 0);
            if (state == WAIT_TIMEOUT) {
                ++it;
                continue;
            }
            FILETIME created, end, kernel, user;
            DWORD code;
            if (state == WAIT_OBJECT_0 && GetProcessTimes(it->handle, &created, &end, &kernel, &user)
                && ticks(created) == it->born && ticks(end) && GetExitCodeProcess(it->handle, &code))
                records.push_back({"wait", now(), it->pid, it->born, ticks(end), code});
            else
                ++inaccessible;
            CloseHandle(it->handle);
            it = watched.erase(it);
        }
    }

    bool take(const std::wstring& image, std::vector<Record>& records) {
        ULONG size = 0;
        for (;;) {
            auto type = light ? SYSTEM_INFORMATION_CLASS(252) : SystemProcessInformation;
            NTSTATUS status = NtQuerySystemInformation(type, buffer.data(),
                                                       ULONG(buffer.size()), &size);
            if (status == 0) break;
            if (ULONG(status) != 0xc0000004UL || size > 64 * 1024 * 1024) return false;
            buffer.resize(size + 256 * 1024);
        }
        ++count;
        for (ULONG offset = 0; offset < size;) {
            auto* entry = reinterpret_cast<SYSTEM_PROCESS_INFORMATION*>(buffer.data() + offset);
            auto* brief = reinterpret_cast<BasicProcess*>(buffer.data() + offset);
            const auto& name = light ? brief->name : entry->ImageName;
            if (name.Buffer && name.Length == image.size() * sizeof(wchar_t)
                && !_wcsnicmp(name.Buffer, image.c_str(), image.size())) {
                if (light) {
                    basic(DWORD(ULONG_PTR(brief->pid)), brief->sequence, records);
                } else {
                    records.push_back({"sample", now(), DWORD(ULONG_PTR(entry->UniqueProcessId)),
                                       Tick(entry->CreateTime.QuadPart)});
                    if (watch) retain(records.back());
                }
            }
            ULONG step = light ? brief->next : entry->NextEntryOffset;
            if (!step) break;
            offset += step;
        }
        return true;
    }
};

// One unnamed relative timer, scoped to this trial. No busy wait or changes
// to the global timer resolution. A late sample does not trigger a catch-up loop.
struct PrecisionTimer {
    HANDLE h{};
    ~PrecisionTimer() { if (h) CloseHandle(h); }
    bool create() {
        h = CreateWaitableTimerExW(nullptr, nullptr, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                                   SYNCHRONIZE | TIMER_MODIFY_STATE);
        return h != nullptr;
    }
    bool sleep_until(Tick next, unsigned ms) const {
        Tick t = now();
        Tick delay = next > t ? std::min(next - t, ms * 10000ULL) : 10000ULL;
        LARGE_INTEGER due{};
        due.QuadPart = -LONGLONG(delay);
        return SetWaitableTimer(h, &due, 0, nullptr, nullptr, FALSE)
            && WaitForSingleObject(h, 1000) == WAIT_OBJECT_0;
    }
};

static int run(Channel& channel, const std::wstring& mode, const std::wstring& token) {
    if (token.size() != 9 || token.find_first_not_of(L"0123456789abcdef") != std::wstring::npos)
        return 2;
    const auto image = L"dp" + token + L".exe";
    unsigned ms = (mode == L"poll25" || mode == L"watch25") ? 25 :
                  (mode == L"poll100" || mode == L"watch100") ? 100 : mode == L"poll1000" ? 1000 : 0;
    const bool common = mode == L"etwCommon" || mode == L"etwCommon64";
    const bool wide = mode == L"etwWide" || mode == L"etwWide100" || mode == L"mixWide";
    const unsigned hybrid = mode == L"kernelMix10" ? 10 : mode == L"kernelMix25" ? 25 :
                            mode == L"kernelMix100" ? 100 : 0;
    const bool classic = mode == L"kernel100" || hybrid;
    const bool probe = mode == L"etwProbe";
    const bool tracing = common || wide || classic || probe || mode == L"etw" ||
                         mode == L"etw100" || mode == L"mix";
    if (mode == L"mix" || mode == L"mixWide") ms = 100;
    if (mode == L"lite10") ms = 10;
    if (mode == L"lite25") ms = 25;
    if (mode == L"lite100") ms = 100;
    bool precise = mode == L"timer10" || mode == L"timer5";
    if (precise) ms = mode == L"timer10" ? 10 : 5;
    if (hybrid) {
        ms = hybrid;
        precise = true;
    }
    if (!ms && !tracing) return 2;
    Cost cost;
    if (!cost.counters() || !cost.sample()) return 1;
    PrecisionTimer timer;
    if (precise && !timer.create()) return 1;
    Events events;
    events.image = image;
    Trace trace;
    ULONG marker_rc = 0;
    trace.name += L"-" + token;
    if (tracing) {
        trace.wide = wide;
        trace.classic = events.classic = classic;
        if ((wide || probe) && FAILED(CoCreateGuid(&events.marker_id))) return 1;
        trace.common = common;
        trace.small = mode == L"etwCommon";
        trace.start(Events::callback, &events);
        if (trace.rc) {
            trace.finish();
            channel.send("{\"op\":\"blocked\",\"stage\":\"%s\",\"rc\":%lu,"
                         "\"stop_rc\":%lu,\"elevated\":%d}\n", trace.stage, trace.rc,
                         trace.stop_rc, elevated());
            return trace.stop_rc ? 1 : 3;
        }
        if (wide || probe) marker_rc = trace.marker(events.marker_id);
    }
    Snapshots snapshots;
    snapshots.light = precise || mode == L"lite10" || mode == L"lite25" || mode == L"lite100"
                       || mode == L"mixWide";
    snapshots.watch = mode == L"watch25" || mode == L"watch100";
    std::vector<Record> records;
    if (!channel.send("{\"op\":\"open\",\"at\":%llu,\"elevated\":%d}\n", now(), elevated()))
        return 1;
    Tick next = now(), limit = GetTickCount64() + (snapshots.light && !tracing ? 720000 : 45000);
    Tick next_flush = next + 1000000;
    bool paused = false;
    while (GetTickCount64() < limit && records.size() < 8000) {
        if (!cost.sample()) return 1;
        char c = channel.command();
        if (c == 'P' && !paused) {
            events.active = false;
            if (tracing && (trace.provider(false) || trace.flush())) return 1;
            snapshots.release();
            paused = true;
            if (!channel.send("{\"op\":\"pause\",\"at\":%llu}\n", now())) return 1;
            continue;
        }
        if (c == 'R' && paused) {
            if (tracing && trace.provider(true)) return 1;
            events.active = true;
            next = now();
            paused = false;
            if (!channel.send("{\"op\":\"resume\",\"at\":%llu}\n", next)) return 1;
            continue;
        }
        if (c == 'X') {
            trace.finish();
            Tick end = now();
            records.insert(records.end(), events.rows.begin(), events.rows.end());
            std::stable_sort(records.begin(), records.end(), [](const auto& a, const auto& b) {
                return a.at < b.at;
            });
            for (const auto& record : records) if (!record.send(channel)) return 1;
            if (!cost.counters()) return 1;
            std::sort(cost.rss.begin(), cost.rss.end());
            return channel.send("{\"op\":\"close\",\"at\":%llu,\"samples\":%lu,"
                                "\"inaccessible\":%lu,\"stop_rc\":%lu,\"process_rc\":%lu,"
                                "\"check_rc\":%lu,\"lost\":%lu,\"buffers_lost\":%lu,"
                                "\"decode_errors\":%lu,\"cpu_ft\":%llu,\"write_bytes\":%llu,"
                                "\"resident\":%llu,\"peak\":%llu,\"rss_samples\":%zu,"
                                "\"allocated\":%lu,\"buffer_kb\":%lu,\"buffers_written\":%lu,"
                                "\"delivered\":%lu,\"callbacks\":%lu,\"provider_records\":%lu,"
                                "\"markers\":%lu,\"marker_rc\":%lu}\n",
                                end, snapshots.count,
                                snapshots.inaccessible, trace.stop_rc, trace.process_rc,
                                trace.check_rc, trace.lost, trace.buffers_lost,
                                events.decode_errors, cost.cpu, cost.io, cost.rss[cost.rss.size()/2],
                                cost.rss.back(), cost.rss.size(), trace.allocated, trace.buffer_kb,
                                trace.written, events.delivered, events.callbacks,
                                events.provider_records, events.markers, marker_rc) ? 0 : 1;
        }
        if (c) return 1;
        if (paused) {
            Sleep(8);
            continue;
        }
        Tick t = now();
        if ((mode == L"etw100" || mode == L"etwWide100" || classic) && t >= next_flush) {
            if (trace.flush()) return 1;
            next_flush = t + 1000000;
        }
        if (ms && t >= next) {
            if (!snapshots.take(image, records)) return 1;
            next += ms * 10000ULL;
            if (next <= t) next = t + ms * 10000ULL;
        }
        snapshots.collect(records);
        if (precise) {
            if (!timer.sleep_until(next, ms)) return 1;
        } else {
            Sleep(8);
        }
    }
    return 1;
}

static int serve(const std::wstring& key) {
    if (key.size() != 32 || key.find_first_not_of(L"0123456789abcdef") != std::wstring::npos)
        return 2;
    std::wstring path = L"\\\\.\\pipe\\DevPulse-G102-" + key;
    // Never allow the pipe server to impersonate the helper.
    HANDLE pipe = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                              OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr);
    if (pipe == INVALID_HANDLE_VALUE) return 1;
    Channel channel{pipe, pipe};
    const Tick limit = GetTickCount64() + 900000;
    int result = 1;
    std::string command;
    int trials = 0;
    while (GetTickCount64() < limit) {
        char c = channel.command();
        if (!c) {
            Sleep(16);
            continue;
        }
        if (c == 'Q' && command.empty()) {
            result = 0;
            break;
        }
        if (c == '!') break;
        command += c;
        if (command.size() < 10) continue;
        if (++trials > 36 || !strchr("EFMCLPWBAK123", command[0])) break;
        std::wstring token(command.begin() + 1, command.end());
        int rc = run(channel, command[0] == 'E' ? L"etw" :
                              command[0] == 'P' ? L"etwProbe" :
                              command[0] == 'W' ? L"etwWide" :
                              command[0] == 'B' ? L"etwWide100" :
                              command[0] == 'A' ? L"mixWide" :
                              command[0] == 'K' ? L"kernel100" :
                              command[0] == '1' ? L"kernelMix10" :
                              command[0] == '2' ? L"kernelMix25" :
                              command[0] == '3' ? L"kernelMix100" :
                              command[0] == 'C' ? L"etwCommon" :
                              command[0] == 'L' ? L"etwCommon64" :
                              command[0] == 'F' ? L"etw100" : L"mix", token);
        if (rc != 0 && rc != 3) break;
        command.clear();
    }
    CloseHandle(pipe);
    return result;
}

int wmain(int argc, wchar_t** argv) {
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32);
    Channel channel;
    if (argc == 3 && !wcscmp(argv[1], L"--channel")) return serve(argv[2]);
    if (elevated() != 0) return 2;
    if (argc == 3) return run(channel, argv[1], argv[2]);
    if (argc != 2 || wcscmp(argv[1], L"--probe")) return 2;
    Trace trace;
    trace.start();
    trace.finish();
    printf("{\"elevated\":%d,\"stage\":\"%s\",\"rc\":%lu,\"stop_rc\":%lu}\n",
           elevated(), trace.stage, trace.rc, trace.stop_rc);
    return trace.stop_rc ? 1 : trace.rc ? 3 : 0;
}
