/* The Vulkan backend of the btrc GPU driver.
 *
 * One translation unit: this file and the private headers beside it, which
 * it includes in order (VulkanApi.h, VulkanBatch.h, VulkanSurface.h). It
 * exports `btrc_gpu_vulkan_driver`, the table of
 * src/runtime/gpu/btrc_gpu_driver.h, and consumes SPIR-V payloads. Every
 * descriptor set layout, vertex layout and render pass is built from the
 * shader and pipeline descriptors; nothing is reflected from the SPIR-V.
 *
 * Loading. Nothing here is linked against Vulkan. `available` opens the
 * system's loader (`libvulkan.so.1`, `libvulkan.so` on Android,
 * `vulkan-1.dll`) and creates one instance for the process.
 *
 * Storage modes (BtrcGpuStorageMode):
 *
 *   DEVICE    device-local memory; no host address.
 *   SHARED    on unified memory, one host-visible allocation the shaders
 *             bind directly. On a discrete GPU, a device-local buffer and a
 *             mapped host mirror: `buffer_did_modify` records a dirty range,
 *             which `batch_submit` copies to the device before the batch's
 *             commands, and a buffer the batch wrote is copied back to the
 *             mirror after them, so the host reads it once the fence signals.
 *   UPLOAD    host-visible, coherent memory, mapped for the buffer's life.
 *   READBACK  the same, with cached memory preferred.
 *
 * The staging ring. Uniform block images are copied, when a command is
 * recorded, into mapped host-visible chunks the device recycles: a batch
 * takes chunks from the device's free list and returns them when its work
 * completes.
 *
 * Barriers. A batch records commands and encodes them at `batch_submit`.
 * Encoding walks the list in order with the device's record of every
 * buffer's last access and every texture subresource's layout and last
 * access, and puts the pipeline barrier a conflicting access needs before
 * the command that makes it. Two reads in a row need none. The uses of a
 * whole render pass are settled before the pass begins.
 *
 * Render pipelines. Vulkan 1.2 builds a graphics pipeline against a render
 * pass, and passes that resolve different color targets are incompatible,
 * so a render pipeline keeps one VkPipeline per resolve mask it is drawn
 * with: the likely one at creation, any other when a batch first needs it.
 *
 * Waiting. Each submission signals the next value of one timeline semaphore.
 * A fence is that value: `fence_wait` is `vkWaitSemaphores` with the caller's
 * time limit, and a timeout is reported as pending, never as failure.
 *
 * Lifetime. Destroying an object a batch still uses defers the release until
 * that batch's work completes (or the batch is discarded).
 *
 * Threads. A device is externally synchronized. Fence state and wait and
 * `device_wait_idle` touch only the timeline semaphore and atomics.
 *
 * Environment, for tests: BTRC_VULKAN_LOADER (a directory holding the loader),
 * BTRC_GPU_VULKAN_VALIDATION=1 (enable the validation layer when installed),
 * BTRC_GPU_VULKAN_MIRROR_SHARED=1 (use the discrete-GPU form of SHARED
 * buffers on any device).
 *
 * Strict C11; compiles with -pedantic-errors -Wall -Wextra -Werror.
 */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "VulkanApi.h"

#include <float.h>
#include <stdarg.h>
#include <stdatomic.h>
#if !defined(_WIN32)
#include <time.h>
#endif
#if defined(__linux__) && !defined(__ANDROID__)
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include "../../../runtime/gpu/btrc_gpu_cache.h"
#include "../../../runtime/gpu/btrc_gpu_driver.h"
#include "../../../runtime/gpu/btrc_gpu_spirv_fuse.h"
#include "../../../runtime/gpu/gpu_telemetry_bridge.h"
static uint32_t bvk_push_limit(void* physical) {
    VkPhysicalDevicePushDescriptorPropertiesKHR push = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PUSH_DESCRIPTOR_PROPERTIES_KHR,
    };
    VkPhysicalDeviceProperties2 properties = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2,
        .pNext = &push,
    };
    bvk.GetPhysicalDeviceProperties2(physical, &properties);
    return push.maxPushDescriptors;
}

#define bvk_hash_bytes btrc_gpu_cache_fnv1a64
#define bvk_hash_string btrc_gpu_cache_fnv1a64_str
#include "VulkanPolicy.generated.h"
#undef bvk_hash_string
#undef bvk_hash_bytes

_Static_assert(sizeof(BvkViewKey) == 2u * sizeof(uint32_t), "attachment keys must not contain padding");
_Static_assert(VK_FORMAT_UNDEFINED == 0 && BTRC_GPU_NO_LENGTH == UINT32_MAX, "Vulkan pass and binding sentinels changed");
_Static_assert(VK_SAMPLE_COUNT_2_BIT == 2 && VK_SAMPLE_COUNT_4_BIT == 4 && VK_SAMPLE_COUNT_8_BIT == 8,
    "Vulkan sample count flags must encode their sample counts");
_Static_assert(_Alignof(BtrcGpuShaderDescriptor) >= _Alignof(BtrcGpuBindingDescriptor),
    "fused bindings must be aligned after their shader descriptor");

/* ------------------------------------------------------------------ */
/* Records                                                             */
/* ------------------------------------------------------------------ */

#define BVK_WRITE_ACCESS (VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT)
/* Bytes of one staging ring chunk; a larger uniform block gets its own. */
#define BVK_CHUNK_SIZE (256u * 1024u)
#define BVK_POOL_SETS 256u
/* Batches whose timestamps can be outstanding at once: two queries each. */
#define BVK_QUERY_SLOTS 256u
/* Retired batch records and fence records kept for reuse. */
#define BVK_RECORD_POOL 32u
/* Framebuffers kept for reuse, one per attachment set. */
#define BVK_FRAMEBUFFER_CACHE 64u
/* 4-way set-associative descriptor set cache for non-push stages. */
#define BVK_DESCRIPTOR_BUCKETS 64u
#define BVK_DESCRIPTOR_WAYS 4u
#define BVK_DESCRIPTOR_CACHE (BVK_DESCRIPTOR_BUCKETS * BVK_DESCRIPTOR_WAYS)

/* Committed synchronization state of a buffer, and of one texture subresource.
 *
 * A prior write stays in `writeStages` / `writeAccess` across read-only
 * commands until a later write supersedes it, so every distinct consumer stage
 * and access (for example COMPUTE_SHADER and DRAW_INDIRECT, or VERTEX_INPUT
 * attribute and index reads) gets a RAW dependency and visibility. `waitStages`
 * accumulates every stage since the previous barrier that a future write (or
 * layout transition) must wait for. `visibleStages` / `visibleAccess` record
 * read (stage, access) pairs already synchronized with the current write; every
 * read access bit used by this driver either belongs to one stage or is the
 * sole read access bit of its stages, so the pair of bitmasks is exact. */
typedef struct BvkUse {
    VkPipelineStageFlags writeStages;
    VkAccessFlags writeAccess;
    VkPipelineStageFlags waitStages;
    VkPipelineStageFlags visibleStages;
    VkAccessFlags visibleAccess;
} BvkUse;

typedef struct BvkImageUse {
    VkImageLayout layout;
    /* Stage(s) and write access of the last write or read-only layout
     * transition; writeAccess is 0 after a read-only layout transition whose
     * writes are already available once syncStages begins. */
    VkPipelineStageFlags syncStages;
    VkAccessFlags writeAccess;
    VkPipelineStageFlags waitStages;
    VkPipelineStageFlags visibleStages;
    VkAccessFlags visibleAccess;
} BvkImageUse;

typedef struct BvkChunk {
    struct BvkChunk* next;
    uint64_t id;
    VkBuffer buffer;
    VkDeviceMemory memory;
    uint64_t memorySize;
    uint8_t* bytes;
    VkDeviceSize size;
    VkDeviceSize used;
} BvkChunk;

typedef struct BvkPass {
    BvkPassKey key;
    VkRenderPass pass;
} BvkPass;
_Static_assert(offsetof(BvkPass, key) == 0, "render pass keys must lead cache entries");

/* A framebuffer made for one render pass and attachment set, kept until a
 * texture it attaches is freed. `lastValue` is the latest submission that
 * used it, so a full cache evicts only one the GPU is done with. */
