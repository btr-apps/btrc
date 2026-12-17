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

/* Atomic owners cannot be fields of a shallow-copyable btrc record.
 * Keep them beside the provider prefix at a stable address until release. */
typedef struct {
    FrontDevice device;
    atomic_uint refs;
    atomic_bool uploadLock;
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
    atomic_bool writeLock;
} FrontNativeBuffer;

typedef struct {
    FrontFence fence;
    atomic_uint refs;
} FrontNativeFence;

typedef struct {
    FrontPool records;
    atomic_bool lock;
} FrontNativePool;

static FrontNativePool front_batch_pool;
static FrontNativePool front_fence_pool;

static FrontNativeDevice* front_native_device(FrontDevice* device) { return (FrontNativeDevice*)device; }
static FrontPool* front_pool(bool fences) { return fences ? &front_fence_pool.records : &front_batch_pool.records; }
static atomic_bool* front_pool_gate(FrontPool* pool) { return &((FrontNativePool*)pool)->lock; }
static atomic_bool* front_write_gate(FrontBuffer* buffer) { return &((FrontNativeBuffer*)buffer)->writeLock; }
static atomic_bool* front_upload_gate(FrontDevice* device) { return &front_native_device(device)->uploadLock; }
static atomic_uint* front_device_refs(FrontDevice* device) { return &front_native_device(device)->refs; }
static atomic_uint* front_fence_refs(FrontFence* fence) { return &((FrontNativeFence*)fence)->refs; }
static atomic_uint* front_buffer_refs(FrontBuffer* buffer) { return &((FrontNativeBuffer*)buffer)->refs; }
static atomic_uint* front_upload_count(FrontBuffer* buffer) { return &((FrontNativeBuffer*)buffer)->uploadPending; }
static size_t front_fence_size(void) { return sizeof(FrontNativeFence); }
static size_t front_buffer_size(void) { return sizeof(FrontNativeBuffer); }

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

/* One register shuffle. Only the provider advances through the image. */
static inline bool front_shuffle_rgba4(unsigned char* destination, const unsigned char* source) {
#if defined(__aarch64__) && defined(__ARM_NEON)
    static const uint8_t order[16] = {2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15};
    vst1q_u8(destination, vqtbl1q_u8(vld1q_u8(source), vld1q_u8(order)));
#elif defined(__SSSE3__)
    const __m128i order = _mm_setr_epi8(2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15);
    __m128i pixels = _mm_loadu_si128((const __m128i*)(const void*)source);
    _mm_storeu_si128((__m128i*)(void*)destination, _mm_shuffle_epi8(pixels, order));
#elif defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2)
    __m128i pixels = _mm_loadu_si128((const __m128i*)(const void*)source);
    __m128i ag = _mm_and_si128(pixels, _mm_set1_epi32((int)0xFF00FF00u));
    __m128i rb = _mm_and_si128(pixels, _mm_set1_epi32(0x00FF00FF));
    rb = _mm_shufflelo_epi16(rb, _MM_SHUFFLE(2, 3, 0, 1));
    rb = _mm_shufflehi_epi16(rb, _MM_SHUFFLE(2, 3, 0, 1));
    _mm_storeu_si128((__m128i*)(void*)destination, _mm_or_si128(ag, rb));
#else
    (void)source;
    (void)destination;
    return false;
#endif
    return true;
}

/* NEON can deinterleave a full cache line in one load. */
static inline bool front_shuffle_rgba16(unsigned char* destination, const unsigned char* source) {
#if defined(__aarch64__) && defined(__ARM_NEON)
    uint8x16x4_t pixels = vld4q_u8(source);
    uint8x16_t blue = pixels.val[0];
    pixels.val[0] = pixels.val[2];
    pixels.val[2] = blue;
    vst4q_u8(destination, pixels);
    return true;
#else
    (void)source;
    (void)destination;
    return false;
#endif
}

/* ------------------------------------------------------------------ */
/* Backend table and selection                                         */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver* const* front_override_drivers = NULL;
static FrontBackendOrder front_order = {0u, (uint32_t)BTRC_GPU_DEFAULT_BACKEND};
static atomic_uint front_environment = 0u;

static FrontBackendOrder* front_backend_order(void) { return &front_order; }
static uint32_t front_platform_count(void) { return ((uint32_t)(sizeof btrc_gpu_platform_backends / sizeof btrc_gpu_platform_backends[0] - 1u)); }
static const BtrcGpuDriver* front_platform_at(uint32_t index) { return btrc_gpu_platform_backends[(index)](); }
static const BtrcGpuDriver* front_override_at(uint32_t index) { return front_override_drivers[(index)]; }

static atomic_uint* front_environment_word(void) { return &front_environment; }

