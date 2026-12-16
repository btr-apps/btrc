#include <stdio.h>
#define COBJMACROS
#include <windows.h>
#include <shobjidl.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include "../Trash.h"

#ifndef LOAD_LIBRARY_SEARCH_SYSTEM32
#define LOAD_LIBRARY_SEARCH_SYSTEM32 0x00000800u
#endif

static const GUID btrcClsidFileOperation = {
    0x3ad05575u, 0x8857u, 0x4850u, { 0x92u, 0x77u, 0x11u, 0xb8u, 0x5bu, 0xdbu, 0x8eu, 0x09u }
};
static const GUID btrcIidIFileOperation = {
    0x947aab5fu, 0x0a5cu, 0x4c13u, { 0xb4u, 0xd6u, 0x4bu, 0xf7u, 0x83u, 0x6fu, 0xc9u, 0xf8u }
};
static const GUID btrcIidIShellItem = {
    0x43826d1eu, 0xe718u, 0x42eeu, { 0xbcu, 0x55u, 0xa1u, 0xe2u, 0x61u, 0xc3u, 0x7bu, 0xfeu }
};
static const GUID btrcIidIFileOperationProgressSink = {
    0x04b0f1a7u, 0x9490u, 0x44bcu, { 0x96u, 0xe1u, 0x42u, 0x96u, 0xa3u, 0x12u, 0x52u, 0xe2u }
};
static const GUID btrcIidIUnknown = {
    0x00000000u, 0x0000u, 0x0000u, { 0xc0u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u, 0x46u }
};

typedef HRESULT (WINAPI *BtrcCoInitializeExFn)(LPVOID, DWORD);
typedef HRESULT (WINAPI *BtrcCoCreateInstanceFn)(REFCLSID, LPUNKNOWN, DWORD, REFIID, LPVOID *);
typedef void (WINAPI *BtrcCoUninitializeFn)(void);
typedef void (WINAPI *BtrcCoTaskMemFreeFn)(LPVOID);
typedef HRESULT (WINAPI *BtrcSHCreateItemFromParsingNameFn)(PCWSTR, IBindCtx *, REFIID, void **);

typedef struct {
    IFileOperationProgressSink api;
    LONG references;
    HRESULT status;
    BtrcTrashResult result;
    BtrcCoTaskMemFreeFn coTaskMemFree;
} TrashSink;

static int btrcGuidEqual(REFIID a, const GUID *b) {
    return a != NULL && memcmp(a, b, sizeof(GUID)) == 0;
}

static HRESULT STDMETHODCALLTYPE query(IFileOperationProgressSink *s, REFIID id, void **out) {
    if (!out) return E_POINTER;
    *out = NULL;
    if (!btrcGuidEqual(id, &btrcIidIUnknown) && !btrcGuidEqual(id, &btrcIidIFileOperationProgressSink)) {
        return E_NOINTERFACE;
    }
    *out = s;
    IFileOperationProgressSink_AddRef(s);
    return S_OK;
}

static ULONG STDMETHODCALLTYPE addRef(IFileOperationProgressSink *s) {
    return (ULONG)InterlockedIncrement(&((TrashSink *)s)->references);
}

static ULONG STDMETHODCALLTYPE release(IFileOperationProgressSink *s) {
    return (ULONG)InterlockedDecrement(&((TrashSink *)s)->references);
}

