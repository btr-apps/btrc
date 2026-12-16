/* FileSystem.cloneFile and FileSystem.renameNoReplace for Windows: ReFS block
 * cloning with a streamed copy behind it, and MoveFileExW without
 * MOVEFILE_REPLACE_EXISTING. */
#include <windows.h>
#include <winioctl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../FileTransfer.h"

#ifndef FILE_SUPPORTS_BLOCK_REFCOUNTING
#define FILE_SUPPORTS_BLOCK_REFCOUNTING 0x08000000u
#endif
#ifndef FSCTL_DUPLICATE_EXTENTS_TO_FILE
#define FSCTL_DUPLICATE_EXTENTS_TO_FILE CTL_CODE(FILE_DEVICE_FILE_SYSTEM, 209, METHOD_BUFFERED, FILE_WRITE_DATA)
#endif
#ifndef FSCTL_GET_INTEGRITY_INFORMATION
#define FSCTL_GET_INTEGRITY_INFORMATION CTL_CODE(FILE_DEVICE_FILE_SYSTEM, 159, METHOD_BUFFERED, FILE_ANY_ACCESS)
#endif
#ifndef FSCTL_SET_INTEGRITY_INFORMATION
#define FSCTL_SET_INTEGRITY_INFORMATION CTL_CODE(FILE_DEVICE_FILE_SYSTEM, 160, METHOD_BUFFERED, FILE_READ_DATA | FILE_WRITE_DATA)
#endif

/* The layouts of DUPLICATE_EXTENTS_DATA and the integrity buffers, spelled
 * out because older MinGW headers lack them. */
typedef struct {
    HANDLE fileHandle;
    LARGE_INTEGER sourceFileOffset;
    LARGE_INTEGER targetFileOffset;
    LARGE_INTEGER byteCount;
} BtrcDuplicateExtents;

typedef struct {
    WORD checksumAlgorithm;
    WORD reserved;
    DWORD flags;
    DWORD checksumChunkSizeInBytes;
    DWORD clusterSizeInBytes;
} BtrcIntegrityGet;

typedef struct {
    WORD checksumAlgorithm;
    WORD reserved;
    DWORD flags;
} BtrcIntegritySet;

#include "FileTransferPolicy.generated.h"

_Static_assert((int)CLONE_SHARED == BTRC_FILE_CLONE_SHARED && (int)CLONE_COPIED == BTRC_FILE_CLONE_COPIED &&
    (int)CLONE_FAILED == BTRC_FILE_CLONE_FAILED, "clone result ABI");
_Static_assert((int)RENAME_DONE == BTRC_FILE_RENAME_DONE && (int)RENAME_EXISTS == BTRC_FILE_RENAME_EXISTS &&
    (int)RENAME_CROSS_DEVICE == BTRC_FILE_RENAME_CROSS_DEVICE && (int)RENAME_FAILED == BTRC_FILE_RENAME_FAILED,
    "rename result ABI");
_Static_assert(WIN_MEMORY == ERROR_NOT_ENOUGH_MEMORY && WIN_DIFFERENT_VOLUME == ERROR_NOT_SAME_DEVICE &&
    WIN_EXISTS == ERROR_FILE_EXISTS && WIN_ALREADY_EXISTS == ERROR_ALREADY_EXISTS, "Windows file errors");

static void transferFail(char **message, const char *format, const char *first, const char *second, int error) {
    if (message == NULL) return;
    char text[1024];
    int written;
    if (second) written = snprintf(text, sizeof(text), format, first, second, (unsigned long)(DWORD)error);
    else if (first) written = snprintf(text, sizeof(text), format, first, (unsigned long)(DWORD)error);
    else written = snprintf(text, sizeof(text), "%s", format);
    if (written < 0) text[0] = 0;
    size_t length = strlen(text);
    char *copy = (char *)malloc(length + 1u);
    if (copy != NULL) memcpy(copy, text, length + 1u);
    *message = copy;
}

static wchar_t *transferWide(const char *utf8) {
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, NULL, 0);
    if (count <= 0) return NULL;
    wchar_t *wide = (wchar_t *)malloc((size_t)count * sizeof(wchar_t));
    if (wide == NULL) return NULL;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, wide, count) <= 0) {
        free(wide);
        return NULL;
    }
    return wide;
}

static int transferCandidate(wchar_t *candidate, size_t capacity, const wchar_t *destination, int directory, int attempt) {
    int written = _snwprintf(candidate, capacity, L"%.*ls.%ls.clone.%lu.%d", directory, destination,
        destination + directory, (unsigned long)GetCurrentProcessId(), attempt);
    return written >= 0 && (size_t)written < capacity;
}

