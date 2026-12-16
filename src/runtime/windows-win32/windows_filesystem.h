/* Shared Win32 filesystem primitives for runtime and stdlib owners.
 *
 * Windows/Win32FileSystemProvider.btrc imports the compatibility .c include, so
 * this header reaches every program using FileSystemHandles on a
 * windows row; the Windows bodies in FileSystemHandles.btrc decide policy and
 * call these functions through extern declarations. Each one does one
 * native step and reports 0 or a Win32 error code (positive), or one of the
 * BTRC_WIN_STATUS_* codes (negative) below. Runtime callers may also retain the
 * original NTSTATUS from relative opens. Nothing follows a path's final
 * reparse point: every open passes FILE_FLAG_OPEN_REPARSE_POINT or
 * FILE_OPEN_REPARSE_POINT, and a child is always opened relative to the handle
 * of its held parent directory (NtCreateFile with a RootDirectory), so a
 * junction swapped in mid-walk is opened as itself and refused by the caller.
 *
 * Paths cross this boundary as UTF-8 and are converted strictly to UTF-16;
 * absolute paths are used in their \\?\ (or \\?\UNC\) form, so MAX_PATH never
 * limits them. Functions that ntdll or shell32 export but MinGW's import
 * libraries may not are resolved with GetProcAddress, so no link-plan library
 * beyond the toolchain's defaults (kernel32, advapi32) is needed. */
#ifndef BTRC_WINDOWS_FILESYSTEM_H
#define BTRC_WINDOWS_FILESYSTEM_H

#include "windows_file_identity.h"
#include "windows_security.h"
#include <stdbool.h>
#include <stddef.h>
#include <winternl.h>
#include <winioctl.h>

/* Statuses beside the positive Win32 error codes. */
#define BTRC_WIN_STATUS_INVALID (-1)
#define BTRC_WIN_STATUS_UNSUPPORTED (-2)
#define BTRC_WIN_STATUS_WRONG_TYPE (-3)

/* What an open is for; each grants exactly the access its caller uses. */
#define BTRC_WIN_PURPOSE_INSPECT 0
#define BTRC_WIN_PURPOSE_READ 1
#define BTRC_WIN_PURPOSE_LIST 2
#define BTRC_WIN_PURPOSE_REMOVE 3
#define BTRC_WIN_PURPOSE_LOCK 4
#define BTRC_WIN_PURPOSE_WRITE 5
#define BTRC_WIN_PURPOSE_PRIVATE_DIRECTORY 6

/* The shape an NT open requires. */
#define BTRC_WIN_SHAPE_ANY 0
#define BTRC_WIN_SHAPE_DIRECTORY 1
#define BTRC_WIN_SHAPE_FILE 2

/* NTSTATUS values the relative opens classify before Win32 mapping loses them. */
#define BTRC_WIN_NT_STATUS_DELETE_PENDING ((NTSTATUS)0xC0000056L)
#define BTRC_WIN_NT_STATUS_NOT_A_DIRECTORY ((NTSTATUS)0xC0000103L)
#define BTRC_WIN_NT_STATUS_FILE_IS_A_DIRECTORY ((NTSTATUS)0xC00000BAL)
/* And those that send a rename to the classic information class. */
#define BTRC_WIN_NT_STATUS_INVALID_INFO_CLASS ((NTSTATUS)0xC0000003L)
#define BTRC_WIN_NT_STATUS_INVALID_PARAMETER ((NTSTATUS)0xC000000DL)
#define BTRC_WIN_NT_STATUS_NOT_SUPPORTED ((NTSTATUS)0xC00000BBL)

/* FileRenameInformationEx, which winternl.h's FILE_INFORMATION_CLASS stops
 * short of (MinGW's ddk/wdm.h declares it). */
#define BTRC_WIN_FILE_RENAME_INFORMATION_EX 65

