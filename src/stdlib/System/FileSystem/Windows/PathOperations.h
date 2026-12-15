#ifndef BTRC_WINDOWS_PATH_OPERATIONS_H
#define BTRC_WINDOWS_PATH_OPERATIONS_H

#include "../../../../runtime/windows-win32/windows_filesystem.h"
#include <limits.h>

static inline int btrcWinHardLink(const char *existing, const char *created) {
    wchar_t *source = NULL, *destination = NULL;
    int status = btrcWinLongPath(existing, &source);
    if (status != 0) { return status; }
    status = btrcWinLongPath(created, &destination);
    if (status == 0 && !CreateHardLinkW(destination, source, NULL)) {
        status = (int)GetLastError();
    }
    free(destination);
    free(source);
    return status;
}

static inline long long btrcWinFreeBytes(const char *path) {
    wchar_t *directory = NULL;
    if (btrcWinLongPath(path, &directory) != 0) { return -1; }
    DWORD attributes = GetFileAttributesW(directory);
    if (attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY)) {
        /* A file's volume is queried through its containing directory. */
        wchar_t *separator = wcsrchr(directory, L'\\');
        if (!separator) { free(directory); return -1; }
        separator[1] = 0;
    }
    /* Include a trailing separator even for a bare UNC share, where the
     * attribute query above may fail despite the share being accessible. */
    size_t length = wcslen(directory);
    if (length != 0 && directory[length - 1] != L'\\') {
        wchar_t *grown = (wchar_t *)realloc(directory, (length + 2) * sizeof(wchar_t));
        if (!grown) { free(directory); return -1; }
        directory = grown;
        directory[length] = L'\\';
        directory[length + 1] = 0;
    }
    ULARGE_INTEGER available;
    BOOL ok = GetDiskFreeSpaceExW(directory, &available, NULL, NULL);
    free(directory);
    return ok && available.QuadPart <= LLONG_MAX ? (long long)available.QuadPart : -1;
}

#endif
