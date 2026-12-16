/* Native adapters for DriverPolicy.btrc. The btrc front end owns driver
 * dispatch and object lifetimes. Native code handles host synchronization,
 * file mappings, ABI layout, SIMD and variadic diagnostics. */
#if !defined(_WIN32)
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif
#endif

#include "btrc_gpu_backend_access.h"
#include "btrc_gpu_backends.h"
/* The platform's default backend, rendered from src/language/gpu.toml. */
#include "../core/btrc_gpu_backend_defaults.h"

#include <errno.h>
#include <math.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#elif defined(__SSSE3__)
#include <immintrin.h>
#elif defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2)
#include <emmintrin.h>
#endif

#if defined(_WIN32)
#include <windows.h>
#define BTRC_GPU_THREADS_WIN32 1
#else
#include <fcntl.h>
#if !defined(__EMSCRIPTEN__) || defined(__EMSCRIPTEN_PTHREADS__)
#include <pthread.h>
#define BTRC_GPU_THREADS_POSIX 1
#endif
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#endif

/* ------------------------------------------------------------------ */
/* Front objects                                                       */
/* ------------------------------------------------------------------ */

#if defined(__GNUC__) || defined(__clang__)
#define FRONT_PRINTF(text, first) __attribute__((format(printf, text, first)))
#else
#define FRONT_PRINTF(text, first)
#endif

static bool front_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) FRONT_PRINTF(3, 4);

#include "DriverPolicy.generated.h"

/* Each native allocation starts with the corresponding provider record.
 * Synchronization lives in the same allocation, private to this adapter. */
typedef struct {
    FrontDevice device;
    atomic_uint refs;
    atomic_flag uploadLock;
#if defined(BTRC_GPU_THREADS_WIN32)
    CRITICAL_SECTION computeLock;
    CONDITION_VARIABLE computeCond;
    HANDLE prepareThread;
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_t computeLock;
    pthread_cond_t computeCond;
    pthread_t prepareThread;
#endif
} FrontNativeDevice;

typedef struct {
    FrontBuffer buffer;
    atomic_uint refs;
    atomic_uint uploadPending;
    atomic_flag writeLock;
} FrontNativeBuffer;

typedef struct {
    FrontFence fence;
    atomic_uint refs;
} FrontNativeFence;

typedef struct {
    FrontPool records;
    atomic_flag lock;
} FrontNativePool;

static FrontNativePool front_batch_pool = {{NULL, 0u}, ATOMIC_FLAG_INIT};
static FrontNativePool front_fence_pool = {{NULL, 0u}, ATOMIC_FLAG_INIT};

static FrontNativeDevice* front_native_device(FrontDevice* device) { return (FrontNativeDevice*)device; }

static void front_lock(atomic_flag* lock) {
    while (atomic_flag_test_and_set_explicit(lock, memory_order_acquire)) {}
}

static void front_unlock(atomic_flag* lock) {
    atomic_flag_clear_explicit(lock, memory_order_release);
}

static FrontPool* front_pool_lock(bool fences) {
    FrontNativePool* pool = fences ? &front_fence_pool : &front_batch_pool;
    front_lock(&pool->lock);
    return &pool->records;
}

static void front_pool_unlock(FrontPool* pool) { front_unlock(&((FrontNativePool*)pool)->lock); }
static size_t front_fence_size(void) { return sizeof(FrontNativeFence); }
static void front_fence_retain(FrontFence* fence) {
    atomic_fetch_add_explicit(&((FrontNativeFence*)fence)->refs, 1u, memory_order_relaxed);
}

static bool front_fence_release(FrontFence* fence) {
    return atomic_fetch_sub_explicit(&((FrontNativeFence*)fence)->refs, 1u, memory_order_acq_rel) == 1u;
}

static void front_buffer_lock(FrontBuffer* buffer) { front_lock(&((FrontNativeBuffer*)buffer)->writeLock); }
static void front_buffer_unlock(FrontBuffer* buffer) { front_unlock(&((FrontNativeBuffer*)buffer)->writeLock); }

static void front_buffer_retain(FrontBuffer* buffer) {
    atomic_fetch_add_explicit(&((FrontNativeBuffer*)buffer)->refs, 1u, memory_order_relaxed);
}

static bool front_buffer_release_ref(FrontBuffer* buffer) {
    return atomic_fetch_sub_explicit(&((FrontNativeBuffer*)buffer)->refs, 1u, memory_order_acq_rel) == 1u;
}

