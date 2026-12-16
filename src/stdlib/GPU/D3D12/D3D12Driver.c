/* The Direct3D 12 backend of the btrc GPU driver.
 *
 * One translation unit: this file and the private headers beside it, which
 * it includes in order (D3D12Api.h, D3D12Batch.h, D3D12Surface.h). It
 * exports `btrc_gpu_d3d12_driver`, the table of
 * src/runtime/gpu/btrc_gpu_driver.h, and consumes DXBC payloads (shader
 * model 5.0) that btrc's own compiler writes. Every root signature and input
 * layout is built from the shader and pipeline descriptors with the
 * conventions of docs/design/gpu-d3d12.md, section 4; nothing is reflected
 * from the bytecode.
 *
 * Loading. Nothing here is linked against Direct3D: d3d12.dll and dxgi.dll
 * are loaded at run time (D3D12Api.h). `device_open` takes the adapter the
 * descriptor names, else the first hardware adapter that creates a feature
 * level 11.0 device, else WARP. BTRC_GPU_D3D12_WARP=1 forces WARP and
 * BTRC_GPU_D3D12_DEBUG=1 enables the debug layer when it is installed.
 *
 * Storage modes (BtrcGpuStorageMode):
 *
 *   DEVICE    a default-heap buffer; no host address.
 *   SHARED    a custom heap in the CPU's memory pool (L0) with write-back
 *             pages, mapped for the buffer's life. Shaders read and write it
 *             through root descriptors like any buffer, so the host's writes
 *             before a submission and the device's writes before a fence are
 *             visible without copies. Zero-copy on UMA adapters, WARP
 *             included; over the bus on a discrete one.
 *   UPLOAD    an upload-heap buffer, mapped; always in GENERIC_READ.
 *   READBACK  a readback-heap buffer, mapped; always in COPY_DEST.
 *
 * The upload ring. Uniform block images are copied, when a command is
 * recorded, into mapped upload-heap chunks the device recycles: a batch takes
 * chunks from the device's free list and returns them when its work
 * completes. A stage's block is bound as a root SRV at its ring address.
 *
 * Barriers. A batch records commands and encodes them into one direct
 * command list at `batch_submit`. Encoding walks the list in order with the
 * state of every texture subresource (kept across batches) and of every
 * buffer (which Direct3D 12 returns to COMMON at the end of each
 * ExecuteCommandLists, so it starts every batch there), and puts the
 * transition and UAV barriers a command's accesses need before it.
 *
 * Waiting. Each submission signals the next value of the device's one
 * ID3D12Fence. A fence is that value: `fence_wait` registers an event with
 * SetEventOnCompletion and waits for it until the caller's deadline; running
 * out of time is reported as pending, never as failure.
 *
 * Lifetime. Destroying an object a batch still uses defers the release until
 * that batch's work completes (or the batch is discarded).
 *
 * Threads. A device is externally synchronized. Fence state and wait and
 * `device_wait_idle` share a locked pool of completion events. A timed-out
 * registration returns to the pool only after the fence signals it.
 *
 * Strict C11; compiles with -pedantic-errors -Wall -Wextra -Werror.
 */
#include "D3D12Api.h"
#include "../../System/Platform/Windows/PerformanceClock.h"
#include "D3D12Shaders.h"

#include "../../../runtime/gpu/btrc_gpu_cache.h"
#include "../../../runtime/gpu/btrc_gpu_driver.h"
#include "../../../runtime/gpu/gpu_telemetry_bridge.h"

static void bdx_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...);
struct BdxFormat;
static const struct BdxFormat* bdx_format(uint32_t format);
static bool bdx_buffer_allocate(BtrcGpuBuffer* buffer, uint64_t size, BtrcGpuError* error);
static bool bdx_texture_allocate(BtrcGpuTexture* texture, BtrcGpuError* error);
static bool bdx_texture_views(BtrcGpuTexture* texture, BtrcGpuError* error);
static bool bdx_allocate_targets(BtrcGpuTexture* texture, BtrcGpuError* error);
static size_t bdx_target_address(BtrcGpuTexture* texture, uint32_t slot);
static void bdx_write_target(BtrcGpuTexture* texture, uint32_t layer, uint32_t mip, size_t address);
struct BdxSamplerPlan;
static ID3D12DescriptorHeap* bdx_make_sampler(BtrcGpuDevice* device, struct BdxSamplerPlan plan, BtrcGpuError* error);
struct BdxQueryStorage;
static struct BdxQueryStorage bdx_query_storage(BtrcGpuDevice* device, uint32_t count, bool timestamps, BtrcGpuError* error);
static void bdx_unmap(ID3D12Resource* resource, bool readOnly);
struct BdxDeviceMetadata;
struct BdxAdapter;
static BtrcGpuDevice* bdx_allocate_device(void);
static struct BdxDeviceMetadata* bdx_metadata(BtrcGpuDevice* device);
static bool bdx_create_factory(BtrcGpuDevice* device, BtrcGpuError* error);
static bool bdx_create_queue(BtrcGpuDevice* device, BtrcGpuError* error);
static struct BdxAdapter bdx_describe_adapter(BtrcGpuDevice* device, BtrcGpuDeviceInfo* info);
static bool bdx_has_fence(BtrcGpuDevice* device);
static void bdx_release_device(BtrcGpuDevice* device);
static void bdx_dispose_device(BtrcGpuDevice* device);
static bool bdx_try_adapter(BtrcGpuDevice* device, IDXGIAdapter1* adapter);
static IDXGIFactory6* bdx_ordered_factory(BtrcGpuDevice* device);
static IDXGIAdapter1* bdx_next_adapter(BtrcGpuDevice* device, IDXGIFactory6* ordered, uint32_t index, bool lowPower);
static bool bdx_is_hardware(IDXGIAdapter1* adapter);
static IDXGIAdapter1* bdx_warp_adapter(BtrcGpuDevice* device, BtrcGpuError* error);
static bool bdx_supports_samples(BtrcGpuDevice* device, uint32_t format, uint32_t count);
struct BdxEvents;
static struct BdxEvents* bdx_lock_events(BtrcGpuDevice* device);
static void bdx_unlock_events(BtrcGpuDevice* device);
static uint64_t bdx_fence_value(BtrcGpuDevice* device);
static bool bdx_removed(BtrcGpuDevice* device);
static BtrcGpuFenceState bdx_lost(BtrcGpuDevice* device, BtrcGpuError* error);
static void* bdx_create_event(BtrcGpuError* error);
static bool bdx_signal_event(BtrcGpuDevice* device, uint64_t value, void* event, BtrcGpuError* error);
static uint32_t bdx_wait_event(void* event, uint32_t milliseconds, BtrcGpuError* error);
struct BdxRootPlan;
struct BdxRasterPlan;
static bool bdx_create_root(BtrcGpuPipeline* pipeline, const struct BdxRootPlan* plan, BtrcGpuError* error);
static bool bdx_compute_state(BtrcGpuPipeline* pipeline, const BtrcGpuShaderDescriptor* shader, const BtrcGpuShaderPayload* payload, const void* bytes, size_t size, BtrcGpuError* error);
static void bdx_save_state(BtrcGpuPipeline* pipeline, const char* path, size_t limit);
static uint64_t bdx_cache_seed(void) { return BTRC_GPU_CACHE_FNV_OFFSET; }
struct BdxMipCache;
static struct BdxMipCache* bdx_mip_cache(BtrcGpuDevice* device);
static ID3D12PipelineState* bdx_mip_state(BtrcGpuDevice* device, uint32_t format, uint32_t variant, BtrcGpuError* error);
static bool bdx_render_state(BtrcGpuPipeline* pipeline, const BtrcGpuRenderPipelineDescriptor* descriptor,
    const BtrcGpuShaderPayload* vertexPayload, const BtrcGpuShaderPayload* pixelPayload, const struct BdxRasterPlan* plan, BtrcGpuError* error);

static bool bdx_valid_target(const void* target);
static bool bdx_tearable(BtrcGpuDevice* device);
static bool bdx_surface_make(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error);
static bool bdx_surface_resize(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error);
static bool bdx_surface_buffer(BtrcGpuTexture* texture, uint32_t index, BtrcGpuError* error);
static void bdx_surface_attach(BtrcGpuSurface* surface, bool attach);
static bool bdx_surface_supports(BtrcGpuSurface* surface, uint32_t format);
static bool bdx_surface_set_space(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error);
static bool bdx_surface_hdr(BtrcGpuSurface* surface);
static uint32_t bdx_surface_poll(BtrcGpuSurface* surface, BtrcGpuError* error);
static uint32_t bdx_present(BtrcGpuSurface* surface, uint32_t interval, bool tearing, const BtrcGpuDamageRect* rects, uint32_t count);

struct BdxPass;
struct BdxChunk;
struct BdxBatchPool;
static struct BdxBatchPool* bdx_batch_pool(BtrcGpuDevice* device);
static struct BdxChunk* bdx_chunk_allocate(BtrcGpuDevice* device, uint64_t size, BtrcGpuError* error);
static bool bdx_prepare_view(BtrcGpuTexture* texture, uint32_t slice, uint32_t mip, BtrcGpuError* error);
static ID3D12CommandSignature* bdx_create_draw_signature(BtrcGpuPipeline* pipeline, bool indexed, BtrcGpuError* error);
static struct BdxPass* bdx_pass_views(BtrcGpuBatch* batch, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error);
static void bdx_batch_native_release(BtrcGpuBatch* batch);
struct BdxEncoder;
static uint64_t bdx_encoding(const struct BdxEncoder* encoder);
static void bdx_transition(struct BdxEncoder* encoder, ID3D12Resource* resource, UINT subresource, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after);
static void bdx_uav_barrier(struct BdxEncoder* encoder, ID3D12Resource* resource);
struct BdxFenceInfo;
struct BdxCommands;
static inline _Atomic(uint64_t)* bdx_allocation_word(BtrcGpuDevice* owner);
static inline _Atomic(uint64_t)* bdx_submission_word(BtrcGpuDevice* owner);
static inline _Atomic(bool)* bdx_loss_word(BtrcGpuDevice* owner);
static inline _Atomic(bool)* bdx_fence_guard(BtrcGpuDevice* owner);
static inline _Atomic(uint64_t)* bdx_query_word(BtrcGpuDevice* owner, uint32_t slot);
static inline _Atomic(uint32_t)* bdx_fence_refs(BtrcGpuFence* owner);
static inline _Atomic(bool)* bdx_fence_report(BtrcGpuFence* owner);
static inline _Atomic(uint64_t)* bdx_fence_time(BtrcGpuFence* owner);
static inline _Atomic(uint64_t)* bdx_fence_previous(BtrcGpuFence* owner);
static struct BdxFenceInfo* bdx_fence_info(BtrcGpuFence* fence);
static BtrcGpuFence* bdx_new_fence(void);
static struct BdxCommands* bdx_commands_take(BtrcGpuDevice* device, BtrcGpuError* error);
static bool bdx_record_list(BtrcGpuBatch* batch, struct BdxFenceInfo* info, BtrcGpuError* error);
static void bdx_execute_list(BtrcGpuBatch* batch);
static bool bdx_signal_queue(BtrcGpuDevice* device, uint64_t value, BtrcGpuError* error);

