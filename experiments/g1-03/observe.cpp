// Windows 11 x64, private job scope. No command lines, names, roles or ground truth.
#include <windows.h>
#include <winternl.h>
#include <algorithm>
#include <cstdio>
#include <map>
#include <set>
#include <vector>
#include <stdexcept>
#include <cstring>

using Tick = unsigned long long;
struct Basic {
    ULONG next;
    HANDLE pid, parent;
    Tick sequence;
    UNICODE_STRING name;
};
static_assert(sizeof(Basic) == 48);
static Tick ft() {
    FILETIME t;
    GetSystemTimePreciseAsFileTime(&t);
    return (Tick(t.dwHighDateTime) << 32) | t.dwLowDateTime;
}
static Tick qpc() {
    LARGE_INTEGER n;
    QueryPerformanceCounter(&n);
    return n.QuadPart;
}
static void check(bool ok) {
    if (!ok) throw std::runtime_error("native observation failed");
}
struct Row {
    DWORD pid, parent;
    Tick seq, created, first, last, pending, ended, seen;
    HANDLE handle;
    bool current;
    void drop() {
        if (handle) CloseHandle(handle);
        handle = nullptr;
        current = false;
    }
    void poll() {
        if (!handle) return;
        Tick before = ft();
        auto status = WaitForSingleObject(handle, 0);
        if (status == WAIT_TIMEOUT) {
            pending = before;
            return;
        }
        FILETIME born, end, k, u;
        check(status == WAIT_OBJECT_0 && GetProcessTimes(handle, &born, &end, &k, &u));
        check(((Tick(born.dwHighDateTime) << 32) | born.dwLowDateTime) == created);
        ended = (Tick(end.dwHighDateTime) << 32) | end.dwLowDateTime;
        seen = ft();
        drop();
    }
};

struct Observer {
    HANDLE job;
    std::vector<BYTE> buf = std::vector<BYTE>(1 << 20);
    std::map<Tick,Row> rows;
    std::set<DWORD> unavailable;
    std::vector<Tick> samples;
    Tick start = ft(), pause = 0, resume = 0;

    void sample() {
        samples.push_back(qpc());
        for (auto& pair : rows) {
            pair.second.current = false;
            pair.second.poll();
        }
        alignas(8) BYTE list[4096];
        check(QueryInformationJobObject(job, JobObjectBasicProcessIdList, list, sizeof list, nullptr));
        auto ids = reinterpret_cast<JOBOBJECT_BASIC_PROCESS_ID_LIST*>(list);
        auto begin = ids->ProcessIdList, finish = begin + ids->NumberOfProcessIdsInList;
        ULONG size;
        NTSTATUS status;
        while ((status = NtQuerySystemInformation(SYSTEM_INFORMATION_CLASS(252),
                       buf.data(), ULONG(buf.size()), &size)) == NTSTATUS(0xc0000004)) {
            check(size < (1u << 26));
            buf.resize(size + 65536);
        }
        check(status == 0);
        for (ULONG off = 0; off + sizeof(Basic) <= size;) {
            auto& b = *reinterpret_cast<Basic*>(buf.data()+off);
            if (std::find(begin, finish, ULONG_PTR(b.pid)) != finish) record(b);
            if (!b.next) break;
            check(b.next <= size-off && b.next >= sizeof(Basic));
            off += b.next;
        }
    }
    void record(const Basic& b) {
        DWORD pid = DWORD(ULONG_PTR(b.pid)), parent = DWORD(ULONG_PTR(b.parent));
        auto& r = rows[b.sequence];
        if (r.ended) return;
        if (!r.handle) {
            HANDLE h = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
            BOOL member = FALSE;
            Tick seq = 0;
            FILETIME born, end, k, u;
            if (!h || !IsProcessInJob(h, job, &member) || !member ||
                NtQueryInformationProcess(h, PROCESSINFOCLASS(92), &seq, sizeof seq, nullptr) ||
                !seq || seq != b.sequence || !GetProcessTimes(h, &born, &end, &k, &u)) {
                if (h) CloseHandle(h);
                unavailable.insert(pid);
                return;
            }
            Tick created = (Tick(born.dwHighDateTime) << 32) | born.dwLowDateTime;
            if (!r.first) r = {pid,parent,seq,created,ft(),0,0,0,0,h,false};
            check(created == r.created);
            r.handle = h;
        }
        check(r.parent == parent && r.pid == pid);
        r.last = ft();
        r.current = true;
        r.poll();
    }
    void emit() {
        LARGE_INTEGER f;
        QueryPerformanceFrequency(&f);
        printf("{\"start\":%llu,\"pause\":%llu,\"resume\":%llu,\"at\":%llu,"
               "\"frequency\":%lld,\"samples\":[", start,pause,resume,ft(),f.QuadPart);
        bool comma = false;
        for (auto t : samples) { printf("%s%llu",comma?",":"",t); comma = true; }
        printf("],\"unavailable\":[");
        comma = false;
        for (auto p : unavailable) { printf("%s%lu",comma?",":"",p); comma = true; }
        printf("],\"rows\":[");
        comma = false;
        for (auto& pair : rows) {
            auto& r = pair.second;
            if (!r.first) continue;
            printf("%s{\"pid\":%lu,\"parent\":%lu,\"seq\":%llu,\"created\":%llu,"
                   "\"first\":%llu,\"last\":%llu,\"pending\":%llu,\"ended\":%llu,"
                   "\"seen\":%llu,\"current\":%s}", comma?",":"", r.pid,r.parent,r.seq,
                   r.created,r.first,r.last,r.pending,r.ended,r.seen,r.current?"true":"false");
            comma = true;
        }
        puts("]}");
    }
    void release() {
        for (auto& pair : rows) pair.second.drop();
    }
};

int main(int argc, char** argv) try {
    if (argc != 3) return 1;
    setvbuf(stdout, nullptr, _IONBF, 0);
    Observer o;
    o.job = OpenJobObjectA(JOB_OBJECT_QUERY, FALSE, argv[1]);
    check(o.job);
    bool history = !strcmp(argv[2], "history"), paused = false;
    HANDLE timer = CreateWaitableTimerExW(nullptr,nullptr,2,TIMER_ALL_ACCESS);
    LARGE_INTEGER due;
    due.QuadPart = -100000;
    if (history) check(timer && SetWaitableTimer(timer, &due, 10, nullptr, nullptr, FALSE));
    if (history) o.sample();
    puts("ready");
    for (;;) {
        DWORD size;
        if (!PeekNamedPipe(GetStdHandle(STD_INPUT_HANDLE),nullptr,0,nullptr,&size,nullptr)) break;
        if (size || !history || paused) {
            int c = getchar();
            if (c == EOF || c == 'X') break;
            if (c == 'P') {
                o.release();
                o.pause = ft();
                paused = true;
                puts("paused");
            } else if (c == 'R') {
                o.resume = ft();
                paused = false;
                puts("resumed");
            } else if (c == 'Q' && !paused) {
                if (!history) {
                    o.release();
                    o.rows.clear();
                    o.unavailable.clear();
                    o.samples.clear();
                    o.start = ft();
                    o.pause = o.resume = 0;
                }
                o.sample();
                o.emit();
                if (!history) o.release();
            } else return 2;
        } else {
            check(WaitForSingleObject(timer, 1000) == WAIT_OBJECT_0);
            o.sample();
        }
    }
    o.release();
    CloseHandle(timer);
    CloseHandle(o.job);
    return 0;
} catch (...) { return 3; }
