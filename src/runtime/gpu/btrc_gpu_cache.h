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
#define BTRC_GPU_CACHE_FNV_PRIME  UINT64_C(1099511628211)
#define BTRC_GPU_PIPELINE_CACHE_DEFAULT_MAX_BYTES ((size_t)(16u * 1024u * 1024u))
#define BTRC_GPU_PIPELINE_CACHE_HARD_MAX_BYTES    ((size_t)(256u * 1024u * 1024u))

static inline uint64_t btrc_gpu_cache_fnv1a64(uint64_t hash, const void* data, size_t size) {
    const unsigned char* bytes = (const unsigned char*)data;
    for (size_t index = 0u; index < size; index++) {
        hash ^= (uint64_t)bytes[index];
        hash *= BTRC_GPU_CACHE_FNV_PRIME;
    }
    return hash;
}

static inline uint64_t btrc_gpu_cache_fnv1a64_str(uint64_t hash, const char* text) {
    if (text == NULL) { return hash; }
    return btrc_gpu_cache_fnv1a64(hash, text, strlen(text) + 1u);
}

static inline bool btrc_gpu_cache_env(const char* name, char* out, size_t cap, bool* found) {
    if (found != NULL) { *found = false; }
    if (out == NULL || cap == 0u) { return false; }
    out[0] = '\0';
#if defined(_WIN32)
    DWORD length = GetEnvironmentVariableA(name, out, (DWORD)cap);
    if (length == 0u) {
        if (GetLastError() == ERROR_ENVVAR_NOT_FOUND) { return false; }
        if (found != NULL) { *found = true; }
        return true;
    }
    if (length >= (DWORD)cap) {
        out[0] = '\0';
        return false;
    }
    if (found != NULL) { *found = true; }
    return true;
#else
    const char* value = getenv(name);
    if (value == NULL) { return false; }
    if (found != NULL) { *found = true; }
    size_t length = strlen(value);
    if (length >= cap) { return false; }
    memcpy(out, value, length + 1u);
    return true;
#endif
}

static inline bool btrc_gpu_cache_mkdir_p(const char* path) {
    if (path == NULL || path[0] == '\0') { return false; }
#if defined(__EMSCRIPTEN__)
    (void)path;
    return false;
#else
    char work[1024];
    size_t length = strlen(path);
    if (length == 0u || length >= sizeof work) { return false; }
    memcpy(work, path, length + 1u);
    while (length > 1u && (work[length - 1u] == '/' || work[length - 1u] == '\\')) {
#if defined(_WIN32)
        if (length == 3u && work[1] == ':') { break; }
#endif
        work[--length] = '\0';
    }
    size_t start = 1u;
#if defined(_WIN32)
    if (length >= 3u && work[1] == ':') { start = 3u; }
#endif
    for (size_t index = start; index <= length; index++) {
        bool sep = work[index] == '/' || work[index] == '\\' || work[index] == '\0';
        if (!sep) { continue; }
        char saved = work[index];
        work[index] = '\0';
#if defined(_WIN32)
        if (!CreateDirectoryA(work, NULL)) {
            DWORD err = GetLastError();
            if (err != ERROR_ALREADY_EXISTS) {
                DWORD attrs = GetFileAttributesA(work);
                if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0u) {
                    return false;
                }
            }
        }
#else
        if (mkdir(work, 0755) != 0 && errno != EEXIST) { return false; }
#endif
        work[index] = saved;
    }
    return true;
#endif
}

static inline void btrc_gpu_cache_trim_trailing_sep(char* path) {
    size_t length = strlen(path);
    while (length > 1u && (path[length - 1u] == '/' || path[length - 1u] == '\\')) {
#if defined(_WIN32)
        if (length == 3u && path[1] == ':') { break; }
#endif
        path[--length] = '\0';
    }
}

