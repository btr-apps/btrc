#include "../Native/StreamFile.h"
#include <stdlib.h>
#include <windows.h>

intptr_t btrcStreamFileOpen(const char *path) {
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (count <= 0) { return -1; }
    wchar_t *wide = malloc((size_t)count * sizeof *wide);
    if (!wide) { return -1; }
    HANDLE file = INVALID_HANDLE_VALUE;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, count) == count) {
        file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    }
    free(wide);
    return (intptr_t)file;
}

void btrcStreamFileClose(intptr_t file) { CloseHandle((HANDLE)file); }

int btrcStreamFileRead(intptr_t file, long long offset, unsigned char *out, int bytes) {
    OVERLAPPED at = {0};
    at.Offset = (DWORD)offset;
    at.OffsetHigh = (DWORD)((uint64_t)offset >> 32);
    DWORD got = 0;
    return ReadFile((HANDLE)file, out, (DWORD)bytes, &got, &at) && got == (DWORD)bytes;
}