#define bdx_read_mask() (D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER | D3D12_RESOURCE_STATE_INDEX_BUFFER \
    | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE \
    | D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT | D3D12_RESOURCE_STATE_COPY_SOURCE | D3D12_RESOURCE_STATE_DEPTH_READ \
    | D3D12_RESOURCE_STATE_RESOLVE_SOURCE)
#define bdx_shader_read() (D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE)
#define bdx_unordered() D3D12_RESOURCE_STATE_UNORDERED_ACCESS
#define bdx_load_error() bdx.failure
#define bdx_fail_name bdx_fail
#define bdx_fail_named_value bdx_fail
#define bdx_fail_index bdx_fail
#define bdx_fail_value bdx_fail
#define bdx_fail_pair bdx_fail
#define bdx_cache_limit btrc_gpu_cache_max_bytes
#define bdx_cache_read btrc_gpu_cache_read_file
#define bdx_cache_remove btrc_gpu_cache_remove
#define bdx_cache_root btrc_gpu_cache_resolve_dir
#define bdx_cache_mkdir btrc_gpu_cache_mkdir_p
#define bdx_cache_app btrc_gpu_cache_app_key
#define bdx_cache_path snprintf
#define bdx_hash btrc_gpu_cache_fnv1a64
#include "D3D12Policy.generated.h"
#undef bdx_cache_limit
#undef bdx_cache_read
#undef bdx_cache_remove
#undef bdx_cache_root
#undef bdx_cache_mkdir
#undef bdx_cache_app
#undef bdx_cache_path
#undef bdx_hash
#undef bdx_read_mask
#undef bdx_shader_read
#undef bdx_unordered
#undef bdx_load_error
#undef bdx_fail_name
#undef bdx_fail_named_value
#undef bdx_fail_index
#undef bdx_fail_value
#undef bdx_fail_pair

/* ------------------------------------------------------------------ */
/* Records                                                             */
/* ------------------------------------------------------------------ */

/* Descriptors in one shader-visible heap page. */
#define BDX_VIEW_PAGE 4096u
#define BDX_SAMPLER_PAGE 512u
/* A root signature holds at most 64 DWORDs. */
#define BDX_ROOT_DWORDS ((unsigned)BdxLimits_BDX_ROOT_DWORDS)
/* Placement rules of CopyTextureRegion's buffer footprints. */
#define BDX_PITCH_ALIGNMENT 256u
#define BDX_PLACEMENT_ALIGNMENT 512u

/* One shader-visible descriptor heap of a batch. */
typedef struct BdxPage {
    struct BdxPage* next;
    ID3D12DescriptorHeap* heap;
    D3D12_CPU_DESCRIPTOR_HANDLE cpu;
    D3D12_GPU_DESCRIPTOR_HANDLE gpu;
    uint32_t capacity;
    uint32_t used;
} BdxPage;

/* A command allocator and the command list recorded with it. */
typedef struct BdxCommands {
    struct BdxCommands* next;
    ID3D12CommandAllocator* allocator;
    ID3D12GraphicsCommandList* list;
} BdxCommands;

struct BtrcGpuFence {
    BdxFenceInfo info;
    _Atomic(uint32_t) refs; /* shared by the caller and the submitted batch */
    atomic_bool reportExecution; /* the first observer emits the sample */
    _Atomic(uint64_t) gpuNs; /* survives reuse of the timestamp slot */
    _Atomic(uint64_t) previousEnd; /* published when the predecessor retires */
};

struct BtrcGpuDevice {
    IDXGIFactory4* factory;
    IDXGIAdapter1* adapter;
    ID3D12Device* device;
    ID3D12CommandQueue* queue;
    ID3D12Fence* fence;
    BdxDeviceMetadata metadata;
    bool tearing; /* DXGI_FEATURE_PRESENT_ALLOW_TEARING */
    UINT viewIncrement;
    UINT samplerIncrement;
    UINT rtvIncrement;
    UINT dsvIncrement;
    /* The sampler a sampled texture bound without one uses. */
    ID3D12DescriptorHeap* defaultSampler;
    ID3D12CommandSignature* dispatchSignature;
    /* What batch_generate_mipmaps draws with, made on first use. */
    ID3D12RootSignature* mipRoot;
    BdxMipCache mipCache;
    _Atomic(uint64_t) submitted;
    _Atomic(uint64_t) allocatedBytes;
    atomic_bool lost;
    CRITICAL_SECTION eventLock;
    BdxEvents events;
    BdxBatchPool batches;
    BdxPage* freeViewPages;
    BdxPage* freeSamplerPages;
    BdxCommands* freeCommands;
    /* Counts batch encodings; a resource remembers the last one that touched
     * it, which tells the encoder a buffer starts this batch in COMMON. */
    uint64_t encodings;
    /* Fence records for reuse; any thread destroys a fence. */
    atomic_bool fenceLock;
    BtrcGpuFence fences[BDX_RECORD_POOL];
    /* GPU timestamps: slot s owns queries 2s and 2s+1, resolved into the
     * mapped readback buffer at the end of the batch's list. A slot's
     * generation changes each time a batch takes it. */
    ID3D12QueryHeap* timestamps;
    ID3D12Resource* timestampReadback;
    _Atomic(uint64_t) queryGeneration[BDX_QUERY_SLOTS];
};

/* Borrow stable storage. The btrc policy owns all ordering and lifetimes. */
static inline _Atomic(uint64_t)* bdx_allocation_word(BtrcGpuDevice* owner) { return &owner->allocatedBytes; }
static inline _Atomic(uint64_t)* bdx_submission_word(BtrcGpuDevice* owner) { return &owner->submitted; }
static inline _Atomic(bool)* bdx_loss_word(BtrcGpuDevice* owner) { return &owner->lost; }
static inline _Atomic(bool)* bdx_fence_guard(BtrcGpuDevice* owner) { return &owner->fenceLock; }
static inline _Atomic(uint64_t)* bdx_query_word(BtrcGpuDevice* owner, uint32_t slot) { return &owner->queryGeneration[slot]; }
static inline _Atomic(uint32_t)* bdx_fence_refs(BtrcGpuFence* owner) { return &owner->refs; }
static inline _Atomic(bool)* bdx_fence_report(BtrcGpuFence* owner) { return &owner->reportExecution; }
static inline _Atomic(uint64_t)* bdx_fence_time(BtrcGpuFence* owner) { return &owner->gpuNs; }
static inline _Atomic(uint64_t)* bdx_fence_previous(BtrcGpuFence* owner) { return &owner->previousEnd; }

/* ------------------------------------------------------------------ */
/* Errors and small helpers                                            */
/* ------------------------------------------------------------------ */

static void bdx_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
    if (error == NULL) { return; }
    error->status = status;
    va_list arguments;
    va_start(arguments, format);
    vsnprintf(error->message, sizeof error->message, format, arguments);
    va_end(arguments);
}

/* Reports a failed Direct3D or DXGI call by name and HRESULT. A removed
 * device is remembered, so every fence of the device reports the failure. */
static bool bdx_check(BtrcGpuDevice* device, HRESULT result, const char* what, BtrcGpuError* error) {
    if (SUCCEEDED(result)) { return true; }
    BdxFailure failure = bdx_hresult((uint32_t)result);
    BtrcGpuStatus status = (BtrcGpuStatus)failure.status;
    if (device != NULL && status == BTRC_GPU_DEVICE_LOST) { bdx_mark_lost(device); }
    if (status != BTRC_GPU_TIMEOUT) { btrcGpuTelemetryEmitError((int32_t)status); }
    bdx_fail(error, status, "Direct3D 12: %s failed: HRESULT 0x%08X (%s)", what, (unsigned)result, failure.name);
    return false;
}

/* The start of a descriptor heap. The C vtable returns the handle through
 * an out parameter. */
static D3D12_CPU_DESCRIPTOR_HANDLE bdx_heap_cpu(ID3D12DescriptorHeap* heap) {
    D3D12_CPU_DESCRIPTOR_HANDLE handle;
    heap->lpVtbl->GetCPUDescriptorHandleForHeapStart(heap, &handle);
    return handle;
}

static D3D12_GPU_DESCRIPTOR_HANDLE bdx_heap_gpu(ID3D12DescriptorHeap* heap) {
    D3D12_GPU_DESCRIPTOR_HANDLE handle;
    heap->lpVtbl->GetGPUDescriptorHandleForHeapStart(heap, &handle);
    return handle;
}

static D3D12_CPU_DESCRIPTOR_HANDLE bdx_cpu_offset(D3D12_CPU_DESCRIPTOR_HANDLE handle, uint32_t index, UINT increment) {
    handle.ptr += (SIZE_T)index * increment;
    return handle;
}

static bool bdx_descriptor_heap(BtrcGpuDevice* device, D3D12_DESCRIPTOR_HEAP_TYPE type, uint32_t count, bool shaderVisible, ID3D12DescriptorHeap** heap, BtrcGpuError* error) {
    D3D12_DESCRIPTOR_HEAP_DESC desc = {
        .Type = type,
        .NumDescriptors = count,
        .Flags = shaderVisible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE,
    };
    return bdx_check(device, ID3D12Device_CreateDescriptorHeap(device->device, &desc, &bdx_IID_ID3D12DescriptorHeap, (void**)heap), "ID3D12Device::CreateDescriptorHeap", error);
}

/* ------------------------------------------------------------------ */
/* Formats                                                             */
/* ------------------------------------------------------------------ */