typedef struct BvkFramebuffer {
    VkFramebuffer framebuffer;
    VkRenderPass pass;
    VkImageView views[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
    uint32_t viewCount;
    uint32_t width;
    uint32_t height;
    uint64_t lastValue;
} BvkFramebuffer;

/* A command pool with its one primary command buffer. Resetting the pool
 * returns the buffer to the initial state, so the pair is reused whole. */
typedef struct BvkCommandSet {
    VkCommandPool pool;
    VkCommandBuffer buffer;
} BvkCommandSet;

struct BvkEncoder;

typedef struct BvkDescriptorBindingKey {
    uint32_t slot;
    uint32_t kind;
    uint64_t primary;   /* object or chunk id */
    uint64_t secondary; /* sampler id, or buffer offset when non-dynamic */
    uint64_t range;     /* buffer byte range, or 0 for image/sampler */
} BvkDescriptorBindingKey;

typedef struct BvkDescriptorEntry {
    uint64_t hash;
    VkDescriptorSetLayout layout;
    uint64_t layoutId;
    uint32_t stage;
    uint32_t bindingCount;
    BvkDescriptorBindingKey bindings[BTRC_GPU_MAX_BINDING_SLOTS];
    VkDescriptorSet set;
    uint64_t lastValue;
    bool used;
} BvkDescriptorEntry;

/* Per-submission VkFence for Vulkan 1.1 devices without timeline semaphores.
 * Reference-counted so fence_wait / fence_state / device_wait_idle can wait
 * without holding the device lock while batches retire on the device thread.
 * Completed fences return to device->freeSyncs so steady submits reuse them. */
typedef struct BvkSync {
    atomic_uint refs;
    VkFence fence;
    uint64_t value;
    bool submitted;
    struct BvkSync* nextFree;
} BvkSync;

struct BtrcGpuDevice {
    BvkDeviceApi vk;
    VkPhysicalDevice physical;
    VkDevice device;
    VkQueue queue;
    uint32_t queueFamily;
    BtrcGpuDeviceInfo info;
    VkPhysicalDeviceMemoryProperties memory;
    VkPhysicalDeviceLimits limits;
    bool mirrorShared;      /* SHARED buffers keep a host mirror */
    bool multiDrawIndirect;
    bool independentBlend;
    bool anisotropy;
    bool occlusionQueryPrecise;
    bool cubeArray;
    bool swapchains;        /* VK_KHR_swapchain is enabled */
    bool incrementalPresent; /* VK_KHR_incremental_present is enabled */
    bool dmabuf;            /* DMA-BUF images can be imported (texture_import_dmabuf) */
    bool dmabufExport;      /* DMA-BUF images can be exported (texture_create_shared) */
    bool foreignQueue;      /* VK_EXT_queue_family_foreign is enabled */
    bool drmModifiers;      /* VK_EXT_image_drm_format_modifier is enabled */
    bool pushDescriptors;   /* VK_KHR_push_descriptor is active with >= 16 slots */
    bool isVulkan12;        /* instance and physical device run Vulkan 1.2+ */
    bool preserveFloat32;   /* shaderSignedZeroInfNanPreserveFloat32 is active */
    VkShaderStageFlags hideConstDivStages; /* Apple/MoltenVK stages needing broadcast_first on const int div */
    bool hasTimeline;       /* timeline semaphores (1.2 core or KHR) are active */
    bool closing;           /* true inside bvk_device_close: do not pool syncs */
    uint64_t nextObjectId;  /* monotonic id for objects and staging chunks */
    VkDeviceSize hostPointerAlignment; /* zero without VK_EXT_external_memory_host */
    VkPipelineCache pipelineCache;
    char pipelineCachePath[1024];
    atomic_bool pipelineCacheDirty;
    VkSampler defaultSampler;
    /* One timeline semaphore when `hasTimeline` is true: submission N signals value N. */
    VkSemaphore timeline;
    atomic_uint_fast64_t submitted;
    atomic_uint_fast64_t completed;
    atomic_uint_fast64_t allocatedBytes;
    atomic_bool lost;
#if defined(_WIN32)
    CRITICAL_SECTION fenceLock;
#else
    pthread_mutex_t fenceLock;
#endif
    bool fenceLockReady;
    BvkSync* lastSync;      /* latest submitted BvkSync when !hasTimeline */
    BvkSync* freeSyncs;     /* pooled VkFence records when !hasTimeline */
    uint32_t freeSyncCount;
    BvkPass* passes;
    uint32_t passCount;
    uint32_t passCapacity;
    BvkChunk* freeChunks;
    VkDescriptorPool cacheDescriptorPool;
    BvkDescriptorEntry* descriptorCache;
    VkDescriptorPool* freeDescriptorPools;
    uint32_t freeDescriptorPoolCount;
    uint32_t freeDescriptorPoolCapacity;
    BvkCommandSet* freeCommandSets;
    uint32_t freeCommandSetCount;
    uint32_t freeCommandSetCapacity;
    /* Retired batch records, kept with their arrays' capacity. Device thread. */
    BtrcGpuBatch* freeBatches;
    uint32_t freeBatchCount;
    /* Fence records for reuse. Guarded by fenceLock: any thread destroys. */
    BtrcGpuFence* freeFences;
    uint32_t freeFenceCount;
    /* The encoder's scratch arrays, kept across submissions. */
    struct BvkEncoder* encoder;
    BvkFramebuffer framebuffers[BVK_FRAMEBUFFER_CACHE];
    uint32_t framebufferCount;
    /* GPU timestamps: slot s owns queries 2s (start) and 2s+1 (end). A slot's
     * generation changes on reuse. This prevents an early fence read from
     * mistaking another batch's timestamps for its own. */
    VkQueryPool timestamps;
    double timestampPeriod;
    uint64_t timestampMask;
    uint32_t queryFree[BVK_QUERY_SLOTS];
    uint32_t queryFreeCount;
    atomic_uint_fast64_t queryGeneration[BVK_QUERY_SLOTS];
    /* The end timestamp of the last retired batch, masked: a batch's time
     * starts no earlier, so overlapping batches count the overlap once. */
    uint64_t lastStampEnd;
    /* Submitted batches whose work has not been seen to complete, oldest first. */
    BtrcGpuBatch* pendingHead;
    BtrcGpuBatch* pendingTail;
    /* Counts batch encodings; a mirrored buffer remembers the last one that
     * looked at it. */
    uint64_t encodings;
};

struct BtrcGpuBuffer {
    BvkObject object;
    BtrcGpuDevice* device;
    VkBuffer buffer;
    VkDeviceMemory memory;
    uint64_t memorySize;
    uint64_t size;
    uint32_t storage;
    void* contents;
    BvkUse use;
    /* The host mirror of a SHARED buffer on a discrete GPU, and the byte
     * range of it the host changed since the last submission. */
    VkBuffer mirror;
    VkDeviceMemory mirrorMemory;
    uint64_t mirrorMemorySize;
    uint64_t dirtyBegin;
    uint64_t dirtyEnd;
    /* Upper byte limit on automatic mirror readback (defaults to `size`). */
    uint64_t readbackLimit;
    /* Byte range [writtenBegin, writtenEnd) written by the batch being encoded. */
    uint64_t writtenBegin;
    uint64_t writtenEnd;
    /* Encoding counter when explicit per-batch readback hints were recorded. */
    uint64_t readbackHinted;
    /* The encoding (BtrcGpuDevice.encodings) that last looked at this buffer
     * for mirror work. A counter, not the batch's address: a freed batch's
     * address can come back as a new batch. */
    uint64_t visited;
    bool written;
    /* A wrapped host allocation. */
    BtrcGpuHostRelease release;
    void* releaseContext;
    void* hostBytes;
};

typedef struct BvkView {
    BvkViewKey key;
    VkImageView view;
} BvkView;

struct BtrcGpuTexture {
    BvkObject object;
    BtrcGpuDevice* device;
    BtrcGpuSurface* surface; /* the swapchain that owns the image, or NULL */
    VkImage image;
    VkDeviceMemory memory;
    uint64_t memorySize;
    BtrcGpuTextureDescriptor descriptor;
    VkFormat format;
    VkImageAspectFlags aspect;
    uint32_t layers; /* array layers; 1 for a 3D texture */
    uint32_t mips;
    VkImageView view;        /* every mip and layer, for sampling */
    VkImageView storageView; /* mip 0 of every layer, for storage when mips > 1 */
    BvkView* views;   /* one mip of one layer or slice, for attachments */
    uint32_t viewCount;
    uint32_t viewCapacity;
    BvkImageUse* uses; /* mips * layers records */
    /* An imported DMA-BUF that no batch has used yet: the first takes it
     * over from its producer (bvk_flush_image). The memory of its second to
     * fourth plane when the planes lie in separate buffers. */
    bool foreignOwned;
    bool exported;          /* created with texture_create_shared */
    bool hasExportedFd;     /* true when exportedFd holds an owned POSIX fd */
    int exportedFd;         /* borrowed by BtrcGpuSharedTexture; closed in texture_free */
    uint32_t planeMemoryCount;
    VkDeviceMemory planeMemory[3];
    uint64_t planeMemorySize[3];
};

struct BtrcGpuSampler {
    BvkObject object;
    BtrcGpuDevice* device;
    VkSampler sampler;
};

struct BtrcGpuOcclusionPool {
    BvkObject object;
    BtrcGpuDevice* device;
    VkQueryPool pool;
    uint32_t count;
    /* Per-slot state: dirtyReset means vkCmdResetQueryPool must run outside a
     * render pass before vkCmdBeginQuery; written means vkCmdEndQuery executed
     * since the last reset so vkGetQueryPoolResults(WAIT_BIT) will not block
     * forever on an unexecuted query. */
    uint8_t* dirtyReset;
    uint8_t* written;
};

/* A render pipeline built for passes that resolve exactly the color targets
 * in `resolveMask`. Vulkan counts resolve attachments in render pass
 * compatibility, and the pipeline descriptor cannot say which a pass will
 * resolve, so a pipeline keeps one VkPipeline per mask it has drawn with. */
typedef struct BvkVariant {
    uint32_t resolveMask;
    VkPipeline pipeline;
} BvkVariant;

struct BtrcGpuPipeline {
    BvkObject object;
    BtrcGpuDevice* device;
    VkPipeline pipeline; /* compute; for render, the variant made at creation */
    VkPipelineLayout layout;
    VkPipelineBindPoint bindPoint;
    /* Compute: index 0. Render: the vertex stage at 0, the pixel stage at 1. */
    uint32_t stageCount;
    const BtrcGpuShaderDescriptor* shaders[3];
    BtrcGpuShaderDescriptor* ownedShader; /* fused descriptor, bindings and names share one allocation */
    VkDescriptorSetLayout setLayouts[3];
    bool pushStage[3];
    bool dynamicUniform[3];
    VkSpecializationInfo specializations[3];
    /* Render only: what a further variant is built from. */
    BtrcGpuRenderPipelineDescriptor render;
    VkPipelineColorBlendAttachmentState blends[BTRC_GPU_MAX_COLOR_TARGETS];
    VkShaderModule modules[3];
    const char* entries[3];
    BvkVariant* variants;
    uint32_t variantCount;
    uint32_t variantCapacity;
};

struct BtrcGpuFence {
    BtrcGpuDevice* device;
    uint64_t value;
    BvkSync* sync;             /* non-NULL when !device->hasTimeline */
    atomic_uint refs; /* shared by the caller and the submitted batch */
    atomic_bool reportExecution; /* the first observer emits the sample */
    atomic_uint_fast64_t gpuNs; /* survives reuse of the timestamp slot */
    uint32_t previousSlot; /* pending predecessor, if any */
    uint64_t previousGeneration;
    atomic_uint_fast64_t previousEnd; /* published when the predecessor retires */
    BtrcGpuFence* nextFree;
    uint32_t querySlot;        /* BVK_QUERY_SLOTS when the batch has no timestamps */
    uint64_t queryGeneration;
};

struct BtrcGpuSurface {
    BtrcGpuDevice* device;
    VkSurfaceKHR surface;
    VkSwapchainKHR swapchain;
    VkSemaphore acquired;            /* signaled when the acquired image may be used */
    VkSemaphore rendered;            /* signaled by the submission that presents */
    VkSemaphore* acquiredSemaphores; /* ring of acquire semaphores to avoid reuse hazards */
    VkSemaphore* renderedSemaphores; /* one render-complete semaphore per swapchain image */
    uint64_t* acquireValues;         /* submission timeline value waiting on each acquire slot */
    uint32_t semaphoreCount;
    uint32_t acquireCursor;
    uint32_t acquiredSlot;
    BtrcGpuTexture** images;
    uint64_t* imagePresentSerial; /* surface presentSerial when each image was last presented */
    uint64_t presentSerial;       /* count of successful presents on this swapchain */
    uint32_t imageCount;
    uint32_t current;
    uint32_t width;
    uint32_t height;
    uint32_t format; /* BtrcGpuFormat */
    VkPresentModeKHR presentMode;
    uint64_t lastPresentNs;
    uint32_t colorSpace; /* BtrcGpuColorSpace the swapchain presents in */
    bool extendedRange;
    bool holding;     /* an image is acquired and not yet presented */
    bool waitPending; /* no submission has waited on `acquired` yet */
    bool outdated;    /* the last acquire or present asked for a reconfigure */
};

/* ------------------------------------------------------------------ */
/* Errors and small helpers                                            */
/* ------------------------------------------------------------------ */

static void bvk_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
    if (error == NULL) { return; }
    error->status = status;
    va_list arguments;
    va_start(arguments, format);
    vsnprintf(error->message, sizeof error->message, format, arguments);
    va_end(arguments);
}

static uint64_t bvk_now_ns(void) {
#if defined(_WIN32)
    LARGE_INTEGER frequency;
    LARGE_INTEGER counter;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&counter);
    uint64_t ticks = (uint64_t)counter.QuadPart;
    uint64_t rate = (uint64_t)frequency.QuadPart;
    if (rate == 0ull) { return 0ull; }
    return (ticks / rate) * 1000000000ull + ((ticks % rate) * 1000000000ull) / rate;
#elif defined(CLOCK_MONOTONIC)
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) == 0) {
        return (uint64_t)now.tv_sec * 1000000000ull + (uint64_t)now.tv_nsec;
    }
    return 0ull;
#else
    struct timespec now;
    if (timespec_get(&now, TIME_UTC) == TIME_UTC) {
        return (uint64_t)now.tv_sec * 1000000000ull + (uint64_t)now.tv_nsec;
    }
    return 0ull;
#endif
}

static void bvk_fence_give(BtrcGpuFence* fence);
static bool bvk_finished_gpu_time(BtrcGpuFence* fence, uint64_t* nanoseconds);

/* Waiting on a fence and retiring its batch can race. The pooled fence
 * carries the sample until both release it. Only one reports completion. */
static void bvk_report_execution(BtrcGpuFence* fence, bool hadError) {
    if (!atomic_exchange_explicit(&fence->reportExecution, false, memory_order_acq_rel)) { return; }
    uint64_t ns = BTRC_GPU_EXECUTION_UNAVAILABLE;
    if (!hadError) { (void)bvk_finished_gpu_time(fence, &ns); }
    btrcGpuTelemetryEmitExecution(ns, hadError);
}

static inline bool bvk_check(BtrcGpuDevice* device, int result, const char* action, BtrcGpuError* error);

static VkResult bvk_memory_allocate(BtrcGpuDevice* device, const VkMemoryAllocateInfo* info, VkDeviceMemory* memory, uint64_t* outSize) {
    VkResult result = device->vk.AllocateMemory(device->device, info, NULL, memory);
    if (result == VK_SUCCESS) {
        uint64_t bytes = (uint64_t)info->allocationSize;
        if (outSize != NULL) { *outSize = bytes; }
        uint64_t live = (uint64_t)atomic_fetch_add_explicit(&device->allocatedBytes, (uint_fast64_t)bytes, memory_order_relaxed) + bytes;
        btrcGpuTelemetryEmitMemory(live);
    } else if (outSize != NULL) {
        *outSize = 0ull;
    }
    return result;
}

static void bvk_memory_free(BtrcGpuDevice* device, VkDeviceMemory memory, uint64_t bytes) {
    if (memory == VK_NULL_HANDLE) { return; }
    device->vk.FreeMemory(device->device, memory, NULL);
    if (bytes > 0ull) {
        uint_fast64_t current = atomic_load_explicit(&device->allocatedBytes, memory_order_relaxed);
        uint_fast64_t next = 0u;
        do {
            next = current >= (uint_fast64_t)bytes ? (current - (uint_fast64_t)bytes) : 0u;
        } while (!atomic_compare_exchange_weak_explicit(&device->allocatedBytes, &current, next, memory_order_relaxed, memory_order_relaxed));
        btrcGpuTelemetryEmitMemory((uint64_t)next);
    }
}

