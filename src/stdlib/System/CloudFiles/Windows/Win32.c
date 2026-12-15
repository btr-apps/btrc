#include "CloudApi.h"
#include "Session.h"
#include "../../../Net/Sockets/Windows/Win32Sockets.h"
#include <windows.h>
#include <stdlib.h>
#include <string.h>

static INIT_ONCE once = INIT_ONCE_STATIC_INIT;
static CloudApi api;
static BOOL CALLBACK load(PINIT_ONCE init, PVOID parameter, PVOID *context) {
    (void)init;
    (void)parameter;
    (void)context;
    HMODULE library = LoadLibraryExW(L"CldApi.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!library)
        return FALSE;
#define LOAD(field, name)                                                                                              \
    do {                                                                                                               \
        FARPROC address = GetProcAddress(library, name);                                                               \
        if (!address) {                                                                                                \
            FreeLibrary(library);                                                                                      \
            return FALSE;                                                                                              \
        }                                                                                                              \
        memcpy(&api.field, &address, sizeof(address));                                                                 \
    } while (0)
    LOAD(registerRoot, "CfRegisterSyncRoot");
    LOAD(connect, "CfConnectSyncRoot");
    LOAD(disconnect, "CfDisconnectSyncRoot");
    LOAD(execute, "CfExecute");
    LOAD(create, "CfCreatePlaceholders");
    LOAD(rootInfo, "CfGetSyncRootInfoByHandle");
    LOAD(placeholderInfo, "CfGetPlaceholderInfo");
    LOAD(state, "CfGetPlaceholderStateFromAttributeTag");
#undef LOAD
    return TRUE;
}

const CloudApi *cloudApi(void) { return InitOnceExecuteOnce(&once, load, NULL, NULL) ? &api : NULL; }

int cloudWide(const char *source, wchar_t *dest, int capacity) {
    return source && MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, source, -1, dest, capacity);
}

int cloudUtf8(const wchar_t *source, char *dest, int capacity) {
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, source, -1, dest, capacity, NULL, NULL);
}

int cloudPrefix(const wchar_t *text, const wchar_t *prefix, size_t length) {
    return CompareStringOrdinal(text, (int)length, prefix, (int)length, TRUE) == CSTR_EQUAL;
}

int cloudSignalOpen(int pair[2]) { return btrcWinSocketPair(btrcWinSocketDefaultRegistry(), &pair[0], &pair[1]) == 0; }

void cloudSignalClose(int pair[2]) {
    btrcWinSocketClose(btrcWinSocketDefaultRegistry(), pair[0]);
    btrcWinSocketClose(btrcWinSocketDefaultRegistry(), pair[1]);
}

void cloudSignalSet(int pair[2], int ready) {
    char byte = 1;
    int count;
    if (ready)
        btrcWinSocketSend(btrcWinSocketDefaultRegistry(), pair[1], &byte, 1, &count);
    else
        btrcWinSocketReceive(btrcWinSocketDefaultRegistry(), pair[0], &byte, 1, &count);
}

/* Reject aliases and junctions in the root and in any placeholder parent.
 * The handle denies concurrent renames while CfCreatePlaceholders runs. */