static inline bool btrc_gpu_cache_resolve_dir(char* out, size_t cap) {
    if (out == NULL || cap < 32u) { return false; }
    out[0] = '\0';
#if defined(__EMSCRIPTEN__)
    return false;
#else
    char value[768];
    bool found = false;
    if (btrc_gpu_cache_env("BTRC_GPU_PIPELINE_CACHE", value, sizeof value, &found) && found) {
        if (strcmp(value, "0") == 0 || strcmp(value, "off") == 0 || strcmp(value, "false") == 0) {
            return false;
        }
    }
    if (btrc_gpu_cache_env("BTRC_GPU_PIPELINE_CACHE_DIR", value, sizeof value, &found) && found) {
        if (value[0] == '\0') { return false; }
        int written = snprintf(out, cap, "%s", value);
        if (written <= 0 || (size_t)written >= cap) {
            out[0] = '\0';
            return false;
        }
        return btrc_gpu_cache_mkdir_p(out);
    }
#if defined(_WIN32)
    if (btrc_gpu_cache_env("LOCALAPPDATA", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        /* Match ApplicationDirectories.cacheRoot() (%LOCALAPPDATA%\Cache) so
         * the cache never collides with private stateRoot (%LOCALAPPDATA%\btrc). */
        int written = snprintf(out, cap, "%s\\Cache\\btrc\\gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("TEMP", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        int written = snprintf(out, cap, "%s\\btrc-gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
#elif defined(__APPLE__)
    if (btrc_gpu_cache_env("HOME", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        int written = snprintf(out, cap, "%s/Library/Caches/btrc/gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("TMPDIR", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        int written = snprintf(out, cap, "%s/btrc-gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
#else
    if (btrc_gpu_cache_env("XDG_CACHE_HOME", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        int written = snprintf(out, cap, "%s/btrc/gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("HOME", value, sizeof value, &found) && found && value[0] != '\0') {
        btrc_gpu_cache_trim_trailing_sep(value);
        int written = snprintf(out, cap, "%s/.cache/btrc/gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
#endif
    out[0] = '\0';
    return false;
#endif
}

static inline bool btrc_gpu_cache_temp_path(const char* path, char* out, size_t cap) {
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

static inline size_t btrc_gpu_cache_max_bytes(void) {
    char value[64];
    bool found = false;
    if (!btrc_gpu_cache_env("BTRC_GPU_PIPELINE_CACHE_MAX_BYTES", value, sizeof value, &found) || !found || value[0] == '\0') {
        return BTRC_GPU_PIPELINE_CACHE_DEFAULT_MAX_BYTES;
    }
    if (value[0] == '-' || value[0] == '+') { return BTRC_GPU_PIPELINE_CACHE_DEFAULT_MAX_BYTES; }
    char* end = NULL;
    unsigned long long parsed = strtoull(value, &end, 10);
    if (end == value || end == NULL || *end != '\0') { return BTRC_GPU_PIPELINE_CACHE_DEFAULT_MAX_BYTES; }
    if (parsed == 0ull) { return 0u; }
    if (parsed > (unsigned long long)BTRC_GPU_PIPELINE_CACHE_HARD_MAX_BYTES) {
        return BTRC_GPU_PIPELINE_CACHE_HARD_MAX_BYTES;
    }
    return (size_t)parsed;
}

static inline uint64_t btrc_gpu_cache_app_key(void) {
    char value[1024];
    bool found = false;
    if (btrc_gpu_cache_env("BTRC_GPU_PIPELINE_CACHE_KEY", value, sizeof value, &found) && found && value[0] != '\0') {
        uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "env-key");
        return btrc_gpu_cache_fnv1a64_str(hash, value);
    }
#if defined(_WIN32)
    DWORD length = GetModuleFileNameA(NULL, value, (DWORD)(sizeof value));
    if (length > 0u && length < (DWORD)(sizeof value)) {
        uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "exe");
        return btrc_gpu_cache_fnv1a64(hash, value, (size_t)length);
    }
#elif defined(__APPLE__)
    uint32_t size = (uint32_t)(sizeof value);
    if (_NSGetExecutablePath(value, &size) == 0 && value[0] != '\0') {
        uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "exe");
        return btrc_gpu_cache_fnv1a64_str(hash, value);
    }
    if (size > (uint32_t)(sizeof value) && size <= 65536u) {
        char* dynamicPath = (char*)malloc((size_t)size);
        if (dynamicPath != NULL) {
            uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "default-app");
            if (_NSGetExecutablePath(dynamicPath, &size) == 0 && dynamicPath[0] != '\0') {
                hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "exe");
                hash = btrc_gpu_cache_fnv1a64_str(hash, dynamicPath);
            }
            free(dynamicPath);
            return hash;
        }
    }
#elif defined(__linux__) && (defined(__USE_XOPEN2K) || defined(__USE_XOPEN_EXTENDED) || defined(__USE_MISC) || (!defined(__GLIBC__) && ((defined(_POSIX_C_SOURCE) && _POSIX_C_SOURCE >= 200112L) || defined(_DEFAULT_SOURCE) || defined(_GNU_SOURCE) || (defined(_XOPEN_SOURCE) && _XOPEN_SOURCE >= 500))))
    ssize_t length = readlink("/proc/self/exe", value, sizeof value - 1u);
    if (length > 0) {
        value[(size_t)length] = '\0';
        uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "exe");
        return btrc_gpu_cache_fnv1a64(hash, value, (size_t)length);
    }
#elif defined(__linux__)
    /* Pure ISO C11 fallback when <unistd.h> hides readlink(2) without POSIX feature macros. */
    FILE* cmdline = fopen("/proc/self/cmdline", "rb");
    if (cmdline != NULL) {
        size_t got = fread(value, 1u, sizeof value - 1u, cmdline);
        fclose(cmdline);
        if (got > 0u) {
            value[got] = '\0';
            size_t length = strlen(value);
            if (length > 0u) {
                uint64_t hash = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "exe");
                return btrc_gpu_cache_fnv1a64(hash, value, length);
            }
        }
    }
#endif
    return btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "default-app");
}

static inline bool btrc_gpu_cache_file_size(const char* path, size_t* outSize) {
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

static inline void btrc_gpu_cache_remove(const char* path) {
    if (path == NULL || path[0] == '\0') { return; }
#if defined(_WIN32)
    (void)DeleteFileA(path);
#elif !defined(__EMSCRIPTEN__)
    (void)unlink(path);
#endif
}

static inline bool btrc_gpu_cache_read_file(const char* path, void** outBytes, size_t* outSize, size_t maxBytes) {
    if (outBytes != NULL) { *outBytes = NULL; }
    if (outSize != NULL) { *outSize = 0u; }
    if (path == NULL || path[0] == '\0' || outBytes == NULL || outSize == NULL || maxBytes == 0u) { return false; }
    size_t probed = 0u;
    if (btrc_gpu_cache_file_size(path, &probed)) {
        if (probed == 0u || probed > maxBytes) {
            btrc_gpu_cache_remove(path);
            return false;
        }
    }
#if defined(_WIN32)
    HANDLE file = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) { return false; }
    LARGE_INTEGER rawSize;
    if (!GetFileSizeEx(file, &rawSize) || rawSize.QuadPart <= 0 || (uint64_t)rawSize.QuadPart > (uint64_t)maxBytes) {
        CloseHandle(file);
        btrc_gpu_cache_remove(path);
        return false;
    }
    size_t size = (size_t)rawSize.QuadPart;
    void* bytes = malloc(size);
    if (bytes == NULL) {
        CloseHandle(file);
        return false;
    }
    size_t offset = 0u;
    bool ok = true;
    const size_t chunkLimit = (size_t)0x40000000u;
    while (offset < size) {
        size_t remaining = size - offset;
        DWORD chunk = remaining > chunkLimit ? (DWORD)chunkLimit : (DWORD)remaining;
        DWORD got = 0u;
        if (!ReadFile(file, (unsigned char*)bytes + offset, chunk, &got, NULL) || got == 0u) {
            ok = false;
            break;
        }
        offset += (size_t)got;
    }
    CloseHandle(file);
    if (!ok) {
        free(bytes);
        return false;
    }
    *outBytes = bytes;
    *outSize = size;
    return true;
#else
    FILE* file = fopen(path, "rb");
    if (file == NULL) { return false; }
    if (fseek(file, 0L, SEEK_END) != 0) {
        fclose(file);
        return false;
    }
    long rawSize = ftell(file);
    if (rawSize <= 0L || (size_t)rawSize > maxBytes || fseek(file, 0L, SEEK_SET) != 0) {
        fclose(file);
        if (rawSize <= 0L || (size_t)rawSize > maxBytes) { btrc_gpu_cache_remove(path); }
        return false;
    }
    size_t size = (size_t)rawSize;
    void* bytes = malloc(size);
    if (bytes == NULL) {
        fclose(file);
        return false;
    }
    bool ok = fread(bytes, 1u, size, file) == size;
    fclose(file);
    if (!ok) {
        free(bytes);
        return false;
    }
    *outBytes = bytes;
    *outSize = size;
    return true;
#endif
}

static inline bool btrc_gpu_cache_write_atomic(const char* path, const void* bytes, size_t size) {
    if (path == NULL || path[0] == '\0' || bytes == NULL || size == 0u) { return false; }
    size_t cap = btrc_gpu_cache_max_bytes();
    if (cap == 0u || size > cap) { return false; }
#if defined(__EMSCRIPTEN__)
    return false;
#else
    char tmp[1280];
    if (!btrc_gpu_cache_temp_path(path, tmp, sizeof tmp)) { return false; }
#if defined(_WIN32)
    HANDLE file = CreateFileA(tmp, GENERIC_WRITE, 0u, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) { return false; }
    size_t offset = 0u;
    bool ok = true;
    const size_t chunkLimit = (size_t)0x40000000u;
    while (offset < size) {
        size_t remaining = size - offset;
        DWORD chunk = remaining > chunkLimit ? (DWORD)chunkLimit : (DWORD)remaining;
        DWORD wrote = 0u;
        if (!WriteFile(file, (const unsigned char*)bytes + offset, chunk, &wrote, NULL) || wrote == 0u) {
            ok = false;
            break;
        }
        offset += (size_t)wrote;
    }
    if (ok && !FlushFileBuffers(file)) { ok = false; }
    if (!CloseHandle(file)) { ok = false; }
    if (!ok) {
        DeleteFileA(tmp);
        return false;
    }
    if (!MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING)) {
        DeleteFileA(tmp);
        return false;
    }
    return true;
#else
    FILE* file = fopen(tmp, "wb");
    if (file == NULL) { return false; }
    bool ok = fwrite(bytes, 1u, size, file) == size && fflush(file) == 0;
    if (fclose(file) != 0) { ok = false; }
    if (!ok) {
        unlink(tmp);
        return false;
    }
    if (rename(tmp, path) != 0) {
        unlink(tmp);
        return false;
    }
    return true;
#endif
#endif
}

#endif /* BTRC_GPU_CACHE_H */
