/* btrc-native-justification: abi - loads CldApi.dll at run time and copies its procedure addresses into a function table, since MinGW has no import library for Cloud Files. */
#include "CloudApi.h"
#include "Session.h"
#include "../../../Net/Sockets/Windows/Win32Sockets.h"
#include <windows.h>
#include <stdbool.h>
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

struct WinCloudFile;
struct WinCloudTag;
struct WinCloudInspection;
static bool winCloudBasic(HANDLE file, struct WinCloudInspection *inspection, char *identity);
static bool winCloudFile(HANDLE handle, struct WinCloudFile *file);
static bool winCloudTag(HANDLE handle, struct WinCloudTag *tag);
static int winCloudCreate(const wchar_t *parent, const wchar_t *name, void *item);
static int winCloudDirty(const wchar_t *path, int *directory, long long *modified);

static HANDLE winCloudOpen(const wchar_t *path, bool snapshot) {
    DWORD flags = FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_OPEN_NO_RECALL;
    if (!snapshot)
        flags |= FILE_FLAG_BACKUP_SEMANTICS;
    HANDLE file = CreateFileW(path, snapshot ? GENERIC_READ : FILE_READ_ATTRIBUTES,
                              FILE_SHARE_READ | (snapshot ? 0 : FILE_SHARE_WRITE), NULL, OPEN_EXISTING, flags, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static int winCloudResolved(HANDLE file, wchar_t *path, int capacity) {
    return (int)GetFinalPathNameByHandleW(file, path, (DWORD)capacity, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
}

static bool winCloudLocal(uint32_t attributes, uint32_t tag) {
    return !(api.state(attributes, tag) & (CF_IN_SYNC | CF_PARTIAL_FILE | CF_PARTIAL_DISK));
}

#include "WinCloudPolicy.generated.h"

_Static_assert(sizeof(wchar_t) == sizeof(uint16_t), "Cloud paths require UTF-16");
_Static_assert((int)WIN_CLOUD_PATH == (int)CLOUD_PATH && (int)WIN_CLOUD_IDENTITY == (int)CLOUD_IDENTITY,
               "Cloud path and identity capacities");
_Static_assert(WIN_CLOUD_PROVIDER == sizeof(((CloudRootInfo *)0)->name) / sizeof(wchar_t), "Provider name capacity");

static long long ticks(FILETIME time) {
    return (long long)(((uint64_t)time.dwHighDateTime << 32) | time.dwLowDateTime);
}

static bool winCloudFile(HANDLE handle, WinCloudFile *file) {
    BY_HANDLE_FILE_INFORMATION info;
    if (!GetFileInformationByHandle(handle, &info))
        return false;
    file->id = ((uint64_t)info.nFileIndexHigh << 32) | info.nFileIndexLow;
    file->size = ((uint64_t)info.nFileSizeHigh << 32) | info.nFileSizeLow;
    file->modified = ticks(info.ftLastWriteTime);
    file->links = info.nNumberOfLinks;
    file->directory = (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
    file->reparse = (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
    return true;
}

static bool winCloudTag(HANDLE handle, WinCloudTag *tag) {
    FILE_ATTRIBUTE_TAG_INFO info;
    if (!GetFileInformationByHandleEx(handle, FileAttributeTagInfo, &info, sizeof(info)))
        return false;
    tag->attributes = info.FileAttributes;
    tag->tag = info.ReparseTag;
    tag->directory = (info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
    tag->reparse = (info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
    tag->offline = (info.FileAttributes & FILE_ATTRIBUTE_OFFLINE) != 0;
    return true;
}

int cloudRoot(const wchar_t *root, const char *identity, int length, const wchar_t *provider) {
    HANDLE dir = openChecked(root, DIRECTORY_ONLY);
    if (!dir)
        return CF_INVALID;
    CloudRootInfo *info = calloc(1, sizeof(*info));
    if (!info) {
        CloseHandle(dir);
        return CF_NO_MEMORY;
    }
    uint32_t returned = 0;
    int status = api.rootInfo(dir, 1, info, sizeof(*info), &returned);
    if (status >= 0) {
        const uint32_t prefix = offsetof(CloudRootInfo, identity);
        status = returned >= prefix && winCloudRootMatches(dir, (uint64_t)info->id, info->name, info->identity,
                                                          info->length, returned - prefix, identity, length, provider)
                     ? 0 : CF_INVALID;
    } else if (provider && (status == HRESULT_FROM_WIN32(376) || status == HRESULT_FROM_WIN32(390))) {
        /* ERROR_NOT_A_CLOUD_FILE or ERROR_CLOUD_FILE_NOT_UNDER_SYNC_ROOT */
        status = 1;
    }
    free(info);
    CloseHandle(dir);
    return status;
}

static int winCloudCreate(const wchar_t *parent, const wchar_t *name, void *data) {
    CloudPlaceholder *item = data;
    item->path = name;
    uint32_t processed = 0;
    int status = api.create(parent, item, 1, 0, &processed);
    if (status < 0)
        return status;
    return processed == 1 ? item->result : CF_INVALID;
}

int cloudCreate(const wchar_t *root, CloudPlaceholder *item) {
    return winCloudPlaceholder(root, item->path, item, CF_INVALID);
}

static int winCloudDirty(const wchar_t *path, int *directory, long long *modified) {
    WIN32_FIND_DATAW data;
    HANDLE found = FindFirstFileW(path, &data);
    if (found == INVALID_HANDLE_VALUE)
        return 1;
    FindClose(found);
    *modified = ticks(data.ftLastWriteTime);
    *directory = (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
    uint32_t state = api.state(data.dwFileAttributes, data.dwReserved0);
    return state == UINT32_MAX || !(state & CF_IN_SYNC);
}

int cloudDirty(const wchar_t *root, const char *path, int *directory, long long *modifiedTicks) {
    return winCloudChanged(root, path, directory, modifiedTicks);
}

static bool winCloudBasic(HANDLE file, WinCloudInspection *inspection, char *identity) {
    CloudBasicInfo basic;
    uint32_t returned = 0;
    const uint32_t prefix = offsetof(CloudBasicInfo, identity);
    if (api.placeholderInfo(file, 0, &basic, sizeof(basic), &returned) < 0 || returned < prefix)
        return false;
    return winCloudIdentity(inspection, (uint64_t)basic.fileId, basic.length, returned - prefix,
                            basic.identity, identity, basic.inSync != 0);
}

int cloudInspect(const wchar_t *path, BtrcCloudNote *note, char *identity) {
    WinCloudInspection inspection;
    if (!winCloudInspect(path, &inspection, identity))
        return 0;
    note->modifiedTicks = inspection.file.modified;
    note->directory = inspection.file.directory;
    note->size = (long long)inspection.file.size;
    note->fileId = (long long)inspection.file.id;
    note->dirty = inspection.dirty;
    note->identityLength = inspection.identityLength;
    return 1;
}

/* A reader owns exactly one HANDLE. The public opaque type is never dereferenced. */
BtrcCloudSource cloudOpen(const wchar_t *path, long long fileId, long long size, long long modifiedTicks) {
    return winCloudSnapshot(path, fileId, size, modifiedTicks);
}

int btrcCloudRead(BtrcCloudSource source, char *data, int amount) {
    DWORD count = 0;
    if (amount <= 0 || !ReadFile(source, data, (DWORD)amount, &count, NULL))
        return -1;
    return (int)count;
}

void btrcCloudCloseReader(BtrcCloudSource source) {
    if (!source)
        return;
    CloseHandle(source);
}
