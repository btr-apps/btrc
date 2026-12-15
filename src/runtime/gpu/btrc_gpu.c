/* btrc native GPU driver: the front.
 *
 * Every `btrc_gpu_*` function of btrc_gpu_driver.h is defined here, and
 * nothing else calls a backend. The front chooses a backend, validates every
 * argument against the descriptors (docs/design/gpu-native.md, section 5.3),
 * and forwards. A backend therefore never sees an invalid argument and has
 * one message per mistake.
 *
 * Objects. Each handle a caller holds is a front object that wraps the
 * backend's object of the same header type together with what validation
 * needs to know about it (a buffer's size, usage and storage; a texture's
 * descriptor; a render pipeline's shaders and formats; a batch's open render
 * pass). Arguments are rewritten to carry the backend's objects before a call
 * is forwarded, so a backend receives only objects it created.
 *
 * Threads. `btrc_gpu_available`, `btrc_gpu_format_texel_size`, the fence
 * functions and `btrc_gpu_device_wait_idle` may be called from any thread.
 * Everything else is externally synchronized, one thread at a time per
 * device, and no object is bound to the thread that created it. The front
 * holds no lock: its only process-wide state is the value of the
 * BTRC_GPU_BACKEND environment variable, which is published atomically.
 *
 * Waiting. The front never waits on its own account except in the upload
 * path of `btrc_gpu_buffer_map_file`, which waits on the fence of the batch
 * it submitted, without a time limit, through the backend's `fence_wait`.
 * Nothing here polls.
 *
 * Decisions this file takes where the header leaves a choice:
 *
 *   - `btrc_gpu_batch_submit` always consumes the batch, also when it fails.
 *   - A buffer of UPLOAD storage is a copy source and a buffer of READBACK
 *     storage is a copy destination whatever their usage masks say: the
 *     front adds the bit before the backend sees the descriptor. Every other
 *     copy operand needs BTRC_GPU_BUFFER_COPY_SOURCE or _COPY_DESTINATION.
 *   - The draw-state setters return nothing, so a rejected setter is
 *     remembered on the batch and reported by the next draw and by submit.
 *   - A draw with zero vertices or zero instances is validated and then
 *     dropped. A dispatch with a zero extent is an error (5.3).
 *   - "Bound for writing and for anything else" is judged per object, not per
 *     byte range: two ranges of one buffer cannot be read and written by one
 *     call.
 *   - A bound buffer's size is always forwarded resolved, never as zero.
 *
 * Strict C11 plus POSIX (mmap) on every host but Windows, where files are
 * mapped with CreateFileMappingW and MapViewOfFile.
 */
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

#define FRONT_MAX_RESOURCES (3u * BTRC_GPU_MAX_BINDING_SLOTS)
#define FRONT_FEATURE_MASK ((uint32_t)((BTRC_GPU_FEATURE_RENDER_PREPARATION << 1) - 1u))
#define FRONT_BUFFER_USAGE_MASK ((uint32_t)((BTRC_GPU_BUFFER_COPY_DESTINATION << 1) - 1u))
#define FRONT_TEXTURE_USAGE_MASK ((uint32_t)((BTRC_GPU_TEXTURE_ATOMIC << 1) - 1u))

typedef struct FrontSpecializedShader {
    BtrcGpuShaderDescriptor descriptor;
    uint64_t values[];
} FrontSpecializedShader;

typedef enum FrontComputeState {
    FRONT_COMPUTE_EMPTY = 0,
    FRONT_COMPUTE_BUILDING = 1,
    FRONT_COMPUTE_READY = 2,
    FRONT_COMPUTE_FAILED = 3
} FrontComputeState;

typedef struct FrontComputeEntry {
    FrontSpecializedShader* specialized;
    const BtrcGpuShaderDescriptor* shader;
    BtrcGpuPipeline* pipeline;
    uint32_t state; /* FrontComputeState */
} FrontComputeEntry;

#define FRONT_FUSED_CACHE_MAX 64u

typedef struct FrontFusedEntry {
    uint32_t stageCount;
    uint32_t dispatchShape;
    uint32_t elementByteSize;
    const BtrcGpuShaderDescriptor* stages[BTRC_GPU_MAX_FUSED_STAGES];
    BtrcGpuFusedDescriptor descriptor;
    BtrcGpuPipeline* pipeline;
} FrontFusedEntry;

/* A persistently mapped UPLOAD buffer. Small uploads can wrap into the
 * first half while the GPU still reads the second. A large upload may
 * span both halves. Each half remembers the last flush that uses it and
 * counts spans reserved and not yet committed or cancelled; a half holding
 * an open span is never overwritten and a page holding any open span is
 * never reclaimed, so a writer may take as long as it needs across any
 * number of flushes. */
typedef struct FrontUploadPage {
    BtrcGpuBuffer* buffer;
    unsigned char* bytes;
    uint64_t size;
    uint64_t used;
    uint64_t firstFlush;
    uint64_t secondFlush;
    uint32_t firstOpen;
    uint32_t secondOpen;
    struct FrontUploadPage* next;
} FrontUploadPage;

/* A submitted upload batch: flush `number` finished when `fence` signals. */
typedef struct FrontUploadFlush {
    uint64_t number;
    BtrcGpuFence* fence;
} FrontUploadFlush;

/* A committed copy, recorded into the upload batch at the next flush. */
typedef struct FrontUploadCopy {
    BtrcGpuBuffer* source;          /* the ring page */
    BtrcGpuTexture* texture;        /* the destination texture, or NULL */
    BtrcGpuBuffer* buffer;          /* the destination buffer, or NULL */
    uint64_t sourceOffset;          /* a buffer copy's offset in the page */
    uint64_t bufferOffset;
    uint64_t size;
    BtrcGpuTexelLayout layout;      /* a texture copy's rows in the page */
    BtrcGpuTextureRegion region;
} FrontUploadCopy;

/* Pages hold this much unless one upload needs more. */
#define FRONT_UPLOAD_PAGE (4u * 1024u * 1024u)

typedef struct FrontDevice {
    atomic_uint refs; /* one owner plus any render preparations on scheduler workers */
    const BtrcGpuDriver* driver;
    BtrcGpuDevice* backend;
    BtrcGpuDeviceInfo info;
    /* Compute pipelines by descriptor address and specialization values: open addressing, a capacity
     * that is a power of two, at most half full. Guarded by computeLock; backend compilation runs
     * unlocked so async preparation never blocks cached dispatches or UI warmup calls. */
    FrontComputeEntry* compute;
    uint32_t computeCount;
    uint32_t computeCapacity;
#if defined(BTRC_GPU_THREADS_WIN32)
    CRITICAL_SECTION computeLock;
    CONDITION_VARIABLE computeCond;
    HANDLE prepareThread;
    bool computeSyncReady;
    bool prepareThreadStarted;
    bool prepareStop;
    const BtrcGpuShaderDescriptor** prepareQueue;
    uint32_t prepareHead;
    uint32_t prepareCount;
    uint32_t prepareCapacity;
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_t computeLock;
    pthread_cond_t computeCond;
    pthread_t prepareThread;
    bool computeSyncReady;
    bool prepareThreadStarted;
    bool prepareStop;
    const BtrcGpuShaderDescriptor** prepareQueue;
    uint32_t prepareHead;
    uint32_t prepareCount;
    uint32_t prepareCapacity;
#endif
    /* Bounded fused stage-chain pipeline cache (ABI v3). */
    FrontFusedEntry fused[FRONT_FUSED_CACHE_MAX];
    uint32_t fusedCount;
    uint32_t fusedEvictCursor;
    /* The upload ring (docs/design/gpu-native.md, "The upload ring"). Every
     * field below is guarded by uploadLock. */
    atomic_flag uploadLock;
    FrontUploadPage* uploadCurrent; /* the page being filled */
    FrontUploadPage* uploadPages;   /* every other page, oldest use first */
    /* Copies committed since the last flush. Only a flush records them:
     * a commit may come from any thread, and a backend batch is recorded
     * by the thread that submits it. */
    FrontUploadCopy* uploadCopies;
    uint32_t uploadCopyCount;
    uint32_t uploadCopyCapacity;
    uint64_t uploadNextFlush;       /* the number the next flush gets */
    uint64_t uploadCompleted;       /* every flush up to this one finished */
    FrontUploadFlush* uploadFlushes; /* in flight, oldest first */
    uint32_t uploadFlushCount;
    uint32_t uploadFlushCapacity;
    BtrcGpuUploadStatistics uploadStatistics;
} FrontDevice;

typedef struct FrontFence FrontFence;

typedef struct FrontBuffer {
    FrontDevice* device;
    BtrcGpuBuffer* backend;
    uint64_t size;
    uint32_t usage;
    uint32_t storage;
    bool readOnly; /* a mapped file: never a write binding or a copy destination */
    bool destroyed;
    atomic_uint refs; /* 1 for the caller, plus 1 per open batch recording a write */
    atomic_uint uploadPending; /* committed upload-ring copies targeting this buffer */
    atomic_flag writeLock;
    FrontFence* lastWrite; /* last submitted batch that wrote this buffer, or NULL */
} FrontBuffer;

typedef struct FrontTexture {
    FrontDevice* device;
    BtrcGpuTexture* backend;
    BtrcGpuTextureDescriptor descriptor;
    bool borrowed; /* a surface frame: the surface owns it */
    bool retired;  /* a surface frame that was presented or discarded */
    bool shared;   /* created with btrc_gpu_texture_create_shared */
} FrontTexture;

typedef struct FrontSampler {
    FrontDevice* device;
    BtrcGpuSampler* backend;
} FrontSampler;

#define FRONT_MAX_OCCLUSION_QUERIES 65536u

typedef struct FrontOcclusionPool {
    FrontDevice* device;
    BtrcGpuOcclusionPool* backend;
    uint32_t count;
} FrontOcclusionPool;

typedef struct FrontRenderVariant {
    FrontSpecializedShader* stages[3];
    BtrcGpuPipeline* backend;
    struct FrontRenderVariant* next;
} FrontRenderVariant;

typedef struct FrontPipeline {
    BtrcGpuRenderPipelineDescriptor descriptor;
    BtrcGpuRenderStages stages;
    const BtrcGpuRenderStageDriver* stageDriver;
    BtrcGpuBlendState blendStates[BTRC_GPU_MAX_COLOR_TARGETS];
    bool hasBlendStates;
    FrontRenderVariant* variants;
    FrontDevice* device;
    char label[];
} FrontPipeline;

#define FRONT_BATCH_INLINE_WRITES 8u

typedef struct FrontBatch {
    FrontDevice* device;
    BtrcGpuBatch* backend;
    bool inPass;
    uint32_t passColorCount;
    uint32_t passColorFormats[BTRC_GPU_MAX_COLOR_TARGETS];
    uint32_t passDepthStencilFormat;
    uint32_t passSampleCount;
    uint32_t passWidth;
    uint32_t passHeight;
    FrontOcclusionPool* passOcclusionPool;
    bool occlusionActive;
    uint32_t occlusionSlot;
    uint32_t vertexBufferMask;
    bool indexBufferSet;
    /* The first rejected draw-state setter, reported by the next draw. */
    bool hasDeferred;
    BtrcGpuError deferred;
    /* Buffers written by commands in this batch; receive its fence on submit. */
    FrontBuffer* writtenInline[FRONT_BATCH_INLINE_WRITES];
    FrontBuffer** written;
    uint32_t writtenCount;
    uint32_t writtenCapacity;
} FrontBatch;

struct FrontFence {
    const BtrcGpuDriver* driver;
    BtrcGpuFence* backend;
    atomic_uint refs;
};

/* Acquired-frame wrappers a surface cycles through. A wrapper is retired,
 * not freed, after present or discard, so a stale handle is rejected instead
 * of read after free for this many acquires. */
#define FRONT_SURFACE_FRAMES 8u

typedef struct FrontSurface {
    FrontDevice* device;
    BtrcGpuSurface* backend;
    bool configured;
    BtrcGpuSurfaceConfiguration configuration;
    /* The wrappers, made once each; `frame` is the last acquired. */
    FrontTexture frames[FRONT_SURFACE_FRAMES];
    uint32_t nextFrame;
    FrontTexture* frame;
    bool frameLive;
} FrontSurface;

/* Batch and fence records come from process-wide free lists, so a frame
 * allocates neither once the lists hold a frame's worth of records. A record
 * on a list keeps the next free record in its first bytes. The lists are
 * shared by every device and bounded; a spin lock guards each, because a
 * fence may be released on any thread. */
#define FRONT_POOL_LIMIT 64u

typedef struct FrontPool {
    atomic_flag lock;
    void* head;
    uint32_t count;
} FrontPool;

static FrontPool front_batch_pool = {ATOMIC_FLAG_INIT, NULL, 0u};
static FrontPool front_fence_pool = {ATOMIC_FLAG_INIT, NULL, 0u};

static void front_pool_lock(FrontPool* pool) {
    while (atomic_flag_test_and_set_explicit(&pool->lock, memory_order_acquire)) {}
}

static void front_pool_unlock(FrontPool* pool) { atomic_flag_clear_explicit(&pool->lock, memory_order_release); }

/* A zeroed record of `size` bytes, from the list when it has one. */
static void* front_pool_take(FrontPool* pool, size_t size) {
    void* record;
    front_pool_lock(pool);
    record = pool->head;
    if (record != NULL) {
        memcpy(&pool->head, record, sizeof(void*));
        pool->count--;
    }
    front_pool_unlock(pool);
    if (record == NULL) { return calloc(1u, size); }
    memset(record, 0, size);
    return record;
}

static void front_pool_give(FrontPool* pool, void* record) {
    if (record == NULL) { return; }
    front_pool_lock(pool);
    if (pool->count < FRONT_POOL_LIMIT) {
        memcpy(record, &pool->head, sizeof(void*));
        pool->head = record;
        pool->count++;
        record = NULL;
    }
    front_pool_unlock(pool);
    free(record);
}

static FrontDevice* front_device(BtrcGpuDevice* handle) { return (FrontDevice*)(void*)handle; }
static FrontBuffer* front_buffer(BtrcGpuBuffer* handle) { return (FrontBuffer*)(void*)handle; }
static FrontTexture* front_texture(BtrcGpuTexture* handle) { return (FrontTexture*)(void*)handle; }
static FrontSampler* front_sampler(BtrcGpuSampler* handle) { return (FrontSampler*)(void*)handle; }
static FrontPipeline* front_pipeline(BtrcGpuPipeline* handle) { return (FrontPipeline*)(void*)handle; }
static FrontBatch* front_batch(BtrcGpuBatch* handle) { return (FrontBatch*)(void*)handle; }
static FrontFence* front_fence(BtrcGpuFence* handle) { return (FrontFence*)(void*)handle; }
static FrontSurface* front_surface(BtrcGpuSurface* handle) { return (FrontSurface*)(void*)handle; }
static FrontOcclusionPool* front_occlusion_pool(BtrcGpuOcclusionPool* handle) { return (FrontOcclusionPool*)(void*)handle; }

static void front_fence_retain(FrontFence* fence) {
    if (fence != NULL) { atomic_fetch_add_explicit(&fence->refs, 1u, memory_order_relaxed); }
}

static void front_fence_release(FrontFence* fence) {
    if (fence == NULL) { return; }
    if (atomic_fetch_sub_explicit(&fence->refs, 1u, memory_order_acq_rel) == 1u) {
        fence->driver->fence_destroy(fence->backend);
        front_pool_give(&front_fence_pool, fence);
    }
}

static void front_buffer_lock(FrontBuffer* buffer) {
    while (atomic_flag_test_and_set_explicit(&buffer->writeLock, memory_order_acquire)) {}
}

static void front_buffer_unlock(FrontBuffer* buffer) {
    atomic_flag_clear_explicit(&buffer->writeLock, memory_order_release);
}

static void front_buffer_retain(FrontBuffer* buffer) {
    if (buffer != NULL) { atomic_fetch_add_explicit(&buffer->refs, 1u, memory_order_relaxed); }
}

static void front_buffer_unref(FrontBuffer* buffer) {
    if (buffer != NULL && atomic_fetch_sub_explicit(&buffer->refs, 1u, memory_order_acq_rel) == 1u) {
        free(buffer);
    }
}

static void front_buffer_set_write_fence(FrontBuffer* buffer, FrontFence* fence) {
    FrontFence* oldFence = NULL;
    front_buffer_lock(buffer);
    if (!buffer->destroyed) {
        oldFence = buffer->lastWrite;
        buffer->lastWrite = fence;
        if (fence != NULL) { front_fence_retain(fence); }
    }
    front_buffer_unlock(buffer);
    front_fence_release(oldFence);
}

/* Tracks a buffer written by a command in `batch`. Deduplicates so repeated
 * writes to the same buffer hold at most one slot and one reference. */
static void front_batch_note_buffer_write(FrontBatch* batch, FrontBuffer* buffer) {
    if (batch == NULL || buffer == NULL || buffer->storage == BTRC_GPU_STORAGE_UPLOAD) { return; }
    for (uint32_t index = 0u; index < batch->writtenCount; index++) {
        if (batch->written[index] == buffer) { return; }
    }
    if (batch->writtenCount == batch->writtenCapacity) {
        if (batch->written == NULL) {
            batch->written = batch->writtenInline;
            batch->writtenCapacity = FRONT_BATCH_INLINE_WRITES;
        } else {
            uint32_t nextCapacity = batch->writtenCapacity * 2u;
            FrontBuffer** grown = (FrontBuffer**)malloc(nextCapacity * sizeof *grown);
            if (grown == NULL) { return; }
            memcpy(grown, batch->written, batch->writtenCount * sizeof *grown);
            if (batch->written != batch->writtenInline) { free(batch->written); }
            batch->written = grown;
            batch->writtenCapacity = nextCapacity;
        }
    }
    front_buffer_retain(buffer);
    batch->written[batch->writtenCount++] = buffer;
}

static void front_batch_clear_writes(FrontBatch* batch) {
    for (uint32_t index = 0u; index < batch->writtenCount; index++) {
        front_buffer_unref(batch->written[index]);
    }
    if (batch->written != NULL && batch->written != batch->writtenInline) { free(batch->written); }
    batch->written = NULL;
    batch->writtenCount = 0u;
    batch->writtenCapacity = 0u;
}

/* ------------------------------------------------------------------ */
/* Errors and small helpers                                            */
/* ------------------------------------------------------------------ */

#if defined(__GNUC__) || defined(__clang__)
#define FRONT_PRINTF(text, first) __attribute__((format(printf, text, first)))
#else
#define FRONT_PRINTF(text, first)
#endif

static bool front_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) FRONT_PRINTF(3, 4);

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

static bool front_out_of_memory(BtrcGpuError* error) {
    return front_fail(error, BTRC_GPU_OUT_OF_MEMORY, "the GPU driver front is out of host memory");
}

static bool front_in_range(uint32_t value, uint32_t first, uint32_t last) { return value >= first && value <= last; }

/* Whether [offset, offset + size) lies inside [0, total), without overflow. */
static bool front_range_fits(uint64_t offset, uint64_t size, uint64_t total) {
    return offset <= total && size <= total - offset;
}

static bool front_ranges_overlap(uint64_t firstOffset, uint64_t firstSize, uint64_t secondOffset, uint64_t secondSize) {
    return firstOffset < secondOffset + secondSize && secondOffset < firstOffset + firstSize;
}

static uint32_t front_mip_extent(uint32_t extent, uint32_t level) {
    uint32_t reduced = level < 32u ? extent >> level : 0u;
    return reduced == 0u ? 1u : reduced;
}

static const char* front_text(const char* text, const char* fallback) { return text != NULL ? text : fallback; }

static const char* front_shader_name(const BtrcGpuShaderDescriptor* shader) {
    return shader != NULL ? front_text(shader->name, "<unnamed>") : "<none>";
}

static const char* front_stage_name(uint32_t stage) {
    switch (stage) {
    case BTRC_GPU_STAGE_COMPUTE: return "compute";
    case BTRC_GPU_STAGE_VERTEX: return "vertex";
    case BTRC_GPU_STAGE_PIXEL: return "pixel";
    case BTRC_GPU_STAGE_GEOMETRY: return "geometry";
    case BTRC_GPU_STAGE_MESH: return "mesh";
    case BTRC_GPU_STAGE_OBJECT: return "object";
    case BTRC_GPU_STAGE_POINTWISE: return "stage";
    case BTRC_GPU_STAGE_ELEMENT: return "stage";
    default: return "unknown";
    }
}

static const char* front_backend_name(uint32_t backend) {
    switch (backend) {
    case BTRC_GPU_BACKEND_METAL: return "metal";
    case BTRC_GPU_BACKEND_VULKAN: return "vulkan";
    case BTRC_GPU_BACKEND_CUDA: return "cuda";
    case BTRC_GPU_BACKEND_WEBGPU: return "webgpu";
    case BTRC_GPU_BACKEND_D3D12: return "d3d12";
    default: return "auto";
    }
}

/* The payload a backend consumes, as `--gpu-target` spells it. */
static const char* front_backend_target(uint32_t backend) {
    switch (backend) {
    case BTRC_GPU_BACKEND_METAL: return "msl";
    case BTRC_GPU_BACKEND_VULKAN: return "spirv";
    case BTRC_GPU_BACKEND_CUDA: return "ptx";
    case BTRC_GPU_BACKEND_WEBGPU: return "wgsl";
    case BTRC_GPU_BACKEND_D3D12: return "dxbc";
    default: return "auto";
    }
}

static bool front_backend_accepts(uint32_t backend, uint32_t format) {
    switch (backend) {
    case BTRC_GPU_BACKEND_METAL: return format == BTRC_GPU_PAYLOAD_MSL_SOURCE || format == BTRC_GPU_PAYLOAD_METALLIB;
    case BTRC_GPU_BACKEND_VULKAN: return format == BTRC_GPU_PAYLOAD_SPIRV;
    case BTRC_GPU_BACKEND_CUDA: return format == BTRC_GPU_PAYLOAD_PTX;
    case BTRC_GPU_BACKEND_WEBGPU: return format == BTRC_GPU_PAYLOAD_WGSL;
    case BTRC_GPU_BACKEND_D3D12: return format == BTRC_GPU_PAYLOAD_DXBC;
    default: return false;
    }
}

static const char* front_feature_name(uint32_t feature) {
    switch (feature) {
    case BTRC_GPU_FEATURE_FLOAT16: return "FLOAT16";
    case BTRC_GPU_FEATURE_BFLOAT16: return "BFLOAT16";
    case BTRC_GPU_FEATURE_INT64: return "INT64";
    case BTRC_GPU_FEATURE_STORAGE_8BIT: return "STORAGE_8BIT";
    case BTRC_GPU_FEATURE_STORAGE_16BIT: return "STORAGE_16BIT";
    case BTRC_GPU_FEATURE_FORMATLESS_STORAGE: return "FORMATLESS_STORAGE";
    case BTRC_GPU_FEATURE_RENDER: return "RENDER";
    case BTRC_GPU_FEATURE_HOST_NO_COPY: return "HOST_NO_COPY";
    case BTRC_GPU_FEATURE_UNIFIED_MEMORY: return "UNIFIED_MEMORY";
    case BTRC_GPU_FEATURE_BLAS: return "BLAS";
    case BTRC_GPU_FEATURE_INDIRECT: return "INDIRECT";
    case BTRC_GPU_FEATURE_SHARED_TEXTURE: return "SHARED_TEXTURE";
    case BTRC_GPU_FEATURE_GEOMETRY: return "GEOMETRY";
    case BTRC_GPU_FEATURE_MESH: return "MESH";
    case BTRC_GPU_FEATURE_MESH_INDIRECT: return "MESH_INDIRECT";
    case BTRC_GPU_FEATURE_TEXTURE_ATOMIC: return "TEXTURE_ATOMIC";
    case BTRC_GPU_FEATURE_RENDER_PREPARATION: return "RENDER_PREPARATION";
    default: return "an unknown feature";
    }
}

/* The name of the lowest feature bit of a non-empty mask. */
static const char* front_first_feature(uint32_t mask) { return front_feature_name(mask & (~mask + 1u)); }

static bool front_format_valid(uint32_t format) {
    return front_in_range(format, BTRC_GPU_FORMAT_R8_UNORM, BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8);
}

static bool front_format_is_depth(uint32_t format) {
    return format == BTRC_GPU_FORMAT_DEPTH32_FLOAT || format == BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8;
}

static uint32_t front_format_sample_type(uint32_t format) {
    switch (format) {
    case BTRC_GPU_FORMAT_R16_UINT:
    case BTRC_GPU_FORMAT_R32_UINT: return BTRC_GPU_SAMPLE_UINT;
    case BTRC_GPU_FORMAT_R32_SINT: return BTRC_GPU_SAMPLE_INT;
    case BTRC_GPU_FORMAT_DEPTH32_FLOAT:
    case BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8: return BTRC_GPU_SAMPLE_DEPTH;
    default: return BTRC_GPU_SAMPLE_FLOAT;
    }
}

/* A format with its sRGB encoding removed, so a copy may cross the pair. */
static uint32_t front_format_linear(uint32_t format) {
    if (format == BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB) { return BTRC_GPU_FORMAT_RGBA8_UNORM; }
    if (format == BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB) { return BTRC_GPU_FORMAT_BGRA8_UNORM; }
    return format;
}

static bool front_sample_count_valid(uint32_t count) { return count == 1u || count == 2u || count == 4u || count == 8u; }

uint32_t btrc_gpu_format_texel_size(uint32_t format) {
    switch (format) {
    case BTRC_GPU_FORMAT_R8_UNORM: return 1u;
    case BTRC_GPU_FORMAT_RG8_UNORM:
    case BTRC_GPU_FORMAT_R16_UINT:
    case BTRC_GPU_FORMAT_R16_FLOAT: return 2u;
    case BTRC_GPU_FORMAT_RGBA8_UNORM:
    case BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB:
    case BTRC_GPU_FORMAT_BGRA8_UNORM:
    case BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB:
    case BTRC_GPU_FORMAT_RGB10A2_UNORM:
    case BTRC_GPU_FORMAT_RG16_FLOAT:
    case BTRC_GPU_FORMAT_R32_UINT:
    case BTRC_GPU_FORMAT_R32_SINT:
    case BTRC_GPU_FORMAT_R32_FLOAT:
    case BTRC_GPU_FORMAT_DEPTH32_FLOAT: return 4u;
    case BTRC_GPU_FORMAT_RGBA16_FLOAT:
    case BTRC_GPU_FORMAT_RG32_FLOAT:
    case BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8: return 8u;
    case BTRC_GPU_FORMAT_RGBA32_FLOAT: return 16u;
    default: return 0u;
    }
}

void btrc_gpu_swizzle_rb_u8(unsigned char* destination, const unsigned char* source, size_t pixelCount) {
    if (destination == NULL || source == NULL || pixelCount == 0u) { return; }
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
#if !(defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__)
    while (pixelCount >= 2u) {
        uint64_t pair;
        memcpy(&pair, source, sizeof pair);
        uint64_t ag = pair & UINT64_C(0xFF00FF00FF00FF00);
        uint64_t r  = (pair & UINT64_C(0x00FF000000FF0000)) >> 16;
        uint64_t b  = (pair & UINT64_C(0x000000FF000000FF)) << 16;
        uint64_t swapped = ag | r | b;
        memcpy(destination, &swapped, sizeof swapped);
        source += 8;
        destination += 8;
        pixelCount -= 2u;
    }
#endif
    while (pixelCount > 0u) {
        unsigned char b = source[0];
        unsigned char g = source[1];
        unsigned char r = source[2];
        unsigned char a = source[3];
        destination[0] = r;
        destination[1] = g;
        destination[2] = b;
        destination[3] = a;
        source += 4;
        destination += 4;
        pixelCount--;
    }
}

/* ------------------------------------------------------------------ */
/* Backend table and selection                                         */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver* const* front_override_drivers = NULL;
static uint32_t front_override_count = 0u;
/* The backend AUTO tries before the table order: the platform default of
 * src/language/gpu.toml, which is also the backend whose payload
 * `--gpu-target auto` embeds, so the two agree. AUTO when there is none. */
static uint32_t front_default_backend = (uint32_t)BTRC_GPU_DEFAULT_BACKEND;

/* BTRC_GPU_BACKEND, read once per process. 0: not read yet. 1: unset or
 * empty. 2: set to a name the front does not know. Otherwise 3 plus the
 * BtrcGpuBackend value. Racing readers store the same word. */
static atomic_uint front_environment = 0u;

static uint32_t front_backend_count(void) {
    uint32_t count = 0u;
    if (front_override_count != 0u) { return front_override_count; }
    while (btrc_gpu_platform_backends[count] != NULL) { count++; }
    return count;
}

/* The table at an index, or NULL when the row has none. */
static const BtrcGpuDriver* front_backend_at(uint32_t index) {
    if (front_override_count != 0u) { return front_override_drivers[index]; }
    return btrc_gpu_platform_backends[index]();
}

static bool front_driver_usable(const BtrcGpuDriver* driver) {
    return driver != NULL && driver->abi == BTRC_GPU_DRIVER_ABI && driver->available != NULL && driver->device_open != NULL;
}

static const BtrcGpuDriver* front_find_backend(uint32_t backend) {
    uint32_t count = front_backend_count();
    for (uint32_t index = 0u; index < count; index++) {
        const BtrcGpuDriver* driver = front_backend_at(index);
        if (driver != NULL && driver->backend == backend) { return driver; }
    }
    return NULL;
}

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

/* The backend BTRC_GPU_BACKEND names, AUTO when it names none. `*invalid` is
 * set when the variable holds an unknown name. */
