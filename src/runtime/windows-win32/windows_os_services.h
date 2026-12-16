/* Windows OS service entry points compiled into windows_os.c.
 *
 * FileSystem/FileIdentity wrappers forward to windows_filesystem.h and
 * windows_file_identity.h; Platform, Locale, PipeProcess and BackgroundProcess
 * live here so every Win32 SDK include stays inside windows_os.c and emitted
 * user C remains SDK-free (docs/design/windows-os-services.md). */
#ifndef BTRC_WINDOWS_OS_SERVICES_H
#define BTRC_WINDOWS_OS_SERVICES_H

#if defined(_WIN32)
#include <ctype.h>
#include <direct.h>
#include <errno.h>
#include <sys/stat.h>
#include <wctype.h>
#include <winnls.h>

/* --- FileSystem and FileIdentity --- */

static int winStatusError(int status) {
    switch (status) {
        case ERROR_FILE_NOT_FOUND:
        case ERROR_PATH_NOT_FOUND:
        case ERROR_INVALID_DRIVE:
            return ENOENT;
        case ERROR_ACCESS_DENIED:
        case ERROR_SHARING_VIOLATION:
        case ERROR_LOCK_VIOLATION:
        case ERROR_WRITE_PROTECT:
            return EACCES;
        case ERROR_ALREADY_EXISTS:
        case ERROR_FILE_EXISTS:
            return EEXIST;
        case ERROR_DIRECTORY:
            return ENOTDIR;
        case ERROR_DIR_NOT_EMPTY:
            return ENOTEMPTY;
        case ERROR_NOT_ENOUGH_MEMORY:
        case ERROR_OUTOFMEMORY:
            return ENOMEM;
        default:
            return EINVAL;
    }
}

static int winOpenRelative(void *parent, const char *name, bool removing, void **child) {
    return btrcWinOpenAt(parent, name, removing ? BTRC_WIN_PURPOSE_REMOVE : BTRC_WIN_PURPOSE_LIST,
        0, removing ? BTRC_WIN_SHAPE_ANY : BTRC_WIN_SHAPE_DIRECTORY, NULL, child);
}

