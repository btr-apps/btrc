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

typedef struct WinDirFrame {
    HANDLE handle;
    WIN32_FIND_DATAW pending;
    int hasPending;
    char *path;
    size_t pathLen;
    int depth;
} WinDirFrame;

struct BtrcDirEnumerator {
    WinDirFrame *frames;
    int frameCount;
    int frameCap;
    int recursive;
    int includeMetadata;
    int maxDepth;
    int skipHidden;
    int open;
    int done;
    int pendingDescend;

    char *pathBuf;
    size_t pathCap;
    size_t pathLen;
    size_t nameOffset;
    size_t nameLen;

    char *nameScratch;
    size_t nameScratchCap;

    int entryKind;
    int entryDepth;
    int entryHasMetadata;
    long long entrySize;
    long long entryMtime;

    int visitedCount;
    int skippedDirs;
    int statCalls;
    char lastError[256];
};

static void winDirEnumSetError(BtrcDirEnumerator *enumerator, const char *message) {
    if (enumerator == NULL) { return; }
    if (message == NULL) {
        enumerator->lastError[0] = '\0';
        return;
    }
    snprintf(enumerator->lastError, sizeof(enumerator->lastError), "%s", message);
}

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
        snprintf(enumerator->lastError, sizeof(enumerator->lastError), "win32 error %lu", (unsigned long)code);
        return;
    }
    while (len > 0u && (text[len - 1u] == '\r' || text[len - 1u] == '\n' || text[len - 1u] == ' ')) {
        text[--len] = '\0';
    }
    winDirEnumSetError(enumerator, text);
}

static int winDirEnumEnsurePath(BtrcDirEnumerator *enumerator, size_t needed) {
    if (needed <= enumerator->pathCap) { return 1; }
    size_t nextCap = enumerator->pathCap > 0 ? enumerator->pathCap : 256u;
    while (nextCap < needed) {
        if (nextCap > ((size_t)-1) / 2u) { return 0; }
        nextCap *= 2u;
    }
    char *grown = (char *)realloc(enumerator->pathBuf, nextCap);
    if (grown == NULL) { return 0; }
    enumerator->pathBuf = grown;
    enumerator->pathCap = nextCap;
    return 1;
}