static uint32_t front_environment_backend(bool* invalid) {
    unsigned int state = atomic_load_explicit(&front_environment, memory_order_acquire);
    if (state == 0u) {
        char value[64];
        if (!front_read_env("BTRC_GPU_BACKEND", value, sizeof value)) {
            state = 1u;
        } else if (strcmp(value, "metal") == 0) {
            state = 3u + (unsigned int)BTRC_GPU_BACKEND_METAL;
        } else if (strcmp(value, "vulkan") == 0) {
            state = 3u + (unsigned int)BTRC_GPU_BACKEND_VULKAN;
        } else if (strcmp(value, "cuda") == 0) {
            state = 3u + (unsigned int)BTRC_GPU_BACKEND_CUDA;
        } else if (strcmp(value, "webgpu") == 0) {
            state = 3u + (unsigned int)BTRC_GPU_BACKEND_WEBGPU;
        } else if (strcmp(value, "d3d12") == 0) {
            state = 3u + (unsigned int)BTRC_GPU_BACKEND_D3D12;
        } else {
            state = 2u;
        }
        atomic_store_explicit(&front_environment, state, memory_order_release);
    }
    *invalid = state == 2u;
    return state >= 3u ? (uint32_t)(state - 3u) : (uint32_t)BTRC_GPU_BACKEND_AUTO;
}

void btrc_gpu_override_backends(const BtrcGpuDriver* const* drivers, uint32_t count) {
    front_override_drivers = count != 0u ? drivers : NULL;
    front_override_count = drivers != NULL ? count : 0u;
    /* A replaced table is the whole order; the platform's comes with its default. */
    front_default_backend = front_override_count != 0u ? (uint32_t)BTRC_GPU_BACKEND_AUTO : (uint32_t)BTRC_GPU_DEFAULT_BACKEND;
    atomic_store_explicit(&front_environment, 0u, memory_order_release);
}

void btrc_gpu_override_default_backend(uint32_t backend) { front_default_backend = backend; }

/* Section 5.2, with the platform default of coordinator amendment A2 tried
 * before the table order. No fallback once a backend is named, by the
 * descriptor or by the environment. */
static const BtrcGpuDriver* front_select(const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error) {
    uint32_t requested = descriptor->backend;
    uint32_t count = front_backend_count();
    if (requested == BTRC_GPU_BACKEND_AUTO) {
        bool invalid = false;
        requested = front_environment_backend(&invalid);
        if (invalid) {
            char value[64];
            (void)front_read_env("BTRC_GPU_BACKEND", value, sizeof value);
            front_fail(error, BTRC_GPU_UNAVAILABLE, "BTRC_GPU_BACKEND is '%.60s'; the accepted values are metal, vulkan, cuda, webgpu and d3d12", value);
            return NULL;
        }
    }
    if (requested != BTRC_GPU_BACKEND_AUTO) {
        const BtrcGpuDriver* driver = front_find_backend(requested);
        if (driver == NULL) {
            front_fail(error, BTRC_GPU_UNAVAILABLE, "the %s GPU backend is not part of this build", front_backend_name(requested));
            return NULL;
        }
        if (driver->abi != BTRC_GPU_DRIVER_ABI) {
            front_fail(error, BTRC_GPU_UNAVAILABLE, "the %s GPU backend implements driver ABI %u; this runtime implements %u", front_backend_name(requested), (unsigned)driver->abi, (unsigned)BTRC_GPU_DRIVER_ABI);
            return NULL;
        }
        if (!front_driver_usable(driver) || !driver->available()) {
            front_fail(error, BTRC_GPU_UNAVAILABLE, "the %s GPU backend cannot open a device on this machine", front_backend_name(requested));
            return NULL;
        }
        return driver;
    }
    if (descriptor->preferCompute && descriptor->compatibleSurface == NULL) {
        const BtrcGpuDriver* cuda = front_find_backend(BTRC_GPU_BACKEND_CUDA);
        if (front_driver_usable(cuda) && cuda->available()) { return cuda; }
    }
    if (front_default_backend != BTRC_GPU_BACKEND_AUTO && front_default_backend != BTRC_GPU_BACKEND_CUDA) {
        const BtrcGpuDriver* preferred = front_find_backend(front_default_backend);
        if (front_driver_usable(preferred) && preferred->available()) { return preferred; }
    }
    for (uint32_t index = 0u; index < count; index++) {
        const BtrcGpuDriver* driver = front_backend_at(index);
        /* CUDA is compute-only and chosen only on request (decision 18). */
        if (!front_driver_usable(driver) || driver->backend == BTRC_GPU_BACKEND_CUDA) { continue; }
        if (driver->available()) { return driver; }
    }
    if (count == 0u) {
        front_fail(error, BTRC_GPU_UNAVAILABLE, "this build links no GPU backend");
    } else {
        front_fail(error, BTRC_GPU_UNAVAILABLE, "no GPU backend can open a device on this machine");
    }
    return NULL;
}

bool btrc_gpu_available(uint32_t backend) {
    uint32_t count = front_backend_count();
    if (backend == BTRC_GPU_BACKEND_AUTO) {
        bool invalid = false;
        backend = front_environment_backend(&invalid);
        if (invalid) { return false; }
    }
    if (backend != BTRC_GPU_BACKEND_AUTO) {
        const BtrcGpuDriver* driver = front_find_backend(backend);
        return front_driver_usable(driver) && driver->available();
    }
    for (uint32_t index = 0u; index < count; index++) {
        const BtrcGpuDriver* driver = front_backend_at(index);
        if (front_driver_usable(driver) && driver->available()) { return true; }
    }
    return false;
}

/* ------------------------------------------------------------------ */
/* Devices                                                             */
/* ------------------------------------------------------------------ */

BtrcGpuDevice* btrc_gpu_device_adopt(const BtrcGpuDriver* driver, BtrcGpuDevice* backendDevice, BtrcGpuError* error) {
    FrontDevice* device;
    if (driver == NULL || backendDevice == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "adopting a GPU device needs a driver table and a backend device");
        return NULL;
    }
    if (driver->abi != BTRC_GPU_DRIVER_ABI) {
        /* A table of another ABI cannot be trusted to close the device. */
        front_fail(error, BTRC_GPU_UNAVAILABLE, "the %s GPU backend implements driver ABI %u; this runtime implements %u", front_text(driver->name, "unnamed"), (unsigned)driver->abi, (unsigned)BTRC_GPU_DRIVER_ABI);
        return NULL;
    }
    device = (FrontDevice*)calloc(1u, sizeof *device);
    if (device == NULL) {
        driver->device_close(backendDevice);
        front_out_of_memory(error);
        return NULL;
    }
    atomic_init(&device->refs, 1u);
    device->driver = driver;
    device->backend = backendDevice;
#if defined(BTRC_GPU_THREADS_WIN32)
    InitializeCriticalSection(&device->computeLock);
    InitializeConditionVariable(&device->computeCond);
    device->computeSyncReady = true;
#elif defined(BTRC_GPU_THREADS_POSIX)
    if (pthread_mutex_init(&device->computeLock, NULL) != 0) {
        driver->device_close(backendDevice);
        free(device);
        front_out_of_memory(error);
        return NULL;
    }
    if (pthread_cond_init(&device->computeCond, NULL) != 0) {
        pthread_mutex_destroy(&device->computeLock);
        driver->device_close(backendDevice);
        free(device);
        front_out_of_memory(error);
        return NULL;
    }
    device->computeSyncReady = true;
#endif
    atomic_flag_clear(&device->uploadLock);
    device->uploadNextFlush = 1u;
    driver->device_info(backendDevice, &device->info);
    device->info.backend = driver->backend;
    device->info.name[sizeof device->info.name - 1u] = '\0';
    return (BtrcGpuDevice*)(void*)device;
}

BtrcGpuDevice* btrc_gpu_device_open(const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error) {
    const BtrcGpuDriver* driver;
    BtrcGpuDeviceDescriptor forwarded;
    BtrcGpuDevice* backend;
    BtrcGpuDevice* handle;
    uint32_t missing;
    if (descriptor == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "opening a GPU device needs a descriptor");
        return NULL;
    }
    if (descriptor->backend > BTRC_GPU_BACKEND_D3D12) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU device descriptor names backend %u, which does not exist", (unsigned)descriptor->backend);
        return NULL;
    }
    if ((descriptor->requiredFeatures & ~FRONT_FEATURE_MASK) != 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU device descriptor requires feature bits 0x%x, which do not exist", (unsigned)(descriptor->requiredFeatures & ~FRONT_FEATURE_MASK));
        return NULL;
    }
    if (descriptor->deviceIndex < -1) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU device index %d is invalid; use -1 for the default adapter", (int)descriptor->deviceIndex);
        return NULL;
    }
    if (descriptor->compatibleSurface != NULL && ((!front_in_range(descriptor->compatibleSurface->kind, BTRC_GPU_SURFACE_METAL_LAYER, BTRC_GPU_SURFACE_WIN32) && descriptor->compatibleSurface->kind != BTRC_GPU_SURFACE_COMPOSITION) || descriptor->compatibleSurface->first == NULL)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU device descriptor carries an invalid compatible surface source");
        return NULL;
    }
    driver = front_select(descriptor, error);
    if (driver == NULL) { return NULL; }
    forwarded = *descriptor;
    forwarded.backend = driver->backend;
    backend = driver->device_open(&forwarded, error);
    if (backend == NULL) { return NULL; }
    handle = btrc_gpu_device_adopt(driver, backend, error);
    if (handle == NULL) { return NULL; }
    missing = descriptor->requiredFeatures & ~front_device(handle)->info.features;
    if (missing != 0u) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s GPU device '%.80s' does not offer the required feature %s", front_backend_name(driver->backend), front_device(handle)->info.name, front_first_feature(missing));
        btrc_gpu_device_close(handle);
        return NULL;
    }
    return handle;
}

static void front_compute_lock(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    EnterCriticalSection(&device->computeLock);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_lock(&device->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_unlock(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    LeaveCriticalSection(&device->computeLock);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_mutex_unlock(&device->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_wait(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    SleepConditionVariableCS(&device->computeCond, &device->computeLock, INFINITE);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_cond_wait(&device->computeCond, &device->computeLock);
#else
    (void)device;
#endif
}

static void front_compute_broadcast(FrontDevice* device) {
#if defined(BTRC_GPU_THREADS_WIN32)
    WakeAllConditionVariable(&device->computeCond);
#elif defined(BTRC_GPU_THREADS_POSIX)
    pthread_cond_broadcast(&device->computeCond);
#else
    (void)device;
#endif
}

static void front_upload_close(FrontDevice* device);
static void front_upload_forget(FrontDevice* device, const BtrcGpuBuffer* buffer, const BtrcGpuTexture* texture);

void btrc_gpu_device_retain(BtrcGpuDevice* handle) {
    FrontDevice* device = front_device(handle);
    if (device != NULL) { atomic_fetch_add_explicit(&device->refs, 1u, memory_order_relaxed); }
}

void btrc_gpu_device_close(BtrcGpuDevice* handle) {
    FrontDevice* device = front_device(handle);
    if (device == NULL || atomic_fetch_sub_explicit(&device->refs, 1u, memory_order_acq_rel) != 1u) { return; }
#if defined(BTRC_GPU_THREADS_WIN32) || defined(BTRC_GPU_THREADS_POSIX)
    if (device->computeSyncReady) {
        front_compute_lock(device);
        device->prepareStop = true;
        device->prepareHead = 0u;
        device->prepareCount = 0u;
        front_compute_broadcast(device);
        bool joinWorker = device->prepareThreadStarted;
        device->prepareThreadStarted = false;
        front_compute_unlock(device);
        if (joinWorker) {
#if defined(BTRC_GPU_THREADS_WIN32)
            WaitForSingleObject(device->prepareThread, INFINITE);
            CloseHandle(device->prepareThread);
            device->prepareThread = NULL;
#else
            pthread_join(device->prepareThread, NULL);
#endif
        }
        free(device->prepareQueue);
        device->prepareQueue = NULL;
        device->prepareCapacity = 0u;
    }
#endif
    front_upload_close(device);
    for (uint32_t index = 0u; index < device->computeCapacity; index++) {
        if (device->compute[index].shader != NULL) {
            if (device->compute[index].pipeline != NULL) { device->driver->pipeline_destroy(device->compute[index].pipeline); }
            free(device->compute[index].specialized);
        }
    }
    free(device->compute);
    for (uint32_t fidx = 0u; fidx < device->fusedCount; fidx++) {
        if (device->fused[fidx].pipeline != NULL) {
            device->driver->pipeline_destroy(device->fused[fidx].pipeline);
        }
    }
#if defined(BTRC_GPU_THREADS_WIN32)
    if (device->computeSyncReady) { DeleteCriticalSection(&device->computeLock); }
#elif defined(BTRC_GPU_THREADS_POSIX)
    if (device->computeSyncReady) {
        pthread_cond_destroy(&device->computeCond);
        pthread_mutex_destroy(&device->computeLock);
    }
#endif
    device->driver->device_close(device->backend);
    free(device);
}

void btrc_gpu_device_info(BtrcGpuDevice* handle, BtrcGpuDeviceInfo* info) {
    if (info == NULL) { return; }
    if (handle == NULL) {
        memset(info, 0, sizeof *info);
        return;
    }
    *info = front_device(handle)->info;
}

bool btrc_gpu_device_wait_idle(BtrcGpuDevice* handle, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "waiting for a GPU device needs the device"); }
    if (!btrc_gpu_upload_flush(handle, error)) { return false; }
    return device->driver->device_wait_idle(device->backend, timeoutNanoseconds, error);
}

BtrcGpuDevice* btrc_gpu_backend_device(BtrcGpuDevice* handle, uint32_t backend) {
    FrontDevice* device = front_device(handle);
    return device != NULL && device->driver->backend == backend ? device->backend : NULL;
}

/* ------------------------------------------------------------------ */
/* Shader descriptors and the compute pipeline cache                   */
/* ------------------------------------------------------------------ */

static const BtrcGpuBindingDescriptor* front_find_binding(const BtrcGpuShaderDescriptor* shader, uint32_t slot) {
    for (uint32_t index = 0u; index < shader->bindingCount; index++) {
        if (shader->bindings[index].slot == slot) { return &shader->bindings[index]; }
    }
    return NULL;
}

static bool front_resource_matches_kind(const BtrcGpuBoundResource* resource, uint32_t kind) {
    if (resource->buffer != NULL && resource->texture == NULL && resource->sampler == NULL) {
        return kind == BTRC_GPU_BINDING_BUFFER;
    }
    if (resource->texture != NULL && resource->buffer == NULL) {
        return kind == BTRC_GPU_BINDING_TEXTURE || kind == BTRC_GPU_BINDING_STORAGE_TEXTURE || kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE;
    }
    if (resource->sampler != NULL && resource->buffer == NULL && resource->texture == NULL) {
        return kind == BTRC_GPU_BINDING_SAMPLER;
    }
    return false;
}

static const BtrcGpuBindingDescriptor* front_find_binding_for_resource(const BtrcGpuShaderDescriptor* shader, const BtrcGpuBoundResource* resource, uint32_t* outIndex) {
    const BtrcGpuBindingDescriptor* fallback = NULL;
    uint32_t fallbackIndex = 0u;
    for (uint32_t index = 0u; index < shader->bindingCount; index++) {
        const BtrcGpuBindingDescriptor* binding = &shader->bindings[index];
        if (binding->slot != resource->slot || binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) { continue; }
        if (front_resource_matches_kind(resource, binding->kind)) {
            if (outIndex != NULL) { *outIndex = index; }
            return binding;
        }
        if (fallback == NULL) {
            fallback = binding;
            fallbackIndex = index;
        }
    }
    if (fallback != NULL && outIndex != NULL) { *outIndex = fallbackIndex; }
    return fallback;
}

static bool front_texture_atomic_format(uint32_t format) {
    return format == BTRC_GPU_FORMAT_R32_UINT || format == BTRC_GPU_FORMAT_R32_SINT;
}

/* Everything about a descriptor that does not depend on a call. Run once per
 * pipeline, so a dispatch through a cached pipeline pays for none of it. */
static bool front_check_shader(const FrontDevice* device, const BtrcGpuShaderDescriptor* shader, uint32_t stage, BtrcGpuError* error) {
    const char* name;
    bool accepted = false;
    bool hasUniformBlock = false;
    bool separateTables = device->driver->backend == BTRC_GPU_BACKEND_METAL;
    uint64_t slots = 0u;
    uint64_t bufferSlots = 0u;
    uint64_t textureSlots = 0u;
    uint64_t samplerSlots = 0u;
    uint32_t missing;
    if (shader == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a %s shader descriptor is required", front_stage_name(stage)); }
    if (shader->abi != BTRC_GPU_DRIVER_ABI) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a shader descriptor was compiled for GPU driver ABI %u; this runtime implements %u", (unsigned)shader->abi, (unsigned)BTRC_GPU_DRIVER_ABI);
    }
    name = front_shader_name(shader);
    if (shader->specializationCount != 0u && shader->specializationTypes == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has no specialization types", name);
    }
    for (uint32_t i = 0; i < shader->specializationCount; i++) {
        if (!front_in_range(shader->specializationTypes[i], BTRC_GPU_SPECIALIZE_BOOL, BTRC_GPU_SPECIALIZE_BF16)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has an unknown specialization type at index %u", name, (unsigned)i);
        }
    }
    if (shader->stage != stage) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' is a %s entry; a %s entry is required here", name, front_stage_name(shader->stage), front_stage_name(stage));
    }
    if (shader->payloadCount != 0u && shader->payloads == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' counts payloads but carries none", name); }
    for (uint32_t index = 0u; index < shader->payloadCount; index++) {
        const BtrcGpuShaderPayload* payload = &shader->payloads[index];
        if (front_backend_accepts(device->driver->backend, payload->format) && payload->data != NULL && payload->size != 0u && payload->entry != NULL) { accepted = true; }
    }
    if (!accepted) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has no payload for the %s backend; compile it with --gpu-target %s", name, front_backend_name(device->driver->backend), front_backend_target(device->driver->backend));
    }
    if (shader->bindingCount > BTRC_GPU_MAX_BINDING_SLOTS || (shader->bindingCount != 0u && shader->bindings == NULL)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' declares %u bindings; at most %u slots exist", name, (unsigned)shader->bindingCount, (unsigned)BTRC_GPU_MAX_BINDING_SLOTS);
    }
    if (device->info.maxUniformBlockSize != 0u && shader->uniformSize > device->info.maxUniformBlockSize) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has a uniform block of %u bytes; the device allows %llu", name, (unsigned)shader->uniformSize, (unsigned long long)device->info.maxUniformBlockSize);
    }
    for (uint32_t index = 0u; index < shader->bindingCount; index++) {
        const BtrcGpuBindingDescriptor* binding = &shader->bindings[index];
        const char* parameter = front_text(binding->name, "<unnamed>");
        uint32_t width = binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE ? 2u : 1u;
        if (!front_in_range(binding->kind, BTRC_GPU_BINDING_UNIFORM_BLOCK, BTRC_GPU_BINDING_SAMPLER) || !front_in_range(binding->access, BTRC_GPU_ACCESS_READ, BTRC_GPU_ACCESS_READ_WRITE)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' has binding kind %u and access %u, which do not exist", name, parameter, (unsigned)binding->kind, (unsigned)binding->access);
        }
        if (binding->slot >= BTRC_GPU_MAX_BINDING_SLOTS || binding->slot + width > BTRC_GPU_MAX_BINDING_SLOTS) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' uses slot %u; at most %u slots exist", name, parameter, (unsigned)binding->slot, (unsigned)BTRC_GPU_MAX_BINDING_SLOTS);
        }
        if (separateTables) {
            uint64_t bit = (uint64_t)1u << binding->slot;
            if (binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK || binding->kind == BTRC_GPU_BINDING_BUFFER) {
                if ((bufferSlots & bit) != 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' reuses slot %u", name, parameter, (unsigned)binding->slot); }
                bufferSlots |= bit;
            } else if (binding->kind == BTRC_GPU_BINDING_SAMPLER) {
                if (binding->slot >= 16u) {
                    return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': sampler parameter '%.60s' uses slot %u; Metal supports sampler slots 0 to 15", name, parameter, (unsigned)binding->slot);
                }
                if ((samplerSlots & bit) != 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' reuses slot %u", name, parameter, (unsigned)binding->slot); }
                samplerSlots |= bit;
            } else if (binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) {
                uint64_t smpBit = (uint64_t)1u << (binding->slot + 1u);
                if (binding->slot + 1u >= 16u) {
                    return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': sampled texture '%.60s' uses sampler slot %u; Metal supports sampler slots 0 to 15", name, parameter, (unsigned)(binding->slot + 1u));
                }
                if ((textureSlots & bit) != 0u || (samplerSlots & smpBit) != 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' reuses slot %u", name, parameter, (unsigned)binding->slot); }
                textureSlots |= bit;
                samplerSlots |= smpBit;
            } else {
                if ((textureSlots & bit) != 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' reuses slot %u", name, parameter, (unsigned)binding->slot); }
                textureSlots |= bit;
            }
        } else {
            uint64_t bits = (((uint64_t)1u << width) - 1u) << binding->slot;
            if ((slots & bits) != 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' reuses slot %u", name, parameter, (unsigned)binding->slot); }
            slots |= bits;
        }
        switch (binding->kind) {
        case BTRC_GPU_BINDING_UNIFORM_BLOCK:
            if (hasUniformBlock || shader->uniformSize == 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' declares a uniform block binding without exactly one uniform block", name); }
            hasUniformBlock = true;
            break;
        case BTRC_GPU_BINDING_BUFFER:
            if (binding->elementSize == 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': buffer parameter '%.60s' has no element size", name, parameter); }
            if (binding->lengthOffset != BTRC_GPU_NO_LENGTH && ((binding->lengthOffset % 4u) != 0u || (uint64_t)binding->lengthOffset + 4u > shader->uniformSize)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the length word of buffer parameter '%.60s' lies outside the uniform block", name, parameter);
            }
            break;
        case BTRC_GPU_BINDING_TEXTURE:
        case BTRC_GPU_BINDING_STORAGE_TEXTURE:
        case BTRC_GPU_BINDING_SAMPLED_TEXTURE:
            if (!front_in_range(binding->dimension, BTRC_GPU_TEXTURE_2D, BTRC_GPU_TEXTURE_2D_MS) || !front_in_range(binding->sampleType, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_SAMPLE_DEPTH)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': texture parameter '%.60s' has dimension %u and sample type %u, which do not exist", name, parameter, (unsigned)binding->dimension, (unsigned)binding->sampleType);
            }
            if ((binding->flags & BTRC_GPU_BINDING_ATOMIC) != 0u &&
                (binding->kind != BTRC_GPU_BINDING_STORAGE_TEXTURE || binding->access != BTRC_GPU_ACCESS_READ_WRITE ||
                 (shader->requiredFeatures & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) == 0u ||
                 binding->dimension != BTRC_GPU_TEXTURE_2D || !front_texture_atomic_format(binding->format) ||
                 binding->sampleType != front_format_sample_type(binding->format))) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': atomic texture '%.60s' needs TEXTURE_ATOMIC and a read/write 2D R32_UINT or R32_SINT storage binding", name, parameter);
            }
            if (binding->format != BTRC_GPU_FORMAT_UNDEFINED && !front_format_valid(binding->format)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': texture parameter '%.60s' names format %u, which does not exist", name, parameter, (unsigned)binding->format);
            }
            break;
        default: break;
        }
    }
    if (stage == BTRC_GPU_STAGE_COMPUTE) {
        uint64_t total = (uint64_t)shader->workgroupSize[0] * shader->workgroupSize[1] * shader->workgroupSize[2];
        if (!front_in_range(shader->dispatchShape, BTRC_GPU_DISPATCH_ELEMENTS, BTRC_GPU_DISPATCH_GROUPS)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has dispatch shape %u, which does not exist", name, (unsigned)shader->dispatchShape);
        }
        if (shader->workgroupSize[0] == 0u || shader->workgroupSize[1] == 0u || shader->workgroupSize[2] == 0u || (device->info.maxWorkgroupTotal != 0u && total > device->info.maxWorkgroupTotal)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has workgroup size %u x %u x %u; the device allows a product of %u", name, (unsigned)shader->workgroupSize[0], (unsigned)shader->workgroupSize[1], (unsigned)shader->workgroupSize[2], (unsigned)device->info.maxWorkgroupTotal);
        }
        if (shader->uniformSize != 0u && shader->uniformSize < BTRC_GPU_DISPATCH_HEADER_SIZE) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has a uniform block smaller than the dispatch header", name);
        }
    } else if (stage == BTRC_GPU_STAGE_MESH || stage == BTRC_GPU_STAGE_OBJECT || stage == BTRC_GPU_STAGE_GEOMETRY) {
        if (shader->attributeCount != 0u || shader->vertexBufferCount != 0u || shader->colorTargetCount != 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': a %s stage cannot declare vertex inputs or pixel outputs", name, front_stage_name(stage));
        }
        if (stage != BTRC_GPU_STAGE_GEOMETRY) {
            uint32_t limit = device->info.maxWorkgroupTotal == 0u ? UINT32_MAX : device->info.maxWorkgroupTotal;
            for (uint32_t dim = 0; dim < 3u; dim++) {
                uint32_t size = shader->workgroupSize[dim];
                if (size == 0u || size > limit) {
                    return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has an invalid %s threadgroup size", name, front_stage_name(stage));
                }
                limit /= size;
            }
        }
    } else if (stage == BTRC_GPU_STAGE_VERTEX) {
        if (shader->attributeCount > BTRC_GPU_MAX_VERTEX_ATTRIBUTES || shader->vertexBufferCount > BTRC_GPU_MAX_VERTEX_BUFFERS || (shader->attributeCount != 0u && shader->attributes == NULL) || (shader->vertexBufferCount != 0u && shader->vertexBuffers == NULL)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' declares %u vertex attributes in %u buffers; at most %u and %u exist", name, (unsigned)shader->attributeCount, (unsigned)shader->vertexBufferCount, (unsigned)BTRC_GPU_MAX_VERTEX_ATTRIBUTES, (unsigned)BTRC_GPU_MAX_VERTEX_BUFFERS);
        }
        for (uint32_t index = 0u; index < shader->vertexBufferCount; index++) {
            if (shader->vertexBuffers[index].stride == 0u || !front_in_range(shader->vertexBuffers[index].step, BTRC_GPU_STEP_VERTEX, BTRC_GPU_STEP_INSTANCE)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': vertex buffer %u has an invalid layout", name, (unsigned)index);
            }
        }
        for (uint32_t index = 0u; index < shader->attributeCount; index++) {
            const BtrcGpuVertexAttribute* attribute = &shader->attributes[index];
            if (!front_in_range(attribute->format, BTRC_GPU_VERTEX_FLOAT, BTRC_GPU_VERTEX_UINT4) || attribute->buffer >= shader->vertexBufferCount || attribute->offset >= shader->vertexBuffers[attribute->buffer].stride) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': vertex attribute '%.60s' is invalid", name, front_text(attribute->name, "<unnamed>"));
            }
        }
    } else if (shader->colorTargetCount > BTRC_GPU_MAX_COLOR_TARGETS) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' writes %u color targets; at most %u are allowed", name, (unsigned)shader->colorTargetCount, (unsigned)BTRC_GPU_MAX_COLOR_TARGETS);
    }
    missing = shader->requiredFeatures & ~device->info.features;
    if (missing != 0u) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "shader '%.80s' needs the %s feature, which the %s device '%.60s' does not offer", name, front_first_feature(missing), front_backend_name(device->driver->backend), device->info.name);
    }
    return true;
}

/* The tuple belongs to the pipeline. Call arguments may live on the stack. */
static FrontSpecializedShader* front_specialize(const BtrcGpuShaderDescriptor* shader, const uint64_t* values, BtrcGpuError* error) {
    size_t count = shader->specializationCount;
    FrontSpecializedShader* copy;
    if (count == 0u) { return NULL; }
    if (count > (SIZE_MAX - sizeof *copy) / sizeof(uint64_t)) { front_out_of_memory(error); return NULL; }
    copy = calloc(1u, sizeof *copy + count * sizeof(uint64_t));
    if (copy == NULL) { front_out_of_memory(error); return NULL; }
    if (values != NULL) { memcpy(copy->values, values, count * sizeof(uint64_t)); }
    copy->descriptor = *shader;
    copy->descriptor.specializationValues = copy->values;
    return copy;
}

static bool front_same_specialization(const FrontSpecializedShader* copy, const uint64_t* values) {
    if (copy == NULL) { return true; }
    for (uint32_t i = 0u; i < copy->descriptor.specializationCount; i++) {
        if (copy->values[i] != (values == NULL ? 0u : values[i])) { return false; }
    }
    return true;
}

static bool front_check_values(const BtrcGpuShaderDescriptor* shader, const uint64_t* values, uint32_t count, BtrcGpuError* error) {
    if (count != shader->specializationCount || (shader->specializationCount != 0u && values == NULL)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' requires %u specialization values", front_shader_name(shader), (unsigned)shader->specializationCount);
    }
    for (uint32_t i = 0u; i < shader->specializationCount; i++) {
        uint64_t limit;
        switch (shader->specializationTypes[i]) {
        case BTRC_GPU_SPECIALIZE_BOOL: limit = 1u; break;
        case BTRC_GPU_SPECIALIZE_U8: limit = UINT8_MAX; break;
        case BTRC_GPU_SPECIALIZE_F16: case BTRC_GPU_SPECIALIZE_BF16: limit = UINT16_MAX; break;
        case BTRC_GPU_SPECIALIZE_I32: case BTRC_GPU_SPECIALIZE_U32: case BTRC_GPU_SPECIALIZE_F32: limit = UINT32_MAX; break;
        default: limit = UINT64_MAX; break;
        }
        if (values[i] > limit) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has invalid specialization bits at index %u", front_shader_name(shader), (unsigned)i); }
    }
    return true;
}

static bool front_check_specialization(const BtrcGpuArguments* arguments, uint32_t stage, BtrcGpuError* error) {
    return front_check_values(arguments->shaders[stage], arguments->specializationValues[stage], arguments->specializationCount[stage], error);
}