/* Returns the cluster size once both files are ready. Both files must be on one
 * ReFS volume and agree on integrity streams; any refusal is a plain 0 and
 * the caller copies instead. */
static long long transferPrepareExtents(void *source, void *target, long long size) {
    DWORD flags = 0u;
    DWORD sourceSerial = 0u;
    DWORD targetSerial = 0u;
    if (!GetVolumeInformationByHandleW(source, NULL, 0u, &sourceSerial, NULL, &flags, NULL, 0u)) return 0;
    if ((flags & FILE_SUPPORTS_BLOCK_REFCOUNTING) == 0u) return 0;
    if (!GetVolumeInformationByHandleW(target, NULL, 0u, &targetSerial, NULL, NULL, NULL, 0u) || targetSerial != sourceSerial) return 0;

    DWORD returned = 0u;
    BtrcIntegrityGet integrity;
    memset(&integrity, 0, sizeof(integrity));
    if (!DeviceIoControl(source, FSCTL_GET_INTEGRITY_INFORMATION, NULL, 0u, &integrity, sizeof(integrity), &returned, NULL)) return 0;
    if (integrity.clusterSizeInBytes == 0u) return 0;
    BtrcIntegritySet wanted;
    wanted.checksumAlgorithm = integrity.checksumAlgorithm;
    wanted.reserved = 0;
    wanted.flags = integrity.flags;
    if (!DeviceIoControl(target, FSCTL_SET_INTEGRITY_INFORMATION, &wanted, sizeof(wanted), NULL, 0u, &returned, NULL)) return 0;

    BY_HANDLE_FILE_INFORMATION information;
    if (GetFileInformationByHandle(source, &information) && (information.dwFileAttributes & FILE_ATTRIBUTE_SPARSE_FILE) != 0u) {
        if (!DeviceIoControl(target, FSCTL_SET_SPARSE, NULL, 0u, NULL, 0u, &returned, NULL)) return 0;
    }
    LARGE_INTEGER end;
    end.QuadPart = size;
    if (!SetFilePointerEx(target, end, NULL, FILE_BEGIN) || !SetEndOfFile(target)) return 0;

    return (long long)integrity.clusterSizeInBytes;
}

static int transferExtent(void *source, void *target, long long offset, long long bytes) {
    BtrcDuplicateExtents request;
    request.fileHandle = source;
    request.sourceFileOffset.QuadPart = offset;
    request.targetFileOffset.QuadPart = offset;
    request.byteCount.QuadPart = bytes;
    DWORD returned = 0;
    return DeviceIoControl(target, FSCTL_DUPLICATE_EXTENTS_TO_FILE, &request, sizeof(request), NULL, 0u, &returned, NULL);
}

static int transferReset(void *source, void *target) {
    LARGE_INTEGER start;
    start.QuadPart = 0;
    return SetFilePointerEx(source, start, NULL, FILE_BEGIN) &&
        SetFilePointerEx(target, start, NULL, FILE_BEGIN) && SetEndOfFile(target);
}

static int transferRead(void *file, char *buffer, int capacity) {
    DWORD got = 0;
    return ReadFile(file, buffer, (DWORD)capacity, &got, NULL) ? (int)got : -1;
}

static int transferWrite(void *file, const char *buffer, int length) {
    DWORD put = 0;
    if (!WriteFile(file, buffer, (DWORD)length, &put, NULL)) return -1;
    if (put == 0) SetLastError(ERROR_WRITE_FAULT);
    return (int)put;
}

static void *transferOpen(const wchar_t *path) {
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, NULL,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static long long transferSize(void *file) {
    BY_HANDLE_FILE_INFORMATION info;
    LARGE_INTEGER size;
    if (!GetFileInformationByHandle(file, &info) || (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ||
        GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &size)) return -1;
    return size.QuadPart;
}

static void *transferCreate(const wchar_t *path) {
    HANDLE file = CreateFileW(path, GENERIC_READ | GENERIC_WRITE | DELETE, 0u, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static int transferFlush(void *file) { return FlushFileBuffers(file); }
static void transferClose(void *file) { CloseHandle(file); }
static void transferRemove(const wchar_t *path) { DeleteFileW(path); }
static int transferError(void) {
    DWORD code = GetLastError();
    return code == ERROR_SUCCESS ? ERROR_GEN_FAILURE : (int)code;
}

/* No MOVEFILE_COPY_ALLOWED. The exclusive form must stay a single rename. */
static int transferMove(const wchar_t *source, const wchar_t *destination, int replace) {
    DWORD flags = MOVEFILE_WRITE_THROUGH | (replace ? MOVEFILE_REPLACE_EXISTING : 0u);
    return MoveFileExW(source, destination, flags) ? 0 : transferError();
}