static const BdxFormat bdx_formats[] = {
    [BTRC_GPU_FORMAT_UNDEFINED] = {DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_UNKNOWN, 0u, false, false},
    [BTRC_GPU_FORMAT_R8_UNORM] = {DXGI_FORMAT_R8_UNORM, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R8_UNORM, DXGI_FORMAT_R8_UNORM, 1u, false, false},
    [BTRC_GPU_FORMAT_RG8_UNORM] = {DXGI_FORMAT_R8G8_UNORM, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R8G8_UNORM, DXGI_FORMAT_R8G8_UNORM, 2u, false, false},
    [BTRC_GPU_FORMAT_RGBA8_UNORM] = {DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_R8G8B8A8_UNORM, 4u, false, false},
    /* An sRGB texture a shader stores to is made typeless: UAVs have no sRGB
     * formats, so its UAV is the UNORM view of the same bits. */
    [BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB] = {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, DXGI_FORMAT_R8G8B8A8_TYPELESS, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, DXGI_FORMAT_R8G8B8A8_UNORM, 4u, false, false},
    [BTRC_GPU_FORMAT_BGRA8_UNORM] = {DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_B8G8R8A8_UNORM, 4u, false, false},
    [BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB] = {DXGI_FORMAT_B8G8R8A8_UNORM_SRGB, DXGI_FORMAT_B8G8R8A8_TYPELESS, DXGI_FORMAT_B8G8R8A8_UNORM_SRGB, DXGI_FORMAT_B8G8R8A8_UNORM, 4u, false, false},
    /* Red in the low bits, as Vulkan's A2B10G10R10 pack. */
    [BTRC_GPU_FORMAT_RGB10A2_UNORM] = {DXGI_FORMAT_R10G10B10A2_UNORM, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R10G10B10A2_UNORM, DXGI_FORMAT_R10G10B10A2_UNORM, 4u, false, false},
    [BTRC_GPU_FORMAT_R16_UINT] = {DXGI_FORMAT_R16_UINT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R16_UINT, DXGI_FORMAT_R16_UINT, 2u, false, false},
    [BTRC_GPU_FORMAT_R16_FLOAT] = {DXGI_FORMAT_R16_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R16_FLOAT, DXGI_FORMAT_R16_FLOAT, 2u, false, false},
    [BTRC_GPU_FORMAT_RG16_FLOAT] = {DXGI_FORMAT_R16G16_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R16G16_FLOAT, DXGI_FORMAT_R16G16_FLOAT, 4u, false, false},
    [BTRC_GPU_FORMAT_RGBA16_FLOAT] = {DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_R16G16B16A16_FLOAT, 8u, false, false},
    [BTRC_GPU_FORMAT_R32_UINT] = {DXGI_FORMAT_R32_UINT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R32_UINT, DXGI_FORMAT_R32_UINT, 4u, false, false},
    [BTRC_GPU_FORMAT_R32_SINT] = {DXGI_FORMAT_R32_SINT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R32_SINT, DXGI_FORMAT_R32_SINT, 4u, false, false},
    [BTRC_GPU_FORMAT_R32_FLOAT] = {DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_R32_FLOAT, 4u, false, false},
    [BTRC_GPU_FORMAT_RG32_FLOAT] = {DXGI_FORMAT_R32G32_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R32G32_FLOAT, DXGI_FORMAT_R32G32_FLOAT, 8u, false, false},
    [BTRC_GPU_FORMAT_RGBA32_FLOAT] = {DXGI_FORMAT_R32G32B32A32_FLOAT, DXGI_FORMAT_UNKNOWN, DXGI_FORMAT_R32G32B32A32_FLOAT, DXGI_FORMAT_R32G32B32A32_FLOAT, 16u, false, false},
    /* Depth textures are typeless so one resource has a depth view and a
     * shader view of its depth plane. */
    [BTRC_GPU_FORMAT_DEPTH32_FLOAT] = {DXGI_FORMAT_D32_FLOAT, DXGI_FORMAT_R32_TYPELESS, DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_UNKNOWN, 4u, true, false},
    [BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8] = {DXGI_FORMAT_D32_FLOAT_S8X24_UINT, DXGI_FORMAT_R32G8X24_TYPELESS, DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS, DXGI_FORMAT_UNKNOWN, 4u, true, true},
};

static const BdxFormat* bdx_format(uint32_t format) {
    if (format >= sizeof bdx_formats / sizeof bdx_formats[0]) { return &bdx_formats[0]; }
    return &bdx_formats[format];
}

/* ------------------------------------------------------------------ */
/* Device                                                              */
/* ------------------------------------------------------------------ */

/* The adapter's description as UTF-8. */
static void bdx_adapter_name(const DXGI_ADAPTER_DESC1* description, char* name, size_t size) {
    int written = WideCharToMultiByte(CP_UTF8, 0, description->Description, -1, name, (int)size, NULL, NULL);
    if (written <= 0) { snprintf(name, size, "Direct3D 12 adapter %04x:%04x", (unsigned)description->VendorId, (unsigned)description->DeviceId); }
    name[size - 1] = '\0';
}

/* Creates the device on `adapter`; false when it offers no feature level 11.0. */
static bool bdx_try_adapter(BtrcGpuDevice* device, IDXGIAdapter1* adapter) {
    ID3D12Device* created = NULL;
    HRESULT result = bdx.CreateDevice((IUnknown*)(void*)adapter, D3D_FEATURE_LEVEL_11_0, &bdx_IID_ID3D12Device, (void**)&created);
    if (FAILED(result) || created == NULL) { return false; }
    device->device = created;
    device->adapter = adapter;
    return true;
}

static IDXGIFactory6* bdx_ordered_factory(BtrcGpuDevice* device) {
    IDXGIFactory6* ordered = NULL;
    HRESULT result = IDXGIFactory4_QueryInterface(device->factory, &bdx_IID_IDXGIFactory6, (void**)&ordered);
    return SUCCEEDED(result) ? ordered : NULL;
}

static IDXGIAdapter1* bdx_next_adapter(BtrcGpuDevice* device, IDXGIFactory6* ordered, uint32_t index, bool lowPower) {
    IDXGIAdapter1* adapter = NULL;
    DXGI_GPU_PREFERENCE preference = lowPower ? DXGI_GPU_PREFERENCE_MINIMUM_POWER : DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE;
    HRESULT result = ordered == NULL
        ? IDXGIFactory4_EnumAdapters1(device->factory, index, &adapter)
        : IDXGIFactory6_EnumAdapterByGpuPreference(ordered, index, preference, &bdx_IID_IDXGIAdapter1, (void**)&adapter);
    return result == S_OK ? adapter : NULL;
}

static bool bdx_is_hardware(IDXGIAdapter1* adapter) {
    DXGI_ADAPTER_DESC1 description;
    return SUCCEEDED(IDXGIAdapter1_GetDesc1(adapter, &description)) && (description.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) == 0;
}

static IDXGIAdapter1* bdx_warp_adapter(BtrcGpuDevice* device, BtrcGpuError* error) {
    IDXGIAdapter1* warp = NULL;
    HRESULT result = IDXGIFactory4_EnumWarpAdapter(device->factory, &bdx_IID_IDXGIAdapter1, (void**)&warp);
    return bdx_check(device, result, "IDXGIFactory4::EnumWarpAdapter", error) ? warp : NULL;
}

static bool bdx_supports_samples(BtrcGpuDevice* device, uint32_t format, uint32_t count) {
    D3D12_FEATURE_DATA_MULTISAMPLE_QUALITY_LEVELS levels = {.Format = bdx_format(format)->typed, .SampleCount = count};
    return SUCCEEDED(ID3D12Device_CheckFeatureSupport(device->device, D3D12_FEATURE_MULTISAMPLE_QUALITY_LEVELS, &levels, sizeof levels)) && levels.NumQualityLevels > 0;
}

static D3D12_RESOURCE_DESC bdx_buffer_desc(uint64_t size, D3D12_RESOURCE_FLAGS flags);

static BdxDeviceMetadata* bdx_metadata(BtrcGpuDevice* device) { return &device->metadata; }

static BtrcGpuDevice* bdx_allocate_device(void) {
    BtrcGpuDevice* device = calloc(1, sizeof *device);
    if (device == NULL) { return NULL; }
    bdx_device_init(device);
    InitializeCriticalSection(&device->eventLock);
    bdx_events_init(&device->events);
    return device;
}

static bool bdx_create_factory(BtrcGpuDevice* device, BtrcGpuError* error) {
    HRESULT result = bdx.CreateFactory2(0, &bdx_IID_IDXGIFactory4, (void**)&device->factory);
    return bdx_check(NULL, result, "CreateDXGIFactory2", error);
}