static FrontComputeEntry* front_compute_slot(FrontComputeEntry* entries, uint32_t capacity, const BtrcGpuShaderDescriptor* shader, const uint64_t* values) {
    uint64_t hash = (uint64_t)(uintptr_t)shader >> 4;
    for (uint32_t i = 0u; i < shader->specializationCount; i++) {
        hash = (hash ^ (values == NULL ? 0u : values[i])) * UINT64_C(1099511628211);
    }
    uint32_t index = (uint32_t)((hash * UINT64_C(0x9E3779B97F4A7C15)) >> 32) & (capacity - 1u);
    while (entries[index].shader != NULL) {
        if (entries[index].shader == shader && front_same_specialization(entries[index].specialized, values)) { break; }
        index = (index + 1u) & (capacity - 1u);
    }
    return &entries[index];
}

static BtrcGpuPipeline* front_cached_compute_pipeline(FrontDevice* device, const BtrcGpuShaderDescriptor* shader, const uint64_t* values) {
    BtrcGpuPipeline* pipeline = NULL;
    front_compute_lock(device);
    if (device->computeCapacity != 0u) {
        FrontComputeEntry* slot = front_compute_slot(device->compute, device->computeCapacity, shader, values);
        if (slot->shader != NULL && slot->state == FRONT_COMPUTE_READY) { pipeline = slot->pipeline; }
    }
    front_compute_unlock(device);
    return pipeline;
}

/* Creates (or waits for an in-flight compilation of) the pipeline of a
 * descriptor that `front_check_shader` accepted. Backend compilation runs
 * without holding `computeLock` so concurrent lookups and async warmup never
 * stall on one shader's compile time. */
static BtrcGpuPipeline* front_create_compute_pipeline(FrontDevice* device, const BtrcGpuShaderDescriptor* shader, const uint64_t* values, BtrcGpuError* error) {
    FrontComputeEntry* slot;
    const BtrcGpuShaderDescriptor* target = NULL;
    BtrcGpuPipeline* pipeline = NULL;
    front_compute_lock(device);
    for (;;) {
        if (device->computeCapacity != 0u) {
            slot = front_compute_slot(device->compute, device->computeCapacity, shader, values);
            if (slot->shader != NULL) {
                if (slot->state == FRONT_COMPUTE_READY) {
                    pipeline = slot->pipeline;
                    front_compute_unlock(device);
                    return pipeline;
                }
                if (slot->state == FRONT_COMPUTE_BUILDING) {
                    front_compute_wait(device);
                    continue;
                }
                /* Previous attempt failed: transition back to BUILDING and retry. */
                slot->state = FRONT_COMPUTE_BUILDING;
                target = slot->specialized == NULL ? shader : &slot->specialized->descriptor;
                break;
            }
        }
        if (device->computeCount >= device->computeCapacity / 2u) {
            if (device->computeCapacity > UINT32_MAX / 2u) {
                front_compute_unlock(device);
                front_out_of_memory(error);
                return NULL;
            }
            uint32_t capacity = device->computeCapacity == 0u ? 16u : device->computeCapacity * 2u;
            FrontComputeEntry* grown = (FrontComputeEntry*)calloc(capacity, sizeof *grown);
            if (grown == NULL) {
                front_compute_unlock(device);
                front_out_of_memory(error);
                return NULL;
            }
            for (uint32_t index = 0u; index < device->computeCapacity; index++) {
                FrontComputeEntry entry = device->compute[index];
                if (entry.shader != NULL) {
                    const uint64_t* tuple = entry.specialized == NULL ? NULL : entry.specialized->values;
                    *front_compute_slot(grown, capacity, entry.shader, tuple) = entry;
                }
            }
            free(device->compute);
            device->compute = grown;
            device->computeCapacity = capacity;
        }
        FrontSpecializedShader* specialized = front_specialize(shader, values, error);
        if (shader->specializationCount != 0u && specialized == NULL) {
            front_compute_unlock(device);
            return NULL;
        }
        slot = front_compute_slot(device->compute, device->computeCapacity, shader, values);
        slot->specialized = specialized;
        slot->shader = shader;
        slot->pipeline = NULL;
        slot->state = FRONT_COMPUTE_BUILDING;
        device->computeCount++;
        target = specialized == NULL ? shader : &specialized->descriptor;
        break;
    }
    front_compute_unlock(device);

    pipeline = device->driver->compute_pipeline_create(device->backend, target, error);

    front_compute_lock(device);
    slot = front_compute_slot(device->compute, device->computeCapacity, shader, values);
    if (pipeline != NULL) {
        slot->pipeline = pipeline;
        slot->state = FRONT_COMPUTE_READY;
    } else {
        slot->pipeline = NULL;
        slot->state = FRONT_COMPUTE_FAILED;
    }
    front_compute_broadcast(device);
    front_compute_unlock(device);
    return pipeline;
}

#if defined(BTRC_GPU_THREADS_WIN32) || defined(BTRC_GPU_THREADS_POSIX)
static void front_prepare_worker_run(FrontDevice* device) {
    for (;;) {
        front_compute_lock(device);
        while (!device->prepareStop && device->prepareCount == 0u) {
            front_compute_wait(device);
        }
        if (device->prepareStop) {
            front_compute_unlock(device);
            return;
        }
        const BtrcGpuShaderDescriptor* shader = device->prepareQueue[device->prepareHead];
        device->prepareHead = (device->prepareHead + 1u) % device->prepareCapacity;
        device->prepareCount--;
        front_compute_unlock(device);
        BtrcGpuError ignored;
        memset(&ignored, 0, sizeof ignored);
        (void)front_create_compute_pipeline(device, shader, NULL, &ignored);
    }
}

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

bool btrc_gpu_device_prepare(BtrcGpuDevice* handle, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "preparing a shader needs a GPU device"); }
    if (shader == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a compute shader descriptor is required"); }
    if (!front_check_shader(device, shader, BTRC_GPU_STAGE_COMPUTE, error)) { return false; }
    return front_create_compute_pipeline(device, shader, NULL, error) != NULL;
}

bool btrc_gpu_device_prepare_async(BtrcGpuDevice* handle, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "preparing a shader needs a GPU device"); }
    if (shader == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a compute shader descriptor is required"); }
    if (!front_check_shader(device, shader, BTRC_GPU_STAGE_COMPUTE, error)) { return false; }
#if defined(BTRC_GPU_THREADS_WIN32) || defined(BTRC_GPU_THREADS_POSIX)
    front_compute_lock(device);
    if (device->prepareStop) {
        front_compute_unlock(device);
        return true;
    }
    if (device->computeCapacity != 0u) {
        FrontComputeEntry* slot = front_compute_slot(device->compute, device->computeCapacity, shader, NULL);
        if (slot->shader != NULL && (slot->state == FRONT_COMPUTE_READY || slot->state == FRONT_COMPUTE_BUILDING)) {
            front_compute_unlock(device);
            return true;
        }
    }
    for (uint32_t offset = 0u; offset < device->prepareCount; offset++) {
        uint32_t index = (device->prepareHead + offset) % device->prepareCapacity;
        if (device->prepareQueue[index] == shader) {
            front_compute_unlock(device);
            return true;
        }
    }
    if (device->prepareCount == device->prepareCapacity) {
        if (device->prepareCapacity > UINT32_MAX / 2u) {
            front_compute_unlock(device);
            front_out_of_memory(error);
            return false;
        }
        uint32_t capacity = device->prepareCapacity == 0u ? 16u : device->prepareCapacity * 2u;
        const BtrcGpuShaderDescriptor** grown = (const BtrcGpuShaderDescriptor**)calloc(capacity, sizeof *grown);
        if (grown == NULL) {
            front_compute_unlock(device);
            front_out_of_memory(error);
            return false;
        }
        for (uint32_t offset = 0u; offset < device->prepareCount; offset++) {
            grown[offset] = device->prepareQueue[(device->prepareHead + offset) % device->prepareCapacity];
        }
        free(device->prepareQueue);
        device->prepareQueue = grown;
        device->prepareHead = 0u;
        device->prepareCapacity = capacity;
    }
    uint32_t tail = (device->prepareHead + device->prepareCount) % device->prepareCapacity;
    device->prepareQueue[tail] = shader;
    device->prepareCount++;
    if (!device->prepareThreadStarted) {
#if defined(BTRC_GPU_THREADS_WIN32)
        device->prepareThread = CreateThread(NULL, 0u, front_prepare_worker_main, device, 0u, NULL);
        if (device->prepareThread == NULL) {
            device->prepareCount--;
            front_compute_unlock(device);
            return front_fail(error, BTRC_GPU_INTERNAL, "cannot start the background GPU shader preparation thread");
        }
#else
        if (pthread_create(&device->prepareThread, NULL, front_prepare_worker_main, device) != 0) {
            device->prepareCount--;
            front_compute_unlock(device);
            return front_fail(error, BTRC_GPU_INTERNAL, "cannot start the background GPU shader preparation thread");
        }
#endif
        device->prepareThreadStarted = true;
    }
    front_compute_broadcast(device);
    front_compute_unlock(device);
    return true;
#else
    return front_create_compute_pipeline(device, shader, NULL, error) != NULL;
#endif
}

bool btrc_gpu_device_is_prepared(BtrcGpuDevice* handle, const BtrcGpuShaderDescriptor* shader) {
    FrontDevice* device = front_device(handle);
    if (device == NULL || shader == NULL) { return false; }
    return front_cached_compute_pipeline(device, shader, NULL) != NULL;
}

/* ------------------------------------------------------------------ */
/* Buffers                                                             */
/* ------------------------------------------------------------------ */

static bool front_check_buffer_descriptor(const FrontDevice* device, const BtrcGpuBufferDescriptor* descriptor, BtrcGpuError* error) {
    if (device == NULL || descriptor == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a GPU buffer needs a device and a descriptor"); }
    if (descriptor->size == 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU buffer '%.60s' has size zero", front_text(descriptor->label, "")); }
    if (device->info.maxBufferSize != 0u && descriptor->size > device->info.maxBufferSize) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU buffer '%.60s' asks for %llu bytes; the device allows %llu", front_text(descriptor->label, ""), (unsigned long long)descriptor->size, (unsigned long long)device->info.maxBufferSize);
    }
    if ((descriptor->usage & ~FRONT_BUFFER_USAGE_MASK) != 0u || !front_in_range(descriptor->storage, BTRC_GPU_STORAGE_DEVICE, BTRC_GPU_STORAGE_READBACK)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU buffer '%.60s' has usage 0x%x and storage %u, which do not exist", front_text(descriptor->label, ""), (unsigned)descriptor->usage, (unsigned)descriptor->storage);
    }
    return true;
}

/* The usage a backend sees: staging storage implies its copy role. */
static uint32_t front_effective_buffer_usage(const BtrcGpuBufferDescriptor* descriptor) {
    uint32_t usage = descriptor->usage;
    if (descriptor->storage == BTRC_GPU_STORAGE_UPLOAD) { usage |= BTRC_GPU_BUFFER_COPY_SOURCE; }
    if (descriptor->storage == BTRC_GPU_STORAGE_READBACK) { usage |= BTRC_GPU_BUFFER_COPY_DESTINATION; }
    return usage;
}

static BtrcGpuBuffer* front_wrap_buffer(FrontDevice* device, BtrcGpuBuffer* backend, const BtrcGpuBufferDescriptor* descriptor, BtrcGpuError* error) {
    FrontBuffer* buffer = (FrontBuffer*)calloc(1u, sizeof *buffer);
    if (buffer == NULL) {
        device->driver->buffer_destroy(backend);
        front_out_of_memory(error);
        return NULL;
    }
    buffer->device = device;
    buffer->backend = backend;
    buffer->size = descriptor->size;
    buffer->usage = descriptor->usage;
    buffer->storage = descriptor->storage;
    atomic_init(&buffer->refs, 1u);
    atomic_init(&buffer->uploadPending, 0u);
    atomic_flag_clear(&buffer->writeLock);
    return (BtrcGpuBuffer*)(void*)buffer;
}

BtrcGpuBuffer* btrc_gpu_buffer_create(BtrcGpuDevice* handle, const BtrcGpuBufferDescriptor* descriptor, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuBufferDescriptor forwarded;
    BtrcGpuBuffer* backend;
    if (!front_check_buffer_descriptor(device, descriptor, error)) { return NULL; }
    forwarded = *descriptor;
    forwarded.usage = front_effective_buffer_usage(descriptor);
    backend = device->driver->buffer_create(device->backend, &forwarded, error);
    if (backend == NULL) { return NULL; }
    return front_wrap_buffer(device, backend, &forwarded, error);
}

/* On a failure of the front's own checks `release` is not called: the bytes
 * stay the caller's. A backend that fails owns that decision itself. */
BtrcGpuBuffer* btrc_gpu_buffer_wrap_host(BtrcGpuDevice* handle, const BtrcGpuBufferDescriptor* descriptor, void* bytes, BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuBufferDescriptor forwarded;
    BtrcGpuBuffer* backend;
    if (!front_check_buffer_descriptor(device, descriptor, error)) { return NULL; }
    if (bytes == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "wrapping host memory in GPU buffer '%.60s' needs the memory", front_text(descriptor->label, ""));
        return NULL;
    }
    if ((device->info.features & BTRC_GPU_FEATURE_HOST_NO_COPY) == 0u) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' cannot share host memory with the GPU without a copy", front_backend_name(device->driver->backend), device->info.name);
        return NULL;
    }
    forwarded = *descriptor;
    forwarded.usage = front_effective_buffer_usage(descriptor);
    backend = device->driver->buffer_wrap_host(device->backend, &forwarded, bytes, release, context, error);
    if (backend == NULL) { return NULL; }
    return front_wrap_buffer(device, backend, &forwarded, error);
}

/* Destroys a buffer no committed copy names: the ring's own pages. */
static void front_buffer_release(BtrcGpuBuffer* handle) {
    FrontBuffer* buffer = front_buffer(handle);
    FrontFence* oldFence;
    if (buffer == NULL) { return; }
    front_buffer_lock(buffer);
    buffer->destroyed = true;
    oldFence = buffer->lastWrite;
    buffer->lastWrite = NULL;
    front_buffer_unlock(buffer);
    front_fence_release(oldFence);
    buffer->device->driver->buffer_destroy(buffer->backend);
    buffer->backend = NULL;
    front_buffer_unref(buffer);
}

void btrc_gpu_buffer_destroy(BtrcGpuBuffer* handle) {
    FrontBuffer* buffer = front_buffer(handle);
    if (buffer == NULL) { return; }
    front_upload_forget(buffer->device, handle, NULL);
    front_buffer_release(handle);
}

uint64_t btrc_gpu_buffer_size(BtrcGpuBuffer* handle) { return handle != NULL ? front_buffer(handle)->size : 0u; }

uint32_t btrc_gpu_buffer_storage(BtrcGpuBuffer* handle) { return handle != NULL ? front_buffer(handle)->storage : 0u; }

void* btrc_gpu_buffer_contents(BtrcGpuBuffer* handle) {
    FrontBuffer* buffer = front_buffer(handle);
    if (buffer == NULL || buffer->storage == BTRC_GPU_STORAGE_DEVICE) { return NULL; }
    return buffer->device->driver->buffer_contents(buffer->backend);
}

void btrc_gpu_buffer_did_modify(BtrcGpuBuffer* handle, uint64_t offset, uint64_t size) {
    FrontBuffer* buffer = front_buffer(handle);
    if (buffer == NULL || size == 0u || (buffer->storage != BTRC_GPU_STORAGE_SHARED && buffer->storage != BTRC_GPU_STORAGE_UPLOAD) || buffer->readOnly || !front_range_fits(offset, size, buffer->size)) { return; }
    buffer->device->driver->buffer_did_modify(buffer->backend, offset, size);
}

void btrc_gpu_buffer_set_readback_limit(BtrcGpuBuffer* handle, uint64_t limitBytes) {
    FrontBuffer* buffer = front_buffer(handle);
    if (buffer == NULL || buffer->storage != BTRC_GPU_STORAGE_SHARED) { return; }
    if (limitBytes > buffer->size) { limitBytes = buffer->size; }
    if (buffer->device->driver->buffer_set_readback_limit != NULL) {
        buffer->device->driver->buffer_set_readback_limit(buffer->backend, limitBytes);
    }
}

void btrc_gpu_batch_note_readback_range(BtrcGpuBatch* batchHandle, BtrcGpuBuffer* bufferHandle, uint64_t offset, uint64_t size) {
    FrontBatch* batch = front_batch(batchHandle);
    FrontBuffer* buffer = front_buffer(bufferHandle);
    if (batch == NULL || buffer == NULL || buffer->device != batch->device || buffer->storage != BTRC_GPU_STORAGE_SHARED) { return; }
    if (offset > buffer->size) { return; }
    if (size > buffer->size - offset) { size = buffer->size - offset; }
    if (batch->device->driver->batch_note_readback_range != NULL) {
        batch->device->driver->batch_note_readback_range(batch->backend, buffer->backend, offset, size);
    }
}

bool btrc_gpu_buffer_wait(BtrcGpuBuffer* handle, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    FrontBuffer* buffer = front_buffer(handle);
    FrontFence* fence;
    BtrcGpuFenceState state;
    if (buffer == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "waiting for a GPU buffer needs the buffer"); }
    if (buffer->storage == BTRC_GPU_STORAGE_UPLOAD) { return true; }
    if (atomic_load_explicit(&buffer->uploadPending, memory_order_acquire) != 0u) {
        if (!btrc_gpu_upload_flush((BtrcGpuDevice*)(void*)buffer->device, error)) { return false; }
    }
    front_buffer_lock(buffer);
    fence = buffer->lastWrite;
    if (fence != NULL) { front_fence_retain(fence); }
    front_buffer_unlock(buffer);
    if (fence == NULL) { return true; }
    state = fence->driver->fence_wait(fence->backend, timeoutNanoseconds, error);
    if (state == BTRC_GPU_FENCE_SIGNALED) {
        FrontFence* cleared = NULL;
        front_buffer_lock(buffer);
        if (buffer->lastWrite == fence) {
            buffer->lastWrite = NULL;
            cleared = fence;
        }
        front_buffer_unlock(buffer);
        front_fence_release(cleared);
        front_fence_release(fence);
        return true;
    }
    front_fence_release(fence);
    if (state == BTRC_GPU_FENCE_PENDING) {
        return front_fail(error, BTRC_GPU_TIMEOUT, "waiting for GPU writes to complete timed out");
    }
    return false;
}

BtrcGpuBuffer* btrc_gpu_backend_buffer(BtrcGpuBuffer* handle, uint32_t backend) {
    FrontBuffer* buffer = front_buffer(handle);
    return buffer != NULL && buffer->device->driver->backend == backend ? buffer->backend : NULL;
}

/* ---- Mapped files -------------------------------------------------- */

#if !defined(_WIN32)

typedef struct FrontMapping {
    void* address;
    size_t length;
} FrontMapping;

static void front_release_mapping(void* bytes, uint64_t size, void* context) {
    FrontMapping* mapping = (FrontMapping*)context;
    (void)bytes;
    (void)size;
    (void)munmap(mapping->address, mapping->length);
    free(mapping);
}

/* Reads `size` bytes at `offset` of an open file into `destination`. */
static bool front_read_file(int file, const char* path, uint64_t offset, uint64_t size, unsigned char* destination, BtrcGpuError* error) {
    uint64_t done = 0u;
    while (done < size) {
        uint64_t remaining = size - done;
        size_t chunk = remaining > (1u << 30) ? (size_t)(1u << 30) : (size_t)remaining;
        ssize_t count = pread(file, destination + done, chunk, (off_t)(offset + done));
        if (count < 0 && errno == EINTR) { continue; }
        if (count <= 0) { return front_fail(error, BTRC_GPU_INTERNAL, "cannot read '%.120s': %.60s", path, count < 0 ? strerror(errno) : "the file ended early"); }
        done += (uint64_t)count;
    }
    return true;
}

#else

typedef struct FrontMapping {
    void* view;
} FrontMapping;

static void front_release_mapping(void* bytes, uint64_t size, void* context) {
    FrontMapping* mapping = (FrontMapping*)context;
    (void)bytes;
    (void)size;
    (void)UnmapViewOfFile(mapping->view);
    free(mapping);
}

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

/* Maps `size` bytes at `offset`, which must be a multiple of the allocation
 * granularity, read-only. */
static void* front_map_view(HANDLE mapping, uint64_t offset, uint64_t size) {
    if (size == 0u || (uint64_t)(SIZE_T)size != size) { return NULL; }
    return MapViewOfFile(mapping, FILE_MAP_READ, (DWORD)(offset >> 32), (DWORD)(offset & 0xFFFFFFFFu), (SIZE_T)size);
}

#endif

/* The upload path of map_file: the bytes go through an UPLOAD buffer into
 * DEVICE storage, in one batch whose fence is waited for without a limit. */
static BtrcGpuBuffer* front_upload_file(BtrcGpuDevice* handle, const char* path, uint64_t size, uint32_t usage, bool (*reader)(void* source, const char* path, uint64_t size, unsigned char* destination, BtrcGpuError* error), void* source, BtrcGpuError* error) {
    BtrcGpuBufferDescriptor target = {size, usage | BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE, path};
    BtrcGpuBufferDescriptor staging = {size, 0u, BTRC_GPU_STORAGE_UPLOAD, "btrc mapped file staging"};
    BtrcGpuBuffer* buffer = btrc_gpu_buffer_create(handle, &target, error);
    BtrcGpuBuffer* upload = buffer != NULL ? btrc_gpu_buffer_create(handle, &staging, error) : NULL;
    BtrcGpuBatch* batch = NULL;
    BtrcGpuFence* fence = NULL;
    unsigned char* bytes = upload != NULL ? (unsigned char*)btrc_gpu_buffer_contents(upload) : NULL;
    bool done = false;
    if (upload != NULL && bytes == NULL) { front_fail(error, BTRC_GPU_INTERNAL, "the GPU backend exposes no host address for an UPLOAD buffer"); }
    if (bytes != NULL && reader(source, path, size, bytes, error)) {
        btrc_gpu_buffer_did_modify(upload, 0u, size);
        batch = btrc_gpu_batch_begin(handle, error);
        if (batch != NULL && !btrc_gpu_batch_copy_buffer(batch, upload, 0u, buffer, 0u, size, error)) {
            btrc_gpu_batch_discard(batch);
            batch = NULL;
        }
        fence = batch != NULL ? btrc_gpu_batch_submit(batch, error) : NULL;
        done = fence != NULL && btrc_gpu_fence_wait(fence, UINT64_MAX, error) == BTRC_GPU_FENCE_SIGNALED;
        btrc_gpu_fence_destroy(fence);
    }
    btrc_gpu_buffer_destroy(upload);
    if (!done) {
        btrc_gpu_buffer_destroy(buffer);
        return NULL;
    }
    front_buffer(buffer)->usage = usage;
    front_buffer(buffer)->readOnly = true;
    return buffer;
}

static const char* front_path_tail(const char* path) {
    size_t length = path != NULL ? strlen(path) : 0u;
    return length > 120u ? path + (length - 120u) : path;
}

#if !defined(_WIN32)

typedef struct FrontFileSource {
    int file;
    uint64_t offset;
} FrontFileSource;

static bool front_read_source(void* source, const char* path, uint64_t size, unsigned char* destination, BtrcGpuError* error) {
    FrontFileSource* file = (FrontFileSource*)source;
    return front_read_file(file->file, path, file->offset, size, destination, error);
}

BtrcGpuBuffer* btrc_gpu_buffer_map_file(BtrcGpuDevice* handle, const char* path, uint64_t offset, uint64_t size, uint32_t usage, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuBufferDescriptor descriptor = {size, usage, BTRC_GPU_STORAGE_SHARED, path};
    BtrcGpuBuffer* result = NULL;
    struct stat status;
    long page;
    int file;
    if (path == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "mapping a file into a GPU buffer needs a path");
        return NULL;
    }
    if (!front_check_buffer_descriptor(device, &descriptor, error)) { return NULL; }
    file = open(path, O_RDONLY);
    if (file < 0) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': %.60s", front_path_tail(path), strerror(errno));
        return NULL;
    }
    if (fstat(file, &status) != 0 || status.st_size < 0 || !front_range_fits(offset, size, (uint64_t)status.st_size)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "bytes %llu to %llu lie outside '%.120s'", (unsigned long long)offset, (unsigned long long)(offset + size), front_path_tail(path));
        (void)close(file);
        return NULL;
    }
    page = sysconf(_SC_PAGESIZE);
    if ((device->info.features & BTRC_GPU_FEATURE_HOST_NO_COPY) != 0u && page > 0 && (offset % (uint64_t)page) == 0u) {
        /* The mapping is rounded up to whole pages, which a no-copy buffer
         * needs; the tail of the last page reads as the file's next bytes or
         * as zeros. The front keeps reporting the size that was asked for. */
        uint64_t rounded = (size + (uint64_t)page - 1u) / (uint64_t)page * (uint64_t)page;
        FrontMapping* mapping = (FrontMapping*)malloc(sizeof *mapping);
        /* Use private copy-on-write mapping with write protection so drivers
         * such as NVIDIA's VK_EXT_external_memory_host accept the VMA while
         * leaving the read-only file descriptor untouched; fall back to
         * PROT_READ if the OS refuses PROT_WRITE. */
        void* address = mapping != NULL ? mmap(NULL, (size_t)rounded, PROT_READ | PROT_WRITE, MAP_PRIVATE, file, (off_t)offset) : MAP_FAILED;
        if (mapping != NULL && address == MAP_FAILED) {
            address = mmap(NULL, (size_t)rounded, PROT_READ, MAP_PRIVATE, file, (off_t)offset);
        }
        if (mapping != NULL && address != MAP_FAILED) {
            BtrcGpuBuffer* backend;
            mapping->address = address;
            mapping->length = (size_t)rounded;
            descriptor.size = rounded;
            backend = device->driver->buffer_wrap_host(device->backend, &descriptor, address, front_release_mapping, mapping, NULL);
            if (backend != NULL) {
                descriptor.size = size;
                result = front_wrap_buffer(device, backend, &descriptor, error);
                if (result != NULL) { front_buffer(result)->readOnly = true; }
                (void)close(file);
                return result;
            }
            /* A backend that fails `buffer_wrap_host` has not taken the
             * bytes and does not call `release`, so the mapping is still
             * ours to undo. The upload path below still works. */
            (void)munmap(address, (size_t)rounded);
            free(mapping);
        } else {
            free(mapping);
        }
    }
    {
        FrontFileSource source = {file, offset};
        result = front_upload_file(handle, path, size, usage, front_read_source, &source, error);
    }
    (void)close(file);
    return result;
}

#else

typedef struct FrontFileSource {
    const unsigned char* bytes;
} FrontFileSource;

static bool front_read_source(void* source, const char* path, uint64_t size, unsigned char* destination, BtrcGpuError* error) {
    FrontFileSource* file = (FrontFileSource*)source;
    (void)path;
    (void)error;
    memcpy(destination, file->bytes, (size_t)size);
    return true;
}

BtrcGpuBuffer* btrc_gpu_buffer_map_file(BtrcGpuDevice* handle, const char* path, uint64_t offset, uint64_t size, uint32_t usage, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuBufferDescriptor descriptor = {size, usage, BTRC_GPU_STORAGE_SHARED, path};
    BtrcGpuBuffer* result = NULL;
    LARGE_INTEGER length;
    SYSTEM_INFO system;
    HANDLE file;
    HANDLE mapping;
    uint64_t base;
    uint64_t delta;
    void* view;
    if (path == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "mapping a file into a GPU buffer needs a path");
        return NULL;
    }
    if (!front_check_buffer_descriptor(device, &descriptor, error)) { return NULL; }
    file = front_open_file(path);
    if (file == INVALID_HANDLE_VALUE) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cannot open '%.120s': Win32 error %lu", front_path_tail(path), (unsigned long)GetLastError());
        return NULL;
    }
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &length) || length.QuadPart < 0 || !front_range_fits(offset, size, (uint64_t)length.QuadPart)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "bytes %llu to %llu lie outside '%.120s'", (unsigned long long)offset, (unsigned long long)(offset + size), front_path_tail(path));
        (void)CloseHandle(file);
        return NULL;
    }
    /* A view stays valid after both handles close. */
    mapping = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
    (void)CloseHandle(file);
    if (mapping == NULL) {
        front_fail(error, BTRC_GPU_INTERNAL, "cannot map '%.120s': Win32 error %lu", front_path_tail(path), (unsigned long)GetLastError());
        return NULL;
    }
    GetSystemInfo(&system);
    /* MapViewOfFile requires `base` to sit on dwAllocationGranularity; offsetting
     * into the view still yields a dwPageSize-aligned pointer when `offset` is
     * page-aligned, and `owner->view` preserves the base for UnmapViewOfFile. */
    base = system.dwAllocationGranularity > 0u ? offset - offset % system.dwAllocationGranularity : offset;
    delta = offset - base;
    view = size <= UINT64_MAX - delta ? front_map_view(mapping, base, size + delta) : NULL;
    (void)CloseHandle(mapping);
    if (view == NULL) {
        front_fail(error, BTRC_GPU_INTERNAL, "cannot map '%.120s': Win32 error %lu", path, (unsigned long)GetLastError());
        return NULL;
    }
    if ((device->info.features & BTRC_GPU_FEATURE_HOST_NO_COPY) != 0u && system.dwPageSize > 0u && (offset % system.dwPageSize) == 0u) {
        /* The view covers whole pages, which a no-copy buffer needs; the
         * tail of the last page reads as the file's next bytes or as zeros.
         * The front keeps reporting the size that was asked for. */
        uint64_t rem = size % system.dwPageSize;
        uint64_t rounded = rem == 0u ? size : (size <= UINT64_MAX - (system.dwPageSize - rem) ? size + (system.dwPageSize - rem) : 0u);
        FrontMapping* owner = rounded > 0u ? (FrontMapping*)malloc(sizeof *owner) : NULL;
        if (owner != NULL) {
            BtrcGpuBuffer* backend;
            owner->view = view;
            descriptor.size = rounded;
            backend = device->driver->buffer_wrap_host(device->backend, &descriptor, (unsigned char*)view + delta, front_release_mapping, owner, NULL);
            if (backend != NULL) {
                descriptor.size = size;
                result = front_wrap_buffer(device, backend, &descriptor, error);
                if (result != NULL) { front_buffer(result)->readOnly = true; }
                return result;
            }
            /* A backend that fails `buffer_wrap_host` has not taken the
             * view and does not call `release`; the upload path still works. */
            free(owner);
        }
    }
    {
        FrontFileSource source = {(const unsigned char*)view + delta};
        result = front_upload_file(handle, path, size, usage, front_read_source, &source, error);
    }
    (void)UnmapViewOfFile(view);
    return result;
}

