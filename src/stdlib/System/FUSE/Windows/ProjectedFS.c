/* btrc-native-justification: abi - ProjectedFS is loaded at run time from ProjectedFSLib.dll and calls back on its own thread pool with the instance context inside PRJ_CALLBACK_DATA and record-pointer payloads, which no binding projection delivers; its policy is ProjectedFSPolicy.btrc. */
#include "../Native/Host.h"
#include "ProjectedFS.h"
#include <aclapi.h>
#include <objbase.h>
#include <stdbool.h>
#include <stdio.h>
#include <wchar.h>
typedef PRJ_NAMESPACE_VIRTUALIZATION_CONTEXT Context;
typedef PRJ_DIR_ENTRY_BUFFER_HANDLE DirectoryBuffer;
static struct {
    HRESULT(WINAPI *mark)(PCWSTR, PCWSTR, const PRJ_PLACEHOLDER_VERSION_INFO *, const GUID *);
    HRESULT(WINAPI *start)(PCWSTR, const PRJ_CALLBACKS *, const void *, const PRJ_STARTVIRTUALIZING_OPTIONS *,
                           Context *);
    void(WINAPI *stop)(Context);
    HRESULT(WINAPI *info)(Context, PRJ_VIRTUALIZATION_INSTANCE_INFO *);
    HRESULT(WINAPI *fill)(PCWSTR, PRJ_FILE_BASIC_INFO *, DirectoryBuffer);
    BOOLEAN(WINAPI *match)(PCWSTR, PCWSTR);
    int(WINAPI *compare)(PCWSTR, PCWSTR);
    HRESULT(WINAPI *placeholder)(Context, PCWSTR, const PRJ_PLACEHOLDER_INFO *, UINT32);
    HRESULT(WINAPI *write)(Context, const GUID *, void *, UINT64, UINT32);
    void *(WINAPI *alloc)(Context, size_t);
    void(WINAPI *release)(void *);
    HRESULT(WINAPI *remove)(Context, PCWSTR, PRJ_UPDATE_TYPES, PRJ_UPDATE_FAILURE_CAUSES *);
    HRESULT(WINAPI *state)(PCWSTR, PRJ_FILE_STATE *);
} api;
static INIT_ONCE loadOnce = INIT_ONCE_STATIC_INIT;
static BOOL CALLBACK loadAPI(PINIT_ONCE once, PVOID param, PVOID *context) {
    (void)once;
    (void)param;
    (void)context;
    HMODULE lib = LoadLibraryExW(L"ProjectedFSLib.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!lib)
        return FALSE;
#define LOAD(field, symbol)                                                                                            \
    do {                                                                                                               \
        FARPROC entry = GetProcAddress(lib, symbol);                                                                   \
        if (!entry) {                                                                                                  \
            FreeLibrary(lib);                                                                                          \
            return FALSE;                                                                                              \
        }                                                                                                              \
        memcpy(&api.field, &entry, sizeof(entry));                                                                     \
    } while (0)
    LOAD(mark, "PrjMarkDirectoryAsPlaceholder");
    LOAD(start, "PrjStartVirtualizing");
    LOAD(stop, "PrjStopVirtualizing");
    LOAD(info, "PrjGetVirtualizationInstanceInfo");
    LOAD(fill, "PrjFillDirEntryBuffer");
    LOAD(match, "PrjFileNameMatch");
    LOAD(compare, "PrjFileNameCompare");
    LOAD(placeholder, "PrjWritePlaceholderInfo");
    LOAD(write, "PrjWriteFileData");
    LOAD(alloc, "PrjAllocateAlignedBuffer");
    LOAD(release, "PrjFreeAlignedBuffer");
    LOAD(remove, "PrjDeleteFile");
#undef LOAD
    FARPROC stateEntry = GetProcAddress(lib, "PrjGetOnDiskFileState");
    if (stateEntry)
        memcpy(&api.state, &stateEntry, sizeof(stateEntry));
    return TRUE;
}
int btrcFSSupported(void) { return InitOnceExecuteOnce(&loadOnce, loadAPI, NULL, NULL) != 0; }

typedef struct BtrcFSHostState BtrcFSHostState;
enum {
    PROJ_ENOENT = ENOENT,
    PROJ_ENOTDIR = ENOTDIR,
    PROJ_EACCES = EACCES,
    PROJ_EPERM = EPERM,
    PROJ_ENOMEM = ENOMEM,
    PROJ_EINVAL = EINVAL,
    PROJ_ENOTSUP = ENOTSUP,
    PROJ_EOVERFLOW = EOVERFLOW,
    PROJ_ENOTCONN = ENOTCONN,
    PROJ_EEXIST = EEXIST,
    PROJ_EBUSY = EBUSY,
    PROJ_ENOSPC = ENOSPC,
    PROJ_EIO = EIO,
    PROJ_ENOTEMPTY = ENOTEMPTY,
    PROJ_FILE_ATTRIBUTE_DIRECTORY = FILE_ATTRIBUTE_DIRECTORY,
};

static int proj_compare(PCWSTR first, PCWSTR second) { return api.compare(first, second); }
static bool proj_match(PCWSTR name, PCWSTR pattern) { return api.match(name, pattern) != 0; }
static void *proj_alloc(const PRJ_CALLBACK_DATA *d, uint32_t size) {
    return api.alloc(d->NamespaceVirtualizationContext, size);
}
static int32_t proj_write(const PRJ_CALLBACK_DATA *d, void *buffer, uint64_t offset, uint32_t size) {
    return api.write(d->NamespaceVirtualizationContext, &d->DataStreamId, buffer, offset, size);
}
static void proj_release(void *buffer) { api.release(buffer); }
static int32_t proj_remove(void *context, PCWSTR path) {
    PRJ_UPDATE_FAILURE_CAUSES cause;
    return api.remove(context, path, PRJ_UPDATE_ALLOW_READ_ONLY, &cause);
}
static int32_t proj_fill(void *buffer, PCWSTR name, PRJ_FILE_BASIC_INFO *info) {
    return api.fill(name, info, buffer);
}
static int32_t proj_placeholder(const PRJ_CALLBACK_DATA *d, const PRJ_PLACEHOLDER_INFO *info) {
    return api.placeholder(d->NamespaceVirtualizationContext, d->FilePathName, info, sizeof(*info));
}
static int proj_state(PCWSTR root) {
    PRJ_FILE_STATE state = 0;
    return api.state && SUCCEEDED(api.state(root, &state)) ? (int)state : 0;
}
static HANDLE proj_find(PCWSTR pattern, WIN32_FIND_DATAW *data) {
    HANDLE search = FindFirstFileW(pattern, data);
    return search == INVALID_HANDLE_VALUE ? NULL : search;
}
static HANDLE proj_open_id(PCWSTR path, bool create) {
    HANDLE file = CreateFileW(path, create ? GENERIC_READ | GENERIC_WRITE | DELETE : GENERIC_READ,
                              create ? FILE_SHARE_READ : FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              NULL, create ? CREATE_NEW : OPEN_EXISTING,
                              FILE_FLAG_BACKUP_SEMANTICS | (create ? 0 : FILE_FLAG_OPEN_REPARSE_POINT), NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}
static void proj_log_id(bool create, unsigned long error, bool marked) {
    if (create)
        fprintf(stderr, "ProjectedFS startRoot: create id stream failed err=%lu\n", error);
    else
        fprintf(stderr, "ProjectedFS startRoot: open existing id stream failed err=%lu marked=%d\n", error, marked);
}
static int32_t proj_mark(PCWSTR root, const GUID *id) { return api.mark(root, NULL, NULL, id); }
static void proj_stop(void *context) { api.stop(context); }
static int32_t proj_instance(void *context, PRJ_VIRTUALIZATION_INSTANCE_INFO *instance) {
    return api.info(context, instance);
}
static bool proj_read_id(HANDLE file, GUID *id) {
    DWORD size;
    return ReadFile(file, id, sizeof(*id), &size, NULL) && size == sizeof(*id);
}
static bool proj_write_id(HANDLE file, const GUID *id) {
    DWORD size;
    return WriteFile(file, id, sizeof(*id), &size, NULL) && size == sizeof(*id) && FlushFileBuffers(file);
}
static void proj_discard_id(HANDLE file) {
    FILE_DISPOSITION_INFO disposition = {TRUE};
    SetFileInformationByHandle(file, FileDispositionInfo, &disposition, sizeof(disposition));
}

struct ProjRoot;
static int proj_directory(struct ProjRoot *root);
static int32_t proj_start(BtrcFSHost host, PCWSTR root, void **context);

#include "ProjectedFSPolicy.generated.h"

_Static_assert(sizeof(WCHAR) == sizeof(uint16_t), "ProjectedFS UTF-16 paths");
_Static_assert(LONG_MAX == INT32_MAX, "ProjectedFS host offsets use Windows long");

/* ProjectedFS requires CALLBACK even for providers compiled as ordinary C. */
static HRESULT CALLBACK placeholder(const PRJ_CALLBACK_DATA *d) { return projection_placeholder(d); }
static HRESULT CALLBACK hydrate(const PRJ_CALLBACK_DATA *d, UINT64 off, UINT32 len) {
    return projection_hydrate(d, off, len);
}
static HRESULT CALLBACK begin(const PRJ_CALLBACK_DATA *d, const GUID *id) { return projection_scan(d, id, true); }
static HRESULT CALLBACK end(const PRJ_CALLBACK_DATA *d, const GUID *id) { return projection_scan(d, id, false); }
static HRESULT CALLBACK enumerate(const PRJ_CALLBACK_DATA *d, const GUID *id, PCWSTR pattern, DirectoryBuffer buffer) {
    return projection_enumerate(d, id, pattern, buffer);
}
static HRESULT CALLBACK protect(const PRJ_CALLBACK_DATA *d, BOOLEAN dir, PRJ_NOTIFICATION op, PCWSTR dest,
                                PRJ_NOTIFICATION_PARAMETERS *params) {
    (void)d;
    (void)dir;
    (void)op;
    (void)dest;
    (void)params;
    return E_ACCESSDENIED;
}

static int proj_directory(ProjRoot *state) {
    PCWSTR root = state->path;
    HANDLE dir = CreateFileW(root, FILE_READ_ATTRIBUTES | READ_CONTROL, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                             OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (dir == INVALID_HANDLE_VALUE)
        return nativeError(HRESULT_FROM_WIN32(GetLastError()));
    FILE_ATTRIBUTE_TAG_INFO info;
    if (!GetFileInformationByHandleEx(dir, FileAttributeTagInfo, &info, sizeof(info))) {
        CloseHandle(dir);
        return EIO;
    }
    state->directory = dir;
    state->isDirectory = (info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
    state->reparse = (info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
    state->projected = info.ReparseTag == IO_REPARSE_TAG_PROJFS;
    return 0;
}

static int32_t proj_start(BtrcFSHost host, PCWSTR root, void **context) {
    PRJ_CALLBACKS callbacks = {.StartDirectoryEnumerationCallback = begin,
                               .EndDirectoryEnumerationCallback = end,
                               .GetDirectoryEnumerationCallback = enumerate,
                               .GetPlaceholderInfoCallback = placeholder,
                               .GetFileDataCallback = hydrate,
                               .NotificationCallback = protect};
    PRJ_NOTIFICATION_MAPPING map = {PRJ_NOTIFY_PRE_DELETE | PRJ_NOTIFY_PRE_RENAME | PRJ_NOTIFY_PRE_SET_HARDLINK |
                                        PRJ_NOTIFY_FILE_PRE_CONVERT_TO_FULL,
                                    L""};
    PRJ_STARTVIRTUALIZING_OPTIONS options = {.NotificationMappings = &map, .NotificationMappingsCount = 1};
    Context running = NULL;
    HRESULT result = api.start(root, &callbacks, host, &options, &running);
    *context = running;
    return result;
}