static HRESULT STDMETHODCALLTYPE idle(IFileOperationProgressSink *s) { (void)s; return S_OK; }
static HRESULT STDMETHODCALLTYPE finish(IFileOperationProgressSink *s, HRESULT hr) { (void)s; return hr; }
static HRESULT STDMETHODCALLTYPE beforeName(IFileOperationProgressSink *s, DWORD flags, IShellItem *item, LPCWSTR name) {
    (void)s; (void)flags; (void)item; (void)name; return S_OK;
}
static HRESULT STDMETHODCALLTYPE afterName(IFileOperationProgressSink *s, DWORD flags, IShellItem *item, LPCWSTR name, HRESULT hr, IShellItem *newItem) {
    (void)newItem; (void)beforeName(s, flags, item, name); return hr;
}
static HRESULT STDMETHODCALLTYPE beforeTransfer(IFileOperationProgressSink *s, DWORD flags, IShellItem *item, IShellItem *to, LPCWSTR name) {
    (void)to; return beforeName(s, flags, item, name);
}
static HRESULT STDMETHODCALLTYPE afterTransfer(IFileOperationProgressSink *s, DWORD flags, IShellItem *item, IShellItem *to, LPCWSTR name, HRESULT hr, IShellItem *newItem) {
    (void)to; return afterName(s, flags, item, name, hr, newItem);
}
static HRESULT STDMETHODCALLTYPE afterNew(IFileOperationProgressSink *s, DWORD flags, IShellItem *to, LPCWSTR name, LPCWSTR templateName, DWORD attrs, HRESULT hr, IShellItem *item) {
    (void)templateName; (void)attrs; return afterName(s, flags, to, name, hr, item);
}
static HRESULT STDMETHODCALLTYPE progress(IFileOperationProgressSink *s, UINT total, UINT done) {
    (void)s; (void)total; (void)done; return S_OK;
}
static HRESULT STDMETHODCALLTYPE beforeDelete(IFileOperationProgressSink *s, DWORD flags, IShellItem *item) {
    (void)s; (void)item;
    return (flags & TSF_DELETE_RECYCLE_IF_POSSIBLE) ? S_OK : E_ABORT;
}

static inline char *shellDestination(const unsigned short *path);

static HRESULT STDMETHODCALLTYPE afterDelete(IFileOperationProgressSink *s, DWORD flags, IShellItem *item, HRESULT hr, IShellItem *newItem) {
    (void)flags; (void)item;
    TrashSink *sink = (TrashSink *)s;
    sink->status = hr;
    if (SUCCEEDED(hr) && newItem) {
        PWSTR path = NULL;
        if (SUCCEEDED(IShellItem_GetDisplayName(newItem, SIGDN_FILESYSPATH, &path))) {
            sink->result->destination = shellDestination(path);
            if (sink->coTaskMemFree) sink->coTaskMemFree(path);
        }
    }
    return hr;
}

static IFileOperationProgressSinkVtbl sinkMethods = {
    query, addRef, release, idle, finish, beforeName, afterName, beforeTransfer, afterTransfer,
    beforeTransfer, afterTransfer, beforeDelete, afterDelete, beforeName, afterNew, progress, idle, idle, idle
};

typedef struct {
    HMODULE ole32, shell32;
    BtrcCoInitializeExFn initialize;
    BtrcCoCreateInstanceFn create;
    BtrcCoUninitializeFn uninitialize;
    BtrcSHCreateItemFromParsingNameFn parse;
    bool initialized;
    IFileOperation *operation;
    IShellItem *item;
    TrashSink sink;
} ShellHost;

static int shellBind(void *raw) {
    ShellHost *host = raw;
    host->ole32 = LoadLibraryExW(L"ole32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    host->shell32 = LoadLibraryExW(L"shell32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!host->ole32 || !host->shell32) return 1;
    FARPROC init = GetProcAddress(host->ole32, "CoInitializeEx");
    FARPROC create = GetProcAddress(host->ole32, "CoCreateInstance");
    FARPROC uninit = GetProcAddress(host->ole32, "CoUninitialize");
    FARPROC releaseMemory = GetProcAddress(host->ole32, "CoTaskMemFree");
    FARPROC parse = GetProcAddress(host->shell32, "SHCreateItemFromParsingName");
    if (!init || !create || !uninit || !releaseMemory || !parse) return 2;
    memcpy(&host->initialize, &init, sizeof(host->initialize));
    memcpy(&host->create, &create, sizeof(host->create));
    memcpy(&host->uninitialize, &uninit, sizeof(host->uninitialize));
    memcpy(&host->sink.coTaskMemFree, &releaseMemory, sizeof(host->sink.coTaskMemFree));
    memcpy(&host->parse, &parse, sizeof(host->parse));
    return 0;
}