static const BvkFormat bvk_formats[] = {
    [BTRC_GPU_FORMAT_UNDEFINED] = {VK_FORMAT_UNDEFINED, 0u, 0, 0u},
    [BTRC_GPU_FORMAT_R8_UNORM] = {VK_FORMAT_R8_UNORM, 1u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RG8_UNORM] = {VK_FORMAT_R8G8_UNORM, 2u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RGBA8_UNORM] = {VK_FORMAT_R8G8B8A8_UNORM, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB] = {VK_FORMAT_R8G8B8A8_SRGB, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_BGRA8_UNORM] = {VK_FORMAT_B8G8R8A8_UNORM, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB] = {VK_FORMAT_B8G8R8A8_SRGB, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RGB10A2_UNORM] = {VK_FORMAT_A2B10G10R10_UNORM_PACK32, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_R16_UINT] = {VK_FORMAT_R16_UINT, 2u, VK_IMAGE_ASPECT_COLOR_BIT, 1u},
    [BTRC_GPU_FORMAT_R16_FLOAT] = {VK_FORMAT_R16_SFLOAT, 2u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RG16_FLOAT] = {VK_FORMAT_R16G16_SFLOAT, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RGBA16_FLOAT] = {VK_FORMAT_R16G16B16A16_SFLOAT, 8u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_R32_UINT] = {VK_FORMAT_R32_UINT, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 1u},
    [BTRC_GPU_FORMAT_R32_SINT] = {VK_FORMAT_R32_SINT, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 2u},
    [BTRC_GPU_FORMAT_R32_FLOAT] = {VK_FORMAT_R32_SFLOAT, 4u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RG32_FLOAT] = {VK_FORMAT_R32G32_SFLOAT, 8u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_RGBA32_FLOAT] = {VK_FORMAT_R32G32B32A32_SFLOAT, 16u, VK_IMAGE_ASPECT_COLOR_BIT, 0u},
    [BTRC_GPU_FORMAT_DEPTH32_FLOAT] = {VK_FORMAT_D32_SFLOAT, 4u, VK_IMAGE_ASPECT_DEPTH_BIT, 0u},
    [BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8] = {VK_FORMAT_D32_SFLOAT_S8_UINT, 4u, VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT, 0u},
};

#define BVK_FORMAT_COUNT (sizeof bvk_formats / sizeof bvk_formats[0])

static const BvkFormat* bvk_format(uint32_t format) {
    return bvk_lookup_format(bvk_formats, BVK_FORMAT_COUNT, format);
}

static uint32_t bvk_format_of(VkFormat format) {
    return bvk_reverse_format(bvk_formats, BVK_FORMAT_COUNT, format);
}

/* ------------------------------------------------------------------ */
/* Device                                                              */
/* ------------------------------------------------------------------ */

static void bvk_collect(BtrcGpuDevice* device);
static void bvk_batch_retire(BtrcGpuBatch* batch);
static void bvk_records_free(BtrcGpuDevice* device);

static bool bvk_available(void) { return bvk_instance_ready(); }

/* The memory type among `typeBits` with the `required` properties,
 * preferring one that also has `preferred`; UINT32_MAX when there is none. */
static uint32_t bvk_memory_type(BtrcGpuDevice* device, uint32_t typeBits, VkMemoryPropertyFlags required, VkMemoryPropertyFlags preferred) {
    return bvk_select_flags(device->memory.memoryTypes, sizeof(VkMemoryType), offsetof(VkMemoryType, propertyFlags),
        device->memory.memoryTypeCount, typeBits, required, preferred);
}

#if defined(BVK_PLATFORM_SURFACE_EXTENSION)
/* Creates the VkSurfaceKHR of a window system object. */
static bool bvk_create_window_surface(const BtrcGpuSurfaceSource* source, VkSurfaceKHR* surface, BtrcGpuError* error) {
    if (!bvk.surfaces) {
        bvk_fail(error, BTRC_GPU_UNSUPPORTED, "Vulkan: the instance has no surface extension for this window system");
        return false;
    }
    VkResult result = VK_ERROR_EXTENSION_NOT_PRESENT;
#if defined(_WIN32)
    /* A composition source that names its host window is presented to that
     * window: Vulkan has no composition swapchain. Look up GetWindowLongPtrW
     * from an already-loaded user32.dll so VulkanDriver.c stays kernel32-only. */
    HWND window = (HWND)source->second;
    bool windowed = source->kind == BTRC_GPU_SURFACE_WIN32 || (source->kind == BTRC_GPU_SURFACE_COMPOSITION && window != NULL);
    if (windowed && bvk.CreateWin32SurfaceKHR != NULL) {
        HINSTANCE instance = source->kind == BTRC_GPU_SURFACE_WIN32 ? (HINSTANCE)source->first : NULL;
        if (instance == NULL) {
            HMODULE user32 = GetModuleHandleW(L"user32.dll");
            FARPROC proc = user32 != NULL ? GetProcAddress(user32, "GetWindowLongPtrW") : NULL;
            if (proc != NULL) {
                typedef LONG_PTR (WINAPI *BvkGetWindowLongPtrW)(HWND, int);
                BvkGetWindowLongPtrW getLongPtr = NULL;
                memcpy(&getLongPtr, &proc, sizeof getLongPtr);
                instance = (HINSTANCE)getLongPtr(window, GWLP_HINSTANCE);
            }
            if (instance == NULL) { instance = GetModuleHandleW(NULL); }
        }
        VkWin32SurfaceCreateInfoKHR create = {
            .sType = VK_STRUCTURE_TYPE_WIN32_SURFACE_CREATE_INFO_KHR,
            .hinstance = instance,
            .hwnd = window,
        };
        result = bvk.CreateWin32SurfaceKHR(bvk.instance, &create, NULL, surface);
    }
#elif defined(__ANDROID__)
    if (source->kind == BTRC_GPU_SURFACE_ANDROID_WINDOW && bvk.CreateAndroidSurfaceKHR != NULL) {
        VkAndroidSurfaceCreateInfoKHR create = {
            .sType = VK_STRUCTURE_TYPE_ANDROID_SURFACE_CREATE_INFO_KHR,
            .window = (struct ANativeWindow*)source->first,
        };
        result = bvk.CreateAndroidSurfaceKHR(bvk.instance, &create, NULL, surface);
    }
#else
    if (source->kind == BTRC_GPU_SURFACE_WAYLAND && bvk.CreateWaylandSurfaceKHR != NULL) {
        VkWaylandSurfaceCreateInfoKHR create = {
            .sType = VK_STRUCTURE_TYPE_WAYLAND_SURFACE_CREATE_INFO_KHR,
            .display = (struct wl_display*)source->first,
            .surface = (struct wl_surface*)source->second,
        };
        result = bvk.CreateWaylandSurfaceKHR(bvk.instance, &create, NULL, surface);
    }
#endif
    if (result == VK_ERROR_EXTENSION_NOT_PRESENT) {
        bvk_fail(error, BTRC_GPU_UNSUPPORTED, "Vulkan: surface kind %u is not this platform's window system", (unsigned)source->kind);
        return false;
    }
    return bvk_check(NULL, result, "creating the window surface", error);
}
#else
static bool bvk_create_window_surface(const BtrcGpuSurfaceSource* source, VkSurfaceKHR* surface, BtrcGpuError* error) {
    (void)source;
    (void)surface;
    bvk_fail(error, BTRC_GPU_UNSUPPORTED, "Vulkan: this platform has no window surface");
    return false;
}
#endif

typedef struct BvkDeviceChoice {
    VkPhysicalDevice physical;
    uint32_t queueFamily;
    uint32_t apiVersion;
    uint32_t timestampBits;
} BvkDeviceChoice;

static void bvk_fence_lock(BtrcGpuDevice* device) {
#if defined(_WIN32)
    EnterCriticalSection(&device->fenceLock);
#else
    pthread_mutex_lock(&device->fenceLock);
#endif
}

static void bvk_fence_unlock(BtrcGpuDevice* device) {
#if defined(_WIN32)
    LeaveCriticalSection(&device->fenceLock);
#else
    pthread_mutex_unlock(&device->fenceLock);
#endif
}

static BvkSync* bvk_sync_retain(BvkSync* sync) {
    if (sync != NULL) { atomic_fetch_add(&sync->refs, 1u); }
    return sync;
}

static bool bvk_last_sync_ref(BvkSync* sync) { return atomic_fetch_sub(&sync->refs, 1u) == 1u; }
static bool bvk_sync_valid(const BvkSync* sync) { return sync->fence != VK_NULL_HANDLE; }

static bool bvk_prepare_sync(BtrcGpuDevice* device, BvkSync* sync, bool reused, BtrcGpuError* error) {
    atomic_init(&sync->refs, 1u);
    if (reused) {
        return bvk_check(device, device->vk.ResetFences(device->device, 1, &sync->fence), "vkResetFences", error);
    }
    VkFenceCreateInfo create = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    return bvk_check(device, device->vk.CreateFence(device->device, &create, NULL, &sync->fence), "vkCreateFence", error);
}

static void bvk_mark_completed(BtrcGpuDevice* device, uint64_t value) {
    uint64_t current = atomic_load(&device->completed);
    while (current < value && !atomic_compare_exchange_weak(&device->completed, &current, value)) {}
}

/* Shared with the batch provider. */
static uint32_t bvk_batch_capacity(void);
static uint64_t bvk_completed(const BtrcGpuDevice* device);
static uint64_t bvk_submitted(const BtrcGpuDevice* device);
static bool bvk_lost(const BtrcGpuDevice* device);
static void bvk_mark_lost(BtrcGpuDevice* device);
static int bvk_timeline_counter(BtrcGpuDevice* device, uint64_t* done);
static int bvk_sync_status(BtrcGpuDevice* device, BvkSync* sync);

static int bvk_wait_timeline_native(BtrcGpuDevice* device, uint64_t value, uint64_t timeout) {
    VkSemaphoreWaitInfo wait = {
        .sType = VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO,
        .semaphoreCount = 1,
        .pSemaphores = &device->timeline,
        .pValues = &value,
    };
    return device->vk.WaitSemaphores(device->device, &wait, timeout);
}

static int bvk_wait_sync_native(BtrcGpuDevice* device, BvkSync* sync, uint64_t timeout) {
    return device->vk.WaitForFences(device->device, 1, &sync->fence, VK_TRUE, timeout);
}

static void* bvk_adapter(uint32_t index, VkPhysicalDeviceProperties* properties) {
    VkPhysicalDevice physical = bvk.physicalDevices[index];
    bvk.GetPhysicalDeviceProperties(physical, properties);
    return physical;
}

static bool bvk_find_queue(BvkDeviceChoice* candidate, const void* surface) {
    VkQueueFamilyProperties families[32];
    uint32_t count = 32;
    bvk.GetPhysicalDeviceQueueFamilyProperties(candidate->physical, &count, families);
    uint32_t family = bvk_select_flags(families, sizeof(VkQueueFamilyProperties), offsetof(VkQueueFamilyProperties, queueFlags),
        count, UINT32_MAX, VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT, 0u);
    if (family == UINT32_MAX) { return false; }
    if (surface != NULL) {
        VkBool32 presents = VK_FALSE;
        bvk.GetPhysicalDeviceSurfaceSupportKHR(candidate->physical, family, *(const VkSurfaceKHR*)surface, &presents);
        if (presents != VK_TRUE) { return false; }
    }
    candidate->queueFamily = family;
    candidate->timestampBits = families[family].timestampValidBits;
    return true;
}

static uint32_t bvk_enumerate_extensions(void* physical, VkExtensionProperties* list, uint32_t capacity) {
    bvk.EnumerateDeviceExtensionProperties(physical, NULL, &capacity, list);
    return capacity;
}

static bool bvk_init_device(BtrcGpuDevice* device) {
    atomic_init(&device->submitted, 0);
    atomic_init(&device->completed, 0);
    atomic_init(&device->allocatedBytes, 0);
    atomic_init(&device->lost, false);
    atomic_init(&device->pipelineCacheDirty, false);
#if defined(_WIN32)
    InitializeCriticalSection(&device->fenceLock);
    return true;
#else
    return pthread_mutex_init(&device->fenceLock, NULL) == 0;
#endif
}