static int winDirEnumEnsureName(BtrcDirEnumerator *enumerator, size_t needed) {
    if (needed <= enumerator->nameScratchCap) { return 1; }
    size_t nextCap = enumerator->nameScratchCap > 0 ? enumerator->nameScratchCap : 256u;
    while (nextCap < needed) {
        if (nextCap > ((size_t)-1) / 2u) { return 0; }
        nextCap *= 2u;
    }
    char *grown = (char *)realloc(enumerator->nameScratch, nextCap);
    if (grown == NULL) { return 0; }
    enumerator->nameScratch = grown;
    enumerator->nameScratchCap = nextCap;
    return 1;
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

static int winDirEnumPushFrame(BtrcDirEnumerator *enumerator, HANDLE handle, const WIN32_FIND_DATAW *first, const char *path, size_t pathLen, int depth) {
    if (enumerator->frameCount >= enumerator->frameCap) {
        int nextCap = enumerator->frameCap > 0 ? enumerator->frameCap * 2 : 16;
        WinDirFrame *grown = (WinDirFrame *)realloc(enumerator->frames, (size_t)nextCap * sizeof(WinDirFrame));
        if (grown == NULL) { return 0; }
        enumerator->frames = grown;
        enumerator->frameCap = nextCap;
    }
    char *copy = (char *)malloc(pathLen + 1u);
    if (copy == NULL) { return 0; }
    memcpy(copy, path, pathLen);
    copy[pathLen] = '\0';
    WinDirFrame *frame = &enumerator->frames[enumerator->frameCount++];
    frame->handle = handle;
    frame->pending = *first;
    frame->hasPending = 1;
    frame->path = copy;
    frame->pathLen = pathLen;
    frame->depth = depth;
    return 1;
}

static void winDirEnumPopFrame(BtrcDirEnumerator *enumerator) {
    if (enumerator->frameCount <= 0) { return; }
    WinDirFrame *top = &enumerator->frames[--enumerator->frameCount];
    if (top->handle != INVALID_HANDLE_VALUE && top->handle != NULL) { FindClose(top->handle); }
    free(top->path);
    top->handle = INVALID_HANDLE_VALUE;
    top->path = NULL;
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

BtrcDirEnumerator *btrcDirEnumOpen(const char *rootPath, int recursive, int includeMetadata, int maxDepth, int skipHidden) {
    BtrcDirEnumerator *enumerator = (BtrcDirEnumerator *)calloc(1u, sizeof(BtrcDirEnumerator));
    if (enumerator == NULL) { return NULL; }
    enumerator->recursive = recursive != 0 ? 1 : 0;
    enumerator->includeMetadata = includeMetadata != 0 ? 1 : 0;
    enumerator->maxDepth = maxDepth;
    enumerator->skipHidden = skipHidden != 0 ? 1 : 0;
    if (rootPath == NULL || rootPath[0] == '\0') {
        enumerator->done = 1;
        winDirEnumSetError(enumerator, "root path is empty");
        return enumerator;
    }
    size_t rootLen = strlen(rootPath);
    while (rootLen > 1u && (rootPath[rootLen - 1u] == '\\' || rootPath[rootLen - 1u] == '/')) {
        if (rootLen == 3u && rootPath[1] == ':') { break; }
        rootLen--;
    }
    if (!winDirEnumEnsurePath(enumerator, rootLen + 1u)) {
        enumerator->done = 1;
        winDirEnumSetError(enumerator, "out of memory");
        return enumerator;
    }
    memcpy(enumerator->pathBuf, rootPath, rootLen);
    enumerator->pathBuf[rootLen] = '\0';

    WIN32_FIND_DATAW first;
    DWORD err = 0u;
    HANDLE handle = winDirEnumStartFind(enumerator->pathBuf, rootLen, &first, &err);
    if (handle == INVALID_HANDLE_VALUE) {
        if (err == ERROR_FILE_NOT_FOUND) {
            wchar_t *wideRoot = winDirEnumUtf8ToWide(enumerator->pathBuf, rootLen, 0u);
            DWORD attrs = wideRoot != NULL ? GetFileAttributesW(wideRoot) : INVALID_FILE_ATTRIBUTES;
            free(wideRoot);
            if (attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0u) {
                enumerator->open = 1;
                enumerator->done = 1;
                return enumerator;
            }
        }
        enumerator->done = 1;
        winDirEnumSetWinError(enumerator, err);
        return enumerator;
    }
    if (!winDirEnumPushFrame(enumerator, handle, &first, enumerator->pathBuf, rootLen, 0)) {
        FindClose(handle);
        enumerator->done = 1;
        winDirEnumSetError(enumerator, "out of memory");
        return enumerator;
    }
    enumerator->open = 1;
    enumerator->done = 0;
    return enumerator;
}

void btrcDirEnumClose(BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL) { return; }
    while (enumerator->frameCount > 0) { winDirEnumPopFrame(enumerator); }
    free(enumerator->frames);
    free(enumerator->pathBuf);
    free(enumerator->nameScratch);
    free(enumerator);
}

int btrcDirEnumIsOpen(const BtrcDirEnumerator *enumerator) {
    return enumerator != NULL && enumerator->open != 0 && enumerator->done == 0 ? 1 : 0;
}

int btrcDirEnumIsDone(const BtrcDirEnumerator *enumerator) {
    return enumerator == NULL || enumerator->done != 0 ? 1 : 0;
}

int btrcDirEnumNext(BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL || !enumerator->open || enumerator->done) { return 0; }

    if (enumerator->pendingDescend) {
        enumerator->pendingDescend = 0;
        if (enumerator->frameCount > 0 && enumerator->pathBuf != NULL) {
            int nextDepth = enumerator->frames[enumerator->frameCount - 1].depth + 1;
            WIN32_FIND_DATAW first;
            DWORD err = 0u;
            HANDLE sub = winDirEnumStartFind(enumerator->pathBuf, enumerator->pathLen, &first, &err);
            if (sub != INVALID_HANDLE_VALUE) {
                if (!winDirEnumPushFrame(enumerator, sub, &first, enumerator->pathBuf, enumerator->pathLen, nextDepth)) {
                    FindClose(sub);
                    enumerator->skippedDirs++;
                    winDirEnumSetError(enumerator, "out of memory");
                }
            } else if (err != ERROR_FILE_NOT_FOUND) {
                enumerator->skippedDirs++;
                winDirEnumSetWinError(enumerator, err);
            }
        }
    }

    while (enumerator->frameCount > 0) {
        WinDirFrame *top = &enumerator->frames[enumerator->frameCount - 1];
        WIN32_FIND_DATAW data;
        if (top->hasPending) {
            data = top->pending;
            top->hasPending = 0;
        } else {
            if (!FindNextFileW(top->handle, &data)) {
                DWORD err = GetLastError();
                if (err != ERROR_NO_MORE_FILES) { winDirEnumSetWinError(enumerator, err); }
                winDirEnumPopFrame(enumerator);
                continue;
            }
        }

        if (data.cFileName[0] == L'.' &&
            (data.cFileName[1] == L'\0' || (data.cFileName[1] == L'.' && data.cFileName[2] == L'\0'))) {
            continue;
        }

        int utf8Len = WideCharToMultiByte(CP_UTF8, 0u, data.cFileName, -1, NULL, 0, NULL, NULL);
        if (utf8Len <= 1) { continue; }
        if (!winDirEnumEnsureName(enumerator, (size_t)utf8Len)) {
            winDirEnumSetError(enumerator, "out of memory");
            enumerator->done = 1;
            return 0;
        }
        if (WideCharToMultiByte(CP_UTF8, 0u, data.cFileName, -1, enumerator->nameScratch, utf8Len, NULL, NULL) <= 1) {
            continue;
        }
        size_t nameLen = (size_t)(utf8Len - 1);
        if (enumerator->skipHidden &&
            ((data.dwFileAttributes & FILE_ATTRIBUTE_HIDDEN) != 0u || enumerator->nameScratch[0] == '.')) {
            continue;
        }

        int endsWithSep = (top->pathLen > 0u && (top->path[top->pathLen - 1u] == '\\' || top->path[top->pathLen - 1u] == '/'));
        size_t fullLen = top->pathLen + (endsWithSep ? 0u : 1u) + nameLen;
        if (!winDirEnumEnsurePath(enumerator, fullLen + 1u)) {
            winDirEnumSetError(enumerator, "out of memory");
            enumerator->done = 1;
            return 0;
        }
        memcpy(enumerator->pathBuf, top->path, top->pathLen);
        size_t nameOff = top->pathLen;
        if (!endsWithSep) { enumerator->pathBuf[nameOff++] = '\\'; }
        memcpy(enumerator->pathBuf + nameOff, enumerator->nameScratch, nameLen);
        enumerator->pathBuf[fullLen] = '\0';
        enumerator->pathLen = fullLen;
        enumerator->nameOffset = nameOff;
        enumerator->nameLen = nameLen;

        int kind = 1;
        if ((data.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0u) {
            kind = 3;
        } else if ((data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0u) {
            kind = 2;
        }

        long long size = kind == 1
            ? (long long)(((unsigned long long)data.nFileSizeHigh << 32) | (unsigned long long)data.nFileSizeLow)
            : 0LL;
        long long mtime = winDirEnumFileTimeToUnixSeconds(data.ftLastWriteTime);

        enumerator->entryKind = kind;
        enumerator->entryDepth = top->depth;
        enumerator->entryHasMetadata = 1;
        enumerator->entrySize = size;
        enumerator->entryMtime = mtime;
        enumerator->visitedCount++;

        if (kind == 2 && enumerator->recursive && (enumerator->maxDepth < 0 || top->depth < enumerator->maxDepth)) {
            enumerator->pendingDescend = 1;
        }
        return 1;
    }

    enumerator->done = 1;
    return 0;
}

int btrcDirEnumEntryKind(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryKind; }
int btrcDirEnumEntryDepth(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryDepth; }
int btrcDirEnumEntryHasMetadata(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->entryHasMetadata; }
long long btrcDirEnumEntrySize(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0LL : enumerator->entrySize; }
long long btrcDirEnumEntryMtime(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0LL : enumerator->entryMtime; }
int btrcDirEnumEntryPathLength(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : (int)enumerator->pathLen; }

int btrcDirEnumEntryCopyPath(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    if ((size_t)capacity < enumerator->pathLen) { return -1; }
    if (enumerator->pathLen > 0u) { memcpy(destination, enumerator->pathBuf, enumerator->pathLen); }
    return (int)enumerator->pathLen;
}

int btrcDirEnumEntryNameLength(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : (int)enumerator->nameLen; }

int btrcDirEnumEntryCopyName(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    if ((size_t)capacity < enumerator->nameLen) { return -1; }
    if (enumerator->nameLen > 0u) { memcpy(destination, enumerator->pathBuf + enumerator->nameOffset, enumerator->nameLen); }
    return (int)enumerator->nameLen;
}

int btrcDirEnumVisitedCount(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->visitedCount; }
int btrcDirEnumSkippedDirs(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->skippedDirs; }
int btrcDirEnumStatCalls(const BtrcDirEnumerator *enumerator) { return enumerator == NULL ? 0 : enumerator->statCalls; }

int btrcDirEnumLastErrorLength(const BtrcDirEnumerator *enumerator) {
    if (enumerator == NULL) { return 0; }
    return (int)strlen(enumerator->lastError);
}

int btrcDirEnumCopyLastError(const BtrcDirEnumerator *enumerator, char *destination, int capacity) {
    if (enumerator == NULL || destination == NULL || capacity < 0) { return -1; }
    size_t len = strlen(enumerator->lastError);
    if ((size_t)capacity < len) { return -1; }
    if (len > 0u) { memcpy(destination, enumerator->lastError, len); }
    return (int)len;
}
