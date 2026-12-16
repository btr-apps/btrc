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

/* Error stages, domains and validation reasons (windows_os.h). */
enum {
    BTRC_WOS_STAGE_NONE = 0,
    BTRC_WOS_STAGE_VALIDATION = 1,
    BTRC_WOS_STAGE_UTF = 2,
    BTRC_WOS_STAGE_ALLOCATION = 3,
    BTRC_WOS_STAGE_NOT_FOUND = 4,
    BTRC_WOS_STAGE_REFUSED = 5,
    BTRC_WOS_STAGE_STDIO = 6,
    BTRC_WOS_STAGE_ATTRIBUTES = 7,
    BTRC_WOS_STAGE_JOB = 8,
    BTRC_WOS_STAGE_CREATE = 9,
    BTRC_WOS_STAGE_ASSIGN = 10,
    BTRC_WOS_STAGE_RESUME = 11,
    BTRC_WOS_STAGE_PIPE = 12,
    BTRC_WOS_STAGE_WAIT = 13,
    BTRC_WOS_STAGE_TERMINATE = 14,
    BTRC_WOS_STAGE_UNSUPPORTED = 15,
    BTRC_WOS_STAGE_ENVIRONMENT = 16,
    BTRC_WOS_STAGE_DIRECTORY = 17,
    BTRC_WOS_STAGE_CAPACITY = 18
};
enum {
    BTRC_WOS_DOMAIN_NONE = 0,
    BTRC_WOS_DOMAIN_VALIDATION = 1,
    BTRC_WOS_DOMAIN_WIN32 = 2,
    BTRC_WOS_DOMAIN_NTSTATUS = 3,
    BTRC_WOS_DOMAIN_REFUSAL = 4
};
/* native_code values of the validation domain. */
enum {
    BTRC_WOS_REASON_ARGUMENT = 1,
    BTRC_WOS_REASON_UTF8 = 2,
    BTRC_WOS_REASON_QUOTED_PROGRAM = 3,
    BTRC_WOS_REASON_TOO_LONG = 4,
    BTRC_WOS_REASON_MODE = 5,
    BTRC_WOS_REASON_ENVIRONMENT = 6,
    BTRC_WOS_REASON_DRIVE_RELATIVE = 7,
    BTRC_WOS_REASON_BATCH = 8,
    BTRC_WOS_REASON_NOT_IMAGE = 9,
    BTRC_WOS_REASON_MACHINE = 10,
    BTRC_WOS_REASON_ALIAS = 11
};

/* The longest command line CreateProcessW accepts, its NUL included. */
#define BTRC_WOS_COMMAND_LINE_UNITS 32767u
#define BTRC_WOS_BOOTSTRAP_SUFFIX "\" --btrc-daemon-bootstrap-v1 "

int btrc_wos_bootstrap_invocation(const uint16_t *command, size_t units,
        size_t *image_units, uintptr_t *request, uintptr_t *reply) {
    return wos_bootstrap(command, units, image_units, request, reply, BTRC_WOS_COMMAND_LINE_UNITS,
        BTRC_WOS_BOOTSTRAP_SUFFIX);
}

static void btrc_wos_clear(__btrc_windows_launch_error_t *error) {
    if (error != NULL) memset(error, 0, sizeof(*error));
}

static int btrc_wos_fail(__btrc_windows_launch_error_t *error, uint32_t stage,
        uint32_t domain, uint32_t code) {
    if (error != NULL && error->stage == BTRC_WOS_STAGE_NONE) {
        error->stage = stage;
        error->domain = domain;
        error->native_code = code;
    }
    return -1;
}

int __btrc_windows_quote_argv_utf8(char **argv, size_t argc,
        uint16_t *buffer, size_t capacity_units, size_t *required_units,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    int reason = wos_quote(argv, argc, buffer, capacity_units, required_units, BTRC_WOS_COMMAND_LINE_UNITS);
    if (reason == 0) return 0;
    if (reason < 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_CAPACITY, BTRC_WOS_DOMAIN_VALIDATION,
            (uint32_t)*required_units);
    return btrc_wos_fail(error, reason == BTRC_WOS_REASON_UTF8 ? BTRC_WOS_STAGE_UTF
        : BTRC_WOS_STAGE_VALIDATION, BTRC_WOS_DOMAIN_VALIDATION, (uint32_t)reason);
}

#if defined(_WIN32)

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

/* The owner keeps fixed addresses for all three OVERLAPPED records through
 * cancellation and completion. The policy only borrows those records. */
struct WosLaunch;
struct WosTransfer;
static int transferFault(void *error, int reason, uint32_t code, uint32_t ownership);
static bool transferCommitJob(void *job);
static int transferClosePipe(void *owner, int index, uint64_t deadline, void *error);
static bool transferInherit(void *handle, void **output);
static int transferSpawn(struct WosTransfer *state, const unsigned short *image, unsigned short *command,
    size_t capacity, bool breakaway, uint32_t *pid, void *error);
static int transferInJob(void *process);
static int transferImage(struct WosTransfer *state, void *verified, void *error);
struct WosPlan;
static int launchFail(void *error, int reason);
static int launchSpawn(struct WosLaunch *owner, struct WosPlan *plan, bool set_directory, void *error);
static int launchEnvironment(const void *options, unsigned short **block, const unsigned short **path, void *error);
static HANDLE launchStandard(int index, bool inherit);
static HANDLE launchEvent(OVERLAPPED *operation);
static HANDLE launchJob(void *error);
static int launchEndJob(HANDLE job, void *error);
static int launchPoll(HANDLE process, DWORD duration);
static bool launchExitCode(HANDLE process, unsigned int *code);
static int launchWaitAny(HANDLE *handles, int count, DWORD duration);
static void launchCancel(HANDLE server, OVERLAPPED *operation);
static int launchIssue(HANDLE server, OVERLAPPED *operation, bool reading, unsigned char *bytes, DWORD size);
static int launchTransferred(HANDLE server, OVERLAPPED *operation);
static char *launchNextText(btrc_daemon_reader *reader, void *error);
static int launchPackEnvironment(void *owner, unsigned short **entries, size_t count, const unsigned short **path, void *error);
struct WosManaged;
static void storageOwnership(void *error, uint32_t ownership);
static int launchManagedRelease(void *owner, HANDLE *handle, int reason, void *error);
static int launchAssignProcess(struct WosManaged *child, PROCESS_INFORMATION *info, void *error);
static void launchPreferError(void *error, const void *cleanup);
static HANDLE launchLogHandle(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error);
static int launchJobActive(HANDLE job);
static wchar_t *btrc_wos_widen(const char *text, __btrc_windows_launch_error_t *error);
static unsigned int launchDirectoryStatus(const wchar_t *path);
static unsigned int launchPathFailure(bool allocation) {
    return allocation ? ERROR_NOT_ENOUGH_MEMORY : ERROR_INSUFFICIENT_BUFFER;
}
static int launchPathError(void *error, int reason, unsigned int code);
static int launchProbe(const wchar_t *candidate, USHORT native_machine, __btrc_windows_launch_error_t *error);
static int launchReadImage(HANDLE file, uint64_t offset, unsigned char *buffer, DWORD count);
static unsigned int launchSerial(void);
static HANDLE launchPipeServer(const wchar_t *name, bool reading);
static HANDLE launchPipeClient(const wchar_t *name, bool reading);
static bool launchRetryPipe(unsigned int code);
static unsigned int bootstrapClientPid(HANDLE server);
static inline int storageRoot(char *path, size_t size);
static void bootstrapWipe(void *bytes, size_t length);
static bool launchPrivateFd(int fd);
static bool launchFlush(void);
static bool launchSyncStdio(void);
static bool launchDuplicateLog(HANDLE log, HANDLE *copy);
static int launchOpenLog(HANDLE copy);
static int launchReleaseFile(__btrc_windows_supervisor_owner *owner, bool record, void *error);

static struct WosTransfer *transferAllocate(void **slot);
static void *transferAbort(void *owner, uint64_t deadline, __btrc_windows_launch_error_t *error);
static HANDLE transferChannel(btrc_wos_transfer *owner, const unsigned char *nonce, bool request,
    __btrc_windows_launch_error_t *error);
static int launchJobLimits(HANDLE job, bool kill_on_close, void *error);
static bool launchListHandles(void *list, HANDLE *handles, size_t count);
static bool launchCreate(const wchar_t *application, wchar_t *command, wchar_t *block,
    const wchar_t *directory, void *attributes, HANDLE input, HANDLE output, HANDLE errors,
    unsigned int flags, bool hide_console, PROCESS_INFORMATION *process);

#define launchLock() AcquireSRWLockExclusive(&btrc_wos_spawn_lock)
#define launchUnlock() ReleaseSRWLockExclusive(&btrc_wos_spawn_lock)
#define launchCloseHandle btrc_wos_close
#define launchQuote __btrc_windows_quote_argv_utf8
#define launchWide btrc_wos_widen
#define launchWipe bootstrapWipe
#define launchDup _dup
#define launchDupTo _dup2
#define launchCloseFd _close
#include "WindowsLaunchPolicy.generated.h"
#undef launchLock
#undef launchUnlock
#undef launchCloseHandle
#undef launchQuote
#undef launchWide
#undef launchWipe
#undef launchDup
#undef launchDupTo
#undef launchCloseFd

struct __btrc_windows_launch_owner_t {
    WosLaunch launch;
    OVERLAPPED operations[WL_STREAMS];
};

static uint32_t launchStage(int reason) {
    switch (reason) {
        case WL_STDIO: return BTRC_WOS_STAGE_STDIO;
        case WL_ASSIGN: return BTRC_WOS_STAGE_ASSIGN;
        case WL_RESUME: return BTRC_WOS_STAGE_RESUME;
        case WL_JOB: return BTRC_WOS_STAGE_JOB;
        case WL_TERMINATE: return BTRC_WOS_STAGE_TERMINATE;
        default: return BTRC_WOS_STAGE_WAIT;
    }
}

static int launchFail(void *error, int reason) {
    switch (reason) {
        case WL_BAD_ARGUMENT:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
        case WL_ALLOCATION:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
        case WL_BAD_ROOT:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
        case WL_REDIRECT:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_STDIO, BTRC_WOS_DOMAIN_REFUSAL, ERROR_OPEN_FAILED);
        case WL_RESTORE:
            if (error != NULL) ((__btrc_windows_launch_error_t *)error)->ownership_state = 2;
            return btrc_wos_fail(error, BTRC_WOS_STAGE_STDIO, BTRC_WOS_DOMAIN_REFUSAL, ERROR_INVALID_HANDLE);
        case WL_BAD_LIST:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_ATTRIBUTES, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
        case WL_LIST_MEMORY:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_ATTRIBUTES, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
        case WL_ATTRIBUTES: return btrc_wos_win32(error, BTRC_WOS_STAGE_ATTRIBUTES);
        case WL_CREATE: {
            DWORD code = GetLastError();
            uint32_t stage = BTRC_WOS_STAGE_CREATE;
            if (code == ERROR_DIRECTORY) stage = BTRC_WOS_STAGE_DIRECTORY;
            else if (code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND) stage = BTRC_WOS_STAGE_NOT_FOUND;
            else if (code == ERROR_BAD_EXE_FORMAT || code == ERROR_EXE_MACHINE_TYPE_MISMATCH) stage = BTRC_WOS_STAGE_REFUSED;
            return btrc_wos_fail(error, stage, BTRC_WOS_DOMAIN_WIN32, (uint32_t)code);
        }
        case WL_REAP_TIMEOUT:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_WAIT, BTRC_WOS_DOMAIN_WIN32, ERROR_TIMEOUT);
        case WL_CLOSE_TIMEOUT:
            return btrc_wos_fail(error, BTRC_WOS_STAGE_TERMINATE, BTRC_WOS_DOMAIN_WIN32, WAIT_TIMEOUT);
        default:
            return btrc_wos_win32(error, launchStage(reason));
    }
}