static int shellInitialize(void *raw) {
    ShellHost *host = raw;
    HRESULT hr = host->initialize(NULL, COINIT_APARTMENTTHREADED);
    host->initialized = SUCCEEDED(hr);
    return (int)hr;
}

static int shellCreate(void *raw) {
    ShellHost *host = raw;
    return (int)host->create(&btrcClsidFileOperation, NULL, CLSCTX_INPROC_SERVER,
        &btrcIidIFileOperation, (void **)&host->operation);
}

static int shellItem(void *raw, const unsigned short *path) {
    ShellHost *host = raw;
    return (int)host->parse(path, NULL, &btrcIidIShellItem, (void **)&host->item);
}

static int shellOptions(void *raw) {
    ShellHost *host = raw;
    return (int)IFileOperation_SetOperationFlags(host->operation, FOFX_RECYCLEONDELETE | FOFX_ADDUNDORECORD |
        FOFX_EARLYFAILURE | FOF_NOERRORUI | FOF_SILENT | FOF_NOCONFIRMATION);
}

static int shellSchedule(void *raw) {
    ShellHost *host = raw;
    return (int)IFileOperation_DeleteItem(host->operation, host->item, &host->sink.api);
}

static int shellPerform(void *raw) {
    return (int)IFileOperation_PerformOperations(((ShellHost *)raw)->operation);
}

static int shellCompletion(void *raw, bool *stopped, int *status) {
    ShellHost *host = raw;
    BOOL aborted = FALSE;
    HRESULT hr = IFileOperation_GetAnyOperationsAborted(host->operation, &aborted);
    *stopped = aborted != FALSE;
    *status = (int)host->sink.status;
    return (int)hr;
}

static int shellWide(const char *text, unsigned short *output, int capacity) {
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, output, capacity);
}

static int shellUtf8(const unsigned short *text, char *output, int capacity) {
    return WideCharToMultiByte(CP_UTF8, 0, text, -1, output, capacity, NULL, NULL);
}

static unsigned int shellFull(const unsigned short *name, unsigned short *output, unsigned int capacity) {
    return GetFullPathNameW(name, capacity, output, NULL);
}

static int shellMessage(char *text, size_t capacity, unsigned int code) {
    return snprintf(text, capacity, "IFileOperation failed (HRESULT 0x%08x)", code);
}

static bool shellDispatch(const unsigned short *path, void *result);
#include "ShellTrashPolicy.generated.h"

struct RecycleOperation {
    const wchar_t *path;
    BtrcTrashResult result;
};

/* Shell operations run on an STA even when the caller uses a multithreaded COM apartment. */
static DWORD WINAPI recycle(void *context) {
    struct RecycleOperation *request = context;
    ShellHost host = {0};
    host.sink = (TrashSink){{&sinkMethods}, 1, E_ABORT, request->result, NULL};
    request->result->fallback = shellRecycle(&host, request->path, &request->result->message, (int)E_ABORT);
    if (host.item) IShellItem_Release(host.item);
    if (host.operation) IFileOperation_Release(host.operation);
    if (host.initialized) host.uninitialize();
    if (host.shell32) FreeLibrary(host.shell32);
    if (host.ole32) FreeLibrary(host.ole32);
    return 0;
}

static bool shellDispatch(const unsigned short *path, void *result) {
    struct RecycleOperation request = {path, result};
    HANDLE worker = CreateThread(NULL, 0, recycle, &request, 0, NULL);
    if (!worker) return false;
    WaitForSingleObject(worker, INFINITE);
    CloseHandle(worker);
    return true;
}

BtrcTrashResult btrcMoveToTrash(const char *path) {
    BtrcTrashResult result = calloc(1, sizeof(*result));
    if (result) {
        const char *failure = shellMove(path, result);
        if (failure) result->fallback = failure;
    }
    return result;
}
