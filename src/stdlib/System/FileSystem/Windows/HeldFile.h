#ifndef BTRC_WINDOWS_HELD_FILE_H
#define BTRC_WINDOWS_HELD_FILE_H

#include "../../../../runtime/windows-win32/windows_filesystem.h"
#include <limits.h>

/* Use the same UTF-8 conversion and final reparse-point policy as an
 * exact read. Share deletion so a rename never requires a path reopen. */
static inline int btrcHeldWinOpen(const char *path, int writable, int create, int directory, void **handle) {
    ACCESS_MASK access = btrcWinAccess(directory ? BTRC_WIN_PURPOSE_LIST : BTRC_WIN_PURPOSE_READ) | FILE_READ_EA;
    if (writable) { access |= directory ? (FILE_WRITE_ATTRIBUTES | FILE_WRITE_EA) : GENERIC_WRITE; }
    BtrcWinFileOpen options = {access, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        create ? FILE_OPEN_IF : FILE_OPEN, BTRC_WIN_SHAPE_ANY, NULL};
    return btrcWinOpenPathOptions(path, &options, handle);
}

static inline int btrcHeldWinWrite(void *handle, long long offset, const char *data, int size, int *done) {
    return btrcWinWriteAt(handle, offset, data, size, done);
}

static inline int btrcHeldWinResize(void *handle, long long size) {
    FILE_END_OF_FILE_INFO eof;
    eof.EndOfFile.QuadPart = size;
    return SetFileInformationByHandle(handle, FileEndOfFileInfo, &eof, sizeof eof) ? 0 : (int)GetLastError();
}

static inline int btrcHeldWinStorageError(void) {
    DWORD code = GetLastError();
    return (int)(code ? code : ERROR_GEN_FAILURE);
}

static inline int btrcHeldWinStorage(void *handle, long long *fields) {
    FILE_BASIC_INFO basic;
    FILE_STANDARD_INFO standard;
    if (!GetFileInformationByHandleEx(handle, FileBasicInfo, &basic, sizeof basic) ||
        !GetFileInformationByHandleEx(handle, FileStandardInfo, &standard, sizeof standard)) {
        return btrcHeldWinStorageError();
    }
    long long seconds, nanos;
    fields[0] = standard.AllocationSize.QuadPart;
    if (!standard.Directory && (basic.FileAttributes & (FILE_ATTRIBUTE_SPARSE_FILE | FILE_ATTRIBUTE_COMPRESSED))) {
        FILE_COMPRESSION_INFO physical;
        if (!GetFileInformationByHandleEx(handle, FileCompressionInfo, &physical, sizeof physical)) {
            return btrcHeldWinStorageError();
        }
        fields[0] = physical.CompressedFileSize.QuadPart;
    }
    fields[1] = standard.NumberOfLinks;
    btrcWinUnixTime(basic.LastWriteTime.QuadPart, &seconds, &nanos);
    fields[2] = seconds * 1000 + nanos / 1000000;
    btrcWinUnixTime(basic.LastAccessTime.QuadPart, &fields[3], &nanos);
    return 0;
}

static inline int btrcHeldWinTime(void *handle, long long value, int accessed) {
    long long scale = accessed ? BTRC_WIN_TICKS_PER_SECOND : 10000;
    if (value <= -BTRC_WIN_EPOCH_TICKS / scale || value > (LLONG_MAX - BTRC_WIN_EPOCH_TICKS) / scale) {
        return ERROR_INVALID_PARAMETER;
    }
    unsigned long long ticks = (unsigned long long)(value * scale + BTRC_WIN_EPOCH_TICKS);
    FILETIME time = {(DWORD)ticks, (DWORD)(ticks >> 32)};
    return SetFileTime(handle, NULL, accessed ? &time : NULL, accessed ? NULL : &time) ? 0 : (int)GetLastError();
}