/* ---- Bounded daemon bootstrap transport -------------------------------- */

/* Only native code owns OVERLAPPED and HANDLE. The policy gets completion
 * status and the exact number of bytes Windows transferred. */
static int bootstrapError(void *error, int reason, uint32_t ownership, const void *frame);
static int bootstrapPost(void *endpoint, bool reading, unsigned char *bytes, unsigned int length,
    unsigned int *transferred);
static int bootstrapPoll(void *endpoint, unsigned int *transferred);
static int bootstrapWait(void *endpoint, unsigned int timeout);
static bool bootstrapCancel(void *endpoint);
static bool bootstrapReleaseHandles(void *endpoint);
static void bootstrapWipe(void *bytes, size_t length) { SecureZeroMemory(bytes, length); }
static btrc_wos_bootstrap_pipe *bootstrapEndpoint(bool reading);
static HANDLE bootstrapStandard(int index);
static bool bootstrapInherited(HANDLE handle);
static bool bootstrapCharacter(HANDLE handle);
static bool bootstrapUninherit(HANDLE handle);
static int bootstrapPipeKind(HANDLE handle, int reading, __btrc_windows_launch_error_t *error);
static void bootstrapAttach(btrc_wos_bootstrap_pipe *pipe, HANDLE handle);
static bool bootstrapEvent(btrc_wos_bootstrap_pipe *pipe);
static btrc_wos_bootstrap_pipe *bootstrapAbandon(btrc_wos_bootstrap_pipe *pipe, __btrc_windows_launch_error_t *error);
static HANDLE bootstrapServer(const wchar_t *name, void *descriptor);
static HANDLE bootstrapClient(const wchar_t *name);
static int bootstrapSecurityError(void *error, int code);
static int btrc_wos_validate_options(const __btrc_windows_launch_options_t *options, __btrc_windows_launch_error_t *error);
static int bootstrapEnvironment(const void *options, unsigned short **block, size_t *units, size_t *count, void *error);
static char *bootstrapUtf8(const wchar_t *wide, __btrc_windows_launch_error_t *error);
static int bootstrapOpenRecord(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error);
static int bootstrapReply(__btrc_windows_supervisor_owner *owner, const btrc_daemon_frame *frame,
    __btrc_windows_launch_error_t *error);
static int bootstrapDropPipe(__btrc_windows_supervisor_owner *owner, bool reply, uint64_t deadline, void *cleanup);
static uint32_t bootstrapHeld(const __btrc_windows_launch_error_t *error);
static int bootstrapStopService(__btrc_windows_supervisor_owner *owner, uint64_t deadline, __btrc_windows_launch_error_t *error);
static int bootstrapReleaseService(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error);
static int bootstrapAdmission(__btrc_windows_supervisor_owner *owner, void *error);
static int bootstrapMessage(__btrc_windows_supervisor_owner *owner, btrc_wos_bootstrap_message *message, void *error);
static int bootstrapCloseRecord(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error);
static void bootstrapForget(__btrc_windows_supervisor_owner *owner);

#define bootstrapReleaseMessage btrc_wos_bootstrap_message_release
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
#undef bootstrapReleaseMessage

struct btrc_wos_bootstrap_pipe {
    HANDLE handle;
    OVERLAPPED operation;
    WosBootstrap flow;
};

static btrc_wos_bootstrap_pipe *bootstrapEndpoint(bool reading) {
    btrc_wos_bootstrap_pipe *pipe = calloc(1, sizeof(*pipe));
    if (pipe != NULL) {
        pipe->flow.endpoint = pipe;
        pipe->flow.reading = reading;
    }
    return pipe;
}

static WosBootstrap *bootstrapFlow(btrc_wos_bootstrap_pipe *pipe) {
    return pipe == NULL ? NULL : &pipe->flow;
}

static int bootstrapError(void *raw, int reason, uint32_t ownership, const void *frame) {
    __btrc_windows_launch_error_t *error = raw;
    const btrc_daemon_frame *peer = frame;
    uint32_t stage = BTRC_WOS_STAGE_PIPE, domain = BTRC_WOS_DOMAIN_WIN32;
    uint32_t code = GetLastError();
    switch (reason) {
        case BOOT_INVALID:
            stage = BTRC_WOS_STAGE_VALIDATION;
            domain = BTRC_WOS_DOMAIN_VALIDATION;
            code = BTRC_WOS_REASON_ARGUMENT;
            break;
        case BOOT_REJECTED:
            domain = BTRC_WOS_DOMAIN_REFUSAL;
            code = ERROR_INVALID_DATA;
            break;
        case BOOT_PEER_ERROR:
            stage = peer->stage;
            domain = peer->domain;
            code = peer->native_code;
            break;
        case BOOT_NO_MEMORY: stage = BTRC_WOS_STAGE_ALLOCATION; code = ERROR_NOT_ENOUGH_MEMORY; break;
        case BOOT_POISONED: code = ERROR_INVALID_HANDLE; break;
        case BOOT_STATE: code = ERROR_INVALID_STATE; break;
        case BOOT_TIMEOUT: stage = BTRC_WOS_STAGE_WAIT; code = ERROR_TIMEOUT; break;
        case BOOT_WAIT_ERROR: stage = BTRC_WOS_STAGE_WAIT; break;
        case BOOT_EOF: code = ERROR_BROKEN_PIPE; break;
        case BOOT_WRITE_FAULT: code = ERROR_WRITE_FAULT; break;
        case BOOT_BAD_NAME:
            stage = BTRC_WOS_STAGE_VALIDATION; domain = BTRC_WOS_DOMAIN_REFUSAL; code = ERROR_INVALID_NAME;
            break;
        case BOOT_BAD_HANDLE:
        case BOOT_BAD_STREAM:
            stage = reason == BOOT_BAD_HANDLE ? BTRC_WOS_STAGE_VALIDATION : BTRC_WOS_STAGE_STDIO;
            domain = BTRC_WOS_DOMAIN_REFUSAL; code = ERROR_INVALID_HANDLE;
            break;
        case BOOT_ATTRIBUTES: stage = BTRC_WOS_STAGE_ATTRIBUTES; break;
        case BOOT_NAME_OVERFLOW: code = ERROR_BUFFER_OVERFLOW; break;
        case BOOT_UNTRUSTED: domain = BTRC_WOS_DOMAIN_REFUSAL; code = ERROR_ACCESS_DENIED; break;
        case BOOT_RELEASE: domain = BTRC_WOS_DOMAIN_REFUSAL; code = ERROR_INVALID_HANDLE; break;
        case BOOT_BAD_START:
            stage = BTRC_WOS_STAGE_VALIDATION; domain = BTRC_WOS_DOMAIN_REFUSAL; code = ERROR_INVALID_DATA;
            break;
        case BOOT_LATE: code = ERROR_TIMEOUT; break;
        case BOOT_SMALL:
            stage = BTRC_WOS_STAGE_CAPACITY; domain = BTRC_WOS_DOMAIN_VALIDATION; code = BTRC_WOS_REASON_ARGUMENT;
            break;
        case BOOT_PIPE_ERROR: break;
    }
    btrc_wos_fail(error, stage, domain, code);
    if (error != NULL) error->ownership_state = ownership;
    return -1;
}

static int bootstrapPost(void *endpoint, bool reading, unsigned char *bytes, unsigned int length,
        unsigned int *transferred) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    if (!ResetEvent(pipe->operation.hEvent)) return -1;
    DWORD count = 0;
    BOOL done = reading ? ReadFile(pipe->handle, bytes, length, &count, &pipe->operation)
                        : WriteFile(pipe->handle, bytes, length, &count, &pipe->operation);
    if (!done) return GetLastError() == ERROR_IO_PENDING ? 0 : -1;
    *transferred = (unsigned int)count;
    return 1;
}

static int bootstrapPoll(void *endpoint, unsigned int *transferred) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    DWORD count = 0;
    if (!GetOverlappedResult(pipe->handle, &pipe->operation, &count, FALSE)) {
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
    return CancelIoEx(pipe->handle, &pipe->operation) || GetLastError() == ERROR_NOT_FOUND;
}

static bool bootstrapReleaseHandles(void *endpoint) {
    btrc_wos_bootstrap_pipe *pipe = endpoint;
    HANDLE *handles[] = { &pipe->handle, &pipe->operation.hEvent };
    for (size_t index = 0; index < sizeof(handles) / sizeof(handles[0]); index++) {
        if (*handles[index] == NULL || *handles[index] == INVALID_HANDLE_VALUE) continue;
        if (!CloseHandle(*handles[index])) return false;
        *handles[index] = NULL;
    }
    return true;
}

int btrc_wos_bootstrap_close(btrc_wos_bootstrap_pipe **slot, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (slot == NULL || *slot == NULL) return 0;
    if (bootstrapClose(&(*slot)->flow, deadline, error) != 0) return -1;
    free(*slot);
    *slot = NULL;
    return 0;
}

/* ObjectBasicInformation exposes granted access; FileModeInformation exposes
 * synchronous flags. Query these metadata classes only on local pipe handles,
 * before any read can block. ntdll exports are resolved without adding a second
 * native handle owner or introducing a dependency from runtime to stdlib. */
static int bootstrapPipeKind(HANDLE handle, int reading,
        __btrc_windows_launch_error_t *error) {
    DWORD flags = 0;
    if (GetFileType(handle) != FILE_TYPE_PIPE
            || !GetNamedPipeInfo(handle, &flags, NULL, NULL, NULL)
            || (flags & PIPE_TYPE_MESSAGE) != 0
            || ((flags & PIPE_SERVER_END) != 0) != reading)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_REFUSAL, ERROR_INVALID_HANDLE);
    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    typedef NTSTATUS (NTAPI *query_object_fn)(HANDLE, OBJECT_INFORMATION_CLASS, PVOID, ULONG, PULONG);
    typedef NTSTATUS (NTAPI *query_file_fn)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, FILE_INFORMATION_CLASS);
    query_object_fn query_object = ntdll == NULL ? NULL
        : (query_object_fn)(void (*)(void))GetProcAddress(ntdll, "NtQueryObject");
    query_file_fn query_file = ntdll == NULL ? NULL
        : (query_file_fn)(void (*)(void))GetProcAddress(ntdll, "NtQueryInformationFile");
    if (query_object == NULL || query_file == NULL)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_WIN32, ERROR_PROC_NOT_FOUND);
    PUBLIC_OBJECT_BASIC_INFORMATION basic;
    NTSTATUS status = query_object(handle, ObjectBasicInformation, &basic, sizeof(basic), NULL);
    if (status != 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_NTSTATUS, (uint32_t)status);
    ACCESS_MASK expected = reading ? FILE_READ_DATA : FILE_WRITE_DATA;
    if ((basic.GrantedAccess & (FILE_READ_DATA | FILE_WRITE_DATA)) != expected)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_REFUSAL, ERROR_ACCESS_DENIED);
    struct { ULONG mode; } information = { 0 };
    IO_STATUS_BLOCK io;
    memset(&io, 0, sizeof(io));
    status = query_file(handle, &io, &information, sizeof(information), FileModeInformation);
    if (status != 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_NTSTATUS, (uint32_t)status);
    if ((information.mode & (FILE_SYNCHRONOUS_IO_ALERT | FILE_SYNCHRONOUS_IO_NONALERT)) != 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_REFUSAL, ERROR_INVALID_PARAMETER);
    int security = btrcWinCheckPrivate(handle, 1);
    if (security != 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_WIN32, (uint32_t)security);
    return 0;
}

