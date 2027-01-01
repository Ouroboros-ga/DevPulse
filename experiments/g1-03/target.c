// Test workload only. All instances self-expire even if the controller disappears.
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned long long ticks(FILETIME t) {
    return ((unsigned long long)t.dwHighDateTime << 32) + t.dwLowDateTime;
}

static int exists(const char *path) {
    return GetFileAttributesA(path) != INVALID_FILE_ATTRIBUTES;
}

static int serve(int i) {
    WSADATA w;
    if (WSAStartup(MAKEWORD(2,2), &w)) return 10;
    SOCKET s = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int len = sizeof addr;
    BOOL yes = TRUE;
    if (setsockopt(s, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (char*)&yes, sizeof yes) ||
        bind(s, (SOCKADDR*)&addr, len) || getsockname(s, (SOCKADDR*)&addr, &len) ||
        listen(s, 4)) return 11;
    char path[32], id[33];
    snprintf(path, sizeof path, "id%d", i);
    FILE *f = fopen(path, "r");
    if (!f || fscanf(f, "%32s", id) != 1) return 12;
    fclose(f);
    snprintf(path, sizeof path, "port%d", i);
    f = fopen(path, "w");
    if (!f) return 13;
    fprintf(f, "%u\n", ntohs(addr.sin_port));
    fclose(f);
    ULONGLONG deadline = GetTickCount64() + 16000;
    while (!exists("stop") && GetTickCount64() < deadline) {
        fd_set reads;
        FD_ZERO(&reads);
        FD_SET(s, &reads);
        struct timeval tv = {0, 20000};
        if (select(0, &reads, NULL, NULL, &tv) <= 0) continue;
        SOCKET c = accept(s, NULL, NULL);
        if (c == INVALID_SOCKET) continue;
        char challenge[33] = {0}, answer[120];
        DWORD timeout = 400;
        setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, (char*)&timeout, sizeof timeout);
        if (recv(c, challenge, 32, MSG_WAITALL) == 32) {
            int n = snprintf(answer, sizeof answer, "%s %lu %s\n", id,
                             GetCurrentProcessId(), challenge);
            send(c, answer, n, 0);
        }
        closesocket(c);
    }
    closesocket(s);
    WSACleanup();
    return exists("stop") ? 0 : 14;
}

int main(int argc, char **argv) {
    if (argc != 6) return 1;
    int i = atoi(argv[4]);
    if (!strcmp(argv[1], "service")) return serve(i);
    int relay = !strcmp(argv[1], "relay");
    // Transfer a read-only copy of the original CreateProcess handle to this trial's controller.
    HANDLE owner = OpenProcess(PROCESS_DUP_HANDLE | PROCESS_QUERY_LIMITED_INFORMATION,
                               FALSE, strtoul(argv[2], NULL, 10));
    FILETIME birth, end, kernel, user, request;
    if (!owner || !GetProcessTimes(owner, &birth, &end, &kernel, &user) ||
        ticks(birth) != strtoull(argv[3], NULL, 10)) return 2;
    wchar_t image[32768], cmd[256];
    if (!GetModuleFileNameW(NULL, image, 32768)) return 3;
    swprintf(cmd, 256, L"child %ls %hs %hs %d %hs",
             relay ? L"launcher" : L"service", argv[2], argv[3], i, argv[5]);
    STARTUPINFOW si = {0};
    si.cb = sizeof si;
    PROCESS_INFORMATION pi;
    GetSystemTimePreciseAsFileTime(&request);
    if (!CreateProcessW(image, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL,
                        &si, &pi)) return 4;
    HANDLE copy;
    if (!DuplicateHandle(GetCurrentProcess(), pi.hProcess, owner, &copy,
                         SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, 0) ||
        !GetProcessTimes(pi.hProcess, &birth, &end, &kernel, &user)) return 5;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    CloseHandle(owner);
    char path[32];
    snprintf(path, sizeof path, "%s%d", argv[1], i);
    FILE *f = fopen(path, "w");
    if (!f) return 6;
    fprintf(f, "%lu %llu %lu %llu %llu\n", GetCurrentProcessId(), ticks(request),
            pi.dwProcessId, ticks(birth), (unsigned long long)copy);
    fclose(f);
    if (!strcmp(argv[5], "hold") || (!relay && !strcmp(argv[5], "middle"))) {
        ULONGLONG deadline = GetTickCount64() + 14000;
        while (!exists("release") && GetTickCount64() < deadline) Sleep(10);
        if (!exists("release")) return 7;
    }
    return 0;
}