/* Fills the caller's record, when there is one, and returns false. */
static bool front_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
    if (error != NULL) {
        va_list arguments;
        error->status = status;
        va_start(arguments, format);
        (void)vsnprintf(error->message, sizeof error->message, format, arguments);
        va_end(arguments);
    }
    return false;
}

static size_t front_swizzle_simd(unsigned char* destination, const unsigned char* source, size_t pixelCount) {
    size_t initial = pixelCount;
#if defined(__aarch64__) && defined(__ARM_NEON)
    while (pixelCount >= 16u) {
        uint8x16x4_t pixels = vld4q_u8(source);
        uint8x16_t blue = pixels.val[0];
        pixels.val[0] = pixels.val[2];
        pixels.val[2] = blue;
        vst4q_u8(destination, pixels);
        source += 64;
        destination += 64;
        pixelCount -= 16u;
    }
    if (pixelCount >= 4u) {
        static const uint8_t kShuffle[16] = {
            2u, 1u, 0u, 3u,
            6u, 5u, 4u, 7u,
            10u, 9u, 8u, 11u,
            14u, 13u, 12u, 15u,
        };
        const uint8x16_t mask = vld1q_u8(kShuffle);
        while (pixelCount >= 4u) {
            uint8x16_t chunk = vld1q_u8(source);
            vst1q_u8(destination, vqtbl1q_u8(chunk, mask));
            source += 16;
            destination += 16;
            pixelCount -= 4u;
        }
    }
#elif defined(__SSSE3__)
    if (pixelCount >= 4u) {
        const __m128i mask = _mm_setr_epi8(
            2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15);
        while (pixelCount >= 16u) {
            __m128i v0 = _mm_loadu_si128((const __m128i*)(const void*)(source));
            __m128i v1 = _mm_loadu_si128((const __m128i*)(const void*)(source + 16));
            __m128i v2 = _mm_loadu_si128((const __m128i*)(const void*)(source + 32));
            __m128i v3 = _mm_loadu_si128((const __m128i*)(const void*)(source + 48));
            _mm_storeu_si128((__m128i*)(void*)(destination),      _mm_shuffle_epi8(v0, mask));
            _mm_storeu_si128((__m128i*)(void*)(destination + 16), _mm_shuffle_epi8(v1, mask));
            _mm_storeu_si128((__m128i*)(void*)(destination + 32), _mm_shuffle_epi8(v2, mask));
            _mm_storeu_si128((__m128i*)(void*)(destination + 48), _mm_shuffle_epi8(v3, mask));
            source += 64;
            destination += 64;
            pixelCount -= 16u;
        }
        while (pixelCount >= 4u) {
            __m128i v = _mm_loadu_si128((const __m128i*)(const void*)source);
            _mm_storeu_si128((__m128i*)(void*)destination, _mm_shuffle_epi8(v, mask));
            source += 16;
            destination += 16;
            pixelCount -= 4u;
        }
    }
#elif defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2)
    if (pixelCount >= 4u) {
        const __m128i agMask = _mm_set1_epi32((int)0xFF00FF00u);
        const __m128i rbMask = _mm_set1_epi32(0x00FF00FF);
        while (pixelCount >= 4u) {
            __m128i v = _mm_loadu_si128((const __m128i*)(const void*)source);
            __m128i ag = _mm_and_si128(v, agMask);
            __m128i rb = _mm_and_si128(v, rbMask);
            rb = _mm_shufflelo_epi16(rb, _MM_SHUFFLE(2, 3, 0, 1));
            rb = _mm_shufflehi_epi16(rb, _MM_SHUFFLE(2, 3, 0, 1));
            _mm_storeu_si128((__m128i*)(void*)destination, _mm_or_si128(ag, rb));
            source += 16;
            destination += 16;
            pixelCount -= 4u;
        }
    }
#endif
    (void)source;
    (void)destination;
    return initial - pixelCount;
}

/* ------------------------------------------------------------------ */
/* Backend table and selection                                         */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver* const* front_override_drivers = NULL;
static FrontBackendOrder front_order = {0u, (uint32_t)BTRC_GPU_DEFAULT_BACKEND};
static atomic_uint front_environment = 0u;