static HANDLE bootstrapStandard(int index) {
    static const DWORD streams[3] = { STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE };
    return GetStdHandle(streams[index]);
}

static bool bootstrapInherited(HANDLE handle) {
    DWORD flags = 0;
    return handle != NULL && handle != INVALID_HANDLE_VALUE
        && GetHandleInformation(handle, &flags) && (flags & HANDLE_FLAG_INHERIT);
}

static bool bootstrapCharacter(HANDLE handle) { return GetFileType(handle) == FILE_TYPE_CHAR; }
static bool bootstrapUninherit(HANDLE handle) { return SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0) != 0; }
static void bootstrapAttach(btrc_wos_bootstrap_pipe *pipe, HANDLE handle) { pipe->handle = handle; }
static bool bootstrapEvent(btrc_wos_bootstrap_pipe *pipe) { return launchEvent(&pipe->operation) != NULL; }

static btrc_wos_bootstrap_pipe *bootstrapAbandon(btrc_wos_bootstrap_pipe *pipe,
        __btrc_windows_launch_error_t *error) {
    __btrc_windows_launch_error_t cleanup;
    if (btrc_wos_bootstrap_close(&pipe, 0, &cleanup) != 0 && error != NULL)
        error->ownership_state = cleanup.ownership_state;
    return pipe;
}

static int bootstrapSecurityError(void *error, int code) {
    return btrc_wos_fail(error, BTRC_WOS_STAGE_PIPE, BTRC_WOS_DOMAIN_WIN32, (uint32_t)code);
}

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

int btrc_wos_bootstrap_admit(btrc_wos_bootstrap_pipe **request,
        btrc_wos_bootstrap_pipe **reply, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (request != NULL) *request = NULL;
    if (reply != NULL) *reply = NULL;
    if (request == NULL || reply == NULL || request == reply) return bootstrapRefuse(error, BOOT_INVALID);
    BootstrapEndpoints pair = {0};
    wchar_t image[BTRC_WOS_COMMAND_LINE_UNITS];
    int status = bootstrapAdmit(&pair, image, BTRC_WOS_COMMAND_LINE_UNITS, error);
    *request = pair.reader;
    *reply = pair.writer;
    return status;
}

int btrc_wos_bootstrap_pair(const unsigned char nonce[16],
        btrc_wos_bootstrap_pipe **reader, btrc_wos_bootstrap_pipe **writer,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (reader != NULL) *reader = NULL;
    if (writer != NULL) *writer = NULL;
    if (reader == NULL || writer == NULL || reader == writer) return bootstrapRefuse(error, BOOT_INVALID);
    BootstrapEndpoints pair = {0};
    int status = bootstrapPair(&pair, nonce, error);
    *reader = pair.reader;
    *writer = pair.writer;
    return status;
}

int btrc_wos_bootstrap_read(btrc_wos_bootstrap_pipe *pipe, unsigned char *buffer,
        size_t size, uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return bootstrapTransfer(bootstrapFlow(pipe), buffer, NULL, size, deadline, true, error);
}

int btrc_wos_bootstrap_write(btrc_wos_bootstrap_pipe *pipe, const unsigned char *buffer,
        size_t size, uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return bootstrapTransfer(bootstrapFlow(pipe), NULL, buffer, size, deadline, false, error);
}

/* ---- Framed bootstrap exchange ----------------------------------------- */

void btrc_wos_bootstrap_message_release(btrc_wos_bootstrap_message *message) {
    if (message == NULL) return;
    if (message->bytes != NULL) {
        SecureZeroMemory(message->bytes, message->size);
        free(message->bytes);
    }
    SecureZeroMemory(message, sizeof(*message));
}

int btrc_wos_bootstrap_send_init(btrc_wos_bootstrap_pipe *pipe,
        btrc_daemon_handshake *state, const btrc_daemon_init *startup,
        uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    btrc_daemon_init bounded = {0};
    if (startup != NULL) bounded = *startup;
    btrc_daemon_frame frame;
    int status = bootstrapInit(bootstrapFlow(pipe), state, startup == NULL ? NULL : &bounded,
        &frame, deadline, error);
    SecureZeroMemory(&frame, sizeof(frame));
    SecureZeroMemory(&bounded, sizeof(bounded));
    return status;
}

int btrc_wos_bootstrap_send_signal(btrc_wos_bootstrap_pipe *pipe,
        btrc_daemon_handshake *state, const btrc_daemon_frame *frame,
        uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    unsigned char bytes[BTRC_DAEMON_HEADER_BYTES + 24];
    btrc_daemon_frame decoded;
    int status = bootstrapSignal(bootstrapFlow(pipe), state, frame, &decoded, bytes, sizeof(bytes), deadline, error);
    SecureZeroMemory(&decoded, sizeof(decoded));
    SecureZeroMemory(bytes, sizeof(bytes));
    return status;
}

int btrc_wos_bootstrap_receive(btrc_wos_bootstrap_pipe *pipe,
        btrc_daemon_handshake *state, btrc_wos_bootstrap_message *message,
        uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (message == NULL) return bootstrapReject(bootstrapFlow(pipe), state, error, BOOT_INVALID);
    memset(message, 0, sizeof(*message));
    unsigned char header[BTRC_DAEMON_HEADER_BYTES];
    int status = bootstrapReceive(bootstrapFlow(pipe), state, state != NULL && state->failed,
        &message->frame, header, sizeof(header), &message->bytes, &message->size, deadline, error);
    if (status != 0) btrc_wos_bootstrap_message_release(message);
    return status;
}

/* ---- Supervisor startup ownership -------------------------------------- */

struct __btrc_windows_supervisor_owner {
    btrc_wos_bootstrap_pipe *request, *reply;
    btrc_wos_bootstrap_message startup;
    btrc_daemon_handshake handshake;
    uint64_t deadline;
    WosManaged managed;
    HANDLE inherited[3];
    __btrc_windows_daemon_file_owner *log, *record;
    LaunchCommand command;
    LaunchDiagnostics diagnostics;
    int closing, poisoned;
};

static int btrc_wos_supervisor_deadline(uint64_t timeout, uint64_t *deadline,
        __btrc_windows_launch_error_t *error) {
    uint64_t end = wos_deadline(GetTickCount64(), timeout);
    if (end == 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION,
            BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
    *deadline = end;
    return 0;
}

static int bootstrapDropPipe(__btrc_windows_supervisor_owner *owner, bool reply,
        uint64_t deadline, void *cleanup) {
    return btrc_wos_bootstrap_close(reply ? &owner->reply : &owner->request, deadline, cleanup);
}

static uint32_t bootstrapHeld(const __btrc_windows_launch_error_t *error) { return error->ownership_state; }

static int bootstrapAdmission(__btrc_windows_supervisor_owner *owner, void *error) {
    return btrc_wos_bootstrap_admit(&owner->request, &owner->reply, error);
}

static int bootstrapMessage(__btrc_windows_supervisor_owner *owner, btrc_wos_bootstrap_message *message, void *error) {
    return btrc_wos_bootstrap_receive(owner->request, &owner->handshake, message, owner->deadline, error);
}

static int btrc_wos_supervisor_release(__btrc_windows_supervisor_owner **slot,
        uint64_t deadline, __btrc_windows_launch_error_t *error) {
    __btrc_windows_supervisor_owner *owner = *slot;
    owner->closing = 1;
    __btrc_windows_launch_error_t cleanup = {0};
    if (bootstrapShutdown(owner, &owner->handshake, &owner->poisoned, deadline, error, &cleanup) != 0) return -1;
    SecureZeroMemory(owner, sizeof(*owner));
    free(owner);
    *slot = NULL;
    return 0;
}

int __btrc_windows_supervisor_accept(uint64_t startup_timeout_ms,
        __btrc_windows_supervisor_owner **out, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    uint64_t deadline = 0;
    if (out == NULL)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION,
            BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
    if (btrc_wos_supervisor_deadline(startup_timeout_ms, &deadline, error) != 0) return -1;
    __btrc_windows_supervisor_owner *owner = calloc(1, sizeof(*owner));
    if (owner == NULL)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION,
            BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
    owner->deadline = deadline;
    launchDiagnosticsInit(&owner->diagnostics);
    int status = bootstrapAccept(owner, &owner->handshake, BTRC_DAEMON_SUPERVISOR, &owner->startup,
        &owner->deadline, &owner->startup.frame.remaining_startup_ms, error);
    if (status != 0) {
        __btrc_windows_launch_error_t cleanup;
        btrc_wos_clear(&cleanup);
        if (btrc_wos_supervisor_release(&owner, deadline, &cleanup) != 0 && error != NULL)
            error->ownership_state = cleanup.ownership_state;
    }
    *out = owner;
    return status;
}

int __btrc_windows_supervisor_copy_startup(__btrc_windows_supervisor_owner *owner,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL) {
        if (required_bytes != NULL) *required_bytes = 0;
        return launchFail(error, WL_BAD_ARGUMENT);
    }
    return bootstrapCopyStartup(!owner->closing && !owner->handshake.failed, owner->poisoned != 0,
        owner->startup.bytes, owner->startup.size, BTRC_DAEMON_HEADER_BYTES, buffer, capacity, required_bytes, error);
}

int __btrc_windows_supervisor_close(__btrc_windows_supervisor_owner **owner,
        uint64_t timeout_ms, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL || *owner == NULL) return 0;
    uint64_t deadline = 0;
    if (btrc_wos_supervisor_deadline(timeout_ms, &deadline, error) != 0) {
        if (error != NULL) error->ownership_state = (*owner)->poisoned ? 2 : 1;
        return -1;
    }
    return btrc_wos_supervisor_release(owner, deadline, error);
}

/* ---- Held daemon log and control files --------------------------------- */

static int storageError(void *error, int reason, int status, uint32_t ownership);
static bool storageDeleteRefused(int status);
static bool storageSurrogate(long long tag);
static int storagePathHandle(void *parent, const char *name, int mode, void **output, void *error);
static int storageCloneHandle(void *source, void **output, void *error);
static int storageNativeIdentity(void *handle, uint64_t *volume, unsigned char *id, void *error);
#include "WindowsStoragePolicy.generated.h"

_Static_assert(WS_FIELDS == BTRC_WIN_FIELD_COUNT && WS_KIND == BTRC_WIN_FIELD_KIND &&
    WS_VOLUME == BTRC_WIN_FIELD_VOLUME && WS_ID == BTRC_WIN_FIELD_FILE_ID &&
    WS_ATTRIBUTES == BTRC_WIN_FIELD_ATTRIBUTES && WS_TAG == BTRC_WIN_FIELD_REPARSE_TAG &&
    WS_LINKS == BTRC_WIN_FIELD_LINKS && WS_HIGH == BTRC_WIN_FIELD_FILE_ID_HIGH &&
    WS_PENDING == BTRC_WIN_FIELD_DELETE_PENDING &&
    BTRC_WIN_KIND_REGULAR == 0 && BTRC_WIN_KIND_DIRECTORY == 1, "Windows file snapshot ABI");
