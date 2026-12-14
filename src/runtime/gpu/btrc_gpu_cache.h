/* Persistent on-disk GPU pipeline cache helpers.
 *
 * Shared by the Metal (MTLBinaryArchive), Vulkan (VkPipelineCache), and
 * Direct3D 12 (D3D12_CACHED_PIPELINE_STATE) backends. Every operation degrades
 * silently on permission or I/O failure so a read-only environment or corrupt
 * file never prevents opening a GPU device or compiling a pipeline.
 *
 * Environment controls:
 *   BTRC_GPU_PIPELINE_CACHE=0|off|false  disables on-disk persistence.
 *   BTRC_GPU_PIPELINE_CACHE_DIR=<path>   overrides the cache directory (an
 *                                        empty string disables persistence).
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
#elif !defined(__EMSCRIPTEN__)
#include <errno.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#define BTRC_GPU_CACHE_FNV_OFFSET UINT64_C(14695981039346656037)
#define BTRC_GPU_CACHE_FNV_PRIME  UINT64_C(1099511628211)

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
        int written = snprintf(out, cap, "%s\\btrc\\gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("TEMP", value, sizeof value, &found) && found && value[0] != '\0') {
        int written = snprintf(out, cap, "%s\\btrc-gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
#elif defined(__APPLE__)
    if (btrc_gpu_cache_env("HOME", value, sizeof value, &found) && found && value[0] != '\0') {
        int written = snprintf(out, cap, "%s/Library/Caches/btrc/gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("TMPDIR", value, sizeof value, &found) && found && value[0] != '\0') {
        int written = snprintf(out, cap, "%s/btrc-gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
#else
    if (btrc_gpu_cache_env("XDG_CACHE_HOME", value, sizeof value, &found) && found && value[0] != '\0') {
        int written = snprintf(out, cap, "%s/btrc/gpu-pipelines", value);
        if (written > 0 && (size_t)written < cap && btrc_gpu_cache_mkdir_p(out)) { return true; }
    }
    if (btrc_gpu_cache_env("HOME", value, sizeof value, &found) && found && value[0] != '\0') {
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

static inline bool btrc_gpu_cache_read_file(const char* path, void** outBytes, size_t* outSize, size_t maxBytes) {
    if (outBytes != NULL) { *outBytes = NULL; }
    if (outSize != NULL) { *outSize = 0u; }
    if (path == NULL || path[0] == '\0' || outBytes == NULL || outSize == NULL) { return false; }
#if defined(_WIN32)
    HANDLE file = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) { return false; }
    LARGE_INTEGER rawSize;
    if (!GetFileSizeEx(file, &rawSize) || rawSize.QuadPart <= 0 || (uint64_t)rawSize.QuadPart > (uint64_t)maxBytes) {
        CloseHandle(file);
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