#endif

/* ------------------------------------------------------------------ */
/* Textures and samplers                                               */
/* ------------------------------------------------------------------ */

static uint32_t front_full_mip_count(const BtrcGpuTextureDescriptor* descriptor) {
    uint32_t extent = descriptor->width > descriptor->height ? descriptor->width : descriptor->height;
    uint32_t levels = 1u;
    if (descriptor->dimension == BTRC_GPU_TEXTURE_3D && descriptor->depthOrLayers > extent) { extent = descriptor->depthOrLayers; }
    while (extent > 1u) {
        extent >>= 1;
        levels++;
    }
    return levels;
}

BtrcGpuTexture* btrc_gpu_texture_create(BtrcGpuDevice* handle, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontTexture* texture;
    BtrcGpuTexture* backend;
    const char* label;
    uint32_t limit;
    if (device == NULL || descriptor == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a GPU texture needs a device and a descriptor");
        return NULL;
    }
    label = front_text(descriptor->label, "");
    if (!front_in_range(descriptor->dimension, BTRC_GPU_TEXTURE_2D, BTRC_GPU_TEXTURE_2D_MS) || !front_format_valid(descriptor->format)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' has dimension %u and format %u, which do not exist", label, (unsigned)descriptor->dimension, (unsigned)descriptor->format);
        return NULL;
    }
    limit = descriptor->dimension == BTRC_GPU_TEXTURE_3D ? device->info.maxTextureDimension3D : device->info.maxTextureDimension2D;
    if (descriptor->width == 0u || descriptor->height == 0u || descriptor->depthOrLayers == 0u || (limit != 0u && (descriptor->width > limit || descriptor->height > limit))) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' is %u x %u x %u texels; each edge must be between 1 and %u", label, (unsigned)descriptor->width, (unsigned)descriptor->height, (unsigned)descriptor->depthOrLayers, (unsigned)limit);
        return NULL;
    }
    if ((descriptor->dimension == BTRC_GPU_TEXTURE_1D || descriptor->dimension == BTRC_GPU_TEXTURE_1D_ARRAY) && descriptor->height != 1u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "1D GPU texture '%.60s' must have height 1, not %u", label, (unsigned)descriptor->height);
        return NULL;
    }
    if ((descriptor->dimension == BTRC_GPU_TEXTURE_CUBE || descriptor->dimension == BTRC_GPU_TEXTURE_CUBE_ARRAY) && descriptor->width != descriptor->height) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "cube GPU texture '%.60s' must be square, not %u x %u", label, (unsigned)descriptor->width, (unsigned)descriptor->height);
        return NULL;
    }
    if (((descriptor->dimension == BTRC_GPU_TEXTURE_2D || descriptor->dimension == BTRC_GPU_TEXTURE_1D || descriptor->dimension == BTRC_GPU_TEXTURE_2D_MS) && descriptor->depthOrLayers != 1u)
        || (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE && descriptor->depthOrLayers != 6u)
        || (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE_ARRAY && ((descriptor->depthOrLayers % 6u) != 0u || (device->info.maxTextureArrayLayers != 0u && descriptor->depthOrLayers > device->info.maxTextureArrayLayers)))
        || ((descriptor->dimension == BTRC_GPU_TEXTURE_2D_ARRAY || descriptor->dimension == BTRC_GPU_TEXTURE_1D_ARRAY) && device->info.maxTextureArrayLayers != 0u && descriptor->depthOrLayers > device->info.maxTextureArrayLayers)
        || (descriptor->dimension == BTRC_GPU_TEXTURE_3D && limit != 0u && descriptor->depthOrLayers > limit)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' has %u layers or slices, which its dimension does not allow on this device", label, (unsigned)descriptor->depthOrLayers);
        return NULL;
    }
    if (descriptor->mipLevels == 0u || descriptor->mipLevels > front_full_mip_count(descriptor)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' asks for %u mip levels; its size allows 1 to %u", label, (unsigned)descriptor->mipLevels, (unsigned)front_full_mip_count(descriptor));
        return NULL;
    }
    if (descriptor->usage == 0u || (descriptor->usage & ~FRONT_TEXTURE_USAGE_MASK) != 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' has usage 0x%x; at least one existing usage is required", label, (unsigned)descriptor->usage);
        return NULL;
    }
    if (!front_sample_count_valid(descriptor->sampleCount) || (device->info.maxSampleCount != 0u && descriptor->sampleCount > device->info.maxSampleCount)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU texture '%.60s' asks for %u samples; the device allows 1, 2, 4 or 8 up to %u", label, (unsigned)descriptor->sampleCount, (unsigned)device->info.maxSampleCount);
        return NULL;
    }
    if (descriptor->dimension == BTRC_GPU_TEXTURE_2D_MS && descriptor->sampleCount <= 1u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "multisampled GPU texture '%.60s' needs sampleCount > 1 (2, 4 or 8)", label);
        return NULL;
    }
    if (descriptor->sampleCount > 1u && ((descriptor->dimension != BTRC_GPU_TEXTURE_2D && descriptor->dimension != BTRC_GPU_TEXTURE_2D_MS) || descriptor->mipLevels != 1u || (descriptor->usage & BTRC_GPU_TEXTURE_RENDER_TARGET) == 0u || (descriptor->usage & BTRC_GPU_TEXTURE_STORAGE) != 0u)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "multisampled GPU texture '%.60s' must be a 2D render target with one mip level and no storage usage", label);
        return NULL;
    }
    if (front_format_is_depth(descriptor->format) && ((descriptor->usage & BTRC_GPU_TEXTURE_STORAGE) != 0u || descriptor->dimension == BTRC_GPU_TEXTURE_3D)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "depth GPU texture '%.60s' cannot be a storage texture or a 3D texture", label);
        return NULL;
    }
    if ((descriptor->usage & BTRC_GPU_TEXTURE_ATOMIC) != 0u) {
        if ((descriptor->usage & BTRC_GPU_TEXTURE_STORAGE) == 0u || descriptor->dimension != BTRC_GPU_TEXTURE_2D || !front_texture_atomic_format(descriptor->format)) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "atomic GPU texture '%.60s' needs 2D R32_UINT or R32_SINT storage", label);
            return NULL;
        }
        if ((device->info.features & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) == 0u) {
            front_fail(error, BTRC_GPU_UNSUPPORTED, "GPU texture '%.60s' requires TEXTURE_ATOMIC", label);
            return NULL;
        }
    }
    backend = device->driver->texture_create(device->backend, descriptor, error);
    if (backend == NULL) { return NULL; }
    texture = (FrontTexture*)calloc(1u, sizeof *texture);
    if (texture == NULL) {
        device->driver->texture_destroy(backend);
        front_out_of_memory(error);
        return NULL;
    }
    texture->device = device;
    texture->backend = backend;
    texture->descriptor = *descriptor;
    texture->descriptor.label = NULL;
    return (BtrcGpuTexture*)(void*)texture;
}

void btrc_gpu_texture_destroy(BtrcGpuTexture* handle) {
    FrontTexture* texture = front_texture(handle);
    /* A surface frame belongs to its surface. */
    if (texture == NULL || texture->borrowed) { return; }
    front_upload_forget(texture->device, NULL, handle);
    texture->device->driver->texture_destroy(texture->backend);
    free(texture);
}

void btrc_gpu_texture_describe(BtrcGpuTexture* handle, BtrcGpuTextureDescriptor* descriptor) {
    if (descriptor == NULL) { return; }
    if (handle == NULL) {
        memset(descriptor, 0, sizeof *descriptor);
        return;
    }
    *descriptor = front_texture(handle)->descriptor;
}

/* The texture format of a DRM fourcc a DMA-BUF import accepts; UNDEFINED
 * for any other. DRM codes name channels from the most significant bit of a
 * little-endian word, so XRGB8888 lies in memory as B, G, R, X. */
static uint32_t front_dmabuf_format(uint32_t fourcc) {
    switch (fourcc) {
    case 0x34325258u: /* XRGB8888 */
    case 0x34325241u: /* ARGB8888 */
        return BTRC_GPU_FORMAT_BGRA8_UNORM;
    case 0x34324258u: /* XBGR8888 */
    case 0x34324241u: /* ABGR8888 */
        return BTRC_GPU_FORMAT_RGBA8_UNORM;
    default:
        return BTRC_GPU_FORMAT_UNDEFINED;
    }
}

BtrcGpuTexture* btrc_gpu_texture_import_dmabuf(BtrcGpuDevice* handle, const BtrcGpuDmaBufDescriptor* image, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuTextureDescriptor descriptor;
    FrontTexture* texture;
    BtrcGpuTexture* backend;
    const char* label;
    uint32_t limit;
    uint32_t plane;
    if (device == NULL || image == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "importing a DMA-BUF needs a device and a descriptor");
        return NULL;
    }
    label = front_text(image->label, "");
    if (device->driver->texture_import_dmabuf == NULL) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s GPU backend imports no DMA-BUF", front_text(device->driver->name, "unnamed"));
        return NULL;
    }
    memset(&descriptor, 0, sizeof descriptor);
    descriptor.dimension = BTRC_GPU_TEXTURE_2D;
    descriptor.format = front_dmabuf_format(image->fourcc);
    descriptor.width = image->width;
    descriptor.height = image->height;
    descriptor.depthOrLayers = 1u;
    descriptor.mipLevels = 1u;
    descriptor.sampleCount = 1u;
    descriptor.usage = image->usage;
    if (descriptor.format == BTRC_GPU_FORMAT_UNDEFINED) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "DMA-BUF '%.60s' has DRM format 0x%08x; XRGB8888, ARGB8888, XBGR8888 and ABGR8888 are imported", label, (unsigned)image->fourcc);
        return NULL;
    }
    limit = device->info.maxTextureDimension2D;
    if (image->width == 0u || image->height == 0u || (limit != 0u && (image->width > limit || image->height > limit))) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "DMA-BUF '%.60s' is %u x %u texels; each edge must be between 1 and %u", label, (unsigned)image->width, (unsigned)image->height, (unsigned)limit);
        return NULL;
    }
    if (image->usage == 0u || (image->usage & ~(uint32_t)(BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_COPY_SOURCE)) != 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "DMA-BUF '%.60s' has usage 0x%x; an imported image is sampled or copied from", label, (unsigned)image->usage);
        return NULL;
    }
    if (image->planeCount == 0u || image->planeCount > 4u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "DMA-BUF '%.60s' has %u planes; 1 to 4 are allowed", label, (unsigned)image->planeCount);
        return NULL;
    }
    for (plane = 0u; plane < image->planeCount; plane++) {
        if (image->planes[plane].fd < 0 || image->planes[plane].stride == 0u) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "plane %u of DMA-BUF '%.60s' needs a descriptor and a row stride", (unsigned)plane, label);
            return NULL;
        }
    }
    backend = device->driver->texture_import_dmabuf(device->backend, &descriptor, image, error);
    if (backend == NULL) { return NULL; }
    texture = (FrontTexture*)calloc(1u, sizeof *texture);
    if (texture == NULL) {
        device->driver->texture_destroy(backend);
        front_out_of_memory(error);
        return NULL;
    }
    texture->device = device;
    texture->backend = backend;
    texture->descriptor = descriptor;
    return (BtrcGpuTexture*)(void*)texture;
}

BtrcGpuTexture* btrc_gpu_texture_create_shared(BtrcGpuDevice* handle, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuSharedTexture* shared, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontTexture* texture;
    BtrcGpuTexture* backend;
    const char* label;
    uint32_t limit;
    if (shared != NULL) {
        memset(shared, 0, sizeof *shared);
        shared->dmabufFd = -1;
    }
    if (device == NULL || descriptor == NULL || shared == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a shared GPU texture needs a device, a descriptor and a shared handle");
        return NULL;
    }
    label = front_text(descriptor->label, "");
    if ((device->info.features & BTRC_GPU_FEATURE_SHARED_TEXTURE) == 0u || device->driver->texture_create_shared == NULL) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s GPU backend creates no shared textures", front_text(device->driver->name, "unnamed"));
        return NULL;
    }
    if (descriptor->dimension != BTRC_GPU_TEXTURE_2D || descriptor->depthOrLayers != 1u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shared GPU texture '%.60s' must be a 2D texture with one layer", label);
        return NULL;
    }
    if (descriptor->mipLevels != 1u || descriptor->sampleCount != 1u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shared GPU texture '%.60s' must have one mip level and one sample", label);
        return NULL;
    }
    if (!front_format_valid(descriptor->format) || front_format_is_depth(descriptor->format)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shared GPU texture '%.60s' needs a color texture format", label);
        return NULL;
    }
    limit = device->info.maxTextureDimension2D;
    if (descriptor->width == 0u || descriptor->height == 0u || (limit != 0u && (descriptor->width > limit || descriptor->height > limit))) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shared GPU texture '%.60s' is %u x %u texels; each edge must be between 1 and %u", label, (unsigned)descriptor->width, (unsigned)descriptor->height, (unsigned)limit);
        return NULL;
    }
    if (descriptor->usage == 0u || (descriptor->usage & ~FRONT_TEXTURE_USAGE_MASK) != 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shared GPU texture '%.60s' has usage 0x%x; at least one existing usage is required", label, (unsigned)descriptor->usage);
        return NULL;
    }
    if ((descriptor->usage & BTRC_GPU_TEXTURE_ATOMIC) != 0u) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "shared GPU texture '%.60s' cannot be used for atomic operations", label);
        return NULL;
    }
    backend = device->driver->texture_create_shared(device->backend, descriptor, shared, error);
    if (backend == NULL) {
        memset(shared, 0, sizeof *shared);
        shared->dmabufFd = -1;
        return NULL;
    }
    texture = (FrontTexture*)calloc(1u, sizeof *texture);
    if (texture == NULL) {
        device->driver->texture_destroy(backend);
        memset(shared, 0, sizeof *shared);
        shared->dmabufFd = -1;
        front_out_of_memory(error);
        return NULL;
    }
    texture->device = device;
    texture->backend = backend;
    texture->descriptor = *descriptor;
    texture->descriptor.label = NULL;
    texture->shared = true;
    return (BtrcGpuTexture*)(void*)texture;
}

BtrcGpuTexture* btrc_gpu_backend_texture(BtrcGpuTexture* handle, uint32_t backend) {
    FrontTexture* texture = front_texture(handle);
    return texture != NULL && !texture->retired && texture->device->driver->backend == backend ? texture->backend : NULL;
}

BtrcGpuSampler* btrc_gpu_sampler_create(BtrcGpuDevice* handle, const BtrcGpuSamplerDescriptor* descriptor, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontSampler* sampler;
    BtrcGpuSampler* backend;
    if (device == NULL || descriptor == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a GPU sampler needs a device and a descriptor");
        return NULL;
    }
    if (!front_in_range(descriptor->minFilter, BTRC_GPU_FILTER_NEAREST, BTRC_GPU_FILTER_LINEAR) || !front_in_range(descriptor->magFilter, BTRC_GPU_FILTER_NEAREST, BTRC_GPU_FILTER_LINEAR) || !front_in_range(descriptor->mipFilter, BTRC_GPU_FILTER_NEAREST, BTRC_GPU_FILTER_LINEAR)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU sampler names a filter that does not exist");
        return NULL;
    }
    if (!front_in_range(descriptor->addressU, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, BTRC_GPU_ADDRESS_MIRROR_REPEAT) || !front_in_range(descriptor->addressV, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, BTRC_GPU_ADDRESS_MIRROR_REPEAT) || !front_in_range(descriptor->addressW, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, BTRC_GPU_ADDRESS_MIRROR_REPEAT)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU sampler names an address mode that does not exist");
        return NULL;
    }
    if (!front_in_range(descriptor->maxAnisotropy, 1u, 16u)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "GPU sampler asks for anisotropy %u; 1 to 16 is allowed", (unsigned)descriptor->maxAnisotropy);
        return NULL;
    }
    backend = device->driver->sampler_create(device->backend, descriptor, error);
    if (backend == NULL) { return NULL; }
    sampler = (FrontSampler*)calloc(1u, sizeof *sampler);
    if (sampler == NULL) {
        device->driver->sampler_destroy(backend);
        front_out_of_memory(error);
        return NULL;
    }
    sampler->device = device;
    sampler->backend = backend;
    return (BtrcGpuSampler*)(void*)sampler;
}

void btrc_gpu_sampler_destroy(BtrcGpuSampler* handle) {
    FrontSampler* sampler = front_sampler(handle);
    if (sampler == NULL) { return; }
    sampler->device->driver->sampler_destroy(sampler->backend);
    free(sampler);
}

BtrcGpuSampler* btrc_gpu_backend_sampler(BtrcGpuSampler* handle, uint32_t backend) {
    FrontSampler* sampler = front_sampler(handle);
    return sampler != NULL && sampler->device->driver->backend == backend ? sampler->backend : NULL;
}

/* ------------------------------------------------------------------ */
/* Occlusion query pools                                               */
/* ------------------------------------------------------------------ */

BtrcGpuOcclusionPool* btrc_gpu_occlusion_pool_create(BtrcGpuDevice* deviceHandle, uint32_t count, BtrcGpuError* error) {
    FrontDevice* device = front_device(deviceHandle);
    BtrcGpuOcclusionPool* backend;
    FrontOcclusionPool* pool;
    if (device == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating an occlusion query pool needs a GPU device");
        return NULL;
    }
    if (count == 0u || count > FRONT_MAX_OCCLUSION_QUERIES) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an occlusion query pool needs 1 to %u slots, not %u", (unsigned)FRONT_MAX_OCCLUSION_QUERIES, (unsigned)count);
        return NULL;
    }
    if ((device->info.features & BTRC_GPU_FEATURE_RENDER) == 0u
        || device->driver->occlusion_pool_create == NULL
        || device->driver->occlusion_pool_destroy == NULL
        || device->driver->occlusion_pool_read == NULL) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' does not support occlusion query pools", front_backend_name(device->driver->backend), device->info.name);
        return NULL;
    }
    backend = device->driver->occlusion_pool_create(device->backend, count, error);
    if (backend == NULL) { return NULL; }
    pool = (FrontOcclusionPool*)calloc(1u, sizeof *pool);
    if (pool == NULL) {
        device->driver->occlusion_pool_destroy(backend);
        front_out_of_memory(error);
        return NULL;
    }
    pool->device = device;
    pool->backend = backend;
    pool->count = count;
    return (BtrcGpuOcclusionPool*)(void*)pool;
}

void btrc_gpu_occlusion_pool_destroy(BtrcGpuOcclusionPool* handle) {
    FrontOcclusionPool* pool = front_occlusion_pool(handle);
    if (pool == NULL) { return; }
    pool->device->driver->occlusion_pool_destroy(pool->backend);
    free(pool);
}

bool btrc_gpu_occlusion_pool_reset(BtrcGpuDevice* deviceHandle, BtrcGpuOcclusionPool* poolHandle, uint32_t first, uint32_t count, BtrcGpuError* error) {
    FrontDevice* device = front_device(deviceHandle);
    FrontOcclusionPool* pool = front_occlusion_pool(poolHandle);
    if (device == NULL || pool == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "resetting an occlusion query pool needs a GPU device and a pool");
    }
    if (pool->device != device) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the occlusion query pool belongs to another GPU device");
    }
    if (first > pool->count || count > pool->count - first) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "occlusion query range [%u, %u) lies outside the pool's %u slots", (unsigned)first, (unsigned)(first + count), (unsigned)pool->count);
    }
    if (count == 0u) { return true; }
    if (device->driver->occlusion_pool_reset == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend does not support resetting occlusion query pools", front_backend_name(device->driver->backend));
    }
    return device->driver->occlusion_pool_reset(device->backend, pool->backend, first, count, error);
}

bool btrc_gpu_occlusion_pool_read(BtrcGpuDevice* deviceHandle, BtrcGpuOcclusionPool* poolHandle, uint32_t first, uint32_t count, uint64_t* outSamples, BtrcGpuError* error) {
    FrontDevice* device = front_device(deviceHandle);
    FrontOcclusionPool* pool = front_occlusion_pool(poolHandle);
    if (device == NULL || pool == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "reading an occlusion query pool needs a GPU device and a pool");
    }
    if (pool->device != device) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the occlusion query pool belongs to another GPU device");
    }
    if (first > pool->count || count > pool->count - first) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "occlusion query range [%u, %u) lies outside the pool's %u slots", (unsigned)first, (unsigned)(first + count), (unsigned)pool->count);
    }
    if (count == 0u) { return true; }
    if (outSamples == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "reading %u occlusion queries needs an output sample array", (unsigned)count);
    }
    if (device->driver->occlusion_pool_read == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend does not support reading occlusion query pools", front_backend_name(device->driver->backend));
    }
    return device->driver->occlusion_pool_read(device->backend, pool->backend, first, count, outSamples, error);
}

/* ------------------------------------------------------------------ */
/* Render pipelines                                                    */
/* ------------------------------------------------------------------ */

static bool front_check_stencil_face(const BtrcGpuStencilFace* face) {
    return front_in_range(face->compare, BTRC_GPU_COMPARE_NEVER, BTRC_GPU_COMPARE_ALWAYS) && front_in_range(face->fail, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_DECREMENT_WRAP) && front_in_range(face->depthFail, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_DECREMENT_WRAP) && front_in_range(face->pass, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_DECREMENT_WRAP);
}

static bool front_check_blend_state(const BtrcGpuBlendState* state) {
    if ((state->colorWriteMask & ~(uint32_t)BTRC_GPU_COLOR_WRITE_ALL) != 0u) { return false; }
    if (!state->blendEnable) { return true; }
    return front_in_range(state->srcColor, BTRC_GPU_BLEND_FACTOR_ZERO, BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE)
        && front_in_range(state->dstColor, BTRC_GPU_BLEND_FACTOR_ZERO, BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE)
        && front_in_range(state->colorOp, BTRC_GPU_BLEND_OP_ADD, BTRC_GPU_BLEND_OP_MAX)
        && front_in_range(state->srcAlpha, BTRC_GPU_BLEND_FACTOR_ZERO, BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE)
        && front_in_range(state->dstAlpha, BTRC_GPU_BLEND_FACTOR_ZERO, BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE)
        && front_in_range(state->alphaOp, BTRC_GPU_BLEND_OP_ADD, BTRC_GPU_BLEND_OP_MAX);
}

static const BtrcGpuShaderDescriptor* front_extra_stage(const BtrcGpuRenderStages* stages) {
    return stages->geometry != NULL ? stages->geometry : stages->object;
}

static void front_free_variant(FrontRenderVariant* variant) {
    for (uint32_t stage = 0u; stage < 3u; stage++) { free(variant->stages[stage]); }
    free(variant);
}

/* Each pipeline owns one immutable stage tuple. Cache variants by every
 * stage's specialization values, including the geometry or object shader. */
static BtrcGpuPipeline* front_render_variant(FrontPipeline* pipeline, const BtrcGpuRenderStageArguments* arguments, BtrcGpuError* error) {
    FrontRenderVariant* variant;
    BtrcGpuRenderPipelineDescriptor descriptor = pipeline->descriptor;
    BtrcGpuRenderStages stages = pipeline->stages;
    const BtrcGpuShaderDescriptor** shaders[] = {
        stages.mesh != NULL ? &stages.mesh : &descriptor.vertex, &descriptor.pixel,
        stages.geometry != NULL ? &stages.geometry : &stages.object
    };
    const uint64_t* values[] = {
        arguments == NULL ? NULL : arguments->base.specializationValues[0],
        arguments == NULL ? NULL : arguments->base.specializationValues[1],
        arguments == NULL || *shaders[2] == NULL ? NULL : arguments->specializationValues
    };
    for (variant = pipeline->variants; variant != NULL; variant = variant->next) {
        if (front_same_specialization(variant->stages[0], values[0])
            && front_same_specialization(variant->stages[1], values[1])
            && front_same_specialization(variant->stages[2], values[2])) { return variant->backend; }
    }
    variant = calloc(1u, sizeof *variant);
    if (variant == NULL) { front_out_of_memory(error); return NULL; }
    for (uint32_t i = 0u; i < 3u; i++) {
        if (*shaders[i] == NULL || (*shaders[i])->specializationCount == 0u) { continue; }
        variant->stages[i] = front_specialize(*shaders[i], values[i], error);
        if (variant->stages[i] == NULL) { front_free_variant(variant); return NULL; }
        *shaders[i] = &variant->stages[i]->descriptor;
    }
    variant->backend = pipeline->stageDriver != NULL
        ? pipeline->stageDriver->create(pipeline->device->backend, &descriptor, &stages, error)
        : pipeline->device->driver->render_pipeline_create(pipeline->device->backend, &descriptor, error);
    if (variant->backend == NULL) { front_free_variant(variant); return NULL; }
    variant->next = pipeline->variants;
    pipeline->variants = variant;
    return variant->backend;
}