static void bvk_wait_idle_native(BtrcGpuDevice* device) {
    device->vk.DeviceWaitIdle(device->device);
}

static void bvk_destroy_sync(BtrcGpuDevice* device, BvkSync* sync) {
    if (sync->fence != VK_NULL_HANDLE) { device->vk.DestroyFence(device->device, sync->fence, NULL); }
}

static void bvk_destroy_chunk(BtrcGpuDevice* device, BvkChunk* chunk) {
    device->vk.DestroyBuffer(device->device, chunk->buffer, NULL);
    bvk_memory_free(device, chunk->memory, chunk->memorySize);
}

static void bvk_destroy_descriptor_cache(BtrcGpuDevice* device) {
    if (device->cacheDescriptorPool != VK_NULL_HANDLE) {
        device->vk.DestroyDescriptorPool(device->device, device->cacheDescriptorPool, NULL);
        device->cacheDescriptorPool = VK_NULL_HANDLE;
    }
}

static void bvk_destroy_pools(BtrcGpuDevice* device) {
    for (uint32_t index = 0; index < device->freeDescriptorPoolCount; index++) { device->vk.DestroyDescriptorPool(device->device, device->freeDescriptorPools[index], NULL); }
    for (uint32_t index = 0; index < device->freeCommandSetCount; index++) { device->vk.DestroyCommandPool(device->device, device->freeCommandSets[index].pool, NULL); }
    for (uint32_t index = 0; index < device->framebufferCount; index++) { device->vk.DestroyFramebuffer(device->device, device->framebuffers[index].framebuffer, NULL); }
    device->framebufferCount = 0;
    if (device->timestamps != VK_NULL_HANDLE) { device->vk.DestroyQueryPool(device->device, device->timestamps, NULL); }
    for (uint32_t index = 0; index < device->passCount; index++) { device->vk.DestroyRenderPass(device->device, device->passes[index].pass, NULL); }
    if (device->defaultSampler != VK_NULL_HANDLE) { device->vk.DestroySampler(device->device, device->defaultSampler, NULL); }
}

static bool bvk_cache_dirty(BtrcGpuDevice* device) {
    return device->pipelineCache != VK_NULL_HANDLE && device->vk.GetPipelineCacheData != NULL
        && atomic_load_explicit(&device->pipelineCacheDirty, memory_order_acquire);
}

static bool bvk_cache_data(BtrcGpuDevice* device, size_t* size, void* data) {
    return device->vk.GetPipelineCacheData(device->device, device->pipelineCache, size, data) == VK_SUCCESS;
}

static void bvk_destroy_device(BtrcGpuDevice* device) {
    if (device->pipelineCache != VK_NULL_HANDLE) { device->vk.DestroyPipelineCache(device->device, device->pipelineCache, NULL); }
    if (device->timeline != VK_NULL_HANDLE) { device->vk.DestroySemaphore(device->device, device->timeline, NULL); }
    device->vk.DestroyDevice(device->device, NULL);
}

static void bvk_destroy_lock(BtrcGpuDevice* device) {
#if defined(_WIN32)
    DeleteCriticalSection(&device->fenceLock);
#else
    pthread_mutex_destroy(&device->fenceLock);
#endif
}

/* Returns true only when Vulkan reports DMA-BUF exportability
 * (VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT) for this format/tiling/usage. */
static bool bvk_dmabuf_export_supported(VkPhysicalDevice physical, VkFormat format, VkImageTiling tiling, uint64_t modifier, VkImageUsageFlags usage) {
    if (bvk.GetPhysicalDeviceImageFormatProperties2 == NULL) { return false; }
    VkPhysicalDeviceImageDrmFormatModifierInfoEXT modInfo = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_DRM_FORMAT_MODIFIER_INFO_EXT,
        .drmFormatModifier = modifier,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    VkPhysicalDeviceExternalImageFormatInfo external = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
        .pNext = tiling == VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT ? &modInfo : NULL,
        .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkPhysicalDeviceImageFormatInfo2 info = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2,
        .pNext = &external,
        .format = format,
        .type = VK_IMAGE_TYPE_2D,
        .tiling = tiling,
        .usage = usage,
    };
    VkExternalImageFormatProperties extProps = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES};
    VkImageFormatProperties2 out = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, .pNext = &extProps};
    if (bvk.GetPhysicalDeviceImageFormatProperties2(physical, &info, &out) != VK_SUCCESS) { return false; }
    return (extProps.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT) != 0;
}

static uint32_t bvk_modifiers(BtrcGpuDevice* device, uint32_t format, VkDrmFormatModifierPropertiesEXT* modifiers, uint32_t count) {
    VkDrmFormatModifierPropertiesListEXT list = {
        .sType = VK_STRUCTURE_TYPE_DRM_FORMAT_MODIFIER_PROPERTIES_LIST_EXT,
        .drmFormatModifierCount = count,
        .pDrmFormatModifierProperties = modifiers,
    };
    VkFormatProperties2 properties = {.sType = VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_2, .pNext = &list};
    bvk.GetPhysicalDeviceFormatProperties2(device->physical, format, &properties);
    return list.drmFormatModifierCount;
}

static uint32_t bvk_linear_features(BtrcGpuDevice* device, uint32_t format) {
    VkFormatProperties properties;
    bvk.GetPhysicalDeviceFormatProperties(device->physical, format, &properties);
    return properties.linearTilingFeatures;
}

static uint64_t bvk_import_alignment(BtrcGpuDevice* device) {
    VkPhysicalDeviceExternalMemoryHostPropertiesEXT host = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT};
    VkPhysicalDeviceProperties2 query = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &host};
    bvk.GetPhysicalDeviceProperties2(device->physical, &query);
    return host.minImportedHostPointerAlignment;
}

static int bvk_cache_filename(char* path, size_t capacity, const char* folder, uint32_t vendor, uint32_t device, uint64_t key) {
    return snprintf(path, capacity, "%s/vk-%08x-%08x-%016llx.bin", folder, (unsigned)vendor, (unsigned)device, (unsigned long long)key);
}

static int bvk_create_cache(BtrcGpuDevice* device, const void* data, size_t size) {
    VkPipelineCacheCreateInfo cache = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO,
        .initialDataSize = size,
        .pInitialData = data,
    };
    return device->vk.CreatePipelineCache(device->device, &cache, NULL, &device->pipelineCache);
}

static bool bvk_view_attached(const BvkFramebuffer* entry, const BvkView* view) {
    return view->view != VK_NULL_HANDLE
        && bvk_find_key(entry->views, sizeof view->view, 0, entry->viewCount, &view->view, sizeof view->view) < entry->viewCount;
}

static void bvk_drop_framebuffer(BtrcGpuDevice* device, BvkFramebuffer* entry) {
    device->vk.DestroyFramebuffer(device->device, entry->framebuffer, NULL);
}

static void bvk_destroy_views(BtrcGpuTexture* texture);
static void bvk_destroy_image(BtrcGpuTexture* texture);
static bool bvk_create_view(BtrcGpuTexture* texture, uint32_t aspect, uint32_t type,
                            uint32_t levels, bool storage, BtrcGpuError* error);

static void bvk_stage_shaders(BtrcGpuPipeline* pipeline, const BtrcGpuShaderDescriptor* first,
                              const BtrcGpuShaderDescriptor* pixel, const BtrcGpuShaderDescriptor* geometry) {
    static const BtrcGpuShaderDescriptor empty = {.stage = BTRC_GPU_STAGE_PIXEL};
    pipeline->shaders[0] = first;
    pipeline->shaders[1] = pixel != NULL ? pixel : &empty;
    pipeline->shaders[2] = geometry;
}

static bool bvk_set_layout(BtrcGpuPipeline* pipeline, uint32_t stage, const VkDescriptorSetLayoutBinding* bindings, uint32_t count, BtrcGpuError* error);
static bool bvk_create_layout(BtrcGpuPipeline* pipeline, BtrcGpuError* error);
static void bvk_release_descriptor(BtrcGpuDevice* device, BvkDescriptorEntry* entry) {
    if (entry->set != VK_NULL_HANDLE) {
        device->vk.FreeDescriptorSets(device->device, device->cacheDescriptorPool, 1, &entry->set);
    }
}

static bool bvk_render_pipeline_build(BtrcGpuPipeline* pipeline, BvkVariant* slot, BtrcGpuError* error);
static bool bvk_create_pass(BtrcGpuDevice* device, BvkPass* slot, const BvkPassKey* key, BtrcGpuError* error);
static int bvk_create_module(BtrcGpuPipeline* pipeline, uint32_t stage, const uint32_t* words, size_t codeSize, const char* entry);
static uint32_t bvk_release_program(BtrcGpuPipeline* pipeline);
static void bvk_release_stage(BtrcGpuPipeline* pipeline, uint32_t stage);
static bool bvk_compute_build(BtrcGpuPipeline* pipeline, BtrcGpuError* error);

static bool bvk_host_aligned(const void* bytes, uint64_t size, uint64_t alignment) {
    return (uintptr_t)bytes % alignment == 0 && size % alignment == 0;
}

static bool bvk_has_mirror(const BtrcGpuBuffer* buffer) { return buffer->mirror != VK_NULL_HANDLE; }

static bool bvk_buffer_storage(BtrcGpuBuffer* buffer, uint32_t usage, uint32_t required, uint32_t preferred,
                               bool mirror, bool map, BtrcGpuError* error);
static bool bvk_bind_host(BtrcGpuBuffer* buffer, uint32_t usage, BtrcGpuError* error);
static void bvk_destroy_buffer(BtrcGpuBuffer* buffer);
static bool bvk_local_image(BtrcGpuTexture* texture, const BvkImagePlan* plan, BtrcGpuError* error);
static bool bvk_attachment_view(BtrcGpuTexture* texture, BvkView* slot, uint32_t type, BtrcGpuError* error);
static bool bvk_create_sampler(BtrcGpuSampler* sampler, const BtrcGpuSamplerDescriptor* descriptor, BtrcGpuError* error);
static void bvk_destroy_sampler(BtrcGpuSampler* sampler);
static bool bvk_create_queries(BtrcGpuOcclusionPool* pool, BtrcGpuError* error);
static void bvk_destroy_queries(BtrcGpuOcclusionPool* pool);
static bool bvk_read_queries(BtrcGpuDevice* device, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count,
                             uint64_t* samples, BtrcGpuError* error);

static bool bvk_same_buffer(int first, int second) {
    if (first == second) { return true; }
#if defined(__linux__) && !defined(__ANDROID__)
    struct stat a, b;
    return fstat(first, &a) == 0 && fstat(second, &b) == 0 && a.st_dev == b.st_dev && a.st_ino == b.st_ino;
#else
    return false;
#endif
}

static bool bvk_choose(const BtrcGpuDeviceDescriptor* descriptor, BvkDeviceChoice* chosen, BtrcGpuError* error);
static bool bvk_activate_device(BtrcGpuDevice* device, const BvkDeviceChoice* choice, BvkExtensions* plan,
                                const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error);
static bool bvk_create_timeline(BtrcGpuDevice* device, BtrcGpuError* error);
static bool bvk_default_sampler(BtrcGpuDevice* device, BtrcGpuError* error);
static void bvk_timestamp_queries(BtrcGpuDevice* device, bool enabled);

#define bvk_fail_features bvk_fail
#define bvk_fail_format bvk_fail
#define bvk_fail_modifier bvk_fail
#define bvk_fail_export bvk_fail
#define bvk_spirv_fuse btrc_gpu_spirv_fuse
#define bvk_fail_reason bvk_fail
#define bvk_fail_alignment bvk_fail
#define bvk_fail_name bvk_fail
#define bvk_cache_app_key btrc_gpu_cache_app_key
#define bvk_cache_resolve_dir btrc_gpu_cache_resolve_dir
#define bvk_cache_read_file btrc_gpu_cache_read_file
#define bvk_cache_max_bytes btrc_gpu_cache_max_bytes
#define bvk_cache_write_atomic btrc_gpu_cache_write_atomic
#define bvk_cache_remove btrc_gpu_cache_remove
#include "VulkanDevicePolicy.generated.h"
#undef bvk_cache_remove
#undef bvk_cache_write_atomic
#undef bvk_cache_max_bytes
#undef bvk_cache_read_file
#undef bvk_cache_resolve_dir
#undef bvk_cache_app_key
#undef bvk_fail_name
#undef bvk_fail_alignment
#undef bvk_fail_reason
#undef bvk_spirv_fuse
#undef bvk_fail_export
#undef bvk_fail_modifier
#undef bvk_fail_format
#undef bvk_fail_features