/* Byte offsets into REPARSE_DATA_BUFFER, which the user-mode headers included
 * here omit (MinGW declares it in ntdef.h and ddk/ntifs.h, which conflict
 * with them): where the name offsets and lengths start, and where a symbolic
 * link's and a mount point's PathBuffer start. test_windows_filesystem_handles.py
 * checks each against offsetof over MinGW's ntdef.h on x64 and ARM64. */
#define BTRC_WIN_REPARSE_NAME_FIELDS 8
#define BTRC_WIN_REPARSE_SYMLINK_PATH 20
#define BTRC_WIN_REPARSE_MOUNT_POINT_PATH 16

static inline ACCESS_MASK btrcWinAccess(int purpose) {
    switch (purpose) {
        case BTRC_WIN_PURPOSE_READ:
            return FILE_READ_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
        case BTRC_WIN_PURPOSE_LIST:
            return FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
        case BTRC_WIN_PURPOSE_REMOVE:
            return DELETE | FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
        case BTRC_WIN_PURPOSE_LOCK:
            return FILE_READ_DATA | FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
        case BTRC_WIN_PURPOSE_WRITE:
            return FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | DELETE | READ_CONTROL | SYNCHRONIZE;
        case BTRC_WIN_PURPOSE_PRIVATE_DIRECTORY:
            /* FILE_ADD_FILE and FILE_ADD_SUBDIRECTORY: names are created and
             * renamed into the directory relative to this handle. */
            return FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
        default:
            return FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE;
    }
}

static inline void btrcWinFree(void* pointer) { free(pointer); }

/* The generated policy owns path validation, allocation, traversal and
 * retries. These adapters expose the native records and access masks. */
static inline int btrcWinOpenPath(const char* path, int purpose, int disposition, void* descriptor, void** handle);

static inline int fsWide(const char* text, unsigned short* target, int capacity) {
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, target, capacity);
}

static inline int fsNarrow(const unsigned short* text, int units, char* target, int capacity) {
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, units, target, capacity, NULL, NULL);
}

static inline bool fsSame(const unsigned short* left, const unsigned short* right) {
    return CompareStringOrdinal(left, -1, right, -1, TRUE) == CSTR_EQUAL;
}

static inline unsigned int fsAbsolute(const unsigned short* path, unsigned short* target, unsigned int capacity) {
    return GetFullPathNameW(path, capacity, target, NULL);
}