static bool bdx_create_queue(BtrcGpuDevice* device, BtrcGpuError* error) {
    D3D12_COMMAND_QUEUE_DESC queue = {.Type = D3D12_COMMAND_LIST_TYPE_DIRECT, .Priority = D3D12_COMMAND_QUEUE_PRIORITY_NORMAL};
    D3D12_INDIRECT_ARGUMENT_DESC dispatch = {.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH};
    D3D12_COMMAND_SIGNATURE_DESC signature = {.ByteStride = 12u, .NumArgumentDescs = 1, .pArgumentDescs = &dispatch};
    bool created = bdx_check(device, ID3D12Device_CreateCommandQueue(device->device, &queue, &bdx_IID_ID3D12CommandQueue, (void**)&device->queue), "ID3D12Device::CreateCommandQueue", error)
        && bdx_check(device, ID3D12Device_CreateFence(device->device, 0, D3D12_FENCE_FLAG_NONE, &bdx_IID_ID3D12Fence, (void**)&device->fence), "ID3D12Device::CreateFence", error)
        && bdx_check(device, ID3D12Device_CreateCommandSignature(device->device, &signature, NULL, &bdx_IID_ID3D12CommandSignature, (void**)&device->dispatchSignature), "ID3D12Device::CreateCommandSignature", error);
    if (!created) { return false; }
    device->defaultSampler = bdx_default_sampler(device, error);
    if (device->defaultSampler == NULL) { return false; }
    device->viewIncrement = ID3D12Device_GetDescriptorHandleIncrementSize(device->device, D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    device->samplerIncrement = ID3D12Device_GetDescriptorHandleIncrementSize(device->device, D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
    device->rtvIncrement = ID3D12Device_GetDescriptorHandleIncrementSize(device->device, D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    device->dsvIncrement = ID3D12Device_GetDescriptorHandleIncrementSize(device->device, D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
    for (uint32_t i = 0; i < BDX_RECORD_POOL; i++) {
        device->batches.fences[i] = &device->fences[i];
    }
    device->batches.fenceCount = BDX_RECORD_POOL;

    /* Timestamps are optional: without them fence_gpu_time reports nothing. */
    UINT64 frequency = 0;
    if (SUCCEEDED(ID3D12CommandQueue_GetTimestampFrequency(device->queue, &frequency))) {
        BdxQueryStorage timing = bdx_open_timestamps(device, frequency);
        device->timestamps = timing.heap;
        device->timestampReadback = timing.readback;
    }

    IDXGIFactory5* factory5 = NULL;
    if (SUCCEEDED(IDXGIFactory4_QueryInterface(device->factory, &bdx_IID_IDXGIFactory5, (void**)&factory5)) && factory5 != NULL) {
        BOOL tearing = FALSE;
        device->tearing = SUCCEEDED(IDXGIFactory5_CheckFeatureSupport(factory5, DXGI_FEATURE_PRESENT_ALLOW_TEARING, &tearing, sizeof tearing)) && tearing;
        IDXGIFactory5_Release(factory5);
    }

    return true;
}

static BdxAdapter bdx_describe_adapter(BtrcGpuDevice* device, BtrcGpuDeviceInfo* info) {
    D3D12_FEATURE_DATA_ARCHITECTURE architecture = {.NodeIndex = 0};
    bool unified = SUCCEEDED(ID3D12Device_CheckFeatureSupport(device->device, D3D12_FEATURE_ARCHITECTURE,
        &architecture, sizeof architecture)) && architecture.UMA != FALSE;
    D3D12_FEATURE_DATA_GPU_VIRTUAL_ADDRESS_SUPPORT addresses;
    memset(&addresses, 0, sizeof addresses);
    if (FAILED(ID3D12Device_CheckFeatureSupport(device->device, D3D12_FEATURE_GPU_VIRTUAL_ADDRESS_SUPPORT, &addresses, sizeof addresses))) {
        addresses.MaxGPUVirtualAddressBitsPerResource = 0u;
    }
    DXGI_ADAPTER_DESC1 description;
    memset(&description, 0, sizeof description);
    IDXGIAdapter1_GetDesc1(device->adapter, &description);

    bdx_adapter_name(&description, info->name, sizeof info->name);
    info->maxTextureDimension2D = D3D12_REQ_TEXTURE2D_U_OR_V_DIMENSION;
    info->maxTextureDimension3D = D3D12_REQ_TEXTURE3D_U_V_OR_W_DIMENSION;
    info->maxTextureArrayLayers = D3D12_REQ_TEXTURE2D_ARRAY_AXIS_DIMENSION;
    info->maxWorkgroupTotal = D3D12_CS_THREAD_GROUP_MAX_THREADS_PER_GROUP;
    info->maxWorkgroupsPerDimension = D3D12_CS_DISPATCH_MAX_THREAD_GROUPS_PER_DIMENSION;

    return (BdxAdapter){
        .dedicated = description.DedicatedVideoMemory,
        .shared = description.SharedSystemMemory,
        .resourceBits = addresses.MaxGPUVirtualAddressBitsPerResource,
        .vendor = description.VendorId,
        .device = description.DeviceId,
        .subsystem = description.SubSysId,
        .revision = description.Revision,
        .unified = unified,
    };
}

static BdxEvents* bdx_lock_events(BtrcGpuDevice* device) {
    EnterCriticalSection(&device->eventLock);
    return &device->events;
}

static void bdx_unlock_events(BtrcGpuDevice* device) { LeaveCriticalSection(&device->eventLock); }

static void bdx_pages_free(BdxPage* page) {
    while (page != NULL) {
        BdxPage* next = page->next;
        ID3D12DescriptorHeap_Release(page->heap);
        free(page);
        page = next;
    }
}

static bool bdx_has_fence(BtrcGpuDevice* device) { return device->fence != NULL; }

static void bdx_release_device(BtrcGpuDevice* device) {
    bdx_pages_free(device->freeViewPages);
    bdx_pages_free(device->freeSamplerPages);
    while (device->freeCommands != NULL) {
        BdxCommands* commands = device->freeCommands;
        device->freeCommands = commands->next;
        ID3D12GraphicsCommandList_Release(commands->list);
        ID3D12CommandAllocator_Release(commands->allocator);
        free(commands);
    }
    if (device->dispatchSignature != NULL) { ID3D12CommandSignature_Release(device->dispatchSignature); }
    bdx_release_queries(device->timestamps, device->timestampReadback, device->batches.timestampValues);
    if (device->mipRoot != NULL) { ID3D12RootSignature_Release(device->mipRoot); }
    if (device->defaultSampler != NULL) { ID3D12DescriptorHeap_Release(device->defaultSampler); }
    if (device->fence != NULL) { ID3D12Fence_Release(device->fence); }
    if (device->queue != NULL) { ID3D12CommandQueue_Release(device->queue); }
    if (device->device != NULL) { ID3D12Device_Release(device->device); }
    if (device->adapter != NULL) { IDXGIAdapter1_Release(device->adapter); }
    if (device->factory != NULL) { IDXGIFactory4_Release(device->factory); }
}

static void bdx_dispose_device(BtrcGpuDevice* device) {
    DeleteCriticalSection(&device->eventLock);
    free(device);
}

static uint64_t bdx_fence_value(BtrcGpuDevice* device) { return ID3D12Fence_GetCompletedValue(device->fence); }
static bool bdx_removed(BtrcGpuDevice* device) { return FAILED(ID3D12Device_GetDeviceRemovedReason(device->device)); }

static BtrcGpuFenceState bdx_lost(BtrcGpuDevice* device, BtrcGpuError* error) {
    HRESULT reason = ID3D12Device_GetDeviceRemovedReason(device->device);
    btrcGpuTelemetryEmitError((int32_t)BTRC_GPU_DEVICE_LOST);
    bdx_fail(error, BTRC_GPU_DEVICE_LOST, "Direct3D 12: the device was removed: HRESULT 0x%08X (%s)", (unsigned)reason, bdx_hresult((uint32_t)reason).name);
    return BTRC_GPU_FENCE_FAILED;
}

/* Auto-reset events return to the pool only after one successful wait. */
static void* bdx_create_event(BtrcGpuError* error) {
    HANDLE event = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (event == NULL) { bdx_fail(error, BTRC_GPU_INTERNAL, "Direct3D 12: CreateEventW failed (error %lu)", (unsigned long)GetLastError()); }
    return event;
}

static bool bdx_signal_event(BtrcGpuDevice* device, uint64_t value, void* event, BtrcGpuError* error) {
    HRESULT result = ID3D12Fence_SetEventOnCompletion(device->fence, value, event);
    return bdx_check(device, result, "ID3D12Fence::SetEventOnCompletion", error);
}

static uint32_t bdx_wait_event(void* event, uint32_t milliseconds, BtrcGpuError* error) {
    DWORD result = WaitForSingleObject(event, milliseconds);
    if (result == WAIT_OBJECT_0) { return BTRC_GPU_FENCE_SIGNALED; }
    if (result == WAIT_TIMEOUT) { return BTRC_GPU_FENCE_PENDING; }
    bdx_fail(error, BTRC_GPU_INTERNAL, "Direct3D 12: WaitForSingleObject failed (error %lu)", (unsigned long)GetLastError());
    return BTRC_GPU_FENCE_FAILED;
}

/* ------------------------------------------------------------------ */
/* Buffers                                                             */
/* ------------------------------------------------------------------ */

static D3D12_RESOURCE_DESC bdx_buffer_desc(uint64_t size, D3D12_RESOURCE_FLAGS flags) {
    return (D3D12_RESOURCE_DESC){
        .Dimension = D3D12_RESOURCE_DIMENSION_BUFFER,
        .Width = size,
        .Height = 1,
        .DepthOrArraySize = 1,
        .MipLevels = 1,
        .Format = DXGI_FORMAT_UNKNOWN,
        .SampleDesc = {1, 0},
        .Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR,
        .Flags = flags,
    };
}

/* Creates a committed buffer in the heap a storage mode names and maps it
 * when the host addresses it. */
static bool bdx_buffer_allocate(BtrcGpuBuffer* buffer, uint64_t size, BtrcGpuError* error) {
    uint32_t storage = buffer->storage;
    BtrcGpuDevice* device = buffer->device;
    D3D12_HEAP_PROPERTIES heap = {.Type = D3D12_HEAP_TYPE_DEFAULT};
    D3D12_RESOURCE_STATES initial = D3D12_RESOURCE_STATE_COMMON;
    D3D12_RESOURCE_FLAGS flags = buffer->fixed ? D3D12_RESOURCE_FLAG_NONE : D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    if (storage == BTRC_GPU_STORAGE_SHARED) {
        /* Write-back pages in the CPU's pool: coherent for both sides, and
         * unlike an upload heap it can be a UAV and a copy destination. */
        heap.Type = D3D12_HEAP_TYPE_CUSTOM;
        heap.CPUPageProperty = D3D12_CPU_PAGE_PROPERTY_WRITE_BACK;
        heap.MemoryPoolPreference = D3D12_MEMORY_POOL_L0;
    } else if (storage == BTRC_GPU_STORAGE_UPLOAD) {
        heap.Type = D3D12_HEAP_TYPE_UPLOAD;
        initial = D3D12_RESOURCE_STATE_GENERIC_READ;
    } else if (storage == BTRC_GPU_STORAGE_READBACK) {
        heap.Type = D3D12_HEAP_TYPE_READBACK;
        initial = D3D12_RESOURCE_STATE_COPY_DEST;
    }
    D3D12_RESOURCE_DESC desc = bdx_buffer_desc(size, flags);
    if (!bdx_check(device, ID3D12Device_CreateCommittedResource(device->device, &heap, D3D12_HEAP_FLAG_NONE, &desc, initial, NULL, &bdx_IID_ID3D12Resource, (void**)&buffer->resource), "ID3D12Device::CreateCommittedResource (buffer)", error)) {
        return false;
    }
    buffer->track.state = initial;
    buffer->address = ID3D12Resource_GetGPUVirtualAddress(buffer->resource);
    if (storage != BTRC_GPU_STORAGE_DEVICE) {
        D3D12_RANGE none = {0, 0};
        void* mapped = NULL;
        HRESULT result = ID3D12Resource_Map(buffer->resource, 0, storage == BTRC_GPU_STORAGE_UPLOAD ? &none : NULL, &mapped);
        if (!bdx_check(device, result, "ID3D12Resource::Map", error)) { return false; }
        buffer->contents = mapped;
    }
    return true;
}

/* Direct3D 12 can open a heap over host memory only at 64 KiB granularity
 * and not over read-only pages, which is what mapped files are; the device
 * reports no BTRC_GPU_FEATURE_HOST_NO_COPY and the front copies instead. */
static BtrcGpuBuffer* bdx_buffer_wrap_host(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    (void)descriptor;
    (void)bytes;
    (void)release;
    (void)context;
    bdx_fail(error, BTRC_GPU_UNSUPPORTED, "Direct3D 12: device '%s' cannot share host memory without a copy", device->metadata.info.name);
    return NULL;
}

static void bdx_unmap(ID3D12Resource* resource, bool readOnly) {
    D3D12_RANGE none = {0, 0};
    ID3D12Resource_Unmap(resource, 0, readOnly ? &none : NULL);
}

/* SHARED and UPLOAD memory is coherent: nothing to flush. */
static void bdx_buffer_did_modify(BtrcGpuBuffer* buffer, uint64_t offset, uint64_t size) {
    (void)buffer;
    (void)offset;
    (void)size;
}

/* ------------------------------------------------------------------ */
/* Textures and samplers                                               */
/* ------------------------------------------------------------------ */

static bool bdx_texture_views(BtrcGpuTexture* texture, BtrcGpuError* error) {
    BtrcGpuDevice* device = texture->device;
    const BtrcGpuTextureDescriptor* descriptor = &texture->descriptor;
    if (!bdx_descriptor_heap(device, D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 2, false, &texture->views, error)) { return false; }
    D3D12_CPU_DESCRIPTOR_HANDLE start = bdx_heap_cpu(texture->views);
    if (texture->plan.sampled) {
        D3D12_SHADER_RESOURCE_VIEW_DESC srv;
        memset(&srv, 0, sizeof srv);
        srv.Format = texture->format->srv;
        srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        if (descriptor->dimension == BTRC_GPU_TEXTURE_1D) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE1D;
            srv.Texture1D.MipLevels = texture->mips;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_1D_ARRAY) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE1DARRAY;
            srv.Texture1DArray.MipLevels = texture->mips;
            srv.Texture1DArray.ArraySize = texture->layers;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_3D) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE3D;
            srv.Texture3D.MipLevels = texture->mips;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_2D_ARRAY) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2DARRAY;
            srv.Texture2DArray.MipLevels = texture->mips;
            srv.Texture2DArray.ArraySize = texture->layers;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURECUBE;
            srv.TextureCube.MipLevels = texture->mips;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE_ARRAY) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURECUBEARRAY;
            srv.TextureCubeArray.MipLevels = texture->mips;
            srv.TextureCubeArray.NumCubes = texture->plan.cubeCount;
        } else if (texture->plan.multisampled) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2DMS;
        } else {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
            srv.Texture2D.MipLevels = texture->mips;
        }
        ID3D12Device_CreateShaderResourceView(device->device, texture->resource, &srv, start);
    }
    if (texture->plan.storage) {
        /* A storage texture is written at mip 0, every layer or slice. */
        D3D12_UNORDERED_ACCESS_VIEW_DESC uav;
        memset(&uav, 0, sizeof uav);
        uav.Format = texture->format->uav;
        if (descriptor->dimension == BTRC_GPU_TEXTURE_1D) {
            uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE1D;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_1D_ARRAY) {
            uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE1DARRAY;
            uav.Texture1DArray.ArraySize = texture->layers;
        } else if (descriptor->dimension == BTRC_GPU_TEXTURE_3D) {
            uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE3D;
            uav.Texture3D.WSize = descriptor->depthOrLayers;
        } else if (texture->plan.arrayView) {
            uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2DARRAY;
            uav.Texture2DArray.ArraySize = texture->layers;
        } else {
            uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
        }
        ID3D12Device_CreateUnorderedAccessView(device->device, texture->resource, NULL, &uav, bdx_cpu_offset(start, 1, device->viewIncrement));
    }
    return true;
}