_Static_assert((int)WS_READ == (int)BTRC_WOS_CONTROL_READ && (int)WS_CREATE == (int)BTRC_WOS_CONTROL_CREATE &&
    (int)WS_REMOVE == (int)BTRC_WOS_CONTROL_REMOVE, "Windows control access ABI");
_Static_assert(sizeof(WosEntry) == sizeof(__btrc_windows_daemon_directory_entry) &&
    offsetof(WosEntry, id) == offsetof(__btrc_windows_daemon_directory_entry, file_id), "Windows directory entry ABI");

/* The public file type is opaque. The provider allocates and owns its storage. */
static WosStorage *storageOwner(__btrc_windows_daemon_file_owner *file) {
    return (WosStorage *)file;
}

static int btrc_wos_daemon_file_error(__btrc_windows_launch_error_t *error, int status, NTSTATUS native) {
    if (native != 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY, BTRC_WOS_DOMAIN_NTSTATUS, (uint32_t)native);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY,
        status > 0 ? BTRC_WOS_DOMAIN_WIN32 : BTRC_WOS_DOMAIN_VALIDATION,
        status > 0 ? (uint32_t)status : BTRC_WOS_REASON_ARGUMENT);
}

static void storageOwnership(void *raw, uint32_t ownership) {
    __btrc_windows_launch_error_t *error = raw;
    if (error != NULL) error->ownership_state = ownership;
}

static int storageError(void *error, int reason, int status, uint32_t ownership) {
    storageOwnership(error, ownership);
    switch (reason) {
        case WS_NATIVE: return btrc_wos_daemon_file_error(error, status, 0);
        case WS_LAST_ERROR: return btrc_wos_win32(error, BTRC_WOS_STAGE_DIRECTORY);
        case WS_INVALID: return btrc_wos_daemon_file_error(error, BTRC_WIN_STATUS_INVALID, 0);
        case WS_NO_MEMORY: return btrc_wos_daemon_file_error(error, ERROR_NOT_ENOUGH_MEMORY, 0);
        case WS_ALLOCATION: return launchFail(error, WL_ALLOCATION);
        case WS_POISONED: return btrc_wos_daemon_file_error(error, ERROR_INVALID_HANDLE, 0);
        case WS_SMALL: return btrc_wos_daemon_file_error(error, ERROR_INSUFFICIENT_BUFFER, 0);
        case WS_MISMATCH: return btrc_wos_daemon_file_error(error, ERROR_FILE_INVALID, 0);
        case WS_DELETED: return btrc_wos_daemon_file_error(error, ERROR_DELETE_PENDING, 0);
        case WS_CLOSED: status = ERROR_INVALID_HANDLE; break;
        case WS_DISPOSED: status = ERROR_DELETE_PENDING; break;
        case WS_INACCESSIBLE: status = ERROR_CANT_ACCESS_FILE; break;
        case WS_CHANGED: status = ERROR_FILE_INVALID; break;
        case WS_DENIED: status = ERROR_ACCESS_DENIED; break;
        case WS_UNSUPPORTED: status = ERROR_NOT_SUPPORTED; break;
    }
    return btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY, BTRC_WOS_DOMAIN_REFUSAL, (uint32_t)status);
}

static bool storageSurrogate(long long tag) {
    return IsReparseTagNameSurrogate((DWORD)tag);
}

static bool storageDeleteRefused(int status) {
    return status == ERROR_INVALID_PARAMETER || status == ERROR_NOT_SUPPORTED || status == ERROR_INVALID_FUNCTION;
}

static int storageCloneHandle(void *source, void **output, void *error) {
    if (!DuplicateHandle(GetCurrentProcess(), source, GetCurrentProcess(), output, 0, FALSE, DUPLICATE_SAME_ACCESS))
        return btrc_wos_win32(error, BTRC_WOS_STAGE_DIRECTORY);
    return 0;
}

static int storageNativeIdentity(void *handle, uint64_t *volume, unsigned char *id, void *error) {
    FILE_ID_INFO native;
    if (!GetFileInformationByHandleEx(handle, FileIdInfo, &native, sizeof(native)))
        return btrc_wos_win32(error, BTRC_WOS_STAGE_DIRECTORY);
    *volume = native.VolumeSerialNumber;
    memcpy(id, native.FileId.Identifier, sizeof(native.FileId.Identifier));
    return 0;
}

static int storagePathHandle(void *parent, const char *name, int mode, void **output, void *error) {
    void *descriptor = NULL;
    if (mode == WS_LOG || mode == WS_CREATE || mode == WS_MKDIR) {
        int secured = btrcWinPrivateDescriptor(mode == WS_MKDIR, &descriptor);
        if (secured != 0) {
            free(descriptor);
            return btrc_wos_daemon_file_error(error, secured, 0);
        }
    }
    BtrcWinFileOpen policy = {
        FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE,
        FILE_SHARE_READ | FILE_SHARE_WRITE, FILE_OPEN, BTRC_WIN_SHAPE_ANY, descriptor
    };
    if (mode == WS_ANCESTOR || mode == WS_MKDIR || mode == WS_DIRECTORY) {
        policy.access |= FILE_TRAVERSE;
        if (mode != WS_ANCESTOR) policy.access |= FILE_LIST_DIRECTORY;
        if (mode == WS_MKDIR) policy.disposition = FILE_OPEN_IF;
        policy.shape = BTRC_WIN_SHAPE_DIRECTORY;
    } else if (mode != WS_PROBE) {
        policy.shape = BTRC_WIN_SHAPE_FILE;
        if (mode == WS_LOG) {
            policy.access |= FILE_APPEND_DATA;
            policy.disposition = FILE_OPEN_IF;
        } else {
            policy.access |= FILE_READ_DATA;
            policy.share = FILE_SHARE_READ;
            if (mode == WS_CREATE || mode == WS_REMOVE) policy.access |= DELETE;
            if (mode == WS_CREATE) {
                policy.access |= FILE_WRITE_DATA;
                policy.disposition = FILE_CREATE;
            }
        }
    }
    NTSTATUS native = 0;
    int opened = parent == NULL ? btrcWinOpenPathOptions(name, &policy, output)
        : btrcWinOpenAtOptions(parent, name, &policy, output, &native);
    free(descriptor);
    return opened == 0 ? 0 : btrc_wos_daemon_file_error(error, opened, native);
}

int __btrc_windows_daemon_file_close(__btrc_windows_daemon_file_owner **slot,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (slot == NULL) return 0;
    int status = storageRelease(storageOwner(*slot), error);
    if (status == 0) *slot = NULL;
    return status;
}

static int btrc_wos_daemon_file_open(const unsigned char *path, size_t size, uint32_t access,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    btrc_daemon_text text = { path, size };
    if (out == NULL || size == 0 || access > WS_MKDIR || !btrc_daemon_text_valid(text))
        return launchFail(error, WL_BAD_ARGUMENT);
    WosStorage *result = NULL;
    int status = storageOpen(NULL, path, size, access, NULL, &result, error);
    *out = (__btrc_windows_daemon_file_owner *)result;
    return status;
}

int __btrc_windows_daemon_log_open(const unsigned char *path, size_t size,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    return btrc_wos_daemon_file_open(path, size, WS_LOG, out, error);
}

int __btrc_windows_daemon_control_open(const unsigned char *path, size_t size, uint32_t access,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    if (access > BTRC_WOS_CONTROL_REMOVE) {
        btrc_wos_clear(error);
        if (out != NULL) *out = NULL;
        return btrc_wos_daemon_file_error(error, BTRC_WIN_STATUS_INVALID, 0);
    }
    return btrc_wos_daemon_file_open(path, size, access, out, error);
}

int __btrc_windows_daemon_control_open_at(__btrc_windows_daemon_file_owner *directory,
        const unsigned char *name, size_t size, uint32_t access,
        const __btrc_windows_daemon_directory_entry *expected,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    btrc_daemon_text text = { name, size };
    if (out == NULL || size == 0 || access > BTRC_WOS_CONTROL_REMOVE || !btrc_daemon_text_valid(text)
            || (expected != NULL && (access == BTRC_WOS_CONTROL_CREATE || expected->present != 1 || expected->kind != 0)))
        return btrc_wos_daemon_file_error(error, BTRC_WIN_STATUS_INVALID, 0);
    if (directory == NULL) return storageError(error, WS_INVALID, 0, 0);
    WosEntry match;
    if (expected != NULL) memcpy(&match, expected, sizeof(match));
    WosStorage *result = NULL;
    int status = storageOpen(storageOwner(directory), name, size, access, expected == NULL ? NULL : &match,
        &result, error);
    *out = (__btrc_windows_daemon_file_owner *)result;
    return status;
}

int __btrc_windows_daemon_directory_open(const unsigned char *path, size_t size, uint32_t create,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    if (create > 1) {
        btrc_wos_clear(error);
        if (out != NULL) *out = NULL;
        return btrc_wos_daemon_file_error(error, BTRC_WIN_STATUS_INVALID, 0);
    }
    return btrc_wos_daemon_file_open(path, size,
        create ? WS_MKDIR : WS_DIRECTORY, out, error);
}

int __btrc_windows_daemon_directory_path(__btrc_windows_daemon_file_owner *directory,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return storagePath(storageOwner(directory), buffer, capacity, required_bytes, error);
}

int __btrc_windows_daemon_directory_next(__btrc_windows_daemon_file_owner *directory, uint32_t restart,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_daemon_directory_entry *entry, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    WosEntry found = {0};
    int status = storageNext(storageOwner(directory), restart, buffer, capacity, required_bytes,
        entry == NULL ? NULL : &found, error);
    if (entry != NULL) memcpy(entry, &found, sizeof(found));
    return status;
}

int __btrc_windows_daemon_file_identity(__btrc_windows_daemon_file_owner *file,
        __btrc_windows_daemon_directory_entry *identity, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    WosEntry found = {0};
    int status = storageIdentity(storageOwner(file), identity == NULL ? NULL : &found, error);
    if (identity != NULL) memcpy(identity, &found, sizeof(found));
    return status;
}

int __btrc_windows_daemon_file_read(__btrc_windows_daemon_file_owner *file, uint64_t offset,
        unsigned char *buffer, size_t capacity, size_t *transferred,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return storageTransfer(storageOwner(file), offset, buffer, NULL, capacity, transferred, false, error);
}

int __btrc_windows_daemon_file_write(__btrc_windows_daemon_file_owner *file, uint64_t offset,
        const unsigned char *buffer, size_t size, size_t *transferred,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return storageTransfer(storageOwner(file), offset, NULL, buffer, size, transferred, true, error);
}

int __btrc_windows_daemon_file_flush(__btrc_windows_daemon_file_owner *file,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return storageFlush(storageOwner(file), error);
}

int __btrc_windows_daemon_file_dispose(__btrc_windows_daemon_file_owner *file, uint32_t *state,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return storageDispose(storageOwner(file), state, FILE_ATTRIBUTE_READONLY, error);
}