static inline unsigned int fsFinal(void* handle, unsigned short* target, unsigned int capacity) {
    return GetFinalPathNameByHandleW(handle, target, capacity, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
}

static inline int fsOpenRoot(const char* path, bool privateAccess, void** handle) {
    return btrcWinOpenPath(path, privateAccess ? BTRC_WIN_PURPOSE_PRIVATE_DIRECTORY : BTRC_WIN_PURPOSE_LIST,
        0, NULL, handle);
}

static inline int fsInspect(const char* path, void** handle) {
    return btrcWinOpenPath(path, BTRC_WIN_PURPOSE_INSPECT, 0, NULL, handle);
}

/* FileIdExtdDirectoryInfo supplies all 128 bits of the ID, including ReFS. */
static inline int fsDirectoryPage(void* directory, bool restart, unsigned char* data, unsigned int capacity) {
    FILE_INFO_BY_HANDLE_CLASS kind = restart ? FileIdExtdDirectoryRestartInfo : FileIdExtdDirectoryInfo;
    if (GetFileInformationByHandleEx(directory, kind, data, capacity)) return 0;
    return (int)GetLastError();
}

static inline void fsDirectoryRecord(const unsigned char* data, unsigned int* next, unsigned int* bytes,
        const unsigned short** name, const unsigned char** id) {
    const FILE_ID_EXTD_DIR_INFO* entry = (const FILE_ID_EXTD_DIR_INFO*)(const void*)data;
    *next = entry->NextEntryOffset;
    *bytes = entry->FileNameLength;
    *name = entry->FileName;
    *id = entry->FileId.Identifier;
}

static inline int fsWrite(void* handle, const char* data, int count, int* written) {
    DWORD step = 0;
    if (!WriteFile(handle, data, (DWORD)count, &step, NULL)) return (int)GetLastError();
    *written = (int)step;
    return 0;
}

/* This counter supplies candidate name variation. CreateDirectoryW, with
 * a private descriptor and no replace operation, reserves the directory. */
static inline unsigned long long fsSeed(void) {
    LARGE_INTEGER counter;
    QueryPerformanceCounter(&counter);
    return (unsigned long long)counter.QuadPart ^ ((unsigned long long)GetCurrentProcessId() << 32);
}

static inline int fsCreateDirectory(const unsigned short* path, void* descriptor) {
    SECURITY_ATTRIBUTES attributes = { sizeof(attributes), descriptor, FALSE };
    return CreateDirectoryW(path, &attributes) ? 0 : (int)GetLastError();
}

static inline bool fsIsDirectory(const unsigned short* path) {
    DWORD attributes = GetFileAttributesW(path);
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

static inline int fsCreateLink(const unsigned short* path, const unsigned short* target, bool directory,
        bool unprivileged) {
    DWORD flags = unprivileged ? SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE : 0;
    if (directory) flags |= SYMBOLIC_LINK_FLAG_DIRECTORY;
    return CreateSymbolicLinkW(path, target, flags) ? 0 : (int)GetLastError();
}

static inline int fsReadLink(void* handle, unsigned char* data, unsigned int capacity,
        unsigned int* received, unsigned int* names) {
    DWORD returned = 0;
    if (!DeviceIoControl(handle, FSCTL_GET_REPARSE_POINT, NULL, 0, data, capacity, &returned, NULL))
        return (int)GetLastError();
    ULONG tag;
    if (returned < sizeof(tag) || returned > capacity) return ERROR_INVALID_REPARSE_DATA;
    memcpy(&tag, data, sizeof(tag));
    *received = returned;
    *names = tag == IO_REPARSE_TAG_SYMLINK ? BTRC_WIN_REPARSE_SYMLINK_PATH
        : tag == IO_REPARSE_TAG_MOUNT_POINT ? BTRC_WIN_REPARSE_MOUNT_POINT_PATH : 0;
    return 0;
}

static inline int btrcWinDeletePosix(void* handle, int ignoreReadOnly);
static inline int fsClearReadOnly(void* handle);
static inline int fsLegacyDelete(void* handle);
static inline int fsRenameNative(void* handle, void* directory, void* record, unsigned int bytes,
    unsigned int size, bool replace);

#include "WindowsFilesystemPolicy.generated.h"

_Static_assert(WF_INVALID == BTRC_WIN_STATUS_INVALID && WF_WRONG_TYPE == BTRC_WIN_STATUS_WRONG_TYPE &&
    WF_FUNCTION == ERROR_INVALID_FUNCTION && WF_END == ERROR_NO_MORE_FILES && WF_UNSUPPORTED == ERROR_NOT_SUPPORTED &&
    WF_DENIED == ERROR_ACCESS_DENIED && WF_HANDLE == ERROR_INVALID_HANDLE && WF_MEMORY == ERROR_NOT_ENOUGH_MEMORY &&
    WF_LENGTH == ERROR_BAD_LENGTH && WF_WRITE == ERROR_WRITE_FAULT && WF_PARAMETER == ERROR_INVALID_PARAMETER &&
    WF_SMALL == ERROR_INSUFFICIENT_BUFFER && WF_NAME == ERROR_INVALID_NAME && WF_EXISTS == ERROR_ALREADY_EXISTS &&
    WF_UNICODE == ERROR_NO_UNICODE_TRANSLATION && WF_REPARSE == ERROR_INVALID_REPARSE_DATA, "Win32 status ABI");

typedef NTSTATUS(NTAPI* BtrcWinNtCreateFile)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PIO_STATUS_BLOCK, PLARGE_INTEGER, ULONG, ULONG, ULONG, ULONG, PVOID, ULONG);
typedef ULONG(NTAPI* BtrcWinRtlNtStatusToDosError)(NTSTATUS);
typedef NTSTATUS(NTAPI* BtrcWinRtlGetLastNtStatus)(void);
typedef NTSTATUS(NTAPI* BtrcWinNtSetInformationFile)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, FILE_INFORMATION_CLASS);