static uint32_t front_backend_count(void) {
    uint32_t count = 0u;
    if (front_order.overrideCount != 0u) { return front_order.overrideCount; }
    while (btrc_gpu_platform_backends[count] != NULL) { count++; }
    return count;
}

/* The table at an index, or NULL when the row has none. */
static const BtrcGpuDriver* front_backend_at(uint32_t index) {
    if (front_order.overrideCount != 0u) { return front_override_drivers[index]; }
    return btrc_gpu_platform_backends[index]();
}

static uint32_t front_default_kind(void) { return front_order.preferred; }
static uint32_t front_env_load(void) { return atomic_load_explicit(&front_environment, memory_order_acquire); }
static void front_env_store(uint32_t state) { atomic_store_explicit(&front_environment, state, memory_order_release); }

static bool front_read_env(const char* name, char* out, size_t cap) {
    if (out == NULL || cap == 0u) { return false; }
    out[0] = '\0';
#if defined(_WIN32)
    DWORD length = GetEnvironmentVariableA(name, out, (DWORD)cap);
    if (length == 0u) { return false; }
    if (length >= (DWORD)cap) { (void)snprintf(out, cap, "<too long>"); }
    return out[0] != '\0';
#else
    const char* value = getenv(name);
    if (value == NULL || value[0] == '\0') { return false; }
    size_t length = strlen(value);
    if (length >= cap) { length = cap - 1u; }
    memcpy(out, value, length);
    out[length] = '\0';
    return true;
#endif
}

void btrc_gpu_override_backends(const BtrcGpuDriver* const* drivers, uint32_t count) {
    front_override_drivers = count != 0u ? drivers : NULL;
    front_set_backend_order(&front_order, drivers != NULL ? count : 0u, (uint32_t)BTRC_GPU_DEFAULT_BACKEND);
}

void btrc_gpu_override_default_backend(uint32_t backend) { front_order.preferred = backend; }

/* ------------------------------------------------------------------ */
/* Devices                                                             */
/* ------------------------------------------------------------------ */

static FrontDevice* front_init_device(void) {
    FrontNativeDevice* native = (FrontNativeDevice*)calloc(1u, sizeof *native);
    if (native == NULL) { return NULL; }
    atomic_init(&native->refs, 1u);
    atomic_flag_clear(&native->uploadLock);
#if defined(BTRC_GPU_THREADS_WIN32)
    InitializeCriticalSection(&native->computeLock);
    InitializeConditionVariable(&native->computeCond);
#elif defined(BTRC_GPU_THREADS_POSIX)
    if (pthread_mutex_init(&native->computeLock, NULL) != 0) {
        free(native);
        return NULL;
    }
    if (pthread_cond_init(&native->computeCond, NULL) != 0) {
        pthread_mutex_destroy(&native->computeLock);
        free(native);
        return NULL;
    }
#endif
    return &native->device;
}