static bool bvk_choose(const BtrcGpuDeviceDescriptor* descriptor, BvkDeviceChoice* chosen, BtrcGpuError* error) {
    VkSurfaceKHR surface = VK_NULL_HANDLE;
    if (descriptor->compatibleSurface != NULL && !bvk_create_window_surface(descriptor->compatibleSurface, &surface, error)) { return false; }
    bool found = bvk_select_adapter(descriptor, chosen, bvk.physicalDeviceCount, VK_API_VERSION_1_1,
                                    surface != VK_NULL_HANDLE ? &surface : NULL, error);
    if (surface != VK_NULL_HANDLE) { bvk.DestroySurfaceKHR(bvk.instance, surface, NULL); }
    return found;
}

static BtrcGpuDevice* bvk_device_open(const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error) {
    if (!bvk_instance_ready()) {
        bvk_fail(error, BTRC_GPU_UNAVAILABLE, "Vulkan: %s", bvk.failure);
        return NULL;
    }
#if defined(__linux__) && !defined(__ANDROID__)
    const bool linuxDmaBuf = true;
#else
    const bool linuxDmaBuf = false;
#endif
    return bvk_open_adapter(descriptor, error, bvk.surfaces, bvk.apiVersion >= VK_API_VERSION_1_2,
                            VK_API_VERSION_1_2, linuxDmaBuf, bvk.GetPhysicalDeviceFormatProperties2 != NULL);
}

static bool bvk_activate_device(BtrcGpuDevice* device, const BvkDeviceChoice* choice, BvkExtensions* plan,
                                const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error) {
    VkPhysicalDevice physical = choice->physical;
    uint32_t queueFamily = choice->queueFamily;
    bool isVulkan12 = plan->vulkan12;
    /* What the adapter offers. Vulkan 1.1 devices cannot be queried with the
     * Vulkan 1.2 aggregate feature/property structures. */
    VkPhysicalDeviceFeatures2 offered = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2};
    VkPhysicalDeviceProperties2 properties = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
    BvkCapabilities support = {0};
    VkSubgroupFeatureFlags subgroupOperations = 0u;
    VkShaderStageFlags subgroupStages = 0u;
    uint64_t maxAllocationSize = 0;
    if (isVulkan12) {
        VkPhysicalDeviceVulkan12Features offered12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
        VkPhysicalDeviceVulkan11Features offered11 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES, .pNext = &offered12};
        offered.pNext = &offered11;
        bvk.GetPhysicalDeviceFeatures2(physical, &offered);
        VkPhysicalDeviceVulkan12Properties properties12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_PROPERTIES};
        VkPhysicalDeviceVulkan11Properties properties11 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_PROPERTIES, .pNext = &properties12};
        properties.pNext = &properties11;
        bvk.GetPhysicalDeviceProperties2(physical, &properties);
        support.storage16 = offered11.storageBuffer16BitAccess == VK_TRUE;
        support.storage8 = offered12.storageBuffer8BitAccess == VK_TRUE;
        support.floating16 = offered12.shaderFloat16 == VK_TRUE;
        support.arithmetic8 = offered12.shaderInt8 == VK_TRUE;
        bvk_select_features(plan, offered12.timelineSemaphore == VK_TRUE,
            properties12.shaderSignedZeroInfNanPreserveFloat32 == VK_TRUE);
        subgroupOperations = properties11.subgroupSupportedOperations;
        subgroupStages = properties11.subgroupSupportedStages;
        maxAllocationSize = properties11.maxMemoryAllocationSize;
    } else {
        VkPhysicalDeviceTimelineSemaphoreFeaturesKHR offeredTimeline = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_TIMELINE_SEMAPHORE_FEATURES_KHR};
        VkPhysicalDevice16BitStorageFeatures offered16 = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_16BIT_STORAGE_FEATURES,
            .pNext = plan->timeline ? &offeredTimeline : NULL,
        };
        offered.pNext = &offered16;
        bvk.GetPhysicalDeviceFeatures2(physical, &offered);
        VkPhysicalDeviceFloatControlsPropertiesKHR floatControls = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FLOAT_CONTROLS_PROPERTIES_KHR};
        VkPhysicalDeviceSubgroupProperties subgroup = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SUBGROUP_PROPERTIES,
            .pNext = plan->floatControls ? &floatControls : NULL,
        };
        VkPhysicalDeviceMaintenance3Properties maint3 = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_3_PROPERTIES,
            .pNext = &subgroup,
        };
        properties.pNext = &maint3;
        bvk.GetPhysicalDeviceProperties2(physical, &properties);
        support.storage16 = offered16.storageBuffer16BitAccess == VK_TRUE;
        bvk_select_features(plan, offeredTimeline.timelineSemaphore == VK_TRUE,
            floatControls.shaderSignedZeroInfNanPreserveFloat32 == VK_TRUE);
        subgroupOperations = subgroup.supportedOperations;
        subgroupStages = subgroup.supportedStages;
        maxAllocationSize = maint3.maxMemoryAllocationSize;
    }
    bvk.GetPhysicalDeviceMemoryProperties(physical, &device->memory);
    device->limits = properties.properties.limits;
    /* Every optional feature this backend can use, where the adapter has it. */
    VkPhysicalDeviceVulkan12Features wanted12 = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES,
        .storageBuffer8BitAccess = support.storage8 ? VK_TRUE : VK_FALSE,
        .shaderFloat16 = support.floating16 ? VK_TRUE : VK_FALSE,
        .shaderInt8 = support.arithmetic8 ? VK_TRUE : VK_FALSE,
        .timelineSemaphore = plan->timeline ? VK_TRUE : VK_FALSE,
    };
    VkPhysicalDeviceVulkan11Features wanted11 = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES,
        .pNext = &wanted12,
        .storageBuffer16BitAccess = support.storage16 ? VK_TRUE : VK_FALSE,
    };
    VkPhysicalDeviceTimelineSemaphoreFeaturesKHR wantedTimeline = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_TIMELINE_SEMAPHORE_FEATURES_KHR,
        .timelineSemaphore = VK_TRUE,
    };
    VkPhysicalDevice16BitStorageFeatures wanted16 = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_16BIT_STORAGE_FEATURES,
        .pNext = (!isVulkan12 && plan->timeline) ? &wantedTimeline : NULL,
        .storageBuffer16BitAccess = support.storage16 ? VK_TRUE : VK_FALSE,
    };
    VkPhysicalDeviceFeatures2 wanted = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
        .pNext = isVulkan12 ? (void*)&wanted11 : (void*)&wanted16,
    };
    bvk_request_features(device, &offered.features, &wanted.features, &support);

    float priority = 1.0f;
    VkDeviceQueueCreateInfo queue = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = queueFamily,
        .queueCount = 1,
        .pQueuePriorities = &priority,
    };
    VkDeviceCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .pNext = &wanted,
        .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &queue,
        .enabledExtensionCount = plan->count,
        .ppEnabledExtensionNames = plan->names,
    };
    VkDevice opened = VK_NULL_HANDLE;
    if (!bvk_check(NULL, bvk.CreateDevice(physical, &create, NULL, &opened), "vkCreateDevice", error)) { return false; }
    device->device = opened;
#define BVK_LOAD_DEVICE(name) device->vk.name = (PFN_vk##name)bvk.GetDeviceProcAddr(device->device, "vk" #name);
    BVK_DEVICE_FUNCTIONS(BVK_LOAD_DEVICE)
    BVK_DEVICE_EXTENSION_FUNCTIONS(BVK_LOAD_DEVICE)
#undef BVK_LOAD_DEVICE
    bool complete = true;
#define BVK_REQUIRE_DEVICE(name) complete = complete && device->vk.name != NULL;
    BVK_DEVICE_FUNCTIONS(BVK_REQUIRE_DEVICE)
#undef BVK_REQUIRE_DEVICE
    if (!complete) {
        if (device->vk.DestroyDevice != NULL) { device->vk.DestroyDevice(device->device, NULL); }
        device->device = VK_NULL_HANDLE;
        bvk_fail(error, BTRC_GPU_UNAVAILABLE, "Vulkan: the device lacks a Vulkan 1.1 entry point");
        return false;
    }
    if (plan->timeline) {
        if (device->vk.WaitSemaphores == NULL) { device->vk.WaitSemaphores = device->vk.WaitSemaphoresKHR; }
        if (device->vk.GetSemaphoreCounterValue == NULL) { device->vk.GetSemaphoreCounterValue = device->vk.GetSemaphoreCounterValueKHR; }
    }
    device->vk.GetDeviceQueue(device->device, queueFamily, 0, &device->queue);
    bvk_device_support(device, plan, &support, &properties.properties, choice->timestampBits,
                       subgroupOperations, subgroupStages, maxAllocationSize);
    BtrcGpuDeviceInfo* info = &device->info;
    bvk_memory_limits(info, device->memory.memoryHeaps, sizeof(VkMemoryHeap), device->memory.memoryHeapCount,
        offsetof(VkMemoryHeap, size), offsetof(VkMemoryHeap, flags), VK_MEMORY_HEAP_DEVICE_LOCAL_BIT);
    return bvk_ready_device(device, descriptor, &properties.properties, BTRC_GPU_CACHE_FNV_OFFSET, error);
}

static bool bvk_create_timeline(BtrcGpuDevice* device, BtrcGpuError* error) {
    VkSemaphoreTypeCreateInfo timelineType = {
        .sType = VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO,
        .semaphoreType = VK_SEMAPHORE_TYPE_TIMELINE,
        .initialValue = 0,
    };
    VkSemaphoreCreateInfo timeline = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO, .pNext = &timelineType};
    return bvk_check(device, device->vk.CreateSemaphore(device->device, &timeline, NULL, &device->timeline), "creating the timeline semaphore", error);
}

static bool bvk_default_sampler(BtrcGpuDevice* device, BtrcGpuError* error) {
    VkSamplerCreateInfo sampler = {
        .sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO,
        .magFilter = VK_FILTER_LINEAR,
        .minFilter = VK_FILTER_LINEAR,
        .mipmapMode = VK_SAMPLER_MIPMAP_MODE_LINEAR,
        .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
        .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
        .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
        .maxAnisotropy = 1.0f,
        .maxLod = VK_LOD_CLAMP_NONE,
    };
    return bvk_check(device, device->vk.CreateSampler(device->device, &sampler, NULL, &device->defaultSampler), "creating the default sampler", error);
}

static void bvk_timestamp_queries(BtrcGpuDevice* device, bool enabled) {
    if (enabled) {
        VkQueryPoolCreateInfo queries = {
            .sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
            .queryType = VK_QUERY_TYPE_TIMESTAMP,
            .queryCount = 2u * BVK_QUERY_SLOTS,
        };
        if (device->vk.CreateQueryPool(device->device, &queries, NULL, &device->timestamps) != VK_SUCCESS) { device->timestamps = VK_NULL_HANDLE; }
    }
    for (uint32_t slot = 0; slot < BVK_QUERY_SLOTS; slot++) {
        atomic_init(&device->queryGeneration[slot], 0u);
    }
    device->queryFreeCount = bvk_query_slots(device->queryFree, BVK_QUERY_SLOTS, device->timestamps != VK_NULL_HANDLE);
}

/* ------------------------------------------------------------------ */
/* Buffers                                                             */
/* ------------------------------------------------------------------ */

/* Creates a buffer with its own memory. A host-visible one is mapped for
 * its whole life and `*mapped` receives the address. */
