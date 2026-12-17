/* windows_os.c -- the separately compiled Windows runtime object.
 *
 * docs/design/windows-os-services.md ("Process and shell", "Requests to
 * Claude") specifies this seam; CL-P2-02 owns it. Every SDK include, record and
 * macro stays inside this translation unit: emitted user C sees only the
 * SDK-free sections of windows_os.h, which this file includes so both sides
 * compile the same declarations. The runtime manifest's [[external_objects]]
 * row selects this object whole for any program that retains one of those
 * sections, so nothing here may reference another runtime object.
 *
 * A launch resolves and validates its executable, builds an explicit quoted
 * command line and a sorted Unicode environment block, starts the child
 * suspended with STARTUPINFOEXW whose PROC_THREAD_ATTRIBUTE_HANDLE_LIST names
 * only the three stdio handles, assigns it to a new kill-on-close job before
 * it runs, and then drains stdout and stderr and feeds stdin over overlapped
 * named pipes from one thread under one monotonic deadline. WindowsPolicy.btrc
 * supplies portable command quoting even on hosts that cannot launch.
 * WindowsLaunchPolicy.btrc owns execution, restart and capture state. */
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#include "windows_os.h"
#include "windows_bootstrap.h"
#include "windows_daemon_transfer.h"
#include "windows_daemon_protocol.h"
#include "windows_utf.h"
static inline int wos_ordinal(const unsigned short *left, size_t left_length,
        const unsigned short *right, size_t right_length, int ignore_case);
#define windows_utf8_next btrc_windows_utf8_next
#include "WindowsPolicy.generated.h"
#undef windows_utf8_next

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <winternl.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include "windows_security.h"
#include "windows_filesystem.h"
#endif

/* Unicode comparisons must use the Windows ordinal tables. Launch itself
 * is unsupported on other hosts, so there is no substitute collation. */
static inline int wos_ordinal(const unsigned short *left, size_t left_length,
        const unsigned short *right, size_t right_length, int ignore_case) {
#if defined(_WIN32)
    if (left_length > (size_t)INT_MAX || right_length > (size_t)INT_MAX) return 2;
    int order = CompareStringOrdinal(left, (int)left_length, right, (int)right_length, ignore_case);
    return order == 0 ? 2 : order - CSTR_EQUAL;
#else
    (void)left; (void)left_length; (void)right; (void)right_length; (void)ignore_case;
    return 2;
#endif
}

#include "WindowsLaunchAbi.generated.h"

#if defined(_WIN32)

#define WOS_VERIFY_CODE(name) _Static_assert(BTRC_WOS_##name == name, "Windows error ABI: " #name)
WOS_VERIFY_CODE(ERROR_FILE_NOT_FOUND);
WOS_VERIFY_CODE(ERROR_PATH_NOT_FOUND);
WOS_VERIFY_CODE(ERROR_ACCESS_DENIED);
WOS_VERIFY_CODE(ERROR_INVALID_HANDLE);
WOS_VERIFY_CODE(ERROR_NOT_ENOUGH_MEMORY);
WOS_VERIFY_CODE(ERROR_INVALID_DATA);
WOS_VERIFY_CODE(ERROR_WRITE_FAULT);
WOS_VERIFY_CODE(ERROR_NOT_SUPPORTED);
WOS_VERIFY_CODE(ERROR_INVALID_FUNCTION);
WOS_VERIFY_CODE(ERROR_INVALID_PARAMETER);
WOS_VERIFY_CODE(ERROR_BROKEN_PIPE);
WOS_VERIFY_CODE(ERROR_OPEN_FAILED);
WOS_VERIFY_CODE(ERROR_BUFFER_OVERFLOW);
WOS_VERIFY_CODE(ERROR_INSUFFICIENT_BUFFER);
WOS_VERIFY_CODE(ERROR_INVALID_NAME);
WOS_VERIFY_CODE(ERROR_BAD_EXE_FORMAT);
WOS_VERIFY_CODE(ERROR_EXE_MACHINE_TYPE_MISMATCH);
WOS_VERIFY_CODE(WAIT_TIMEOUT);
WOS_VERIFY_CODE(ERROR_DIRECTORY);
WOS_VERIFY_CODE(ERROR_DELETE_PENDING);
WOS_VERIFY_CODE(ERROR_FILE_INVALID);
WOS_VERIFY_CODE(ERROR_TIMEOUT);
WOS_VERIFY_CODE(ERROR_CANT_ACCESS_FILE);
WOS_VERIFY_CODE(ERROR_INVALID_STATE);
WOS_VERIFY_CODE(ERROR_PIPE_BUSY);
WOS_VERIFY_CODE(ERROR_PIPE_CONNECTED);
#undef WOS_VERIFY_CODE