static bool bdx_texture_allocate(BtrcGpuTexture* texture, BtrcGpuError* error) {
    BtrcGpuDevice* device = texture->device;
    const BtrcGpuTextureDescriptor* descriptor = &texture->descriptor;
    const BdxTexturePlan* plan = &texture->plan;
    D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE;
    if (plan->depthTarget) { flags |= D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL; }
    if (plan->colorTarget) { flags |= D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET; }
    if (plan->storage) { flags |= D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS; }
    D3D12_RESOURCE_DESC desc = {
        .Dimension = plan->volume ? D3D12_RESOURCE_DIMENSION_TEXTURE3D : plan->line ? D3D12_RESOURCE_DIMENSION_TEXTURE1D : D3D12_RESOURCE_DIMENSION_TEXTURE2D,
        .Width = descriptor->width,
        .Height = plan->height,
        .DepthOrArraySize = (UINT16)descriptor->depthOrLayers,
        .MipLevels = (UINT16)descriptor->mipLevels,
        .Format = texture->resourceFormat,
        .SampleDesc = {plan->samples, 0},
        .Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN,
        .Flags = flags,
    };
    D3D12_HEAP_PROPERTIES heap = {.Type = D3D12_HEAP_TYPE_DEFAULT};
    HRESULT result = ID3D12Device_CreateCommittedResource(device->device, &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_COMMON, NULL, &bdx_IID_ID3D12Resource, (void**)&texture->resource);
    return bdx_check(device, result, "ID3D12Device::CreateCommittedResource (texture)", error);
}

static bool bdx_allocate_targets(BtrcGpuTexture* texture, BtrcGpuError* error) {
    D3D12_DESCRIPTOR_HEAP_TYPE type = texture->format->depth ? D3D12_DESCRIPTOR_HEAP_TYPE_DSV : D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    return bdx_descriptor_heap(texture->device, type, texture->targetCount, false, &texture->targets, error);
}

static size_t bdx_target_address(BtrcGpuTexture* texture, uint32_t slot) {
    UINT stride = texture->format->depth ? texture->device->dsvIncrement : texture->device->rtvIncrement;
    return bdx_cpu_offset(bdx_heap_cpu(texture->targets), slot, stride).ptr;
}

static void bdx_write_target(BtrcGpuTexture* texture, uint32_t layer, uint32_t mip, size_t address) {
    D3D12_CPU_DESCRIPTOR_HANDLE handle = {.ptr = address};
    ID3D12Device* device = texture->device->device;
    static const struct {
        D3D12_RTV_DIMENSION color;
        D3D12_DSV_DIMENSION depth;
    } dimensions[] = {
        [BDX_VIEW_LINE] = {D3D12_RTV_DIMENSION_TEXTURE1D, D3D12_DSV_DIMENSION_TEXTURE1D},
        [BDX_VIEW_LINES] = {D3D12_RTV_DIMENSION_TEXTURE1DARRAY, D3D12_DSV_DIMENSION_TEXTURE1DARRAY},
        [BDX_VIEW_PLANE] = {D3D12_RTV_DIMENSION_TEXTURE2D, D3D12_DSV_DIMENSION_TEXTURE2D},
        [BDX_VIEW_PLANES] = {D3D12_RTV_DIMENSION_TEXTURE2DARRAY, D3D12_DSV_DIMENSION_TEXTURE2DARRAY},
        [BDX_VIEW_MS] = {D3D12_RTV_DIMENSION_TEXTURE2DMS, D3D12_DSV_DIMENSION_TEXTURE2DMS},
        [BDX_VIEW_MS_ARRAY] = {D3D12_RTV_DIMENSION_TEXTURE2DMSARRAY, D3D12_DSV_DIMENSION_TEXTURE2DMSARRAY},
        [BDX_VIEW_VOLUME] = {D3D12_RTV_DIMENSION_TEXTURE3D, D3D12_DSV_DIMENSION_UNKNOWN},
    };
    uint32_t kind = texture->plan.attachment;
    if (texture->format->depth) {
        D3D12_DEPTH_STENCIL_VIEW_DESC dsv = {.Format = texture->format->typed, .ViewDimension = dimensions[kind].depth};
        switch (kind) {
            case BDX_VIEW_LINE: dsv.Texture1D.MipSlice = mip; break;
            case BDX_VIEW_LINES: dsv.Texture1DArray = (D3D12_TEX1D_ARRAY_DSV){mip, layer, 1}; break;
            case BDX_VIEW_PLANE: dsv.Texture2D.MipSlice = mip; break;
            case BDX_VIEW_PLANES: dsv.Texture2DArray = (D3D12_TEX2D_ARRAY_DSV){mip, layer, 1}; break;
            case BDX_VIEW_MS_ARRAY: dsv.Texture2DMSArray = (D3D12_TEX2DMS_ARRAY_DSV){layer, 1}; break;
        }
        ID3D12Device_CreateDepthStencilView(device, texture->resource, &dsv, handle);
        return;
    }
    D3D12_RENDER_TARGET_VIEW_DESC rtv = {.Format = texture->format->typed, .ViewDimension = dimensions[kind].color};
    switch (kind) {
        case BDX_VIEW_LINE: rtv.Texture1D.MipSlice = mip; break;
        case BDX_VIEW_LINES: rtv.Texture1DArray = (D3D12_TEX1D_ARRAY_RTV){mip, layer, 1}; break;
        case BDX_VIEW_PLANE: rtv.Texture2D.MipSlice = mip; break;
        case BDX_VIEW_PLANES: rtv.Texture2DArray = (D3D12_TEX2D_ARRAY_RTV){mip, layer, 1, 0}; break;
        case BDX_VIEW_MS_ARRAY: rtv.Texture2DMSArray = (D3D12_TEX2DMS_ARRAY_RTV){layer, 1}; break;
        case BDX_VIEW_VOLUME: rtv.Texture3D = (D3D12_TEX3D_RTV){mip, layer, 1}; break;
    }
    ID3D12Device_CreateRenderTargetView(device, texture->resource, &rtv, handle);
}

static bool bdx_texture_target(BtrcGpuTexture* texture, uint32_t layer, uint32_t mip, D3D12_CPU_DESCRIPTOR_HANDLE* handle, BtrcGpuError* error) {
    BdxAttachment view = bdx_attachment(texture, layer, mip, error);
    handle->ptr = view.address;
    return view.valid;
}