int __btrc_windows_daemon_record_open(const unsigned char *path, size_t size,
        const unsigned char token[16], uint32_t supervisor_pid,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    if (out == NULL || token == NULL || !daemonValidPid(supervisor_pid))
        return btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
    __btrc_windows_daemon_file_owner *file = NULL;
    if (__btrc_windows_daemon_control_open(path, size, BTRC_WOS_CONTROL_READ, &file, error) != 0) { *out = file; return -1; }
    unsigned char expected[80];
    size_t length = daemonRecord(expected, sizeof(expected), token, supervisor_pid);
    unsigned char received[sizeof(expected)];
    size_t got = 0;
    int status = 0;
    if (length == 0)
        status = btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY, BTRC_WOS_DOMAIN_REFUSAL, ERROR_INVALID_DATA);
    if (status == 0 && __btrc_windows_daemon_file_read(file, 0, received, sizeof(received), &got, error) != 0)
        status = -1;
    else if (status == 0 && (got != length || memcmp(received, expected, length) != 0))
        status = btrc_wos_fail(error, BTRC_WOS_STAGE_DIRECTORY, BTRC_WOS_DOMAIN_REFUSAL, ERROR_INVALID_DATA);
    SecureZeroMemory(expected, sizeof(expected));
    SecureZeroMemory(received, sizeof(received));
    if (status != 0) {
        __btrc_windows_launch_error_t cleanup;
        int closed = __btrc_windows_daemon_file_close(&file, &cleanup);
        if (error != NULL) error->ownership_state = closed == 0 ? 0 : cleanup.ownership_state;
    }
    *out = file;
    return status;
}

/* ---- Wide strings ------------------------------------------------------ */

static wchar_t *btrc_wos_widen(const char *text, __btrc_windows_launch_error_t *error) {
    unsigned short *result = NULL;
    int status = wos_widen(text, &result);
    if (status == BTRC_WOS_REASON_UTF8)
        btrc_wos_fail(error, BTRC_WOS_STAGE_UTF, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_UTF8);
    else if (status != 0)
        btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
    return (wchar_t *)result;
}

static wchar_t *btrc_wos_full_path(const wchar_t *path) {
    LaunchPath result = launchAbsolute(path);
    if (result.text == NULL) SetLastError(result.failure);
    return result.text;
}

/* ---- Environment block ------------------------------------------------- */

static int btrc_wos_environment_result(int reason, uint32_t stage, __btrc_windows_launch_error_t *error) {
    if (reason == 0) return 0;
    if (reason < 0)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
    if (reason == BTRC_WOS_REASON_UTF8) stage = BTRC_WOS_STAGE_UTF;
    return btrc_wos_fail(error, stage, BTRC_WOS_DOMAIN_VALIDATION, (uint32_t)reason);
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

static int launchReadImage(HANDLE file, uint64_t offset, unsigned char *buffer, DWORD count) {
    OVERLAPPED position;
    memset(&position, 0, sizeof(position));
    position.Offset = (DWORD)(offset & 0xFFFFFFFFu);
    position.OffsetHigh = (DWORD)(offset >> 32);
    DWORD transferred = 0;
    return ReadFile(file, buffer, count, &transferred, &position) && transferred == count ? 0 : -1;
}

/* Keep the file and all positioned reads local to this provider. */
static int btrc_wos_validate_image(HANDLE file, USHORT native_machine,
        __btrc_windows_launch_error_t *error) {
    LARGE_INTEGER size;
    if (!GetFileSizeEx(file, &size)) return btrc_wos_win32(error, BTRC_WOS_STAGE_REFUSED);
    int reason = launchImageReason(file, (uint64_t)size.QuadPart, native_machine, BTRC_WOS_REASON_NOT_IMAGE);
    if (reason == 0) return 0;
    return btrc_wos_fail(error, reason < 0 ? BTRC_WOS_STAGE_UNSUPPORTED : BTRC_WOS_STAGE_REFUSED,
        BTRC_WOS_DOMAIN_REFUSAL, (uint32_t)(reason < 0 ? -reason : reason));
}

/* 1 when the candidate exists and validates, 0 when it is absent (so the
 * search continues), -1 when it exists but is refused. */
static int launchProbe(const wchar_t *candidate, USHORT native_machine,
        __btrc_windows_launch_error_t *error) {
    DWORD attributes = GetFileAttributesW(candidate);
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0)
        return 0;
    if (wos_batch(candidate, L".bat", L".cmd")) {
        btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_REFUSAL,
            BTRC_WOS_REASON_BATCH);
        return -1;
    }
    /* An application-execution alias is a reparse point, not an image; it is
     * inspected before anything follows it. */
    if ((attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) {
        HANDLE link = CreateFileW(candidate, FILE_READ_ATTRIBUTES,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT, NULL);
        if (link == INVALID_HANDLE_VALUE) {
            btrc_wos_win32(error, BTRC_WOS_STAGE_REFUSED);
            return -1;
        }
        FILE_ATTRIBUTE_TAG_INFO tag;
        BOOL tagged = GetFileInformationByHandleEx(link, FileAttributeTagInfo, &tag, sizeof(tag));
        DWORD tag_error = GetLastError();
        CloseHandle(link);
        if (!tagged) {
            btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_WIN32, (uint32_t)tag_error);
            return -1;
        }
        if ((tag.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                && tag.ReparseTag == BTRC_WOS_REPARSE_APPEXECLINK) {
            btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_REFUSAL,
                BTRC_WOS_REASON_ALIAS);
            return -1;
        }
    }
    HANDLE file = CreateFileW(candidate, GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        btrc_wos_win32(error, BTRC_WOS_STAGE_REFUSED);
        return -1;
    }
    int validated = btrc_wos_validate_image(file, native_machine, error);
    CloseHandle(file);
    return validated == 0 ? 1 : -1;
}

static int launchPathError(void *error, int reason, unsigned int code) {
    uint32_t stage = BTRC_WOS_STAGE_STDIO;
    switch (reason) {
        case WL_LOCATION: stage = BTRC_WOS_STAGE_DIRECTORY; break;
        case WL_RESOLUTION: stage = BTRC_WOS_STAGE_NOT_FOUND; break;
        case WL_MACHINE: stage = BTRC_WOS_STAGE_UNSUPPORTED; break;
        case WL_DRIVE: return btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION,
            BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_DRIVE_RELATIVE);
        case WL_NOT_FOUND: stage = BTRC_WOS_STAGE_NOT_FOUND; code = ERROR_FILE_NOT_FOUND; break;
        case WL_PIPE_BUSY: code = ERROR_PIPE_BUSY; break;
        case WL_PIPE_PEER: code = ERROR_PIPE_CONNECTED; break;
        case WL_PIPE_OPEN: break;
    }
    return btrc_wos_fail(error, stage, BTRC_WOS_DOMAIN_WIN32, code);
}

static unsigned int launchDirectoryStatus(const wchar_t *path) {
    DWORD attributes = GetFileAttributesW(path);
    if (attributes == INVALID_FILE_ATTRIBUTES) return GetLastError();
    return (attributes & FILE_ATTRIBUTE_DIRECTORY) ? 0 : ERROR_DIRECTORY;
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

static bool launchRetryPipe(unsigned int code) {
    return code == ERROR_ACCESS_DENIED || code == ERROR_PIPE_BUSY;
}

/* Opens a NUL device handle the launch owns, readable or writable. */
static HANDLE btrc_wos_null(int writable) {
    return CreateFileW(L"NUL", writable ? GENERIC_WRITE : GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
}

/* A launch-owned copy of one of the parent's standard handles, or a NUL
 * handle when the parent has none (a GUI-subsystem process) or it is
 * invalid. The parent's handle and its inheritance flag are never changed. */
static HANDLE btrc_wos_parent_stream(DWORD which, int writable) {
    HANDLE parent = GetStdHandle(which);
    HANDLE copy = NULL;
    if (parent != NULL && parent != INVALID_HANDLE_VALUE
            && DuplicateHandle(GetCurrentProcess(), parent, GetCurrentProcess(), &copy, 0, FALSE,
                DUPLICATE_SAME_ACCESS))
        return copy;
    return btrc_wos_null(writable);
}

/* ---- Launch ------------------------------------------------------------- */

static int btrc_wos_validate_options(const __btrc_windows_launch_options_t *options,
        __btrc_windows_launch_error_t *error) {
    int reason = wos_validate_options(options->executable_utf8, options->argv_utf8, options->argc,
        options->stdin_mode, options->stdout_mode, options->stderr_mode,
        options->stdin_bytes, options->stdin_size,
        options->environment_overrides_utf8, options->override_count,
        options->environment_unsets_utf8, options->unset_count);
    return reason == 0 ? 0 : btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION,
        BTRC_WOS_DOMAIN_VALIDATION, (uint32_t)reason);
}

static bool launchListHandles(void *list, HANDLE *handles, size_t count) {
    return UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles,
        count * sizeof(HANDLE), NULL, NULL) != 0;
}

static bool launchCreate(const wchar_t *application, wchar_t *command, wchar_t *block,
        const wchar_t *directory, void *attributes, HANDLE input, HANDLE output, HANDLE errors,
        unsigned int flags, bool hide_console, PROCESS_INFORMATION *process) {
    STARTUPINFOEXW startup = {0};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = input;
    startup.StartupInfo.hStdOutput = output;
    startup.StartupInfo.hStdError = errors;
    startup.lpAttributeList = attributes;
    flags |= EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP;
    if (hide_console) flags |= CREATE_NO_WINDOW;
    return CreateProcessW(application, command, NULL, NULL, TRUE, flags, block, directory,
        &startup.StartupInfo, process) != 0;
}

/* Callers hold the spawn lock and lend their inheritable copies. */
static int btrc_wos_create_suspended(const wchar_t *application, wchar_t *command_line,
        wchar_t *block, const wchar_t *directory, HANDLE *inherited, size_t inherited_count,
        DWORD creation_flags, PROCESS_INFORMATION *process, __btrc_windows_launch_error_t *error) {
    return launchSuspended(application, command_line, block, directory, inherited, inherited_count,
        creation_flags, (creation_flags & DETACHED_PROCESS) != 0, process, error);
}

static int btrc_wos_spawn(const wchar_t *application, wchar_t *command_line, wchar_t *block,
        const wchar_t *directory, HANDLE child_input, HANDLE child_output, HANDLE child_errors,
        PROCESS_INFORMATION *process, __btrc_windows_launch_error_t *error) {
    return launchProcess(application, command_line, block, directory,
        child_input, child_output, child_errors, process, error);
}

static int launchEnvironment(const void *options, unsigned short **block,
        const unsigned short **path, void *error) {
    struct BtrcWindowsEnvironment snapshot = {0};
    if (btrc_wos_environment_build(options, &snapshot, error) != 0) return -1;
    *block = snapshot.block;
    *path = snapshot.path;
    return 0;
}

static HANDLE launchStandard(int index, bool inherit) {
    static const DWORD streams[WL_STREAMS] = {STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE};
    HANDLE handle = inherit ? btrc_wos_parent_stream(streams[index], index != WL_INPUT)
        : btrc_wos_null(index != WL_INPUT);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static HANDLE launchEvent(OVERLAPPED *operation) {
    operation->hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    return operation->hEvent;
}

static int launchJobLimits(HANDLE job, bool kill_on_close, void *error) {
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    if (kill_on_close) limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    return SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))
        ? 0 : launchFail(error, WL_JOB);
}

static HANDLE launchJob(void *error) {
    HANDLE job = CreateJobObjectW(NULL, NULL);
    if (job == NULL) launchFail(error, WL_JOB);
    else if (launchJobLimits(job, true, error) != 0) btrc_wos_close(&job);
    return job;
}

static int launchEndJob(HANDLE job, void *error) {
    return launchJobLimits(job, false, error);
}

static int launchSpawn(WosLaunch *owner, WosPlan *plan, bool set_directory, void *error) {
    PROCESS_INFORMATION process = {0};
    if (btrc_wos_spawn(plan->application, plan->command, plan->environment,
            set_directory ? plan->directory : NULL, plan->handles[WL_INPUT],
            plan->handles[WL_OUTPUT], plan->handles[WL_ERRORS], &process, error) != 0) return -1;
    owner->process = process.hProcess;
    plan->thread = process.hThread;
    return 0;
}