/* A function ntdll always exports; resolved at the call, so no toolchain
 * import library is required. The cast passes through a generic function
 * pointer type, which C converts to and from any other. */
static inline void (*btrcWinNtdll(const char* name))(void) {
    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    if (ntdll == NULL) { return NULL; }
    return (void (*)(void))GetProcAddress(ntdll, name);
}

/* Win32 reports a name whose file is being deleted as ERROR_ACCESS_DENIED;
 * the thread's last NTSTATUS, read with `last` (resolved before the failing
 * call, so nothing in between replaces it), says whether that is what
 * happened. Such a name is gone, as it is at once under POSIX semantics. */
static inline DWORD btrcWinOpenError(DWORD error, BtrcWinRtlGetLastNtStatus last) {
    if (error != ERROR_ACCESS_DENIED || last == NULL) { return error; }
    return last() == BTRC_WIN_NT_STATUS_DELETE_PENDING ? (DWORD)ERROR_FILE_NOT_FOUND : error;
}

/* Open `path` without following its final component. disposition 0 opens an
 * existing object; 1 creates a missing file with `descriptor` (a
 * SECURITY_DESCRIPTOR, or NULL to inherit). Ancestors resolve as Win32
 * resolves them, as POSIX open resolves a path's directories. */
typedef struct {
    ACCESS_MASK access;
    ULONG share;
    ULONG disposition;
    int shape; /* Relative opens enforce this; absolute callers inspect the object. */
    void* descriptor;
} BtrcWinFileOpen;