_Static_assert(BDX_MAX_ANISOTROPY == D3D12_MAX_MAXANISOTROPY, "D3D12 anisotropy limit");
_Static_assert((int)BDX_FILTER_ANISOTROPIC == (int)D3D12_FILTER_ANISOTROPIC, "D3D12 filter");
_Static_assert((int)BDX_ADDRESS_WRAP == (int)D3D12_TEXTURE_ADDRESS_MODE_WRAP, "D3D12 wrap");
_Static_assert((int)BDX_ADDRESS_MIRROR == (int)D3D12_TEXTURE_ADDRESS_MODE_MIRROR, "D3D12 mirror");
_Static_assert((int)BDX_ADDRESS_CLAMP == (int)D3D12_TEXTURE_ADDRESS_MODE_CLAMP, "D3D12 clamp");

static ID3D12DescriptorHeap* bdx_make_sampler(BtrcGpuDevice* device, BdxSamplerPlan plan, BtrcGpuError* error) {
    ID3D12DescriptorHeap* heap = NULL;
    if (!bdx_descriptor_heap(device, D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER, 1, false, &heap, error)) { return NULL; }
    D3D12_SAMPLER_DESC desc = {
        .Filter = (D3D12_FILTER)plan.filter,
        .AddressU = (D3D12_TEXTURE_ADDRESS_MODE)plan.u,
        .AddressV = (D3D12_TEXTURE_ADDRESS_MODE)plan.v,
        .AddressW = (D3D12_TEXTURE_ADDRESS_MODE)plan.w,
        .MaxAnisotropy = plan.anisotropy,
        .ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER,
        .MaxLOD = D3D12_FLOAT32_MAX,
    };
    ID3D12Device_CreateSampler(device->device, &desc, bdx_heap_cpu(heap));
    return heap;
}

/* ------------------------------------------------------------------ */
/* Mapped query storage                                                */
/* ------------------------------------------------------------------ */

static BdxQueryStorage bdx_query_storage(BtrcGpuDevice* device, uint32_t count, bool timestamps, BtrcGpuError* error) {
    BdxQueryStorage storage = {0};
    D3D12_QUERY_HEAP_DESC queries = {
        .Type = timestamps ? D3D12_QUERY_HEAP_TYPE_TIMESTAMP : D3D12_QUERY_HEAP_TYPE_OCCLUSION,
        .Count = count,
    };
    const char* operation = "ID3D12Device::CreateQueryHeap (occlusion)";
    HRESULT result = ID3D12Device_CreateQueryHeap(device->device, &queries, &bdx_IID_ID3D12QueryHeap, (void**)&storage.heap);
    if (SUCCEEDED(result)) {
        D3D12_HEAP_PROPERTIES heap = {.Type = D3D12_HEAP_TYPE_READBACK};
        D3D12_RESOURCE_DESC desc = bdx_buffer_desc((uint64_t)count * sizeof(uint64_t), D3D12_RESOURCE_FLAG_NONE);
        operation = "ID3D12Device::CreateCommittedResource (occlusion readback)";
        result = ID3D12Device_CreateCommittedResource(device->device, &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_COPY_DEST, NULL, &bdx_IID_ID3D12Resource, (void**)&storage.readback);
    }
    if (SUCCEEDED(result)) {
        void* mapped = NULL;
        operation = "ID3D12Resource::Map (occlusion readback)";
        result = ID3D12Resource_Map(storage.readback, 0, NULL, &mapped);
        if (SUCCEEDED(result)) { storage.values = mapped; }
    }
    if (!timestamps) { bdx_check(device, result, operation, error); }
    return storage;
}

/* ------------------------------------------------------------------ */
/* Pipelines                                                           */
/* ------------------------------------------------------------------ */

/* Keep the native projection alive until serialization. The root plan already
 * contains the final slot order and checked offsets, including both stages. */
static bool bdx_root_signature(BtrcGpuDevice* device, const BdxRootPlan* plan, D3D12_ROOT_SIGNATURE_FLAGS flags,
    const D3D12_STATIC_SAMPLER_DESC* samplers, uint32_t samplerCount, ID3D12RootSignature** root, BtrcGpuError* error) {
    static const D3D12_SHADER_VISIBILITY visibility[] = {
        [BTRC_GPU_STAGE_COMPUTE] = D3D12_SHADER_VISIBILITY_ALL,
        [BTRC_GPU_STAGE_VERTEX] = D3D12_SHADER_VISIBILITY_VERTEX,
        [BTRC_GPU_STAGE_PIXEL] = D3D12_SHADER_VISIBILITY_PIXEL,
    };
    static const D3D12_DESCRIPTOR_RANGE_TYPE types[] = {
        [BDX_ROOT_READ] = D3D12_DESCRIPTOR_RANGE_TYPE_SRV,
        [BDX_ROOT_WRITE] = D3D12_DESCRIPTOR_RANGE_TYPE_UAV,
        [BDX_ROOT_SAMPLER] = D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER,
    };
    D3D12_DESCRIPTOR_RANGE ranges[sizeof plan->ranges / sizeof plan->ranges[0]];
    D3D12_ROOT_PARAMETER params[BDX_ROOT_DWORDS] = {0};
    for (uint32_t i = 0; i < plan->rangeCount; i++) {
        ranges[i] = (D3D12_DESCRIPTOR_RANGE){
            .RangeType = types[plan->ranges[i].kind],
            .NumDescriptors = 1,
            .BaseShaderRegister = plan->ranges[i].slot,
            .OffsetInDescriptorsFromTableStart = D3D12_DESCRIPTOR_RANGE_OFFSET_APPEND,
        };
    }
    for (uint32_t i = 0; i < plan->paramCount; i++) {
        const BdxRootParameter* source = &plan->params[i];
        D3D12_ROOT_PARAMETER* param = &params[i];
        param->ShaderVisibility = visibility[source->visibility];
        if (source->kind == BDX_ROOT_TABLE) {
            param->ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
            param->DescriptorTable.NumDescriptorRanges = source->count;
            param->DescriptorTable.pDescriptorRanges = &ranges[source->first];
        } else if (source->kind == BDX_ROOT_CONSTANTS) {
            param->ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
            param->Constants.Num32BitValues = source->count;
        } else {
            param->ParameterType = source->kind == BDX_ROOT_WRITE ? D3D12_ROOT_PARAMETER_TYPE_UAV : D3D12_ROOT_PARAMETER_TYPE_SRV;
            param->Descriptor.ShaderRegister = source->first;
        }
    }
    D3D12_ROOT_SIGNATURE_DESC desc = {
        .NumParameters = plan->paramCount,
        .pParameters = params,
        .NumStaticSamplers = samplerCount,
        .pStaticSamplers = samplers,
        .Flags = flags,
    };
    ID3DBlob* blob = NULL;
    ID3DBlob* message = NULL;
    HRESULT result = bdx.SerializeRootSignature(&desc, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &message);
    if (FAILED(result)) {
        const char* text = message != NULL ? (const char*)ID3D10Blob_GetBufferPointer(message) : "";
        BdxFailure failure = bdx_hresult((uint32_t)result);
        bdx_fail(error, failure.status == BTRC_GPU_INTERNAL ? BTRC_GPU_UNSUPPORTED : (BtrcGpuStatus)failure.status, "Direct3D 12: D3D12SerializeRootSignature failed: HRESULT 0x%08X (%s) %.120s", (unsigned)result, failure.name, text);
        if (message != NULL) { ID3D10Blob_Release(message); }
        if (blob != NULL) { ID3D10Blob_Release(blob); }
        return false;
    }
    if (message != NULL) { ID3D10Blob_Release(message); }
    result = ID3D12Device_CreateRootSignature(device->device, 0, ID3D10Blob_GetBufferPointer(blob), ID3D10Blob_GetBufferSize(blob), &bdx_IID_ID3D12RootSignature, (void**)root);
    ID3D10Blob_Release(blob);
    return bdx_check(device, result, "ID3D12Device::CreateRootSignature", error);
}

/* A refused pipeline state names the shaders: the bytecode is the likely
 * cause, so E_INVALIDARG reads as a refused payload. */
static bool bdx_check_pipeline(BtrcGpuDevice* device, HRESULT result, const char* what, const char* names, BtrcGpuError* error) {
    if (SUCCEEDED(result)) { return true; }
    if (result != E_INVALIDARG) { return bdx_check(device, result, what, error); }
    btrcGpuTelemetryEmitError((int32_t)BTRC_GPU_SHADER_REJECTED);
    bdx_fail(error, BTRC_GPU_SHADER_REJECTED, "Direct3D 12: %s refused the DXBC of %s: HRESULT 0x%08X (E_INVALIDARG)", what, names, (unsigned)result);
    return false;
}

static bool bdx_create_root(BtrcGpuPipeline* pipeline, const BdxRootPlan* plan, BtrcGpuError* error) {
    D3D12_ROOT_SIGNATURE_FLAGS flags = pipeline->render
        ? D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT : D3D12_ROOT_SIGNATURE_FLAG_NONE;
    return bdx_root_signature(pipeline->device, plan, flags, NULL, 0, &pipeline->root, error);
}

static bool bdx_compute_state(BtrcGpuPipeline* pipeline, const BtrcGpuShaderDescriptor* shader,
    const BtrcGpuShaderPayload* payload, const void* bytes, size_t size, BtrcGpuError* error) {
    D3D12_COMPUTE_PIPELINE_STATE_DESC desc = {
        .pRootSignature = pipeline->root,
        .CS = {payload->data, (SIZE_T)payload->size},
        .CachedPSO = {bytes, size},
    };
    HRESULT result = ID3D12Device_CreateComputePipelineState(pipeline->device->device, &desc, &bdx_IID_ID3D12PipelineState, (void**)&pipeline->state);
    if (SUCCEEDED(result)) { return true; }
    if (bytes != NULL) { return false; }
    char names[160];
    snprintf(names, sizeof names, "compute shader '%.100s'", shader->name != NULL ? shader->name : "");
    return bdx_check_pipeline(pipeline->device, result, "ID3D12Device::CreateComputePipelineState", names, error);
}