static int launchPoll(HANDLE process, DWORD duration) {
    DWORD state = WaitForSingleObject(process, duration);
    return state == WAIT_OBJECT_0 ? 1 : state == WAIT_TIMEOUT ? 0 : -1;
}

static bool launchExitCode(HANDLE process, unsigned int *code) {
    DWORD value = 0;
    if (!GetExitCodeProcess(process, &value)) return false;
    *code = (unsigned int)value;
    return true;
}

static int launchWaitAny(HANDLE *handles, int count, DWORD duration) {
    DWORD result = WaitForMultipleObjects((DWORD)count, handles, FALSE, duration);
    if (result == WAIT_TIMEOUT) return -1;
    return result < WAIT_OBJECT_0 + (DWORD)count ? (int)(result - WAIT_OBJECT_0) : -2;
}

static void launchCancel(HANDLE server, OVERLAPPED *operation) {
    DWORD transferred = 0;
    CancelIoEx(server, operation);
    GetOverlappedResult(server, operation, &transferred, TRUE);
}

static bool launchPipeEnd(DWORD failure) {
    return failure == ERROR_BROKEN_PIPE || failure == ERROR_NO_DATA || failure == ERROR_HANDLE_EOF;
}

static int launchIssue(HANDLE server, OVERLAPPED *operation, bool reading, unsigned char *bytes, DWORD size) {
    ResetEvent(operation->hEvent);
    DWORD transferred = 0;
    BOOL done = reading ? ReadFile(server, bytes, size, &transferred, operation)
                        : WriteFile(server, bytes, size, &transferred, operation);
    if (done) return 1;
    DWORD failure = GetLastError();
    if (failure == ERROR_IO_PENDING) return 1;
    return launchPipeEnd(failure) ? 0 : -1;
}

static int launchTransferred(HANDLE server, OVERLAPPED *operation) {
    DWORD transferred = 0;
    if (GetOverlappedResult(server, operation, &transferred, FALSE)) return (int)transferred;
    DWORD failure = GetLastError();
    if (failure == ERROR_IO_INCOMPLETE) return WL_IO_PENDING;
    return launchPipeEnd(failure) ? WL_IO_EOF : WL_IO_FAILED;
}

int __btrc_windows_launch(const __btrc_windows_launch_options_t *options,
        __btrc_windows_launch_owner_t **out, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    if (options == NULL || out == NULL) return launchFail(error, WL_BAD_ARGUMENT);
    if (btrc_wos_validate_options(options, error) != 0) return -1;
    __btrc_windows_launch_owner_t *owner = calloc(1, sizeof(*owner));
    if (owner == NULL) return launchFail(error, WL_ALLOCATION);
    for (int i = 0; i < WL_STREAMS; ++i) owner->launch.streams[i].operation = &owner->operations[i];
    int status = launchStart(&owner->launch, options, options->executable_utf8,
        options->argv_utf8, options->argc, options->cwd_utf8, options->stdin_mode, options->stdout_mode,
        options->stderr_mode, options->stdin_bytes, options->stdin_size, options->stdout_limit, options->stderr_limit, error);
    if (status == 0) *out = owner;
    else free(owner);
    return status;
}

int __btrc_windows_launch_wait(__btrc_windows_launch_owner_t *owner,
        uint32_t wait_mode, uint64_t timeout_ms, __btrc_windows_launch_result_t *result,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL || result == NULL || !launchWaitValid(wait_mode, timeout_ms))
        return launchFail(error, WL_BAD_ARGUMENT);
    LaunchOutcome outcome = launchAwait(&owner->launch, wait_mode, timeout_ms, error);
    *result = (__btrc_windows_launch_result_t) {
        .state = outcome.state, .native_exit_code = outcome.exitCode, .has_exit_code = outcome.hasExit,
        .timed_out = outcome.timedOut, .capture_exceeded = outcome.exceeded, .capture_failed = outcome.failed,
        .stdout_bytes_seen = outcome.outputSeen, .stderr_bytes_seen = outcome.errorsSeen,
        .stdout_bytes_retained = outcome.outputSize, .stderr_bytes_retained = outcome.errorsSize
    };
    return outcome.status;
}

int __btrc_windows_launch_copy_output(__btrc_windows_launch_owner_t *owner,
        uint32_t stream, unsigned char *buffer, size_t capacity, size_t *written) {
    return launchCopy(owner == NULL ? NULL : &owner->launch, stream, buffer, capacity, written);
}

int __btrc_windows_launch_terminate(__btrc_windows_launch_owner_t *owner,
        uint32_t exit_code, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL) return launchFail(error, WL_BAD_ARGUMENT);
    return launchTerminate(&owner->launch, exit_code, error);
}

int __btrc_windows_launch_close(__btrc_windows_launch_owner_t **slot,
        uint64_t timeout_ms, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (slot == NULL || *slot == NULL) return 0;
    __btrc_windows_launch_owner_t *owner = *slot;
    if (launchClose(&owner->launch, timeout_ms, error) != 0) {
        if (error != NULL) error->ownership_state = 1;
        return -1;
    }
    free(owner);
    *slot = NULL;
    return 0;
}

/* ---- Supervisor preparation -------------------------------------------- */

static LaunchWord launchWord(btrc_daemon_text view) {
    LaunchWord word = { view.data, view.size };
    return word;
}

static char *launchNextText(btrc_daemon_reader *reader, void *error) {
    return launchCopyText(launchWord(btrc_daemon_read_text(reader)), error);
}

static int launchPackEnvironment(void *raw, unsigned short **entries, size_t count,
        const unsigned short **path, void *error) {
    LaunchCommand *command = raw;
    struct BtrcWindowsEnvironment environment = {0};
    int reason = wos_snapshot_environment(entries, count, L"PATH", &environment);
    if (btrc_wos_environment_result(reason, BTRC_WOS_STAGE_ENVIRONMENT, error) != 0) return -1;
    command->environment = environment.block;
    command->units = environment.units;
    *path = environment.path;
    return 0;
}

int __btrc_windows_supervisor_prepare(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL) return launchFail(error, WL_BAD_ARGUMENT);
    const btrc_daemon_frame *frame = &owner->startup.frame;
    btrc_daemon_reader environment = {frame->environment.encoded.data, frame->environment.encoded.size, 1};
    btrc_daemon_reader arguments = {frame->arguments.encoded.data, frame->arguments.encoded.size, 1};
    LaunchService service = {
        launchWord(frame->name), launchWord(frame->control_path), launchWord(frame->log_path),
        launchWord(frame->cwd), launchWord(frame->executable), &arguments, frame->arguments.count,
        &environment, frame->environment.count
    };
    return launchPrepared(owner, &owner->command, &service, &owner->managed, &owner->diagnostics,
        &owner->handshake, owner->deadline, owner->closing != 0, &owner->poisoned, error);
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

static bool launchDuplicateLog(HANDLE log, HANDLE *copy) {
    return DuplicateHandle(GetCurrentProcess(), log, GetCurrentProcess(), copy, 0, FALSE, DUPLICATE_SAME_ACCESS) != 0;
}

static int launchOpenLog(HANDLE copy) {
    return _open_osfhandle((intptr_t)copy, _O_APPEND | _O_BINARY);
}

static int launchReleaseFile(__btrc_windows_supervisor_owner *owner, bool record, void *error) {
    return __btrc_windows_daemon_file_close(record ? &owner->record : &owner->log, error);
}

static int bootstrapReleaseService(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    return launchReleaseService(owner, &owner->diagnostics, &owner->managed, &owner->command,
        &owner->poisoned, error);
}

static int btrc_wos_supervisor_invalid(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_fail(error, BTRC_WOS_STAGE_VALIDATION, BTRC_WOS_DOMAIN_VALIDATION, BTRC_WOS_REASON_ARGUMENT);
    if (error != NULL && owner != NULL) error->ownership_state = owner->poisoned ? 2 : 1;
    return -1;
}

static void launchPreferError(void *error, const void *cleanup) {
    if (error != NULL) *(__btrc_windows_launch_error_t *)error = *(const __btrc_windows_launch_error_t *)cleanup;
}

static int launchManagedRelease(void *raw, HANDLE *handle, int reason, void *error) {
    if (*handle == NULL) return 0;
    if (!CloseHandle(*handle)) {
        DWORD code = GetLastError();
        ((__btrc_windows_supervisor_owner *)raw)->poisoned = 1;
        btrc_wos_clear(error);
        storageOwnership(error, 2);
        return btrc_wos_fail(error, launchStage(reason), BTRC_WOS_DOMAIN_WIN32, code);
    }
    *handle = NULL;
    return 0;
}

static int launchAssignProcess(WosManaged *child, PROCESS_INFORMATION *info, void *error) {
    return launchManagedAssign(child, info->hProcess, info->hThread, error);
}

static HANDLE launchLogHandle(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error) {
    btrc_daemon_text path = owner->startup.frame.log_path;
    if (__btrc_windows_daemon_log_open(path.data, path.size, &owner->log, error) == 0)
        return storageOwner(owner->log)->handle;
    if (owner->log != NULL || (error != NULL && error->ownership_state == 2)) owner->poisoned = 1;
    return NULL;
}

static int launchJobActive(HANDLE job) {
    JOBOBJECT_BASIC_ACCOUNTING_INFORMATION accounting = {0};
    if (!QueryInformationJobObject(job, JobObjectBasicAccountingInformation,
            &accounting, sizeof(accounting), NULL)) return -1;
    return accounting.ActiveProcesses != 0;
}

static int bootstrapStopService(__btrc_windows_supervisor_owner *owner,
        uint64_t deadline, __btrc_windows_launch_error_t *error) {
    int status = launchManagedClose(&owner->managed, owner, deadline, error);
    if (status != 0 && error != NULL) error->ownership_state = owner->poisoned ? 2 : 1;
    return status;
}

static int btrc_wos_supervisor_can_manage(__btrc_windows_supervisor_owner *owner) {
    return owner != NULL && !owner->closing && !owner->poisoned
        && btrc_daemon_handshake_can_run(&owner->handshake) && owner->log != NULL;
}

int __btrc_windows_supervisor_spawn_managed(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (!btrc_wos_supervisor_can_manage(owner)) return btrc_wos_supervisor_invalid(owner, error);
    __btrc_windows_launch_error_t termination = {0};
    PROCESS_INFORMATION process = {0};
    int status = launchRestart(owner, &owner->managed, &owner->command, GetStdHandle(STD_INPUT_HANDLE),
        storageOwner(owner->log)->handle, owner->inherited, &process, &owner->poisoned, error, &termination);
    if (status != 0) storageOwnership(error, owner->poisoned ? 2 : 1);
    return status;
}

int __btrc_windows_supervisor_poll_managed(__btrc_windows_supervisor_owner *owner,
        uint32_t *running, uint32_t *native_exit_code, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (running != NULL) *running = 0;
    if (native_exit_code != NULL) *native_exit_code = 0;
    if (!btrc_wos_supervisor_can_manage(owner) || running == NULL || native_exit_code == NULL
            || !owner->managed.started) return btrc_wos_supervisor_invalid(owner, error);
    if (launchManagedReap(&owner->managed, owner, running, error) != 0) {
        if (error != NULL) error->ownership_state = owner->poisoned ? 2 : 1;
        return -1;
    }
    if (!*running) *native_exit_code = owner->managed.exitCode;
    return 0;
}