static void front_device_retain(FrontDevice* device) {
    atomic_fetch_add_explicit(&front_native_device(device)->refs, 1u, memory_order_relaxed);
}
static bool front_device_release(FrontDevice* device) {
    return atomic_fetch_sub_explicit(&front_native_device(device)->refs, 1u, memory_order_acq_rel) == 1u;
}
static void front_join_worker(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    WaitForSingleObject(front_native_device(device)->prepareThread, INFINITE);
    CloseHandle(front_native_device(device)->prepareThread);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_join(front_native_device(device)->prepareThread, NULL);
#else
    (void)device;
#endif
}
static void front_fini_device(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    DeleteCriticalSection(&front_native_device(device)->computeLock);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_cond_destroy(&front_native_device(device)->computeCond);
    pthread_mutex_destroy(&front_native_device(device)->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_lock(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    EnterCriticalSection(&front_native_device(device)->computeLock);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_lock(&front_native_device(device)->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_unlock(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    LeaveCriticalSection(&front_native_device(device)->computeLock);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_unlock(&front_native_device(device)->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_wait(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    SleepConditionVariableCS(&front_native_device(device)->computeCond, &front_native_device(device)->computeLock, INFINITE);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_cond_wait(&front_native_device(device)->computeCond, &front_native_device(device)->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_broadcast(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    WakeAllConditionVariable(&front_native_device(device)->computeCond);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_cond_broadcast(&front_native_device(device)->computeCond);
#else
    (void)device;
#endif
}

/* ------------------------------------------------------------------ */
/* Shader descriptors and the compute pipeline cache                   */
/* ------------------------------------------------------------------ */

#if defined(BTRC_GPU_THREADS_WIN32) || defined(BTRC_GPU_THREADS_POSIX)
#if defined(BTRC_GPU_THREADS_WIN32)
static DWORD WINAPI front_prepare_worker_main(LPVOID argument) {
    front_prepare_worker_run((FrontDevice*)argument);
    return 0u;
}
#else
static void* front_prepare_worker_main(void* argument) {
    front_prepare_worker_run((FrontDevice*)argument);
    return NULL;
}
#endif
#endif

static bool front_can_prepare_async(void) {
#if defined(BTRC_GPU_THREADS_WIN32) || defined(BTRC_GPU_THREADS_POSIX)
    return true;
#else
    return false;
#endif
}
static bool front_start_worker(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    front_native_device(device)->prepareThread = CreateThread(NULL, 0u, front_prepare_worker_main, device, 0u, NULL);
    return front_native_device(device)->prepareThread != NULL;
#elif defined(BTRC_GPU_THREADS_POSIX)
    return pthread_create(&front_native_device(device)->prepareThread, NULL, front_prepare_worker_main, device) == 0;
#else
    (void)device;
    return false;
#endif
}

/* ------------------------------------------------------------------ */
/* Buffers                                                             */
/* ------------------------------------------------------------------ */

static FrontBuffer* front_init_buffer(void) {
    FrontNativeBuffer* native = (FrontNativeBuffer*)calloc(1u, sizeof *native);
    if (native == NULL) { return NULL; }
    atomic_init(&native->refs, 1u);
    atomic_init(&native->uploadPending, 0u);
    atomic_flag_clear(&native->writeLock);
    return &native->buffer;
}

struct FrontHostRelease {
    BtrcGpuHostRelease callback;
    void* context;
};

BtrcGpuBuffer* btrc_gpu_buffer_wrap_host(BtrcGpuDevice* handle, const BtrcGpuBufferDescriptor* descriptor, void* bytes, BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    const FrontHostRelease owner = {release, context};
    return front_host_buffer((FrontDevice*)(void*)handle, descriptor, bytes, &owner, error);
}
static BtrcGpuBuffer* front_native_wrap_host(FrontDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, const FrontHostRelease* release, BtrcGpuError* error) {
    return device->driver->buffer_wrap_host(device->backend, descriptor, bytes, release->callback, release->context, error);
}
static bool front_has_uploads(FrontBuffer* buffer) {
    return atomic_load_explicit(&((FrontNativeBuffer*)buffer)->uploadPending, memory_order_acquire) != 0u;
}

/* ---- Mapped files -------------------------------------------------- */
#if defined(_WIN32)
/* Opens `path`, UTF-8, for reading; the file may be read, written or
 * deleted by others while it is open, as an open file descriptor allows. */
static HANDLE front_open_file(const char* path) {
    int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    wchar_t* wide = units > 0 ? (wchar_t*)malloc((size_t)units * sizeof(wchar_t)) : NULL;
    HANDLE file = INVALID_HANDLE_VALUE;
    if (wide != NULL && MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, units) == units) {
        file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    }
    free(wide);
    return file;
}

#endif
static void front_release_mapping(void* bytes, uint64_t size, void* context) {
    (void)bytes;
    (void)size;
    front_file_unmap((FrontMapping*)context);
}
static bool front_file_open(FrontFile* file, const char* path, BtrcGpuError* error) {
#if defined(_WIN32)
    HANDLE handle = front_open_file(path);
    if (handle == INVALID_HANDLE_VALUE) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': Win32 error %lu", front_path_tail(path), (unsigned long)GetLastError());
    }
    SYSTEM_INFO system;
    LARGE_INTEGER bytes;
    GetSystemInfo(&system);
    file->handle = (uintptr_t)handle;
    file->page = system.dwPageSize;
    file->alignment = system.dwAllocationGranularity;
    file->length = GetFileType(handle) == FILE_TYPE_DISK && GetFileSizeEx(handle, &bytes) && bytes.QuadPart >= 0 ? (uint64_t)bytes.QuadPart : 0u;
#else
    int fd = open(path, O_RDONLY);
    if (fd < 0) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': %.60s", front_path_tail(path), strerror(errno)); }
    struct stat status;
    long page = sysconf(_SC_PAGESIZE);
    file->handle = (uintptr_t)fd;
    file->page = file->alignment = page > 0 ? (uint64_t)page : 0u;
    file->length = fstat(fd, &status) == 0 && status.st_size >= 0 ? (uint64_t)status.st_size : 0u;
#endif
    return true;
}
static void front_file_close(FrontFile* file) {
#if defined(_WIN32)
    (void)CloseHandle((HANDLE)file->handle);
#else
    (void)close((int)file->handle);
#endif
}
static void* front_file_view(FrontFile* file, uint64_t base, size_t size) {
#if defined(_WIN32)
    HANDLE mapping = CreateFileMappingW((HANDLE)file->handle, NULL, PAGE_READONLY, 0, 0, NULL);
    if (mapping == NULL) { return NULL; }
    void* view = MapViewOfFile(mapping, FILE_MAP_READ, (DWORD)(base >> 32), (DWORD)base, size);
    (void)CloseHandle(mapping);
    return view;
#else
    /* Some drivers require a writable VMA. Private writes never touch the file. */
    void* view = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE, (int)file->handle, (off_t)base);
    if (view == MAP_FAILED) { view = mmap(NULL, size, PROT_READ, MAP_PRIVATE, (int)file->handle, (off_t)base); }
    return view == MAP_FAILED ? NULL : view;
#endif
}
static void front_file_unmap(FrontMapping* owner) {
#if defined(_WIN32)
    (void)UnmapViewOfFile(owner->view);
#else
    (void)munmap(owner->view, owner->length);
#endif
    free(owner);
}
static uint32_t front_file_read(FrontFile* file, uint64_t offset, unsigned char* bytes, uint32_t size, const char* path, BtrcGpuError* error) {
#if defined(_WIN32)
    LARGE_INTEGER start;
    start.QuadPart = (LONGLONG)offset;
    DWORD got = 0;
    if (SetFilePointerEx((HANDLE)file->handle, start, NULL, FILE_BEGIN) && ReadFile((HANDLE)file->handle, bytes, size, &got, NULL) && got > 0u) { return got; }
    front_fail(error, BTRC_GPU_INTERNAL, "cannot read '%.120s': Win32 error %lu", path, (unsigned long)GetLastError());
#else
    ssize_t got;
    do { got = pread((int)file->handle, bytes, size, (off_t)offset); } while (got < 0 && errno == EINTR);
    if (got > 0) { return (uint32_t)got; }
    front_fail(error, BTRC_GPU_INTERNAL, "cannot read '%.120s': %.60s", path, got < 0 ? strerror(errno) : "the file ended early");
#endif
    return 0u;
}
static BtrcGpuBuffer* front_file_import(FrontDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, FrontMapping* owner) {
    return device->driver->buffer_wrap_host(device->backend, descriptor, bytes, front_release_mapping, owner, NULL);
}

/* ------------------------------------------------------------------ */
/* Fence reference count                                               */
/* ------------------------------------------------------------------ */

static void front_fence_init(FrontFence* fence) {
    atomic_init(&((FrontNativeFence*)fence)->refs, 1u);
}

/* ---- Render passes ------------------------------------------------- */

static size_t front_indirect_offset(void) {
    return offsetof(BtrcGpuRenderStageDriver, draw_mesh_indirect);
}

/* ------------------------------------------------------------------ */
/* Fences                                                              */
/* ------------------------------------------------------------------ */

BtrcGpuFenceState btrc_gpu_fence_state(BtrcGpuFence* handle) {
    return (BtrcGpuFenceState)front_fence_state(handle);
}
BtrcGpuFenceState btrc_gpu_fence_wait(BtrcGpuFence* handle, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    return (BtrcGpuFenceState)front_fence_wait(handle, timeoutNanoseconds, error);
}

/* ------------------------------------------------------------------ */
/* The upload ring                                                     */
/* ------------------------------------------------------------------ */

static void front_upload_lock(FrontDevice* device) { front_lock(&front_native_device(device)->uploadLock); }
static void front_upload_unlock(FrontDevice* device) { front_unlock(&front_native_device(device)->uploadLock); }

static void front_upload_pending(BtrcGpuBuffer* handle, bool add) {
    FrontNativeBuffer* buffer = (FrontNativeBuffer*)(void*)handle;
    if (add) { atomic_fetch_add_explicit(&buffer->uploadPending, 1u, memory_order_release); }
    else { atomic_fetch_sub_explicit(&buffer->uploadPending, 1u, memory_order_release); }
}
