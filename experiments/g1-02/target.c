/* A sleeping fixture with no access to the observer or the answer files. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    unsigned long ms = strtoul(argv[1], NULL, 10);
    int code = atoi(argv[2]);
    if (ms > 20000 || (code != 0 && code != 7)) return 2;
    printf("%lu %lu\n", GetCurrentProcessId(), strtoul(argv[3], NULL, 10));
    fflush(stdout);
    if (ms) {
        Sleep(ms);
    } else {
        unsigned long challenge;
        while (scanf("%lu", &challenge) == 1) {
            printf("%lu %lu\n", GetCurrentProcessId(), challenge);
            fflush(stdout);
        }
    }
    return code;
}