int __btrc_windows_supervisor_terminate_managed(__btrc_windows_supervisor_owner *owner,
        uint32_t exit_code, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (!btrc_wos_supervisor_can_manage(owner)) return btrc_wos_supervisor_invalid(owner, error);
    int status = launchManagedStop(&owner->managed, exit_code, error);
    if (status != 0 && error != NULL) error->ownership_state = owner->poisoned ? 2 : 1;
    return status;
}

int __btrc_windows_supervisor_ready_wait_commit(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (owner == NULL) return launchFail(error, WL_BAD_ARGUMENT);
    btrc_daemon_frame ready;
    btrc_wos_bootstrap_message commit = {0};
    __btrc_windows_launch_error_t cleanup = {0};
    return bootstrapReady(owner, &owner->handshake, owner->closing != 0, &owner->poisoned,
        &ready, &commit, error, &cleanup);
}

static int bootstrapOpenRecord(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error) {
    if (__btrc_windows_daemon_record_open(owner->startup.frame.control_path.data,
            owner->startup.frame.control_path.size, owner->handshake.token,
            owner->handshake.supervisor_pid, &owner->record, error) == 0) return 0;
    /* A retained record signals ambiguous cleanup even without diagnostics. */
    return owner->record == NULL ? 1 : 2;
}

static int bootstrapReply(__btrc_windows_supervisor_owner *owner, const btrc_daemon_frame *frame,
        __btrc_windows_launch_error_t *error) {
    return btrc_wos_bootstrap_send_signal(owner->reply, &owner->handshake, frame, owner->deadline, error);
}

static int bootstrapCloseRecord(__btrc_windows_supervisor_owner *owner, __btrc_windows_launch_error_t *error) {
    return __btrc_windows_daemon_file_close(&owner->record, error);
}

static void bootstrapForget(__btrc_windows_supervisor_owner *owner) {
    btrc_wos_bootstrap_message_release(&owner->startup);
    SecureZeroMemory(owner->handshake.token, sizeof(owner->handshake.token));
}

int __btrc_windows_supervisor_ack(__btrc_windows_supervisor_owner *owner,
        uint32_t *ack_delivered, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (ack_delivered != NULL) *ack_delivered = 0;
    if (owner == NULL) return bootstrapRefuse(error, BOOT_INVALID);
    btrc_daemon_frame ack;
    __btrc_windows_launch_error_t cleanup = {0};
    return bootstrapAck(owner, &owner->handshake, owner->closing != 0, &owner->poisoned, owner->deadline,
        &ack, sizeof(ack), ack_delivered, error, &cleanup);
}

/* ---- Launcher process and temporary containment ownership -------------- */

/* Keep one canonical INIT buffer as the owner of all caller strings. The
 * exposed init views can be copied to bind the child's lifetime after launch;
 * neither that copy nor later mutations of the caller can alter the snapshot. */
struct btrc_wos_startup_snapshot {
    BootstrapSnapshot source;
    btrc_daemon_init init;
};

void btrc_wos_startup_snapshot_close(btrc_wos_startup_snapshot **slot) {
    if (slot == NULL || *slot == NULL) return;
    btrc_wos_startup_snapshot *owner = *slot;
    bootstrapDestroySnapshot(&owner->source);
    SecureZeroMemory(owner, sizeof(*owner));
    free(owner);
    *slot = NULL;
}

const btrc_daemon_init *btrc_wos_startup_snapshot_get(const btrc_wos_startup_snapshot *owner) {
    return owner == NULL ? NULL : &owner->init;
}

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

static int bootstrapEnvironment(const void *options, unsigned short **block, size_t *units,
        size_t *count, void *error) {
    struct BtrcWindowsEnvironment snapshot = {0};
    int status = btrc_wos_environment_build(options, &snapshot, error);
    *block = snapshot.block;
    *units = snapshot.units;
    *count = snapshot.count;
    return status;
}

int btrc_wos_startup_snapshot_open(const __btrc_windows_launch_options_t *command,
        const btrc_daemon_init *startup, btrc_wos_startup_snapshot **out,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    if (out == NULL || command == NULL || startup == NULL) return bootstrapRefuse(error, BOOT_INVALID);
    if (bootstrapCheckCommand(command, command->argc, command->override_count, command->unset_count,
            BTRC_DAEMON_MAX_ITEMS, error) != 0) return -1;
    btrc_wos_startup_snapshot *owner = calloc(1, sizeof(*owner));
    if (owner == NULL) return bootstrapRefuse(error, BOOT_NO_MEMORY);
    owner->init = *startup;
    btrc_daemon_frame frame;
    int status = bootstrapSnapshot(&owner->source, &owner->init, &frame, command, command->cwd_utf8,
        command->executable_utf8, command->argv_utf8, command->argc, BTRC_DAEMON_MAX_ITEMS, error);
    SecureZeroMemory(&frame, sizeof(frame));
    if (status != 0) btrc_wos_startup_snapshot_close(&owner);
    *out = owner;
    return status;
}

struct btrc_wos_transfer {
    WosTransfer state;
    btrc_wos_bootstrap_pipe *request, *reply, *child_request, *child_reply;
};

static int transferFault(void *raw, int reason, uint32_t code, uint32_t ownership) {
    __btrc_windows_launch_error_t *error = raw;
    uint32_t stage = BTRC_WOS_STAGE_WAIT, domain = BTRC_WOS_DOMAIN_WIN32;
    switch (reason) {
        case WT_INVALID:
            stage = BTRC_WOS_STAGE_VALIDATION;
            domain = BTRC_WOS_DOMAIN_REFUSAL;
            code = ERROR_INVALID_STATE;
            break;
        case WT_CLOSE:
            btrc_wos_clear(error);
            stage = BTRC_WOS_STAGE_CREATE;
            break;
        case WT_TERMINATE: stage = BTRC_WOS_STAGE_TERMINATE; break;
        case WT_TIMEOUT: code = ERROR_TIMEOUT; break;
        case WT_RESUME: stage = BTRC_WOS_STAGE_RESUME; break;
        case WT_JOB: stage = BTRC_WOS_STAGE_JOB; break;
    }
    storageOwnership(error, ownership);
    return btrc_wos_fail(error, stage, domain, code);
}

static bool transferCommitJob(void *job) {
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    if (!QueryInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits), NULL))
        return false;
    limits.BasicLimitInformation.LimitFlags &= ~JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    return SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)) != 0;
}

static int transferClosePipe(void *raw, int index, uint64_t deadline, void *error) {
    btrc_wos_transfer *owner = raw;
    btrc_wos_bootstrap_pipe **pipes[] = { &owner->child_request, &owner->child_reply, &owner->request, &owner->reply };
    __btrc_windows_launch_error_t cleanup;
    if (btrc_wos_bootstrap_close(pipes[index], deadline, &cleanup) == 0) return 0;
    if (error != NULL) *(__btrc_windows_launch_error_t *)error = cleanup;
    return cleanup.ownership_state == 2 ? 2 : 1;
}

static bool transferInherit(void *handle, void **output) {
    return DuplicateHandle(GetCurrentProcess(), handle, GetCurrentProcess(), output, 0, TRUE, DUPLICATE_SAME_ACCESS) != 0;
}

static int transferInJob(void *process) {
    BOOL inherited = FALSE;
    if (!IsProcessInJob(process, NULL, &inherited)) return -1;
    return inherited != FALSE;
}

static int transferSpawn(WosTransfer *state, const unsigned short *image, unsigned short *command,
        size_t capacity, bool breakaway, uint32_t *pid, void *raw) {
    __btrc_windows_launch_error_t *error = raw;
    if (!wos_bootstrap_command(command, capacity, image, BTRC_WOS_BOOTSTRAP_SUFFIX,
            (uintptr_t)state->inherited[WT_REQUEST], (uintptr_t)state->inherited[WT_REPLY]))
        return transferInvalid(state, error);
    PROCESS_INFORMATION process = {0};
    int status = btrc_wos_create_suspended(image, command, NULL, NULL, state->inherited, WT_INHERITED,
        DETACHED_PROCESS | (breakaway ? CREATE_BREAKAWAY_FROM_JOB : 0), &process, error);
    state->process = process.hProcess;
    state->thread = process.hThread;
    *pid = process.dwProcessId;
    if (status != 0 && breakaway && state->process == NULL && state->thread == NULL
            && error->domain == BTRC_WOS_DOMAIN_WIN32 && error->native_code == ERROR_ACCESS_DENIED) {
        btrc_wos_clear(error);
        return 1;
    }
    return status;
}

int btrc_wos_transfer_close(btrc_wos_transfer **slot, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (slot == NULL || *slot == NULL) return 0;
    btrc_wos_transfer *owner = *slot;
    if (transferClose(&owner->state, owner, deadline, error) != 0) {
        storageOwnership(error, owner->state.poisoned ? 2 : 1);
        return -1;
    }
    free(owner);
    *slot = NULL;
    return 0;
}

/* Match the still-suspended child's actual image to the held, hashed file.
 * Filename equality alone would not establish identity after path replacement. */
static int transferImage(WosTransfer *owner, void *verified, void *error) {
    wchar_t *path = calloc(32768, sizeof(*path));
    if (path == NULL)
        return btrc_wos_fail(error, BTRC_WOS_STAGE_ALLOCATION, BTRC_WOS_DOMAIN_WIN32, ERROR_NOT_ENOUGH_MEMORY);
    DWORD units = 32768;
    if (!QueryFullProcessImageNameW(owner->process, 0, path, &units)) {
        DWORD failure = GetLastError(); free(path);
        return btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_WIN32, failure);
    }
    owner->observedImage = CreateFileW(path, FILE_READ_ATTRIBUTES, FILE_SHARE_READ,
        NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    DWORD failure = GetLastError();
    free(path);
    if (owner->observedImage == INVALID_HANDLE_VALUE) {
        owner->observedImage = NULL;
        return btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_WIN32, failure);
    }
    long long expected[BTRC_WIN_FIELD_COUNT], actual[BTRC_WIN_FIELD_COUNT];
    int status = btrcWinDescribeHandle(verified, expected);
    if (status == 0) status = btrcWinDescribeHandle(owner->observedImage, actual);
    if (status != 0) return btrc_wos_daemon_file_error(error, status, 0);
    if (expected[BTRC_WIN_FIELD_KIND] != BTRC_WIN_KIND_REGULAR
            || actual[BTRC_WIN_FIELD_KIND] != BTRC_WIN_KIND_REGULAR
            || expected[BTRC_WIN_FIELD_DELETE_PENDING] || actual[BTRC_WIN_FIELD_DELETE_PENDING]
            || !storageSameIdentity(expected, actual))
        return btrc_wos_fail(error, BTRC_WOS_STAGE_REFUSED, BTRC_WOS_DOMAIN_REFUSAL, ERROR_FILE_INVALID);
    return transferDrop(owner, &owner->observedImage, error);
}

static WosTransfer *transferAllocate(void **slot) {
    btrc_wos_transfer *owner = calloc(1, sizeof(*owner));
    *slot = owner;
    return owner == NULL ? NULL : &owner->state;
}

static void *transferAbort(void *raw, uint64_t deadline, __btrc_windows_launch_error_t *error) {
    btrc_wos_transfer *owner = raw;
    __btrc_windows_launch_error_t cleanup;
    if (btrc_wos_transfer_close(&owner, deadline, &cleanup) != 0)
        error->ownership_state = cleanup.ownership_state;
    return owner;
}