static const char* front_read_env(const char* name, char* scratch, size_t capacity) {
#if defined(_WIN32)
    DWORD length = GetEnvironmentVariableA(name, scratch, (DWORD)capacity);
    if (length == 0u) return NULL;
    return length < capacity ? scratch : "<too long>";
#else
    (void)scratch;
    (void)capacity;
    return getenv(name);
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

static size_t front_device_size(void) { return sizeof(FrontNativeDevice); }
#if defined(BTRC_GPU_THREADS_WIN32)
static bool front_mutex_init(FrontDevice* d) { InitializeCriticalSection(&front_native_device(d)->computeLock); return true; }
static bool front_condition_init(FrontDevice* d) { InitializeConditionVariable(&front_native_device(d)->computeCond); return true; }
static void front_mutex_destroy(FrontDevice* d) { DeleteCriticalSection(&front_native_device(d)->computeLock); }
static void front_condition_destroy(FrontDevice* d) { (void)d; }
#elif defined(BTRC_GPU_THREADS_POSIX)
static bool front_mutex_init(FrontDevice* d) { return (pthread_mutex_init(&front_native_device(d)->computeLock, NULL) == 0); }
static bool front_condition_init(FrontDevice* d) { return (pthread_cond_init(&front_native_device(d)->computeCond, NULL) == 0); }
static void front_mutex_destroy(FrontDevice* d) { pthread_mutex_destroy(&front_native_device(d)->computeLock); }
static void front_condition_destroy(FrontDevice* d) { pthread_cond_destroy(&front_native_device(d)->computeCond); }
#else
static bool front_mutex_init(FrontDevice* d) { (void)d; return true; }
static bool front_condition_init(FrontDevice* d) { (void)d; return true; }
static void front_mutex_destroy(FrontDevice* d) { (void)d; }
static void front_condition_destroy(FrontDevice* d) { (void)d; }
#endif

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

/* ---- Mapped files -------------------------------------------------- */
static void front_release_mapping(void* bytes, uint64_t size, void* context) {
    (void)bytes;
    (void)size;
    front_file_unmap((FrontMapping*)context);
}
static int front_file_acquire(FrontFile* file, const char* path, btrc_Span_char scratch, BtrcGpuError* error) {
#if defined(_WIN32)
    wchar_t* wide = (wchar_t*)scratch.data;
    int capacity = (int)(scratch.length / sizeof(*wide));
    int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, capacity);
    if (units > 0 && !capacity) return units;
    HANDLE handle = units > 0 ? CreateFileW(wide, GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL)
        : INVALID_HANDLE_VALUE;
    if (handle == INVALID_HANDLE_VALUE) {
        DWORD code = GetLastError();
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': Win32 error %lu", front_path_tail(path), (unsigned long)code);
        return FRONT_FILE_FAILED;
    }
    SYSTEM_INFO system;
    LARGE_INTEGER bytes;
    GetSystemInfo(&system);
    file->handle = (uintptr_t)handle;
    file->page = system.dwPageSize;
    file->alignment = system.dwAllocationGranularity;
    file->length = GetFileType(handle) == FILE_TYPE_DISK && GetFileSizeEx(handle, &bytes) && bytes.QuadPart >= 0 ? (uint64_t)bytes.QuadPart : 0u;
#else
    (void)scratch;
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        int code = errno;
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': %.60s", front_path_tail(path), strerror(code));
        return FRONT_FILE_FAILED;
    }
    struct stat status;
    long page = sysconf(_SC_PAGESIZE);
    file->handle = (uintptr_t)fd;
    file->page = file->alignment = page > 0 ? (uint64_t)page : 0u;
    file->length = fstat(fd, &status) == 0 && status.st_size >= 0 ? (uint64_t)status.st_size : 0u;
#endif
    return FRONT_FILE_OPENED;
}
static void front_file_close(FrontFile* file) {
#if defined(_WIN32)
    (void)CloseHandle((HANDLE)file->handle);
#else
    (void)close((int)file->handle);
#endif
}
static void* front_file_view(FrontFile* file, uint64_t base, size_t size, bool writable) {
#if defined(_WIN32)
    if (writable) return NULL;
    HANDLE mapping = CreateFileMappingW((HANDLE)file->handle, NULL, PAGE_READONLY, 0, 0, NULL);
    if (mapping == NULL) { return NULL; }
    void* view = MapViewOfFile(mapping, FILE_MAP_READ, (DWORD)(base >> 32), (DWORD)base, size);
    (void)CloseHandle(mapping);
    return view;
#else
    int protection = writable ? PROT_READ | PROT_WRITE : PROT_READ;
    void* view = mmap(NULL, size, protection, MAP_PRIVATE, (int)file->handle, (off_t)base);
    return view == MAP_FAILED ? NULL : view;
#endif
}
static void front_unmap_view(FrontMapping* owner) {
#if defined(_WIN32)
    (void)UnmapViewOfFile(owner->view);
#else
    (void)munmap(owner->view, owner->length);
#endif
}
static int front_file_read(FrontFile* file, uint64_t offset, btrc_Span_char bytes, const char* path, BtrcGpuError* error) {
#if defined(_WIN32)
    LARGE_INTEGER start;
    start.QuadPart = (LONGLONG)offset;
    DWORD got = 0;
    if (SetFilePointerEx((HANDLE)file->handle, start, NULL, FILE_BEGIN) && ReadFile((HANDLE)file->handle, bytes.data, (DWORD)bytes.length, &got, NULL)) { return (int)got; }
    front_fail(error, BTRC_GPU_INTERNAL, "cannot read '%.120s': Win32 error %lu", path, (unsigned long)GetLastError());
#else
    ssize_t got = pread((int)file->handle, bytes.data, bytes.length, (off_t)offset);
    if (got >= 0) return (int)got;
    if (errno == EINTR) return FRONT_FILE_INTERRUPTED;
    front_fail(error, BTRC_GPU_INTERNAL, "cannot read '%.120s': %.60s", path, strerror(errno));
#endif
    return FRONT_FILE_FAILED;
}
static BtrcGpuBuffer* front_file_import(FrontDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, FrontMapping* owner) {
    return device->driver->buffer_wrap_host(device->backend, descriptor, bytes, front_release_mapping, owner, NULL);
}

/* ---- Render passes ------------------------------------------------- */

static size_t front_indirect_offset(void) {
    return offsetof(BtrcGpuRenderStageDriver, draw_mesh_indirect);
}