static BtrcGpuPipeline* front_create_render(BtrcGpuDevice* handle, const BtrcGpuRenderPipelineDescriptor* descriptor, const BtrcGpuRenderStages* stages, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontPipeline* pipeline;
    size_t labelSize;
    const char* vertexName;
    const char* pixelName;
    if (device == NULL || descriptor == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a GPU render pipeline needs a device and a descriptor");
        return NULL;
    }
    if ((device->info.features & BTRC_GPU_FEATURE_RENDER) == 0u) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' has no vertex and pixel stages", front_backend_name(device->driver->backend), device->info.name);
        return NULL;
    }
    const BtrcGpuRenderStageDriver* stageDriver = NULL;
    const BtrcGpuShaderDescriptor* input = descriptor->vertex;
    const BtrcGpuShaderDescriptor* extra = NULL;
    bool mesh = stages != NULL && stages->mesh != NULL;
    if (stages != NULL) {
        if ((mesh && (input != NULL || stages->geometry != NULL || stages->geometryInputHash != 0u))
            || (!mesh && (input == NULL || stages->geometry == NULL || stages->object != NULL))) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a staged pipeline requires vertex + geometry or mesh with an optional object stage");
            return NULL;
        }
        uint32_t feature = mesh ? BTRC_GPU_FEATURE_MESH : BTRC_GPU_FEATURE_GEOMETRY;
        if ((device->info.features & feature) == 0u) {
            front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' does not offer %s shaders", front_backend_name(device->driver->backend), device->info.name, front_feature_name(feature));
            return NULL;
        }
        stageDriver = (const BtrcGpuRenderStageDriver*)(const void*)device->driver;
        if (stageDriver->version != BTRC_GPU_RENDER_STAGES_API || stageDriver->size < offsetof(BtrcGpuRenderStageDriver, draw_mesh_indirect)
            || stageDriver->create == NULL || (mesh && stageDriver->draw_mesh == NULL)) {
            front_fail(error, BTRC_GPU_UNSUPPORTED, "the GPU driver lacks a compatible render stages extension");
            return NULL;
        }
        if (mesh) { input = stages->mesh; }
        extra = front_extra_stage(stages);
        if (extra != NULL && !front_check_shader(device, extra, mesh ? BTRC_GPU_STAGE_OBJECT : BTRC_GPU_STAGE_GEOMETRY, error)) { return NULL; }
    }
    if (!front_check_shader(device, input, mesh ? BTRC_GPU_STAGE_MESH : BTRC_GPU_STAGE_VERTEX, error)) { return NULL; }
    if (!mesh && stages != NULL && input->interfaceHash != stages->geometryInputHash) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "geometry shader '%.80s' does not consume vertex shader '%.80s' output", front_shader_name(extra), front_shader_name(input));
        return NULL;
    }
    const BtrcGpuShaderDescriptor* output = !mesh && extra != NULL ? extra : input;
    if (descriptor->pixel != NULL) {
        if (!front_check_shader(device, descriptor->pixel, BTRC_GPU_STAGE_PIXEL, error)) { return NULL; }
    } else if (descriptor->colorTargetCount != 0u || descriptor->depthStencilFormat == BTRC_GPU_FORMAT_UNDEFINED) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pipeline without a pixel shader must be depth-only (colorTargetCount == 0 and a depth format)");
        return NULL;
    }
    vertexName = front_shader_name(input);
    pixelName = front_shader_name(descriptor->pixel);
    if (descriptor->colorTargetCount > BTRC_GPU_MAX_COLOR_TARGETS || (descriptor->colorTargetCount == 0u && descriptor->depthStencilFormat == BTRC_GPU_FORMAT_UNDEFINED)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s' needs at least one color target or a depth attachment (at most %u color targets)", vertexName, pixelName, (unsigned)BTRC_GPU_MAX_COLOR_TARGETS);
        return NULL;
    }
    if (descriptor->pixel != NULL) {
        if (output->interfaceHash != descriptor->pixel->interfaceHash) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pixel shader '%.80s' does not take the interface struct %s shader '%.80s' returns", pixelName, front_stage_name(output->stage), front_shader_name(output));
            return NULL;
        }
        if (descriptor->colorTargetCount != descriptor->pixel->colorTargetCount) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pixel shader '%.80s' writes %u color targets; the pipeline state declares %u", pixelName, (unsigned)descriptor->pixel->colorTargetCount, (unsigned)descriptor->colorTargetCount);
            return NULL;
        }
    }
    for (uint32_t index = 0u; index < descriptor->colorTargetCount; index++) {
        if (!front_format_valid(descriptor->colorFormats[index]) || front_format_is_depth(descriptor->colorFormats[index])) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': color target %u has format %u, which is not a color format", vertexName, pixelName, (unsigned)index, (unsigned)descriptor->colorFormats[index]);
            return NULL;
        }
        if (descriptor->blendStates != NULL) {
            if (!front_check_blend_state(&descriptor->blendStates[index])) {
                front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': color target %u has an invalid general blend state or color write mask", vertexName, pixelName, (unsigned)index);
                return NULL;
            }
        } else if (!front_in_range(descriptor->blend[index], BTRC_GPU_BLEND_NONE, BTRC_GPU_BLEND_ADDITIVE)) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': color target %u has format %u and blend %u, which are not a color format and a blend", vertexName, pixelName, (unsigned)index, (unsigned)descriptor->colorFormats[index], (unsigned)descriptor->blend[index]);
            return NULL;
        }
    }
    if (descriptor->depthStencilFormat != BTRC_GPU_FORMAT_UNDEFINED && (!front_format_is_depth(descriptor->depthStencilFormat) || !front_in_range(descriptor->depthCompare, BTRC_GPU_COMPARE_NEVER, BTRC_GPU_COMPARE_ALWAYS))) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': depth format %u with compare %u is not a depth state", vertexName, pixelName, (unsigned)descriptor->depthStencilFormat, (unsigned)descriptor->depthCompare);
        return NULL;
    }
    if (descriptor->stencilEnabled && (descriptor->depthStencilFormat != BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8 || !front_check_stencil_face(&descriptor->stencilFront) || !front_check_stencil_face(&descriptor->stencilBack))) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': stencil needs a DEPTH32_FLOAT_STENCIL8 target and valid face operations", vertexName, pixelName);
        return NULL;
    }
    if (!front_in_range(descriptor->topology, BTRC_GPU_TOPOLOGY_TRIANGLE_LIST, BTRC_GPU_TOPOLOGY_POINT_LIST) || !front_in_range(descriptor->cullMode, BTRC_GPU_CULL_NONE, BTRC_GPU_CULL_BACK) || !front_in_range(descriptor->frontFace, BTRC_GPU_FRONT_COUNTER_CLOCKWISE, BTRC_GPU_FRONT_CLOCKWISE)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s': topology %u, cull mode %u or front face %u does not exist", vertexName, pixelName, (unsigned)descriptor->topology, (unsigned)descriptor->cullMode, (unsigned)descriptor->frontFace);
        return NULL;
    }
    if (!front_sample_count_valid(descriptor->sampleCount) || (device->info.maxSampleCount != 0u && descriptor->sampleCount > device->info.maxSampleCount)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "pipeline of '%.80s' and '%.80s' asks for %u samples; the device allows 1, 2, 4 or 8 up to %u", vertexName, pixelName, (unsigned)descriptor->sampleCount, (unsigned)device->info.maxSampleCount);
        return NULL;
    }
    labelSize = descriptor->label == NULL ? 0u : strlen(descriptor->label) + 1u;
    if (labelSize > SIZE_MAX - sizeof *pipeline) { front_out_of_memory(error); return NULL; }
    pipeline = calloc(1u, sizeof *pipeline + labelSize);
    if (pipeline == NULL) { front_out_of_memory(error); return NULL; }
    pipeline->device = device;
    pipeline->descriptor = *descriptor;
    if (stages != NULL) { pipeline->stages = *stages; }
    pipeline->stageDriver = stageDriver;
    if (descriptor->blendStates != NULL && descriptor->colorTargetCount > 0u) {
        memcpy(pipeline->blendStates, descriptor->blendStates, descriptor->colorTargetCount * sizeof pipeline->blendStates[0]);
        pipeline->hasBlendStates = true;
        pipeline->descriptor.blendStates = pipeline->blendStates;
    } else {
        pipeline->hasBlendStates = false;
        pipeline->descriptor.blendStates = NULL;
    }
    if (labelSize != 0u) {
        memcpy(pipeline->label, descriptor->label, labelSize);
        pipeline->descriptor.label = pipeline->label;
    }
    /* The first draw supplies a specialized pipeline's actual constants. */
    if (input->specializationCount == 0u && (extra == NULL || extra->specializationCount == 0u)
        && (descriptor->pixel == NULL || descriptor->pixel->specializationCount == 0u)
        && front_render_variant(pipeline, NULL, error) == NULL) {
        free(pipeline);
        return NULL;
    }
    return (BtrcGpuPipeline*)(void*)pipeline;
}

BtrcGpuPipeline* btrc_gpu_render_pipeline_create(BtrcGpuDevice* handle, const BtrcGpuRenderPipelineDescriptor* descriptor, BtrcGpuError* error) {
    return front_create_render(handle, descriptor, NULL, error);
}

BtrcGpuPipeline* btrc_gpu_render_pipeline_create_stages(BtrcGpuDevice* handle, const BtrcGpuRenderPipelineDescriptor* descriptor, const BtrcGpuRenderStages* stages, BtrcGpuError* error) {
    if (stages == NULL || stages->version != BTRC_GPU_RENDER_STAGES_API || stages->size < sizeof *stages) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "missing or incompatible GPU render stages record");
        return NULL;
    }
    return front_create_render(handle, descriptor, stages, error);
}

void btrc_gpu_pipeline_destroy(BtrcGpuPipeline* handle) {
    FrontPipeline* pipeline = front_pipeline(handle);
    if (pipeline == NULL) { return; }
    while (pipeline->variants != NULL) {
        FrontRenderVariant* variant = pipeline->variants;
        pipeline->variants = variant->next;
        pipeline->device->driver->pipeline_destroy(variant->backend);
        front_free_variant(variant);
    }
    free(pipeline);
}

/* ------------------------------------------------------------------ */
/* Batches                                                             */
/* ------------------------------------------------------------------ */

BtrcGpuBatch* btrc_gpu_batch_begin(BtrcGpuDevice* handle, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontBatch* batch;
    BtrcGpuBatch* backend;
    if (device == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "beginning a GPU batch needs a device");
        return NULL;
    }
    backend = device->driver->batch_begin(device->backend, error);
    if (backend == NULL) { return NULL; }
    batch = (FrontBatch*)front_pool_take(&front_batch_pool, sizeof *batch);
    if (batch == NULL) {
        device->driver->batch_discard(backend);
        front_out_of_memory(error);
        return NULL;
    }
    batch->device = device;
    batch->backend = backend;
    return (BtrcGpuBatch*)(void*)batch;
}

void btrc_gpu_batch_discard(BtrcGpuBatch* handle) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    front_batch_clear_writes(batch);
    if (batch->inPass) { batch->device->driver->batch_render_end(batch->backend); }
    batch->device->driver->batch_discard(batch->backend);
    front_pool_give(&front_batch_pool, batch);
}

/* Submits a batch without flushing the upload ring first. */
static BtrcGpuFence* front_batch_submit(BtrcGpuBatch* handle, BtrcGpuError* error);

/* Consumes the batch whether or not it succeeds. Copies waiting in the
 * device's upload ring are submitted first, so the batch sees them. */
BtrcGpuFence* btrc_gpu_batch_submit(BtrcGpuBatch* handle, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "submitting a GPU batch needs the batch");
        return NULL;
    }
    if (!btrc_gpu_upload_flush((BtrcGpuDevice*)(void*)batch->device, error)) {
        btrc_gpu_batch_discard(handle);
        return NULL;
    }
    return front_batch_submit(handle, error);
}

static BtrcGpuFence* front_batch_submit(BtrcGpuBatch* handle, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontFence* fence;
    BtrcGpuFence* backend;
    const BtrcGpuDriver* driver;
    if (batch->inPass || batch->hasDeferred) {
        if (batch->hasDeferred) {
            if (error != NULL) { *error = batch->deferred; }
        } else {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU batch was submitted with its render pass still open");
        }
        btrc_gpu_batch_discard(handle);
        return NULL;
    }
    driver = batch->device->driver;
    fence = (FrontFence*)front_pool_take(&front_fence_pool, sizeof *fence);
    if (fence == NULL) {
        btrc_gpu_batch_discard(handle);
        front_out_of_memory(error);
        return NULL;
    }
    backend = driver->batch_submit(batch->backend, error);
    if (backend == NULL) {
        front_batch_clear_writes(batch);
        front_pool_give(&front_batch_pool, batch);
        front_pool_give(&front_fence_pool, fence);
        return NULL;
    }
    fence->driver = driver;
    fence->backend = backend;
    atomic_init(&fence->refs, 1u);
    for (uint32_t index = 0u; index < batch->writtenCount; index++) {
        front_buffer_set_write_fence(batch->written[index], fence);
        front_buffer_unref(batch->written[index]);
    }
    if (batch->written != NULL && batch->written != batch->writtenInline) { free(batch->written); }
    batch->written = NULL;
    batch->writtenCount = 0u;
    batch->writtenCapacity = 0u;
    front_pool_give(&front_batch_pool, batch);
    return (BtrcGpuFence*)(void*)fence;
}

BtrcGpuBatch* btrc_gpu_backend_batch(BtrcGpuBatch* handle, uint32_t backend) {
    FrontBatch* batch = front_batch(handle);
    return batch != NULL && batch->device->driver->backend == backend ? batch->backend : NULL;
}

/* A batch that may take a compute or copy command now. */
static bool front_check_outside_pass(const FrontBatch* batch, const char* command, BtrcGpuError* error) {
    if (batch == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "%s needs a GPU batch", command); }
    if (batch->inPass) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "%s was recorded inside a render pass; end the pass first", command); }
    return true;
}

/* ---- Argument packs ------------------------------------------------ */

typedef struct FrontCall {
    FrontBatch* batch;
    const BtrcGpuArguments* arguments;
    uint32_t stageCount;
    uint32_t stages[3]; /* compute or vertex/mesh, pixel, geometry/object */
    uint64_t elementCount; /* the count of an ElementIndex dispatch, else 0 */
    BtrcGpuBoundResource resources[FRONT_MAX_RESOURCES];
    BtrcGpuRenderStageArguments forwarded;
    FrontBuffer* writtenBuffers[FRONT_MAX_RESOURCES];
    uint32_t writtenBufferCount;
} FrontCall;

static void front_batch_note_call_writes(FrontBatch* batch, const FrontCall* call) {
    for (uint32_t index = 0u; index < call->writtenBufferCount; index++) {
        front_batch_note_buffer_write(batch, call->writtenBuffers[index]);
    }
}

static void front_store_word(void* uniforms, uint32_t offset, uint32_t value) { memcpy((unsigned char*)uniforms + offset, &value, sizeof value); }

/* Checks one resource against its binding and fills the forwarded record
 * with the backend's objects. `object` and `writes` feed the alias check. */
static bool front_bind_resource(FrontCall* call, const BtrcGpuShaderDescriptor* shader, uint32_t stageIndex, const BtrcGpuBindingDescriptor* binding, const BtrcGpuBoundResource* resource, BtrcGpuBoundResource* forwarded, const void** object, BtrcGpuError* error) {
    const FrontDevice* device = call->batch->device;
    const char* name = front_shader_name(shader);
    const char* parameter = front_text(binding->name, "<unnamed>");
    bool writes = binding->access != BTRC_GPU_ACCESS_READ;
    *forwarded = *resource;
    forwarded->buffer = NULL;
    forwarded->texture = NULL;
    forwarded->sampler = NULL;
    if (binding->kind == BTRC_GPU_BINDING_BUFFER) {
        FrontBuffer* buffer = front_buffer(resource->buffer);
        uint64_t bound;
        uint64_t elements;
        if (buffer == NULL || resource->texture != NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' needs a buffer", name, parameter); }
        if (buffer->device != device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the buffer bound to '%.60s' belongs to another GPU device", name, parameter); }
        if ((buffer->usage & BTRC_GPU_BUFFER_STORAGE) == 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the buffer bound to '%.60s' was not created with storage usage", name, parameter); }
        if (writes && buffer->readOnly) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': '%.60s' is written, but the bound buffer is a read-only mapped file", name, parameter); }
        if (resource->offset > buffer->size || !front_range_fits(resource->offset, resource->size, buffer->size)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': bytes %llu to %llu bound to '%.60s' lie outside its buffer of %llu bytes", name, (unsigned long long)resource->offset, (unsigned long long)(resource->offset + resource->size), parameter, (unsigned long long)buffer->size);
        }
        bound = resource->size != 0u ? resource->size : buffer->size - resource->offset;
        if (bound == 0u || (bound % binding->elementSize) != 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': %llu bytes are bound to '%.60s', which is not a whole number of its %llu-byte elements", name, (unsigned long long)bound, parameter, (unsigned long long)binding->elementSize);
        }
        if (device->info.maxBufferBindingSize != 0u && bound > device->info.maxBufferBindingSize) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': %llu bytes are bound to '%.60s'; the device binds at most %llu", name, (unsigned long long)bound, parameter, (unsigned long long)device->info.maxBufferBindingSize);
        }
        elements = bound / binding->elementSize;
        if ((binding->flags & BTRC_GPU_BINDING_ELEMENT_INDEXED) != 0u && call->elementCount > elements) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the dispatch covers %llu elements, but the buffer bound to '%.60s' holds %llu", name, (unsigned long long)call->elementCount, parameter, (unsigned long long)elements);
        }
        if (binding->lengthOffset != BTRC_GPU_NO_LENGTH) {
            if (elements > UINT32_MAX) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the buffer bound to '%.60s' holds %llu elements, more than a shader can count", name, parameter, (unsigned long long)elements); }
            front_store_word(stageIndex == 2u ? call->forwarded.uniforms : call->arguments->uniforms[stageIndex], binding->lengthOffset, (uint32_t)elements);
        }
        forwarded->buffer = buffer->backend;
        forwarded->size = bound;
        *object = buffer;
        return true;
    }
    if (binding->kind == BTRC_GPU_BINDING_SAMPLER) {
        FrontSampler* sampler = front_sampler(resource->sampler);
        if (sampler == NULL || resource->buffer != NULL || resource->texture != NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' needs a sampler", name, parameter); }
        if (sampler->device != device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the sampler bound to '%.60s' belongs to another GPU device", name, parameter); }
        forwarded->sampler = sampler->backend;
        *object = NULL;
        return true;
    }
    {
        FrontTexture* texture = front_texture(resource->texture);
        uint32_t usage = binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE ? (uint32_t)BTRC_GPU_TEXTURE_STORAGE : (uint32_t)BTRC_GPU_TEXTURE_SAMPLED;
        if (texture == NULL || resource->buffer != NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' needs a texture", name, parameter); }
        if (texture->device != device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the texture bound to '%.60s' belongs to another GPU device", name, parameter); }
        if (texture->retired) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the surface frame bound to '%.60s' was already presented or discarded", name, parameter); }
        if ((texture->descriptor.usage & usage) == 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the texture bound to '%.60s' was not created with %s usage", name, parameter, usage == BTRC_GPU_TEXTURE_STORAGE ? "storage" : "sampled");
        }
        if ((binding->flags & BTRC_GPU_BINDING_ATOMIC) != 0u && (texture->descriptor.usage & BTRC_GPU_TEXTURE_ATOMIC) == 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': texture '%.60s' needs atomic usage", name, parameter);
        }
        if (binding->dimension == BTRC_GPU_TEXTURE_2D_MS) {
            bool validMs = texture->descriptor.sampleCount > 1u
                && (texture->descriptor.dimension == BTRC_GPU_TEXTURE_2D_MS || texture->descriptor.dimension == BTRC_GPU_TEXTURE_2D);
            if (!validMs || binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': '%.60s' takes a multisampled 2D texture; the bound texture has dimension %u and %u samples", name, parameter, (unsigned)texture->descriptor.dimension, (unsigned)texture->descriptor.sampleCount);
            }
        } else if (texture->descriptor.dimension != binding->dimension || texture->descriptor.sampleCount != 1u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': '%.60s' takes a single-sample texture of dimension %u; the bound texture has dimension %u and %u samples", name, parameter, (unsigned)binding->dimension, (unsigned)texture->descriptor.dimension, (unsigned)texture->descriptor.sampleCount);
        }
        if (front_format_sample_type(texture->descriptor.format) != binding->sampleType) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': '%.60s' reads sample type %u; the bound texture's format %u has sample type %u", name, parameter, (unsigned)binding->sampleType, (unsigned)texture->descriptor.format, (unsigned)front_format_sample_type(texture->descriptor.format));
        }
        if (binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE && binding->format != BTRC_GPU_FORMAT_UNDEFINED && binding->format != texture->descriptor.format) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': '%.60s' stores format %u; the bound texture has format %u", name, parameter, (unsigned)binding->format, (unsigned)texture->descriptor.format);
        }
        if (resource->sampler != NULL) {
            FrontSampler* sampler = front_sampler(resource->sampler);
            if (sampler->device != device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the sampler bound with '%.60s' belongs to another GPU device", name, parameter); }
            forwarded->sampler = sampler->backend;
        }
        forwarded->texture = texture->backend;
        *object = texture;
    }
    return true;
}

/* Section 5.3: exactly one resource of the right kind per binding slot of
 * each stage, no object both written and bound again within a stage (or
 * across stages for textures). Cross-stage storage buffers (e.g. a unified
 * arena bound READ_WRITE to both vertex and pixel stages) are allowed.
 * On success `call->forwarded` is the pack a backend receives. */
static bool front_bind_arguments(FrontCall* call, BtrcGpuError* error) {
    const BtrcGpuArguments* arguments = call->arguments;
    const void* objects[FRONT_MAX_RESOURCES];
    const char* parameters[FRONT_MAX_RESOURCES];
    bool writes[FRONT_MAX_RESOURCES];
    uint32_t kinds[FRONT_MAX_RESOURCES];
    uint32_t boundStages[FRONT_MAX_RESOURCES];
    uint64_t seen[3] = {0u};
    call->writtenBufferCount = 0u;
    uint32_t maxResources = call->stageCount * BTRC_GPU_MAX_BINDING_SLOTS;
    if (arguments->resourceCount > maxResources || (arguments->resourceCount != 0u && arguments->resources == NULL)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the call binds %u resources; at most %u exist", front_shader_name(arguments->shaders[0]), (unsigned)arguments->resourceCount, (unsigned)maxResources);
    }
    for (uint32_t stageIndex = 0u; stageIndex < call->stageCount; stageIndex++) {
        const BtrcGpuShaderDescriptor* shader = stageIndex == 2u ? call->forwarded.extra : arguments->shaders[stageIndex];
        if (shader == NULL) { continue; }
        if (shader->uniformSize != 0u && (stageIndex == 2u ? call->forwarded.uniforms : arguments->uniforms[stageIndex]) == NULL) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' has a uniform block, but the call carries none", front_shader_name(shader));
        }
    }
    for (uint32_t index = 0u; index < arguments->resourceCount; index++) {
        const BtrcGpuBoundResource* resource = &arguments->resources[index];
        const BtrcGpuShaderDescriptor* shader;
        const BtrcGpuBindingDescriptor* binding;
        uint32_t bindingIndex = 0u;
        uint32_t stageIndex = 0u;
        while (stageIndex < call->stageCount && call->stages[stageIndex] != resource->stage) { stageIndex++; }
        if (stageIndex == call->stageCount) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': a resource is bound to stage %u, which this call does not run", front_shader_name(arguments->shaders[0]), (unsigned)resource->stage);
        }
        shader = stageIndex == 2u ? call->forwarded.extra : arguments->shaders[stageIndex];
        if (shader == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a resource targets an absent shader"); }
        binding = resource->slot < BTRC_GPU_MAX_BINDING_SLOTS ? front_find_binding_for_resource(shader, resource, &bindingIndex) : NULL;
        if (binding == NULL || binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': a resource is bound to slot %u, where the shader declares no resource parameter", front_shader_name(shader), (unsigned)resource->slot);
        }
        if ((seen[stageIndex] & ((uint64_t)1u << bindingIndex)) != 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': parameter '%.60s' is bound twice", front_shader_name(shader), front_text(binding->name, "<unnamed>"));
        }
        seen[stageIndex] |= (uint64_t)1u << bindingIndex;
        if (!front_bind_resource(call, shader, stageIndex, binding, resource, &call->resources[index], &objects[index], error)) { return false; }
        parameters[index] = front_text(binding->name, "<unnamed>");
        writes[index] = binding->access != BTRC_GPU_ACCESS_READ;
        kinds[index] = binding->kind;
        boundStages[index] = resource->stage;
        if (writes[index] && binding->kind == BTRC_GPU_BINDING_BUFFER) {
            FrontBuffer* written = front_buffer(resource->buffer);
            bool alreadyNoted = false;
            for (uint32_t w = 0u; w < call->writtenBufferCount; w++) {
                if (call->writtenBuffers[w] == written) {
                    alreadyNoted = true;
                    break;
                }
            }
            if (!alreadyNoted) { call->writtenBuffers[call->writtenBufferCount++] = written; }
        }
        for (uint32_t earlier = 0u; earlier < index; earlier++) {
            if (objects[index] != NULL && objects[earlier] == objects[index] && (writes[index] || writes[earlier])) {
                bool sameStorageKind = (kinds[earlier] == BTRC_GPU_BINDING_BUFFER && kinds[index] == BTRC_GPU_BINDING_BUFFER)
                    || (kinds[earlier] == BTRC_GPU_BINDING_STORAGE_TEXTURE && kinds[index] == BTRC_GPU_BINDING_STORAGE_TEXTURE);
                bool crossStageStorage = sameStorageKind && boundStages[earlier] != boundStages[index];
                if (!crossStageStorage) {
                    return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': one object is bound to '%.60s' and to '%.60s', and one of them writes it", front_shader_name(shader), parameters[earlier], parameters[index]);
                }
            }
        }
    }
    for (uint32_t stageIndex = 0u; stageIndex < call->stageCount; stageIndex++) {
        const BtrcGpuShaderDescriptor* shader = stageIndex == 2u ? call->forwarded.extra : arguments->shaders[stageIndex];
        if (shader == NULL) { continue; }
        for (uint32_t index = 0u; index < shader->bindingCount; index++) {
            const BtrcGpuBindingDescriptor* binding = &shader->bindings[index];
            if (binding->kind != BTRC_GPU_BINDING_UNIFORM_BLOCK && (seen[stageIndex] & ((uint64_t)1u << index)) == 0u) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': nothing is bound to parameter '%.60s'", front_shader_name(shader), front_text(binding->name, "<unnamed>"));
            }
        }
    }
    call->forwarded.base = *arguments;
    call->forwarded.base.resources = call->resources;
    return true;
}

/* ---- Compute ------------------------------------------------------- */

static const char* front_shape_call(uint32_t shape) {
    switch (shape) {
    case BTRC_GPU_DISPATCH_ELEMENTS: return "an element count (dispatch)";
    case BTRC_GPU_DISPATCH_PIXELS: return "a width and a height (dispatch2D)";
    default: return "workgroup counts (dispatchGroups)";
    }
}

static uint64_t front_groups_for(uint64_t extent, uint32_t groupSize) { return (extent + groupSize - 1u) / groupSize; }

/* The shared path of the four dispatch forms. `extents` are what the caller
 * spelled; for an indirect dispatch they are unknown and the header is zero. */
static bool front_dispatch(BtrcGpuBatch* handle, const BtrcGpuArguments* arguments, uint32_t shape, const uint64_t extents[3], BtrcGpuBuffer* indirect, uint64_t indirectOffset, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    const BtrcGpuShaderDescriptor* shader;
    BtrcGpuPipeline* pipeline;
    FrontCall call;
    uint64_t groups[3];
    const char* name;
    if (!front_check_outside_pass(batch, "a compute dispatch", error)) { return false; }
    if (arguments == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a compute dispatch needs its arguments"); }
    shader = arguments->shaders[0];
    if (shader == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a compute shader descriptor is required"); }
    /* A cached pipeline means the descriptor was checked. Otherwise it is
     * checked now and the pipeline is created only once the whole call has
     * passed, so a rejected call never reaches the backend. */
    if (shader->abi != BTRC_GPU_DRIVER_ABI) { return front_check_shader(batch->device, shader, BTRC_GPU_STAGE_COMPUTE, error); }
    pipeline = NULL;
    if (shader->specializationCount == 0u && arguments->specializationCount[0] == 0u) {
        pipeline = front_cached_compute_pipeline(batch->device, shader, NULL);
    }
    if (pipeline == NULL) {
        if (!front_check_shader(batch->device, shader, BTRC_GPU_STAGE_COMPUTE, error) || !front_check_specialization(arguments, 0u, error)) { return false; }
        if (shader->specializationCount != 0u) { pipeline = front_cached_compute_pipeline(batch->device, shader, arguments->specializationValues[0]); }
    }
    name = front_shader_name(shader);
    if (shader->dispatchShape != shape) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' is dispatched with %s; this call gives %s", name, front_shape_call(shader->dispatchShape), indirect != NULL ? "indirect workgroup counts" : front_shape_call(shape));
    }
    if (indirect == NULL) {
        if (extents[0] == 0u || extents[1] == 0u || extents[2] == 0u) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' was dispatched over %llu x %llu x %llu; every extent must be at least 1", name, (unsigned long long)extents[0], (unsigned long long)extents[1], (unsigned long long)extents[2]);
        }
        if (extents[0] > UINT32_MAX || extents[1] > UINT32_MAX || extents[2] > UINT32_MAX) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' was dispatched over %llu elements; one dispatch covers at most %u", name, (unsigned long long)extents[0], (unsigned)UINT32_MAX);
        }
        if (shape == BTRC_GPU_DISPATCH_GROUPS) {
            memcpy(groups, extents, sizeof groups);
        } else {
            /* ElementIndex counts along x only; PixelCoordinate along x and y. */
            groups[0] = front_groups_for(extents[0], shader->workgroupSize[0]);
            groups[1] = shape == BTRC_GPU_DISPATCH_PIXELS ? front_groups_for(extents[1], shader->workgroupSize[1]) : 1u;
            groups[2] = 1u;
        }
        if (batch->device->info.maxWorkgroupsPerDimension != 0u && (groups[0] > batch->device->info.maxWorkgroupsPerDimension || groups[1] > batch->device->info.maxWorkgroupsPerDimension || groups[2] > batch->device->info.maxWorkgroupsPerDimension)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s' needs %llu x %llu x %llu workgroups; the device runs at most %u along one dimension", name, (unsigned long long)groups[0], (unsigned long long)groups[1], (unsigned long long)groups[2], (unsigned)batch->device->info.maxWorkgroupsPerDimension);
        }
    } else {
        FrontBuffer* buffer = front_buffer(indirect);
        if ((batch->device->info.features & BTRC_GPU_FEATURE_INDIRECT) == 0u) {
            return front_fail(error, BTRC_GPU_UNSUPPORTED, "shader '%.80s': the %s device '%.60s' has no indirect dispatch", name, front_backend_name(batch->device->driver->backend), batch->device->info.name);
        }
        if (buffer->device != batch->device || (buffer->usage & BTRC_GPU_BUFFER_INDIRECT) == 0u || (indirectOffset % 4u) != 0u || !front_range_fits(indirectOffset, 12u, buffer->size)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "shader '%.80s': the indirect buffer must belong to the device, have indirect usage and hold three aligned words at byte %llu", name, (unsigned long long)indirectOffset);
        }
        groups[0] = groups[1] = groups[2] = 0u;
    }
    call.batch = batch;
    call.arguments = arguments;
    call.stageCount = 1u;
    call.stages[0] = BTRC_GPU_STAGE_COMPUTE;
    call.stages[1] = 0u;
    call.elementCount = shape == BTRC_GPU_DISPATCH_ELEMENTS ? extents[0] : 0u;
    if (!front_bind_arguments(&call, error)) { return false; }
    if (pipeline == NULL) {
        pipeline = front_create_compute_pipeline(batch->device, shader, arguments->specializationValues[0], error);
        if (pipeline == NULL) { return false; }
    }
    if (shader->uniformSize >= BTRC_GPU_DISPATCH_HEADER_SIZE) {
        front_store_word(arguments->uniforms[0], 0u, (uint32_t)extents[0]);
        front_store_word(arguments->uniforms[0], 4u, (uint32_t)extents[1]);
        front_store_word(arguments->uniforms[0], 8u, (uint32_t)extents[2]);
        front_store_word(arguments->uniforms[0], 12u, 0u);
    }
    bool dispatched = indirect != NULL
        ? batch->device->driver->batch_dispatch_indirect(batch->backend, pipeline, &call.forwarded.base, front_buffer(indirect)->backend, indirectOffset, error)
        : batch->device->driver->batch_dispatch(batch->backend, pipeline, &call.forwarded.base, (uint32_t)groups[0], (uint32_t)groups[1], (uint32_t)groups[2], error);
    if (dispatched) { front_batch_note_call_writes(batch, &call); }
    return dispatched;
}

bool btrc_gpu_batch_dispatch_elements(BtrcGpuBatch* batch, const BtrcGpuArguments* arguments, uint64_t count, BtrcGpuError* error) {
    uint64_t extents[3] = {count, 1u, 1u};
    return front_dispatch(batch, arguments, BTRC_GPU_DISPATCH_ELEMENTS, extents, NULL, 0u, error);
}

bool btrc_gpu_batch_dispatch_pixels(BtrcGpuBatch* batch, const BtrcGpuArguments* arguments, uint32_t width, uint32_t height, BtrcGpuError* error) {
    uint64_t extents[3] = {width, height, 1u};
    return front_dispatch(batch, arguments, BTRC_GPU_DISPATCH_PIXELS, extents, NULL, 0u, error);
}

bool btrc_gpu_batch_dispatch_groups(BtrcGpuBatch* batch, const BtrcGpuArguments* arguments, uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
    uint64_t extents[3] = {x, y, z};
    return front_dispatch(batch, arguments, BTRC_GPU_DISPATCH_GROUPS, extents, NULL, 0u, error);
}

