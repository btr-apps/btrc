#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#ifndef _FILE_OFFSET_BITS
#define _FILE_OFFSET_BITS 64
#endif
#include "../Native/StreamFile.h"
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>

intptr_t btrcStreamFileOpen(const char *path) { return open(path, O_RDONLY | O_CLOEXEC); }
void btrcStreamFileClose(intptr_t file) { close((int)file); }

int btrcStreamFileRead(intptr_t file, long long offset, unsigned char *out, int bytes) {
    int got = 0;
    while (got < bytes) {
        ssize_t n = pread((int)file, out + got, (size_t)(bytes - got), (off_t)(offset + got));
        if (n < 0 && errno == EINTR) { continue; }
        if (n <= 0) { return 0; }
        got += (int)n;
    }
    return 1;
}