static bool bvk_buffer_allocate(BtrcGpuDevice* device, VkDeviceSize size, VkBufferUsageFlags usage, VkMemoryPropertyFlags required, VkMemoryPropertyFlags preferred, VkBuffer* buffer, VkDeviceMemory* memory, uint64_t* allocatedSize, void** mapped, BtrcGpuError* error) {
    VkBufferCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = size,
        .usage = usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    if (!bvk_check(device, device->vk.CreateBuffer(device->device, &create, NULL, buffer), "vkCreateBuffer", error)) { return false; }
    VkMemoryRequirements requirements;
    device->vk.GetBufferMemoryRequirements(device->device, *buffer, &requirements);
    uint32_t type = bvk_buffer_memory_type(device, requirements.memoryTypeBits, required, preferred);
    VkMemoryAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = requirements.size,
        .memoryTypeIndex = type,
    };
    uint64_t memBytes = 0ull;
    VkResult result = type == UINT32_MAX ? VK_ERROR_FEATURE_NOT_PRESENT : bvk_memory_allocate(device, &allocate, memory, &memBytes);
    if (result == VK_SUCCESS) { result = device->vk.BindBufferMemory(device->device, *buffer, *memory, 0); }
    if (result == VK_SUCCESS && mapped != NULL) { result = device->vk.MapMemory(device->device, *memory, 0, VK_WHOLE_SIZE, 0, mapped); }
    if (result != VK_SUCCESS) {
        device->vk.DestroyBuffer(device->device, *buffer, NULL);
        if (*memory != VK_NULL_HANDLE) { bvk_memory_free(device, *memory, memBytes); }
        *buffer = VK_NULL_HANDLE;
        *memory = VK_NULL_HANDLE;
        if (allocatedSize != NULL) { *allocatedSize = 0ull; }
        return bvk_check(device, result, "allocating buffer memory", error);
    }
    if (allocatedSize != NULL) { *allocatedSize = memBytes; }
    return true;
}

static bool bvk_buffer_storage(BtrcGpuBuffer* buffer, uint32_t usage, uint32_t required, uint32_t preferred,
                               bool mirror, bool map, BtrcGpuError* error) {
    return bvk_buffer_allocate(buffer->device, buffer->size, usage, required, preferred,
        mirror ? &buffer->mirror : &buffer->buffer, mirror ? &buffer->mirrorMemory : &buffer->memory,
        mirror ? &buffer->mirrorMemorySize : &buffer->memorySize, map ? &buffer->contents : NULL, error);
}

static bool bvk_bind_host(BtrcGpuBuffer* buffer, uint32_t usage, BtrcGpuError* error) {
    BtrcGpuDevice* device = buffer->device;
    void* bytes = buffer->contents;
    const VkExternalMemoryHandleTypeFlagBits handle = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
    VkExternalMemoryBufferCreateInfo external = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO,
        .handleTypes = (VkExternalMemoryHandleTypeFlags)handle,
    };
    VkBufferCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .pNext = &external,
        .size = buffer->size,
        .usage = usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    VkMemoryHostPointerPropertiesEXT pointer = {.sType = VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
    VkResult result = device->vk.CreateBuffer(device->device, &create, NULL, &buffer->buffer);
    if (result == VK_SUCCESS) { result = device->vk.GetMemoryHostPointerPropertiesEXT(device->device, handle, bytes, &pointer); }
    if (result == VK_SUCCESS) {
        VkMemoryRequirements requirements;
        device->vk.GetBufferMemoryRequirements(device->device, buffer->buffer, &requirements);
        uint32_t type = bvk_memory_type(device, requirements.memoryTypeBits & pointer.memoryTypeBits, 0, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT);
        VkImportMemoryHostPointerInfoEXT import = {
            .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT,
            .handleType = handle,
            .pHostPointer = bytes,
        };
        VkMemoryAllocateInfo allocate = {
            .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
            .pNext = &import,
            .allocationSize = buffer->size,
            .memoryTypeIndex = type,
        };
        result = type == UINT32_MAX ? VK_ERROR_FEATURE_NOT_PRESENT : bvk_memory_allocate(device, &allocate, &buffer->memory, &buffer->memorySize);
    }
    if (result == VK_SUCCESS) { result = device->vk.BindBufferMemory(device->device, buffer->buffer, buffer->memory, 0); }
    return bvk_check(device, result, "importing host memory", error);
}

static BtrcGpuBuffer* bvk_buffer_wrap_host(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    BtrcGpuBuffer* buffer = bvk_import_host(device, descriptor, bytes, error);
    if (buffer == NULL) { return NULL; }
    buffer->release = release;
    buffer->releaseContext = context;
    buffer->hostBytes = bytes;
    return buffer;
}

static void bvk_destroy_buffer(BtrcGpuBuffer* buffer) {
    BtrcGpuDevice* device = buffer->device;
    if (buffer->buffer != VK_NULL_HANDLE) { device->vk.DestroyBuffer(device->device, buffer->buffer, NULL); }
    bvk_memory_free(device, buffer->memory, buffer->memorySize);
    if (buffer->mirror != VK_NULL_HANDLE) {
        device->vk.DestroyBuffer(device->device, buffer->mirror, NULL);
        bvk_memory_free(device, buffer->mirrorMemory, buffer->mirrorMemorySize);
    }
    if (buffer->release != NULL) { buffer->release(buffer->hostBytes, buffer->size, buffer->releaseContext); }
}

/* ------------------------------------------------------------------ */
/* Textures and samplers                                               */
/* ------------------------------------------------------------------ */

static void bvk_destroy_views(BtrcGpuTexture* texture) {
    BtrcGpuDevice* device = texture->device;
    for (uint32_t index = 0; index < texture->viewCount; index++) { device->vk.DestroyImageView(device->device, texture->views[index].view, NULL); }
    if (texture->storageView != VK_NULL_HANDLE) { device->vk.DestroyImageView(device->device, texture->storageView, NULL); }
    if (texture->view != VK_NULL_HANDLE) { device->vk.DestroyImageView(device->device, texture->view, NULL); }
}

static void bvk_destroy_image(BtrcGpuTexture* texture) {
    BtrcGpuDevice* device = texture->device;
    if (texture->image != VK_NULL_HANDLE) { device->vk.DestroyImage(device->device, texture->image, NULL); }
    bvk_memory_free(device, texture->memory, texture->memorySize);
    for (uint32_t plane = 0; plane < texture->planeMemoryCount; plane++) {
        bvk_memory_free(device, texture->planeMemory[plane], texture->planeMemorySize[plane]);
    }
#if defined(__linux__) && !defined(__ANDROID__)
    if (texture->hasExportedFd && texture->exportedFd >= 0) {
        close(texture->exportedFd);
        texture->exportedFd = -1;
        texture->hasExportedFd = false;
    }
#endif
}

static bool bvk_create_view(BtrcGpuTexture* texture, uint32_t aspect, uint32_t type,
                            uint32_t levels, bool storage, BtrcGpuError* error) {
    BtrcGpuDevice* device = texture->device;
    VkImageViewCreateInfo view = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
        .image = texture->image,
        .viewType = type,
        .format = texture->format,
        .subresourceRange = {aspect, 0, levels, 0, texture->layers},
    };
    VkImageView* handle = storage ? &texture->storageView : &texture->view;
    return bvk_check(device, device->vk.CreateImageView(device->device, &view, NULL, handle), "vkCreateImageView", error);
}

/* Local and exportable images differ only in the memory allocation chain.
 * Imported images already have storage, possibly one allocation per plane. */
static VkResult bvk_allocate_image(BtrcGpuTexture* texture, const VkImageCreateInfo* create) {
    BtrcGpuDevice* device = texture->device;
    VkResult result = device->vk.CreateImage(device->device, create, NULL, &texture->image);
    if (result != VK_SUCCESS) { return result; }
    VkMemoryRequirements requirements;
    device->vk.GetImageMemoryRequirements(device->device, texture->image, &requirements);
    uint32_t type = bvk_memory_type(device, requirements.memoryTypeBits, 0, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    if (type == UINT32_MAX) { return VK_ERROR_FEATURE_NOT_PRESENT; }
    VkMemoryDedicatedAllocateInfo dedicated = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
        .image = texture->image,
    };
    VkExportMemoryAllocateInfo exportInfo = {
        .sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
        .pNext = &dedicated,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkMemoryAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = texture->exported ? &exportInfo : NULL,
        .allocationSize = requirements.size,
        .memoryTypeIndex = type,
    };
    result = bvk_memory_allocate(device, &allocate, &texture->memory, &texture->memorySize);
    if (result != VK_SUCCESS) { return result; }
    return device->vk.BindImageMemory(device->device, texture->image, texture->memory, 0);
}

static bool bvk_local_image(BtrcGpuTexture* texture, const BvkImagePlan* plan, BtrcGpuError* error) {
    const BtrcGpuTextureDescriptor* descriptor = &texture->descriptor;
    VkImageCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .flags = plan->flags,
        .imageType = plan->type,
        .format = texture->format,
        .extent = {descriptor->width, plan->height, plan->depth},
        .mipLevels = descriptor->mipLevels,
        .arrayLayers = texture->layers,
        .samples = bvk_samples(descriptor->sampleCount),
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = plan->usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkResult result = bvk_allocate_image(texture, &create);
    return bvk_check(texture->device, result, "creating a texture", error);
}

static bool bvk_attachment_view(BtrcGpuTexture* texture, BvkView* slot, uint32_t type, BtrcGpuError* error) {
    BtrcGpuDevice* device = texture->device;
    VkImageViewCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
        .image = texture->image,
        .viewType = type,
        .format = texture->format,
        .subresourceRange = {texture->aspect, slot->key.mip, 1, slot->key.layer, 1},
    };
    return bvk_check(device, device->vk.CreateImageView(device->device, &create, NULL, &slot->view), "vkCreateImageView", error);
}

static VkImageView bvk_texture_view(BtrcGpuTexture* texture, uint32_t layer, uint32_t mip, BtrcGpuError* error) {
    BvkView* slot = bvk_cached_view(texture, layer, mip, error);
    return slot != NULL ? slot->view : VK_NULL_HANDLE;
}

#if defined(__linux__) && !defined(__ANDROID__)
/* ---- DMA-BUF import ------------------------------------------------ */

/* Imports one buffer of the image: the whole image, or with `aspect` one
 * memory plane of a disjoint image. The descriptor is duplicated; Vulkan
 * owns the copy once the import succeeds. */
static bool bvk_import_plane(BtrcGpuTexture* texture, int fd, VkImageAspectFlagBits aspect, VkDeviceMemory* memory, uint64_t* size, BtrcGpuError* error) {
    BtrcGpuDevice* device = texture->device;
    VkMemoryFdPropertiesKHR fdProperties = {.sType = VK_STRUCTURE_TYPE_MEMORY_FD_PROPERTIES_KHR};
    VkResult result = device->vk.GetMemoryFdPropertiesKHR(device->device, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT, fd, &fdProperties);
    if (!bvk_check(device, result, "reading a DMA-BUF's memory types", error)) { return false; }
    VkImagePlaneMemoryRequirementsInfo planeInfo = {.sType = VK_STRUCTURE_TYPE_IMAGE_PLANE_MEMORY_REQUIREMENTS_INFO, .planeAspect = aspect};
    VkImageMemoryRequirementsInfo2 requirementsInfo = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_REQUIREMENTS_INFO_2,
        .pNext = aspect != 0 ? &planeInfo : NULL,
        .image = texture->image,
    };
    VkMemoryRequirements2 requirements = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2};
    device->vk.GetImageMemoryRequirements2(device->device, &requirementsInfo, &requirements);
    uint32_t type = bvk_memory_type(device, fdProperties.memoryTypeBits & requirements.memoryRequirements.memoryTypeBits, 0, 0);
    if (type == UINT32_MAX) {
        bvk_fail(error, BTRC_GPU_UNSUPPORTED, "Vulkan: no memory type of device '%s' holds this DMA-BUF", device->info.name);
        return false;
    }
    /* A unit that fixed its feature macros before this file (strict C11
     * includes first) lacks the POSIX 2008 F_DUPFD_CLOEXEC. */
#if defined(F_DUPFD_CLOEXEC)
    int copy = fcntl(fd, F_DUPFD_CLOEXEC, 0);
#else
    int copy = fcntl(fd, F_DUPFD, 0);
    if (copy >= 0 && fcntl(copy, F_SETFD, FD_CLOEXEC) != 0) {
        close(copy);
        copy = -1;
    }