/* The dispatch header of an indirect dispatch is zero: the counts are not
 * known when the call is recorded. */
bool btrc_gpu_batch_dispatch_indirect(BtrcGpuBatch* batch, const BtrcGpuArguments* arguments, BtrcGpuBuffer* indirect, uint64_t offset, BtrcGpuError* error) {
    uint64_t extents[3] = {0u, 0u, 0u};
    if (indirect == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an indirect compute dispatch needs its indirect buffer"); }
    return front_dispatch(batch, arguments, BTRC_GPU_DISPATCH_GROUPS, extents, indirect, offset, error);
}

/* ---- Copies -------------------------------------------------------- */

bool btrc_gpu_batch_copy_buffer(BtrcGpuBatch* handle, BtrcGpuBuffer* sourceHandle, uint64_t sourceOffset, BtrcGpuBuffer* destinationHandle, uint64_t destinationOffset, uint64_t size, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontBuffer* source = front_buffer(sourceHandle);
    FrontBuffer* destination = front_buffer(destinationHandle);
    if (!front_check_outside_pass(batch, "a buffer copy", error)) { return false; }
    if (source == NULL || destination == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a buffer copy needs a source and a destination buffer"); }
    if (source->device != batch->device || destination->device != batch->device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a buffer copy names a buffer of another GPU device"); }
    if ((source->usage & BTRC_GPU_BUFFER_COPY_SOURCE) == 0u) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the source of a buffer copy was not created with copy-source usage"); }
    if ((destination->usage & BTRC_GPU_BUFFER_COPY_DESTINATION) == 0u || destination->readOnly) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the destination of a buffer copy was not created with copy-destination usage"); }
    if (size == 0u || !front_range_fits(sourceOffset, size, source->size) || !front_range_fits(destinationOffset, size, destination->size)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a buffer copy of %llu bytes from byte %llu of %llu to byte %llu of %llu does not fit", (unsigned long long)size, (unsigned long long)sourceOffset, (unsigned long long)source->size, (unsigned long long)destinationOffset, (unsigned long long)destination->size);
    }
    if (source == destination && front_ranges_overlap(sourceOffset, size, destinationOffset, size)) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a buffer copy within one buffer overlaps itself"); }
    bool copied = batch->device->driver->batch_copy_buffer(batch->backend, source->backend, sourceOffset, destination->backend, destinationOffset, size, error);
    if (copied) { front_batch_note_buffer_write(batch, destination); }
    return copied;
}

/* Checks a region and returns its texture, or NULL with the error filled. */
static FrontTexture* front_check_region(const FrontBatch* batch, const BtrcGpuTextureRegion* region, const char* role, uint32_t usage, BtrcGpuError* error) {
    FrontTexture* texture;
    uint32_t depth;
    if (region == NULL || region->texture == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texture copy needs its %s region", role);
        return NULL;
    }
    texture = front_texture(region->texture);
    if (texture->device != batch->device || texture->retired) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s texture of a copy belongs to another GPU device or is a surface frame that was already presented", role);
        return NULL;
    }
    if ((texture->descriptor.usage & usage) == 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s texture of a copy was not created with copy-%s usage", role, role);
        return NULL;
    }
    if (texture->descriptor.sampleCount != 1u || region->mipLevel >= texture->descriptor.mipLevels) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s region of a texture copy names mip level %u of a texture with %u levels and %u samples", role, (unsigned)region->mipLevel, (unsigned)texture->descriptor.mipLevels, (unsigned)texture->descriptor.sampleCount);
        return NULL;
    }
    depth = texture->descriptor.dimension == BTRC_GPU_TEXTURE_3D ? front_mip_extent(texture->descriptor.depthOrLayers, region->mipLevel) : texture->descriptor.depthOrLayers;
    if (region->width == 0u || region->height == 0u || region->depth == 0u || !front_range_fits(region->x, region->width, front_mip_extent(texture->descriptor.width, region->mipLevel)) || !front_range_fits(region->y, region->height, front_mip_extent(texture->descriptor.height, region->mipLevel)) || !front_range_fits(region->z, region->depth, depth)) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s region of a texture copy (%u, %u, %u; %u x %u x %u) lies outside its texture", role, (unsigned)region->x, (unsigned)region->y, (unsigned)region->z, (unsigned)region->width, (unsigned)region->height, (unsigned)region->depth);
        return NULL;
    }
    return texture;
}

bool btrc_gpu_batch_copy_texture(BtrcGpuBatch* handle, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontTexture* from;
    FrontTexture* to;
    BtrcGpuTextureRegion forwardedSource;
    BtrcGpuTextureRegion forwardedDestination;
    if (!front_check_outside_pass(batch, "a texture copy", error)) { return false; }
    from = front_check_region(batch, source, "source", BTRC_GPU_TEXTURE_COPY_SOURCE, error);
    to = from != NULL ? front_check_region(batch, destination, "destination", BTRC_GPU_TEXTURE_COPY_DESTINATION, error) : NULL;
    if (to == NULL) { return false; }
    if (front_format_linear(from->descriptor.format) != front_format_linear(to->descriptor.format) || source->width != destination->width || source->height != destination->height || source->depth != destination->depth) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texture copy needs two regions of one size and format; it has %u x %u x %u of format %u and %u x %u x %u of format %u", (unsigned)source->width, (unsigned)source->height, (unsigned)source->depth, (unsigned)from->descriptor.format, (unsigned)destination->width, (unsigned)destination->height, (unsigned)destination->depth, (unsigned)to->descriptor.format);
    }
    if (from == to && source->mipLevel == destination->mipLevel && front_ranges_overlap(source->z, source->depth, destination->z, destination->depth)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texture copy within one texture names overlapping layers of one mip level");
    }
    forwardedSource = *source;
    forwardedSource.texture = from->backend;
    forwardedDestination = *destination;
    forwardedDestination.texture = to->backend;
    return batch->device->driver->batch_copy_texture(batch->backend, &forwardedSource, &forwardedDestination, error);
}

static uint32_t front_region_texel_size(uint32_t format, uint32_t aspect, BtrcGpuError* error) {
    if (aspect > BTRC_GPU_ASPECT_STENCIL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "texture copy aspect %u does not exist", (unsigned)aspect);
        return 0u;
    }
    if (format == BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8) {
        return aspect == BTRC_GPU_ASPECT_STENCIL ? 1u : 4u;
    }
    if (format == BTRC_GPU_FORMAT_DEPTH32_FLOAT) {
        if (aspect == BTRC_GPU_ASPECT_STENCIL) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "depth-only texture has no stencil aspect");
            return 0u;
        }
        return 4u;
    }
    if (aspect != BTRC_GPU_ASPECT_DEFAULT) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "color texture does not have a depth or stencil aspect");
        return 0u;
    }
    return btrc_gpu_format_texel_size(format);
}

/* The bytes a region occupies in a buffer laid out by `layout`, or false
 * when the layout is too tight for the region. A zero `rowsPerImage` means
 * the region's height. */
static bool front_check_texel_layout(const FrontTexture* texture, const BtrcGpuTextureRegion* region, const BtrcGpuTexelLayout* layout, const FrontBuffer* buffer, BtrcGpuTexelLayout* resolved, BtrcGpuError* error) {
    uint64_t texel;
    uint64_t rowBytes;
    uint64_t rows;
    uint64_t needed;
    if (layout == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a copy between a buffer and a texture needs the texel layout"); }
    texel = front_region_texel_size(texture->descriptor.format, region->aspect, error);
    if (texel == 0u) { return false; }
    rowBytes = (uint64_t)region->width * texel;
    *resolved = *layout;
    if (resolved->rowsPerImage == 0u) { resolved->rowsPerImage = region->height; }
    rows = resolved->rowsPerImage;
    if (layout->bytesPerRow < rowBytes || rows < region->height) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texel layout of %u bytes per row and %u rows per image is too small for a %u x %u region of %llu-byte texels", (unsigned)layout->bytesPerRow, (unsigned)layout->rowsPerImage, (unsigned)region->width, (unsigned)region->height, (unsigned long long)texel);
    }
    needed = (uint64_t)layout->bytesPerRow * rows * (region->depth - 1u) + (uint64_t)layout->bytesPerRow * (region->height - 1u) + rowBytes;
    if (!front_range_fits(layout->offset, needed, buffer->size)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texel copy needs %llu bytes at byte %llu of a buffer that holds %llu", (unsigned long long)needed, (unsigned long long)layout->offset, (unsigned long long)buffer->size);
    }
    return true;
}

bool btrc_gpu_batch_copy_buffer_to_texture(BtrcGpuBatch* handle, BtrcGpuBuffer* sourceHandle, const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontBuffer* source = front_buffer(sourceHandle);
    FrontTexture* texture;
    BtrcGpuTextureRegion forwarded;
    BtrcGpuTexelLayout resolved;
    if (!front_check_outside_pass(batch, "a buffer-to-texture copy", error)) { return false; }
    if (source == NULL || source->device != batch->device || (source->usage & BTRC_GPU_BUFFER_COPY_SOURCE) == 0u) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the source of a buffer-to-texture copy must be a buffer of this device with copy-source usage");
    }
    texture = front_check_region(batch, destination, "destination", BTRC_GPU_TEXTURE_COPY_DESTINATION, error);
    if (texture == NULL || !front_check_texel_layout(texture, destination, layout, source, &resolved, error)) { return false; }
    forwarded = *destination;
    forwarded.texture = texture->backend;
    return batch->device->driver->batch_copy_buffer_to_texture(batch->backend, source->backend, &resolved, &forwarded, error);
}

bool btrc_gpu_batch_copy_texture_to_buffer(BtrcGpuBatch* handle, const BtrcGpuTextureRegion* source, BtrcGpuBuffer* destinationHandle, const BtrcGpuTexelLayout* layout, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontBuffer* destination = front_buffer(destinationHandle);
    FrontTexture* texture;
    BtrcGpuTextureRegion forwarded;
    BtrcGpuTexelLayout resolved;
    if (!front_check_outside_pass(batch, "a texture-to-buffer copy", error)) { return false; }
    if (destination == NULL || destination->device != batch->device || (destination->usage & BTRC_GPU_BUFFER_COPY_DESTINATION) == 0u || destination->readOnly) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the destination of a texture-to-buffer copy must be a buffer of this device with copy-destination usage");
    }
    texture = front_check_region(batch, source, "source", BTRC_GPU_TEXTURE_COPY_SOURCE, error);
    if (texture == NULL || !front_check_texel_layout(texture, source, layout, destination, &resolved, error)) { return false; }
    forwarded = *source;
    forwarded.texture = texture->backend;
    bool copied = batch->device->driver->batch_copy_texture_to_buffer(batch->backend, &forwarded, destination->backend, &resolved, error);
    if (copied) { front_batch_note_buffer_write(batch, destination); }
    return copied;
}

/* A texture with one mip level has nothing to fill: the call succeeds and
 * the backend is not called. */
bool btrc_gpu_batch_generate_mipmaps(BtrcGpuBatch* handle, BtrcGpuTexture* textureHandle, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontTexture* texture = front_texture(textureHandle);
    if (!front_check_outside_pass(batch, "mipmap generation", error)) { return false; }
    if (texture == NULL || texture->device != batch->device || texture->retired) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "mipmap generation needs a texture of this GPU device"); }
    if (texture->descriptor.sampleCount != 1u || front_format_is_depth(texture->descriptor.format) || front_format_sample_type(texture->descriptor.format) != BTRC_GPU_SAMPLE_FLOAT) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "mipmaps are generated by linear filtering, which format %u with %u samples does not support", (unsigned)texture->descriptor.format, (unsigned)texture->descriptor.sampleCount);
    }
    if (texture->descriptor.mipLevels == 1u) { return true; }
    return batch->device->driver->batch_generate_mipmaps(batch->backend, texture->backend, error);
}

bool btrc_gpu_batch_texture_share(BtrcGpuBatch* handle, BtrcGpuTexture* textureHandle, bool release, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontTexture* texture = front_texture(textureHandle);
    if (!front_check_outside_pass(batch, "a shared texture transition", error)) { return false; }
    if (texture == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a shared texture transition needs a texture"); }
    if (texture->device != batch->device || texture->retired) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the texture of a shared transition belongs to another GPU device or is retired");
    }
    if (!texture->shared) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a shared texture transition requires a texture created with btrc_gpu_texture_create_shared");
    }
    if (batch->device->driver->batch_texture_share == NULL) { return true; }
    return batch->device->driver->batch_texture_share(batch->backend, texture->backend, release, error);
}

/* ---- Render passes ------------------------------------------------- */

/* Remembers the first rejected draw-state setter for the next draw. */
static void front_defer(FrontBatch* batch, const char* format, ...) FRONT_PRINTF(2, 3);

static void front_defer(FrontBatch* batch, const char* format, ...) {
    va_list arguments;
    if (batch->hasDeferred) { return; }
    batch->hasDeferred = true;
    batch->deferred.status = BTRC_GPU_INVALID_ARGUMENT;
    va_start(arguments, format);
    (void)vsnprintf(batch->deferred.message, sizeof batch->deferred.message, format, arguments);
    va_end(arguments);
}

/* An attachment's texture, checked; NULL with the error filled otherwise. */
static FrontTexture* front_check_attachment(const FrontBatch* batch, BtrcGpuTexture* handle, uint32_t layer, uint32_t mipLevel, const char* role, bool depth, BtrcGpuError* error) {
    FrontTexture* texture = front_texture(handle);
    uint32_t layers;
    if (texture == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pass names a %s attachment without a texture", role);
        return NULL;
    }
    if (texture->device != batch->device || texture->retired) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s attachment of a render pass belongs to another GPU device or is a surface frame that was already presented", role);
        return NULL;
    }
    if ((texture->descriptor.usage & BTRC_GPU_TEXTURE_RENDER_TARGET) == 0u || front_format_is_depth(texture->descriptor.format) != depth) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s attachment of a render pass must be a render target with a %s format; its format is %u", role, depth ? "depth" : "color", (unsigned)texture->descriptor.format);
        return NULL;
    }
    layers = texture->descriptor.dimension == BTRC_GPU_TEXTURE_3D ? front_mip_extent(texture->descriptor.depthOrLayers, mipLevel) : texture->descriptor.depthOrLayers;
    if (mipLevel >= texture->descriptor.mipLevels || layer >= layers) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s attachment of a render pass names layer %u of mip level %u, which its texture does not have", role, (unsigned)layer, (unsigned)mipLevel);
        return NULL;
    }
    return texture;
}

bool btrc_gpu_batch_render_begin(BtrcGpuBatch* handle, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    BtrcGpuRenderPassDescriptor forwarded;
    const FrontTexture* attached[BTRC_GPU_MAX_COLOR_TARGETS + 1u];
    uint32_t attachedCount = 0u;
    uint32_t width = 0u;
    uint32_t height = 0u;
    uint32_t samples = 0u;
    uint32_t depthFormat = BTRC_GPU_FORMAT_UNDEFINED;
    uint32_t formats[BTRC_GPU_MAX_COLOR_TARGETS] = {0u};
    if (batch == NULL || descriptor == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "beginning a render pass needs a GPU batch and a descriptor"); }
    if (batch->inPass) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pass was begun while the batch's previous pass is still open"); }
    if ((batch->device->info.features & BTRC_GPU_FEATURE_RENDER) == 0u) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' has no render passes", front_backend_name(batch->device->driver->backend), batch->device->info.name);
    }
    if (descriptor->colorCount > BTRC_GPU_MAX_COLOR_TARGETS || (descriptor->colorCount == 0u && descriptor->depthStencil.texture == NULL)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pass has %u color targets and %s depth target; it needs at least one attachment and at most %u colors", (unsigned)descriptor->colorCount, descriptor->depthStencil.texture == NULL ? "no" : "a", (unsigned)BTRC_GPU_MAX_COLOR_TARGETS);
    }
    forwarded = *descriptor;
    FrontOcclusionPool* occlusionPool = NULL;
    if (descriptor->occlusionPool != NULL) {
        occlusionPool = front_occlusion_pool(descriptor->occlusionPool);
        if (occlusionPool->device != batch->device) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pass occlusion query pool belongs to another GPU device");
        }
        forwarded.occlusionPool = occlusionPool->backend;
    }
    for (uint32_t index = 0u; index <= descriptor->colorCount; index++) {
        bool depth = index == descriptor->colorCount;
        const BtrcGpuColorAttachment* color = depth ? NULL : &descriptor->colors[index];
        const FrontTexture* texture;
        uint32_t mipLevel = depth ? 0u : color->mipLevel;
        if (depth && descriptor->depthStencil.texture == NULL) { break; }
        texture = front_check_attachment(batch, depth ? descriptor->depthStencil.texture : color->texture, depth ? 0u : color->layer, mipLevel, depth ? "depth" : "color", depth, error);
        if (texture == NULL) { return false; }
        if (depth) {
            const BtrcGpuDepthStencilAttachment* target = &descriptor->depthStencil;
            if (!front_in_range(target->depthLoad, BTRC_GPU_LOAD_CLEAR, BTRC_GPU_LOAD_DISCARD) || !front_in_range(target->depthStore, BTRC_GPU_STORE_KEEP, BTRC_GPU_STORE_DISCARD) || !front_in_range(target->stencilLoad, BTRC_GPU_LOAD_CLEAR, BTRC_GPU_LOAD_DISCARD) || !front_in_range(target->stencilStore, BTRC_GPU_STORE_KEEP, BTRC_GPU_STORE_DISCARD)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the depth attachment of a render pass names a load or store action that does not exist");
            }
            depthFormat = texture->descriptor.format;
            forwarded.depthStencil.texture = texture->backend;
        } else {
            if (!front_in_range(color->load, BTRC_GPU_LOAD_CLEAR, BTRC_GPU_LOAD_DISCARD) || !front_in_range(color->store, BTRC_GPU_STORE_KEEP, BTRC_GPU_STORE_DISCARD)) {
                return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "color attachment %u of a render pass names a load or store action that does not exist", (unsigned)index);
            }
            formats[index] = texture->descriptor.format;
            forwarded.colors[index].texture = texture->backend;
            forwarded.colors[index].resolve = NULL;
            if (color->resolve != NULL) {
                const FrontTexture* resolve = front_check_attachment(batch, color->resolve, 0u, 0u, "resolve", false, error);
                if (resolve == NULL) { return false; }
                if (texture->descriptor.sampleCount == 1u || resolve->descriptor.sampleCount != 1u || resolve->descriptor.format != texture->descriptor.format || resolve->descriptor.width != front_mip_extent(texture->descriptor.width, mipLevel) || resolve->descriptor.height != front_mip_extent(texture->descriptor.height, mipLevel)) {
                    return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "color attachment %u of a render pass resolves into a texture that is not its single-sample twin", (unsigned)index);
                }
                forwarded.colors[index].resolve = resolve->backend;
            }
        }
        for (uint32_t earlier = 0u; earlier < attachedCount; earlier++) {
            if (attached[earlier] == texture) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a render pass attaches one texture twice"); }
        }
        attached[attachedCount++] = texture;
        if (attachedCount == 1u) {
            width = front_mip_extent(texture->descriptor.width, mipLevel);
            height = front_mip_extent(texture->descriptor.height, mipLevel);
            samples = texture->descriptor.sampleCount;
        } else if (width != front_mip_extent(texture->descriptor.width, mipLevel) || height != front_mip_extent(texture->descriptor.height, mipLevel) || samples != texture->descriptor.sampleCount) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the attachments of a render pass differ in size or sample count");
        }
    }
    if (!batch->device->driver->batch_render_begin(batch->backend, &forwarded, error)) { return false; }
    batch->inPass = true;
    batch->passColorCount = descriptor->colorCount;
    memcpy(batch->passColorFormats, formats, sizeof formats);
    batch->passDepthStencilFormat = depthFormat;
    batch->passSampleCount = samples;
    batch->passWidth = width;
    batch->passHeight = height;
    batch->passOcclusionPool = occlusionPool;
    batch->occlusionActive = false;
    batch->occlusionSlot = 0u;
    batch->vertexBufferMask = 0u;
    batch->indexBufferSet = false;
    return true;
}

void btrc_gpu_batch_render_end(BtrcGpuBatch* handle) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL || !batch->inPass) { return; }
    if (batch->occlusionActive && batch->passOcclusionPool != NULL && batch->device->driver->batch_occlusion_end != NULL) {
        BtrcGpuError ignored;
        memset(&ignored, 0, sizeof ignored);
        (void)batch->device->driver->batch_occlusion_end(batch->backend, batch->passOcclusionPool->backend, batch->occlusionSlot, &ignored);
    }
    batch->device->driver->batch_render_end(batch->backend);
    batch->inPass = false;
    batch->passOcclusionPool = NULL;
    batch->occlusionActive = false;
    batch->occlusionSlot = 0u;
}

bool btrc_gpu_batch_occlusion_reset(BtrcGpuBatch* handle, BtrcGpuOcclusionPool* poolHandle, uint32_t first, uint32_t count, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontOcclusionPool* pool = front_occlusion_pool(poolHandle);
    if (batch == NULL || pool == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "resetting occlusion queries on a batch needs a GPU batch and an occlusion pool");
    }
    if (pool->device != batch->device) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the occlusion query pool belongs to another GPU device");
    }
    if (batch->inPass) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "occlusion queries must be reset outside an open render pass");
    }
    if (first > pool->count || count > pool->count - first) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "occlusion query range [%u, %u) lies outside the pool's %u slots", (unsigned)first, (unsigned)(first + count), (unsigned)pool->count);
    }
    if (count == 0u) { return true; }
    if (batch->device->driver->batch_occlusion_reset == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend does not support batch occlusion query resets", front_backend_name(batch->device->driver->backend));
    }
    return batch->device->driver->batch_occlusion_reset(batch->backend, pool->backend, first, count, error);
}

bool btrc_gpu_batch_occlusion_begin(BtrcGpuBatch* handle, BtrcGpuOcclusionPool* poolHandle, uint32_t slot, bool precise, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontOcclusionPool* pool = front_occlusion_pool(poolHandle);
    if (batch == NULL || pool == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "beginning an occlusion query needs a GPU batch and an occlusion pool");
    }
    if (pool->device != batch->device) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the occlusion query pool belongs to another GPU device");
    }
    if (!batch->inPass) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an occlusion query can only begin inside an open render pass");
    }
    if (batch->passOcclusionPool != pool) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "beginning an occlusion query requires attaching that occlusion pool to the render pass descriptor");
    }
    if (slot >= pool->count) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "occlusion query slot %u lies outside the pool's %u slots", (unsigned)slot, (unsigned)pool->count);
    }
    if (batch->occlusionActive) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an occlusion query (slot %u) is already active in this render pass", (unsigned)batch->occlusionSlot);
    }
    if (batch->device->driver->batch_occlusion_begin == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend does not support occlusion queries", front_backend_name(batch->device->driver->backend));
    }
    if (!batch->device->driver->batch_occlusion_begin(batch->backend, pool->backend, slot, precise, error)) { return false; }
    batch->occlusionActive = true;
    batch->occlusionSlot = slot;
    return true;
}

bool btrc_gpu_batch_occlusion_end(BtrcGpuBatch* handle, BtrcGpuOcclusionPool* poolHandle, uint32_t slot, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontOcclusionPool* pool = front_occlusion_pool(poolHandle);
    if (batch == NULL || pool == NULL) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "ending an occlusion query needs a GPU batch and an occlusion pool");
    }
    if (pool->device != batch->device) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the occlusion query pool belongs to another GPU device");
    }
    if (!batch->inPass || !batch->occlusionActive) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "no occlusion query is active in this render pass");
    }
    if (batch->passOcclusionPool != pool || batch->occlusionSlot != slot) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "ending occlusion query slot %u does not match active slot %u", (unsigned)slot, (unsigned)batch->occlusionSlot);
    }
    if (batch->device->driver->batch_occlusion_end == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend does not support occlusion queries", front_backend_name(batch->device->driver->backend));
    }
    batch->occlusionActive = false;
    batch->occlusionSlot = 0u;
    return batch->device->driver->batch_occlusion_end(batch->backend, pool->backend, slot, error);
}

static void front_clamp_scissor(uint32_t* x, uint32_t* y, uint32_t* width, uint32_t* height, uint32_t passWidth, uint32_t passHeight) {
    if (*x >= passWidth || *y >= passHeight) {
        *x = 0u;
        *y = 0u;
        *width = 0u;
        *height = 0u;
        return;
    }
    uint32_t maxWidth = passWidth - *x;
    uint32_t maxHeight = passHeight - *y;
    if (*width > maxWidth) { *width = maxWidth; }
    if (*height > maxHeight) { *height = maxHeight; }
}

void btrc_gpu_batch_set_viewport(BtrcGpuBatch* handle, float x, float y, float width, float height, float minDepth, float maxDepth) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "a viewport was set outside a render pass");
        return;
    }
    /* Viewports may extend beyond the render target or use negative height
     * for Y-flip; only non-finite values, negative width, or depths outside
     * [0, 1] are invalid. Each depth comparison is false for NaN. */
    if (!(isfinite(x) && isfinite(y) && isfinite(width) && isfinite(height) && width >= 0.0f && minDepth >= 0.0f && minDepth <= 1.0f && maxDepth >= 0.0f && maxDepth <= 1.0f)) {
        front_defer(batch, "a viewport of %g x %g at (%g, %g) with depth %g to %g is invalid", (double)width, (double)height, (double)x, (double)y, (double)minDepth, (double)maxDepth);
        return;
    }
    batch->device->driver->batch_set_viewport(batch->backend, x, y, width, height, minDepth, maxDepth);
}

void btrc_gpu_batch_set_scissor(BtrcGpuBatch* handle, uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "a scissor rectangle was set outside a render pass");
        return;
    }
    front_clamp_scissor(&x, &y, &width, &height, batch->passWidth, batch->passHeight);
    batch->device->driver->batch_set_scissor(batch->backend, x, y, width, height);
}

void btrc_gpu_batch_set_stencil_reference(BtrcGpuBatch* handle, uint32_t reference) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "a stencil reference was set outside a render pass");
        return;
    }
    batch->device->driver->batch_set_stencil_reference(batch->backend, reference);
}

void btrc_gpu_batch_set_stencil_reference_separate(BtrcGpuBatch* handle, uint32_t frontReference, uint32_t backReference) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "a stencil reference was set outside a render pass");
        return;
    }
    if (batch->device->driver->batch_set_stencil_reference_separate != NULL) {
        batch->device->driver->batch_set_stencil_reference_separate(batch->backend, frontReference, backReference);
    } else {
        batch->device->driver->batch_set_stencil_reference(batch->backend, frontReference);
    }
}

void btrc_gpu_batch_set_blend_constants(BtrcGpuBatch* handle, float r, float g, float b, float a) {
    FrontBatch* batch = front_batch(handle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "blend constants were set outside a render pass");
        return;
    }
    if (batch->device->driver->batch_set_blend_constants != NULL) {
        batch->device->driver->batch_set_blend_constants(batch->backend, r, g, b, a);
    }
}

void btrc_gpu_batch_set_vertex_buffer(BtrcGpuBatch* handle, uint32_t index, BtrcGpuBuffer* bufferHandle, uint64_t offset) {
    FrontBatch* batch = front_batch(handle);
    FrontBuffer* buffer = front_buffer(bufferHandle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "a vertex buffer was set outside a render pass");
        return;
    }
    if (index >= BTRC_GPU_MAX_VERTEX_BUFFERS || buffer == NULL || buffer->device != batch->device || (buffer->usage & BTRC_GPU_BUFFER_VERTEX) == 0u || offset >= buffer->size) {
        front_defer(batch, "vertex buffer %u must be a buffer of this device with vertex usage, bound at an offset inside it", (unsigned)index);
        return;
    }
    batch->vertexBufferMask |= 1u << index;
    batch->device->driver->batch_set_vertex_buffer(batch->backend, index, buffer->backend, offset);
}

void btrc_gpu_batch_set_index_buffer(BtrcGpuBatch* handle, BtrcGpuBuffer* bufferHandle, uint32_t format, uint64_t offset) {
    FrontBatch* batch = front_batch(handle);
    FrontBuffer* buffer = front_buffer(bufferHandle);
    if (batch == NULL) { return; }
    if (!batch->inPass) {
        front_defer(batch, "an index buffer was set outside a render pass");
        return;
    }
    if (buffer == NULL || buffer->device != batch->device || (buffer->usage & BTRC_GPU_BUFFER_INDEX) == 0u || !front_in_range(format, BTRC_GPU_INDEX_UINT16, BTRC_GPU_INDEX_UINT32) || offset >= buffer->size || (offset % (format == BTRC_GPU_INDEX_UINT16 ? 2u : 4u)) != 0u) {
        front_defer(batch, "the index buffer must be a buffer of this device with index usage, a 16-bit or 32-bit format and an aligned offset inside it");
        return;
    }
    batch->indexBufferSet = true;
    batch->device->driver->batch_set_index_buffer(batch->backend, buffer->backend, format, offset);
}