static inline int btrcWinOpenPathOptions(const char* path, const BtrcWinFileOpen* options, void** handle) {
    *handle = NULL;
    wchar_t* wide = NULL;
    int status = btrcWinLongPath(path, &wide);
    if (status != 0) { return status; }
    SECURITY_ATTRIBUTES attributes;
    attributes.nLength = (DWORD)sizeof(attributes);
    attributes.lpSecurityDescriptor = options->descriptor;
    attributes.bInheritHandle = FALSE;
    BtrcWinRtlGetLastNtStatus last = (BtrcWinRtlGetLastNtStatus)btrcWinNtdll("RtlGetLastNtStatus");
    DWORD disposition = options->disposition == FILE_CREATE ? CREATE_NEW
        : options->disposition == FILE_OPEN_IF ? OPEN_ALWAYS : OPEN_EXISTING;
    HANDLE opened = CreateFileW(wide, options->access, options->share,
        options->descriptor != NULL ? &attributes : NULL, disposition,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    DWORD error = opened == INVALID_HANDLE_VALUE ? btrcWinOpenError(GetLastError(), last) : 0;
    free(wide);
    if (opened == INVALID_HANDLE_VALUE) { return (int)error; }
    *handle = opened;
    return 0;
}

static inline int btrcWinOpenPath(const char* path, int purpose, int disposition, void* descriptor, void** handle) {
    BtrcWinFileOpen options = { btrcWinAccess(purpose), FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        disposition == 1 ? FILE_OPEN_IF : FILE_OPEN, BTRC_WIN_SHAPE_ANY, descriptor };
    return btrcWinOpenPathOptions(path, &options, handle);
}

static inline int btrcWinNtError(NTSTATUS status) {
    if (status == BTRC_WIN_NT_STATUS_DELETE_PENDING) { return ERROR_FILE_NOT_FOUND; }
    if (status == BTRC_WIN_NT_STATUS_NOT_A_DIRECTORY || status == BTRC_WIN_NT_STATUS_FILE_IS_A_DIRECTORY) { return BTRC_WIN_STATUS_WRONG_TYPE; }
    BtrcWinRtlNtStatusToDosError convert = (BtrcWinRtlNtStatusToDosError)btrcWinNtdll("RtlNtStatusToDosError");
    if (convert == NULL) { return ERROR_GEN_FAILURE; }
    ULONG error = convert(status);
    return error == 0 ? (int)ERROR_GEN_FAILURE : (int)error;
}

/* Open or create the entry `name` of the held directory `parent`, never
 * following it: NtCreateFile relative to the parent's handle, so no path is
 * resolved and a concurrent rename of any ancestor cannot redirect the open.
 * disposition 0 opens; 1 creates (failing when the name exists) with
 * `descriptor`. `shape` requires a directory or a non-directory. */
static inline int btrcWinOpenAtOptions(void* parent, const char* name, const BtrcWinFileOpen* policy,
        void** handle, NTSTATUS* nativeStatus) {
    *handle = NULL;
    if (nativeStatus != NULL) *nativeStatus = 0;
    if (parent == NULL || parent == INVALID_HANDLE_VALUE) { return ERROR_INVALID_HANDLE; }
    if (!btrcWinValidComponent(name)) { return BTRC_WIN_STATUS_INVALID; }
    BtrcWinNtCreateFile create = (BtrcWinNtCreateFile)btrcWinNtdll("NtCreateFile");
    if (create == NULL) { return BTRC_WIN_STATUS_UNSUPPORTED; }
    wchar_t* wide = NULL;
    int status = btrcWinWide(name, &wide);
    if (status != 0) { return status; }
    size_t bytes = wcslen(wide) * sizeof(wchar_t);
    if (bytes > 0xfff0) {
        free(wide);
        return BTRC_WIN_STATUS_INVALID;
    }
    UNICODE_STRING objectName;
    objectName.Length = (USHORT)bytes;
    objectName.MaximumLength = (USHORT)bytes;
    objectName.Buffer = wide;
    OBJECT_ATTRIBUTES attributes;
    InitializeObjectAttributes(&attributes, &objectName, OBJ_CASE_INSENSITIVE, parent, policy->descriptor);
    IO_STATUS_BLOCK io;
    memset(&io, 0, sizeof(io));
    ULONG options = FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_FOR_BACKUP_INTENT;
    if (policy->shape == BTRC_WIN_SHAPE_DIRECTORY) { options |= FILE_DIRECTORY_FILE; }
    if (policy->shape == BTRC_WIN_SHAPE_FILE) { options |= FILE_NON_DIRECTORY_FILE; }
    HANDLE opened = NULL;
    NTSTATUS result = create(&opened, policy->access, &attributes, &io, NULL, FILE_ATTRIBUTE_NORMAL,
        policy->share, policy->disposition, options, NULL, 0);
    free(wide);
    if (!NT_SUCCESS(result)) {
        if (nativeStatus != NULL) *nativeStatus = result;
        return btrcWinNtError(result);
    }
    *handle = opened;
    return 0;
}

static inline int btrcWinOpenAt(void* parent, const char* name, int purpose, int disposition, int shape, void* descriptor, void** handle) {
    BtrcWinFileOpen policy = { btrcWinAccess(purpose), FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        disposition == 1 ? FILE_CREATE : FILE_OPEN, shape, descriptor };
    return btrcWinOpenAtOptions(parent, name, &policy, handle, NULL);
}

/* The page starts directly after its cursor in one allocation. */
#define BTRC_WIN_DIRECTORY_BUFFER 65536
_Static_assert(sizeof(BtrcWinDirectoryCursor) % _Alignof(FILE_ID_EXTD_DIR_INFO) == 0,
    "directory page alignment");

static inline void* btrcWinDirectoryOpen(void* directory) {
    if (directory == NULL || directory == INVALID_HANDLE_VALUE) return NULL;
    return fsNewCursor(directory, BTRC_WIN_DIRECTORY_BUFFER, offsetof(FILE_ID_EXTD_DIR_INFO, FileName),
        _Alignof(FILE_ID_EXTD_DIR_INFO) - 1);
}

/* Read up to `count` bytes at `offset`; *received is 0 at end of file. The
 * handle's own position is irrelevant: every read names its offset. */
static inline int btrcWinReadAt(void* handle, long long offset, char* buffer, int count, int* received) {
    *received = 0;
    if (offset < 0 || count < 0) { return BTRC_WIN_STATUS_INVALID; }
    OVERLAPPED position;
    memset(&position, 0, sizeof(position));
    position.Offset = (DWORD)((unsigned long long)offset & 0xffffffffULL);
    position.OffsetHigh = (DWORD)((unsigned long long)offset >> 32);
    DWORD read = 0;
    BOOL ok = ReadFile(handle, buffer, (DWORD)count, &read, &position);
    DWORD error = ok ? 0 : GetLastError();
    *received = (int)read;
    if (!ok) {
        if (error == ERROR_HANDLE_EOF) { return 0; }
        return (int)error;
    }
    return 0;
}

/* One synchronous write at an explicit offset, preserving partial progress
 * on failure. The caller retains the buffer only for this call. */
static inline int btrcWinWriteAt(void* handle, long long offset, const char* buffer, int count, int* transferred) {
    *transferred = 0;
    if (offset < 0 || count < 0) { return BTRC_WIN_STATUS_INVALID; }
    OVERLAPPED position;
    memset(&position, 0, sizeof(position));
    position.Offset = (DWORD)((unsigned long long)offset & 0xffffffffULL);
    position.OffsetHigh = (DWORD)((unsigned long long)offset >> 32);
    DWORD written = 0;
    BOOL ok = WriteFile(handle, buffer, (DWORD)count, &written, &position);
    DWORD error = ok ? 0 : GetLastError();
    *transferred = (int)written;
    return (int)error;
}

static inline int btrcWinFlush(void* handle) { return FlushFileBuffers(handle) ? 0 : (int)GetLastError(); }

static inline int btrcWinClose(void* handle) {
    if (handle == NULL || handle == INVALID_HANDLE_VALUE) { return ERROR_INVALID_HANDLE; }
    return CloseHandle(handle) ? 0 : (int)GetLastError();
}

/* A second, non-inheritable handle to the same object with the same access. */
static inline int btrcWinDuplicate(void* handle, void** copy) {
    *copy = NULL;
    HANDLE process = GetCurrentProcess();
    HANDLE duplicate = NULL;
    if (!DuplicateHandle(process, handle, process, &duplicate, 0, FALSE, DUPLICATE_SAME_ACCESS)) { return (int)GetLastError(); }
    *copy = duplicate;
    return 0;
}

/* Query the volume through the held object before an exact mutation. */
static inline int btrcWinPosixUnlinkSupported(void* handle, int* supported) {
    *supported = 0;
    DWORD flags = 0;
    if (!GetVolumeInformationByHandleW(handle, NULL, 0, NULL, NULL, &flags, NULL, 0)) {
        return (int)GetLastError();
    }
    *supported = (flags & FILE_SUPPORTS_POSIX_UNLINK_RENAME) != 0;
    return 0;
}

/* Mark the object a handle holds (opened with DELETE), never by name.
 * POSIX disposition removes the name when this handle closes, even while
 * other readers still hold the file. `ignoreReadOnly` lets a recursive
 * removal delete read-only entries, as the POSIX removal grants itself
 * write permission. Exact mutations pass zero and preserve that attribute. */
static inline int btrcWinDeletePosix(void* handle, int ignoreReadOnly) {
    FILE_DISPOSITION_INFO_EX extended;
    extended.Flags = FILE_DISPOSITION_FLAG_DELETE | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS;
    if (ignoreReadOnly) { extended.Flags |= FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE; }
    if (SetFileInformationByHandle(handle, FileDispositionInfoEx, &extended, (DWORD)sizeof(extended))) { return 0; }
    return (int)GetLastError();
}

static inline int fsClearReadOnly(void* handle) {
    FILE_BASIC_INFO basic;
    if (GetFileInformationByHandleEx(handle, FileBasicInfo, &basic, (DWORD)sizeof(basic)) &&
            (basic.FileAttributes & FILE_ATTRIBUTE_READONLY) != 0) {
        basic.FileAttributes &= ~(DWORD)FILE_ATTRIBUTE_READONLY;
        if (basic.FileAttributes == 0) basic.FileAttributes = FILE_ATTRIBUTE_NORMAL;
        if (!SetFileInformationByHandle(handle, FileBasicInfo, &basic, (DWORD)sizeof(basic))) return (int)GetLastError();
    }
    return 0;
}

static inline int fsLegacyDelete(void* handle) {
    FILE_DISPOSITION_INFO disposition;
    disposition.DeleteFile = TRUE;
    return SetFileInformationByHandle(handle, FileDispositionInfo, &disposition, (DWORD)sizeof(disposition))
        ? 0 : (int)GetLastError();
}

static inline int btrcWinRenameAt(void* handle, void* directory, const char* name, int replace) {
    return fsRenameAt(handle, directory, name, replace, offsetof(FILE_RENAME_INFO, FileName));
}

static inline int fsRenameNative(void* handle, void* directory, void* record, unsigned int bytes,
        unsigned int size, bool replace) {
    FILE_RENAME_INFO* info = record;
    info->Flags = FILE_RENAME_FLAG_POSIX_SEMANTICS | (replace ? FILE_RENAME_FLAG_REPLACE_IF_EXISTS : 0);
    info->RootDirectory = directory;
    info->FileNameLength = bytes;
    /* SetFileInformationByHandle refuses a name relative to RootDirectory
     * (ERROR_INVALID_PARAMETER on windows-latest and windows-11-arm), so the
     * rename goes to NtSetInformationFile, which resolves it against the held
     * directory. FILE_RENAME_INFO has FILE_RENAME_INFORMATION's layout, and
     * its leading union is FILE_RENAME_INFORMATION_EX's Flags. */
    BtrcWinNtSetInformationFile set = (BtrcWinNtSetInformationFile)btrcWinNtdll("NtSetInformationFile");
    if (set == NULL) return BTRC_WIN_STATUS_UNSUPPORTED;
    IO_STATUS_BLOCK io;
    memset(&io, 0, sizeof(io));
    NTSTATUS result = set(handle, &io, info, (ULONG)size, (FILE_INFORMATION_CLASS)BTRC_WIN_FILE_RENAME_INFORMATION_EX);
    if (result == BTRC_WIN_NT_STATUS_INVALID_INFO_CLASS || result == BTRC_WIN_NT_STATUS_INVALID_PARAMETER || result == BTRC_WIN_NT_STATUS_NOT_SUPPORTED) {
        /* A volume without the extended class keeps the classic replace flag. */
        info->Flags = 0;
        info->ReplaceIfExists = replace ? TRUE : FALSE;
        memset(&io, 0, sizeof(io));
        result = set(handle, &io, info, (ULONG)size, FileRenameInformation);
    }
    return NT_SUCCESS(result) ? 0 : btrcWinNtError(result);
}

/* An exclusive LockFileEx over every byte a file can have. On Windows the lock
 * is mandatory: other handles cannot read or write a locked range. */
static inline int btrcWinLock(void* handle, int wait) {
    OVERLAPPED range;
    memset(&range, 0, sizeof(range));
    DWORD flags = LOCKFILE_EXCLUSIVE_LOCK | (wait ? 0 : LOCKFILE_FAIL_IMMEDIATELY);
    if (LockFileEx(handle, flags, 0, MAXDWORD, MAXDWORD, &range)) { return 0; }
    return (int)GetLastError();
}

static inline int btrcWinUnlock(void* handle) {
    OVERLAPPED range;
    memset(&range, 0, sizeof(range));
    return UnlockFileEx(handle, 0, MAXDWORD, MAXDWORD, &range) ? 0 : (int)GetLastError();
}

static inline int btrcWinTemporaryRoot(char** path) {
    *path = NULL;
    wchar_t buffer[MAX_PATH + 2];
    DWORD length = GetTempPathW(MAX_PATH + 1, buffer);
    if (length == 0) return (int)GetLastError();
    if (length > MAX_PATH + 1) return ERROR_FILENAME_EXCED_RANGE;
    return fsTemporaryRoot(buffer, path);
}

static inline int btrcWinReadLink(const char* path, char** target) {
    return fsReadTarget(path, target, MAXIMUM_REPARSE_DATA_BUFFER_SIZE, BTRC_WIN_REPARSE_NAME_FIELDS);
}

/* The known folders ApplicationDirectories resolves. */
#define BTRC_WIN_FOLDER_LOCAL_APP_DATA 0
#define BTRC_WIN_FOLDER_ROAMING_APP_DATA 1

typedef HRESULT(WINAPI* BtrcWinGetKnownFolderPath)(const GUID*, DWORD, HANDLE, PWSTR*);
typedef void(WINAPI* BtrcWinTaskMemFree)(LPVOID);

static inline void (*btrcWinExport(const wchar_t* module, const char* name))(void) {
    HMODULE loaded = GetModuleHandleW(module);
    if (loaded == NULL) { loaded = LoadLibraryW(module); }
    if (loaded == NULL) { return NULL; }
    return (void (*)(void))GetProcAddress(loaded, name);
}

/* A known folder's path, from SHGetKnownFolderPath, in UTF-8. shell32 and
 * ole32 are loaded on demand, so programs that never ask link neither. */
static inline int btrcWinKnownFolder(int which, char** path) {
    *path = NULL;
    /* FOLDERID_LocalAppData and FOLDERID_RoamingAppData (KnownFolders.h). */
    static const GUID local = { 0xF1B32785, 0x6FBA, 0x4FCF, { 0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91 } };
    static const GUID roaming = { 0x3EB685DB, 0x65F9, 0x4CF6, { 0xA0, 0x3A, 0xE3, 0xEF, 0x65, 0x72, 0x9F, 0x3D } };
    const GUID* folder = which == BTRC_WIN_FOLDER_ROAMING_APP_DATA ? &roaming : &local;
    if (which != BTRC_WIN_FOLDER_LOCAL_APP_DATA && which != BTRC_WIN_FOLDER_ROAMING_APP_DATA) { return BTRC_WIN_STATUS_INVALID; }
    BtrcWinGetKnownFolderPath resolve = (BtrcWinGetKnownFolderPath)btrcWinExport(L"shell32.dll", "SHGetKnownFolderPath");
    BtrcWinTaskMemFree release = (BtrcWinTaskMemFree)btrcWinExport(L"ole32.dll", "CoTaskMemFree");
    if (resolve == NULL || release == NULL) { return BTRC_WIN_STATUS_UNSUPPORTED; }
    PWSTR wide = NULL;
    HRESULT result = resolve(folder, 0, NULL, &wide);
    if (FAILED(result)) {
        release(wide);
        return (int)HRESULT_CODE(result) != 0 ? (int)HRESULT_CODE(result) : (int)ERROR_PATH_NOT_FOUND;
    }
    int status = btrcWinNarrow(wide, -1, path);
    release(wide);
    return status;
}

/* The system's text for a Win32 error code, without its trailing newline. */
static inline char* btrcWinMessage(int code) {
    wchar_t* text = NULL;
    DWORD length = FormatMessageW(FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, (DWORD)code, 0, (LPWSTR)(void*)&text, 0, NULL);
    char* message = fsMessage(code, text, length);
    if (text != NULL) LocalFree(text);
    return message;
}

static inline int btrcWinProcessId(void) { return (int)GetCurrentProcessId(); }

/* A counter for unique temporary names; not a security token. */
static inline long long btrcWinTicks(void) {
    LARGE_INTEGER counter;
    QueryPerformanceCounter(&counter);
    return (long long)counter.QuadPart;
}

#endif