enum { SNAPSHOT, DIRECTORY_ONLY, METADATA };
static HANDLE openChecked(const wchar_t *path, int mode) {
    DWORD flags = FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_OPEN_NO_RECALL;
    if (mode != SNAPSHOT)
        flags |= FILE_FLAG_BACKUP_SEMANTICS;
    HANDLE dir =
        CreateFileW(path, mode != SNAPSHOT ? FILE_READ_ATTRIBUTES : GENERIC_READ,
                    FILE_SHARE_READ | (mode != SNAPSHOT ? FILE_SHARE_WRITE : 0), NULL, OPEN_EXISTING, flags, NULL);
    if (dir == INVALID_HANDLE_VALUE)
        return dir;
    FILE_ATTRIBUTE_TAG_INFO tag;
    wchar_t resolved[CLOUD_PATH + 4];
    DWORD count = GetFinalPathNameByHandleW(dir, resolved, CLOUD_PATH + 4, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
    if (!GetFileInformationByHandleEx(dir, FileAttributeTagInfo, &tag, sizeof(tag)) ||
        (mode != METADATA && ((tag.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) != (mode == DIRECTORY_ONLY)) ||
        ((tag.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) && (tag.ReparseTag & ~0xf000u) != 0x9000001au) ||
        count != wcslen(path) + 4 || wcsncmp(resolved, L"\\\\?\\", 4) || !cloudPrefix(resolved + 4, path, count - 4)) {
        CloseHandle(dir);
        return INVALID_HANDLE_VALUE;
    }
    return dir;
}

int cloudRoot(const wchar_t *root, const char *identity, int length, const wchar_t *provider) {
    HANDLE dir = openChecked(root, DIRECTORY_ONLY);
    if (dir == INVALID_HANDLE_VALUE)
        return CF_INVALID;
    CloudRootInfo *info = calloc(1, sizeof(*info));
    if (!info) {
        CloseHandle(dir);
        return CF_NO_MEMORY;
    }
    BY_HANDLE_FILE_INFORMATION file;
    uint32_t returned = 0;
    int status = api.rootInfo(dir, 1, info, sizeof(*info), &returned);
    if (status >= 0) {
        /* The lookup also succeeds for children. Compare the root file ID. */
        status = GetFileInformationByHandle(dir, &file) &&
                         (((uint64_t)file.nFileIndexHigh << 32) | file.nFileIndexLow) == (uint64_t)info->id &&
                         returned >= offsetof(CloudRootInfo, identity) + (size_t)length &&
                         info->length == (uint32_t)length && !memcmp(info->identity, identity, (size_t)length) &&
                         (!provider || !wcsncmp(info->name, provider, 256))
                     ? 0
                     : CF_INVALID;
    } else if (provider && (status == HRESULT_FROM_WIN32(376) || status == HRESULT_FROM_WIN32(390))) {
        /* ERROR_NOT_A_CLOUD_FILE or ERROR_CLOUD_FILE_NOT_UNDER_SYNC_ROOT */
        status = 1;
    }
    free(info);
    CloseHandle(dir);
    return status;
}

int cloudCreate(const wchar_t *root, CloudPlaceholder *item) {
    wchar_t parent[CLOUD_PATH];
    const wchar_t *separator = wcsrchr(item->path, L'\\');
    size_t length = wcslen(root);
    wcscpy(parent, root);
    if (separator) {
        size_t bytes = (size_t)(separator - item->path);
        if (length + bytes + 2 > CLOUD_PATH)
            return CF_INVALID;
        parent[length++] = L'\\';
        wmemcpy(parent + length, item->path, bytes);
        parent[length + bytes] = 0;
        item->path = separator + 1;
    }
    HANDLE dir = openChecked(parent, DIRECTORY_ONLY);
    if (dir == INVALID_HANDLE_VALUE)
        return CF_INVALID;
    uint32_t processed = 0;
    int status = api.create(parent, item, 1, 0, &processed);
    CloseHandle(dir);
    if (status < 0)
        return status;
    return processed == 1 ? item->result : CF_INVALID;
}

static long long ticks(FILETIME time) {
    return (long long)(((uint64_t)time.dwHighDateTime << 32) | time.dwLowDateTime);
}

int cloudDirty(const wchar_t *root, const char *path, int *directory, long long *modifiedTicks) {
    wchar_t full[CLOUD_PATH];
    size_t n = wcslen(root);
    if (n + 2 >= CLOUD_PATH)
        return 1;
    wcscpy(full, root);
    full[n++] = L'\\';
    if (!cloudWide(path, full + n, CLOUD_PATH - (int)n))
        return 1;
    for (wchar_t *p = full + n; *p; ++p)
        if (*p == L'/')
            *p = L'\\';
    WIN32_FIND_DATAW data;
    HANDLE found = FindFirstFileW(full, &data);
    if (found == INVALID_HANDLE_VALUE)
        return 1;
    FindClose(found);
    *modifiedTicks = ticks(data.ftLastWriteTime);
    *directory = (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
    uint32_t state = api.state(data.dwFileAttributes, data.dwReserved0);
    return state == UINT32_MAX || !(state & CF_IN_SYNC);
}

int cloudInspect(const wchar_t *path, BtrcCloudNote *note, char *identity) {
    HANDLE file = openChecked(path, METADATA);
    if (file == INVALID_HANDLE_VALUE)
        return 0;
    BY_HANDLE_FILE_INFORMATION entry;
    CloudBasicInfo basic;
    uint32_t returned = 0;
    int ok = GetFileInformationByHandle(file, &entry);
    if (ok) {
        note->modifiedTicks = ticks(entry.ftLastWriteTime);
        note->directory = (entry.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
        note->size = (long long)(((uint64_t)entry.nFileSizeHigh << 32) | entry.nFileSizeLow);
        note->fileId = (long long)(((uint64_t)entry.nFileIndexHigh << 32) | entry.nFileIndexLow);
        note->dirty = 1;
        if (entry.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) {
            ok = api.placeholderInfo(file, 0, &basic, sizeof(basic), &returned) >= 0 &&
                 returned >= offsetof(CloudBasicInfo, identity) && basic.fileId == note->fileId &&
                 basic.length <= CLOUD_IDENTITY && returned >= offsetof(CloudBasicInfo, identity) + basic.length;
            if (ok) {
                memcpy(identity, basic.identity, basic.length);
                note->identityLength = (int)basic.length;
                note->dirty = !basic.inSync;
            }
        }
    }
    CloseHandle(file);
    return ok;
}

struct CloudReader {
    HANDLE file;
};

BtrcCloudSource cloudOpen(const wchar_t *path, long long fileId, long long size, long long modifiedTicks) {
    HANDLE file = openChecked(path, SNAPSHOT);
    if (file == INVALID_HANDLE_VALUE)
        return NULL;
    BY_HANDLE_FILE_INFORMATION info;
    FILE_ATTRIBUTE_TAG_INFO tag;
    if (!GetFileInformationByHandle(file, &info) || info.nNumberOfLinks != 1 ||
        !cloudSameSnapshot(((uint64_t)info.nFileIndexHigh << 32) | info.nFileIndexLow,
                           ((uint64_t)info.nFileSizeHigh << 32) | info.nFileSizeLow, ticks(info.ftLastWriteTime),
                           fileId, size, modifiedTicks) ||
        !GetFileInformationByHandleEx(file, FileAttributeTagInfo, &tag, sizeof(tag)) ||
        (tag.FileAttributes & FILE_ATTRIBUTE_OFFLINE) ||
        (api.state(tag.FileAttributes, tag.ReparseTag) & (CF_IN_SYNC | CF_PARTIAL_FILE | CF_PARTIAL_DISK))) {
        CloseHandle(file);
        return NULL;
    }
    BtrcCloudSource reader = malloc(sizeof(*reader));
    if (reader)
        reader->file = file;
    else
        CloseHandle(file);
    return reader;
}

int btrcCloudRead(BtrcCloudSource source, char *data, int amount) {
    DWORD count = 0;
    if (amount <= 0 || !ReadFile(source->file, data, (DWORD)amount, &count, NULL))
        return -1;
    return (int)count;
}

void btrcCloudCloseReader(BtrcCloudSource source) {
    if (!source)
        return;
    CloseHandle(source->file);
    free(source);
}