/* The application-execution alias reparse tag (winnt.h). */
#define BTRC_WOS_REPARSE_APPEXECLINK 0x8000001Bu

/* Every handle the runtime makes inheritable is created under this lock and
 * closed before it is released, so two launches never inherit each other's
 * stdio. Spawners outside the runtime do not take it (design, "Process"). */
static SRWLOCK btrc_wos_spawn_lock = SRWLOCK_INIT;
static volatile LONG btrc_wos_pipe_serial = 0;

static int btrc_wos_win32(__btrc_windows_launch_error_t *error, uint32_t stage) {
    return btrc_wos_fail(error, stage, BTRC_WOS_DOMAIN_WIN32, (uint32_t)GetLastError());
}

static void btrc_wos_close(HANDLE *handle) {
    if (*handle != NULL && *handle != INVALID_HANDLE_VALUE) CloseHandle(*handle);
    *handle = NULL;
}

/* Only these signatures need SDK types or a later provider. */
static inline int storageMatchImage(void *verified, void *observed, __btrc_windows_launch_error_t *error);
static inline int storageRoot(char *path, size_t size);
static HANDLE launchEvent(OVERLAPPED *operation);
static void launchCancel(HANDLE server, OVERLAPPED *operation);
static bool launchIssue(HANDLE server, OVERLAPPED *operation, bool reading, unsigned char *bytes, DWORD size);
static int launchTransferred(HANDLE server, OVERLAPPED *operation);

#define launchLock() AcquireSRWLockExclusive(&btrc_wos_spawn_lock)
#define launchUnlock() ReleaseSRWLockExclusive(&btrc_wos_spawn_lock)
#define launchCloseHandle btrc_wos_close
#define launchQuote __btrc_windows_quote_argv_utf8
#define launchDup _dup
#define launchDupTo _dup2
#define launchCloseFd _close
#define launchClear btrc_wos_clear
#include "WindowsLaunchPolicy.generated.h"
#undef launchClear
_Static_assert(WAIT_OBJECT_0 == 0 && WL_HANDLE_EOF == ERROR_HANDLE_EOF &&
    WL_NO_DATA == ERROR_NO_DATA && WL_IO_INCOMPLETE == ERROR_IO_INCOMPLETE &&
    WL_IO_QUEUED == ERROR_IO_PENDING, "Windows launch completion codes");
_Static_assert(WL_ATTR_DIRECTORY == FILE_ATTRIBUTE_DIRECTORY &&
    WL_ATTR_LINK == FILE_ATTRIBUTE_REPARSE_POINT, "Windows file attributes");
#undef launchLock
#undef launchUnlock
#undef launchCloseHandle
#undef launchQuote
#undef launchDup
#undef launchDupTo
#undef launchCloseFd

/* OVERLAPPED records keep fixed addresses through cancellation and completion. */
struct __btrc_windows_launch_owner_t {
    WosLaunch launch;
    OVERLAPPED operations[WL_STREAMS];
};

/* ---- Bounded daemon bootstrap transport -------------------------------- */

/* The native endpoint gives OVERLAPPED a stable address. The policy owns
 * its handles and keeps it alive through cancellation and completion. */
static void bootstrapWipe(void *bytes, size_t length) { SecureZeroMemory(bytes, length); }
struct WosBootstrap;
static struct WosBootstrap *bootstrapFlow(btrc_wos_bootstrap_pipe *pipe);
static bool bootstrapEvent(btrc_wos_bootstrap_pipe *pipe);
#define bootstrapClear btrc_wos_clear
#define bootstrapValidate btrc_wos_validate_options
#define bootstrapDirectory launchDirectory
#define bootstrapDropText launchFreeText
#define bootstrapDropWide launchFreeWide
#define bootstrapInvocation btrc_wos_bootstrap_invocation
#include "WindowsBootstrapPolicy.generated.h"
#undef bootstrapInvocation
#undef bootstrapDropWide
#undef bootstrapDropText
#undef bootstrapDirectory
#undef bootstrapValidate
#undef bootstrapClear