static void bdx_save_state(BtrcGpuPipeline* pipeline, const char* path, size_t limit) {
    ID3DBlob* blob = NULL;
    if (SUCCEEDED(ID3D12PipelineState_GetCachedBlob(pipeline->state, &blob)) && blob != NULL) {
        size_t size = (size_t)ID3D10Blob_GetBufferSize(blob);
        if (size > 0u && size <= limit) {
            (void)btrc_gpu_cache_write_atomic(path, ID3D10Blob_GetBufferPointer(blob), size);
        }
        ID3D10Blob_Release(blob);
    }
}

static DXGI_FORMAT bdx_vertex_format(uint32_t format) {
    static const DXGI_FORMAT formats[] = {
        [BTRC_GPU_VERTEX_FLOAT] = DXGI_FORMAT_R32_FLOAT,
        [BTRC_GPU_VERTEX_FLOAT2] = DXGI_FORMAT_R32G32_FLOAT,
        [BTRC_GPU_VERTEX_FLOAT3] = DXGI_FORMAT_R32G32B32_FLOAT,
        [BTRC_GPU_VERTEX_FLOAT4] = DXGI_FORMAT_R32G32B32A32_FLOAT,
        [BTRC_GPU_VERTEX_INT] = DXGI_FORMAT_R32_SINT,
        [BTRC_GPU_VERTEX_INT2] = DXGI_FORMAT_R32G32_SINT,
        [BTRC_GPU_VERTEX_INT3] = DXGI_FORMAT_R32G32B32_SINT,
        [BTRC_GPU_VERTEX_INT4] = DXGI_FORMAT_R32G32B32A32_SINT,
        [BTRC_GPU_VERTEX_UINT] = DXGI_FORMAT_R32_UINT,
        [BTRC_GPU_VERTEX_UINT2] = DXGI_FORMAT_R32G32_UINT,
        [BTRC_GPU_VERTEX_UINT3] = DXGI_FORMAT_R32G32B32_UINT,
        [BTRC_GPU_VERTEX_UINT4] = DXGI_FORMAT_R32G32B32A32_UINT,
    };
    if (format >= sizeof formats / sizeof formats[0]) { return DXGI_FORMAT_UNKNOWN; }
    return formats[format];
}

/* Shared ABI values. Blend factors have a different order on D3D12. */
_Static_assert((int)BTRC_GPU_COMPARE_ALWAYS == (int)D3D12_COMPARISON_FUNC_ALWAYS, "comparison ABI");
_Static_assert((int)BTRC_GPU_STENCIL_DECREMENT_WRAP == (int)D3D12_STENCIL_OP_DECR, "stencil ABI");
_Static_assert((int)BTRC_GPU_BLEND_OP_MAX == (int)D3D12_BLEND_OP_MAX, "blend operation ABI");
_Static_assert((int)BTRC_GPU_COLOR_WRITE_ALL == (int)D3D12_COLOR_WRITE_ENABLE_ALL, "color channels ABI");
_Static_assert((int)BTRC_GPU_CULL_BACK == (int)D3D12_CULL_MODE_BACK, "cull ABI");
static const D3D12_BLEND bdx_factors[] = {
    [BTRC_GPU_BLEND_FACTOR_ZERO] = D3D12_BLEND_ZERO,
    [BTRC_GPU_BLEND_FACTOR_ONE] = D3D12_BLEND_ONE,
    [BTRC_GPU_BLEND_FACTOR_SRC_COLOR] = D3D12_BLEND_SRC_COLOR,
    [BTRC_GPU_BLEND_FACTOR_ONE_MINUS_SRC_COLOR] = D3D12_BLEND_INV_SRC_COLOR,
    [BTRC_GPU_BLEND_FACTOR_DST_COLOR] = D3D12_BLEND_DEST_COLOR,
    [BTRC_GPU_BLEND_FACTOR_ONE_MINUS_DST_COLOR] = D3D12_BLEND_INV_DEST_COLOR,
    [BTRC_GPU_BLEND_FACTOR_SRC_ALPHA] = D3D12_BLEND_SRC_ALPHA,
    [BTRC_GPU_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA] = D3D12_BLEND_INV_SRC_ALPHA,
    [BTRC_GPU_BLEND_FACTOR_DST_ALPHA] = D3D12_BLEND_DEST_ALPHA,
    [BTRC_GPU_BLEND_FACTOR_ONE_MINUS_DST_ALPHA] = D3D12_BLEND_INV_DEST_ALPHA,
    [BTRC_GPU_BLEND_FACTOR_CONSTANT_COLOR] = D3D12_BLEND_BLEND_FACTOR,
    [BTRC_GPU_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR] = D3D12_BLEND_INV_BLEND_FACTOR,
    [BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE] = D3D12_BLEND_SRC_ALPHA_SAT,
};

static const struct {
    D3D12_PRIMITIVE_TOPOLOGY_TYPE type;
    D3D_PRIMITIVE_TOPOLOGY topology;
} bdx_topologies[] = {
    [BTRC_GPU_TOPOLOGY_TRIANGLE_LIST] = {D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST},
    [BTRC_GPU_TOPOLOGY_TRIANGLE_STRIP] = {D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE, D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP},
    [BTRC_GPU_TOPOLOGY_LINE_LIST] = {D3D12_PRIMITIVE_TOPOLOGY_TYPE_LINE, D3D_PRIMITIVE_TOPOLOGY_LINELIST},
    [BTRC_GPU_TOPOLOGY_POINT_LIST] = {D3D12_PRIMITIVE_TOPOLOGY_TYPE_POINT, D3D_PRIMITIVE_TOPOLOGY_POINTLIST},
};

static D3D12_DEPTH_STENCILOP_DESC bdx_native_face(BtrcGpuStencilFace face) {
    return (D3D12_DEPTH_STENCILOP_DESC){
        .StencilFailOp = (D3D12_STENCIL_OP)face.fail,
        .StencilDepthFailOp = (D3D12_STENCIL_OP)face.depthFail,
        .StencilPassOp = (D3D12_STENCIL_OP)face.pass,
        .StencilFunc = (D3D12_COMPARISON_FUNC)face.compare,
    };
}

static D3D12_RENDER_TARGET_BLEND_DESC bdx_blend_state(const BtrcGpuRenderPipelineDescriptor* descriptor, uint32_t index) {
    BtrcGpuBlendState state = bdx_target_blend(descriptor, index);
    return (D3D12_RENDER_TARGET_BLEND_DESC){
        .BlendEnable = state.blendEnable ? TRUE : FALSE,
        .SrcBlend = bdx_factors[bdx_blend_factor(state.srcColor)],
        .DestBlend = bdx_factors[bdx_blend_factor(state.dstColor)],
        .BlendOp = (D3D12_BLEND_OP)bdx_blend_op(state.colorOp),
        .SrcBlendAlpha = bdx_factors[bdx_blend_factor(state.srcAlpha)],
        .DestBlendAlpha = bdx_factors[bdx_blend_factor(state.dstAlpha)],
        .BlendOpAlpha = (D3D12_BLEND_OP)bdx_blend_op(state.alphaOp),
        .LogicOp = D3D12_LOGIC_OP_NOOP,
        .RenderTargetWriteMask = (UINT8)state.colorWriteMask,
    };
}

static bool bdx_render_state(BtrcGpuPipeline* pipeline, const BtrcGpuRenderPipelineDescriptor* descriptor,
    const BtrcGpuShaderPayload* vertexPayload, const BtrcGpuShaderPayload* pixelPayload,
    const BdxRasterPlan* plan, BtrcGpuError* error) {
    const BdxVertexInput* input = &plan->input;
    BtrcGpuDevice* device = pipeline->device;
    /* Vertex attribute n is TEXCOORDn in the stage's input signature. */
    const BtrcGpuShaderDescriptor* vertex = descriptor->vertex;
    D3D12_INPUT_ELEMENT_DESC elements[BTRC_GPU_MAX_VERTEX_ATTRIBUTES];
    uint32_t attributeCount = input->attributeCount;
    for (uint32_t index = 0; index < attributeCount; index++) {
        const BtrcGpuVertexAttribute* attribute = &vertex->attributes[index];
        bool instanced = input->instanced[index];
        elements[index] = (D3D12_INPUT_ELEMENT_DESC){
            .SemanticName = "TEXCOORD",
            .SemanticIndex = attribute->location,
            .Format = bdx_vertex_format(attribute->format),
            .InputSlot = attribute->buffer,
            .AlignedByteOffset = attribute->offset,
            .InputSlotClass = instanced ? D3D12_INPUT_CLASSIFICATION_PER_INSTANCE_DATA : D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA,
            .InstanceDataStepRate = instanced ? 1u : 0u,
        };
    }

    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc;
    memset(&desc, 0, sizeof desc);
    desc.pRootSignature = pipeline->root;
    desc.VS = (D3D12_SHADER_BYTECODE){vertexPayload->data, (SIZE_T)vertexPayload->size};
    if (pixelPayload != NULL) { desc.PS = (D3D12_SHADER_BYTECODE){pixelPayload->data, (SIZE_T)pixelPayload->size}; }
    desc.BlendState.AlphaToCoverageEnable = FALSE;
    desc.BlendState.IndependentBlendEnable = TRUE;
    for (uint32_t index = 0; index < BTRC_GPU_MAX_COLOR_TARGETS; index++) { desc.BlendState.RenderTarget[index] = bdx_blend_state(descriptor, index); }
    desc.SampleMask = UINT32_MAX;
    desc.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    desc.RasterizerState.CullMode = (D3D12_CULL_MODE)plan->cull;
    desc.RasterizerState.FrontCounterClockwise = plan->counterClockwise;
    desc.RasterizerState.DepthClipEnable = TRUE;
    desc.RasterizerState.MultisampleEnable = plan->samples > 1u;
    desc.RasterizerState.ConservativeRaster = D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF;
    desc.DepthStencilState.DepthEnable = plan->test;
    desc.DepthStencilState.DepthWriteMask = plan->write ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    desc.DepthStencilState.DepthFunc = (D3D12_COMPARISON_FUNC)plan->compare;
    desc.DepthStencilState.StencilEnable = plan->stencil;
    desc.DepthStencilState.StencilReadMask = plan->readMask;
    desc.DepthStencilState.StencilWriteMask = plan->writeMask;
    desc.DepthStencilState.FrontFace = bdx_native_face(plan->front);
    desc.DepthStencilState.BackFace = bdx_native_face(plan->back);
    desc.InputLayout.pInputElementDescs = attributeCount > 0 ? elements : NULL;
    desc.InputLayout.NumElements = attributeCount;
    desc.IBStripCutValue = D3D12_INDEX_BUFFER_STRIP_CUT_VALUE_DISABLED;
    desc.PrimitiveTopologyType = bdx_topologies[plan->topology].type;
    pipeline->topology = bdx_topologies[plan->topology].topology;
    desc.NumRenderTargets = descriptor->colorTargetCount;
    for (uint32_t index = 0; index < descriptor->colorTargetCount && index < BTRC_GPU_MAX_COLOR_TARGETS; index++) { desc.RTVFormats[index] = bdx_format(descriptor->colorFormats[index])->typed; }
    desc.DSVFormat = (DXGI_FORMAT)plan->depthFormat;
    desc.SampleDesc.Count = plan->samples;
    desc.SampleDesc.Quality = 0;
    HRESULT result = ID3D12Device_CreateGraphicsPipelineState(device->device, &desc, &bdx_IID_ID3D12PipelineState, (void**)&pipeline->state);
    char names[200];
    snprintf(names, sizeof names, "vertex shader '%.80s' and pixel shader '%.80s'", vertex->name != NULL ? vertex->name : "", descriptor->pixel != NULL && descriptor->pixel->name != NULL ? descriptor->pixel->name : "<none>");
    return bdx_check_pipeline(device, result, "ID3D12Device::CreateGraphicsPipelineState", names, error);
}