/* The shared checks of every draw. On success `call->forwarded` is ready. */
static bool front_prepare_draw(FrontBatch* batch, FrontPipeline* pipeline, const BtrcGpuArguments* arguments, bool indexed, bool mesh, FrontCall* call, BtrcGpuError* error) {
    const char* vertexName;
    const char* pixelName;
    uint32_t needed;
    if (batch == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw needs a GPU batch"); }
    if (batch->hasDeferred) {
        if (error != NULL) { *error = batch->deferred; }
        return false;
    }
    if (!batch->inPass) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw was recorded outside a render pass"); }
    if (pipeline == NULL || arguments == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw needs a render pipeline and its arguments"); }
    if (pipeline->device != batch->device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw names a render pipeline of another GPU device"); }
    if (mesh != (pipeline->stages.mesh != NULL)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "mesh pipelines require mesh draws and vertex pipelines require vertex draws");
    }
    const BtrcGpuShaderDescriptor* input = mesh ? pipeline->stages.mesh : pipeline->descriptor.vertex;
    const BtrcGpuShaderDescriptor* extra = front_extra_stage(&pipeline->stages);
    vertexName = front_shader_name(input);
    pixelName = front_shader_name(pipeline->descriptor.pixel);
    if (arguments->shaders[0] != input || arguments->shaders[1] != pipeline->descriptor.pixel) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw's arguments were packed for shaders '%.60s' and '%.60s'; its pipeline runs '%.60s' and '%.60s'", front_shader_name(arguments->shaders[0]), front_shader_name(arguments->shaders[1]), vertexName, pixelName);
    }
    if (pipeline->descriptor.colorTargetCount != batch->passColorCount || pipeline->descriptor.depthStencilFormat != batch->passDepthStencilFormat || pipeline->descriptor.sampleCount != batch->passSampleCount || (pipeline->descriptor.colorTargetCount > 0u && memcmp(pipeline->descriptor.colorFormats, batch->passColorFormats, pipeline->descriptor.colorTargetCount * sizeof pipeline->descriptor.colorFormats[0]) != 0)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the pipeline of '%.60s' and '%.60s' was created for %u color targets, depth format %u and %u samples; the render pass has %u, %u and %u, or other color formats", vertexName, pixelName, (unsigned)pipeline->descriptor.colorTargetCount, (unsigned)pipeline->descriptor.depthStencilFormat, (unsigned)pipeline->descriptor.sampleCount, (unsigned)batch->passColorCount, (unsigned)batch->passDepthStencilFormat, (unsigned)batch->passSampleCount);
    }
    needed = input->vertexBufferCount == 0u ? 0u : (1u << input->vertexBufferCount) - 1u;
    if ((batch->vertexBufferMask & needed) != needed) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "vertex shader '%.80s' reads %u vertex buffers; not all of them are set", vertexName, (unsigned)input->vertexBufferCount); }
    if (indexed && !batch->indexBufferSet) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an indexed draw of '%.80s' was recorded without an index buffer", vertexName); }
    call->batch = batch;
    call->arguments = arguments;
    if (!front_check_specialization(arguments, 0u, error)) { return false; }
    if (pipeline->descriptor.pixel != NULL && !front_check_specialization(arguments, 1u, error)) { return false; }
    call->stageCount = pipeline->descriptor.pixel != NULL ? 2u : 1u;
    call->stages[0] = input->stage;
    call->stages[1] = BTRC_GPU_STAGE_PIXEL;
    if (extra != NULL) {
        if (arguments->reserved != sizeof(BtrcGpuRenderStageArguments)) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the %s stage requires a sized render stage argument pack", front_stage_name(extra->stage));
        }
        call->forwarded = *(const BtrcGpuRenderStageArguments*)(const void*)arguments;
        if (call->forwarded.extra != extra) {
            return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a draw's extra stage differs from its pipeline");
        }
        if (!front_check_values(extra, call->forwarded.specializationValues, call->forwarded.specializationCount, error)) { return false; }
        call->stageCount = 3u;
        call->stages[2] = extra->stage;
    }
    call->elementCount = 0u;
    return front_bind_arguments(call, error);
}

bool btrc_gpu_batch_draw(BtrcGpuBatch* handle, BtrcGpuPipeline* pipelineHandle, const BtrcGpuArguments* arguments, uint32_t vertexCount, uint32_t instanceCount, uint32_t firstVertex, uint32_t firstInstance, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontPipeline* pipeline = front_pipeline(pipelineHandle);
    FrontCall call;
    if (!front_prepare_draw(batch, pipeline, arguments, false, false, &call, error)) { return false; }
    if (vertexCount == 0u || instanceCount == 0u) { return true; }
    BtrcGpuPipeline* variant = front_render_variant(pipeline, &call.forwarded, error);
    bool drawn = variant != NULL && batch->device->driver->batch_draw(batch->backend, variant, &call.forwarded.base, vertexCount, instanceCount, firstVertex, firstInstance, error);
    if (drawn) { front_batch_note_call_writes(batch, &call); }
    return drawn;
}

bool btrc_gpu_batch_draw_mesh(BtrcGpuBatch* handle, BtrcGpuPipeline* pipelineHandle, const BtrcGpuArguments* arguments, uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontPipeline* pipeline = front_pipeline(pipelineHandle);
    FrontCall call;
    if (!front_prepare_draw(batch, pipeline, arguments, false, true, &call, error)) { return false; }
    if (x == 0u || y == 0u || z == 0u) { return true; }
    uint32_t limit = batch->device->info.maxWorkgroupsPerDimension;
    if (limit != 0u && (x > limit || y > limit || z > limit)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a mesh grid exceeds the device limit of %u groups per dimension", (unsigned)limit);
    }
    BtrcGpuPipeline* variant = front_render_variant(pipeline, &call.forwarded, error);
    bool drawn = variant != NULL && pipeline->stageDriver->draw_mesh(batch->backend, variant, &call.forwarded.base, x, y, z, error);
    if (drawn) { front_batch_note_call_writes(batch, &call); }
    return drawn;
}

bool btrc_gpu_batch_draw_indexed(BtrcGpuBatch* handle, BtrcGpuPipeline* pipelineHandle, const BtrcGpuArguments* arguments, uint32_t indexCount, uint32_t instanceCount, uint32_t firstIndex, int32_t baseVertex, uint32_t firstInstance, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontPipeline* pipeline = front_pipeline(pipelineHandle);
    FrontCall call;
    if (!front_prepare_draw(batch, pipeline, arguments, true, false, &call, error)) { return false; }
    if (indexCount == 0u || instanceCount == 0u) { return true; }
    BtrcGpuPipeline* variant = front_render_variant(pipeline, &call.forwarded, error);
    bool drawn = variant != NULL && batch->device->driver->batch_draw_indexed(batch->backend, variant, &call.forwarded.base, indexCount, instanceCount, firstIndex, baseVertex, firstInstance, error);
    if (drawn) { front_batch_note_call_writes(batch, &call); }
    return drawn;
}

static bool front_indirect_draw_records(FrontBatch* batch, FrontBuffer* indirect, uint64_t offset, uint32_t drawCount,
    uint32_t stride, uint32_t record, BtrcGpuError* error) {
    if ((batch->device->info.features & BTRC_GPU_FEATURE_INDIRECT) == 0u) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' has no indirect draws", front_backend_name(batch->device->driver->backend), batch->device->info.name);
    }
    if (indirect == NULL || indirect->device != batch->device || (indirect->usage & BTRC_GPU_BUFFER_INDIRECT) == 0u) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "an indirect draw needs a buffer of this GPU device with indirect usage");
    }
    if (drawCount == 0u || stride < record || (stride % 4u) != 0u || (offset % 4u) != 0u || !front_range_fits(offset, (uint64_t)(drawCount - 1u) * stride + record, indirect->size)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "%u indirect draws of %u bytes, %u apart, at byte %llu do not fit a buffer of %llu bytes", (unsigned)drawCount, (unsigned)record, (unsigned)stride, (unsigned long long)offset, (unsigned long long)indirect->size);
    }
    return true;
}

bool btrc_gpu_batch_draw_mesh_indirect(BtrcGpuBatch* handle, BtrcGpuPipeline* pipelineHandle, const BtrcGpuArguments* arguments, BtrcGpuBuffer* indirectHandle, uint64_t offset, uint32_t drawCount, uint32_t stride, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontPipeline* pipeline = front_pipeline(pipelineHandle);
    FrontBuffer* indirect = front_buffer(indirectHandle);
    FrontCall call;
    if (!front_prepare_draw(batch, pipeline, arguments, false, true, &call, error)) { return false; }
    const BtrcGpuRenderStageDriver* driver = pipeline->stageDriver;
    if ((batch->device->info.features & BTRC_GPU_FEATURE_MESH_INDIRECT) == 0u
        || driver->size < offsetof(BtrcGpuRenderStageDriver, draw_mesh_indirect) + sizeof driver->draw_mesh_indirect
        || driver->draw_mesh_indirect == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' has no indirect mesh draws", front_backend_name(batch->device->driver->backend), batch->device->info.name);
    }
    if (!front_indirect_draw_records(batch, indirect, offset, drawCount, stride, 12u, error)) { return false; }
    BtrcGpuPipeline* variant = front_render_variant(pipeline, &call.forwarded, error);
    bool drawn = variant != NULL && driver->draw_mesh_indirect(batch->backend, variant, &call.forwarded.base, indirect->backend, offset, drawCount, stride, error);
    if (drawn) { front_batch_note_call_writes(batch, &call); }
    return drawn;
}

bool btrc_gpu_batch_draw_indirect(BtrcGpuBatch* handle, BtrcGpuPipeline* pipelineHandle, const BtrcGpuArguments* arguments, BtrcGpuBuffer* indirectHandle, uint64_t offset, uint32_t drawCount, uint32_t stride, bool indexed, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontPipeline* pipeline = front_pipeline(pipelineHandle);
    FrontBuffer* indirect = front_buffer(indirectHandle);
    uint32_t record = indexed ? 20u : 16u;
    FrontCall call;
    if (!front_prepare_draw(batch, pipeline, arguments, indexed, false, &call, error)) { return false; }
    if (!front_indirect_draw_records(batch, indirect, offset, drawCount, stride, record, error)) { return false; }
    BtrcGpuPipeline* variant = front_render_variant(pipeline, &call.forwarded, error);
    bool drawn = variant != NULL && batch->device->driver->batch_draw_indirect(batch->backend, variant, &call.forwarded.base, indirect->backend, offset, drawCount, stride, indexed, error);
    if (drawn) { front_batch_note_call_writes(batch, &call); }
    return drawn;
}

/* ------------------------------------------------------------------ */
/* Fences                                                              */
/* ------------------------------------------------------------------ */

BtrcGpuFenceState btrc_gpu_fence_state(BtrcGpuFence* handle) {
    FrontFence* fence = front_fence(handle);
    if (fence == NULL) { return BTRC_GPU_FENCE_FAILED; }
    return fence->driver->fence_state(fence->backend);
}

BtrcGpuFenceState btrc_gpu_fence_wait(BtrcGpuFence* handle, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    FrontFence* fence = front_fence(handle);
    if (fence == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "waiting for GPU work needs its fence");
        return BTRC_GPU_FENCE_FAILED;
    }
    return fence->driver->fence_wait(fence->backend, timeoutNanoseconds, error);
}

bool btrc_gpu_fence_gpu_time(BtrcGpuFence* handle, uint64_t* nanoseconds) {
    FrontFence* fence = front_fence(handle);
    if (fence == NULL || nanoseconds == NULL || fence->driver->fence_gpu_time == NULL) { return false; }
    return fence->driver->fence_gpu_time(fence->backend, nanoseconds);
}

void btrc_gpu_fence_destroy(BtrcGpuFence* handle) {
    front_fence_release(front_fence(handle));
}

/* ------------------------------------------------------------------ */
/* The upload ring                                                     */
/* ------------------------------------------------------------------ */

static void front_upload_lock(FrontDevice* device) {
    while (atomic_flag_test_and_set_explicit(&device->uploadLock, memory_order_acquire)) {}
}

static void front_upload_unlock(FrontDevice* device) { atomic_flag_clear_explicit(&device->uploadLock, memory_order_release); }

/* Retires the flushes the GPU has finished, oldest first. Never blocks. */
static void front_upload_reclaim(FrontDevice* device) {
    uint32_t finished = 0u;
    while (finished < device->uploadFlushCount) {
        FrontUploadFlush* flush = &device->uploadFlushes[finished];
        if (flush->fence != NULL && btrc_gpu_fence_state(flush->fence) == BTRC_GPU_FENCE_PENDING) { break; }
        btrc_gpu_fence_destroy(flush->fence);
        device->uploadCompleted = flush->number;
        finished++;
    }
    if (finished > 0u) {
        device->uploadFlushCount -= finished;
        memmove(device->uploadFlushes, device->uploadFlushes + finished, device->uploadFlushCount * sizeof *device->uploadFlushes);
    }
}

/* A page with `size` bytes free from its start that no unfinished copy
 * reads: a reclaimed page, else a new one. */
static FrontUploadPage* front_upload_page(FrontDevice* device, uint64_t size, BtrcGpuError* error) {
    for (FrontUploadPage** link = &device->uploadPages; *link != NULL; link = &(*link)->next) {
        FrontUploadPage* page = *link;
        if (page->size >= size && page->firstOpen == 0u && page->secondOpen == 0u && page->firstFlush <= device->uploadCompleted && page->secondFlush <= device->uploadCompleted) {
            *link = page->next;
            page->next = NULL;
            page->used = 0u;
            return page;
        }
    }
    FrontUploadPage* page = (FrontUploadPage*)calloc(1u, sizeof *page);
    if (page == NULL) {
        front_out_of_memory(error);
        return NULL;
    }
    page->size = size > FRONT_UPLOAD_PAGE ? (size + 65535u) / 65536u * 65536u : FRONT_UPLOAD_PAGE;
    BtrcGpuBufferDescriptor descriptor = {page->size, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD, "btrc upload ring"};
    page->buffer = btrc_gpu_buffer_create((BtrcGpuDevice*)(void*)device, &descriptor, error);
    page->bytes = page->buffer != NULL ? (unsigned char*)btrc_gpu_buffer_contents(page->buffer) : NULL;
    if (page->bytes == NULL) {
        if (page->buffer != NULL) {
            front_buffer_release(page->buffer);
            front_fail(error, BTRC_GPU_INTERNAL, "the upload ring's page has no host address");
        }
        free(page);
        return NULL;
    }
    device->uploadStatistics.pages++;
    device->uploadStatistics.pageBytes += page->size;
    return page;
}

/* Appends a page to the list of pages not being filled. */
static void front_upload_park(FrontDevice* device, FrontUploadPage* page) {
    FrontUploadPage** link = &device->uploadPages;
    while (*link != NULL) { link = &(*link)->next; }
    page->next = NULL;
    *link = page;
}

static FrontUploadPage* front_upload_find(FrontDevice* device, BtrcGpuBuffer* buffer) {
    if (device->uploadCurrent != NULL && device->uploadCurrent->buffer == buffer) { return device->uploadCurrent; }
    for (FrontUploadPage* page = device->uploadPages; page != NULL; page = page->next) {
        if (page->buffer == buffer) { return page; }
    }
    return NULL;
}

/* Append or wrap without crossing into bytes from the previous lap. A
 * page that cannot fit the request safely is parked until both halves
 * are free. The midpoint never splits a reservation. */
static bool front_upload_fit(const FrontUploadPage* page, uint64_t size, uint64_t alignment, uint64_t completed, uint64_t* offset) {
    if (page == NULL || size > page->size) { return false; }
    uint64_t at = (page->used + alignment - 1u) & ~(alignment - 1u);
    if (at > page->size - size) {
        if (page->firstOpen > 0u || page->firstFlush > completed) { return false; }
        at = 0u;
    }
    uint64_t middle = page->size / 2u;
    if ((at == 0u || page->used <= middle) && at + size > middle && (page->secondOpen > 0u || page->secondFlush > completed)) { return false; }
    *offset = at;
    return true;
}

static void front_upload_mark(FrontUploadPage* page, uint64_t offset, uint64_t size, uint64_t flush) {
    if (offset < page->size / 2u) { page->firstFlush = flush; }
    if (offset + size > page->size / 2u) { page->secondFlush = flush; }
}

static void front_upload_open(FrontUploadPage* page, uint64_t offset, uint64_t size) {
    if (offset < page->size / 2u) { page->firstOpen++; }
    if (offset + size > page->size / 2u) { page->secondOpen++; }
}

static void front_upload_close_span(FrontUploadPage* page, uint64_t offset, uint64_t size) {
    if (offset < page->size / 2u && page->firstOpen > 0u) { page->firstOpen--; }
    if (offset + size > page->size / 2u && page->secondOpen > 0u) { page->secondOpen--; }
}

void* btrc_gpu_upload_reserve(BtrcGpuDevice* handle, uint64_t size, uint64_t alignment, BtrcGpuUploadSpan* span, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL || span == NULL || size == 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "reserving upload ring bytes needs a device, a span and a size");
        return NULL;
    }
    if (alignment < 16u) { alignment = 16u; }
    if ((alignment & (alignment - 1u)) != 0u || alignment > 65536u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "upload ring alignment %llu is not a power of two up to 65536", (unsigned long long)alignment);
        return NULL;
    }
    front_upload_lock(device);
    front_upload_reclaim(device);
    FrontUploadPage* page = device->uploadCurrent;
    uint64_t at = 0u;
    if (!front_upload_fit(page, size, alignment, device->uploadCompleted, &at)) {
        FrontUploadPage* next = front_upload_page(device, size, error);
        if (next == NULL) {
            front_upload_unlock(device);
            return NULL;
        }
        if (page != NULL) { front_upload_park(device, page); }
        device->uploadCurrent = next;
        page = next;
        at = 0u;
    }
    page->used = at + size;
    front_upload_open(page, at, size);
    front_upload_mark(page, at, size, device->uploadNextFlush);
    span->bytes = page->bytes + at;
    span->buffer = page->buffer;
    span->offset = at;
    span->size = size;
    device->uploadStatistics.bytes += size;
    front_upload_unlock(device);
    return span->bytes;
}

/* Room for one more committed copy. Called with the lock held. */
static FrontUploadCopy* front_upload_copy(FrontDevice* device, BtrcGpuError* error) {
    if (device->uploadCopyCount == device->uploadCopyCapacity) {
        uint32_t capacity = device->uploadCopyCapacity == 0u ? 64u : device->uploadCopyCapacity * 2u;
        FrontUploadCopy* grown = (FrontUploadCopy*)realloc(device->uploadCopies, capacity * sizeof *grown);
        if (grown == NULL) {
            front_out_of_memory(error);
            return NULL;
        }
        device->uploadCopies = grown;
        device->uploadCopyCapacity = capacity;
    }
    FrontUploadCopy* copy = &device->uploadCopies[device->uploadCopyCount++];
    memset(copy, 0, sizeof *copy);
    return copy;
}

/* Forgets the committed copies into a buffer or texture being destroyed. */
static void front_upload_forget(FrontDevice* device, const BtrcGpuBuffer* buffer, const BtrcGpuTexture* texture) {
    front_upload_lock(device);
    uint32_t kept = 0u;
    for (uint32_t index = 0u; index < device->uploadCopyCount; index++) {
        FrontUploadCopy* copy = &device->uploadCopies[index];
        if ((buffer != NULL && copy->buffer == buffer) || (texture != NULL && copy->texture == texture)) {
            if (copy->buffer != NULL) { atomic_fetch_sub_explicit(&front_buffer(copy->buffer)->uploadPending, 1u, memory_order_release); }
            continue;
        }
        device->uploadCopies[kept++] = *copy;
    }
    device->uploadCopyCount = kept;
    front_upload_unlock(device);
}

/* Checks a span against the ring, closes it and marks its page as the
 * pending flush's. Called with the lock held. */
static bool front_upload_span(FrontDevice* device, const BtrcGpuUploadSpan* span, BtrcGpuError* error) {
    FrontUploadPage* page = span != NULL ? front_upload_find(device, span->buffer) : NULL;
    if (page == NULL || span->offset > page->size || page->size - span->offset < span->size) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the upload span is not one this device's upload ring reserved");
    }
    front_upload_close_span(page, span->offset, span->size);
    front_upload_mark(page, span->offset, span->size, device->uploadNextFlush);
    btrc_gpu_buffer_did_modify(span->buffer, span->offset, span->size);
    return true;
}

bool btrc_gpu_upload_commit_buffer(BtrcGpuDevice* handle, const BtrcGpuUploadSpan* span, BtrcGpuBuffer* destination, uint64_t destinationOffset, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "committing an upload needs the device"); }
    if (destination == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "committing a buffer upload needs the destination"); }
    front_upload_lock(device);
    FrontUploadCopy* copy = front_upload_span(device, span, error) ? front_upload_copy(device, error) : NULL;
    if (copy != NULL) {
        copy->source = span->buffer;
        copy->sourceOffset = span->offset;
        copy->buffer = destination;
        copy->bufferOffset = destinationOffset;
        copy->size = span->size;
        atomic_fetch_add_explicit(&front_buffer(destination)->uploadPending, 1u, memory_order_release);
        device->uploadStatistics.copies++;
    }
    front_upload_unlock(device);
    return copy != NULL;
}

bool btrc_gpu_upload_commit_texture(BtrcGpuDevice* handle, const BtrcGpuUploadSpan* span, const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL || layout == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "committing a texture upload needs the device and a layout"); }
    if (destination == NULL || destination->texture == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "committing a texture upload needs the destination"); }
    front_upload_lock(device);
    FrontUploadCopy* copy = front_upload_span(device, span, error) ? front_upload_copy(device, error) : NULL;
    if (copy != NULL) {
        copy->source = span->buffer;
        copy->texture = destination->texture;
        copy->layout = *layout;
        copy->layout.offset += span->offset;
        copy->region = *destination;
        device->uploadStatistics.copies++;
    }
    front_upload_unlock(device);
    return copy != NULL;
}

void* btrc_gpu_upload_reserve_texture(BtrcGpuDevice* handle, const BtrcGpuTextureRegion* destination, BtrcGpuUploadSpan* span, BtrcGpuTexelLayout* layout, BtrcGpuError* error) {
    if (handle == NULL || destination == NULL || destination->texture == NULL || layout == NULL || destination->width == 0u || destination->height == 0u || destination->depth == 0u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "reserving a texture upload needs the device, a non-empty region and a layout");
        return NULL;
    }
    uint64_t texel = front_region_texel_size(front_texture(destination->texture)->descriptor.format, destination->aspect, error);
    if (texel == 0u) {
        return NULL;
    }
    /* Rows 256 bytes apart in images on 512-byte boundaries copy straight
     * into a Direct3D 12 texture, and every backend takes that layout. */
    uint64_t rowBytes = texel * destination->width;
    bool aligned = 256u % texel == 0u;
    uint64_t pitch = aligned ? (rowBytes + 255u) / 256u * 256u : rowBytes;
    uint32_t rowsPerImage = destination->height + (aligned && (pitch * destination->height) % 512u != 0u ? 1u : 0u);
    uint64_t size = pitch * rowsPerImage * (destination->depth - 1u) + pitch * (destination->height - 1u) + rowBytes;
    void* bytes = btrc_gpu_upload_reserve(handle, size, 512u, span, error);
    if (bytes == NULL) { return NULL; }
    layout->offset = 0u;
    layout->bytesPerRow = (uint32_t)pitch;
    layout->rowsPerImage = rowsPerImage;
    return bytes;
}

bool btrc_gpu_upload_texture(BtrcGpuDevice* handle, const BtrcGpuTextureRegion* destination, const void* rows, uint64_t sourceBytesPerRow, uint64_t sourceBytesPerImage, BtrcGpuError* error) {
    if (rows == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a texture upload needs its rows"); }
    uint64_t texel = destination != NULL && destination->texture != NULL ? front_region_texel_size(front_texture(destination->texture)->descriptor.format, destination->aspect, error) : 0u;
    if (destination != NULL && destination->texture != NULL && texel == 0u) { return false; }
    uint64_t rowBytes = destination != NULL ? texel * destination->width : 0u;
    if (destination != NULL && (sourceBytesPerRow < rowBytes || (destination->depth > 1u && sourceBytesPerImage < sourceBytesPerRow * destination->height))) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "texture upload rows of %llu bytes do not hold %u texels", (unsigned long long)sourceBytesPerRow, (unsigned)destination->width);
    }
    BtrcGpuUploadSpan span;
    BtrcGpuTexelLayout layout;
    unsigned char* bytes = (unsigned char*)btrc_gpu_upload_reserve_texture(handle, destination, &span, &layout, error);
    if (bytes == NULL) { return false; }
    const unsigned char* source = (const unsigned char*)rows;
    uint64_t image = (uint64_t)layout.bytesPerRow * layout.rowsPerImage;
    for (uint32_t slice = 0u; slice < destination->depth; slice++) {
        for (uint32_t row = 0u; row < destination->height; row++) {
            memcpy(bytes + slice * image + (uint64_t)row * layout.bytesPerRow, source + slice * sourceBytesPerImage + row * sourceBytesPerRow, (size_t)rowBytes);
        }
    }
    return btrc_gpu_upload_commit_texture(handle, &span, &layout, destination, error);
}

void btrc_gpu_upload_cancel(BtrcGpuDevice* handle, const BtrcGpuUploadSpan* span) {
    FrontDevice* device = front_device(handle);
    if (device == NULL || span == NULL) { return; }
    front_upload_lock(device);
    FrontUploadPage* page = front_upload_find(device, span->buffer);
    if (page != NULL && span->offset <= page->size && page->size - span->offset >= span->size) {
        front_upload_close_span(page, span->offset, span->size);
    }
    front_upload_unlock(device);
}

bool btrc_gpu_upload_flush(BtrcGpuDevice* handle, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    if (device == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "flushing uploads needs the device"); }
    front_upload_lock(device);
    if (device->uploadCopyCount == 0u) {
        front_upload_unlock(device);
        return true;
    }
    if (device->uploadFlushCount == device->uploadFlushCapacity) {
        uint32_t capacity = device->uploadFlushCapacity == 0u ? 16u : device->uploadFlushCapacity * 2u;
        FrontUploadFlush* grown = (FrontUploadFlush*)realloc(device->uploadFlushes, capacity * sizeof *grown);
        if (grown == NULL) {
            front_upload_unlock(device);
            return front_out_of_memory(error);
        }
        device->uploadFlushes = grown;
        device->uploadFlushCapacity = capacity;
    }
    /* The flushing thread records every committed copy: committing threads
     * never touch a backend batch. A copy that fails to record drops the
     * flush; its pages come free once a later flush finishes. */
    uint32_t count = device->uploadCopyCount;
    device->uploadCopyCount = 0u;
    BtrcGpuBatch* batch = btrc_gpu_batch_begin(handle, error);
    bool recorded = batch != NULL;
    for (uint32_t index = 0u; recorded && index < count; index++) {
        const FrontUploadCopy* copy = &device->uploadCopies[index];
        if (copy->texture != NULL) {
            recorded = btrc_gpu_batch_copy_buffer_to_texture(batch, copy->source, &copy->layout, &copy->region, error);
        } else {
            recorded = btrc_gpu_batch_copy_buffer(batch, copy->source, copy->sourceOffset, copy->buffer, copy->bufferOffset, copy->size, error);
        }
    }
    if (!recorded) {
        for (uint32_t index = 0u; index < count; index++) {
            if (device->uploadCopies[index].buffer != NULL) {
                atomic_fetch_sub_explicit(&front_buffer(device->uploadCopies[index].buffer)->uploadPending, 1u, memory_order_release);
            }
        }
        if (batch != NULL) { btrc_gpu_batch_discard(batch); }
        front_upload_unlock(device);
        return false;
    }
    BtrcGpuFence* fence = front_batch_submit(batch, error);
    for (uint32_t index = 0u; index < count; index++) {
        if (device->uploadCopies[index].buffer != NULL) {
            atomic_fetch_sub_explicit(&front_buffer(device->uploadCopies[index].buffer)->uploadPending, 1u, memory_order_release);
        }
    }
    /* A batch that failed to submit never runs: its pages are free at once. */
    device->uploadFlushes[device->uploadFlushCount++] = (FrontUploadFlush){device->uploadNextFlush, fence};
    device->uploadNextFlush++;
    device->uploadStatistics.flushes++;
    front_upload_unlock(device);
    return fence != NULL;
}

void btrc_gpu_upload_statistics(BtrcGpuDevice* handle, BtrcGpuUploadStatistics* statistics) {
    FrontDevice* device = front_device(handle);
    if (statistics == NULL) { return; }
    if (device == NULL) {
        memset(statistics, 0, sizeof *statistics);
        return;
    }
    front_upload_lock(device);
    *statistics = device->uploadStatistics;
    front_upload_unlock(device);
}

/* Drops unflushed copies and frees the pages. The backend's device_close
 * waits for the GPU, and a destroyed buffer lives until its copies ran. */
static void front_upload_close(FrontDevice* device) {
    free(device->uploadCopies);
    device->uploadCopies = NULL;
    device->uploadCopyCount = 0u;
    device->uploadCopyCapacity = 0u;
    for (uint32_t index = 0u; index < device->uploadFlushCount; index++) { btrc_gpu_fence_destroy(device->uploadFlushes[index].fence); }
    free(device->uploadFlushes);
    device->uploadFlushes = NULL;
    device->uploadFlushCount = 0u;
    if (device->uploadCurrent != NULL) { front_upload_park(device, device->uploadCurrent); }
    device->uploadCurrent = NULL;
    while (device->uploadPages != NULL) {
        FrontUploadPage* page = device->uploadPages;
        device->uploadPages = page->next;
        front_buffer_release(page->buffer);
        free(page);
    }
}

/* ------------------------------------------------------------------ */
/* Surfaces                                                            */
/* ------------------------------------------------------------------ */

BtrcGpuSurface* btrc_gpu_surface_adopt(BtrcGpuDevice* handle, BtrcGpuSurface* backendSurface, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    FrontSurface* surface;
    if (device == NULL || backendSurface == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "adopting a GPU surface needs a device and a backend surface");
        return NULL;
    }
    surface = (FrontSurface*)calloc(1u, sizeof *surface);
    if (surface == NULL) {
        device->driver->surface_destroy(backendSurface);
        front_out_of_memory(error);
        return NULL;
    }
    surface->device = device;
    surface->backend = backendSurface;
    return (BtrcGpuSurface*)(void*)surface;
}

