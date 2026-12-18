/* btrc-native-justification: abi — the pipeline cache file helpers the native Metal, Vulkan and Direct3D 12 backends call before their driver objects exist in btrc. */
/* Persistent on-disk GPU pipeline cache helpers.
 *
 * Shared by the Metal (MTLBinaryArchive), Vulkan (VkPipelineCache), and
 * Direct3D 12 (D3D12_CACHED_PIPELINE_STATE) backends. Every operation degrades
 * silently on permission or I/O failure so a read-only environment or corrupt
 * file never prevents opening a GPU device or compiling a pipeline.
 *
 * Environment controls:
 *   BTRC_GPU_PIPELINE_CACHE=0|off|false    disables on-disk persistence.
 *   BTRC_GPU_PIPELINE_CACHE_DIR=<path>     overrides the cache directory (an
 *                                          empty string disables persistence).
 *   BTRC_GPU_PIPELINE_CACHE_KEY=<string>   overrides the per-application key
 *                                          (defaults to executable path).
 *   BTRC_GPU_PIPELINE_CACHE_MAX_BYTES=<n>  hard cap on loaded/saved archive
 *                                          size in bytes (default 16 MiB;
 *                                          0 disables persistence).
 *
 * Strict C11; links only kernel32 on Windows and libc on POSIX.
 */
#ifndef BTRC_GPU_CACHE_H
#define BTRC_GPU_CACHE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#include <windows.h>
#elif defined(__APPLE__)
#include <errno.h>
#include <mach-o/dyld.h>
#include <sys/stat.h>
#include <unistd.h>
#elif !defined(__EMSCRIPTEN__)
#include <errno.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#define BTRC_GPU_CACHE_FNV_OFFSET UINT64_C(14695981039346656037)

/* Only target discovery, native path APIs and file handles live here.
 * PipelineCachePolicy owns the key format, bounds and publication. */
#define gpuCacheSeed() BTRC_GPU_CACHE_FNV_OFFSET
#ifdef __EMSCRIPTEN__
#define gpuCacheAvailable() false
#else
#define gpuCacheAvailable() true
#endif
#ifdef _WIN32
#define gpuCacheWindows() true
#else
#define gpuCacheWindows() false
#endif
#ifdef __APPLE__
#define gpuCacheApple() true
#else
#define gpuCacheApple() false
#endif

static inline bool gpuCacheEnvironment(const char* name, char* dest, size_t capacity) {
    dest[0] = '\0';
#ifdef _WIN32
    SetLastError(ERROR_SUCCESS);
    DWORD length = GetEnvironmentVariableA(name, dest, (DWORD)capacity);
    if (!length) return GetLastError() == ERROR_SUCCESS;
    return length < capacity;
#else
    const char* value = getenv(name);
    if (!value) return false;
    size_t length = strlen(value);
    if (length >= capacity) return false;
    memcpy(dest, value, length + 1u);
    return true;
#endif
}

static inline bool gpuCacheCreateDirectory(const char* path) {
#ifdef _WIN32
    if (CreateDirectoryA(path, NULL)) return true;
    DWORD attrs = GetFileAttributesA(path);
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0u;
#elif defined(__EMSCRIPTEN__)
    (void)path;
    return false;
#else
    if (mkdir(path, 0755) == 0) return true;
    struct stat info;
    return errno == EEXIST && stat(path, &info) == 0 && S_ISDIR(info.st_mode);
#endif
}

static inline size_t gpuCacheExecutable(char* dest, size_t capacity) {
#ifdef _WIN32
    DWORD used = GetModuleFileNameA(NULL, dest, (DWORD)capacity);
    return used < capacity ? used : 0;
#elif defined(__APPLE__)
    uint32_t needed = (uint32_t)capacity;
    if (_NSGetExecutablePath(dest, &needed)) return needed > capacity ? needed : 0;
    return dest[0] ? strlen(dest) + 1u : 0;
#elif defined(__linux__) && (defined(__USE_XOPEN2K) || defined(__USE_XOPEN_EXTENDED) || defined(__USE_MISC) || (!defined(__GLIBC__) && ((defined(_POSIX_C_SOURCE) && _POSIX_C_SOURCE >= 200112L) || defined(_DEFAULT_SOURCE) || defined(_GNU_SOURCE) || (defined(_XOPEN_SOURCE) && _XOPEN_SOURCE >= 500))))
    ssize_t used = readlink("/proc/self/exe", dest, capacity - 1u);
    return used > 0 ? (size_t)used : 0;
#elif defined(__linux__)
    /* ISO C11 can hide readlink when feature macros are absent. */
    FILE* cmdline = fopen("/proc/self/cmdline", "rb");
    if (!cmdline) return 0;
    size_t used = fread(dest, 1u, capacity - 1u, cmdline);
    fclose(cmdline);
    dest[used] = '\0';
    return strlen(dest);
#else
    (void)dest;
    (void)capacity;
    return 0;
#endif
}