/* The ExecuteIndirect signature of a render pipeline: two root constants
 * (the first vertex and first instance, cb0[0].xy) then the draw. */
static ID3D12CommandSignature* bdx_create_draw_signature(BtrcGpuPipeline* pipeline, bool indexed, BtrcGpuError* error) {
    ID3D12CommandSignature* signature = NULL;
    D3D12_INDIRECT_ARGUMENT_DESC arguments[2];
    memset(arguments, 0, sizeof arguments);
    arguments[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT;
    arguments[0].Constant.RootParameterIndex = pipeline->stages[0].constantParam;
    arguments[0].Constant.DestOffsetIn32BitValues = 0;
    arguments[0].Constant.Num32BitValuesToSet = 2;
    arguments[1].Type = indexed ? D3D12_INDIRECT_ARGUMENT_TYPE_DRAW_INDEXED : D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    D3D12_COMMAND_SIGNATURE_DESC desc = {.ByteStride = indexed ? 28u : 24u, .NumArgumentDescs = 2, .pArgumentDescs = arguments};
    HRESULT result = ID3D12Device_CreateCommandSignature(pipeline->device->device, &desc, pipeline->root, &bdx_IID_ID3D12CommandSignature, (void**)&signature);
    return bdx_check(pipeline->device, result, "ID3D12Device::CreateCommandSignature (draw)", error) ? signature : NULL;
}

/* The root signature of the mipmap shaders (D3D12Shaders.h): four root
 * constants at b0, a table holding the source level's SRV at t0, and a
 * static linear clamp sampler at s0, all for the pixel stage. */
static bool bdx_mip_root(BtrcGpuDevice* device, BtrcGpuError* error) {
    if (device->mipRoot != NULL) { return true; }
    BdxRootPlan plan = {0};
    if (!bdx_mip_plan(&plan)) {
        bdx_fail(error, BTRC_GPU_INTERNAL, "Direct3D 12: mipmap root signature exceeds the device limit");
        return false;
    }
    D3D12_STATIC_SAMPLER_DESC sampler = {
        .Filter = D3D12_FILTER_MIN_MAG_MIP_LINEAR,
        .AddressU = D3D12_TEXTURE_ADDRESS_MODE_CLAMP,
        .AddressV = D3D12_TEXTURE_ADDRESS_MODE_CLAMP,
        .AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP,
        .MaxAnisotropy = 1,
        .ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER,
        .BorderColor = D3D12_STATIC_BORDER_COLOR_TRANSPARENT_BLACK,
        .MaxLOD = D3D12_FLOAT32_MAX,
        .ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL,
    };
    return bdx_root_signature(device, &plan, D3D12_ROOT_SIGNATURE_FLAG_NONE, &sampler, 1, &device->mipRoot, error);
}

static BdxMipCache* bdx_mip_cache(BtrcGpuDevice* device) { return &device->mipCache; }

static ID3D12PipelineState* bdx_mip_state(BtrcGpuDevice* device, uint32_t format, uint32_t variant, BtrcGpuError* error) {
    if (!bdx_mip_root(device, error)) { return NULL; }
    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc;
    memset(&desc, 0, sizeof desc);
    desc.pRootSignature = device->mipRoot;
    desc.VS = (D3D12_SHADER_BYTECODE){bdx_mip_vertex, sizeof bdx_mip_vertex};
    if (variant == BDX_MIP_VOLUME) {
        desc.PS = (D3D12_SHADER_BYTECODE){bdx_mip_pixel_3d, sizeof bdx_mip_pixel_3d};
    } else if (variant == BDX_MIP_ARRAY) {
        desc.PS = (D3D12_SHADER_BYTECODE){bdx_mip_pixel_array, sizeof bdx_mip_pixel_array};
    } else {
        desc.PS = (D3D12_SHADER_BYTECODE){bdx_mip_pixel_2d, sizeof bdx_mip_pixel_2d};
    }
    desc.BlendState.RenderTarget[0] = bdx_blend_state(NULL, 0u);
    desc.SampleMask = UINT32_MAX;
    desc.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    desc.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    desc.RasterizerState.DepthClipEnable = TRUE;
    desc.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    desc.NumRenderTargets = 1;
    desc.RTVFormats[0] = format;
    desc.SampleDesc.Count = 1;
    ID3D12PipelineState* state = NULL;
    HRESULT result = ID3D12Device_CreateGraphicsPipelineState(device->device, &desc, &bdx_IID_ID3D12PipelineState, (void**)&state);
    if (!bdx_check_pipeline(device, result, "ID3D12Device::CreateGraphicsPipelineState", "the mipmap shaders", error)) { return NULL; }
    return state;
}

#include "D3D12Batch.h"
#include "D3D12Surface.h"

/* ------------------------------------------------------------------ */
/* The table                                                           */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver bdx_driver = {
    .abi = BTRC_GPU_DRIVER_ABI,
    .backend = BTRC_GPU_BACKEND_D3D12,
    .name = "d3d12",
    .available = bdx_ready,
    .device_open = bdx_device_open,
    .device_close = bdx_device_close,
    .device_info = bdx_device_info,
    .device_wait_idle = bdx_device_wait_idle,
    .buffer_create = bdx_buffer_create,
    .buffer_wrap_host = bdx_buffer_wrap_host,
    .buffer_destroy = bdx_buffer_destroy,
    .buffer_contents = bdx_buffer_contents,
    .buffer_did_modify = bdx_buffer_did_modify,
    .texture_create = bdx_texture_create,
    .texture_destroy = bdx_texture_destroy,
    .sampler_create = bdx_sampler_create,
    .sampler_destroy = bdx_sampler_destroy,
    .compute_pipeline_create = bdx_compute_pipeline_create,
    .render_pipeline_create = bdx_render_pipeline_create,
    .pipeline_destroy = bdx_pipeline_destroy,
    .batch_begin = bdx_batch_begin,
    .batch_discard = bdx_batch_discard,
    .batch_submit = bdx_batch_submit,
    .batch_dispatch = bdx_batch_dispatch,
    .batch_dispatch_indirect = bdx_batch_dispatch_indirect,
    .batch_copy_buffer = bdx_batch_copy_buffer,
    .batch_copy_texture = bdx_batch_copy_texture,
    .batch_copy_buffer_to_texture = bdx_batch_copy_buffer_to_texture,
    .batch_copy_texture_to_buffer = bdx_batch_copy_texture_to_buffer,
    .batch_generate_mipmaps = bdx_batch_generate_mipmaps,
    .batch_render_begin = bdx_batch_render_begin,
    .batch_render_end = bdx_batch_render_end,
    .batch_set_viewport = bdx_batch_set_viewport,
    .batch_set_scissor = bdx_batch_set_scissor,
    .batch_set_stencil_reference = bdx_batch_set_stencil_reference,
    .batch_set_vertex_buffer = bdx_batch_set_vertex_buffer,
    .batch_set_index_buffer = bdx_batch_set_index_buffer,
    .batch_draw = bdx_batch_draw,
    .batch_draw_indexed = bdx_batch_draw_indexed,
    .batch_draw_indirect = bdx_batch_draw_indirect,
    .batch_present = bdx_batch_present,
    .fence_state = bdx_fence_state,
    .fence_wait = bdx_fence_wait,
    .fence_destroy = bdx_fence_destroy,
    .surface_create = bdx_surface_create,
    .surface_configure = bdx_surface_configure,
    .surface_acquire = bdx_surface_acquire,
    .surface_discard = bdx_surface_discard,
    .surface_destroy = bdx_surface_destroy,
    .blas_gemm = NULL,
    .fused_pipeline_create = NULL,
    .surface_capabilities = bdx_surface_capabilities,
    .fence_gpu_time = bdx_fence_gpu_time,
    /* DMA-BUF import is Linux-only. */
    .texture_import_dmabuf = NULL,
    .batch_present_damaged = bdx_batch_present_damaged,
    .texture_create_shared = NULL,
    .batch_texture_share = NULL,
    .batch_set_blend_constants = bdx_batch_set_blend_constants,
    /* Hardware Direct3D 12 exposes one shared stencil reference/mask; the front
     * falls back to frontReference via batch_set_stencil_reference. */
    .batch_set_stencil_reference_separate = NULL,
    .occlusion_pool_create = bdx_occlusion_pool_create,
    .occlusion_pool_destroy = bdx_occlusion_pool_destroy,
    .occlusion_pool_reset = bdx_occlusion_pool_reset,
    .batch_occlusion_reset = bdx_batch_occlusion_reset,
    .batch_occlusion_begin = bdx_batch_occlusion_begin,
    .batch_occlusion_end = bdx_batch_occlusion_end,
    .occlusion_pool_read = bdx_occlusion_pool_read,
    /* Direct3D 12 SHARED buffers use a directly-mapped CUSTOM L0 heap without a mirror. */
    .buffer_set_readback_limit = NULL,
    .batch_note_readback_range = NULL,
};

/* The Direct3D 12 backend's driver table (docs/design/gpu-d3d12.md). */
const BtrcGpuDriver* btrc_gpu_d3d12_driver(void) { return &bdx_driver; }