BtrcGpuSurface* btrc_gpu_surface_create(BtrcGpuDevice* handle, const BtrcGpuSurfaceSource* source, BtrcGpuError* error) {
    FrontDevice* device = front_device(handle);
    BtrcGpuSurface* backend;
    if (device == NULL || source == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "creating a GPU surface needs a device and a surface source");
        return NULL;
    }
    if (!front_in_range(source->kind, BTRC_GPU_SURFACE_METAL_LAYER, BTRC_GPU_SURFACE_COMPOSITION) || source->first == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU surface source of kind %u without its native object cannot be presented to", (unsigned)source->kind);
        return NULL;
    }
    if ((device->info.features & BTRC_GPU_FEATURE_RENDER) == 0u) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' cannot present to a surface", front_backend_name(device->driver->backend), device->info.name);
        return NULL;
    }
    backend = device->driver->surface_create(device->backend, source, error);
    if (backend == NULL) { return NULL; }
    return btrc_gpu_surface_adopt(handle, backend, error);
}

/* Retires the acquired frame. `release` hands a frame that was never
 * presented back to the backend. */
static void front_retire_frame(FrontSurface* surface, bool release) {
    if (surface->frameLive) {
        if (release) { surface->device->driver->surface_discard(surface->backend); }
        surface->frameLive = false;
        surface->frame->retired = true;
    }
}

bool btrc_gpu_surface_configure(BtrcGpuSurface* handle, const BtrcGpuSurfaceConfiguration* configuration, BtrcGpuError* error) {
    FrontSurface* surface = front_surface(handle);
    uint32_t limit;
    if (surface == NULL || configuration == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "configuring a GPU surface needs the surface and a configuration"); }
    limit = surface->device->info.maxTextureDimension2D;
    if (configuration->width == 0u || configuration->height == 0u || (limit != 0u && (configuration->width > limit || configuration->height > limit))) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU surface of %u x %u pixels cannot be configured; each edge must be between 1 and %u", (unsigned)configuration->width, (unsigned)configuration->height, (unsigned)limit);
    }
    if ((configuration->format != BTRC_GPU_FORMAT_UNDEFINED && (!front_format_valid(configuration->format) || front_format_is_depth(configuration->format))) || !front_in_range(configuration->presentMode, BTRC_GPU_PRESENT_VSYNC, BTRC_GPU_PRESENT_MAILBOX)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU surface configuration names format %u and present mode %u, which are not a color format and a present mode", (unsigned)configuration->format, (unsigned)configuration->presentMode);
    }
    if (configuration->colorSpace > BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU surface configuration names color space %u, which does not exist", (unsigned)configuration->colorSpace);
    }
    if (configuration->colorSpace != BTRC_GPU_COLOR_SPACE_DEFAULT && configuration->extendedRange) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU surface configuration names a color space and also sets extendedRange; the color space alone selects the range");
    }
    if (configuration->colorSpace > BTRC_GPU_COLOR_SPACE_SRGB && surface->device->driver->surface_capabilities == NULL) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend presents sRGB only; color space %u is unavailable", front_backend_name(surface->device->driver->backend), (unsigned)configuration->colorSpace);
    }
    if (configuration->transparent) {
        BtrcGpuSurfaceCapabilities capabilities;
        memset(&capabilities, 0, sizeof capabilities);
        if (surface->device->driver->surface_capabilities == NULL || !surface->device->driver->surface_capabilities(surface->backend, &capabilities, error) || capabilities.transparent == 0u) {
            return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s backend's surface here presents opaque frames only", front_backend_name(surface->device->driver->backend));
        }
    }
    front_retire_frame(surface, true);
    if (!surface->device->driver->surface_configure(surface->backend, configuration, error)) {
        surface->configured = false;
        return false;
    }
    surface->configured = true;
    surface->configuration = *configuration;
    return true;
}

bool btrc_gpu_surface_acquire(BtrcGpuSurface* handle, BtrcGpuSurfaceFrame* frame, BtrcGpuError* error) {
    FrontSurface* surface = front_surface(handle);
    BtrcGpuSurfaceFrame acquired;
    FrontTexture* texture;
    if (surface == NULL || frame == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "acquiring a GPU frame needs the surface and a frame record"); }
    if (!surface->configured) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU frame was acquired from a surface that is not configured"); }
    if (surface->frameLive) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GPU frame was acquired while the previous one is neither presented nor discarded"); }
    memset(&acquired, 0, sizeof acquired);
    if (!surface->device->driver->surface_acquire(surface->backend, &acquired, error)) { return false; }
    if (acquired.texture == NULL || acquired.width == 0u || acquired.height == 0u || !front_format_valid(acquired.format)) {
        surface->device->driver->surface_discard(surface->backend);
        return front_fail(error, BTRC_GPU_INTERNAL, "the %s backend acquired a frame without a texture, a size or a format", front_backend_name(surface->device->driver->backend));
    }
    texture = &surface->frames[surface->nextFrame];
    surface->nextFrame = (surface->nextFrame + 1u) % FRONT_SURFACE_FRAMES;
    memset(texture, 0, sizeof *texture);
    texture->device = surface->device;
    texture->backend = acquired.texture;
    texture->borrowed = true;
    texture->descriptor.dimension = BTRC_GPU_TEXTURE_2D;
    texture->descriptor.format = acquired.format;
    texture->descriptor.width = acquired.width;
    texture->descriptor.height = acquired.height;
    texture->descriptor.depthOrLayers = 1u;
    texture->descriptor.mipLevels = 1u;
    texture->descriptor.sampleCount = 1u;
    texture->descriptor.usage = BTRC_GPU_TEXTURE_RENDER_TARGET | (surface->configuration.readable ? (uint32_t)BTRC_GPU_TEXTURE_COPY_SOURCE : 0u);
    surface->frame = texture;
    surface->frameLive = true;
    *frame = acquired;
    frame->texture = (BtrcGpuTexture*)(void*)texture;
    return true;
}

bool btrc_gpu_surface_capabilities(BtrcGpuSurface* handle, BtrcGpuSurfaceCapabilities* capabilities, BtrcGpuError* error) {
    FrontSurface* surface = front_surface(handle);
    const uint32_t always = (1u << BTRC_GPU_COLOR_SPACE_DEFAULT) | (1u << BTRC_GPU_COLOR_SPACE_SRGB);
    if (surface == NULL || capabilities == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "reading a GPU surface's capabilities needs the surface and a record"); }
    memset(capabilities, 0, sizeof *capabilities);
    if (surface->device->driver->surface_capabilities != NULL && !surface->device->driver->surface_capabilities(surface->backend, capabilities, error)) { return false; }
    capabilities->colorSpaces |= always;
    capabilities->colorSpaces &= (1u << (BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16 + 1u)) - 1u;
    return true;
}

void btrc_gpu_surface_discard(BtrcGpuSurface* handle) {
    FrontSurface* surface = front_surface(handle);
    if (surface == NULL) { return; }
    front_retire_frame(surface, true);
}

void btrc_gpu_surface_destroy(BtrcGpuSurface* handle) {
    FrontSurface* surface = front_surface(handle);
    if (surface == NULL) { return; }
    front_retire_frame(surface, true);
    surface->device->driver->surface_destroy(surface->backend);
    free(surface);
}

BtrcGpuSurface* btrc_gpu_backend_surface(BtrcGpuSurface* handle, uint32_t backend) {
    FrontSurface* surface = front_surface(handle);
    return surface != NULL && surface->device->driver->backend == backend ? surface->backend : NULL;
}

/* The frame stops being usable here: a present is the last command that may
 * name it. */
bool btrc_gpu_batch_present(BtrcGpuBatch* handle, BtrcGpuSurface* surfaceHandle, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontSurface* surface = front_surface(surfaceHandle);
    if (!front_check_outside_pass(batch, "a present", error)) { return false; }
    if (surface == NULL || surface->device != batch->device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a present needs a surface of this GPU device"); }
    if (!surface->frameLive) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a present was recorded for a surface with no acquired frame"); }
    if (!batch->device->driver->batch_present(batch->backend, surface->backend, error)) { return false; }
    front_retire_frame(surface, false);
    return true;
}

bool btrc_gpu_batch_present_damaged(BtrcGpuBatch* handle, BtrcGpuSurface* surfaceHandle, const BtrcGpuDamageRect* rects, uint32_t rectCount, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    FrontSurface* surface = front_surface(surfaceHandle);
    if (!front_check_outside_pass(batch, "a present", error)) { return false; }
    if (surface == NULL || surface->device != batch->device) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a present needs a surface of this GPU device"); }
    if (!surface->frameLive) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a present was recorded for a surface with no acquired frame"); }
    if (rectCount > 0u && rects == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a damaged present needs its damage rectangle array"); }
    if (rectCount == 0u || batch->device->driver->batch_present_damaged == NULL) {
        if (!batch->device->driver->batch_present(batch->backend, surface->backend, error)) { return false; }
        front_retire_frame(surface, false);
        return true;
    }
    uint32_t frameWidth = surface->frame->descriptor.width;
    uint32_t frameHeight = surface->frame->descriptor.height;
    BtrcGpuDamageRect clamped[BTRC_GPU_MAX_DAMAGE_RECTS];
    uint32_t clampedCount = 0u;
    bool overflow = false;
    uint32_t minX = frameWidth;
    uint32_t minY = frameHeight;
    uint32_t maxX = 0u;
    uint32_t maxY = 0u;
    for (uint32_t index = 0u; index < rectCount; index++) {
        uint32_t x = rects[index].x;
        uint32_t y = rects[index].y;
        uint32_t w = rects[index].width;
        uint32_t h = rects[index].height;
        if (w == 0u || h == 0u || x >= frameWidth || y >= frameHeight) { continue; }
        if (w > frameWidth - x) { w = frameWidth - x; }
        if (h > frameHeight - y) { h = frameHeight - y; }
        if (x < minX) { minX = x; }
        if (y < minY) { minY = y; }
        if (x + w > maxX) { maxX = x + w; }
        if (y + h > maxY) { maxY = y + h; }
        if (clampedCount < BTRC_GPU_MAX_DAMAGE_RECTS) {
            clamped[clampedCount++] = (BtrcGpuDamageRect){x, y, w, h};
        } else {
            overflow = true;
        }
    }
    if (overflow) {
        clamped[0] = (BtrcGpuDamageRect){minX, minY, maxX - minX, maxY - minY};
        clampedCount = 1u;
    }
    bool full = clampedCount == 0u || (clampedCount == 1u && clamped[0].x == 0u && clamped[0].y == 0u && clamped[0].width == frameWidth && clamped[0].height == frameHeight);
    bool presented = full
        ? batch->device->driver->batch_present(batch->backend, surface->backend, error)
        : batch->device->driver->batch_present_damaged(batch->backend, surface->backend, clamped, clampedCount, error);
    if (!presented) { return false; }
    front_retire_frame(surface, false);
    return true;
}

/* ------------------------------------------------------------------ */
/* Vendor GEMM                                                         */
/* ------------------------------------------------------------------ */

/* Checks one operand and reports the byte range all its matrices span. */
static bool front_check_blas_operand(const FrontBatch* batch, const BtrcGpuBlasOperand* operand, const char* role, uint64_t elementSize, uint32_t batchCount, uint64_t* span, BtrcGpuError* error) {
    const FrontBuffer* buffer = front_buffer(operand->buffer);
    uint64_t matrix;
    if (buffer == NULL || buffer->device != batch->device || (buffer->usage & BTRC_GPU_BUFFER_STORAGE) == 0u) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "matrix %s of a GEMM needs a buffer of this GPU device with storage usage", role);
    }
    if (operand->rows == 0u || operand->columns == 0u || operand->rowStride < operand->columns) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "matrix %s of a GEMM is %u x %u with a row stride of %u elements, which is not a matrix", role, (unsigned)operand->rows, (unsigned)operand->columns, (unsigned)operand->rowStride);
    }
    matrix = ((uint64_t)(operand->rows - 1u) * operand->rowStride + operand->columns) * elementSize;
    if (batchCount > 1u && operand->batchStride < matrix) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "matrix %s of a batched GEMM has a batch stride smaller than one matrix", role); }
    *span = (uint64_t)(batchCount - 1u) * operand->batchStride + matrix;
    if ((operand->offset % elementSize) != 0u || !front_range_fits(operand->offset, *span, buffer->size)) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "matrix %s of a GEMM spans %llu bytes at byte %llu of a buffer that holds %llu", role, (unsigned long long)*span, (unsigned long long)operand->offset, (unsigned long long)buffer->size);
    }
    return true;
}

bool btrc_gpu_blas_gemm(BtrcGpuBatch* handle, const BtrcGpuBlasGemm* gemm, BtrcGpuError* error) {
    FrontBatch* batch = front_batch(handle);
    BtrcGpuBlasGemm forwarded;
    uint64_t elementSize;
    uint64_t spanA;
    uint64_t spanB;
    uint64_t spanC;
    uint32_t rowsA;
    uint32_t columnsA;
    uint32_t rowsB;
    uint32_t columnsB;
    if (!front_check_outside_pass(batch, "a GEMM", error)) { return false; }
    if (gemm == NULL) { return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GEMM needs its operands"); }
    if (batch->device->driver->blas_gemm == NULL || (batch->device->info.features & BTRC_GPU_FEATURE_BLAS) == 0u) {
        return front_fail(error, BTRC_GPU_UNSUPPORTED, "the %s device '%.60s' has no vendor GEMM", front_backend_name(batch->device->driver->backend), batch->device->info.name);
    }
    if (!front_in_range(gemm->type, BTRC_GPU_BLAS_FLOAT, BTRC_GPU_BLAS_BFLOAT16) || gemm->batchCount == 0u) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GEMM names element type %u and %u multiplications, which is not a multiplication", (unsigned)gemm->type, (unsigned)gemm->batchCount);
    }
    elementSize = gemm->type == BTRC_GPU_BLAS_FLOAT ? 4u : 2u;
    if (!front_check_blas_operand(batch, &gemm->a, "a", elementSize, gemm->batchCount, &spanA, error) || !front_check_blas_operand(batch, &gemm->b, "b", elementSize, gemm->batchCount, &spanB, error) || !front_check_blas_operand(batch, &gemm->c, "c", elementSize, gemm->batchCount, &spanC, error)) { return false; }
    rowsA = gemm->a.transpose ? gemm->a.columns : gemm->a.rows;
    columnsA = gemm->a.transpose ? gemm->a.rows : gemm->a.columns;
    rowsB = gemm->b.transpose ? gemm->b.columns : gemm->b.rows;
    columnsB = gemm->b.transpose ? gemm->b.rows : gemm->b.columns;
    if (gemm->c.transpose || columnsA != rowsB || gemm->c.rows != rowsA || gemm->c.columns != columnsB) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "a GEMM multiplies %u x %u by %u x %u into %u x %u, which does not conform", (unsigned)rowsA, (unsigned)columnsA, (unsigned)rowsB, (unsigned)columnsB, (unsigned)gemm->c.rows, (unsigned)gemm->c.columns);
    }
    if (front_buffer(gemm->c.buffer)->readOnly || (gemm->c.buffer == gemm->a.buffer && front_ranges_overlap(gemm->c.offset, spanC, gemm->a.offset, spanA)) || (gemm->c.buffer == gemm->b.buffer && front_ranges_overlap(gemm->c.offset, spanC, gemm->b.offset, spanB))) {
        return front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "the result of a GEMM overlaps one of its inputs or is a read-only mapped file");
    }
    forwarded = *gemm;
    forwarded.a.buffer = front_buffer(gemm->a.buffer)->backend;
    forwarded.b.buffer = front_buffer(gemm->b.buffer)->backend;
    forwarded.c.buffer = front_buffer(gemm->c.buffer)->backend;
    bool multiplied = batch->device->driver->blas_gemm(batch->backend, &forwarded, error);
    if (multiplied) { front_batch_note_buffer_write(batch, front_buffer(gemm->c.buffer)); }
    return multiplied;
}


/* ------------------------------------------------------------------ */
/* Runtime GPU stage-chain fusion and CPU fallback (ABI v3)           */
/* ------------------------------------------------------------------ */

static uint32_t front_align16(uint32_t v) {
    return (v + 15u) & ~15u;
}

static bool front_build_fused_descriptor(
    uint32_t stageCount,
    const BtrcGpuShaderDescriptor** stages,
    uint32_t dispatchShape,
    uint32_t elementByteSize,
    BtrcGpuFusedDescriptor* out,
    BtrcGpuError* error) {
    uint32_t uOffset = BTRC_GPU_DISPATCH_HEADER_SIZE;
    uint32_t rSlot = 3u; /* 0 = uniform, 1 = source, 2 = dest, 3..15 = aux */
    if (stageCount == 0u || stageCount > BTRC_GPU_MAX_FUSED_STAGES || stages == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "fused stage chain requires 1..%u stages", (unsigned)BTRC_GPU_MAX_FUSED_STAGES);
        return false;
    }
    memset(out, 0, sizeof *out);
    out->stageCount = stageCount;
    out->stages = stages;
    out->dispatchShape = dispatchShape;
    out->elementByteSize = elementByteSize > 0u ? elementByteSize : 16u;
    for (uint32_t i = 0u; i < stageCount; i++) {
        const BtrcGpuShaderDescriptor* st = stages[i];
        if (st == NULL || st->abi != BTRC_GPU_DRIVER_ABI) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "stage %u has an invalid or mismatched shader descriptor", (unsigned)i);
            return false;
        }
        out->uniformOffsets[i] = uOffset;
        if (st->uniformSize > 0u) {
            uOffset += front_align16(st->uniformSize);
        }
        out->resourceBases[i] = rSlot;
        if (rSlot + st->bindingCount > BTRC_GPU_MAX_BINDING_SLOTS) {
            front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "fused segment exceeds %u GPU binding slots", (unsigned)BTRC_GPU_MAX_BINDING_SLOTS);
            return false;
        }
        rSlot += st->bindingCount;
    }
    out->totalUniformSize = uOffset;
    out->totalResourceCount = rSlot;
    return true;
}

static FrontFusedEntry* front_fused_cache_get_or_create(
    FrontDevice* device,
    const BtrcGpuFusedDescriptor* desc,
    BtrcGpuError* error) {
    for (uint32_t i = 0u; i < device->fusedCount; i++) {
        FrontFusedEntry* e = &device->fused[i];
        if (e->stageCount == desc->stageCount &&
            e->dispatchShape == desc->dispatchShape &&
            e->elementByteSize == desc->elementByteSize &&
            memcmp(e->stages, desc->stages, desc->stageCount * sizeof(const BtrcGpuShaderDescriptor*)) == 0) {
            return e;
        }
    }
    if (device->driver->fused_pipeline_create == NULL) {
        front_fail(error, BTRC_GPU_UNSUPPORTED, "GPU backend '%s' does not implement fused stage pipelines", device->driver->name);
        return NULL;
    }
    BtrcGpuPipeline* pipe = device->driver->fused_pipeline_create(device->backend, desc, error);
    if (pipe == NULL) {
        return NULL;
    }
    uint32_t slot = 0u;
    if (device->fusedCount < FRONT_FUSED_CACHE_MAX) {
        slot = device->fusedCount++;
    } else {
        slot = device->fusedEvictCursor % FRONT_FUSED_CACHE_MAX;
        device->fusedEvictCursor = (device->fusedEvictCursor + 1u) % FRONT_FUSED_CACHE_MAX;
        if (device->fused[slot].pipeline != NULL) {
            device->driver->pipeline_destroy(device->fused[slot].pipeline);
        }
    }
    FrontFusedEntry* entry = &device->fused[slot];
    memset(entry, 0, sizeof *entry);
    entry->stageCount = desc->stageCount;
    entry->dispatchShape = desc->dispatchShape;
    entry->elementByteSize = desc->elementByteSize;
    memcpy(entry->stages, desc->stages, desc->stageCount * sizeof(const BtrcGpuShaderDescriptor*));
    entry->descriptor = *desc;
    entry->descriptor.stages = entry->stages;
    entry->pipeline = pipe;
    return entry;
}

bool btrc_gpu_batch_dispatch_fused( BtrcGpuBatch* batchHandle, uint32_t stageCount, const BtrcGpuShaderDescriptor** stages, const BtrcGpuArguments* stageArgs, BtrcGpuTexture* sourceTex, BtrcGpuTexture* destTex, BtrcGpuBuffer* sourceBuf, BtrcGpuBuffer* destBuf, uint32_t widthOrCount, uint32_t height, uint32_t elementByteSize, BtrcGpuError* error) {
    FrontBatch* batch = (FrontBatch*)batchHandle;
    if (batch == NULL || batch->device == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "fused dispatch requires a live GPU command batch");
        return false;
    }
    uint32_t shape = (sourceTex != NULL || destTex != NULL) ? BTRC_GPU_DISPATCH_PIXELS : BTRC_GPU_DISPATCH_ELEMENTS;
    BtrcGpuFusedDescriptor desc;
    if (!front_build_fused_descriptor(stageCount, stages, shape, elementByteSize, &desc, error)) {
        return false;
    }
    FrontFusedEntry* cached = front_fused_cache_get_or_create(batch->device, &desc, error);
    if (cached == NULL) {
        return false;
    }

    uint8_t* uniforms = (uint8_t*)calloc(1u, desc.totalUniformSize);
    if (uniforms == NULL) {
        front_fail(error, BTRC_GPU_OUT_OF_MEMORY, "out of memory allocating fused stage uniform block");
        return false;
    }
    uint32_t header[4] = {widthOrCount, shape == BTRC_GPU_DISPATCH_PIXELS ? height : 1u, 1u, 0u};
    memcpy(uniforms, header, sizeof header);

    BtrcGpuBoundResource mergedResources[BTRC_GPU_MAX_BINDING_SLOTS];
    uint32_t resCount = 0u;
    memset(mergedResources, 0, sizeof mergedResources);

    /* Slot 1 = source, Slot 2 = destination */
    if (shape == BTRC_GPU_DISPATCH_PIXELS) {
        if (sourceTex != NULL) {
            mergedResources[resCount].slot = 1u;
            mergedResources[resCount].stage = BTRC_GPU_STAGE_COMPUTE;
            mergedResources[resCount].texture = ((FrontTexture*)sourceTex)->backend;
            resCount++;
        }
        if (destTex != NULL) {
            mergedResources[resCount].slot = 2u;
            mergedResources[resCount].stage = BTRC_GPU_STAGE_COMPUTE;
            mergedResources[resCount].texture = ((FrontTexture*)destTex)->backend;
            resCount++;
        }
    } else {
        if (sourceBuf != NULL) {
            mergedResources[resCount].slot = 1u;
            mergedResources[resCount].stage = BTRC_GPU_STAGE_COMPUTE;
            mergedResources[resCount].buffer = ((FrontBuffer*)sourceBuf)->backend;
            resCount++;
        }
        if (destBuf != NULL) {
            mergedResources[resCount].slot = 2u;
            mergedResources[resCount].stage = BTRC_GPU_STAGE_COMPUTE;
            mergedResources[resCount].buffer = ((FrontBuffer*)destBuf)->backend;
            resCount++;
        }
    }

    for (uint32_t i = 0u; i < stageCount; i++) {
        if (stageArgs != NULL) {
            const BtrcGpuArguments* a = &stageArgs[i];
            if (a->uniforms[0] != NULL && stages[i]->uniformSize > 0u && desc.uniformOffsets[i] + stages[i]->uniformSize <= desc.totalUniformSize) {
                memcpy(uniforms + desc.uniformOffsets[i], a->uniforms[0], stages[i]->uniformSize);
            }
            for (uint32_t r = 0u; r < a->resourceCount && resCount < BTRC_GPU_MAX_BINDING_SLOTS; r++) {
                BtrcGpuBoundResource br = a->resources[r];
                br.slot = desc.resourceBases[i] + (br.slot > 0u ? (br.slot - 1u) : 0u);
                br.stage = BTRC_GPU_STAGE_COMPUTE;
                if (br.buffer != NULL) { br.buffer = ((FrontBuffer*)br.buffer)->backend; }
                if (br.texture != NULL) { br.texture = ((FrontTexture*)br.texture)->backend; }
                if (br.sampler != NULL) { br.sampler = ((FrontSampler*)br.sampler)->backend; }
                mergedResources[resCount++] = br;
            }
        }
    }

    BtrcGpuArguments mergedArgs;
    memset(&mergedArgs, 0, sizeof mergedArgs);
    mergedArgs.uniforms[0] = uniforms;
    mergedArgs.resources = mergedResources;
    mergedArgs.resourceCount = resCount;

    uint32_t gx = shape == BTRC_GPU_DISPATCH_PIXELS ? ((widthOrCount + 7u) / 8u) : ((widthOrCount + 63u) / 64u);
    uint32_t gy = shape == BTRC_GPU_DISPATCH_PIXELS ? ((height + 7u) / 8u) : 1u;
    if (gx == 0u) { gx = 1u; }
    if (gy == 0u) { gy = 1u; }
    bool ok = batch->device->driver->batch_dispatch(batch->backend, cached->pipeline, &mergedArgs, gx, gy, 1u, error);
    if (ok) {
        if (destBuf != NULL) { front_batch_note_buffer_write(batch, front_buffer(destBuf)); }
        for (uint32_t i = 0u; i < stageCount && stageArgs != NULL; i++) {
            const BtrcGpuArguments* a = &stageArgs[i];
            for (uint32_t r = 0u; r < a->resourceCount; r++) {
                const BtrcGpuBoundResource* br = &a->resources[r];
                if (br->buffer == NULL) { continue; }
                const BtrcGpuBindingDescriptor* binding = front_find_binding(stages[i], br->slot);
                if (binding != NULL && binding->access != BTRC_GPU_ACCESS_READ) {
                    front_batch_note_buffer_write(batch, front_buffer(br->buffer));
                }
            }
        }
    }
    free(uniforms);
    return ok;
}

bool btrc_gpu_stage_chain_execute_cpu_float4( uint32_t stageCount, const BtrcGpuShaderDescriptor** stages, const BtrcGpuArguments* stageArgs, const float* srcPixels, float* dstPixels, uint32_t width, uint32_t height, BtrcGpuError* error) {
    if (srcPixels == NULL || dstPixels == NULL) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "CPU stage chain requires non-null source and destination pixel arrays");
        return false;
    }
    for (uint32_t i = 0u; i < stageCount; i++) {
        if (stages == NULL || stages[i] == NULL || stages[i]->cpuEval == NULL) {
            front_fail(error, BTRC_GPU_UNSUPPORTED, "stage %u does not provide a CPU evaluator", (unsigned)i);
            return false;
        }
    }
    for (uint32_t y = 0u; y < height; y++) {
        for (uint32_t x = 0u; x < width; x++) {
            size_t idx = ((size_t)y * (size_t)width + (size_t)x) * 4u;
            float color[4];
            color[0] = srcPixels[idx + 0u];
            color[1] = srcPixels[idx + 1u];
            color[2] = srcPixels[idx + 2u];
            color[3] = srcPixels[idx + 3u];
            for (uint32_t s = 0u; s < stageCount; s++) {
                unsigned char ubuf[512];
                const void* uBytes = stageArgs != NULL ? stageArgs[s].uniforms[0] : NULL;
                uint32_t usz = stages[s]->uniformSize;
                if (usz >= 16u && usz <= sizeof ubuf) {
                    if (uBytes != NULL) { memcpy(ubuf, uBytes, usz); } else { memset(ubuf, 0, usz); }
                    uint32_t dhdr[4] = { width, height, 1u, 0u };
                    memcpy(ubuf, dhdr, sizeof dhdr);
                    uBytes = ubuf;
                }
                const BtrcGpuBoundResource* res = stageArgs != NULL ? stageArgs[s].resources : NULL;
                uint32_t resN = stageArgs != NULL ? stageArgs[s].resourceCount : 0u;
                stages[s]->cpuEval(x, y, color, uBytes, res, resN);
            }
            dstPixels[idx + 0u] = color[0];
            dstPixels[idx + 1u] = color[1];
            dstPixels[idx + 2u] = color[2];
            dstPixels[idx + 3u] = color[3];
        }
    }
    return true;
}

bool btrc_gpu_stage_chain_execute_cpu_elements( uint32_t stageCount, const BtrcGpuShaderDescriptor** stages, const BtrcGpuArguments* stageArgs, const void* srcData, void* dstData, uint32_t count, uint32_t elementByteSize, BtrcGpuError* error) {
    if (srcData == NULL || dstData == NULL || elementByteSize == 0u || elementByteSize > 256u) {
        front_fail(error, BTRC_GPU_INVALID_ARGUMENT, "CPU element stage chain requires valid buffers and 1..256 byte elements");
        return false;
    }
    for (uint32_t i = 0u; i < stageCount; i++) {
        if (stages == NULL || stages[i] == NULL || stages[i]->cpuEval == NULL) {
            front_fail(error, BTRC_GPU_UNSUPPORTED, "stage %u does not provide a CPU evaluator", (unsigned)i);
            return false;
        }
    }
    const uint8_t* srcBytes = (const uint8_t*)srcData;
    uint8_t* dstBytes = (uint8_t*)dstData;
    uint8_t elemBuf[256];
    for (uint32_t i = 0u; i < count; i++) {
        memcpy(elemBuf, srcBytes + (size_t)i * (size_t)elementByteSize, elementByteSize);
        for (uint32_t s = 0u; s < stageCount; s++) {
            unsigned char ubuf[512];
            const void* uBytes = stageArgs != NULL ? stageArgs[s].uniforms[0] : NULL;
            uint32_t usz = stages[s]->uniformSize;
            if (usz >= 16u && usz <= sizeof ubuf) {
                if (uBytes != NULL) { memcpy(ubuf, uBytes, usz); } else { memset(ubuf, 0, usz); }
                uint32_t dhdr[4] = { count, 1u, 1u, 0u };
                memcpy(ubuf, dhdr, sizeof dhdr);
                uBytes = ubuf;
            }
            const BtrcGpuBoundResource* res = stageArgs != NULL ? stageArgs[s].resources : NULL;
            uint32_t resN = stageArgs != NULL ? stageArgs[s].resourceCount : 0u;
            stages[s]->cpuEval(i, 0u, elemBuf, uBytes, res, resN);
        }
        memcpy(dstBytes + (size_t)i * (size_t)elementByteSize, elemBuf, elementByteSize);
    }
    return true;
}