static inline bool gpu_cache_temp_path(const char* path, char* out, size_t cap) {
    if (path == NULL || out == NULL || cap == 0u) { return false; }
    int stackMarker = 0;
#if defined(_WIN32)
    unsigned long pid = (unsigned long)GetCurrentProcessId();
#elif defined(__EMSCRIPTEN__)
    unsigned long pid = 0ul;
#else
    unsigned long pid = (unsigned long)getpid();
#endif
    unsigned long long tag = (unsigned long long)(uintptr_t)&stackMarker;
    int written = snprintf(out, cap, "%s.tmp.%lu.%llx", path, pid, tag);
    return written > 0 && (size_t)written < cap;
}

static inline bool gpu_cache_file_size(const char* path, size_t* outSize) {
    if (outSize != NULL) { *outSize = 0u; }
    if (path == NULL || path[0] == '\0' || outSize == NULL) { return false; }
#if defined(_WIN32)
    WIN32_FILE_ATTRIBUTE_DATA attrs;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &attrs)) { return false; }
    if ((attrs.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0u) { return false; }
    uint64_t combined = ((uint64_t)attrs.nFileSizeHigh << 32) | (uint64_t)attrs.nFileSizeLow;
    if (combined > (uint64_t)SIZE_MAX) { return false; }
    *outSize = (size_t)combined;
    return true;
#elif defined(__EMSCRIPTEN__)
    return false;
#else
    struct stat info;
    if (stat(path, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 0) { return false; }
    if ((uint64_t)info.st_size > (uint64_t)SIZE_MAX) { return false; }
    *outSize = (size_t)info.st_size;
    return true;
#endif
}

static inline void gpu_cache_remove(const char* path) {
    if (path == NULL || path[0] == '\0') { return; }
#if defined(_WIN32)
    (void)DeleteFileA(path);
#elif !defined(__EMSCRIPTEN__)
    (void)unlink(path);
#endif
}

#ifdef _WIN32
static inline void* gpuCacheOpen(const char* path, bool write) {
    HANDLE file = CreateFileA(path, write ? GENERIC_WRITE : GENERIC_READ,
        write ? 0 : FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        NULL, write ? CREATE_NEW : OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    return file == INVALID_HANDLE_VALUE ? NULL : file;
}

static inline bool gpuCacheSize(void* file, uint64_t* size) {
    LARGE_INTEGER raw;
    if (!GetFileSizeEx(file, &raw) || raw.QuadPart < 0) return false;
    *size = (uint64_t)raw.QuadPart;
    return true;
}

static inline size_t gpuCacheRead(void* file, void* data, size_t offset, size_t count) {
    DWORD got = 0;
    if (!ReadFile(file, (unsigned char*)data + offset, (DWORD)count, &got, NULL)) return 0;
    return got;
}

static inline size_t gpuCacheWrite(void* file, const void* data, size_t offset, size_t count) {
    DWORD wrote = 0;
    if (!WriteFile(file, (const unsigned char*)data + offset, (DWORD)count, &wrote, NULL)) return 0;
    return wrote;
}

#define gpuCacheFlush(file) (FlushFileBuffers(file) != 0)
#define gpuCacheClose(file) (CloseHandle(file) != 0)
#define gpuCacheReplace(tmp, path) (MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING) != 0)
#else
static inline void* gpuCacheOpen(const char* path, bool write) {
    return fopen(path, write ? "wbx" : "rb");
}

static inline bool gpuCacheSize(void* handle, uint64_t* size) {
    FILE* file = (FILE*)handle;
    if (fseek(file, 0L, SEEK_END) != 0) return false;
    long length = ftell(file);
    if (length < 0 || fseek(file, 0L, SEEK_SET) != 0) return false;
    *size = (uint64_t)length;
    return true;
}

static inline size_t gpuCacheRead(void* file, void* data, size_t offset, size_t count) {
    return fread((unsigned char*)data + offset, 1u, count, (FILE*)file);
}

static inline size_t gpuCacheWrite(void* file, const void* data, size_t offset, size_t count) {
    return fwrite((const unsigned char*)data + offset, 1u, count, (FILE*)file);
}

#define gpuCacheFlush(file) (fflush((FILE*)(file)) == 0)
#define gpuCacheClose(file) (fclose((FILE*)(file)) == 0)
#define gpuCacheReplace(tmp, path) (rename(tmp, path) == 0)
#endif

#include "PipelineCachePolicy.generated.h"

#endif /* BTRC_GPU_CACHE_H */
