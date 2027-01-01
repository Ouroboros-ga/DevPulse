// One executable for both generations, with no dependency on the observer.
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned long long ticks(FILETIME t) {
    return ((unsigned long long)t.dwHighDateTime << 32) | t.dwLowDateTime;
}

static int server(const char *id) {
    HANDLE done = OpenEventA(SYNCHRONIZE, FALSE, id);
    WSADATA w;
    if (!done || WSAStartup(MAKEWORD(2,2), &w)) return 10;
    SOCKET s = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int len = sizeof addr;
    BOOL yes = TRUE;
    WSAEVENT ready = WSACreateEvent();
    if (setsockopt(s, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (char*)&yes, sizeof yes) ||
        bind(s, (SOCKADDR*)&addr, len) || getsockname(s, (SOCKADDR*)&addr, &len) ||
        listen(s, 4) || WSAEventSelect(s, ready, FD_ACCEPT)) return 11;
    FILE *f = fopen(id, "w");
    if (!f) return 12;
    fprintf(f, "%u\n", ntohs(addr.sin_port));
    fclose(f);
    HANDLE events[] = {done, ready};
    ULONGLONG until = GetTickCount64()+240000;
    int rc = 13;
    while (GetTickCount64() < until) {
        DWORD which = WaitForMultipleObjects(2, events, FALSE, 10000);
        if (which == WAIT_OBJECT_0) { rc = 0; break; }
        if (which == WAIT_TIMEOUT) continue;
        if (which != WAIT_OBJECT_0+1) break;
        WSANETWORKEVENTS state;
        if (WSAEnumNetworkEvents(s, ready, &state)) break;
        SOCKET c = accept(s, NULL, NULL);
        if (c == INVALID_SOCKET) continue;
        char nonce[33] = {0}, answer[128];
        DWORD timeout = 500;
        u_long blocking = 0;
        WSAEventSelect(c, NULL, 0);
        ioctlsocket(c, FIONBIO, &blocking);
        setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, (char*)&timeout, sizeof timeout);
        if (recv(c, nonce, 32, MSG_WAITALL) == 32) {
            int n = snprintf(answer, sizeof answer, "%s %lu %s\n", id,
                             GetCurrentProcessId(), nonce);
            send(c, answer, n, 0);
        }
        closesocket(c);
    }
    closesocket(s);
    WSACloseEvent(ready);
    CloseHandle(done);
    WSACleanup();
    return rc;
}

static int gate(char expected) {
    HANDLE h = GetStdHandle(STD_INPUT_HANDLE);
    ULONGLONG until = GetTickCount64()+15000;
    DWORD n;
    char c;
    while (GetTickCount64() < until && PeekNamedPipe(h, NULL, 0, NULL, &n, NULL)) {
        if (n) return ReadFile(h, &c, 1, &n, NULL) && n && c == expected;
        Sleep(10);
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 3 || strlen(argv[2]) != 32 ||
        strspn(argv[2], "0123456789abcdef") != 32) return 1;
    if (!strcmp(argv[1], "serve")) return server(argv[2]);
    if (!gate('G')) return 2;
    wchar_t image[32768], cmd[128];
    if (!GetModuleFileNameW(NULL, image, 32768)) return 3;
    swprintf(cmd, 128, L"pair serve %hs", argv[2]);
    STARTUPINFOW si = {0};
    si.cb = sizeof si;
    PROCESS_INFORMATION pi;
    FILETIME request, born, end, kernel, user;
    GetSystemTimePreciseAsFileTime(&request);
    if (!CreateProcessW(image, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL,
                        &si, &pi)) return 4;
    CloseHandle(pi.hThread);
    if (!GetProcessTimes(pi.hProcess, &born, &end, &kernel, &user)) return 5;
    // Private pipe to controller. The raw handle value is used only for DuplicateHandle.
    printf("%lu %llu %lu %llu %llu\n", GetCurrentProcessId(), ticks(request),
           pi.dwProcessId, ticks(born), (unsigned long long)pi.hProcess);
    fflush(stdout);
    int ok = gate('X');
    CloseHandle(pi.hProcess);
    return ok ? 0 : 6;
}