struct btrc_wos_bootstrap_pipe {
    OVERLAPPED operation;
    WosBootstrap flow;
};

static size_t bootstrapEndpointBytes(void) { return sizeof(btrc_wos_bootstrap_pipe); }

static WosBootstrap *bootstrapFlow(btrc_wos_bootstrap_pipe *pipe) {
    return pipe == NULL ? NULL : &pipe->flow;
}

static int bootstrapPost(void *endpoint, bool reading, unsigned char *bytes, unsigned int length,
        unsigned int *transferred) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    if (!ResetEvent(pipe->operation.hEvent)) return -1;
    DWORD count = 0;
    BOOL done = reading ? ReadFile(pipe->flow.handle, bytes, length, &count, &pipe->operation)
                        : WriteFile(pipe->flow.handle, bytes, length, &count, &pipe->operation);
    if (!done) return GetLastError() == ERROR_IO_PENDING ? 0 : -1;
    *transferred = (unsigned int)count;
    return 1;
}

static int bootstrapPoll(void *endpoint, unsigned int *transferred) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    DWORD count = 0;
    if (!GetOverlappedResult(pipe->flow.handle, &pipe->operation, &count, FALSE)) {
        DWORD failure = GetLastError();
        if (failure == ERROR_IO_INCOMPLETE) return 0;
        return failure == ERROR_INVALID_HANDLE ? -2 : -1;
    }
    *transferred = (unsigned int)count;
    return 1;
}

static int bootstrapWait(void *endpoint, unsigned int timeout) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    return launchPoll(pipe->operation.hEvent, timeout);
}

static bool bootstrapCancel(void *endpoint) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    return CancelIoEx(pipe->flow.handle, &pipe->operation) || GetLastError() == ERROR_NOT_FOUND;
}

static HANDLE *bootstrapEventSlot(void *endpoint) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    return &pipe->operation.hEvent;
}

_Static_assert(BOOT_SERVER == PIPE_SERVER_END && BOOT_MESSAGE == PIPE_TYPE_MESSAGE &&
    BOOT_READ == FILE_READ_DATA && BOOT_WRITE == FILE_WRITE_DATA &&
    BOOT_SYNC == (FILE_SYNCHRONOUS_IO_ALERT | FILE_SYNCHRONOUS_IO_NONALERT) &&
    BOOT_BAD_MODE == ERROR_INVALID_PARAMETER && BOOT_NO_QUERY == ERROR_PROC_NOT_FOUND,
    "Windows bootstrap pipe ABI");

static bool bootstrapPipeFlags(HANDLE handle, uint32_t *flags) {
    DWORD value = 0;
    if (GetFileType(handle) != FILE_TYPE_PIPE || !GetNamedPipeInfo(handle, &value, NULL, NULL, NULL)) return false;
    *flags = value;
    return true;
}

/* Keep the NT calling conventions and record layouts at the ABI boundary. */
static bool bootstrapPipeQuery(HANDLE handle, bool access, uint32_t *status, uint32_t *value) {
    if (access) {
        typedef NTSTATUS (NTAPI *query_fn)(HANDLE, OBJECT_INFORMATION_CLASS, PVOID, ULONG, PULONG);
        query_fn query = (query_fn)btrcWinExport(L"ntdll.dll", "NtQueryObject");
        if (!query) return false;
        PUBLIC_OBJECT_BASIC_INFORMATION info = {0};
        *status = (uint32_t)query(handle, ObjectBasicInformation, &info, sizeof(info), NULL);
        *value = info.GrantedAccess;
    } else {
        typedef NTSTATUS (NTAPI *query_fn)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, FILE_INFORMATION_CLASS);
        query_fn query = (query_fn)btrcWinExport(L"ntdll.dll", "NtQueryInformationFile");
        if (!query) return false;
        struct { ULONG mode; } info = {0};
        IO_STATUS_BLOCK io = {0};
        *status = (uint32_t)query(handle, &io, &info, sizeof(info), FileModeInformation);
        *value = info.mode;
    }
    return true;
}