static HANDLE transferChannel(btrc_wos_transfer *owner, const unsigned char *nonce, bool request,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_bootstrap_pipe **reader = request ? &owner->child_request : &owner->reply;
    btrc_wos_bootstrap_pipe **writer = request ? &owner->request : &owner->child_reply;
    if (btrc_wos_bootstrap_pair(nonce, reader, writer, error) != 0) return NULL;
    return (request ? *reader : *writer)->handle;
}

int btrc_wos_transfer_open(const uint16_t *image_path, void *verified_image,
        const unsigned char nonces[32], uint64_t deadline, btrc_wos_transfer **out,
        uint32_t *pid, uint32_t *lifetime, __btrc_windows_launch_error_t *error) {
    __btrc_windows_launch_error_t local_error;
    if (error == NULL) error = &local_error;
    btrc_wos_clear(error);
    void *owner = NULL;
    int status = transferOpen(image_path, BTRC_WOS_COMMAND_LINE_UNITS,
        verified_image == INVALID_HANDLE_VALUE ? NULL : verified_image,
        nonces, deadline, out == NULL ? NULL : &owner, pid, lifetime, error);
    if (out != NULL) *out = owner;
    return status;
}

int btrc_wos_transfer_resume(btrc_wos_transfer *owner, __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return transferResume(owner == NULL ? NULL : &owner->state,
        owner != NULL && owner->child_request == NULL && owner->child_reply == NULL, error);
}

btrc_wos_bootstrap_pipe *btrc_wos_transfer_request(btrc_wos_transfer *owner) {
    return owner == NULL || owner->state.poisoned ? NULL : owner->request;
}

btrc_wos_bootstrap_pipe *btrc_wos_transfer_reply(btrc_wos_transfer *owner) {
    return owner == NULL || owner->state.poisoned ? NULL : owner->reply;
}

int btrc_wos_transfer_begin_commit(btrc_wos_transfer *owner, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    return transferCommit(owner == NULL ? NULL : &owner->state, deadline, error);
}

#else

static int btrc_wos_daemon_unsupported(const __btrc_windows_daemon_file_owner *owner,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (error != NULL && owner != NULL) error->ownership_state = 1;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_daemon_directory_open(const unsigned char *path, size_t size,
        uint32_t create, __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    (void)path; (void)size; (void)create;
    if (out != NULL) *out = NULL;
    return btrc_wos_daemon_unsupported(NULL, error);
}

int __btrc_windows_daemon_directory_path(__btrc_windows_daemon_file_owner *directory,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_launch_error_t *error) {
    (void)buffer; (void)capacity;
    if (required_bytes != NULL) *required_bytes = 0;
    return btrc_wos_daemon_unsupported(directory, error);
}

int __btrc_windows_daemon_directory_next(__btrc_windows_daemon_file_owner *directory, uint32_t restart,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_daemon_directory_entry *entry, __btrc_windows_launch_error_t *error) {
    (void)restart; (void)buffer; (void)capacity;
    if (required_bytes != NULL) *required_bytes = 0;
    if (entry != NULL) memset(entry, 0, sizeof(*entry));
    return btrc_wos_daemon_unsupported(directory, error);
}

int __btrc_windows_daemon_control_open(const unsigned char *path, size_t size, uint32_t access,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    (void)path; (void)size; (void)access;
    if (out != NULL) *out = NULL;
    return btrc_wos_daemon_unsupported(NULL, error);
}

int __btrc_windows_daemon_control_open_at(__btrc_windows_daemon_file_owner *directory,
        const unsigned char *name, size_t size, uint32_t access,
        const __btrc_windows_daemon_directory_entry *expected,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    (void)directory; (void)name; (void)size; (void)access; (void)expected;
    if (out != NULL) *out = NULL;
    return btrc_wos_daemon_unsupported(NULL, error);
}

int __btrc_windows_daemon_file_read(__btrc_windows_daemon_file_owner *file, uint64_t offset,
        unsigned char *buffer, size_t capacity, size_t *transferred,
        __btrc_windows_launch_error_t *error) {
    (void)offset; (void)buffer; (void)capacity;
    if (transferred != NULL) *transferred = 0;
    return btrc_wos_daemon_unsupported(file, error);
}

int __btrc_windows_daemon_file_identity(__btrc_windows_daemon_file_owner *file,
        __btrc_windows_daemon_directory_entry *identity, __btrc_windows_launch_error_t *error) {
    if (identity != NULL) memset(identity, 0, sizeof(*identity));
    return btrc_wos_daemon_unsupported(file, error);
}

int __btrc_windows_daemon_file_write(__btrc_windows_daemon_file_owner *file, uint64_t offset,
        const unsigned char *buffer, size_t size, size_t *transferred,
        __btrc_windows_launch_error_t *error) {
    (void)offset; (void)buffer; (void)size;
    if (transferred != NULL) *transferred = 0;
    return btrc_wos_daemon_unsupported(file, error);
}

int __btrc_windows_daemon_file_flush(__btrc_windows_daemon_file_owner *file,
        __btrc_windows_launch_error_t *error) {
    return btrc_wos_daemon_unsupported(file, error);
}

int __btrc_windows_daemon_file_dispose(__btrc_windows_daemon_file_owner *file, uint32_t *state,
        __btrc_windows_launch_error_t *error) {
    if (state != NULL) *state = 0;
    return btrc_wos_daemon_unsupported(file, error);
}

int __btrc_windows_daemon_log_open(const unsigned char *path, size_t size,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    (void)path; (void)size;
    if (out != NULL) *out = NULL;
    return btrc_wos_daemon_unsupported(NULL, error);
}

int __btrc_windows_daemon_record_open(const unsigned char *path, size_t size,
        const unsigned char token[16], uint32_t supervisor_pid,
        __btrc_windows_daemon_file_owner **out, __btrc_windows_launch_error_t *error) {
    (void)path; (void)size; (void)token; (void)supervisor_pid;
    if (out != NULL) *out = NULL;
    return btrc_wos_daemon_unsupported(NULL, error);
}

int __btrc_windows_daemon_file_close(__btrc_windows_daemon_file_owner **file,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_clear(error);
    if (file == NULL || *file == NULL) return 0;
    return btrc_wos_daemon_unsupported(*file, error);
}

int btrc_wos_startup_snapshot_open(const __btrc_windows_launch_options_t *command,
        const btrc_daemon_init *startup, btrc_wos_startup_snapshot **out,
        __btrc_windows_launch_error_t *error) {
    (void)command; (void)startup;
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

const btrc_daemon_init *btrc_wos_startup_snapshot_get(const btrc_wos_startup_snapshot *owner) {
    (void)owner;
    return NULL;
}

void btrc_wos_startup_snapshot_close(btrc_wos_startup_snapshot **owner) {
    if (owner != NULL) *owner = NULL;
}

int btrc_wos_transfer_open(const uint16_t *image_path, void *verified_image,
        const unsigned char nonces[32], uint64_t deadline, btrc_wos_transfer **out,
        uint32_t *pid, uint32_t *lifetime, __btrc_windows_launch_error_t *error) {
    (void)image_path; (void)verified_image; (void)nonces; (void)deadline;
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    if (pid != NULL) *pid = 0;
    if (lifetime != NULL) *lifetime = 0;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int btrc_wos_transfer_resume(btrc_wos_transfer *owner, __btrc_windows_launch_error_t *error) {
    (void)owner;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

btrc_wos_bootstrap_pipe *btrc_wos_transfer_request(btrc_wos_transfer *owner) {
    (void)owner;
    return NULL;
}

btrc_wos_bootstrap_pipe *btrc_wos_transfer_reply(btrc_wos_transfer *owner) {
    (void)owner;
    return NULL;
}

int btrc_wos_transfer_begin_commit(btrc_wos_transfer *owner, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    (void)owner; (void)deadline;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int btrc_wos_transfer_close(btrc_wos_transfer **owner, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    (void)deadline;
    btrc_wos_clear(error);
    if (owner != NULL) *owner = NULL;
    return 0;
}

int __btrc_windows_supervisor_spawn_managed(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    (void)owner;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_poll_managed(__btrc_windows_supervisor_owner *owner,
        uint32_t *running, uint32_t *native_exit_code, __btrc_windows_launch_error_t *error) {
    (void)owner;
    if (running != NULL) *running = 0;
    if (native_exit_code != NULL) *native_exit_code = 0;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_terminate_managed(__btrc_windows_supervisor_owner *owner,
        uint32_t exit_code, __btrc_windows_launch_error_t *error) {
    (void)owner; (void)exit_code;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_ready_wait_commit(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    (void)owner;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_ack(__btrc_windows_supervisor_owner *owner,
        uint32_t *ack_delivered, __btrc_windows_launch_error_t *error) {
    (void)owner;
    if (ack_delivered != NULL) *ack_delivered = 0;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_prepare(__btrc_windows_supervisor_owner *owner,
        __btrc_windows_launch_error_t *error) {
    (void)owner;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_accept(uint64_t startup_timeout_ms,
        __btrc_windows_supervisor_owner **out, __btrc_windows_launch_error_t *error) {
    (void)startup_timeout_ms;
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_copy_startup(__btrc_windows_supervisor_owner *owner,
        unsigned char *buffer, size_t capacity, size_t *required_bytes,
        __btrc_windows_launch_error_t *error) {
    (void)owner; (void)buffer; (void)capacity;
    btrc_wos_clear(error);
    if (required_bytes != NULL) *required_bytes = 0;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_supervisor_close(__btrc_windows_supervisor_owner **owner,
        uint64_t timeout_ms, __btrc_windows_launch_error_t *error) {
    (void)timeout_ms;
    btrc_wos_clear(error);
    if (owner != NULL) *owner = NULL;
    return 0;
}

/* Off Windows the launch seam exists only so a retained helper still links;
 * every entry reports an unsupported host. */
struct __btrc_windows_launch_owner_t {
    int unused;
};

int __btrc_windows_launch(const __btrc_windows_launch_options_t *options,
        __btrc_windows_launch_owner_t **out, __btrc_windows_launch_error_t *error) {
    (void)options;
    btrc_wos_clear(error);
    if (out != NULL) *out = NULL;
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_launch_wait(__btrc_windows_launch_owner_t *launch,
        uint32_t wait_mode, uint64_t timeout_ms,
        __btrc_windows_launch_result_t *result,
        __btrc_windows_launch_error_t *error) {
    (void)launch;
    (void)wait_mode;
    (void)timeout_ms;
    btrc_wos_clear(error);
    if (result != NULL) memset(result, 0, sizeof(*result));
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_launch_copy_output(__btrc_windows_launch_owner_t *launch,
        uint32_t stream, unsigned char *buffer, size_t capacity, size_t *written) {
    (void)launch;
    (void)stream;
    (void)buffer;
    (void)capacity;
    if (written != NULL) *written = 0;
    return -1;
}

int __btrc_windows_launch_terminate(__btrc_windows_launch_owner_t *launch,
        uint32_t exit_code, __btrc_windows_launch_error_t *error) {
    (void)launch;
    (void)exit_code;
    btrc_wos_clear(error);
    return btrc_wos_fail(error, BTRC_WOS_STAGE_UNSUPPORTED, BTRC_WOS_DOMAIN_REFUSAL, 0);
}

int __btrc_windows_launch_close(__btrc_windows_launch_owner_t **launch,
        uint64_t timeout_ms, __btrc_windows_launch_error_t *error) {
    (void)timeout_ms;
    btrc_wos_clear(error);
    if (launch != NULL) *launch = NULL;
    return 0;
}

#endif

#include "windows_os_services.h"