static HANDLE winNewFile(const unsigned short *path) {
    HANDLE file = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_NEW,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static HANDLE winFollowFile(const unsigned short *path) {
    HANDLE file = CreateFileW(path, FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
        OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static int winCrtStat(const char *path, const unsigned short *wide,
        int *mode, long long *size, long long *modified) {
    struct _stat64 st;
    errno = 0;
    if ((wide ? _wstat64(wide, &st) : _stat64(path, &st)) != 0) return errno ? errno : EINVAL;
    *mode = (int)st.st_mode;
    *size = (long long)st.st_size;
    *modified = (long long)st.st_mtime;
    return 0;
}

int __btrc_win_describe_stream(FILE *handle, long long *fields) {
    return btrcWinDescribeStream(handle, fields);
}

int __btrc_win_fs_check_private(void *handle, int require_protected) {
    return btrcWinCheckPrivate(handle, require_protected);
}

int __btrc_win_fs_close(void *handle) {
    return btrcWinClose(handle);
}

int __btrc_win_fs_create_symlink(const char *target, const char *link) {
    return btrcWinCreateSymlink(target, link);
}

int __btrc_win_fs_delete(void *handle, int ignore_read_only) {
    return btrcWinDelete(handle, ignore_read_only);
}

int __btrc_win_fs_describe_handle(void *handle, long long *fields) {
    return btrcWinDescribeHandle(handle, fields);
}

void __btrc_win_fs_directory_close(void *cursor) {
    btrcWinDirectoryClose(cursor);
}

int __btrc_win_fs_directory_next(void *cursor, char **name) {
    return btrcWinDirectoryNext(cursor, name);
}

void *__btrc_win_fs_directory_open(void *directory) {
    return btrcWinDirectoryOpen(directory);
}

int __btrc_win_fs_duplicate(void *handle, void **copy) {
    return btrcWinDuplicate(handle, copy);
}

int __btrc_win_fs_flush(void *handle) {
    return btrcWinFlush(handle);
}

/* MS-FSA 2.1.5.7, product note 80: on non-NTFS Windows file systems a
 * directory flush can return success without persisting the directory. */
int __btrc_win_fs_flush_directory(void *handle) {
    wchar_t filesystem[MAX_PATH + 1];
    if (!GetVolumeInformationByHandleW(handle, NULL, 0, NULL, NULL, NULL, filesystem, MAX_PATH + 1))
        return (int)GetLastError();
    if (CompareStringOrdinal(filesystem, -1, L"NTFS", -1, TRUE) != CSTR_EQUAL)
        return BTRC_WIN_STATUS_UNSUPPORTED;
    return btrcWinFlush(handle);
}

void __btrc_win_fs_free(void *pointer) {
    btrcWinFree(pointer);
}

int __btrc_win_fs_full_path(const char *path, char **full) {
    return btrcWinFullPath(path, full);
}

int __btrc_win_fs_known_folder(int which, char **path) {
    return btrcWinKnownFolder(which, path);
}

int __btrc_win_fs_lock(void *handle, int wait) {
    return btrcWinLock(handle, wait);
}

char *__btrc_win_fs_message(int code) {
    return btrcWinMessage(code);
}

int __btrc_win_fs_open_at(void *parent, const char *name, int purpose, int disposition,
        int shape, void *descriptor, void **handle) {
    return btrcWinOpenAt(parent, name, purpose, disposition, shape, descriptor, handle);
}

int __btrc_win_fs_open_barrier(const char *path, void **handle) {
    BtrcWinFileOpen options = {
        FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        FILE_OPEN,
        BTRC_WIN_SHAPE_ANY,
        NULL
    };
    return btrcWinOpenPathOptions(path, &options, handle);
}

int __btrc_win_fs_open_path(const char *path, int purpose, int disposition,
        void *descriptor, void **handle) {
    return btrcWinOpenPath(path, purpose, disposition, descriptor, handle);
}

int __btrc_win_fs_open_root(const char *path, void **handle, int *consumed) {
    return btrcWinOpenRoot(path, handle, consumed);
}

int __btrc_win_fs_open_stage_at(void *parent, const char *name, int create,
        void *descriptor, void **handle) {
    ACCESS_MASK access = DELETE | FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
    if (create) access |= FILE_WRITE_DATA;
    BtrcWinFileOpen options = {
        access,
        FILE_SHARE_READ,
        create ? FILE_CREATE : FILE_OPEN,
        BTRC_WIN_SHAPE_FILE,
        descriptor
    };
    return btrcWinOpenAtOptions(parent, name, &options, handle, NULL);
}

int __btrc_win_fs_private_descriptor(int container, void **descriptor) {
    return btrcWinPrivateDescriptor(container, descriptor);
}

int __btrc_win_fs_process_id(void) {
    return btrcWinProcessId();
}

int __btrc_win_fs_read_at(void *handle, long long offset, char *buffer, int count, int *received) {
    return btrcWinReadAt(handle, offset, buffer, count, received);
}

int __btrc_win_fs_read_link(const char *path, char **target) {
    return btrcWinReadLink(path, target);
}

int __btrc_win_fs_rename_at(void *handle, void *directory, const char *name, int replace) {
    return btrcWinRenameAt(handle, directory, name, replace);
}

int __btrc_win_fs_reserve_temporary_directory(const char *template_path, char **path) {
    return btrcWinReserveTemporaryDirectory(template_path, path);
}

int __btrc_win_fs_root_length(const char *path) {
    return btrcWinRootLength(path);
}

int __btrc_win_fs_same_name(const char *left, const char *right) {
    return btrcWinSameName(left, right);
}

int __btrc_win_fs_temporary_root(char **path) {
    return btrcWinTemporaryRoot(path);
}

long long __btrc_win_fs_ticks(void) {
    return btrcWinTicks();
}

int __btrc_win_fs_unlock(void *handle) {
    return btrcWinUnlock(handle);
}

int __btrc_win_fs_valid_component(const char *name) {
    return btrcWinValidComponent(name);
}

int __btrc_win_fs_write_all(void *handle, const char *data, int count) {
    return btrcWinWriteAll(handle, data, count);
}

/* --- Platform and Locale --- */

char *__btrc_win_hostname(void) {
    DWORD wide_len = 0;
    COMPUTER_NAME_FORMAT fmt = ComputerNameDnsHostname;
    (void)GetComputerNameExW(fmt, NULL, &wide_len);
    if (wide_len == 0) {
        fmt = ComputerNamePhysicalNetBIOS;
        (void)GetComputerNameExW(fmt, NULL, &wide_len);
        if (wide_len == 0) return NULL;
    }
    wchar_t *wide = (wchar_t *)malloc(((size_t)wide_len + 1u) * sizeof(wchar_t));
    if (wide == NULL) return NULL;
    DWORD cap = wide_len + 1u;
    if (!GetComputerNameExW(fmt, wide, &cap)) {
        if (fmt == ComputerNameDnsHostname) {
            fmt = ComputerNamePhysicalNetBIOS;
            wide_len = 0;
            (void)GetComputerNameExW(fmt, NULL, &wide_len);
            if (wide_len == 0) { free(wide); return NULL; }
            wchar_t *grown = (wchar_t *)realloc(wide, ((size_t)wide_len + 1u) * sizeof(wchar_t));
            if (grown == NULL) { free(wide); return NULL; }
            wide = grown;
            cap = wide_len + 1u;
            if (!GetComputerNameExW(fmt, wide, &cap)) { free(wide); return NULL; }
        } else {
            free(wide);
            return NULL;
        }
    }
    wide[cap] = L'\0';
    int utf8_len = WideCharToMultiByte(CP_UTF8, 0, wide, -1, NULL, 0, NULL, NULL);
    if (utf8_len <= 1) { free(wide); return NULL; }
    char *utf8 = (char *)malloc((size_t)utf8_len);
    if (utf8 == NULL) { free(wide); return NULL; }
    if (WideCharToMultiByte(CP_UTF8, 0, wide, -1, utf8, utf8_len, NULL, NULL) != utf8_len) {
        free(utf8);
        free(wide);
        return NULL;
    }
    free(wide);
    return utf8;
}

static wchar_t *btrc_wos_platform_to_wide(const char *utf8) {
    if (utf8 == NULL || utf8[0] == '\0') return NULL;
    int needed = MultiByteToWideChar(CP_UTF8, 0, utf8, -1, NULL, 0);
    if (needed <= 0) return NULL;
    wchar_t *wide = (wchar_t *)malloc((size_t)needed * sizeof(wchar_t));
    if (wide == NULL) return NULL;
    if (MultiByteToWideChar(CP_UTF8, 0, utf8, -1, wide, needed) <= 0) {
        free(wide);
        return NULL;
    }
    return wide;
}

int __btrc_win_cpu_count(void) {
    SYSTEM_INFO info;
    memset(&info, 0, sizeof(info));
    GetSystemInfo(&info);
    if (info.dwNumberOfProcessors > 0u && info.dwNumberOfProcessors <= (DWORD)INT_MAX) {
        return (int)info.dwNumberOfProcessors;
    }
    return 1;
}

unsigned long long __btrc_win_total_memory_bytes(void) {
    MEMORYSTATUSEX status;
    memset(&status, 0, sizeof(status));
    status.dwLength = (DWORD)sizeof(status);
    if (GlobalMemoryStatusEx(&status) != 0) {
        return (unsigned long long)status.ullTotalPhys;
    }
    return 0ULL;
}

int __btrc_win_desktop_open(const char *path, int reveal) {
    typedef HINSTANCE (WINAPI *BtrcShellExecuteWFn)(HWND, LPCWSTR, LPCWSTR, LPCWSTR, LPCWSTR, INT);
    typedef HRESULT (WINAPI *BtrcSHParseDisplayNameFn)(LPCWSTR, void *, void **, ULONG, ULONG *);
    typedef HRESULT (WINAPI *BtrcSHOpenFolderAndSelectItemsFn)(const void *, UINT, const void *const *, DWORD);
    typedef HRESULT (WINAPI *BtrcCoInitializeExFn)(LPVOID, DWORD);
    typedef void (WINAPI *BtrcCoUninitializeFn)(void);
    typedef void (WINAPI *BtrcCoTaskMemFreeFn)(LPVOID);

    wchar_t *wide = btrc_wos_platform_to_wide(path);
    if (wide == NULL) return 0;
    if (!reveal) {
        if (GetFileAttributesW(wide) == INVALID_FILE_ATTRIBUTES) {
            free(wide);
            return 0;
        }
        HMODULE shell = LoadLibraryW(L"shell32.dll");
        if (shell == NULL) {
            free(wide);
            return 0;
        }
        FARPROC sym = GetProcAddress(shell, "ShellExecuteW");
        int ok = 0;
        if (sym != NULL) {
            BtrcShellExecuteWFn shell_exec = NULL;
            memcpy(&shell_exec, &sym, sizeof(shell_exec));
            HINSTANCE res = shell_exec(NULL, L"open", wide, NULL, NULL, SW_SHOWNORMAL);
            ok = ((INT_PTR)res) > 32 ? 1 : 0;
        }
        FreeLibrary(shell);
        free(wide);
        return ok;
    }

    DWORD full_len = GetFullPathNameW(wide, 0, NULL, NULL);
    if (full_len == 0u) {
        free(wide);
        return 0;
    }
    wchar_t *full = (wchar_t *)malloc(((size_t)full_len + 1u) * sizeof(wchar_t));
    if (full == NULL) {
        free(wide);
        return 0;
    }
    if (GetFullPathNameW(wide, full_len + 1u, full, NULL) == 0u
            || GetFileAttributesW(full) == INVALID_FILE_ATTRIBUTES) {
        free(full);
        free(wide);
        return 0;
    }
    free(wide);

    HMODULE ole = LoadLibraryW(L"ole32.dll");
    HMODULE shell = LoadLibraryW(L"shell32.dll");
    if (ole == NULL || shell == NULL) {
        if (shell != NULL) FreeLibrary(shell);
        if (ole != NULL) FreeLibrary(ole);
        free(full);
        return 0;
    }

    FARPROC co_init_sym = GetProcAddress(ole, "CoInitializeEx");
    FARPROC co_uninit_sym = GetProcAddress(ole, "CoUninitialize");
    FARPROC co_free_sym = GetProcAddress(ole, "CoTaskMemFree");
    FARPROC parse_sym = GetProcAddress(shell, "SHParseDisplayName");
    FARPROC select_sym = GetProcAddress(shell, "SHOpenFolderAndSelectItems");

    int ok = 0;
    if (co_init_sym != NULL && co_uninit_sym != NULL && co_free_sym != NULL
            && parse_sym != NULL && select_sym != NULL) {
        BtrcCoInitializeExFn co_init_fn = NULL;
        BtrcCoUninitializeFn co_uninit_fn = NULL;
        BtrcCoTaskMemFreeFn co_free_fn = NULL;
        BtrcSHParseDisplayNameFn parse_fn = NULL;
        BtrcSHOpenFolderAndSelectItemsFn select_fn = NULL;
        memcpy(&co_init_fn, &co_init_sym, sizeof(co_init_fn));
        memcpy(&co_uninit_fn, &co_uninit_sym, sizeof(co_uninit_fn));
        memcpy(&co_free_fn, &co_free_sym, sizeof(co_free_fn));
        memcpy(&parse_fn, &parse_sym, sizeof(parse_fn));
        memcpy(&select_fn, &select_sym, sizeof(select_fn));

        HRESULT com_hr = co_init_fn(NULL, 0x2u | 0x4u);
        int need_uninit = SUCCEEDED(com_hr) ? 1 : 0;
        void *pidl = NULL;
        if (SUCCEEDED(parse_fn(full, NULL, &pidl, 0ul, NULL)) && pidl != NULL) {
            ok = SUCCEEDED(select_fn(pidl, 0u, NULL, 0ul)) ? 1 : 0;
            co_free_fn(pidl);
        }
        if (need_uninit) co_uninit_fn();
    }

    FreeLibrary(shell);
    FreeLibrary(ole);
    free(full);
    return ok;
}

size_t __btrc_win_preferred_languages(char *buf, size_t cap) {
    if (buf == NULL || cap == 0u) return 0u;
    buf[0] = '\0';
    ULONG num_langs = 0;
    ULONG wlen = 0;
    if (GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, &num_langs, NULL, &wlen) && wlen > 1 && wlen < 4096) {
        WCHAR wbuf[4096];
        if (GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, &num_langs, wbuf, &wlen)) {
            size_t used = 0u;
            const WCHAR *p = wbuf;
            while (*p != 0) {
                char utf8[128];
                int conv = WideCharToMultiByte(CP_UTF8, 0, p, -1, utf8, (int)sizeof(utf8), NULL, NULL);
                if (conv > 1) {
                    size_t tlen = (size_t)(conv - 1);
                    size_t need = tlen + (used > 0u ? 1u : 0u);
                    if (used + need + 1u > cap) break;
                    if (used > 0u) buf[used++] = '\n';
                    memcpy(buf + used, utf8, tlen);
                    used += tlen;
                    buf[used] = '\0';
                }
                while (*p != 0) p++;
                p++;
            }
            if (used > 0u) return used;
        }
    }
    WCHAR def_name[LOCALE_NAME_MAX_LENGTH];
    if (GetUserDefaultLocaleName(def_name, LOCALE_NAME_MAX_LENGTH) > 0) {
        int conv = WideCharToMultiByte(CP_UTF8, 0, def_name, -1, buf, (int)cap, NULL, NULL);
        if (conv > 1) return (size_t)(conv - 1);
    }
    return 0u;
}

/* --- Executable resolution, PipeProcess, and BackgroundProcess --- */

/* Shared runtime launch services lend only the PATH view to the policy.
 * The packed block owns it until winDiscardLaunch. */
static unsigned short *winEnvironment(char **overrides, size_t count, char **unsets,
        size_t unset_count, const unsigned short **path) {
    __btrc_windows_launch_options_t options = {0};
    options.environment_overrides_utf8 = overrides;
    options.override_count = count;
    options.environment_unsets_utf8 = unsets;
    options.unset_count = unset_count;
    struct BtrcWindowsEnvironment environment = {0};
    if (btrc_wos_environment_build(&options, &environment, NULL) != 0) return NULL;
    *path = environment.path;
    return environment.block;
}

static char *winWideToUtf8(const unsigned short *name) {
    return btrc_wos_startup_utf8(name, NULL);
}

/* The spawn lock in btrc_wos_spawn covers the only inheritable copies. */
static HANDLE winChannel(int stream, bool suppress) {
    DWORD which = stream == 0 ? STD_INPUT_HANDLE : stream == 1 ? STD_OUTPUT_HANDLE : STD_ERROR_HANDLE;
    HANDLE channel = suppress ? btrc_wos_null(stream != 0) : btrc_wos_parent_stream(which, stream != 0);
    return channel == INVALID_HANDLE_VALUE ? NULL : channel;
}

static bool winMakePipe(HANDLE *reader, HANDLE *writer) {
    HANDLE input = NULL, output = NULL;
    if (!CreatePipe(&input, &output, NULL, 0)) return false;
    *reader = input;
    *writer = output;
    return true;
}

static HANDLE winErrorLog(const unsigned short *path) {
    HANDLE file = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
        CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static int winWrite(HANDLE handle, const char *bytes, int count) {
    DWORD written = 0;
    return WriteFile(handle, bytes, (DWORD)count, &written, NULL) ? (int)written : -1;
}

static int winPeek(HANDLE handle) {
    DWORD available = 0;
    if (PeekNamedPipe(handle, NULL, 0, NULL, &available, NULL)) return available != 0;
    DWORD reason = GetLastError();
    return reason == ERROR_BROKEN_PIPE || reason == ERROR_PIPE_NOT_CONNECTED ? -1 : -2;
}

static int winRead(HANDLE handle, unsigned char *bytes, int size) {
    DWORD got = 0;
    if (ReadFile(handle, bytes, (DWORD)size, &got, NULL)) return (int)got;
    DWORD reason = GetLastError();
    return reason == ERROR_BROKEN_PIPE || reason == ERROR_HANDLE_EOF ? 0 : -2;
}

static int winWait(HANDLE process, int timeout_ms, int *code) {
    DWORD result = WaitForSingleObject(process, timeout_ms < 0 ? INFINITE : (DWORD)timeout_ms);
    if (result == WAIT_TIMEOUT) return 0;
    if (result != WAIT_OBJECT_0) return -1;
    DWORD status = 0;
    if (code != NULL && GetExitCodeProcess(process, &status)) *code = (int)status;
    return 1;
}

static SRWLOCK btrc_wos_bg_lock = SRWLOCK_INIT;
static void winChildrenLock(void) { AcquireSRWLockExclusive(&btrc_wos_bg_lock); }
static void winChildrenUnlock(void) { ReleaseSRWLockExclusive(&btrc_wos_bg_lock); }

static HANDLE winDuplicate(HANDLE handle) {
    HANDLE copy = NULL;
    return DuplicateHandle(GetCurrentProcess(), handle, GetCurrentProcess(), &copy, 0, FALSE,
        DUPLICATE_SAME_ACCESS) ? copy : NULL;
}

static HANDLE winOpenChild(int pid, bool terminating) {
    DWORD access = terminating ? PROCESS_TERMINATE : SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION;
    return OpenProcess(access, FALSE, (DWORD)pid);
}

/* Sharing read access only prevents another output from aliasing a live stream. */
static HANDLE winOpenRedirect(const unsigned short *path, bool output, void *security) {
    SECURITY_ATTRIBUTES attributes = {sizeof(attributes), security, FALSE};
    HANDLE file = CreateFileW(path, output ? GENERIC_WRITE | READ_CONTROL | FILE_READ_ATTRIBUTES : GENERIC_READ,
        FILE_SHARE_READ, &attributes, output ? OPEN_ALWAYS : OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static bool winRedirectInfo(HANDLE file, unsigned int *attributes, unsigned int *links) {
    BY_HANDLE_FILE_INFORMATION info;
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileInformationByHandle(file, &info)) return false;
    *attributes = info.dwFileAttributes;
    *links = info.nNumberOfLinks;
    return true;
}

static long long winRedirectLength(HANDLE file) {
    LARGE_INTEGER size;
    return GetFileSizeEx(file, &size) ? size.QuadPart : -1LL;
}

static bool winRedirectSeek(HANDLE file, long long offset) {
    LARGE_INTEGER position;
    position.QuadPart = offset;
    return SetFilePointerEx(file, position, NULL, FILE_BEGIN) != 0;
}

/* The polite half of a graceful stop. Windows has no signal to send, so the
 * child is asked the two ways a Windows program can be asked: WM_CLOSE posted
 * to each of its top-level windows, and CTRL_BREAK_EVENT to its console
 * process group (children start with CREATE_NEW_PROCESS_GROUP, which rules
 * CTRL_C_EVENT out). The result is 1 when either request went out. */
typedef struct {
    DWORD pid;
    int posted;
    DWORD (WINAPI *thread_process)(HWND, LPDWORD);
    BOOL (WINAPI *post)(HWND, UINT, WPARAM, LPARAM);
} btrc_wos_close_request;

static BOOL CALLBACK btrc_wos_close_window(HWND window, LPARAM raw) {
    btrc_wos_close_request *request = (btrc_wos_close_request *)raw;
    DWORD owner = 0;
    (void)request->thread_process(window, &owner);
    if (owner == request->pid && request->post(window, 0x0010u /* WM_CLOSE */, 0, 0)) request->posted = 1;
    return TRUE;
}

static int winRequestStop(int child_pid) {
    DWORD pid = (DWORD)child_pid;
    int asked = 0;
    /* user32 is loaded on demand so a console program does not link it. */
    HMODULE user = LoadLibraryW(L"user32.dll");
    if (user != NULL) {
        typedef BOOL (WINAPI *enum_windows_fn)(WNDENUMPROC, LPARAM);
        enum_windows_fn enum_windows = (enum_windows_fn)(void (*)(void))GetProcAddress(user, "EnumWindows");
        btrc_wos_close_request request;
        memset(&request, 0, sizeof(request));
        request.pid = pid;
        request.thread_process = (DWORD (WINAPI *)(HWND, LPDWORD))(void (*)(void))GetProcAddress(user, "GetWindowThreadProcessId");
        request.post = (BOOL (WINAPI *)(HWND, UINT, WPARAM, LPARAM))(void (*)(void))GetProcAddress(user, "PostMessageW");
        if (enum_windows != NULL && request.thread_process != NULL && request.post != NULL) {
            (void)enum_windows(btrc_wos_close_window, (LPARAM)&request);
            asked = request.posted;
        }
        FreeLibrary(user);
    }
    if (GetConsoleWindow() != NULL && GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, pid)) asked = 1;
    return asked;
}

struct WinLaunch;
struct WinStreams;
struct WinChild;
static bool winCreateSuspended(struct WinLaunch *launch, struct WinStreams *streams,
    struct WinChild *child, void **thread);
#define winClose btrc_wos_close
#define winFullPath btrc_wos_full_path
#include "Win32ProcessPolicy.generated.h"
#undef winFullPath
#undef winClose

static bool winCreateSuspended(WinLaunch *launch, WinStreams *streams, WinChild *child, void **thread) {
    PROCESS_INFORMATION pi = {0};
    if (btrc_wos_spawn(launch->image, launch->command, launch->environment, launch->directory,
            streams->input, streams->output, streams->errors, &pi, NULL) != 0) return false;
    child->pid = (int)pi.dwProcessId;
    child->process = pi.hProcess;
    *thread = pi.hThread;
    return true;
}

_Static_assert(WOS_FS_KIND == BTRC_WIN_FIELD_KIND && WOS_FS_SIZE == BTRC_WIN_FIELD_SIZE &&
    WOS_FS_MODE == BTRC_WIN_FIELD_MODE && WOS_FS_MODIFIED == BTRC_WIN_FIELD_MODIFIED_SECONDS &&
    WOS_FS_FIELDS == BTRC_WIN_FIELD_COUNT && WOS_FS_DIRECTORY == BTRC_WIN_KIND_DIRECTORY &&
    WOS_FS_SYMLINK == BTRC_WIN_KIND_SYMLINK, "file identity layout");
_Static_assert(WOS_FS_READONLY == FILE_ATTRIBUTE_READONLY && WOS_FS_DIR_ATTRIBUTE == FILE_ATTRIBUTE_DIRECTORY &&
    WOS_FS_REPARSE == FILE_ATTRIBUTE_REPARSE_POINT && WOS_FS_MISSING_FILE == ERROR_FILE_NOT_FOUND &&
    WOS_FS_MISSING_PATH == ERROR_PATH_NOT_FOUND && WOS_FS_DENIED == ERROR_ACCESS_DENIED &&
    WOS_FS_REPLACE == (MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH), "Win32 path constants");

static int winPathResult(int status) {
    if (status == 0) return 0;
    errno = status == WOS_FS_IS_DIRECTORY ? EISDIR : winStatusError(status);
    return -1;
}

int __btrc_win_path_exists(const char *path) {
    return winPathExists(path, true) ? 1 : 0;
}

int __btrc_win_fs_chmod_path(const char *path, int mode) {
    return winPathResult(winChangePath(path, WOS_FS_CHMOD, mode));
}

int __btrc_win_fs_mkdir_path(const char *path, int mode) {
    return winPathResult(winChangePath(path, WOS_FS_MKDIR, mode));
}

char *__btrc_win_fs_real_path_dup(const char *path) {
    return winRealPath(path);
}

int __btrc_win_fs_remove_recursive_path(const char *path) {
    return winRemovePath(path);
}

int __btrc_win_fs_rename_path(const char *source, const char *destination) {
    return winRename(source, destination);
}

int __btrc_win_fs_stat_pair(const char *path, int *found_out, int *mode_out,
        long long *size_out, int *uid_out, int *gid_out, long long *mtime_out,
        int *err_out, int *link_found_out, int *link_mode_out, int *link_err_out) {
    *uid_out = 0;
    *gid_out = 0;
    *found_out = winStatPair(path, mode_out, size_out, mtime_out, err_out,
        link_found_out, link_mode_out, link_err_out);
    return *found_out;
}

int __btrc_win_fs_unlink_path(const char *path) {
    return winPathResult(winChangePath(path, WOS_FS_UNLINK, 0));
}

int __btrc_win_fs_write_temp_and_replace(const char *path, const char *candidate,
        const char *data, int total) {
    return winWriteReplacement(path, candidate, data, total);
}

char *__btrc_win_find_executable(const char *executable, const char *cwd,
        char **env_overrides, int env_count, char **env_unsets, int unset_count) {
    return winFind(executable, cwd, env_overrides, env_count, env_unsets, unset_count);
}

void *__btrc_win_pipe_open(const char *executable, char **argv, int argc,
        const char *error_log, const char *cwd, char **env_overrides, int env_count,
        char **env_unsets, int unset_count, int *error_code_out) {
    return winPipeOpen(executable, argv, argc, error_log, cwd,
        env_overrides, env_count, env_unsets, unset_count, error_code_out);
}

int __btrc_win_pipe_pid(void *raw) { return winPipePid(raw); }
int __btrc_win_pipe_write(void *raw, const char *data, int length) { return winPipeWrite(raw, data, length); }
int __btrc_win_pipe_read(void *raw, int timeout_ms) { return winPipeRead(raw, timeout_ms); }
char *__btrc_win_pipe_copy_read_bytes(void *raw, int *length_out) { return winPipeCopy(raw, length_out); }
void __btrc_win_pipe_close_input(void *raw) { winPipeCloseInput(raw); }
int __btrc_win_pipe_wait(void *raw, int timeout_ms) { return winPipeWait(raw, timeout_ms); }
void __btrc_win_pipe_kill(void *raw) { winPipeKill(raw); }
void __btrc_win_pipe_release(void *raw) { winPipeRelease(raw); }

static WinChildren btrc_wos_bg_table;

int __btrc_win_bg_start(const char *executable, char **argv, int argc, const char *cwd,
        char **env_overrides, int env_count, char **env_unsets, int unset_count,
        int stdout_mode, int stderr_mode, int stdin_mode, const char *stdout_path,
        const char *stderr_path, const char *stdin_path, long long stdin_offset, int *error_code_out) {
    return winBackgroundStart(&btrc_wos_bg_table, executable, argv, argc, cwd,
        env_overrides, env_count, env_unsets, unset_count, stdout_mode, stderr_mode, stdin_mode,
        stdout_path, stderr_path, stdin_path, stdin_offset, error_code_out);
}

int __btrc_win_bg_reap(int child_pid, int blocking, int *raw_status_out) {
    return winBackgroundReap(&btrc_wos_bg_table, child_pid, blocking != 0, raw_status_out);
}

int __btrc_win_bg_signal(int child_pid, int kind) {
    return winBackgroundSignal(&btrc_wos_bg_table, child_pid, kind);
}

void __btrc_win_bg_kill_and_reap(int child_pid) {
    (void)__btrc_win_bg_signal(child_pid, 1);
    (void)__btrc_win_bg_reap(child_pid, 1, NULL);
}

#else

/* Off Windows these stubs satisfy the linker; none execute on POSIX hosts. */

int __btrc_win_path_exists(const char *path) { (void)path; return 0; }
int __btrc_win_describe_stream(FILE *handle, long long *fields) { (void)handle; (void)fields; return -2; }
int __btrc_win_fs_check_private(void *handle, int require_protected) { (void)handle; (void)require_protected; return -2; }
int __btrc_win_fs_chmod_path(const char *path, int mode) { (void)path; (void)mode; return -1; }
int __btrc_win_fs_close(void *handle) { (void)handle; return -2; }
int __btrc_win_fs_create_symlink(const char *target, const char *link) { (void)target; (void)link; return -2; }
int __btrc_win_fs_delete(void *handle, int ignore_read_only) { (void)handle; (void)ignore_read_only; return -2; }
int __btrc_win_fs_describe_handle(void *handle, long long *fields) { (void)handle; (void)fields; return -2; }
void __btrc_win_fs_directory_close(void *cursor) { (void)cursor; }
int __btrc_win_fs_directory_next(void *cursor, char **name) { (void)cursor; if (name != NULL) *name = NULL; return -2; }
void *__btrc_win_fs_directory_open(void *directory) { (void)directory; return NULL; }
int __btrc_win_fs_duplicate(void *handle, void **copy) { (void)handle; if (copy != NULL) *copy = NULL; return -2; }
int __btrc_win_fs_flush(void *handle) { (void)handle; return -2; }
int __btrc_win_fs_flush_directory(void *handle) { (void)handle; return -2; }
void __btrc_win_fs_free(void *pointer) { free(pointer); }
int __btrc_win_fs_full_path(const char *path, char **full) { (void)path; if (full != NULL) *full = NULL; return -2; }
int __btrc_win_fs_known_folder(int which, char **path) { (void)which; if (path != NULL) *path = NULL; return -2; }
int __btrc_win_fs_lock(void *handle, int wait) { (void)handle; (void)wait; return -2; }
char *__btrc_win_fs_message(int code) { (void)code; return NULL; }
int __btrc_win_fs_mkdir_path(const char *path, int mode) { (void)path; (void)mode; return -1; }
int __btrc_win_fs_open_at(void *parent, const char *name, int purpose, int disposition, int shape, void *descriptor, void **handle) {
    (void)parent; (void)name; (void)purpose; (void)disposition; (void)shape; (void)descriptor;
    if (handle != NULL) *handle = NULL;
    return -2;
}
int __btrc_win_fs_open_barrier(const char *path, void **handle) { (void)path; if (handle != NULL) *handle = NULL; return -2; }
int __btrc_win_fs_open_path(const char *path, int purpose, int disposition, void *descriptor, void **handle) {
    (void)path; (void)purpose; (void)disposition; (void)descriptor;
    if (handle != NULL) *handle = NULL;
    return -2;
}
int __btrc_win_fs_open_root(const char *path, void **handle, int *consumed) {
    (void)path; if (handle != NULL) *handle = NULL; if (consumed != NULL) *consumed = 0; return -2;
}
int __btrc_win_fs_open_stage_at(void *parent, const char *name, int create, void *descriptor, void **handle) {
    (void)parent; (void)name; (void)create; (void)descriptor; if (handle != NULL) *handle = NULL; return -2;
}
int __btrc_win_fs_private_descriptor(int container, void **descriptor) { (void)container; if (descriptor != NULL) *descriptor = NULL; return -2; }
int __btrc_win_fs_process_id(void) { return 0; }
int __btrc_win_fs_read_at(void *handle, long long offset, char *buffer, int count, int *received) {
    (void)handle; (void)offset; (void)buffer; (void)count; if (received != NULL) *received = 0; return -2;
}
int __btrc_win_fs_read_link(const char *path, char **target) { (void)path; if (target != NULL) *target = NULL; return -2; }
char *__btrc_win_fs_real_path_dup(const char *path) { (void)path; return NULL; }
int __btrc_win_fs_remove_recursive_path(const char *path) { (void)path; return -1; }
int __btrc_win_fs_rename_at(void *handle, void *directory, const char *name, int replace) {
    (void)handle; (void)directory; (void)name; (void)replace; return -2;
}
int __btrc_win_fs_rename_path(const char *source, const char *destination) { (void)source; (void)destination; return -1; }
int __btrc_win_fs_reserve_temporary_directory(const char *template_path, char **path) {
    (void)template_path; if (path != NULL) *path = NULL; return -2;
}
int __btrc_win_fs_root_length(const char *path) { (void)path; return 0; }
int __btrc_win_fs_same_name(const char *left, const char *right) { (void)left; (void)right; return 0; }
int __btrc_win_fs_stat_pair(const char *path, int *found_out, int *mode_out, long long *size_out,
        int *uid_out, int *gid_out, long long *mtime_out, int *err_out,
        int *link_found_out, int *link_mode_out, int *link_err_out) {
    (void)path;
    if (found_out != NULL) *found_out = 0;
    if (mode_out != NULL) *mode_out = 0;
    if (size_out != NULL) *size_out = 0LL;
    if (uid_out != NULL) *uid_out = 0;
    if (gid_out != NULL) *gid_out = 0;
    if (mtime_out != NULL) *mtime_out = 0LL;
    if (err_out != NULL) *err_out = 1;
    if (link_found_out != NULL) *link_found_out = 0;
    if (link_mode_out != NULL) *link_mode_out = 0;
    if (link_err_out != NULL) *link_err_out = 1;
    return 0;
}
int __btrc_win_fs_temporary_root(char **path) { if (path != NULL) *path = NULL; return -2; }
long long __btrc_win_fs_ticks(void) { return 0LL; }
int __btrc_win_fs_unlink_path(const char *path) { (void)path; return -1; }
int __btrc_win_fs_unlock(void *handle) { (void)handle; return -2; }
int __btrc_win_fs_valid_component(const char *name) { (void)name; return 0; }
int __btrc_win_fs_write_all(void *handle, const char *data, int count) { (void)handle; (void)data; (void)count; return -2; }
int __btrc_win_fs_write_temp_and_replace(const char *path, const char *candidate, const char *data, int total) {
    (void)path; (void)candidate; (void)data; (void)total; return 0;
}
char *__btrc_win_hostname(void) { return NULL; }
int __btrc_win_cpu_count(void) { return 1; }
unsigned long long __btrc_win_total_memory_bytes(void) { return 0ULL; }
int __btrc_win_desktop_open(const char *path, int reveal) { (void)path; (void)reveal; return 0; }
size_t __btrc_win_preferred_languages(char *buf, size_t cap) { if (buf != NULL && cap > 0u) buf[0] = '\0'; return 0u; }
char *__btrc_win_find_executable(const char *executable, const char *cwd,
        char **env_overrides, int env_count, char **env_unsets, int unset_count) {
    (void)executable; (void)cwd; (void)env_overrides; (void)env_count; (void)env_unsets; (void)unset_count;
    return NULL;
}
void *__btrc_win_pipe_open(const char *executable, char **argv, int argc, const char *error_log,
        const char *cwd, char **env_overrides, int env_count, char **env_unsets, int unset_count,
        int *error_code_out) {
    (void)executable; (void)argv; (void)argc; (void)error_log; (void)cwd;
    (void)env_overrides; (void)env_count; (void)env_unsets; (void)unset_count;
    if (error_code_out != NULL) *error_code_out = 4;
    return NULL;
}
int __btrc_win_pipe_pid(void *raw) { (void)raw; return -1; }
int __btrc_win_pipe_write(void *raw, const char *data, int length) { (void)raw; (void)data; (void)length; return -2; }
int __btrc_win_pipe_read(void *raw, int timeout_ms) { (void)raw; (void)timeout_ms; return -2; }
char *__btrc_win_pipe_copy_read_bytes(void *raw, int *length_out) { (void)raw; if (length_out != NULL) *length_out = 0; return NULL; }
void __btrc_win_pipe_close_input(void *raw) { (void)raw; }
int __btrc_win_pipe_wait(void *raw, int timeout_ms) { (void)raw; (void)timeout_ms; return -1; }
void __btrc_win_pipe_kill(void *raw) { (void)raw; }
void __btrc_win_pipe_release(void *raw) { (void)raw; }
int __btrc_win_bg_start(const char *executable, char **argv, int argc, const char *cwd,
        char **env_overrides, int env_count, char **env_unsets, int unset_count,
        int stdout_mode, int stderr_mode, int stdin_mode, const char *stdout_path,
        const char *stderr_path, const char *stdin_path, long long stdin_offset, int *error_code_out) {
    (void)executable; (void)argv; (void)argc; (void)cwd;
    (void)env_overrides; (void)env_count; (void)env_unsets; (void)unset_count;
    (void)stdout_mode; (void)stderr_mode; (void)stdin_mode;
    (void)stdout_path; (void)stderr_path; (void)stdin_path; (void)stdin_offset;
    if (error_code_out != NULL) *error_code_out = 4;
    return -1;
}
int __btrc_win_bg_reap(int child_pid, int blocking, int *raw_status_out) {
    (void)child_pid; (void)blocking; if (raw_status_out != NULL) *raw_status_out = 0; return -1;
}
int __btrc_win_bg_signal(int child_pid, int kind) { (void)child_pid; (void)kind; return 0; }
void __btrc_win_bg_kill_and_reap(int child_pid) { (void)child_pid; }

#endif
#endif
