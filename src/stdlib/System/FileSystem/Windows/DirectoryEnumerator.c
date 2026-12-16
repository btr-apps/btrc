#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif

#include "../DirectoryEnumeratorNative.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

#ifndef FIND_FIRST_EX_LARGE_FETCH
#define FIND_FIRST_EX_LARGE_FETCH 0x00000002
#endif

#include "../DirectoryEnumeratorPolicy.generated.h"

typedef struct WinDirFrame {
    HANDLE handle;
    WIN32_FIND_DATAW data;
    int hasPending;
    size_t prefix;
} WinDirFrame;

static char dirSeparator(void) { return '\\'; }
static size_t dirFrameBytes(void) { return sizeof(WinDirFrame); }

static void winDirEnumSetWinError(BtrcDirEnumerator *enumerator, DWORD code) {
    char text[224];
    DWORD len = FormatMessageA(
        FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
        NULL,
        code,
        0u,
        text,
        (DWORD)sizeof(text),
        NULL
    );
    if (len == 0u) {
        snprintf(enumerator->error, sizeof(enumerator->error), "win32 error %lu", (unsigned long)code);
        return;
    }
    while (len > 0u && (text[len - 1u] == '\r' || text[len - 1u] == '\n' || text[len - 1u] == ' ')) {
        text[--len] = '\0';
    }
    dirError(enumerator, text);
}

static wchar_t *winDirEnumUtf8ToWide(const char *utf8, size_t len, size_t extraChars) {
    if (utf8 == NULL || len == 0u) { return NULL; }
    int needed = MultiByteToWideChar(CP_UTF8, 0u, utf8, (int)len, NULL, 0);
    if (needed <= 0) { return NULL; }
    wchar_t *wide = (wchar_t *)malloc(((size_t)needed + extraChars + 1u) * sizeof(wchar_t));
    if (wide == NULL) { return NULL; }
    if (MultiByteToWideChar(CP_UTF8, 0u, utf8, (int)len, wide, needed) != needed) {
        free(wide);
        return NULL;
    }
    wide[needed] = L'\0';
    return wide;
}

static HANDLE winDirEnumStartFind(const char *dirPath, size_t dirLen, WIN32_FIND_DATAW *outData, DWORD *errOut) {
    wchar_t *pattern = winDirEnumUtf8ToWide(dirPath, dirLen, 3u);
    if (pattern == NULL) {
        if (errOut != NULL) { *errOut = ERROR_NOT_ENOUGH_MEMORY; }
        return INVALID_HANDLE_VALUE;
    }
    size_t wlen = wcslen(pattern);
    if (wlen > 0u && pattern[wlen - 1u] != L'\\' && pattern[wlen - 1u] != L'/') {
        pattern[wlen++] = L'\\';
    }
    pattern[wlen++] = L'*';
    pattern[wlen] = L'\0';
    HANDLE handle = FindFirstFileExW(
        pattern,
        FindExInfoBasic,
        outData,
        FindExSearchNameMatch,
        NULL,
        FIND_FIRST_EX_LARGE_FETCH
    );
    if (handle == INVALID_HANDLE_VALUE && errOut != NULL) {
        *errOut = GetLastError();
    }
    free(pattern);
    return handle;
}

static long long winDirEnumFileTimeToUnixSeconds(FILETIME ft) {
    unsigned long long ticks = ((unsigned long long)ft.dwHighDateTime << 32) | (unsigned long long)ft.dwLowDateTime;
    const unsigned long long epochDiff = 116444736000000000ULL;
    if (ticks < epochDiff) { return 0LL; }
    return (long long)((ticks - epochDiff) / 10000000ULL);
}

static int dirOpenFrame(BtrcDirEnumerator *walk, size_t length) {
    WinDirFrame *frame = &((WinDirFrame *)walk->frames)[walk->count];
    DWORD error = 0u;
    frame->handle = winDirEnumStartFind(walk->path.bytes, length, &frame->data, &error);
    if (frame->handle == INVALID_HANDLE_VALUE) {
        if (error == ERROR_FILE_NOT_FOUND) {
            if (walk->count > 0) { return 0; }
            wchar_t *root = winDirEnumUtf8ToWide(walk->path.bytes, length, 0u);
            DWORD attrs = root != NULL ? GetFileAttributesW(root) : INVALID_FILE_ATTRIBUTES;
            free(root);
            if (attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY)) { return 0; }
        }
        winDirEnumSetWinError(walk, error);
        return -1;
    }
    frame->prefix = length;
    frame->hasPending = 1;
    return 1;
}

static void dirCloseFrame(BtrcDirEnumerator *walk) {
    WinDirFrame *frames = walk->frames;
    FindClose(frames[walk->count].handle);
}

static int dirReadEntry(BtrcDirEnumerator *walk) {
    WinDirFrame *frame = &((WinDirFrame *)walk->frames)[walk->count - 1];
    WIN32_FIND_DATAW *data = &frame->data;
    if (!frame->hasPending && !FindNextFileW(frame->handle, data)) {
        DWORD error = GetLastError();
        if (error != ERROR_NO_MORE_FILES) { winDirEnumSetWinError(walk, error); }
        return 0;
    }
    frame->hasPending = 0;

    /* Three UTF-8 bytes per UTF-16 code unit also covers surrogate pairs. */
    int capacity = (int)(3 * sizeof(data->cFileName) / sizeof(WCHAR));
    if (!dirReserve(&walk->scratch, (size_t)capacity)) {
        dirError(walk, "out of memory");
        walk->done = 1;
        return -1;
    }
    if (WideCharToMultiByte(CP_UTF8, 0u, data->cFileName, -1, walk->scratch.bytes,
            capacity, NULL, NULL) <= 1) { return -1; }
    DWORD attrs = data->dwFileAttributes;
    if (!dirAccept(walk, frame->prefix, walk->scratch.bytes, (attrs & FILE_ATTRIBUTE_HIDDEN) != 0)) { return -1; }
    walk->kind = (attrs & FILE_ATTRIBUTE_REPARSE_POINT) ? 3 : (attrs & FILE_ATTRIBUTE_DIRECTORY) ? 2 : 1;
    walk->hasMetadata = 1;
    walk->size = walk->kind == 1
        ? (long long)(((unsigned long long)data->nFileSizeHigh << 32) | data->nFileSizeLow) : 0LL;
    walk->mtime = winDirEnumFileTimeToUnixSeconds(data->ftLastWriteTime);
    return 1;
}