static HANDLE bootstrapStandard(int index) {
    static const DWORD streams[WL_STREAMS] = { STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE };
    HANDLE handle = GetStdHandle(streams[index]);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static bool bootstrapInherited(HANDLE handle) {
    DWORD flags = 0;
    return handle != NULL && handle != INVALID_HANDLE_VALUE
        && GetHandleInformation(handle, &flags) && (flags & HANDLE_FLAG_INHERIT);
}

static bool bootstrapCharacter(HANDLE handle) { return GetFileType(handle) == FILE_TYPE_CHAR; }
static bool bootstrapUninherit(HANDLE handle) { return SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0) != 0; }
static bool bootstrapEvent(btrc_wos_bootstrap_pipe *pipe) { return launchEvent(&pipe->operation) != NULL; }

static HANDLE bootstrapServer(const wchar_t *name, void *descriptor) {
    SECURITY_ATTRIBUTES attributes = { sizeof(attributes), descriptor, FALSE };
    /* PIPE_ACCESS_INBOUND grants READ_CONTROL. READ_CONTROL itself is not
     * a permitted CreateNamedPipeW dwOpenMode flag. */
    HANDLE handle = CreateNamedPipeW(name,
        PIPE_ACCESS_INBOUND | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
        1, 4096, 4096, 0, &attributes);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static HANDLE bootstrapClient(const wchar_t *name) {
    HANDLE handle = CreateFileW(name, GENERIC_WRITE | FILE_READ_ATTRIBUTES | READ_CONTROL,
        0, NULL, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, NULL);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static unsigned int bootstrapClientPid(HANDLE server) {
    ULONG pid = 0;
    return GetNamedPipeClientProcessId(server, &pid) ? pid : 0;
}

/* ---- Held daemon log and control files --------------------------------- */

#include "WindowsStoragePolicy.generated.h"

_Static_assert(WS_FIELDS == BTRC_WIN_FIELD_COUNT && WS_KIND == BTRC_WIN_FIELD_KIND &&
    WS_VOLUME == BTRC_WIN_FIELD_VOLUME && WS_ID == BTRC_WIN_FIELD_FILE_ID &&
    WS_ATTRIBUTES == BTRC_WIN_FIELD_ATTRIBUTES && WS_TAG == BTRC_WIN_FIELD_REPARSE_TAG &&
    WS_LINKS == BTRC_WIN_FIELD_LINKS && WS_HIGH == BTRC_WIN_FIELD_FILE_ID_HIGH &&
    WS_PENDING == BTRC_WIN_FIELD_DELETE_PENDING &&
    BTRC_WIN_KIND_REGULAR == 0 && BTRC_WIN_KIND_DIRECTORY == 1, "Windows file snapshot ABI");
_Static_assert((int)WS_READ == (int)BTRC_WOS_CONTROL_READ && (int)WS_CREATE == (int)BTRC_WOS_CONTROL_CREATE &&
    (int)WS_REMOVE == (int)BTRC_WOS_CONTROL_REMOVE, "Windows control access ABI");
_Static_assert(WS_READONLY == FILE_ATTRIBUTE_READONLY, "Windows read-only file attribute");

static int btrc_wos_daemon_file_error(__btrc_windows_launch_error_t *error, int status, NTSTATUS native) {
    return wosPublish(error, storageStatus(status, (uint32_t)native));
}

static bool storageSurrogate(long long tag) {
    return IsReparseTagNameSurrogate((DWORD)tag);
}

static int storageNativeIdentity(void *handle, uint64_t *volume, unsigned char *id, __btrc_windows_launch_error_t *error) {
    FILE_ID_INFO native;
    if (!GetFileInformationByHandleEx(handle, FileIdInfo, &native, sizeof(native)))
        return btrc_wos_win32(error, BTRC_WOS_STAGE_DIRECTORY);
    *volume = native.VolumeSerialNumber;
    memcpy(id, native.FileId.Identifier, sizeof(native.FileId.Identifier));
    return 0;
}

_Static_assert(WS_READ_DATA == FILE_READ_DATA && WS_READ_DATA == FILE_LIST_DIRECTORY &&
    WS_WRITE_DATA == FILE_WRITE_DATA && WS_APPEND_DATA == FILE_APPEND_DATA &&
    WS_TRAVERSE == FILE_TRAVERSE && WS_DELETE == DELETE, "daemon access rights ABI");
_Static_assert(WS_OPEN_EXISTING == FILE_OPEN && WS_CREATE_NEW == FILE_CREATE &&
    WS_OPEN_OR_CREATE == FILE_OPEN_IF && WS_ANY_SHAPE == BTRC_WIN_SHAPE_ANY &&
    WS_DIRECTORY_SHAPE == BTRC_WIN_SHAPE_DIRECTORY && WS_FILE_SHAPE == BTRC_WIN_SHAPE_FILE,
    "daemon open disposition ABI");

static int storageNativeOpen(void *parent, const char *name, WosOpenMode plan,
        void *descriptor, void **output, __btrc_windows_launch_error_t *error) {
    BtrcWinFileOpen policy = {
        FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE | (ACCESS_MASK)plan.rights,
        FILE_SHARE_READ | (plan.shareWrites ? FILE_SHARE_WRITE : 0),
        (ULONG)plan.disposition, plan.shape, descriptor
    };
    NTSTATUS native = 0;
    int opened = parent == NULL ? btrcWinOpenPathOptions(name, &policy, output)
        : btrcWinOpenAtOptions(parent, name, &policy, output, &native);
    return opened == 0 ? 0 : btrc_wos_daemon_file_error(error, opened, native);
}

/* ---- Wide strings ------------------------------------------------------ */

static wchar_t *btrc_wos_full_path(const wchar_t *path) {
    LaunchPath result = launchAbsolute(path);
    if (result.text == NULL) SetLastError(result.failure);
    return result.text;
}

/* ---- Environment block ------------------------------------------------- */

static int btrc_wos_environment_result(int reason, uint32_t stage, __btrc_windows_launch_error_t *error) {
    if (reason == 0) return 0;
    return wosPublish(error, wosEnvironmentDiagnostic(stage, reason));
}

static int btrc_wos_environment_build(const __btrc_windows_launch_options_t *options,
        struct BtrcWindowsEnvironment *environment, __btrc_windows_launch_error_t *error) {
    wchar_t *inherited = GetEnvironmentStringsW();
    if (inherited == NULL) return btrc_wos_win32(error, BTRC_WOS_STAGE_ENVIRONMENT);
    int reason = wos_build_environment(inherited, options->environment_overrides_utf8,
        options->override_count, options->environment_unsets_utf8, options->unset_count,
        L"PATH", environment);
    FreeEnvironmentStringsW(inherited);
    return btrc_wos_environment_result(reason, BTRC_WOS_STAGE_VALIDATION, error);
}

/* ---- Executable resolution and image validation ------------------------- */

static int launchReadImage(HANDLE file, uint64_t offset, unsigned char *buffer, unsigned int count) {
    OVERLAPPED position;
    memset(&position, 0, sizeof(position));
    position.Offset = (DWORD)(offset & 0xFFFFFFFFu);
    position.OffsetHigh = (DWORD)(offset >> 32);
    DWORD transferred = 0;
    return ReadFile(file, buffer, count, &transferred, &position) && transferred == count ? 0 : -1;
}

static HANDLE launchImageOpen(const wchar_t *path, bool inspect_link) {
    HANDLE handle = CreateFileW(path, inspect_link ? FILE_READ_ATTRIBUTES : GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
        inspect_link ? FILE_FLAG_OPEN_REPARSE_POINT : FILE_ATTRIBUTE_NORMAL, NULL);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static int launchImageAlias(HANDLE link) {
    FILE_ATTRIBUTE_TAG_INFO tag;
    if (!GetFileInformationByHandleEx(link, FileAttributeTagInfo, &tag, sizeof(tag))) return -1;
    return (tag.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 &&
        tag.ReparseTag == BTRC_WOS_REPARSE_APPEXECLINK;
}

static long long launchImageBytes(HANDLE file) {
    LARGE_INTEGER size;
    return GetFileSizeEx(file, &size) ? size.QuadPart : -1;
}

/* The parent uses overlapped transfers and the child uses synchronous I/O. */
static unsigned int launchSerial(void) {
    return (unsigned int)InterlockedIncrement(&btrc_wos_pipe_serial);
}

static HANDLE launchPipeServer(const wchar_t *name, bool reading) {
    DWORD access = (reading ? PIPE_ACCESS_INBOUND : PIPE_ACCESS_OUTBOUND)
        | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE;
    HANDLE pipe = CreateNamedPipeW(name, access,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS, 1,
        WL_CHUNK, WL_CHUNK, 0, NULL);
    return pipe == INVALID_HANDLE_VALUE ? NULL : pipe;
}

static HANDLE launchPipeClient(const wchar_t *name, bool reading) {
    HANDLE pipe = CreateFileW(name,
        reading ? (GENERIC_WRITE | FILE_READ_ATTRIBUTES) : (GENERIC_READ | FILE_WRITE_ATTRIBUTES),
        0, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    return pipe == INVALID_HANDLE_VALUE ? NULL : pipe;
}

/* Opens a NUL device handle the launch owns, readable or writable. */
static HANDLE launchNullStream(bool writable) {
    HANDLE handle = CreateFileW(L"NUL", writable ? GENERIC_WRITE : GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

/* ---- Launch ------------------------------------------------------------- */

static bool launchListHandles(void *list, HANDLE *handles, size_t count) {
    return UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles,
        count * sizeof(HANDLE), NULL, NULL) != 0;
}

static bool launchCreate(const wchar_t *application, wchar_t *command, wchar_t *block,
        const wchar_t *directory, void *attributes, HANDLE input, HANDLE output, HANDLE errors,
        bool detached, bool breakaway, bool hide_console, WosProcess *process) {
    STARTUPINFOEXW startup = {0};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = input;
    startup.StartupInfo.hStdOutput = output;
    startup.StartupInfo.hStdError = errors;
    startup.lpAttributeList = attributes;
    DWORD flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP;
    if (detached) flags |= DETACHED_PROCESS;
    if (breakaway) flags |= CREATE_BREAKAWAY_FROM_JOB;
    if (hide_console) flags |= CREATE_NO_WINDOW;
    PROCESS_INFORMATION result = {0};
    if (!CreateProcessW(application, command, NULL, NULL, TRUE, flags, block, directory,
            &startup.StartupInfo, &result)) return false;
    process->process = result.hProcess;
    process->thread = result.hThread;
    process->pid = result.dwProcessId;
    return true;
}

static int launchEnvironment(const __btrc_windows_launch_options_t *options, unsigned short **block,
        const unsigned short **path, __btrc_windows_launch_error_t *error) {
    struct BtrcWindowsEnvironment snapshot = {0};
    if (btrc_wos_environment_build(options, &snapshot, error) != 0) return -1;
    *block = snapshot.block;
    *path = snapshot.path;
    return 0;
}

static HANDLE launchEvent(OVERLAPPED *operation) {
    operation->hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    return operation->hEvent;
}

static int launchJobLimits(HANDLE job, bool kill_on_close, __btrc_windows_launch_error_t *error) {
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    if (kill_on_close) limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    return SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))
        ? 0 : launchFail(error, WL_JOB);
}

static bool launchExitCode(HANDLE process, unsigned int *code) {
    DWORD value = 0;
    if (!GetExitCodeProcess(process, &value)) return false;
    *code = (unsigned int)value;
    return true;
}

static void launchCancel(HANDLE server, OVERLAPPED *operation) {
    DWORD transferred = 0;
    CancelIoEx(server, operation);
    GetOverlappedResult(server, operation, &transferred, TRUE);
}

static bool launchIssue(HANDLE server, OVERLAPPED *operation, bool reading, unsigned char *bytes, DWORD size) {
    ResetEvent(operation->hEvent);
    DWORD transferred = 0;
    return reading ? ReadFile(server, bytes, size, &transferred, operation) != 0
                   : WriteFile(server, bytes, size, &transferred, operation) != 0;
}

static int launchTransferred(HANDLE server, OVERLAPPED *operation) {
    DWORD transferred = 0;
    return GetOverlappedResult(server, operation, &transferred, FALSE) ? (int)transferred : -1;
}

static __btrc_windows_launch_owner_t *launchNativeOwner(void) {
    __btrc_windows_launch_owner_t *owner = calloc(1, sizeof(*owner));
    if (owner != NULL) {
        for (int i = 0; i < WL_STREAMS; ++i) owner->launch.streams[i].operation = &owner->operations[i];
    }
    return owner;
}

static WosLaunch *launchNativeState(__btrc_windows_launch_owner_t *owner) {
    return &owner->launch;
}

/* ---- Supervisor preparation -------------------------------------------- */

static int launchPackEnvironment(LaunchCommand *command, unsigned short **entries, size_t count,
        const unsigned short **path, __btrc_windows_launch_error_t *error) {
    struct BtrcWindowsEnvironment environment = {0};
    int reason = wos_snapshot_environment(entries, count, L"PATH", &environment);
    if (btrc_wos_environment_result(reason, BTRC_WOS_STAGE_ENVIRONMENT, error) != 0) return -1;
    command->environment = environment.block;
    command->units = environment.units;
    *path = environment.path;
    return 0;
}

static bool launchPrivateFd(int fd) {
    return SetHandleInformation((HANDLE)_get_osfhandle(fd), HANDLE_FLAG_INHERIT, 0) != 0;
}

static bool launchFlush(void) { return fflush(stdout) == 0 && fflush(stderr) == 0; }

static bool launchSyncStdio(void) {
    HANDLE output = (HANDLE)_get_osfhandle(1), errors = (HANDLE)_get_osfhandle(2);
    return SetHandleInformation(output, HANDLE_FLAG_INHERIT, 0)
        && SetHandleInformation(errors, HANDLE_FLAG_INHERIT, 0)
        && SetStdHandle(STD_OUTPUT_HANDLE, output) && SetStdHandle(STD_ERROR_HANDLE, errors);
}

static bool launchDuplicateHandle(HANDLE source, HANDLE *copy) {
    return DuplicateHandle(GetCurrentProcess(), source, GetCurrentProcess(), copy, 0, FALSE, DUPLICATE_SAME_ACCESS) != 0;
}

static int launchOpenLog(HANDLE copy) {
    return _open_osfhandle((intptr_t)copy, _O_APPEND | _O_BINARY);
}

static HANDLE launchFileHandle(__btrc_windows_daemon_file_owner *file) {
    return file->handle;
}

static int launchJobActive(HANDLE job) {
    JOBOBJECT_BASIC_ACCOUNTING_INFORMATION accounting = {0};
    if (!QueryInformationJobObject(job, JobObjectBasicAccountingInformation,
            &accounting, sizeof(accounting), NULL)) return -1;
    return accounting.ActiveProcesses != 0;
}

/* ---- Launcher process and temporary containment ownership -------------- */

static char *bootstrapUtf8(const wchar_t *wide, __btrc_windows_launch_error_t *error) {
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, NULL, 0, NULL, NULL);
    if (size == 0) { btrc_wos_win32(error, BTRC_WOS_STAGE_ENVIRONMENT); return NULL; }
    char *text = malloc((size_t)size);
    if (text == NULL) {
        btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
        return NULL;
    }
    if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide, -1, text, size, NULL, NULL)) {
        btrc_wos_win32(error, BTRC_WOS_STAGE_ENVIRONMENT);
        SecureZeroMemory(text, (size_t)size); free(text); return NULL;
    }
    return text;
}

static int bootstrapEnvironment(const __btrc_windows_launch_options_t *options, unsigned short **block, size_t *units,
        size_t *count, __btrc_windows_launch_error_t *error) {
    struct BtrcWindowsEnvironment snapshot = {0};
    int status = btrc_wos_environment_build(options, &snapshot, error);
    *block = snapshot.block;
    *units = snapshot.units;
    *count = snapshot.count;
    return status;
}

static HANDLE transferPipeHandle(btrc_wos_bootstrap_pipe *pipe) {
    return pipe->flow.handle;
}

static bool transferCommitJob(void *job) {
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    if (!QueryInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits), NULL))
        return false;
    limits.BasicLimitInformation.LimitFlags &= ~JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    return SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)) != 0;
}

static bool transferInherit(void *handle, void **output) {
    return DuplicateHandle(GetCurrentProcess(), handle, GetCurrentProcess(), output, 0, TRUE, DUPLICATE_SAME_ACCESS) != 0;
}

static int transferInJob(void *process) {
    BOOL inherited = FALSE;
    if (!IsProcessInJob(process, NULL, &inherited)) return -1;
    return inherited != FALSE;
}

static HANDLE transferObserve(HANDLE process, wchar_t *path, size_t capacity) {
    DWORD units = (DWORD)capacity;
    if (!QueryFullProcessImageNameW(process, 0, path, &units)) return NULL;
    HANDLE file = CreateFileW(path, FILE_READ_ATTRIBUTES, FILE_SHARE_READ,
        NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

#else
#include "WindowsUnavailable.generated.h"
#endif

#include "windows_os_services.h"