#endif
    if (copy < 0) {
        bvk_fail(error, BTRC_GPU_INTERNAL, "Vulkan: cannot duplicate a DMA-BUF descriptor");
        return false;
    }
    VkMemoryDedicatedAllocateInfo dedicated = {.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = texture->image};
    VkImportMemoryFdInfoKHR import = {
        .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR,
        /* A disjoint image's planes cannot share one dedicated allocation. */
        .pNext = aspect == 0 ? &dedicated : NULL,
        .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
        .fd = copy,
    };
    VkMemoryAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = &import,
        .allocationSize = requirements.memoryRequirements.size,
        .memoryTypeIndex = type,
    };
    result = bvk_memory_allocate(device, &allocate, memory, size);
    if (result != VK_SUCCESS) { close(copy); }
    return bvk_check(device, result, "importing a DMA-BUF", error);
}

static BtrcGpuTexture* bvk_texture_import_dmabuf(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, const BtrcGpuDmaBufDescriptor* image, BtrcGpuError* error) {
    BvkDmaImport plan;
    BtrcGpuTexture* texture = bvk_import_record(device, descriptor, image, &plan, error);
    if (texture == NULL) { return NULL; }
    VkSubresourceLayout layouts[4];
    memset(layouts, 0, sizeof layouts);
    for (uint32_t plane = 0; plane < image->planeCount; plane++) {
        layouts[plane].offset = image->planes[plane].offset;
        layouts[plane].rowPitch = image->planes[plane].stride;
    }
    VkImageDrmFormatModifierExplicitCreateInfoEXT layout = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_EXPLICIT_CREATE_INFO_EXT,
        .drmFormatModifier = image->modifier,
        .drmFormatModifierPlaneCount = image->planeCount,
        .pPlaneLayouts = layouts,
    };
    VkExternalMemoryImageCreateInfo external = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .pNext = &layout,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkImageCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = &external,
        .flags = plan.disjoint ? VK_IMAGE_CREATE_DISJOINT_BIT : 0,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = texture->format,
        .extent = {image->width, image->height, 1u},
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT,
        .usage = plan.usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        /* External memory starts UNDEFINED (VUID-VkImageCreateInfo-pNext-01443);
         * the producer's contents are kept by the first barrier, which
         * acquires the image from the foreign queue family in GENERAL. */
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    bool imported = bvk_check(device, device->vk.CreateImage(device->device, &create, NULL, &texture->image), "creating a DMA-BUF image", error);
    if (imported && !plan.disjoint) {
        imported = bvk_import_plane(texture, image->planes[0].fd, 0, &texture->memory, &texture->memorySize, error)
            && bvk_check(device, device->vk.BindImageMemory(device->device, texture->image, texture->memory, 0), "binding a DMA-BUF", error);
    } else if (imported) {
        static const VkImageAspectFlagBits aspects[4] = {
            VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT, VK_IMAGE_ASPECT_MEMORY_PLANE_1_BIT_EXT,
            VK_IMAGE_ASPECT_MEMORY_PLANE_2_BIT_EXT, VK_IMAGE_ASPECT_MEMORY_PLANE_3_BIT_EXT,
        };
        VkBindImagePlaneMemoryInfo planes[4];
        VkBindImageMemoryInfo binds[4];
        for (uint32_t plane = 0; imported && plane < image->planeCount; plane++) {
            VkDeviceMemory* memory = plane == 0 ? &texture->memory : &texture->planeMemory[plane - 1];
            uint64_t* size = plane == 0 ? &texture->memorySize : &texture->planeMemorySize[plane - 1];
            imported = bvk_import_plane(texture, image->planes[plane].fd, aspects[plane], memory, size, error);
            if (imported && plane > 0) { texture->planeMemoryCount = plane; }
            planes[plane] = (VkBindImagePlaneMemoryInfo){.sType = VK_STRUCTURE_TYPE_BIND_IMAGE_PLANE_MEMORY_INFO, .planeAspect = aspects[plane]};
            binds[plane] = (VkBindImageMemoryInfo){.sType = VK_STRUCTURE_TYPE_BIND_IMAGE_MEMORY_INFO, .pNext = &planes[plane], .image = texture->image, .memory = *memory};
        }
        imported = imported && bvk_check(device, device->vk.BindImageMemory2(device->device, image->planeCount, binds), "binding a DMA-BUF's planes", error);
    }
    return bvk_texture_commit(texture, imported, error);
}

/* ---- DMA-BUF export (texture_create_shared) ------------------------ */

static BtrcGpuTexture* bvk_texture_create_shared(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuSharedTexture* shared, BtrcGpuError* error) {
    BvkDmaExport plan;
    BtrcGpuTexture* texture = bvk_export_record(device, descriptor, &plan, error);
    if (texture == NULL) { return NULL; }
    bool useDrmModifier = plan.layouts.count != 0u;
    VkImageDrmFormatModifierListCreateInfoEXT modList = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_LIST_CREATE_INFO_EXT,
        .drmFormatModifierCount = plan.layouts.count,
        .pDrmFormatModifiers = plan.layouts.modifiers,
    };
    VkExternalMemoryImageCreateInfo external = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .pNext = useDrmModifier ? &modList : NULL,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkImageCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = &external,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = texture->format,
        .extent = {descriptor->width, descriptor->height, 1u},
        .mipLevels = 1u,
        .arrayLayers = 1u,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = useDrmModifier ? VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT : VK_IMAGE_TILING_LINEAR,
        .usage = plan.usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkResult result = bvk_allocate_image(texture, &create);
    int fd = -1;
    if (result == VK_SUCCESS) {
        VkMemoryGetFdInfoKHR getFd = {
            .sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR,
            .memory = texture->memory,
            .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
        };
        result = device->vk.GetMemoryFdKHR(device->device, &getFd, &fd);
    }
    if (result == VK_SUCCESS) { bvk_own_export(texture, fd); }
    uint64_t modifier = 0;
    VkSubresourceLayout layout = {0};
    if (result == VK_SUCCESS && useDrmModifier) {
        VkImageDrmFormatModifierPropertiesEXT properties = {.sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_PROPERTIES_EXT};
        result = device->vk.GetImageDrmFormatModifierPropertiesEXT(device->device, texture->image, &properties);
        modifier = properties.drmFormatModifier;
    }
    if (result == VK_SUCCESS) {
        VkImageSubresource sub = {.aspectMask = useDrmModifier ? VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT : VK_IMAGE_ASPECT_COLOR_BIT};
        device->vk.GetImageSubresourceLayout(device->device, texture->image, &sub, &layout);
    }
    bool bound = bvk_check(device, result, "creating a shared DMA-BUF texture", error);
    texture = bvk_texture_commit(texture, bound, error);
    if (texture != NULL) { bvk_share_image(shared, texture, plan.fourcc, layout.rowPitch, layout.offset, modifier); }
    return texture;
}
#endif

static bool bvk_create_sampler(BtrcGpuSampler* sampler, const BtrcGpuSamplerDescriptor* descriptor, BtrcGpuError* error) {
    BtrcGpuDevice* device = sampler->device;
    BvkSampling plan = bvk_sampling(descriptor, device->anisotropy, device->limits.maxSamplerAnisotropy);
    VkSamplerCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO,
        .magFilter = plan.mag,
        .minFilter = plan.min,
        .mipmapMode = plan.mip,
        .addressModeU = bvk_address(descriptor->addressU),
        .addressModeV = bvk_address(descriptor->addressV),
        .addressModeW = bvk_address(descriptor->addressW),
        .anisotropyEnable = plan.anisotropic,
        .maxAnisotropy = plan.anisotropy,
        .maxLod = VK_LOD_CLAMP_NONE,
    };
    return bvk_check(device, device->vk.CreateSampler(device->device, &create, NULL, &sampler->sampler), "vkCreateSampler", error);
}

static void bvk_destroy_sampler(BtrcGpuSampler* sampler) {
    sampler->device->vk.DestroySampler(sampler->device->device, sampler->sampler, NULL);
}

/* ------------------------------------------------------------------ */
/* Occlusion query pools                                               */
/* ------------------------------------------------------------------ */

static bool bvk_create_queries(BtrcGpuOcclusionPool* pool, BtrcGpuError* error) {
    BtrcGpuDevice* device = pool->device;
    VkQueryPoolCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
        .queryType = VK_QUERY_TYPE_OCCLUSION,
        .queryCount = pool->count,
    };
    return bvk_check(device, device->vk.CreateQueryPool(device->device, &create, NULL, &pool->pool), "vkCreateQueryPool", error);
}

static void bvk_destroy_queries(BtrcGpuOcclusionPool* pool) {
    pool->device->vk.DestroyQueryPool(pool->device->device, pool->pool, NULL);
}

static bool bvk_read_queries(BtrcGpuDevice* device, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count,
                             uint64_t* samples, BtrcGpuError* error) {
    VkResult result = device->vk.GetQueryPoolResults(device->device, pool->pool, first, count,
        (size_t)count * sizeof(uint64_t), samples, sizeof(uint64_t), VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT);
    return bvk_check(device, result, "vkGetQueryPoolResults", error);
}

/* ------------------------------------------------------------------ */
/* Pipelines                                                           */
/* ------------------------------------------------------------------ */

static bool bvk_set_layout(BtrcGpuPipeline* pipeline, uint32_t stage, const VkDescriptorSetLayoutBinding* bindings, uint32_t count, BtrcGpuError* error) {
    BtrcGpuDevice* device = pipeline->device;
    VkDescriptorSetLayoutCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .flags = pipeline->pushStage[stage] ? VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR : 0u,
        .bindingCount = count,
        .pBindings = bindings,
    };
    return bvk_check(device, device->vk.CreateDescriptorSetLayout(device->device, &create, NULL, &pipeline->setLayouts[stage]), "vkCreateDescriptorSetLayout", error);
}

static int bvk_create_module(BtrcGpuPipeline* pipeline, uint32_t stage, const uint32_t* words, size_t codeSize, const char* entry) {
    BtrcGpuDevice* device = pipeline->device;
    VkShaderModuleCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = codeSize,
        .pCode = words,
    };
    VkShaderModule module = VK_NULL_HANDLE;
    VkResult result = device->vk.CreateShaderModule(device->device, &create, NULL, &module);
    if (result == VK_SUCCESS) {
        pipeline->modules[stage] = module;
        pipeline->entries[stage] = entry;
    }
    return result;
}

static uint32_t bvk_release_program(BtrcGpuPipeline* pipeline) {
    BtrcGpuDevice* device = pipeline->device;
    /* A render pipeline's first variant is `pipeline` itself. */
    for (uint32_t index = 0; index < pipeline->variantCount; index++) {
        if (pipeline->variants[index].pipeline != pipeline->pipeline) { device->vk.DestroyPipeline(device->device, pipeline->variants[index].pipeline, NULL); }
    }
    if (pipeline->pipeline != VK_NULL_HANDLE) { device->vk.DestroyPipeline(device->device, pipeline->pipeline, NULL); }
    if (pipeline->layout != VK_NULL_HANDLE) { device->vk.DestroyPipelineLayout(device->device, pipeline->layout, NULL); }
    return device->descriptorCache != NULL && device->cacheDescriptorPool != VK_NULL_HANDLE ? BVK_DESCRIPTOR_CACHE : 0u;
}

static void bvk_release_stage(BtrcGpuPipeline* pipeline, uint32_t stage) {
    BtrcGpuDevice* device = pipeline->device;
    if (pipeline->setLayouts[stage] != VK_NULL_HANDLE) { device->vk.DestroyDescriptorSetLayout(device->device, pipeline->setLayouts[stage], NULL); }
    if (pipeline->modules[stage] != VK_NULL_HANDLE) { device->vk.DestroyShaderModule(device->device, pipeline->modules[stage], NULL); }
}

static bool bvk_create_layout(BtrcGpuPipeline* pipeline, BtrcGpuError* error) {
    BtrcGpuDevice* device = pipeline->device;
    VkPipelineLayoutCreateInfo layout = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = pipeline->stageCount,
        .pSetLayouts = pipeline->setLayouts,
    };
    return bvk_check(device, device->vk.CreatePipelineLayout(device->device, &layout, NULL, &pipeline->layout), "vkCreatePipelineLayout", error);
}