/* A lease uses a marker byte outside normal file data.
 * Windows enforces mandatory byte-range locks even for cooperating readers. */
static inline int btrcHeldWinLock(void *handle, int acquire, int shared) {
    OVERLAPPED range = {0};
    range.OffsetHigh = 0x7fffffffu;
    range.Offset = 0xfffffffeu;
    DWORD flags = LOCKFILE_FAIL_IMMEDIATELY | (shared ? 0 : LOCKFILE_EXCLUSIVE_LOCK);
    BOOL ok = acquire ? LockFileEx(handle, flags, 0, 1, 0, &range) : UnlockFileEx(handle, 0, 1, 0, &range);
    return ok ? 0 : (int)GetLastError();
}

/* Mark the stream before extending EOF. Marking an already allocated range
 * sparse does not turn the bytes in that range into a hole. */
static inline int btrcHeldWinSparse(void *handle) {
    DWORD received = 0;
    return DeviceIoControl(handle, FSCTL_SET_SPARSE, NULL, 0, NULL, 0, &received, NULL)
        ? 0 : (int)GetLastError();
}

static inline int btrcHeldWinPunch(void *handle, long long offset, long long length) {
    int status = btrcHeldWinSparse(handle);
    if (status != 0) { return status; }
    FILE_ZERO_DATA_INFORMATION zero;
    zero.FileOffset.QuadPart = offset;
    zero.BeyondFinalZero.QuadPart = offset + length;
    DWORD received = 0;
    return DeviceIoControl(handle, FSCTL_SET_ZERO_DATA, &zero, sizeof zero, NULL, 0, &received, NULL)
        ? 0 : (int)GetLastError();
}

/* Ask only for the first allocated run. A full output buffer can report
 * ERROR_MORE_DATA together with that run. Empty output means a hole to EOF. */
static inline int btrcHeldWinRange(void *handle, long long offset, long long end, long long *run) {
    FILE_ALLOCATED_RANGE_BUFFER query, found;
    query.FileOffset.QuadPart = offset;
    query.Length.QuadPart = end - offset;
    DWORD received = 0;
    if (!DeviceIoControl(handle, FSCTL_QUERY_ALLOCATED_RANGES, &query, sizeof query,
                         &found, sizeof found, &received, NULL)) {
        DWORD error = GetLastError();
        if (error != ERROR_MORE_DATA || received < sizeof found) { return (int)error; }
    }
    if (!received) { run[0] = run[1] = end; return 0; }
    if (received != sizeof found || found.FileOffset.QuadPart < 0 || found.Length.QuadPart <= 0 ||
        found.FileOffset.QuadPart > LLONG_MAX - found.Length.QuadPart) { return ERROR_INVALID_DATA; }
    run[0] = found.FileOffset.QuadPart;
    run[1] = run[0] + found.Length.QuadPart;
    return run[1] > offset ? 0 : ERROR_INVALID_DATA;
}

/* MinGW's user-mode headers expose FILE_FULL_EA_INFORMATION but not the
 * named query filter. Both records contain a NUL after the counted name. */
typedef struct {
    ULONG next;
    UCHAR length;
    char name[256];
} BtrcHeldWinFilter;
typedef NTSTATUS (NTAPI *BtrcHeldWinQueryEa)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG,
                                               BOOLEAN, PVOID, ULONG, PULONG, BOOLEAN);
typedef NTSTATUS (NTAPI *BtrcHeldWinSetEa)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG);

static inline int btrcHeldWinEaStatus(NTSTATUS status) {
    switch ((ULONG)status) {
        case 0: return 0;
        case 0xc0000051u: /* STATUS_NONEXISTENT_EA_ENTRY */
        case 0xc0000052u: /* STATUS_NO_EAS_ON_FILE */
        case 0x80000012u: /* STATUS_NO_MORE_EAS */
            return ERROR_FILE_NOT_FOUND;
        case 0xc000004fu: return ERROR_NOT_SUPPORTED; /* STATUS_EAS_NOT_SUPPORTED */
        case 0xc0000050u: /* STATUS_EA_TOO_LARGE */
        case 0xc0000023u: /* STATUS_BUFFER_TOO_SMALL */
        case 0x80000005u: /* STATUS_BUFFER_OVERFLOW */
            return ERROR_INSUFFICIENT_BUFFER;
        default: return btrcWinNtError(status);
    }
}