static bool bvk_compute_build(BtrcGpuPipeline* pipeline, BtrcGpuError* error) {
    BtrcGpuDevice* device = pipeline->device;
    const BtrcGpuShaderDescriptor* shader = pipeline->shaders[0];
    VkComputePipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {
            .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = VK_SHADER_STAGE_COMPUTE_BIT,
            .module = pipeline->modules[0],
            .pName = pipeline->entries[0],
            .pSpecializationInfo = shader->specializationCount == 0u ? NULL : &pipeline->specializations[0],
        },
        .layout = pipeline->layout,
    };
    VkResult result = device->vk.CreateComputePipelines(device->device, device->pipelineCache, 1, &create, NULL, &pipeline->pipeline);
    device->vk.DestroyShaderModule(device->device, pipeline->modules[0], NULL);
    pipeline->modules[0] = VK_NULL_HANDLE;
    pipeline->entries[0] = NULL;
    if (!bvk_check(device, result, "vkCreateComputePipelines", error)) { return false; }
    atomic_store_explicit(&device->pipelineCacheDirty, true, memory_order_release);
    return true;
}

/* The render pass for a key, made once per device. Attachments are the
 * colors in order, then the resolve targets of those that have one, then
 * depth-stencil. Every attachment enters and leaves in its attachment
 * layout: the encoder puts the transitions around the pass itself. */
static bool bvk_create_pass(BtrcGpuDevice* device, BvkPass* slot, const BvkPassKey* key, BtrcGpuError* error) {
    VkAttachmentDescription attachments[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
    VkAttachmentReference colors[BTRC_GPU_MAX_COLOR_TARGETS];
    VkAttachmentReference resolves[BTRC_GPU_MAX_COLOR_TARGETS];
    VkAttachmentReference depth;
    bool resolving;
    uint32_t count = bvk_attachments(key, attachments, colors, resolves, &depth, &resolving);
    VkSubpassDescription subpass = {
        .pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS,
        .colorAttachmentCount = key->colorCount,
        .pColorAttachments = key->colorCount > 0u ? colors : NULL,
        .pResolveAttachments = resolving ? resolves : NULL,
        .pDepthStencilAttachment = key->depth != VK_FORMAT_UNDEFINED ? &depth : NULL,
    };
    VkRenderPassCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO,
        .attachmentCount = count,
        .pAttachments = attachments,
        .subpassCount = 1,
        .pSubpasses = &subpass,
    };
    return bvk_check(device, device->vk.CreateRenderPass(device->device, &create, NULL, &slot->pass), "vkCreateRenderPass", error);
}

static VkRenderPass bvk_render_pass(BtrcGpuDevice* device, const BvkPassKey* key, BtrcGpuError* error) {
    BvkPass* slot = bvk_cached_pass(device, key, error);
    return slot != NULL ? slot->pass : VK_NULL_HANDLE;
}

/* The VkPipeline of a render pipeline for passes that resolve the color
 * targets in `resolveMask`. Its render pass differs from the batch's only in
 * load and store actions, which compatibility ignores. */
static bool bvk_render_pipeline_build(BtrcGpuPipeline* pipeline, BvkVariant* slot, BtrcGpuError* error) {
    BtrcGpuDevice* device = pipeline->device;
    const BtrcGpuRenderPipelineDescriptor* descriptor = &pipeline->render;
    BvkPassKey key;
    memset(&key, 0, sizeof key);
    bvk_compatible_pass(&key, descriptor, slot->resolveMask, bvk_formats, BVK_FORMAT_COUNT);
    VkRenderPass pass = bvk_render_pass(device, &key, error);
    if (pass == VK_NULL_HANDLE) { return false; }
    uint32_t stageCount = 0u;
    VkPipelineShaderStageCreateInfo stages[3];
    for (uint32_t index = 0u; index < pipeline->stageCount; index++) {
        if (!bvk_active_stage(pipeline, index)) { continue; }
        const BtrcGpuShaderDescriptor* shader = pipeline->shaders[index];
        stages[stageCount++] = (VkPipelineShaderStageCreateInfo){
            .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = bvk_shader_stage(shader->stage),
            .module = pipeline->modules[index],
            .pName = pipeline->entries[index],
            .pSpecializationInfo = shader->specializationCount == 0u ? NULL : &pipeline->specializations[index],
        };
    }

    const BtrcGpuShaderDescriptor* vertex = descriptor->vertex;
    VkVertexInputBindingDescription buffers[BTRC_GPU_MAX_VERTEX_BUFFERS];
    VkVertexInputAttributeDescription attributes[BTRC_GPU_MAX_VERTEX_ATTRIBUTES];
    uint32_t bufferCount = bvk_vertex_buffers(vertex, buffers);
    uint32_t attributeCount = bvk_vertex_attributes(vertex, attributes);
    VkPipelineVertexInputStateCreateInfo input = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO,
        .vertexBindingDescriptionCount = bufferCount,
        .pVertexBindingDescriptions = buffers,
        .vertexAttributeDescriptionCount = attributeCount,
        .pVertexAttributeDescriptions = attributes,
    };
    VkPipelineInputAssemblyStateCreateInfo assembly = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = bvk_topology(descriptor->topology),
    };
    VkPipelineViewportStateCreateInfo viewport = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO,
        .viewportCount = 1,
        .scissorCount = 1,
    };
    BvkRaster state = bvk_raster(descriptor, key.depth != VK_FORMAT_UNDEFINED);
    VkPipelineRasterizationStateCreateInfo raster = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .polygonMode = VK_POLYGON_MODE_FILL,
        .cullMode = state.cull,
        .frontFace = state.frontFace,
        .lineWidth = 1.0f,
    };
    VkPipelineMultisampleStateCreateInfo multisample = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
        .rasterizationSamples = bvk_samples(descriptor->sampleCount),
    };
    VkPipelineDepthStencilStateCreateInfo depthStencil = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO,
        .depthTestEnable = state.testDepth,
        .depthWriteEnable = state.writeDepth,
        .depthCompareOp = bvk_compare(descriptor->depthCompare),
        .stencilTestEnable = state.testStencil,
        .front = state.front,
        .back = state.back,
        .maxDepthBounds = 1.0f,
    };
    VkPipelineColorBlendStateCreateInfo blend = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
        .attachmentCount = descriptor->colorTargetCount,
        .pAttachments = descriptor->colorTargetCount > 0u ? pipeline->blends : NULL,
    };
    const VkDynamicState dynamics[] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR, VK_DYNAMIC_STATE_STENCIL_REFERENCE, VK_DYNAMIC_STATE_BLEND_CONSTANTS};
    VkPipelineDynamicStateCreateInfo dynamic = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO,
        .dynamicStateCount = 4,
        .pDynamicStates = dynamics,
    };
    VkGraphicsPipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
        .stageCount = stageCount,
        .pStages = stages,
        .pVertexInputState = &input,
        .pInputAssemblyState = &assembly,
        .pViewportState = &viewport,
        .pRasterizationState = &raster,
        .pMultisampleState = &multisample,
        .pDepthStencilState = &depthStencil,
        .pColorBlendState = &blend,
        .pDynamicState = &dynamic,
        .layout = pipeline->layout,
        .renderPass = pass,
    };
    VkPipeline built = VK_NULL_HANDLE;
    VkResult result = device->vk.CreateGraphicsPipelines(device->device, device->pipelineCache, 1, &create, NULL, &built);
    if (!bvk_check(device, result, "vkCreateGraphicsPipelines", error)) { return false; }
    slot->pipeline = built;
    if (pipeline->variantCount == 0u) { pipeline->pipeline = built; }
    atomic_store_explicit(&device->pipelineCacheDirty, true, memory_order_release);
    return true;
}

static VkPipeline bvk_render_variant(BtrcGpuPipeline* pipeline, uint32_t resolveMask, BtrcGpuError* error) {
    BvkVariant* variant = bvk_variant(pipeline, resolveMask, error);
    return variant != NULL ? variant->pipeline : VK_NULL_HANDLE;
}

#include "VulkanBatch.h"
#include "VulkanSurface.h"

/* ------------------------------------------------------------------ */
/* The table                                                           */
/* ------------------------------------------------------------------ */

static const BtrcGpuRenderStageDriver bvk_driver = {
    .version = BTRC_GPU_RENDER_STAGES_API,
    .size = sizeof(BtrcGpuRenderStageDriver),
    .create = bvk_render_stages_create,
    .draw_mesh = NULL,
    .draw_mesh_indirect = NULL,
    .base = {
        .abi = BTRC_GPU_DRIVER_ABI,
        .backend = BTRC_GPU_BACKEND_VULKAN,
        .name = "vulkan",
        .available = bvk_available,
        .device_open = bvk_device_open,
        .device_close = bvk_device_close,
        .device_info = bvk_device_info,
        .device_wait_idle = bvk_device_wait_idle,
        .buffer_create = bvk_buffer_create,
        .buffer_wrap_host = bvk_buffer_wrap_host,
        .buffer_destroy = bvk_buffer_destroy,
        .buffer_contents = bvk_buffer_contents,
        .buffer_did_modify = bvk_buffer_did_modify,
        .texture_create = bvk_texture_create,
        .texture_destroy = bvk_texture_destroy,
        .sampler_create = bvk_sampler_create,
        .sampler_destroy = bvk_sampler_destroy,
        .compute_pipeline_create = bvk_compute_pipeline_create,
        .render_pipeline_create = bvk_render_pipeline_create,
        .pipeline_destroy = bvk_pipeline_destroy,
        .batch_begin = bvk_batch_begin,
        .batch_discard = bvk_batch_discard,
        .batch_submit = bvk_batch_submit,
        .batch_dispatch = bvk_batch_dispatch,
        .batch_dispatch_indirect = bvk_batch_dispatch_indirect,
        .batch_copy_buffer = bvk_batch_copy_buffer,
        .batch_copy_texture = bvk_batch_copy_texture,
        .batch_copy_buffer_to_texture = bvk_batch_copy_buffer_to_texture,
        .batch_copy_texture_to_buffer = bvk_batch_copy_texture_to_buffer,
        .batch_generate_mipmaps = bvk_batch_generate_mipmaps,
        .batch_render_begin = bvk_batch_render_begin,
        .batch_render_end = bvk_batch_render_end,
        .batch_set_viewport = bvk_batch_set_viewport,
        .batch_set_scissor = bvk_batch_set_scissor,
        .batch_set_stencil_reference = bvk_batch_set_stencil_reference,
        .batch_set_vertex_buffer = bvk_batch_set_vertex_buffer,
        .batch_set_index_buffer = bvk_batch_set_index_buffer,
        .batch_draw = bvk_batch_draw,
        .batch_draw_indexed = bvk_batch_draw_indexed,
        .batch_draw_indirect = bvk_batch_draw_indirect,
        .batch_present = bvk_batch_present,
        .fence_state = bvk_fence_state,
        .fence_wait = bvk_fence_wait,
        .fence_destroy = bvk_fence_destroy,
        .surface_create = bvk_surface_create,
        .surface_configure = bvk_surface_configure,
        .surface_acquire = bvk_surface_acquire,
        .surface_discard = bvk_surface_discard,
        .surface_destroy = bvk_surface_destroy,
        .blas_gemm = NULL,
        .fused_pipeline_create = bvk_fused_pipeline_create,
        .surface_capabilities = bvk_surface_capabilities,
        .fence_gpu_time = bvk_fence_gpu_time,
#if defined(__linux__) && !defined(__ANDROID__)
        .texture_import_dmabuf = bvk_texture_import_dmabuf,
#else
        .texture_import_dmabuf = NULL,
#endif
        .batch_present_damaged = bvk_batch_present_damaged,
#if defined(__linux__) && !defined(__ANDROID__)
        .texture_create_shared = bvk_texture_create_shared,
        .batch_texture_share = bvk_batch_texture_share,
#else
        .texture_create_shared = NULL,
        .batch_texture_share = NULL,
#endif
        .batch_set_blend_constants = bvk_batch_set_blend_constants,
        .batch_set_stencil_reference_separate = bvk_batch_set_stencil_reference_separate,
        .occlusion_pool_create = bvk_occlusion_pool_create,
        .occlusion_pool_destroy = bvk_occlusion_pool_destroy,
        .occlusion_pool_reset = bvk_occlusion_pool_reset,
        .batch_occlusion_reset = bvk_batch_occlusion_reset,
        .batch_occlusion_begin = bvk_batch_occlusion_begin,
        .batch_occlusion_end = bvk_batch_occlusion_end,
        .occlusion_pool_read = bvk_occlusion_pool_read,
        .buffer_set_readback_limit = bvk_buffer_set_readback_limit,
        .batch_note_readback_range = bvk_batch_note_readback_range,
    },
};

const BtrcGpuDriver* btrc_gpu_vulkan_driver(void) { return &bvk_driver.base; }