static inline int btrcHeldWinGet(void *handle, const char *name, char *data, int capacity, int *length) {
    BtrcHeldWinQueryEa query = (BtrcHeldWinQueryEa)btrcWinNtdll("NtQueryEaFile");
    if (!query) { return ERROR_NOT_SUPPORTED; }
    size_t n = strlen(name);
    if (!n || n > 255 || capacity < 0 || capacity > 65535) { return ERROR_INVALID_PARAMETER; }
    BtrcHeldWinFilter filter = {0};
    filter.length = (UCHAR)n;
    memcpy(filter.name, name, n);
    size_t start = offsetof(FILE_FULL_EA_INFORMATION, EaName) + n + 1;
    ULONG size = (ULONG)((start + 1 + (size_t)capacity + 3) & ~(size_t)3);
    FILE_FULL_EA_INFORMATION *entry = calloc(1, size);
    if (!entry) { return ERROR_NOT_ENOUGH_MEMORY; }
    IO_STATUS_BLOCK io = {0};
    int error = btrcHeldWinEaStatus(query(handle, &io, entry, size, TRUE, &filter,
        (ULONG)(offsetof(BtrcHeldWinFilter, name) + n + 1), NULL, TRUE));
    if (!error) {
        const char *value = (const char *)entry + start;
        if (!io.Information || !entry->EaValueLength) { error = ERROR_FILE_NOT_FOUND; }
        else if (entry->EaNameLength != n || io.Information < start + entry->EaValueLength ||
                 io.Information > size || *value != 1) { error = ERROR_INVALID_DATA; }
        else if ((int)entry->EaValueLength - 1 > capacity) { error = ERROR_INSUFFICIENT_BUFFER; }
        else {
            *length = (int)entry->EaValueLength - 1;
            if (*length) { memcpy(data, value + 1, (size_t)*length); }
        }
    }
    free(entry);
    return error;
}

/* An EA length of zero deletes the attribute. Frame every stored value
 * with a version byte so the empty byte string survives a round trip. */
static inline int btrcHeldWinSet(void *handle, const char *name, const char *data, int length, int remove) {
    BtrcHeldWinSetEa update = (BtrcHeldWinSetEa)btrcWinNtdll("NtSetEaFile");
    if (!update) { return ERROR_NOT_SUPPORTED; }
    size_t n = strlen(name);
    if (!n || n > 255 || length < 0) { return ERROR_INVALID_PARAMETER; }
    size_t start = offsetof(FILE_FULL_EA_INFORMATION, EaName) + n + 1;
    size_t bytes = remove ? 0 : (size_t)length + 1;
    if (start + bytes > 65535) { return ERROR_INSUFFICIENT_BUFFER; }
    ULONG size = (ULONG)(start + bytes);
    FILE_FULL_EA_INFORMATION *entry = calloc(1, size);
    if (!entry) { return ERROR_NOT_ENOUGH_MEMORY; }
    entry->EaNameLength = (UCHAR)n;
    entry->EaValueLength = (USHORT)bytes;
    memcpy((char *)entry + offsetof(FILE_FULL_EA_INFORMATION, EaName), name, n);
    if (!remove) {
        char *value = (char *)entry + start;
        *value = 1;
        if (length) { memcpy(value + 1, data, (size_t)length); }
    }
    IO_STATUS_BLOCK io = {0};
    int error = btrcHeldWinEaStatus(update(handle, &io, entry, size));
    free(entry);
    return error;
}

#endif
