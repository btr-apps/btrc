/* Drives the Vulkan backend's BtrcGpuDriver table on a real device.
 *
 * tests/unit/python/test_gpu_vulkan_driver.py builds this file with
 * src/stdlib/GPU/Vulkan/VulkanDriver.c and a generated ProbeShaders.h (the
 * shader descriptors of tests.harness.gpu.ShaderHeader, holding SPIR-V from
 * the Python emitter), then runs one case per process:
 *
 *   probe <case> [variant]
 *
 * A case prints "PASS <case>" and exits 0, prints "FAIL <case>: <why>" and
 * exits 1, or exits 3 after printing "UNAVAILABLE <why>" when no Vulkan
 * device opens. Lines starting with "INFO " carry values the test checks.
 *
 * The probe stands in for the driver front (src/runtime/gpu/btrc_gpu.c),
 * which is not part of this test: it writes each compute uniform block's
 * dispatch header and buffer length words, converts extents to workgroup
 * counts and creates pipelines itself, exactly as section 5 of
 * docs/design/gpu-native.md says the front does.
 *
 * Strict C11 plus POSIX's monotonic clock.
 */
#define _POSIX_C_SOURCE 200809L

#include <math.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if defined(__linux__) && !defined(__ANDROID__)
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#endif

#include "ProbeShaders.h"
#include "btrc_gpu_driver.h"

#define WAIT_NANOSECONDS 30000000000ull

static const BtrcGpuDriver* vk;
static BtrcGpuDevice* device;
static BtrcGpuDeviceInfo info;
static const char* current = "";

/* ------------------------------------------------------------------ */
/* Reporting                                                           */
/* ------------------------------------------------------------------ */

static void fail(const char* format, ...) {
    va_list arguments;
    va_start(arguments, format);
    printf("FAIL %s: ", current);
    vprintf(format, arguments);
    printf("\n");
    va_end(arguments);
    fflush(stdout);
    exit(1);
}

static void check(bool condition, const char* what) {
    if (!condition) { fail("%s", what); }
}

static void succeeded(bool done, const BtrcGpuError* error, const char* what) {
    if (!done) { fail("%s: status %d: %s", what, (int)error->status, error->message); }
}

static uint64_t now_nanoseconds(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint64_t)time.tv_sec * 1000000000ull + (uint64_t)time.tv_nsec;
}

/* ------------------------------------------------------------------ */
/* Objects                                                             */
/* ------------------------------------------------------------------ */

static void open_device(void) {
    vk = btrc_gpu_vulkan_driver();
    check(vk->abi == BTRC_GPU_DRIVER_ABI && vk->backend == BTRC_GPU_BACKEND_VULKAN, "the driver table's ABI words");
    if (!vk->available()) {
        printf("UNAVAILABLE no Vulkan loader or device\n");
        exit(3);
    }
    BtrcGpuDeviceDescriptor descriptor = {.backend = BTRC_GPU_BACKEND_VULKAN, .deviceIndex = -1};
    BtrcGpuError error = {0};
    device = vk->device_open(&descriptor, &error);
    if (device == NULL) {
        printf("UNAVAILABLE %s\n", error.message);
        exit(3);
    }
    vk->device_info(device, &info);
}

/* The size of every buffer the probe made, which the front would know. */
#define MAX_BUFFERS 256
static struct {
    BtrcGpuBuffer* buffer;
    uint64_t size;
} sizes[MAX_BUFFERS];

static uint64_t buffer_size(BtrcGpuBuffer* buffer) {
    for (int index = 0; index < MAX_BUFFERS; index++) {
        if (sizes[index].buffer == buffer) { return sizes[index].size; }
    }
    fail("a bound buffer of unknown size");
    return 0;
}

static BtrcGpuBuffer* make_buffer(uint64_t size, uint32_t usage, uint32_t storage) {
    BtrcGpuBufferDescriptor descriptor = {.size = size, .usage = usage, .storage = storage, .label = "probe"};
    BtrcGpuError error = {0};
    BtrcGpuBuffer* buffer = vk->buffer_create(device, &descriptor, &error);
    succeeded(buffer != NULL, &error, "buffer_create");
    for (int index = 0; index < MAX_BUFFERS; index++) {
        if (sizes[index].buffer == NULL || sizes[index].buffer == buffer) {
            sizes[index].buffer = buffer;
            sizes[index].size = size;
            break;
        }
    }
    if (storage != BTRC_GPU_STORAGE_DEVICE) { check(vk->buffer_contents(buffer) != NULL, "a host-visible buffer has contents"); }
    return buffer;
}

static const uint32_t ALL_BUFFER = BTRC_GPU_BUFFER_STORAGE | BTRC_GPU_BUFFER_COPY_SOURCE | BTRC_GPU_BUFFER_COPY_DESTINATION;

static BtrcGpuTexture* make_texture(uint32_t dimension, uint32_t format, uint32_t width, uint32_t height, uint32_t layers, uint32_t mips, uint32_t samples, uint32_t usage) {
    BtrcGpuTextureDescriptor descriptor = {
        .dimension = dimension,
        .format = format,
        .width = width,
        .height = height,
        .depthOrLayers = layers,
        .mipLevels = mips,
        .sampleCount = samples,
        .usage = usage,
        .label = "probe",
    };
    BtrcGpuError error = {0};
    BtrcGpuTexture* texture = vk->texture_create(device, &descriptor, &error);
    succeeded(texture != NULL, &error, "texture_create");
    return texture;
}

static BtrcGpuSampler* make_sampler(uint32_t filter) {
    BtrcGpuSamplerDescriptor descriptor = {
        .minFilter = filter,
        .magFilter = filter,
        .mipFilter = filter,
        .addressU = BTRC_GPU_ADDRESS_CLAMP_TO_EDGE,
        .addressV = BTRC_GPU_ADDRESS_CLAMP_TO_EDGE,
        .addressW = BTRC_GPU_ADDRESS_CLAMP_TO_EDGE,
        .maxAnisotropy = 1,
    };
    BtrcGpuError error = {0};
    BtrcGpuSampler* sampler = vk->sampler_create(device, &descriptor, &error);
    succeeded(sampler != NULL, &error, "sampler_create");
    return sampler;
}

static BtrcGpuPipeline* compute_pipeline(const BtrcGpuShaderDescriptor* shader) {
    BtrcGpuError error = {0};
    BtrcGpuPipeline* pipeline = vk->compute_pipeline_create(device, shader, &error);
    succeeded(pipeline != NULL, &error, shader->name);
    return pipeline;
}

static BtrcGpuBatch* begin(void) {
    BtrcGpuError error = {0};
    BtrcGpuBatch* batch = vk->batch_begin(device, &error);
    succeeded(batch != NULL, &error, "batch_begin");
    return batch;
}

static void submit_and_wait(BtrcGpuBatch* batch) {
    BtrcGpuError error = {0};
    BtrcGpuFence* fence = vk->batch_submit(batch, &error);
    succeeded(fence != NULL, &error, "batch_submit");
    BtrcGpuFenceState state = vk->fence_wait(fence, WAIT_NANOSECONDS, &error);
    if (state != BTRC_GPU_FENCE_SIGNALED) { fail("fence_wait reached state %d: %s", (int)state, error.message); }
    check(vk->fence_state(fence) == BTRC_GPU_FENCE_SIGNALED, "a waited fence reports SIGNALED");
    vk->fence_destroy(fence);
}

/* Copies host bytes into a buffer of any storage through an UPLOAD buffer. */
static void upload(BtrcGpuBuffer* buffer, const void* bytes, uint64_t size) {
    BtrcGpuBuffer* staging = make_buffer(size, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    memcpy(vk->buffer_contents(staging), bytes, (size_t)size);
    vk->buffer_did_modify(staging, 0, size);
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_buffer(batch, staging, 0, buffer, 0, size, &error), &error, "batch_copy_buffer");
    submit_and_wait(batch);
    vk->buffer_destroy(staging);
}

/* Reads a buffer of any storage back through a READBACK buffer. */
static void download(BtrcGpuBuffer* buffer, void* bytes, uint64_t size) {
    BtrcGpuBuffer* staging = make_buffer(size, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_buffer(batch, buffer, 0, staging, 0, size, &error), &error, "batch_copy_buffer");
    submit_and_wait(batch);
    memcpy(bytes, vk->buffer_contents(staging), (size_t)size);
    vk->buffer_destroy(staging);
}

static BtrcGpuTextureRegion region_of(BtrcGpuTexture* texture, uint32_t width, uint32_t height) {
    return (BtrcGpuTextureRegion){.texture = texture, .width = width, .height = height, .depth = 1};
}

static void upload_texels(BtrcGpuTexture* texture, const void* bytes, uint32_t width, uint32_t height, uint32_t texel) {
    uint64_t size = (uint64_t)width * height * texel;
    BtrcGpuBuffer* staging = make_buffer(size, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    memcpy(vk->buffer_contents(staging), bytes, (size_t)size);
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    BtrcGpuTexelLayout layout = {0, width * texel, height};
    BtrcGpuTextureRegion region = region_of(texture, width, height);
    succeeded(vk->batch_copy_buffer_to_texture(batch, staging, &layout, &region, &error), &error, "batch_copy_buffer_to_texture");
    submit_and_wait(batch);
    vk->buffer_destroy(staging);
}

/* Records a texture-to-READBACK copy into `batch` and returns the buffer. */
static BtrcGpuBuffer* record_texel_readback(BtrcGpuBatch* batch, BtrcGpuTexture* texture, uint32_t width, uint32_t height, uint32_t texel) {
    BtrcGpuBuffer* staging = make_buffer((uint64_t)width * height * texel, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuError error = {0};
    BtrcGpuTexelLayout layout = {0, width * texel, height};
    BtrcGpuTextureRegion region = region_of(texture, width, height);
    succeeded(vk->batch_copy_texture_to_buffer(batch, &region, staging, &layout, &error), &error, "batch_copy_texture_to_buffer");
    return staging;
}

/* ------------------------------------------------------------------ */
/* Typed calls, as the front makes them                                */
/* ------------------------------------------------------------------ */

typedef struct Call {
    const BtrcGpuShaderDescriptor* shader;
    uint8_t uniforms[512];
    BtrcGpuBoundResource resources[BTRC_GPU_MAX_BINDING_SLOTS];
    uint32_t resourceCount;
} Call;

static void call_init(Call* call, const BtrcGpuShaderDescriptor* shader) {
    memset(call, 0, sizeof *call);
    call->shader = shader;
    check(shader->uniformSize <= sizeof call->uniforms, "the probe's uniform image holds the block");
}

static void set_float(Call* call, uint32_t offset, float value) { memcpy(call->uniforms + offset, &value, sizeof value); }

static void set_uint(Call* call, uint32_t offset, uint32_t value) { memcpy(call->uniforms + offset, &value, sizeof value); }

static void set_int(Call* call, uint32_t offset, int32_t value) { memcpy(call->uniforms + offset, &value, sizeof value); }

static void set_bytes(Call* call, uint32_t offset, const void* bytes, size_t size) { memcpy(call->uniforms + offset, bytes, size); }

static BtrcGpuBoundResource* bind(Call* call, uint32_t slot, uint32_t stage) {
    BtrcGpuBoundResource* resource = &call->resources[call->resourceCount++];
    resource->slot = slot;
    resource->stage = stage;
    return resource;
}

static void bind_buffer(Call* call, uint32_t slot, BtrcGpuBuffer* buffer, uint64_t offset, uint64_t size) {
    BtrcGpuBoundResource* resource = bind(call, slot, call->shader->stage);
    resource->buffer = buffer;
    resource->offset = offset;
    resource->size = size;
}

static void bind_texture(Call* call, uint32_t slot, BtrcGpuTexture* texture, BtrcGpuSampler* sampler) {
    BtrcGpuBoundResource* resource = bind(call, slot, call->shader->stage);
    resource->texture = texture;
    resource->sampler = sampler;
}

static void bind_sampler(Call* call, uint32_t slot, BtrcGpuSampler* sampler) { bind(call, slot, call->shader->stage)->sampler = sampler; }

/* Writes every bound buffer's element count into its length word, as the
 * front does from the bound size and the descriptor's element size. */
static void write_lengths(Call* call) {
    const BtrcGpuShaderDescriptor* shader = call->shader;
    for (uint32_t row = 0; row < shader->bindingCount; row++) {
        const BtrcGpuBindingDescriptor* binding = &shader->bindings[row];
        if (binding->kind != BTRC_GPU_BINDING_BUFFER || binding->lengthOffset == BTRC_GPU_NO_LENGTH) { continue; }
        for (uint32_t index = 0; index < call->resourceCount; index++) {
            const BtrcGpuBoundResource* resource = &call->resources[index];
            if (resource->slot != binding->slot) { continue; }
            uint64_t size = resource->size != 0 ? resource->size : buffer_size(resource->buffer) - resource->offset;
            set_uint(call, binding->lengthOffset, (uint32_t)(size / binding->elementSize));
        }
    }
}

static BtrcGpuArguments arguments_of(Call* call) {
    BtrcGpuArguments arguments = {
        .shaders = {call->shader, NULL},
        .uniforms = {call->shader->uniformSize > 0 ? call->uniforms : NULL, NULL},
        .resources = call->resources,
        .resourceCount = call->resourceCount,
    };
    return arguments;
}

static uint32_t groups_for(uint32_t extent, uint32_t size) { return (extent + size - 1) / size; }

/* A dispatch over `x` by `y` by `z` in the shader's own dispatch shape. */
static void dispatch(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, Call* call, uint32_t x, uint32_t y, uint32_t z) {
    const BtrcGpuShaderDescriptor* shader = call->shader;
    uint32_t header[4] = {x, y, z, 0};
    set_bytes(call, 0, header, sizeof header);
    write_lengths(call);
    uint32_t groups[3] = {x, y, z};
    if (shader->dispatchShape != BTRC_GPU_DISPATCH_GROUPS) {
        for (uint32_t axis = 0; axis < 3; axis++) { groups[axis] = groups_for(groups[axis], shader->workgroupSize[axis]); }
    }
    BtrcGpuArguments arguments = arguments_of(call);
    BtrcGpuError error = {0};
    succeeded(vk->batch_dispatch(batch, pipeline, &arguments, groups[0], groups[1], groups[2], &error), &error, "batch_dispatch");
}

static void dispatch_indirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, Call* call, BtrcGpuBuffer* indirect, uint64_t offset) {
    uint32_t header[4] = {0, 0, 0, 0};
    set_bytes(call, 0, header, sizeof header);
    write_lengths(call);
    BtrcGpuArguments arguments = arguments_of(call);
    BtrcGpuError error = {0};
    succeeded(vk->batch_dispatch_indirect(batch, pipeline, &arguments, indirect, offset, &error), &error, "batch_dispatch_indirect");
}

/* ------------------------------------------------------------------ */
/* Number formats                                                      */
/* ------------------------------------------------------------------ */

static uint32_t float_bits(float value) {
    uint32_t bits;
    memcpy(&bits, &value, sizeof bits);
    return bits;
}

static float bits_float(uint32_t bits) {
    float value;
    memcpy(&value, &bits, sizeof value);
    return value;
}

/* IEEE binary16 from binary32, round to nearest even; finite inputs only. */
static uint16_t half_from_float(float value) {
    uint32_t bits = float_bits(value);
    uint32_t sign = (bits >> 16) & 0x8000u;
    int exponent = (int)((bits >> 23) & 0xFFu) - 127 + 15;
    uint32_t mantissa = bits & 0x7FFFFFu;
    if (exponent <= 0) { return (uint16_t)sign; }
    uint32_t half = ((uint32_t)exponent << 10) | (mantissa >> 13);
    uint32_t rest = mantissa & 0x1FFFu;
    if (rest > 0x1000u || (rest == 0x1000u && (half & 1u) != 0)) { half++; }
    return (uint16_t)(sign | half);
}

static float float_from_half(uint16_t half) {
    uint32_t sign = ((uint32_t)half & 0x8000u) << 16;
    uint32_t exponent = ((uint32_t)half >> 10) & 0x1Fu;
    uint32_t mantissa = (uint32_t)half & 0x3FFu;
    if (exponent == 0) { return bits_float(sign); }
    return bits_float(sign | ((exponent - 15 + 127) << 23) | (mantissa << 13));
}

/* The BFloat16 conversion of gpu.toml: round to nearest even. */
static uint16_t bfloat_from_float(float value) {
    uint32_t bits = float_bits(value);
    uint32_t high = bits >> 16;
    if (isnan(value)) { return (uint16_t)(high | 64u); }
    return (uint16_t)((bits + ((high & 1u) + 32767u)) >> 16);
}

static float float_from_bfloat(uint16_t value) { return bits_float((uint32_t)value << 16); }

static bool near(float actual, float expected, float tolerance) { return fabsf(actual - expected) <= tolerance; }

/* ------------------------------------------------------------------ */
/* Cases                                                               */
/* ------------------------------------------------------------------ */

static void case_available(void) {
    printf("INFO name=%s\n", info.name);
    printf("INFO features=%u\n", (unsigned)info.features);
    printf("INFO maxTextureDimension2D=%u\n", (unsigned)info.maxTextureDimension2D);
    printf("INFO maxTextureDimension3D=%u\n", (unsigned)info.maxTextureDimension3D);
    printf("INFO maxTextureArrayLayers=%u\n", (unsigned)info.maxTextureArrayLayers);
    printf("INFO maxBufferSize=%llu\n", (unsigned long long)info.maxBufferSize);
    printf("INFO maxBufferBindingSize=%llu\n", (unsigned long long)info.maxBufferBindingSize);
    printf("INFO maxUniformBlockSize=%llu\n", (unsigned long long)info.maxUniformBlockSize);
    printf("INFO maxSampleCount=%u\n", (unsigned)info.maxSampleCount);
    printf("INFO maxWorkgroupTotal=%u\n", (unsigned)info.maxWorkgroupTotal);
    printf("INFO maxWorkgroupsPerDimension=%u\n", (unsigned)info.maxWorkgroupsPerDimension);
    printf("INFO totalMemory=%llu\n", (unsigned long long)info.totalMemory);
}

/* The limits granted are usable: a texture as wide as the reported maximum
 * exists, and every limit is at least Vulkan 1.2's required minimum. */
static void case_limits(void) {
    check(info.backend == BTRC_GPU_BACKEND_VULKAN, "device_info names the Vulkan backend");
    check((info.features & BTRC_GPU_FEATURE_RENDER) != 0, "a Vulkan device renders");
    check(info.maxTextureDimension2D >= 4096 && info.maxTextureDimension3D >= 256 && info.maxTextureArrayLayers >= 256, "texture limits");
    check(info.maxBufferBindingSize >= 134217728ull && info.maxUniformBlockSize == info.maxBufferBindingSize, "binding limits");
    check(info.maxBufferSize >= info.maxBufferBindingSize, "the buffer limit covers a binding");
    check(info.maxSampleCount >= 4 && info.maxWorkgroupTotal >= 128 && info.maxWorkgroupsPerDimension >= 65535, "sample and workgroup limits");
    BtrcGpuTexture* wide = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, info.maxTextureDimension2D, 1, 1, 1, 1, BTRC_GPU_TEXTURE_SAMPLED);
    vk->texture_destroy(wide);
}

/* scaleValues over DEVICE buffers (through UPLOAD and READBACK copies) and
 * over SHARED buffers the host reads and writes in place, twice, the second
 * time after changing part of the input. With
 * BTRC_GPU_VULKAN_MIRROR_SHARED=1 the SHARED half takes the discrete-GPU
 * path: a device buffer with a host mirror. */
static void case_storage(void) {
    enum { COUNT = 1000 };
    const uint64_t size = COUNT * sizeof(float);
    float values[COUNT];
    float results[COUNT];
    for (int index = 0; index < COUNT; index++) { values[index] = (float)index * 0.5f; }
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    printf("INFO unified=%d\n", (info.features & BTRC_GPU_FEATURE_UNIFIED_MEMORY) != 0 ? 1 : 0);

    BtrcGpuBuffer* input = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuBuffer* output = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    check(vk->buffer_contents(input) == NULL, "a DEVICE buffer has no host address");
    upload(input, values, size);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 2.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 1.0f);
    bind_buffer(&call, 1, input, 0, 0);
    bind_buffer(&call, 2, output, 0, 0);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    submit_and_wait(batch);
    download(output, results, size);
    for (int index = 0; index < COUNT; index++) {
        if (results[index] != values[index] * 2.0f + 1.0f) { fail("DEVICE element %d is %g", index, (double)results[index]); }
    }

    BtrcGpuBuffer* shared = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* sharedOut = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    float* host = vk->buffer_contents(shared);
    float* hostOut = vk->buffer_contents(sharedOut);
    memcpy(host, values, (size_t)size);
    vk->buffer_did_modify(shared, 0, size);
    for (int round = 0; round < 2; round++) {
        if (round == 1) {
            /* Only the second hundred elements change. */
            for (int index = 100; index < 200; index++) { host[index] = -1.0f * (float)index; }
            vk->buffer_did_modify(shared, 100 * sizeof(float), 100 * sizeof(float));
        }
        batch = begin();
        call_init(&call, &scaleValues__gpu);
        set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 3.0f);
        set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, -2.0f);
        bind_buffer(&call, 1, shared, 0, 0);
        bind_buffer(&call, 2, sharedOut, 0, 0);
        dispatch(batch, pipeline, &call, COUNT, 1, 1);
        submit_and_wait(batch);
        for (int index = 0; index < COUNT; index++) {
            float input = round == 1 && index >= 100 && index < 200 ? -1.0f * (float)index : values[index];
            if (hostOut[index] != input * 3.0f - 2.0f) { fail("SHARED round %d element %d is %g", round, index, (double)hostOut[index]); }
        }
    }
    vk->buffer_destroy(input);
    vk->buffer_destroy(output);
    vk->buffer_destroy(shared);
    vk->buffer_destroy(sharedOut);
    vk->pipeline_destroy(pipeline);
}

static int released;

static void count_release(void* bytes, uint64_t size, void* context) {
    (void)bytes;
    (void)size;
    released += *(int*)context;
}

/* buffer_wrap_host shares the bytes when the device has HOST_NO_COPY: a
 * kernel's writes are visible through the host's own pointer. Otherwise it
 * fails with UNSUPPORTED. */
static void case_wrap_host(void) {
    const uint64_t size = 65536;
    void* bytes = aligned_alloc(65536, (size_t)size);
    check(bytes != NULL, "aligned_alloc");
    memset(bytes, 0, (size_t)size);
    BtrcGpuBufferDescriptor descriptor = {.size = size, .usage = ALL_BUFFER, .storage = BTRC_GPU_STORAGE_SHARED};
    BtrcGpuError error = {0};
    int one = 1;
    BtrcGpuBuffer* wrapped = vk->buffer_wrap_host(device, &descriptor, bytes, count_release, &one, &error);
    if ((info.features & BTRC_GPU_FEATURE_HOST_NO_COPY) == 0) {
        check(wrapped == NULL && error.status == BTRC_GPU_UNSUPPORTED, "wrap_host without HOST_NO_COPY fails with UNSUPPORTED");
        printf("INFO wrap=unsupported\n");
        free(bytes);
        return;
    }
    succeeded(wrapped != NULL, &error, "buffer_wrap_host");
    check(vk->buffer_contents(wrapped) == bytes, "a wrapped buffer's contents are the host's bytes");
    enum { COUNT = 256 };
    float values[COUNT];
    for (int index = 0; index < COUNT; index++) { values[index] = (float)index; }
    BtrcGpuBuffer* input = make_buffer(sizeof values, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    upload(input, values, sizeof values);
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 1.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 7.0f);
    bind_buffer(&call, 1, input, 0, 0);
    bind_buffer(&call, 2, wrapped, 0, sizeof values);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    submit_and_wait(batch);
    const float* host = bytes;
    for (int index = 0; index < COUNT; index++) {
        if (host[index] != (float)index + 7.0f) { fail("wrapped element %d is %g", index, (double)host[index]); }
    }
    vk->buffer_destroy(wrapped);
    check(released == 1, "the release callback runs once when the wrapped buffer goes");
    vk->buffer_destroy(input);
    vk->pipeline_destroy(pipeline);
    free(bytes);
    printf("INFO wrap=supported\n");
}

/* One batch: a read after a write (A -> B -> C), and a write after a read
 * (A is read by the first dispatch and written by the third). Each later
 * command sees the earlier one's writes. */
static void case_barriers(void) {
    enum { COUNT = 4096 };
    const uint64_t size = COUNT * sizeof(float);
    float values[COUNT];
    for (int index = 0; index < COUNT; index++) { values[index] = (float)(index % 97); }
    BtrcGpuBuffer* a = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* b = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuBuffer* c = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuBuffer* last = make_buffer(size, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBuffer* first = make_buffer(size, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    memcpy(vk->buffer_contents(a), values, (size_t)size);
    vk->buffer_did_modify(a, 0, size);
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    BtrcGpuBatch* batch = begin();
    const struct {
        BtrcGpuBuffer* from;
        BtrcGpuBuffer* to;
        float scale;
        float offset;
    } steps[3] = {{a, b, 2.0f, 1.0f}, {b, c, 3.0f, -1.0f}, {b, a, 1.0f, 0.0f}};
    for (int step = 0; step < 3; step++) {
        Call call;
        call_init(&call, &scaleValues__gpu);
        set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, steps[step].scale);
        set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, steps[step].offset);
        bind_buffer(&call, 1, steps[step].from, 0, 0);
        bind_buffer(&call, 2, steps[step].to, 0, 0);
        dispatch(batch, pipeline, &call, COUNT, 1, 1);
    }
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_buffer(batch, c, 0, last, 0, size, &error), &error, "batch_copy_buffer");
    succeeded(vk->batch_copy_buffer(batch, a, 0, first, 0, size, &error), &error, "batch_copy_buffer");
    submit_and_wait(batch);
    const float* chained = vk->buffer_contents(last);
    const float* rewritten = vk->buffer_contents(first);
    for (int index = 0; index < COUNT; index++) {
        float once = values[index] * 2.0f + 1.0f;
        if (chained[index] != once * 3.0f - 1.0f) { fail("read after write: element %d is %g", index, (double)chained[index]); }
        if (rewritten[index] != once) { fail("write after read: element %d is %g", index, (double)rewritten[index]); }
    }
    vk->buffer_destroy(a);
    vk->buffer_destroy(b);
    vk->buffer_destroy(c);
    vk->buffer_destroy(last);
    vk->buffer_destroy(first);
    vk->pipeline_destroy(pipeline);
}

/* Thousands of dispatches in one batch, each with its own uniform block:
 * the staging ring takes several chunks and the batch several descriptor
 * pools. A second batch reuses what the first returned. */
static void case_ring(void) {
    enum { CALLS = 2500, STRIDE = 256 };
    const uint64_t size = (uint64_t)CALLS * STRIDE;
    BtrcGpuBuffer* input = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* output = make_buffer(size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    float* values = vk->buffer_contents(input);
    float* results = vk->buffer_contents(output);
    for (int call = 0; call < CALLS; call++) { values[call * (STRIDE / 4)] = (float)call; }
    vk->buffer_did_modify(input, 0, size);
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    for (int round = 1; round <= 2; round++) {
        BtrcGpuBatch* batch = begin();
        for (int number = 0; number < CALLS; number++) {
            Call call;
            call_init(&call, &scaleValues__gpu);
            set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, (float)round);
            set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, (float)number * 0.25f);
            bind_buffer(&call, 1, input, (uint64_t)number * STRIDE, STRIDE);
            bind_buffer(&call, 2, output, (uint64_t)number * STRIDE, STRIDE);
            dispatch(batch, pipeline, &call, 1, 1, 1);
        }
        submit_and_wait(batch);
        for (int number = 0; number < CALLS; number++) {
            float expected = (float)number * (float)round + (float)number * 0.25f;
            float actual = results[number * (STRIDE / 4)];
            if (actual != expected) { fail("round %d call %d wrote %g, not %g", round, number, (double)actual, (double)expected); }
        }
    }
    vk->buffer_destroy(input);
    vk->buffer_destroy(output);
    vk->pipeline_destroy(pipeline);
}

static void check_inverted(const uint8_t* texels, const uint8_t* original, int count, bool twice, const char* what) {
    for (int index = 0; index < count; index++) {
        int expected = twice ? original[index] : 255 - original[index];
        if (abs((int)texels[index] - expected) > 1) { fail("%s: byte %d is %d, not %d", what, index, texels[index], expected); }
    }
}

/* Layouts across batches: an upload, a dispatch that loads one texture and
 * stores another, and a readback each in their own batch; then a texture
 * copy, the same dispatch and a readback in one batch. */
static void case_layouts(void) {
    enum { SIDE = 8, BYTES = SIDE * SIDE * 4 };
    uint8_t pattern[BYTES];
    for (int index = 0; index < BYTES; index++) { pattern[index] = (uint8_t)((index * 29 + 3) % 256); }
    uint32_t usage = BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_STORAGE | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION;
    BtrcGpuTexture* source = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, usage);
    BtrcGpuTexture* target = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, usage);
    BtrcGpuPipeline* pipeline = compute_pipeline(&invert__gpu);
    upload_texels(source, pattern, SIDE, SIDE, 4);

    Call call;
    call_init(&call, &invert__gpu);
    set_float(&call, STRUCT_invert_GpuUniforms_strength, 1.0f);
    bind_texture(&call, 1, source, NULL);
    bind_texture(&call, 2, target, NULL);
    BtrcGpuBatch* batch = begin();
    dispatch(batch, pipeline, &call, SIDE, SIDE, 1);
    submit_and_wait(batch);
    batch = begin();
    BtrcGpuBuffer* readback = record_texel_readback(batch, target, SIDE, SIDE, 4);
    submit_and_wait(batch);
    check_inverted(vk->buffer_contents(readback), pattern, BYTES, false, "separate batches");
    vk->buffer_destroy(readback);

    batch = begin();
    BtrcGpuTextureRegion from = region_of(target, SIDE, SIDE);
    BtrcGpuTextureRegion to = region_of(source, SIDE, SIDE);
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_texture(batch, &from, &to, &error), &error, "batch_copy_texture");
    call_init(&call, &invert__gpu);
    set_float(&call, STRUCT_invert_GpuUniforms_strength, 1.0f);
    bind_texture(&call, 1, source, NULL);
    bind_texture(&call, 2, target, NULL);
    dispatch(batch, pipeline, &call, SIDE, SIDE, 1);
    readback = record_texel_readback(batch, target, SIDE, SIDE, 4);
    submit_and_wait(batch);
    check_inverted(vk->buffer_contents(readback), pattern, BYTES, true, "one batch");
    vk->buffer_destroy(readback);
    vk->texture_destroy(source);
    vk->texture_destroy(target);
    vk->pipeline_destroy(pipeline);
}

/* Timeline-semaphore fences: a long kernel's fence is PENDING after a short
 * timed wait that took at least that long on the monotonic clock, and
 * device_wait_idle reports TIMEOUT; both succeed later, and a signaled
 * fence answers a zero-time wait. */
static void case_fence(void) {
    enum { COUNT = 65536 };
    BtrcGpuBuffer* output = make_buffer(COUNT * sizeof(float), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuPipeline* pipeline = compute_pipeline(&spin__gpu);
    /* Measure a short run, then size the long one to about half a second.
     * The first submission also pays one-time costs (pipeline compilation,
     * queue setup) that can dwarf the kernel on a virtualized GPU, so an
     * untimed run comes first and the measurement sees only the kernel. */
    uint32_t rounds = 2048;
    uint64_t elapsed = 0;
    {
        BtrcGpuBatch* warm = begin();
        Call call;
        call_init(&call, &spin__gpu);
        set_uint(&call, STRUCT_spin_GpuUniforms_rounds, rounds);
        bind_buffer(&call, 1, output, 0, 0);
        dispatch(warm, pipeline, &call, COUNT, 1, 1);
        submit_and_wait(warm);
    }
    while (true) {
        BtrcGpuBatch* batch = begin();
        Call call;
        call_init(&call, &spin__gpu);
        set_uint(&call, STRUCT_spin_GpuUniforms_rounds, rounds);
        bind_buffer(&call, 1, output, 0, 0);
        dispatch(batch, pipeline, &call, COUNT, 1, 1);
        uint64_t start = now_nanoseconds();
        submit_and_wait(batch);
        elapsed = now_nanoseconds() - start;
        if (elapsed >= 20000000ull || rounds >= (1u << 26)) { break; }
        rounds *= 4;
    }
    uint64_t scaled = (uint64_t)rounds * 500000000ull / (elapsed > 0 ? elapsed : 1);
    if (scaled < rounds) { scaled = rounds; }
    if (scaled > (1u << 28)) { scaled = 1u << 28; }
    rounds = (uint32_t)scaled;
    printf("INFO rounds=%u\n", (unsigned)rounds);

    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &spin__gpu);
    set_uint(&call, STRUCT_spin_GpuUniforms_rounds, rounds);
    bind_buffer(&call, 1, output, 0, 0);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    BtrcGpuError error = {0};
    BtrcGpuFence* fence = vk->batch_submit(batch, &error);
    succeeded(fence != NULL, &error, "batch_submit");
    uint64_t start = now_nanoseconds();
    error.status = BTRC_GPU_OK;
    BtrcGpuFenceState state = vk->fence_wait(fence, 2000000ull, &error);
    uint64_t waited = now_nanoseconds() - start;
    check(state == BTRC_GPU_FENCE_PENDING, "a 2 ms wait on a long kernel times out");
    check(error.status == BTRC_GPU_OK, "a timed-out wait leaves the error untouched");
    check(waited >= 2000000ull, "a timed-out wait lasted its whole time limit");
    check(vk->fence_state(fence) == BTRC_GPU_FENCE_PENDING, "fence_state of running work is PENDING");
    bool idle = vk->device_wait_idle(device, 1000000ull, &error);
    check(!idle && error.status == BTRC_GPU_TIMEOUT, "device_wait_idle reports TIMEOUT while work runs");
    error.status = BTRC_GPU_OK;
    state = vk->fence_wait(fence, WAIT_NANOSECONDS, &error);
    check(state == BTRC_GPU_FENCE_SIGNALED, "the timed-out fence is waited on again and signals");
    check(vk->fence_wait(fence, 0, &error) == BTRC_GPU_FENCE_SIGNALED, "a zero-time wait on a signaled fence");
    check(vk->device_wait_idle(device, 0, &error), "device_wait_idle when nothing runs");
    const float* results = vk->buffer_contents(output);
    for (int index = 0; index < COUNT; index++) {
        if (results[index] != 2.0f) { fail("spin element %d is %g", index, (double)results[index]); }
    }
    vk->fence_destroy(fence);
    vk->buffer_destroy(output);
    vk->pipeline_destroy(pipeline);
}

static int32_t collatz_steps(int32_t start, int32_t limit) {
    int32_t current = start;
    int32_t steps = 0;
    for (;;) {
        if (current <= 1) { break; }
        if (steps >= limit) { return -1; }
        steps = steps + 1;
        if ((current & 1) == 0) {
            current = current >> 1;
            continue;
        }
        current = current * 3 + 1;
    }
    return steps;
}

/* classify: a helper with a loop, break, continue and an early return, and
 * a switch with a shared case and an if/else, against the same code here. */
static void case_control_flow(void) {
    enum { COUNT = 300 };
    int32_t values[COUNT];
    for (int index = 0; index < COUNT; index++) { values[index] = index * 7 + 1; }
    BtrcGpuBuffer* input = make_buffer(sizeof values, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* output = make_buffer(sizeof values, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    memcpy(vk->buffer_contents(input), values, sizeof values);
    vk->buffer_did_modify(input, 0, sizeof values);
    BtrcGpuPipeline* pipeline = compute_pipeline(&classify__gpu);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &classify__gpu);
    set_int(&call, STRUCT_classify_GpuUniforms_limit, 60);
    bind_buffer(&call, 1, input, 0, 0);
    bind_buffer(&call, 2, output, 0, 0);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    submit_and_wait(batch);
    const int32_t* kinds = vk->buffer_contents(output);
    for (int index = 0; index < COUNT; index++) {
        int32_t steps = collatz_steps(values[index], 60);
        int32_t kind;
        switch (steps % 4) {
            case 0: kind = 10; break;
            case 1:
            case 2: kind = values[index] > 100 ? 20 : 21; break;
            case -1: kind = -1; break;
            default: kind = 30; break;
        }
        int32_t expected = (steps < 0 ? 0 : kind) + steps;
        if (kinds[index] != expected) { fail("value %d classified %d, not %d", values[index], kinds[index], expected); }
    }
    vk->buffer_destroy(input);
    vk->buffer_destroy(output);
    vk->pipeline_destroy(pipeline);
}

/* rotate: SharedMemory, a barrier, workgroup and local ids over three
 * workgroups of a 40-element buffer. */
static void case_shared_memory(void) {
    enum { LENGTH = 40, GROUP = 16 };
    float values[LENGTH];
    for (int index = 0; index < LENGTH; index++) { values[index] = (float)(index * 3 + 1); }
    BtrcGpuBuffer* buffer = make_buffer(sizeof values, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    memcpy(vk->buffer_contents(buffer), values, sizeof values);
    vk->buffer_did_modify(buffer, 0, sizeof values);
    BtrcGpuPipeline* pipeline = compute_pipeline(&rotate__gpu);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &rotate__gpu);
    bind_buffer(&call, 1, buffer, 0, 0);
    dispatch(batch, pipeline, &call, (LENGTH + GROUP - 1) / GROUP, 1, 1);
    submit_and_wait(batch);
    const float* results = vk->buffer_contents(buffer);
    for (int index = 0; index < LENGTH; index++) {
        int group = index / GROUP;
        int neighbour = group * GROUP + (index % GROUP + 1) % GROUP;
        float expected = (neighbour < LENGTH ? values[neighbour] : 0.0f) + (float)group;
        if (results[index] != expected) { fail("element %d is %g, not %g", index, (double)results[index], (double)expected); }
    }
    vk->buffer_destroy(buffer);
    vk->pipeline_destroy(pipeline);
}

/* histogram: atomic adds from many invocations into ten bins. */
static void case_atomics(void) {
    enum { COUNT = 5000, BINS = 10 };
    uint32_t samples[COUNT];
    uint32_t expected[BINS] = {0};
    for (int index = 0; index < COUNT; index++) {
        samples[index] = (uint32_t)((index * 37) % 13);
        if (samples[index] < BINS) { expected[samples[index]]++; }
    }
    BtrcGpuBuffer* input = make_buffer(sizeof samples, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* bins = make_buffer(BINS * sizeof(uint32_t), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* extremes = make_buffer(2 * sizeof(int32_t), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    memcpy(vk->buffer_contents(input), samples, sizeof samples);
    vk->buffer_did_modify(input, 0, sizeof samples);
    memset(vk->buffer_contents(bins), 0, BINS * sizeof(uint32_t));
    vk->buffer_did_modify(bins, 0, BINS * sizeof(uint32_t));
    memset(vk->buffer_contents(extremes), 0, 2 * sizeof(int32_t));
    vk->buffer_did_modify(extremes, 0, 2 * sizeof(int32_t));
    BtrcGpuPipeline* pipeline = compute_pipeline(&histogram__gpu);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &histogram__gpu);
    bind_buffer(&call, 1, input, 0, 0);
    bind_buffer(&call, 2, bins, 0, 0);
    bind_buffer(&call, 3, extremes, 0, 0);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    submit_and_wait(batch);
    const uint32_t* counted = vk->buffer_contents(bins);
    for (int bin = 0; bin < BINS; bin++) {
        if (counted[bin] != expected[bin]) { fail("bin %d counted %u, not %u", bin, counted[bin], expected[bin]); }
    }
    vk->buffer_destroy(input);
    vk->buffer_destroy(bins);
    vk->buffer_destroy(extremes);
    vk->pipeline_destroy(pipeline);
}

/* mixTypes: Float16, BFloat16, 64-bit integers, bytes and bool in buffers
 * and in a struct element. */
static void case_storage_types(void) {
    const uint32_t needed = mixTypes__gpu.requiredFeatures;
    if ((info.features & needed) != needed) { fail("the device lacks features 0x%x mixTypes needs", (unsigned)(needed & ~info.features)); }
    enum { COUNT = 64 };
    uint16_t halves[COUNT];
    uint16_t brains[COUNT];
    int64_t wides[COUNT];
    uint64_t unsignedValues[COUNT];
    uint8_t bytes[COUNT];
    uint8_t flags[COUNT];
    uint8_t records[COUNT * STRUCT_Sample_SIZE];
    memset(records, 0, sizeof records);
    for (int index = 0; index < COUNT; index++) {
        halves[index] = half_from_float((float)index * 0.25f);
        brains[index] = bfloat_from_float(1.0f + (float)index);
        wides[index] = (int64_t)index * 1000000007ll;
        unsignedValues[index] = 0;
        bytes[index] = (uint8_t)(index * 5);
        flags[index] = (uint8_t)(index % 3 == 0 ? 1 : 0);
    }
    const int64_t bias = -5000000000ll;
    struct {
        const void* bytes;
        size_t size;
        BtrcGpuBuffer* buffer;
    } buffers[7] = {
        {halves, sizeof halves, NULL},
        {brains, sizeof brains, NULL},
        {wides, sizeof wides, NULL},
        {unsignedValues, sizeof unsignedValues, NULL},
        {bytes, sizeof bytes, NULL},
        {flags, sizeof flags, NULL},
        {records, sizeof records, NULL},
    };
    BtrcGpuPipeline* pipeline = compute_pipeline(&mixTypes__gpu);
    Call call;
    call_init(&call, &mixTypes__gpu);
    memcpy(call.uniforms + STRUCT_mixTypes_GpuUniforms_bias, &bias, sizeof bias);
    for (uint32_t slot = 1; slot <= 7; slot++) {
        buffers[slot - 1].buffer = make_buffer(buffers[slot - 1].size, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
        memcpy(vk->buffer_contents(buffers[slot - 1].buffer), buffers[slot - 1].bytes, buffers[slot - 1].size);
        vk->buffer_did_modify(buffers[slot - 1].buffer, 0, buffers[slot - 1].size);
        bind_buffer(&call, slot, buffers[slot - 1].buffer, 0, 0);
    }
    BtrcGpuBatch* batch = begin();
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    submit_and_wait(batch);
    const uint16_t* outHalves = vk->buffer_contents(buffers[0].buffer);
    const uint16_t* outBrains = vk->buffer_contents(buffers[1].buffer);
    const int64_t* outWides = vk->buffer_contents(buffers[2].buffer);
    const uint64_t* outUnsigned = vk->buffer_contents(buffers[3].buffer);
    const uint8_t* outBytes = vk->buffer_contents(buffers[4].buffer);
    const uint8_t* outFlags = vk->buffer_contents(buffers[5].buffer);
    const uint8_t* outRecords = vk->buffer_contents(buffers[6].buffer);
    for (int index = 0; index < COUNT; index++) {
        float half = float_from_half(halves[index]);
        float total = half + float_from_bfloat(brains[index]);
        int64_t summed = wides[index] + bias;
        if (outHalves[index] != half_from_float(total)) { fail("Float16 element %d is 0x%04x", index, outHalves[index]); }
        if (outBrains[index] != bfloat_from_float(total)) { fail("BFloat16 element %d is 0x%04x", index, outBrains[index]); }
        if (outWides[index] != summed) { fail("int64 element %d is %lld", index, (long long)outWides[index]); }
        if (outUnsigned[index] != (uint64_t)index << 3) { fail("uint64 element %d is %llu", index, (unsigned long long)outUnsigned[index]); }
        if (outBytes[index] != (uint8_t)(bytes[index] + 1)) { fail("byte element %d is %u", index, outBytes[index]); }
        if (outFlags[index] != (flags[index] == 0 ? 1 : 0)) { fail("bool element %d is %u", index, outFlags[index]); }
        const uint8_t* record = outRecords + (size_t)index * STRUCT_Sample_SIZE;
        uint16_t weight;
        uint16_t coarse;
        int64_t recordTotal;
        memcpy(&weight, record + STRUCT_Sample_weight, sizeof weight);
        memcpy(&coarse, record + STRUCT_Sample_coarse, sizeof coarse);
        memcpy(&recordTotal, record + STRUCT_Sample_total, sizeof recordTotal);
        check(record[STRUCT_Sample_enabled] == (bytes[index] != 0 ? 1 : 0), "the in-place bool field store");
        check(record[STRUCT_Sample_level] == (uint8_t)(uint32_t)summed, "the struct's byte field");
        check(weight == half_from_float(total) && coarse == bfloat_from_float(half), "the struct's 16-bit fields");
        check(recordTotal == index, "the struct's int64 field");
        check(record[STRUCT_Sample_flags + 2] == 1 && record[STRUCT_Sample_flags] == 0, "the struct's bool array");
    }
    for (int buffer = 0; buffer < 7; buffer++) { vk->buffer_destroy(buffers[buffer].buffer); }
    vk->pipeline_destroy(pipeline);
}

static float unorm(uint8_t value) { return (float)value / 255.0f; }

/* Sampling at a mip level through a combined image sampler and through a
 * texture with a separate sampler, after generate_mipmaps. */
static void case_sampling(void) {
    enum { SIDE = 4 };
    uint8_t texels[SIDE * SIDE * 4];
    for (int index = 0; index < SIDE * SIDE * 4; index++) { texels[index] = (uint8_t)((index * 53 + 11) % 256); }
    BtrcGpuTexture* texture = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 3, 1, BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_COPY_DESTINATION);
    upload_texels(texture, texels, SIDE, SIDE, 4);
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_generate_mipmaps(batch, texture, &error), &error, "batch_generate_mipmaps");
    submit_and_wait(batch);
    /* The 1x1 level: the mean of the 2x2 level's means. */
    float smallest[4];
    for (int channel = 0; channel < 4; channel++) {
        float sum = 0.0f;
        for (int row = 0; row < SIDE; row++) {
            for (int column = 0; column < SIDE; column++) { sum += unorm(texels[(row * SIDE + column) * 4 + channel]); }
        }
        smallest[channel] = sum / (float)(SIDE * SIDE);
    }
    BtrcGpuSampler* nearest = make_sampler(BTRC_GPU_FILTER_NEAREST);
    const BtrcGpuShaderDescriptor* shaders[2] = {&sampleCombined__gpu, &sampleSeparate__gpu};
    for (int form = 0; form < 2; form++) {
        BtrcGpuBuffer* output = make_buffer(SIDE * 4 * sizeof(float), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
        BtrcGpuPipeline* pipeline = compute_pipeline(shaders[form]);
        for (int level = 0; level <= 2; level += 2) {
            Call call;
            call_init(&call, shaders[form]);
            set_float(&call, form == 0 ? STRUCT_sampleCombined_GpuUniforms_width : STRUCT_sampleSeparate_GpuUniforms_width, (float)SIDE);
            set_float(&call, form == 0 ? STRUCT_sampleCombined_GpuUniforms_v : STRUCT_sampleSeparate_GpuUniforms_v, 2.5f / (float)SIDE);
            set_float(&call, form == 0 ? STRUCT_sampleCombined_GpuUniforms_level : STRUCT_sampleSeparate_GpuUniforms_level, (float)level);
            if (form == 0) {
                bind_texture(&call, 1, texture, nearest);
            } else {
                bind_texture(&call, 1, texture, NULL);
                bind_sampler(&call, 2, nearest);
            }
            bind_buffer(&call, 3, output, 0, 0);
            batch = begin();
            dispatch(batch, pipeline, &call, SIDE, 1, 1);
            submit_and_wait(batch);
            const float* sampled = vk->buffer_contents(output);
            for (int column = 0; column < SIDE; column++) {
                for (int channel = 0; channel < 4; channel++) {
                    float expected = level == 0 ? unorm(texels[(2 * SIDE + column) * 4 + channel]) : smallest[channel];
                    float tolerance = level == 0 ? 0.5f / 255.0f : 3.0f / 255.0f;
                    if (!near(sampled[column * 4 + channel], expected, tolerance)) { fail("form %d level %d column %d channel %d is %g, not %g", form, level, column, channel, (double)sampled[column * 4 + channel], (double)expected); }
                }
            }
        }
        vk->pipeline_destroy(pipeline);
        vk->buffer_destroy(output);
    }
    vk->sampler_destroy(nearest);
    vk->texture_destroy(texture);
}

/* ------------------------------------------------------------------ */
/* Rendering                                                           */
/* ------------------------------------------------------------------ */

typedef struct Corner {
    float position[2];
    float pad[2];
    float color[4];
} Corner;

typedef struct Placement {
    float offset[2];
    int32_t layer;
    int32_t pad;
} Placement;

_Static_assert(sizeof(Corner) == STRUCT_Corner_SIZE && offsetof(Corner, color) == STRUCT_Corner_color, "Corner layout");
_Static_assert(sizeof(Placement) == STRUCT_Placement_SIZE && offsetof(Placement, layer) == STRUCT_Placement_layer, "Placement layout");

static BtrcGpuBuffer* vertex_buffer(const void* bytes, uint64_t size, uint32_t usage) {
    BtrcGpuBuffer* buffer = make_buffer(size, usage | BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_SHARED);
    memcpy(vk->buffer_contents(buffer), bytes, (size_t)size);
    vk->buffer_did_modify(buffer, 0, size);
    return buffer;
}

/* The six corners of the square from (left, bottom) to (right, top) in clip
 * space, with y up, all one color. */
static void square(Corner corners[6], float left, float bottom, float right, float top, const float color[4]) {
    const float points[6][2] = {{left, bottom}, {right, bottom}, {right, top}, {left, bottom}, {right, top}, {left, top}};
    for (int index = 0; index < 6; index++) {
        memset(&corners[index], 0, sizeof corners[index]);
        corners[index].position[0] = points[index][0];
        corners[index].position[1] = points[index][1];
        memcpy(corners[index].color, color, sizeof corners[index].color);
    }
}

static const float IDENTITY[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};

static BtrcGpuRenderPipelineDescriptor render_descriptor(const BtrcGpuShaderDescriptor* pixel) {
    BtrcGpuRenderPipelineDescriptor descriptor;
    memset(&descriptor, 0, sizeof descriptor);
    descriptor.vertex = &placeQuad__gpu;
    descriptor.pixel = pixel;
    descriptor.colorTargetCount = pixel->colorTargetCount;
    for (uint32_t index = 0; index < BTRC_GPU_MAX_COLOR_TARGETS; index++) { descriptor.blend[index] = BTRC_GPU_BLEND_NONE; }
    descriptor.depthCompare = BTRC_GPU_COMPARE_ALWAYS;
    descriptor.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    descriptor.cullMode = BTRC_GPU_CULL_NONE;
    descriptor.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    descriptor.sampleCount = 1;
    descriptor.stencilReadMask = 0xFF;
    descriptor.stencilWriteMask = 0xFF;
    const BtrcGpuStencilFace keep = {BTRC_GPU_COMPARE_ALWAYS, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP};
    descriptor.stencilFront = keep;
    descriptor.stencilBack = keep;
    return descriptor;
}

static BtrcGpuPipeline* render_pipeline(const BtrcGpuRenderPipelineDescriptor* descriptor) {
    BtrcGpuError error = {0};
    BtrcGpuPipeline* pipeline = vk->render_pipeline_create(device, descriptor, &error);
    succeeded(pipeline != NULL, &error, "render_pipeline_create");
    return pipeline;
}

/* The argument pack of a placeQuad draw: the transform for the vertex
 * stage, and for tintQuad its gain and bias buffer. */
typedef struct Draw {
    uint8_t vertexUniforms[64];
    uint8_t pixelUniforms[16];
    BtrcGpuBoundResource resources[1];
    BtrcGpuArguments arguments;
} Draw;

static void draw_init(Draw* draw, const BtrcGpuShaderDescriptor* pixel, BtrcGpuBuffer* bias, float gain) {
    memset(draw, 0, sizeof *draw);
    memcpy(draw->vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, IDENTITY, sizeof IDENTITY);
    draw->arguments.shaders[0] = &placeQuad__gpu;
    draw->arguments.shaders[1] = pixel;
    draw->arguments.uniforms[0] = draw->vertexUniforms;
    if (pixel->uniformSize > 0) {
        uint32_t count = 1;
        memcpy(draw->pixelUniforms + STRUCT_tintQuad_GpuUniforms_btrc_length_bias, &count, sizeof count);
        memcpy(draw->pixelUniforms + STRUCT_tintQuad_GpuUniforms_gain, &gain, sizeof gain);
        draw->arguments.uniforms[1] = draw->pixelUniforms;
        draw->resources[0] = (BtrcGpuBoundResource){.slot = 1, .stage = BTRC_GPU_STAGE_PIXEL, .buffer = bias};
        draw->arguments.resources = draw->resources;
        draw->arguments.resourceCount = 1;
    }
}

static const uint32_t TARGET = BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE;

/* Two instanced squares through vertex buffers, by the draw form `form`
 * names, into a color and an identifier target with depth and stencil: the
 * top-left quadrant (instance 0, layer 5) and the bottom-right one
 * (instance 1, layer 10 + 1). A second pipeline then fills what the stencil
 * left at zero, and a third draw is discarded entirely by markQuad. The
 * quadrants also prove the clip-space y convention: +y is the top row. */
static void case_render(const char* form) {
    enum { SIDE = 8 };
    BtrcGpuTexture* color = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuTexture* marks = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_R32_UINT, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuTexture* depth = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8, SIDE, SIDE, 1, 1, 1, TARGET);

    BtrcGpuRenderPipelineDescriptor described = render_descriptor(&markQuad__gpu);
    described.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    described.colorFormats[1] = BTRC_GPU_FORMAT_R32_UINT;
    described.depthStencilFormat = BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8;
    described.depthCompare = BTRC_GPU_COMPARE_LESS;
    described.depthWrite = true;
    described.stencilEnabled = true;
    const BtrcGpuStencilFace replace = {BTRC_GPU_COMPARE_ALWAYS, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_REPLACE};
    described.stencilFront = replace;
    described.stencilBack = replace;
    BtrcGpuPipeline* marking = render_pipeline(&described);
    described.depthCompare = BTRC_GPU_COMPARE_ALWAYS;
    described.depthWrite = false;
    const BtrcGpuStencilFace equal = {BTRC_GPU_COMPARE_EQUAL, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP};
    described.stencilFront = equal;
    described.stencilBack = equal;
    BtrcGpuPipeline* filling = render_pipeline(&described);

    const float blue[4] = {0.25f, 0.5f, 0.75f, 1.0f};
    const float red[4] = {1.0f, 0.0f, 0.0f, 1.0f};
    const float clear[4] = {0.0f, 1.0f, 0.0f, 0.0f};
    Corner quadrant[6];
    Corner whole[6];
    Corner hidden[6];
    square(quadrant, -1.0f, 0.0f, 0.0f, 1.0f, blue);
    square(whole, -1.0f, -1.0f, 1.0f, 1.0f, red);
    square(hidden, -1.0f, -1.0f, 1.0f, 1.0f, clear);
    const Placement two[2] = {{{0.0f, 0.0f}, 5, 0}, {{1.0f, -1.0f}, 10, 0}};
    const Placement one[1] = {{{0.0f, 0.0f}, 7, 0}};
    /* The indexed form draws the quadrant from four corners. */
    Corner four[4] = {quadrant[0], quadrant[1], quadrant[2], quadrant[5]};
    const uint16_t indices[6] = {0, 1, 2, 0, 2, 3};
    const uint32_t direct[4] = {6, 2, 0, 0};
    const uint32_t indexedDirect[5] = {6, 2, 0, 0, 0};
    bool indexed = strcmp(form, "indexed") == 0 || strcmp(form, "indirect-indexed") == 0;
    bool indirect = strncmp(form, "indirect", 8) == 0;
    BtrcGpuBuffer* corners = indexed ? vertex_buffer(four, sizeof four, BTRC_GPU_BUFFER_VERTEX) : vertex_buffer(quadrant, sizeof quadrant, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placements = vertex_buffer(two, sizeof two, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* wholeCorners = vertex_buffer(whole, sizeof whole, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* hiddenCorners = vertex_buffer(hidden, sizeof hidden, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* onePlacement = vertex_buffer(one, sizeof one, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* indexBuffer = vertex_buffer(indices, sizeof indices, BTRC_GPU_BUFFER_INDEX);
    BtrcGpuBuffer* arguments = indexed ? vertex_buffer(indexedDirect, sizeof indexedDirect, BTRC_GPU_BUFFER_INDIRECT) : vertex_buffer(direct, sizeof direct, BTRC_GPU_BUFFER_INDIRECT);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 2;
    pass.colors[0] = (BtrcGpuColorAttachment){.texture = color, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {0.0f, 0.0f, 0.0f, 0.0f}};
    pass.colors[1] = (BtrcGpuColorAttachment){.texture = marks, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {0.0f, 0.0f, 0.0f, 0.0f}};
    pass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = depth,
        .depthLoad = BTRC_GPU_LOAD_CLEAR,
        .depthStore = BTRC_GPU_STORE_KEEP,
        .stencilLoad = BTRC_GPU_LOAD_CLEAR,
        .stencilStore = BTRC_GPU_STORE_KEEP,
        .clearDepth = 1.0f,
        .clearStencil = 0,
    };
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    Draw draw;
    draw_init(&draw, &markQuad__gpu, NULL, 1.0f);
    vk->batch_set_stencil_reference(batch, 1);
    vk->batch_set_vertex_buffer(batch, 0, corners, 0);
    vk->batch_set_vertex_buffer(batch, 1, placements, 0);
    if (indexed) { vk->batch_set_index_buffer(batch, indexBuffer, BTRC_GPU_INDEX_UINT16, 0); }
    bool drawn;
    if (indirect) {
        drawn = vk->batch_draw_indirect(batch, marking, &draw.arguments, arguments, 0, 1, indexed ? 20 : 16, indexed, &error);
    } else if (indexed) {
        drawn = vk->batch_draw_indexed(batch, marking, &draw.arguments, 6, 2, 0, 0, 0, &error);
    } else {
        drawn = vk->batch_draw(batch, marking, &draw.arguments, 6, 2, 0, 0, &error);
    }
    succeeded(drawn, &error, form);
    vk->batch_set_stencil_reference(batch, 0);
    vk->batch_set_vertex_buffer(batch, 0, wholeCorners, 0);
    vk->batch_set_vertex_buffer(batch, 1, onePlacement, 0);
    succeeded(vk->batch_draw(batch, filling, &draw.arguments, 6, 1, 0, 0, &error), &error, "the stencil-tested draw");
    vk->batch_set_vertex_buffer(batch, 0, hiddenCorners, 0);
    succeeded(vk->batch_draw(batch, marking, &draw.arguments, 6, 1, 0, 0, &error), &error, "the discarded draw");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* colorBytes = record_texel_readback(batch, color, SIDE, SIDE, 4);
    BtrcGpuBuffer* markBytes = record_texel_readback(batch, marks, SIDE, SIDE, 4);
    BtrcGpuBuffer* depthBytes = record_texel_readback(batch, depth, SIDE, SIDE, 4);
    submit_and_wait(batch);

    const uint8_t* colors = vk->buffer_contents(colorBytes);
    const uint32_t* identifiers = vk->buffer_contents(markBytes);
    const float* depths = vk->buffer_contents(depthBytes);
    for (int row = 0; row < SIDE; row++) {
        for (int column = 0; column < SIDE; column++) {
            int pixel = row * SIDE + column;
            bool topLeft = row < SIDE / 2 && column < SIDE / 2;
            bool bottomRight = row >= SIDE / 2 && column >= SIDE / 2;
            const float* expected = topLeft || bottomRight ? blue : red;
            uint32_t identifier = topLeft ? 5u : bottomRight ? 11u : 7u;
            float expectedDepth = topLeft || bottomRight ? 0.0f : 1.0f;
            for (int channel = 0; channel < 4; channel++) {
                if (!near(unorm(colors[pixel * 4 + channel]), expected[channel], 1.0f / 255.0f)) { fail("%s: pixel (%d, %d) channel %d is %u", form, column, row, channel, colors[pixel * 4 + channel]); }
            }
            if (identifiers[pixel] != identifier) { fail("%s: pixel (%d, %d) identifier is %u, not %u", form, column, row, identifiers[pixel], identifier); }
            if (depths[pixel] != expectedDepth) { fail("%s: pixel (%d, %d) depth is %g", form, column, row, (double)depths[pixel]); }
        }
    }
    BtrcGpuBuffer* owned[] = {corners, placements, wholeCorners, hiddenCorners, onePlacement, indexBuffer, arguments, colorBytes, markBytes, depthBytes};
    for (size_t index = 0; index < sizeof owned / sizeof owned[0]; index++) { vk->buffer_destroy(owned[index]); }
    vk->pipeline_destroy(marking);
    vk->pipeline_destroy(filling);
    vk->texture_destroy(color);
    vk->texture_destroy(marks);
    vk->texture_destroy(depth);
}

/* A 4x multisampled triangle resolved into a single-sample target: covered
 * pixels are the tint, uncovered ones the clear, and the diagonal has
 * coverage between. A pass on the same pipeline that keeps the samples and
 * resolves nothing needs a second pipeline variant. */
static void case_msaa(void) {
    enum { SIDE = 16 };
    BtrcGpuTexture* samples = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 4, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* resolved = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuRenderPipelineDescriptor described = render_descriptor(&tintQuad__gpu);
    described.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    described.sampleCount = 4;
    BtrcGpuPipeline* pipeline = render_pipeline(&described);
    const float white[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    Corner triangle[3];
    memset(triangle, 0, sizeof triangle);
    const float points[3][2] = {{-1.0f, -1.0f}, {1.0f, -1.0f}, {-1.0f, 1.0f}};
    for (int index = 0; index < 3; index++) {
        triangle[index].position[0] = points[index][0];
        triangle[index].position[1] = points[index][1];
        memcpy(triangle[index].color, white, sizeof white);
    }
    const Placement still[1] = {{{0.0f, 0.0f}, 0, 0}};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    BtrcGpuBuffer* corners = vertex_buffer(triangle, sizeof triangle, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placements = vertex_buffer(still, sizeof still, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* bias = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    for (int pass = 0; pass < 3; pass++) {
        BtrcGpuRenderPassDescriptor described;
        memset(&described, 0, sizeof described);
        described.colorCount = 1;
        /* Passes 0 and 2 resolve; pass 1 keeps the samples only. */
        described.colors[0] = (BtrcGpuColorAttachment){
            .texture = samples,
            .resolve = pass == 1 ? NULL : resolved,
            .load = pass == 0 ? BTRC_GPU_LOAD_CLEAR : BTRC_GPU_LOAD_KEEP,
            .store = BTRC_GPU_STORE_KEEP,
        };
        succeeded(vk->batch_render_begin(batch, &described, &error), &error, "batch_render_begin");
        Draw draw;
        draw_init(&draw, &tintQuad__gpu, bias, pass == 0 ? 1.0f : 0.0f);
        vk->batch_set_vertex_buffer(batch, 0, corners, 0);
        vk->batch_set_vertex_buffer(batch, 1, placements, 0);
        /* Only the first pass draws; the others load what it left. */
        if (pass == 0) { succeeded(vk->batch_draw(batch, pipeline, &draw.arguments, 3, 1, 0, 0, &error), &error, "the multisampled draw"); }
        if (pass == 1) {
            /* A draw that leaves everything as it is, to bind the
             * pipeline in a pass that resolves nothing. */
            succeeded(vk->batch_draw(batch, pipeline, &draw.arguments, 0, 1, 0, 0, &error), &error, "the draw in the unresolved pass");
        }
        vk->batch_render_end(batch);
    }
    BtrcGpuBuffer* readback = record_texel_readback(batch, resolved, SIDE, SIDE, 4);
    submit_and_wait(batch);
    const uint8_t* texels = vk->buffer_contents(readback);
    bool partial = false;
    for (int row = 0; row < SIDE; row++) {
        for (int column = 0; column < SIDE; column++) {
            uint8_t red = texels[(row * SIDE + column) * 4];
            /* The hypotenuse runs from the top-left corner to the
             * bottom-right one through the centres of the diagonal's
             * pixels; the triangle lies below it (clip-space y is up). */
            if (row > column && red != 255) { fail("covered pixel (%d, %d) is %u", column, row, red); }
            if (row < column && red != 0) { fail("uncovered pixel (%d, %d) is %u", column, row, red); }
            if (row == column && red > 10 && red < 245) { partial = true; }
        }
    }
    check(partial, "a pixel on the diagonal resolves to partial coverage");
    vk->buffer_destroy(readback);
    vk->buffer_destroy(corners);
    vk->buffer_destroy(placements);
    vk->buffer_destroy(bias);
    vk->pipeline_destroy(pipeline);
    vk->texture_destroy(samples);
    vk->texture_destroy(resolved);
}

/* The attachments of a configured GPU view: a 4x multisampled color target
 * with a 4x depth attachment (`form` "depth") or depth and stencil
 * ("depth-stencil"), resolved into a single-sample target that is read back.
 *
 * Occlusion order. A near blue triangle is drawn first and a far red square
 * second: the square must not cover the triangle. A nearer green square is
 * drawn last over part of the red: it must show, which also proves the draws
 * are at the depths the transform gives them and not all at one depth.
 *
 * Edge coverage. The triangle's hypotenuse runs through the centres of the
 * diagonal's pixels. There some samples hold the triangle and the rest the
 * square behind it, so the resolved pixel is part blue and part red and the
 * two parts add up to one: depth is tested per sample.
 *
 * With stencil, each draw replaces the stencil with its own reference where
 * it passes the depth test, and a last magenta draw that ignores depth and
 * passes only where the stencil holds the green square's reference recolors
 * exactly that square. Depth and stencil are discarded at the end of the
 * pass, as a view's are. */
static void case_depth_msaa(const char* form) {
    enum { SIDE = 16 };
    bool stencil = strcmp(form, "depth-stencil") == 0;
    if (!stencil && strcmp(form, "depth") != 0) { fail("unknown depth_msaa form %s", form); }
    uint32_t depthFormat = stencil ? BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8 : BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    check(info.maxSampleCount >= 4, "the device renders 4 samples per pixel");
    BtrcGpuTexture* samples = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 4, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* depth = make_texture(BTRC_GPU_TEXTURE_2D, depthFormat, SIDE, SIDE, 1, 1, 4, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* resolved = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);

    BtrcGpuRenderPipelineDescriptor described = render_descriptor(&tintQuad__gpu);
    described.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    described.sampleCount = 4;
    described.depthStencilFormat = depthFormat;
    described.depthCompare = BTRC_GPU_COMPARE_LESS;
    described.depthWrite = true;
    if (stencil) {
        const BtrcGpuStencilFace replace = {BTRC_GPU_COMPARE_ALWAYS, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_REPLACE};
        described.stencilEnabled = true;
        described.stencilFront = replace;
        described.stencilBack = replace;
    }
    BtrcGpuPipeline* tested = render_pipeline(&described);
    BtrcGpuPipeline* marked = NULL;
    if (stencil) {
        const BtrcGpuStencilFace equal = {BTRC_GPU_COMPARE_EQUAL, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP};
        described.depthCompare = BTRC_GPU_COMPARE_ALWAYS;
        described.depthWrite = false;
        described.stencilFront = equal;
        described.stencilBack = equal;
        marked = render_pipeline(&described);
    }

    const float blue[4] = {0.0f, 0.0f, 1.0f, 1.0f};
    const float red[4] = {1.0f, 0.0f, 0.0f, 1.0f};
    const float green[4] = {0.0f, 1.0f, 0.0f, 1.0f};
    const float magenta[4] = {1.0f, 0.0f, 1.0f, 1.0f};
    Corner triangle[3];
    memset(triangle, 0, sizeof triangle);
    const float points[3][2] = {{-1.0f, -1.0f}, {1.0f, -1.0f}, {-1.0f, 1.0f}};
    for (int index = 0; index < 3; index++) {
        triangle[index].position[0] = points[index][0];
        triangle[index].position[1] = points[index][1];
        memcpy(triangle[index].color, blue, sizeof blue);
    }
    Corner far[6];
    Corner nearest[6];
    Corner recolor[6];
    square(far, -1.0f, -1.0f, 1.0f, 1.0f, red);
    /* Columns 12 to 15 of rows 0 to 3: above the diagonal, off it. */
    square(nearest, 0.5f, 0.5f, 1.0f, 1.0f, green);
    square(recolor, -1.0f, -1.0f, 1.0f, 1.0f, magenta);
    const Placement still[1] = {{{0.0f, 0.0f}, 0, 0}};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    BtrcGpuBuffer* triangleCorners = vertex_buffer(triangle, sizeof triangle, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* farCorners = vertex_buffer(far, sizeof far, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* nearestCorners = vertex_buffer(nearest, sizeof nearest, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* recolorCorners = vertex_buffer(recolor, sizeof recolor, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placements = vertex_buffer(still, sizeof still, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* bias = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1;
    pass.colors[0] = (BtrcGpuColorAttachment){.texture = samples, .resolve = resolved, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_DISCARD};
    pass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = depth,
        .depthLoad = BTRC_GPU_LOAD_CLEAR,
        .depthStore = BTRC_GPU_STORE_DISCARD,
        .stencilLoad = stencil ? BTRC_GPU_LOAD_CLEAR : BTRC_GPU_LOAD_DISCARD,
        .stencilStore = BTRC_GPU_STORE_DISCARD,
        .clearDepth = 1.0f,
        .clearStencil = 0,
    };
    BtrcGpuBatch* batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    /* The three depth-tested draws, each at its own clip-space depth. The
     * shader places corners at z = 0 and w = 1, so the transform's z
     * translation is the depth. Elements 11 and 14 are that translation in
     * the two storage orders, and the one that is not multiplies the zero z. */
    const struct {
        BtrcGpuBuffer* corners;
        uint32_t count;
        float depth;
        uint32_t reference;
        const char* what;
    } draws[3] = {
        {triangleCorners, 3, 0.25f, 1, "the near triangle"},
        {farCorners, 6, 0.75f, 2, "the far square"},
        {nearestCorners, 6, 0.125f, 3, "the nearest square"},
    };
    Draw draw[4];
    for (int index = 0; index < 3; index++) {
        draw_init(&draw[index], &tintQuad__gpu, bias, 1.0f);
        float transform[16];
        memcpy(transform, IDENTITY, sizeof transform);
        transform[11] = draws[index].depth;
        transform[14] = draws[index].depth;
        memcpy(draw[index].vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, transform, sizeof transform);
        if (stencil) { vk->batch_set_stencil_reference(batch, draws[index].reference); }
        vk->batch_set_vertex_buffer(batch, 0, draws[index].corners, 0);
        vk->batch_set_vertex_buffer(batch, 1, placements, 0);
        succeeded(vk->batch_draw(batch, tested, &draw[index].arguments, draws[index].count, 1, 0, 0, &error), &error, draws[index].what);
    }
    if (stencil) {
        draw_init(&draw[3], &tintQuad__gpu, bias, 1.0f);
        vk->batch_set_stencil_reference(batch, 3);
        vk->batch_set_vertex_buffer(batch, 0, recolorCorners, 0);
        vk->batch_set_vertex_buffer(batch, 1, placements, 0);
        succeeded(vk->batch_draw(batch, marked, &draw[3].arguments, 6, 1, 0, 0, &error), &error, "the stencil-tested draw");
    }
    vk->batch_render_end(batch);
    BtrcGpuBuffer* readback = record_texel_readback(batch, resolved, SIDE, SIDE, 4);
    submit_and_wait(batch);

    const uint8_t* texels = vk->buffer_contents(readback);
    const float* square3 = stencil ? magenta : green;
    for (int row = 0; row < SIDE; row++) {
        for (int column = 0; column < SIDE; column++) {
            const uint8_t* texel = texels + (row * SIDE + column) * 4;
            if (texel[3] != 255) { fail("%s: pixel (%d, %d) alpha is %u", form, column, row, texel[3]); }
            if (row == column) {
                /* Blue samples in front, red ones behind, nothing else. */
                if (texel[0] < 32 || texel[0] > 223 || texel[2] < 32 || texel[2] > 223 || texel[1] != 0) { fail("%s: edge pixel (%d, %d) is %u %u %u", form, column, row, texel[0], texel[1], texel[2]); }
                if (abs((int)texel[0] + (int)texel[2] - 255) > 2) { fail("%s: edge pixel (%d, %d) red %u and blue %u do not add up to full coverage", form, column, row, texel[0], texel[2]); }
                continue;
            }
            bool corner = row < SIDE / 4 && column >= SIDE - SIDE / 4;
            const float* expected = row > column ? blue : corner ? square3 : red;
            for (int channel = 0; channel < 3; channel++) {
                if (texel[channel] != (uint8_t)(expected[channel] * 255.0f)) { fail("%s: pixel (%d, %d) channel %d is %u, not %u", form, column, row, channel, texel[channel], (unsigned)(expected[channel] * 255.0f)); }
            }
        }
    }
    printf("INFO edge=%u,%u,%u\n", texels[(8 * SIDE + 8) * 4], texels[(8 * SIDE + 8) * 4 + 1], texels[(8 * SIDE + 8) * 4 + 2]);
    BtrcGpuBuffer* owned[] = {readback, triangleCorners, farCorners, nearestCorners, recolorCorners, placements, bias};
    for (size_t index = 0; index < sizeof owned / sizeof owned[0]; index++) { vk->buffer_destroy(owned[index]); }
    vk->pipeline_destroy(tested);
    if (marked != NULL) { vk->pipeline_destroy(marked); }
    vk->texture_destroy(samples);
    vk->texture_destroy(depth);
    vk->texture_destroy(resolved);
}

/* Objects destroyed while submitted work uses them live until it is done. */
static void case_lifetime(void) {
    enum { COUNT = 1 << 16 };
    BtrcGpuBuffer* input = make_buffer(COUNT * sizeof(float), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* output = make_buffer(COUNT * sizeof(float), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* readback = make_buffer(COUNT * sizeof(float), BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    float* values = vk->buffer_contents(input);
    for (int index = 0; index < COUNT; index++) { values[index] = (float)index; }
    vk->buffer_did_modify(input, 0, COUNT * sizeof(float));
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 1.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 0.5f);
    bind_buffer(&call, 1, input, 0, 0);
    bind_buffer(&call, 2, output, 0, 0);
    dispatch(batch, pipeline, &call, COUNT, 1, 1);
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_buffer(batch, output, 0, readback, 0, COUNT * sizeof(float), &error), &error, "batch_copy_buffer");
    BtrcGpuFence* fence = vk->batch_submit(batch, &error);
    succeeded(fence != NULL, &error, "batch_submit");
    vk->buffer_destroy(input);
    vk->buffer_destroy(output);
    vk->pipeline_destroy(pipeline);
    check(vk->fence_wait(fence, WAIT_NANOSECONDS, &error) == BTRC_GPU_FENCE_SIGNALED, "the fence of work whose objects were destroyed");
    const float* results = vk->buffer_contents(readback);
    for (int index = 0; index < COUNT; index++) {
        if (results[index] != (float)index + 0.5f) { fail("element %d is %g", index, (double)results[index]); }
    }
    vk->fence_destroy(fence);
    /* A discarded batch releases what it referenced. */
    BtrcGpuBuffer* dropped = make_buffer(256, ALL_BUFFER, BTRC_GPU_STORAGE_DEVICE);
    batch = begin();
    succeeded(vk->batch_copy_buffer(batch, dropped, 0, readback, 0, 256, &error), &error, "batch_copy_buffer");
    vk->buffer_destroy(dropped);
    vk->batch_discard(batch);
    vk->buffer_destroy(readback);
}

/* Aliased indirect-dispatch and multi-consumer barrier regression cases:
 * 1) One SHARED buffer holds both host-written indirect dispatch args and a
 *    ReadWriteBuffer payload in one dispatchIndirect call (and across rounds
 *    changing the host-written group count).
 * 2) One SHARED buffer holds both host-written indirect dispatch args and a
 *    ReadBuffer (read-only) binding in one dispatchIndirect call.
 * 3) One batch writes indirect args on GPU, reads the buffer in COMPUTE_SHADER
 *    as a ReadBuffer, and then consumes the same buffer in DRAW_INDIRECT.
 * 4) One SHARED buffer holds both a pixel shader's ReadBuffer bias and the
 *    drawIndirect arguments in a render pass. */
static void case_indirect_barriers(void) {
    enum { WORDS = 20, GROUP = 4 };
    const uint32_t usage = ALL_BUFFER | BTRC_GPU_BUFFER_INDIRECT;
    BtrcGpuPipeline* stamp = compute_pipeline(&indirectStamp__gpu);
    BtrcGpuPipeline* readOnly = compute_pipeline(&indirectRead__gpu);
    BtrcGpuPipeline* seed = compute_pipeline(&indirectSeed__gpu);

    /* Case 1: host-written SHARED buffer aliased as ReadWriteBuffer + indirect. */
    BtrcGpuBuffer* aliased = make_buffer(WORDS * sizeof(uint32_t), usage, BTRC_GPU_STORAGE_SHARED);
    uint32_t* host = vk->buffer_contents(aliased);
    const uint32_t rounds[3][2] = {{3u, 100u}, {4u, 200u}, {2u, 300u}};
    for (int round = 0; round < 3; round++) {
        uint32_t groups = rounds[round][0];
        uint32_t tag = rounds[round][1];
        memset(host, 0, WORDS * sizeof(uint32_t));
        host[0] = groups;
        host[1] = 1u;
        host[2] = 1u;
        host[3] = tag;
        vk->buffer_did_modify(aliased, 0, WORDS * sizeof(uint32_t));
        BtrcGpuBatch* batch = begin();
        Call call;
        call_init(&call, &indirectStamp__gpu);
        bind_buffer(&call, 1, aliased, 0, 0);
        dispatch_indirect(batch, stamp, &call, aliased, 0);
        submit_and_wait(batch);
        uint32_t active = groups * GROUP;
        for (uint32_t i = 0; i < WORDS - 4; i++) {
            uint32_t expected = i < active ? tag + i : 0u;
            if (host[4 + i] != expected) { fail("aliased RW round %d element %u is %u, not %u", round, i, host[4 + i], expected); }
        }
    }

    /* Case 2: host-written SHARED buffer aliased as ReadBuffer + indirect. */
    BtrcGpuBuffer* roArgs = make_buffer(4 * sizeof(uint32_t), usage, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* roOut = make_buffer(16 * sizeof(uint32_t), ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    uint32_t* roHost = vk->buffer_contents(roArgs);
    uint32_t* outHost = vk->buffer_contents(roOut);
    const uint32_t roRounds[2][2] = {{2u, 400u}, {4u, 500u}};
    for (int round = 0; round < 2; round++) {
        uint32_t groups = roRounds[round][0];
        uint32_t tag = roRounds[round][1];
        roHost[0] = groups;
        roHost[1] = 1u;
        roHost[2] = 1u;
        roHost[3] = tag;
        vk->buffer_did_modify(roArgs, 0, 4 * sizeof(uint32_t));
        memset(outHost, 0, 16 * sizeof(uint32_t));
        vk->buffer_did_modify(roOut, 0, 16 * sizeof(uint32_t));
        BtrcGpuBatch* batch = begin();
        Call call;
        call_init(&call, &indirectRead__gpu);
        bind_buffer(&call, 1, roArgs, 0, 0);
        bind_buffer(&call, 2, roOut, 0, 0);
        dispatch_indirect(batch, readOnly, &call, roArgs, 0);
        submit_and_wait(batch);
        uint32_t active = groups * GROUP;
        for (uint32_t i = 0; i < 16; i++) {
            uint32_t expected = i < active ? tag + i * 2u : 0u;
            if (outHost[i] != expected) { fail("aliased RO round %d element %u is %u, not %u", round, i, outHost[i], expected); }
        }
    }

    /* Case 3: GPU write -> COMPUTE_SHADER ReadBuffer -> DRAW_INDIRECT in one batch. */
    memset(host, 0, WORDS * sizeof(uint32_t));
    vk->buffer_did_modify(aliased, 0, WORDS * sizeof(uint32_t));
    memset(outHost, 0, 16 * sizeof(uint32_t));
    vk->buffer_did_modify(roOut, 0, 16 * sizeof(uint32_t));
    BtrcGpuBatch* batch = begin();
    Call seedCall;
    call_init(&seedCall, &indirectSeed__gpu);
    set_uint(&seedCall, STRUCT_indirectSeed_GpuUniforms_groups, 4u);
    set_uint(&seedCall, STRUCT_indirectSeed_GpuUniforms_tag, 600u);
    bind_buffer(&seedCall, 1, aliased, 0, 0);
    dispatch(batch, seed, &seedCall, 1, 1, 1);

    Call midRead;
    call_init(&midRead, &indirectRead__gpu);
    bind_buffer(&midRead, 1, aliased, 0, 0);
    bind_buffer(&midRead, 2, roOut, 0, 0);
    dispatch(batch, readOnly, &midRead, 1, 1, 1);

    Call finalStamp;
    call_init(&finalStamp, &indirectStamp__gpu);
    bind_buffer(&finalStamp, 1, aliased, 0, 0);
    dispatch_indirect(batch, stamp, &finalStamp, aliased, 0);
    submit_and_wait(batch);
    for (uint32_t i = 0; i < 4; i++) {
        uint32_t expected = 600u + i * 2u;
        if (outHost[i] != expected) { fail("cross-stage midRead element %u is %u, not %u", i, outHost[i], expected); }
    }
    for (uint32_t i = 0; i < 16; i++) {
        uint32_t expected = 600u + i;
        if (host[4 + i] != expected) { fail("cross-stage indirect element %u is %u, not %u", i, host[4 + i], expected); }
    }

    /* Case 4: Render pass where one SHARED buffer holds both fragment shader
     * ReadBuffer data (bytes 0..15) and drawIndirect arguments (bytes 16..31). */
    enum { SIDE = 4 };
    BtrcGpuTexture* target = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuRenderPipelineDescriptor rpDesc = render_descriptor(&tintQuad__gpu);
    rpDesc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    BtrcGpuPipeline* rp = render_pipeline(&rpDesc);
    const float zeroColor[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    Corner quad[6];
    square(quad, -1.0f, -1.0f, 1.0f, 1.0f, zeroColor);
    const Placement still[1] = {{{0.0f, 0.0f}, 0, 0}};
    BtrcGpuBuffer* verts = vertex_buffer(quad, sizeof quad, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* place = vertex_buffer(still, sizeof still, BTRC_GPU_BUFFER_VERTEX);
    struct {
        float bias[4];
        uint32_t drawArgs[4];
    } renderAlias = {{0.25f, 0.5f, 0.75f, 1.0f}, {6u, 1u, 0u, 0u}};
    BtrcGpuBuffer* combined = make_buffer(sizeof renderAlias, ALL_BUFFER | BTRC_GPU_BUFFER_INDIRECT, BTRC_GPU_STORAGE_SHARED);
    memcpy(vk->buffer_contents(combined), &renderAlias, sizeof renderAlias);
    vk->buffer_did_modify(combined, 0, sizeof renderAlias);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1;
    pass.colors[0] = (BtrcGpuColorAttachment){.texture = target, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {0.0f, 0.0f, 0.0f, 0.0f}};
    batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    Draw draw;
    draw_init(&draw, &tintQuad__gpu, combined, 0.0f);
    vk->batch_set_vertex_buffer(batch, 0, verts, 0);
    vk->batch_set_vertex_buffer(batch, 1, place, 0);
    succeeded(vk->batch_draw_indirect(batch, rp, &draw.arguments, combined, 16, 1, 16, false, &error), &error, "aliased drawIndirect");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* pixels = record_texel_readback(batch, target, SIDE, SIDE, 4);
    submit_and_wait(batch);
    const uint8_t* rgba = vk->buffer_contents(pixels);
    for (int p = 0; p < SIDE * SIDE; p++) {
        for (int c = 0; c < 4; c++) {
            if (!near(unorm(rgba[p * 4 + c]), renderAlias.bias[c], 1.0f / 255.0f)) {
                fail("aliased render pixel %d channel %d is %u", p, c, rgba[p * 4 + c]);
            }
        }
    }

    vk->buffer_destroy(pixels);
    vk->buffer_destroy(combined);
    vk->buffer_destroy(place);
    vk->buffer_destroy(verts);
    vk->pipeline_destroy(rp);
    vk->texture_destroy(target);
    vk->buffer_destroy(roOut);
    vk->buffer_destroy(roArgs);
    vk->buffer_destroy(aliased);
    vk->pipeline_destroy(seed);
    vk->pipeline_destroy(readOnly);
    vk->pipeline_destroy(stamp);
}

/* Failures the backend reports itself. */
static void case_errors(void) {
    BtrcGpuError error = {0};
    static const char wgsl[] = "@compute @workgroup_size(1) fn main() {}";
    static const BtrcGpuShaderPayload text[] = {{BTRC_GPU_PAYLOAD_WGSL, 0u, wgsl, sizeof wgsl, "main"}};
    BtrcGpuShaderDescriptor shader = scaleValues__gpu;
    shader.payloads = text;
    shader.payloadCount = 1;
    check(vk->compute_pipeline_create(device, &shader, &error) == NULL, "a shader without SPIR-V makes no pipeline");
    check(error.status == BTRC_GPU_SHADER_REJECTED && strstr(error.message, "scaleValues") != NULL, "SHADER_REJECTED names the shader");

    BtrcGpuDeviceDescriptor descriptor = {.backend = BTRC_GPU_BACKEND_VULKAN, .deviceIndex = 99};
    check(vk->device_open(&descriptor, &error) == NULL && error.status == BTRC_GPU_UNAVAILABLE, "an absent adapter ordinal is UNAVAILABLE");
    descriptor.deviceIndex = -1;
    descriptor.requiredFeatures = BTRC_GPU_FEATURE_BLAS;
    check(vk->device_open(&descriptor, &error) == NULL && error.status == BTRC_GPU_UNSUPPORTED, "a missing required feature is UNSUPPORTED");

    BtrcGpuSurfaceSource source = {.kind = BTRC_GPU_SURFACE_METAL_LAYER};
    check(vk->surface_create(device, &source, &error) == NULL && error.status == BTRC_GPU_UNSUPPORTED, "a CAMetalLayer is not a Vulkan surface");

    char unaligned[64];
    BtrcGpuBufferDescriptor wrap = {.size = 48, .usage = BTRC_GPU_BUFFER_STORAGE, .storage = BTRC_GPU_STORAGE_SHARED};
    check(vk->buffer_wrap_host(device, &wrap, unaligned + 1, NULL, NULL, &error) == NULL && error.status == BTRC_GPU_UNSUPPORTED, "unaligned host memory is UNSUPPORTED");
}

/* A deliberate misuse the front would have rejected: a zero-size buffer.
 * With the validation layer on, it must be reported, which shows that the
 * other cases' silence means something. */
static void case_validation_control(void) {
    BtrcGpuBufferDescriptor descriptor = {.size = 0, .usage = BTRC_GPU_BUFFER_STORAGE, .storage = BTRC_GPU_STORAGE_DEVICE};
    BtrcGpuError error = {0};
    BtrcGpuBuffer* buffer = vk->buffer_create(device, &descriptor, &error);
    if (buffer != NULL) { vk->buffer_destroy(buffer); }
}

/* General per-target blend factors/ops, partial color write mask, dynamic
 * blend constants, and depth-only (colorTargetCount == 0, pixel == NULL)
 * render pass + pipeline. */
static void case_general_blend_and_depth_only(void) {
    enum { SIDE = 8 };
    BtrcGpuTexture* color = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuTexture* depth = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT, SIDE, SIDE, 1, 1, 1, TARGET);

    BtrcGpuBlendState blendStates[1] = {{
        .blendEnable = true,
        .srcColor = BTRC_GPU_BLEND_FACTOR_CONSTANT_COLOR,
        .dstColor = BTRC_GPU_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR,
        .colorOp = BTRC_GPU_BLEND_OP_ADD,
        .srcAlpha = BTRC_GPU_BLEND_FACTOR_ONE,
        .dstAlpha = BTRC_GPU_BLEND_FACTOR_ZERO,
        .alphaOp = BTRC_GPU_BLEND_OP_ADD,
        .colorWriteMask = BTRC_GPU_COLOR_WRITE_R | BTRC_GPU_COLOR_WRITE_G | BTRC_GPU_COLOR_WRITE_A,
    }};
    BtrcGpuRenderPipelineDescriptor blendDesc = render_descriptor(&tintQuad__gpu);
    blendDesc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    blendDesc.blendStates = blendStates;
    BtrcGpuPipeline* blendPipe = render_pipeline(&blendDesc);

    const float red[4] = {1.0f, 0.0f, 0.0f, 1.0f};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    Corner whole[6];
    Corner quadrant[6];
    square(whole, -1.0f, -1.0f, 1.0f, 1.0f, red);
    square(quadrant, -1.0f, 0.0f, 0.0f, 1.0f, red);
    const Placement one[1] = {{{0.0f, 0.0f}, 0, 0}};
    BtrcGpuBuffer* wholeBuf = vertex_buffer(whole, sizeof whole, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* quadBuf = vertex_buffer(quadrant, sizeof quadrant, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placeBuf = vertex_buffer(one, sizeof one, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* biasBuf = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1;
    pass.colors[0] = (BtrcGpuColorAttachment){
        .texture = color,
        .load = BTRC_GPU_LOAD_CLEAR,
        .store = BTRC_GPU_STORE_KEEP,
        .clear = {0.2f, 0.4f, 0.6f, 1.0f},
    };
    BtrcGpuError error = {0};
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    Draw draw;
    draw_init(&draw, &tintQuad__gpu, biasBuf, 1.0f);
    vk->batch_set_vertex_buffer(batch, 0, wholeBuf, 0);
    vk->batch_set_vertex_buffer(batch, 1, placeBuf, 0);
    vk->batch_set_blend_constants(batch, 0.5f, 0.25f, 1.0f, 1.0f);
    succeeded(vk->batch_draw(batch, blendPipe, &draw.arguments, 6, 1, 0, 0, &error), &error, "general blend draw");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* colorReadback = record_texel_readback(batch, color, SIDE, SIDE, 4);
    submit_and_wait(batch);

    const uint8_t* p = vk->buffer_contents(colorReadback);
    /* R = 1.0*0.5 + 0.2*0.5 = 0.6 (~153); G = 0.0*0.25 + 0.4*0.75 = 0.3 (~77); B = masked 0.6 (~153); A = 1.0 (255). */
    if (abs((int)p[0] - 153) > 2 || abs((int)p[1] - 77) > 2 || abs((int)p[2] - 153) > 2 || p[3] != 255u) {
        fail("general blend + writeMask pixel is %u %u %u %u (expected ~153 ~77 ~153 255)", p[0], p[1], p[2], p[3]);
    }

    /* Depth-only render pipeline (colorTargetCount == 0, pixel == NULL) into depth-only render pass. */
    BtrcGpuRenderPipelineDescriptor depthDesc = render_descriptor(&tintQuad__gpu);
    depthDesc.pixel = NULL;
    depthDesc.colorTargetCount = 0;
    depthDesc.depthStencilFormat = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    depthDesc.depthCompare = BTRC_GPU_COMPARE_LESS;
    depthDesc.depthWrite = true;
    BtrcGpuPipeline* depthPipe = render_pipeline(&depthDesc);

    BtrcGpuRenderPassDescriptor depthPass;
    memset(&depthPass, 0, sizeof depthPass);
    depthPass.colorCount = 0;
    depthPass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = depth,
        .depthLoad = BTRC_GPU_LOAD_CLEAR,
        .depthStore = BTRC_GPU_STORE_KEEP,
        .stencilLoad = BTRC_GPU_LOAD_DISCARD,
        .stencilStore = BTRC_GPU_STORE_DISCARD,
        .clearDepth = 1.0f,
    };
    Draw depthDraw;
    memset(&depthDraw, 0, sizeof depthDraw);
    memcpy(depthDraw.vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, IDENTITY, sizeof IDENTITY);
    depthDraw.arguments.shaders[0] = &placeQuad__gpu;
    depthDraw.arguments.shaders[1] = NULL;
    depthDraw.arguments.uniforms[0] = depthDraw.vertexUniforms;

    batch = begin();
    succeeded(vk->batch_render_begin(batch, &depthPass, &error), &error, "depth-only render_begin");
    vk->batch_set_vertex_buffer(batch, 0, quadBuf, 0);
    vk->batch_set_vertex_buffer(batch, 1, placeBuf, 0);
    succeeded(vk->batch_draw(batch, depthPipe, &depthDraw.arguments, 6, 1, 0, 0, &error), &error, "depth-only draw");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* depthReadback = record_texel_readback(batch, depth, SIDE, SIDE, 4);
    submit_and_wait(batch);

    const float* depths = vk->buffer_contents(depthReadback);
    float topLeft = depths[1 * SIDE + 1];
    float bottomRight = depths[(SIDE - 2) * SIDE + (SIDE - 2)];
    if (!near(topLeft, 0.0f, 0.002f) || !near(bottomRight, 1.0f, 0.002f)) {
        fail("depth-only pass topLeft=%g bottomRight=%g (expected 0.0 and 1.0)", (double)topLeft, (double)bottomRight);
    }

    vk->buffer_destroy(depthReadback);
    vk->buffer_destroy(colorReadback);
    vk->buffer_destroy(wholeBuf);
    vk->buffer_destroy(quadBuf);
    vk->buffer_destroy(placeBuf);
    vk->buffer_destroy(biasBuf);
    vk->pipeline_destroy(depthPipe);
    vk->pipeline_destroy(blendPipe);
    vk->texture_destroy(depth);
    vk->texture_destroy(color);
}

/* Linux DMA-BUF shared texture export, acquire/release ownership transitions,
 * zero-copy round-trip DMA-BUF import pixel verification, and fd cleanup. */
static void case_shared_dmabuf(void) {
#if defined(__linux__) && !defined(__ANDROID__)
    enum { W = 48, H = 24 };
    BtrcGpuTextureDescriptor desc = {
        .dimension = BTRC_GPU_TEXTURE_2D,
        .format = BTRC_GPU_FORMAT_BGRA8_UNORM,
        .width = W,
        .height = H,
        .depthOrLayers = 1u,
        .mipLevels = 1u,
        .sampleCount = 1u,
        .usage = BTRC_GPU_TEXTURE_COPY_DESTINATION | BTRC_GPU_TEXTURE_RENDER_TARGET,
        .label = "shared-dmabuf",
    };
    BtrcGpuSharedTexture shared;
    memset(&shared, 0, sizeof shared);
    BtrcGpuError error = {0};
    if ((info.features & BTRC_GPU_FEATURE_SHARED_TEXTURE) == 0u || vk->texture_create_shared == NULL || vk->batch_texture_share == NULL) {
        if (vk->texture_create_shared != NULL) {
            BtrcGpuTexture* refused = vk->texture_create_shared(device, &desc, &shared, &error);
            check(refused == NULL && error.status == BTRC_GPU_UNSUPPORTED, "device without SHARED_TEXTURE must refuse texture_create_shared with UNSUPPORTED");
        }
        printf("INFO shared_dmabuf=unsupported\n");
        return;
    }
    BtrcGpuTexture* sharedTex = vk->texture_create_shared(device, &desc, &shared, &error);
    succeeded(sharedTex != NULL, &error, "texture_create_shared");
    check(shared.ioSurface == NULL, "ioSurface must be NULL on Linux Vulkan");
    check(shared.dmabufFd >= 0, "dmabufFd must be >= 0");
    check(shared.fourcc == 0x34325241u, "expected DRM_FORMAT_ARGB8888 fourcc");
    check(shared.stride >= W * 4u, "stride must be >= width * 4");
    int exportedFd = shared.dmabufFd;

    BtrcGpuTexture* src = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_BGRA8_UNORM, W, H, 1u, 1u, 1u, TARGET);
    BtrcGpuTextureRegion srcRegion = {.texture = src, .width = W, .height = H, .depth = 1u};
    BtrcGpuTextureRegion dstRegion = {.texture = sharedTex, .width = W, .height = H, .depth = 1u};

    /* Frame 1: clear orange (1, 0.5, 0, 1), copy to shared, release to external. */
    BtrcGpuRenderPassDescriptor pass1;
    memset(&pass1, 0, sizeof pass1);
    pass1.colorCount = 1u;
    pass1.colors[0] = (BtrcGpuColorAttachment){
        .texture = src, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {1.0f, 0.5f, 0.0f, 1.0f},
    };
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_render_begin(batch, &pass1, &error), &error, "frame1 render_begin");
    vk->batch_render_end(batch);
    succeeded(vk->batch_copy_texture(batch, &srcRegion, &dstRegion, &error), &error, "frame1 copy to shared");
    succeeded(vk->batch_texture_share(batch, sharedTex, true, &error), &error, "frame1 release shared");
    submit_and_wait(batch);

    /* Round-trip verify via DMA-BUF import when supported by the device. */
    BtrcGpuDmaBufDescriptor importDesc;
    memset(&importDesc, 0, sizeof importDesc);
    importDesc.width = W;
    importDesc.height = H;
    importDesc.fourcc = shared.fourcc;
    importDesc.planeCount = 1u;
    importDesc.modifier = shared.modifier;
    importDesc.usage = BTRC_GPU_TEXTURE_COPY_SOURCE;
    importDesc.planes[0].fd = shared.dmabufFd;
    importDesc.planes[0].offset = shared.offset;
    importDesc.planes[0].stride = shared.stride;
    importDesc.label = "reimport-frame1";
    BtrcGpuTextureDescriptor importTexDesc = {
        .dimension = BTRC_GPU_TEXTURE_2D, .format = BTRC_GPU_FORMAT_BGRA8_UNORM,
        .width = W, .height = H, .depthOrLayers = 1u, .mipLevels = 1u, .sampleCount = 1u,
        .usage = BTRC_GPU_TEXTURE_COPY_SOURCE,
    };
    if (vk->texture_import_dmabuf != NULL) {
        BtrcGpuTexture* imported1 = vk->texture_import_dmabuf(device, &importTexDesc, &importDesc, &error);
        succeeded(imported1 != NULL, &error, "reimport frame1 dmabuf");
        batch = begin();
        BtrcGpuBuffer* rb1 = record_texel_readback(batch, imported1, W, H, 4u);
        submit_and_wait(batch);
        const uint8_t* p1 = (const uint8_t*)vk->buffer_contents(rb1) + (5u * W + 10u) * 4u;
        if (p1[0] != 0u || abs((int)p1[1] - 128) > 1 || p1[2] != 255u || p1[3] != 255u) {
            fail("frame1 dmabuf BGRA pixel is %u %u %u %u (expected 0 128 255 255)", p1[0], p1[1], p1[2], p1[3]);
        }
        vk->buffer_destroy(rb1);
        vk->texture_destroy(imported1);
    }

    /* Frame 2: acquire back, clear teal (0, 1, 0.25, 1), copy to shared, release again. */
    BtrcGpuRenderPassDescriptor pass2 = pass1;
    pass2.colors[0].clear[0] = 0.0f;
    pass2.colors[0].clear[1] = 1.0f;
    pass2.colors[0].clear[2] = 0.25f;
    pass2.colors[0].clear[3] = 1.0f;
    batch = begin();
    succeeded(vk->batch_texture_share(batch, sharedTex, false, &error), &error, "frame2 acquire shared");
    succeeded(vk->batch_render_begin(batch, &pass2, &error), &error, "frame2 render_begin");
    vk->batch_render_end(batch);
    succeeded(vk->batch_copy_texture(batch, &srcRegion, &dstRegion, &error), &error, "frame2 copy to shared");
    succeeded(vk->batch_texture_share(batch, sharedTex, true, &error), &error, "frame2 release shared");
    submit_and_wait(batch);

    if (vk->texture_import_dmabuf != NULL) {
        BtrcGpuTexture* imported2 = vk->texture_import_dmabuf(device, &importTexDesc, &importDesc, &error);
        succeeded(imported2 != NULL, &error, "reimport frame2 dmabuf");
        batch = begin();
        BtrcGpuBuffer* rb2 = record_texel_readback(batch, imported2, W, H, 4u);
        submit_and_wait(batch);
        const uint8_t* p2 = (const uint8_t*)vk->buffer_contents(rb2) + (5u * W + 10u) * 4u;
        if (abs((int)p2[0] - 64) > 1 || p2[1] != 255u || p2[2] != 0u || p2[3] != 255u) {
            fail("frame2 dmabuf BGRA pixel is %u %u %u %u (expected 64 255 0 255)", p2[0], p2[1], p2[2], p2[3]);
        }
        vk->buffer_destroy(rb2);
        vk->texture_destroy(imported2);
    }

    vk->texture_destroy(src);
    vk->texture_destroy(sharedTex);
    /* Verify texture_destroy closed the owned DMA-BUF fd once no batches remained in flight. */
    errno = 0;
    check(fcntl(exportedFd, F_GETFD) == -1 && errno == EBADF, "texture_destroy must close exported DMA-BUF fd");
    printf("INFO shared_dmabuf=ok stride=%u modifier=0x%llx\n", (unsigned)shared.stride, (unsigned long long)shared.modifier);
#else
    printf("INFO shared_dmabuf=nonlinux\n");
#endif
}

/* Multi-mip storage images: Vulkan requires levelCount == 1 on STORAGE_IMAGE
 * views even when the texture has a full mip chain. Write mip 0 through
 * storage, generate mipmaps, then sample the whole chain into a second
 * multi-mip storage texture and verify both mip 0 and the 1x1 tail. */
static void case_storage_mips(void) {
    enum { SIDE = 8, LEVELS = 4, BYTES = SIDE * SIDE * 4 };
    uint8_t pattern[BYTES];
    for (uint32_t y = 0; y < SIDE; y++) {
        for (uint32_t x = 0; x < SIDE; x++) {
            uint8_t* p = &pattern[(y * SIDE + x) * 4u];
            if (x < SIDE / 2u) {
                p[0] = 200u; p[1] = 100u; p[2] = 50u; p[3] = 255u;
            } else {
                p[0] = 40u; p[1] = 220u; p[2] = 10u; p[3] = 255u;
            }
        }
    }
    uint32_t usage = BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_STORAGE | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION;
    BtrcGpuTexture* source = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1u, 1u, 1u, usage);
    BtrcGpuTexture* target = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1u, LEVELS, 1u, usage);
    BtrcGpuTexture* second = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1u, LEVELS, 1u, usage);
    BtrcGpuTexture* arrayTex = make_texture(BTRC_GPU_TEXTURE_2D_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 2u, 3u, 1u, BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_STORAGE);
    BtrcGpuTexture* volumeTex = make_texture(BTRC_GPU_TEXTURE_3D, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 4u, 3u, 1u, BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_STORAGE);
    BtrcGpuPipeline* pipeline = compute_pipeline(&invert__gpu);
    upload_texels(source, pattern, SIDE, SIDE, 4u);

    BtrcGpuBatch* batch = begin();
    Call firstCall;
    call_init(&firstCall, &invert__gpu);
    set_float(&firstCall, STRUCT_invert_GpuUniforms_strength, 1.0f);
    bind_texture(&firstCall, 1, source, NULL);
    bind_texture(&firstCall, 2, target, NULL);
    dispatch(batch, pipeline, &firstCall, SIDE, SIDE, 1u);

    BtrcGpuError error = {0};
    succeeded(vk->batch_generate_mipmaps(batch, target, &error), &error, "batch_generate_mipmaps on storage texture");

    Call secondCall;
    call_init(&secondCall, &invert__gpu);
    set_float(&secondCall, STRUCT_invert_GpuUniforms_strength, 1.0f);
    bind_texture(&secondCall, 1, target, NULL);
    bind_texture(&secondCall, 2, second, NULL);
    dispatch(batch, pipeline, &secondCall, SIDE, SIDE, 1u);

    BtrcGpuBuffer* targetMip0 = record_texel_readback(batch, target, SIDE, SIDE, 4u);
    BtrcGpuBuffer* targetTail = make_buffer(4u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuTexelLayout tailLayout = {0u, 4u, 1u};
    BtrcGpuTextureRegion tailRegion = {.texture = target, .mipLevel = LEVELS - 1u, .width = 1u, .height = 1u, .depth = 1u};
    succeeded(vk->batch_copy_texture_to_buffer(batch, &tailRegion, targetTail, &tailLayout, &error), &error, "readback tail mip");
    BtrcGpuBuffer* secondMip0 = record_texel_readback(batch, second, SIDE, SIDE, 4u);
    submit_and_wait(batch);

    check_inverted(vk->buffer_contents(targetMip0), pattern, BYTES, false, "multi-mip storage write");
    check_inverted(vk->buffer_contents(secondMip0), pattern, BYTES, true, "multi-mip sampled -> storage round-trip");
    const uint8_t* tail = vk->buffer_contents(targetTail);
    /* Inverted left is (55, 155, 205, 0), inverted right is (215, 35, 245, 0); average is (135, 95, 225, 0). */
    if (!(abs((int)tail[0] - 135) <= 2 && abs((int)tail[1] - 95) <= 2 && abs((int)tail[2] - 225) <= 2 && tail[3] == 0u)) {
        fail("1x1 mip tail expected ~(135,95,225,0), got (%u,%u,%u,%u)", tail[0], tail[1], tail[2], tail[3]);
    }

    vk->buffer_destroy(targetMip0);
    vk->buffer_destroy(targetTail);
    vk->buffer_destroy(secondMip0);
    vk->texture_destroy(arrayTex);
    vk->texture_destroy(volumeTex);
    vk->texture_destroy(source);
    vk->texture_destroy(target);
    vk->texture_destroy(second);
    vk->pipeline_destroy(pipeline);
}

/* Oversized viewports (beyond pass bounds, negative origin, equal/reversed
 * depth range, zero width, negative height) and oversized/out-of-bounds
 * scissors clamped to render target bounds. */
static void case_viewport_and_scissor(void) {
    enum { SIDE = 16 };
    BtrcGpuTexture* color = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuRenderPipelineDescriptor desc = render_descriptor(&tintQuad__gpu);
    desc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    BtrcGpuPipeline* pipe = render_pipeline(&desc);

    const float red[4] = {1.0f, 0.0f, 0.0f, 1.0f};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    Corner whole[6];
    square(whole, -1.0f, -1.0f, 1.0f, 1.0f, red);
    const Placement one[1] = {{{0.0f, 0.0f}, 0, 0}};
    BtrcGpuBuffer* wholeBuf = vertex_buffer(whole, sizeof whole, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placeBuf = vertex_buffer(one, sizeof one, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* biasBuf = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1;
    pass.colors[0] = (BtrcGpuColorAttachment){
        .texture = color,
        .load = BTRC_GPU_LOAD_CLEAR,
        .store = BTRC_GPU_STORE_KEEP,
        .clear = {0.0f, 0.0f, 0.0f, 0.0f},
    };
    BtrcGpuError error = {0};
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    Draw draw;
    draw_init(&draw, &tintQuad__gpu, biasBuf, 1.0f);
    vk->batch_set_vertex_buffer(batch, 0, wholeBuf, 0);
    vk->batch_set_vertex_buffer(batch, 1, placeBuf, 0);
    /* Oversized viewport (2x target, minDepth == maxDepth == 0) + scissor extending past target. */
    vk->batch_set_viewport(batch, 0.0f, 0.0f, (float)(SIDE * 2u), (float)(SIDE * 2u), 0.0f, 0.0f);
    vk->batch_set_scissor(batch, SIDE / 2u, 0u, 100u, 100u);
    succeeded(vk->batch_draw(batch, pipe, &draw.arguments, 6, 1, 0, 0, &error), &error, "oversized viewport draw");
    /* Negative origin + reversed depth + completely out-of-bounds scissor (clamped to empty). */
    vk->batch_set_viewport(batch, -8.0f, -4.0f, (float)(SIDE * 2u), (float)(SIDE * 2u), 1.0f, 0.0f);
    vk->batch_set_scissor(batch, SIDE + 8u, 0u, 16u, 16u);
    succeeded(vk->batch_draw(batch, pipe, &draw.arguments, 6, 1, 0, 0, &error), &error, "out-of-bounds scissor draw");
    /* Zero width and negative height must also pass Vulkan validation cleanly. */
    vk->batch_set_viewport(batch, 0.0f, 0.0f, 0.0f, (float)SIDE, 0.0f, 1.0f);
    vk->batch_set_scissor(batch, 0u, 0u, SIDE, SIDE);
    succeeded(vk->batch_draw(batch, pipe, &draw.arguments, 6, 1, 0, 0, &error), &error, "zero-width viewport draw");
    vk->batch_set_viewport(batch, 0.0f, (float)SIDE, (float)SIDE, -(float)SIDE, 0.0f, 1.0f);
    vk->batch_set_scissor(batch, SIDE + 1u, SIDE + 1u, UINT32_MAX, UINT32_MAX);
    succeeded(vk->batch_draw(batch, pipe, &draw.arguments, 6, 1, 0, 0, &error), &error, "negative-height viewport draw");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* readback = record_texel_readback(batch, color, SIDE, SIDE, 4u);
    submit_and_wait(batch);

    const uint8_t* pixels = vk->buffer_contents(readback);
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const uint8_t* p = pixels + (y * SIDE + x) * 4;
            bool inside = x >= SIDE / 2;
            uint8_t expectR = inside ? 255u : 0u;
            uint8_t expectA = inside ? 255u : 0u;
            if (p[0] != expectR || p[1] != 0u || p[2] != 0u || p[3] != expectA) {
                fail("pixel (%d,%d) expected (%u,0,0,%u), got (%u,%u,%u,%u)", x, y, expectR, expectA, p[0], p[1], p[2], p[3]);
            }
        }
    }

    vk->buffer_destroy(readback);
    vk->buffer_destroy(biasBuf);
    vk->buffer_destroy(placeBuf);
    vk->buffer_destroy(wholeBuf);
    vk->pipeline_destroy(pipe);
    vk->texture_destroy(color);
}

/* Separate front/back stencil read/write masks and dynamic reference values (#350). */
static void case_separate_stencil(void) {
    enum { SIDE = 8 };
    BtrcGpuTexture* color = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, TARGET);
    BtrcGpuTexture* depth = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8, SIDE, SIDE, 1, 1, 1, TARGET);

    const BtrcGpuStencilFace replaceFace = {BTRC_GPU_COMPARE_ALWAYS, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_REPLACE};
    const BtrcGpuStencilFace equalFace = {BTRC_GPU_COMPARE_EQUAL, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP, BTRC_GPU_STENCIL_KEEP};

    BtrcGpuRenderPipelineDescriptor desc = render_descriptor(&tintQuad__gpu);
    desc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    desc.depthStencilFormat = BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8;
    desc.depthCompare = BTRC_GPU_COMPARE_ALWAYS;
    desc.cullMode = BTRC_GPU_CULL_NONE;
    /* Make the CCW quad back-facing so back masks/refs govern it. */
    desc.frontFace = BTRC_GPU_FRONT_CLOCKWISE;
    desc.stencilEnabled = true;
    desc.stencilFront = replaceFace;
    desc.stencilBack = replaceFace;
    desc.stencilReadMask = 0x0Fu;
    desc.stencilWriteMask = 0x0Fu;
    desc.separateStencilMasks = true;
    desc.stencilBackReadMask = 0xF0u;
    desc.stencilBackWriteMask = 0xF0u;
    BtrcGpuPipeline* writer = render_pipeline(&desc);

    desc.stencilFront = equalFace;
    desc.stencilBack = equalFace;
    BtrcGpuPipeline* tester = render_pipeline(&desc);

    const float red[4] = {1.0f, 0.0f, 0.0f, 1.0f};
    const float green[4] = {0.0f, 1.0f, 0.0f, 1.0f};
    const float blue[4] = {0.0f, 0.0f, 1.0f, 1.0f};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    Corner redQuad[6], greenQuad[6], blueQuad[6];
    square(redQuad, -1.0f, -1.0f, 1.0f, 1.0f, red);
    square(greenQuad, -1.0f, -1.0f, 1.0f, 1.0f, green);
    square(blueQuad, -1.0f, -1.0f, 1.0f, 1.0f, blue);
    const Placement one[1] = {{{0.0f, 0.0f}, 0, 0}};
    BtrcGpuBuffer* redBuf = vertex_buffer(redQuad, sizeof redQuad, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* greenBuf = vertex_buffer(greenQuad, sizeof greenQuad, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* blueBuf = vertex_buffer(blueQuad, sizeof blueQuad, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placeBuf = vertex_buffer(one, sizeof one, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* biasBuf = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1;
    pass.colors[0] = (BtrcGpuColorAttachment){.texture = color, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {0.0f, 0.0f, 0.0f, 1.0f}};
    pass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = depth, .depthLoad = BTRC_GPU_LOAD_CLEAR, .depthStore = BTRC_GPU_STORE_DISCARD,
        .stencilLoad = BTRC_GPU_LOAD_CLEAR, .stencilStore = BTRC_GPU_STORE_DISCARD, .clearDepth = 1.0f, .clearStencil = 0u,
    };
    BtrcGpuError error = {0};
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    Draw draw;
    draw_init(&draw, &tintQuad__gpu, biasBuf, 1.0f);
    vk->batch_set_vertex_buffer(batch, 1, placeBuf, 0);
    /* Write back stencil = 0xA7 & 0xF0 = 0xA0, paint red. */
    vk->batch_set_vertex_buffer(batch, 0, redBuf, 0);
    vk->batch_set_stencil_reference_separate(batch, 0x35u, 0xA7u);
    succeeded(vk->batch_draw(batch, writer, &draw.arguments, 6, 1, 0, 0, &error), &error, "write back stencil");
    /* Mismatched backRef (0x50) must reject blue despite matching frontRef (0xA0). */
    vk->batch_set_vertex_buffer(batch, 0, blueBuf, 0);
    vk->batch_set_stencil_reference_separate(batch, 0xA0u, 0x50u);
    succeeded(vk->batch_draw(batch, tester, &draw.arguments, 6, 1, 0, 0, &error), &error, "reject mismatched backRef");
    /* Matching backRef (0xA3 & 0xF0 == 0xA0) must pass green despite frontRef == 0x00. */
    vk->batch_set_vertex_buffer(batch, 0, greenBuf, 0);
    vk->batch_set_stencil_reference_separate(batch, 0x00u, 0xA3u);
    succeeded(vk->batch_draw(batch, tester, &draw.arguments, 6, 1, 0, 0, &error), &error, "accept matching backRef");
    vk->batch_render_end(batch);
    BtrcGpuBuffer* readback = record_texel_readback(batch, color, SIDE, SIDE, 4u);
    submit_and_wait(batch);

    const uint8_t* px = vk->buffer_contents(readback);
    if (px[0] != 0u || px[1] != 255u || px[2] != 0u || px[3] != 255u) {
        fail("separate stencil expected green (0,255,0,255), got (%u,%u,%u,%u)", px[0], px[1], px[2], px[3]);
    }

    vk->buffer_destroy(readback);
    vk->buffer_destroy(biasBuf);
    vk->buffer_destroy(placeBuf);
    vk->buffer_destroy(blueBuf);
    vk->buffer_destroy(greenBuf);
    vk->buffer_destroy(redBuf);
    vk->pipeline_destroy(tester);
    vk->pipeline_destroy(writer);
    vk->texture_destroy(depth);
    vk->texture_destroy(color);
}

/* Hardware occlusion queries: counting mode, depth occlusion (0 samples),
 * boolean mode, untouched slots (never hangs), GPU batch reset + re-query,
 * and host reset. */
static void case_occlusion_queries(void) {
    enum { SIDE = 32 };
    BtrcGpuTexture* color = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, SIDE, SIDE, 1, 1, 1, BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE);
    BtrcGpuTexture* depth = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT, SIDE, SIDE, 1, 1, 1, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuError error = {0};
    BtrcGpuOcclusionPool* pool = vk->occlusion_pool_create(device, 4u, &error);
    succeeded(pool != NULL, &error, "occlusion_pool_create");

    BtrcGpuRenderPipelineDescriptor desc;
    memset(&desc, 0, sizeof desc);
    desc.vertex = &placeQuad__gpu;
    desc.pixel = &tintQuad__gpu;
    desc.colorTargetCount = 1u;
    desc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    desc.blend[0] = BTRC_GPU_BLEND_NONE;
    desc.depthStencilFormat = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    desc.depthCompare = BTRC_GPU_COMPARE_LESS;
    desc.depthWrite = true;
    desc.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    desc.cullMode = BTRC_GPU_CULL_NONE;
    desc.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    desc.sampleCount = 1u;
    BtrcGpuPipeline* pipeline = render_pipeline(&desc);

    const float white[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    const float zero[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    Corner quad[6];
    square(quad, -1.0f, -1.0f, 1.0f, 1.0f, white);
    const Placement one[1] = {{{0.0f, 0.0f}, 0, 0}};
    BtrcGpuBuffer* corners = vertex_buffer(quad, sizeof quad, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* placements = vertex_buffer(one, sizeof one, BTRC_GPU_BUFFER_VERTEX);
    BtrcGpuBuffer* bias = vertex_buffer(zero, sizeof zero, BTRC_GPU_BUFFER_STORAGE);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1u;
    pass.colors[0] = (BtrcGpuColorAttachment){.texture = color, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP, .clear = {0.0f, 0.0f, 0.0f, 1.0f}};
    pass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = depth, .depthLoad = BTRC_GPU_LOAD_CLEAR, .depthStore = BTRC_GPU_STORE_KEEP,
        .stencilLoad = BTRC_GPU_LOAD_DISCARD, .stencilStore = BTRC_GPU_STORE_DISCARD, .clearDepth = 1.0f,
    };
    pass.occlusionPool = pool;

    /* Pass 1: lazy pre-pass reset on newly created pool. */
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin");
    vk->batch_set_vertex_buffer(batch, 0, corners, 0);
    vk->batch_set_vertex_buffer(batch, 1, placements, 0);

    Draw nearDraw, farDraw, frontDraw;
    float transform[16];
    /* Slot 0 (precise): 16x12 scissored quad at depth 0.25 -> 192 samples. */
    draw_init(&nearDraw, &tintQuad__gpu, bias, 1.0f);
    memcpy(transform, IDENTITY, sizeof transform);
    transform[11] = 0.25f;
    transform[14] = 0.25f;
    memcpy(nearDraw.vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, transform, sizeof transform);
    vk->batch_set_scissor(batch, 4u, 6u, 16u, 12u);
    succeeded(vk->batch_occlusion_begin(batch, pool, 0u, true, &error), &error, "occlusion_begin 0");
    succeeded(vk->batch_draw(batch, pipeline, &nearDraw.arguments, 6, 1, 0, 0, &error), &error, "near draw");
    succeeded(vk->batch_occlusion_end(batch, pool, 0u, &error), &error, "occlusion_end 0");

    /* Slot 1 (precise): same 16x12 region at depth 0.75 -> fully occluded -> 0 samples. */
    draw_init(&farDraw, &tintQuad__gpu, bias, 1.0f);
    memcpy(transform, IDENTITY, sizeof transform);
    transform[11] = 0.75f;
    transform[14] = 0.75f;
    memcpy(farDraw.vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, transform, sizeof transform);
    succeeded(vk->batch_occlusion_begin(batch, pool, 1u, true, &error), &error, "occlusion_begin 1");
    succeeded(vk->batch_draw(batch, pipeline, &farDraw.arguments, 6, 1, 0, 0, &error), &error, "far occluded draw");
    succeeded(vk->batch_occlusion_end(batch, pool, 1u, &error), &error, "occlusion_end 1");

    /* Slot 2 (boolean): full quad at depth 0.10 -> passes -> > 0. */
    draw_init(&frontDraw, &tintQuad__gpu, bias, 1.0f);
    memcpy(transform, IDENTITY, sizeof transform);
    transform[11] = 0.10f;
    transform[14] = 0.10f;
    memcpy(frontDraw.vertexUniforms + STRUCT_placeQuad_GpuUniforms_transform, transform, sizeof transform);
    vk->batch_set_scissor(batch, 0u, 0u, SIDE, SIDE);
    succeeded(vk->batch_occlusion_begin(batch, pool, 2u, false, &error), &error, "occlusion_begin 2");
    succeeded(vk->batch_draw(batch, pipeline, &frontDraw.arguments, 6, 1, 0, 0, &error), &error, "boolean draw");
    succeeded(vk->batch_occlusion_end(batch, pool, 2u, &error), &error, "occlusion_end 2");

    vk->batch_render_end(batch);
    submit_and_wait(batch);

    uint64_t samples[4] = {99u, 99u, 99u, 99u};
    succeeded(vk->occlusion_pool_read(device, pool, 0u, 4u, samples, &error), &error, "occlusion_pool_read pass 1");
    if (samples[0] != 192u) { fail("occlusion slot 0 expected 192 samples, got %llu", (unsigned long long)samples[0]); }
    if (samples[1] != 0u) { fail("occluded slot 1 expected 0 samples, got %llu", (unsigned long long)samples[1]); }
    if (samples[2] == 0u) { fail("boolean slot 2 expected > 0 samples, got 0"); }
    if (samples[3] != 0u) { fail("unwritten slot 3 expected 0 samples, got %llu", (unsigned long long)samples[3]); }

    /* Pass 2: GPU batch_occlusion_reset clears all 4 slots; 8x4 scissor writes 32 to slot 0 only. */
    batch = begin();
    succeeded(vk->batch_occlusion_reset(batch, pool, 0u, 4u, &error), &error, "batch_occlusion_reset");
    succeeded(vk->batch_render_begin(batch, &pass, &error), &error, "batch_render_begin 2");
    vk->batch_set_vertex_buffer(batch, 0, corners, 0);
    vk->batch_set_vertex_buffer(batch, 1, placements, 0);
    vk->batch_set_scissor(batch, 2u, 2u, 8u, 4u);
    succeeded(vk->batch_occlusion_begin(batch, pool, 0u, true, &error), &error, "occlusion_begin pass 2");
    succeeded(vk->batch_draw(batch, pipeline, &frontDraw.arguments, 6, 1, 0, 0, &error), &error, "scissored draw");
    succeeded(vk->batch_occlusion_end(batch, pool, 0u, &error), &error, "occlusion_end pass 2");
    vk->batch_render_end(batch);
    submit_and_wait(batch);

    succeeded(vk->occlusion_pool_read(device, pool, 0u, 4u, samples, &error), &error, "occlusion_pool_read pass 2");
    if (samples[0] != 32u) { fail("pass 2 slot 0 expected 32 samples, got %llu", (unsigned long long)samples[0]); }
    if (samples[1] != 0u || samples[2] != 0u || samples[3] != 0u) {
        fail("pass 2 reset slots held %llu, %llu, %llu", (unsigned long long)samples[1], (unsigned long long)samples[2], (unsigned long long)samples[3]);
    }

    /* Host reset zeroes slots cleanly without hanging on subsequent read. */
    succeeded(vk->occlusion_pool_reset(device, pool, 0u, 4u, &error), &error, "occlusion_pool_reset");
    succeeded(vk->occlusion_pool_read(device, pool, 0u, 4u, samples, &error), &error, "occlusion_pool_read after host reset");
    if (samples[0] != 0u || samples[1] != 0u || samples[2] != 0u || samples[3] != 0u) {
        fail("host reset left non-zero occlusion samples");
    }

    vk->occlusion_pool_destroy(pool);
    vk->buffer_destroy(bias);
    vk->buffer_destroy(placements);
    vk->buffer_destroy(corners);
    vk->pipeline_destroy(pipeline);
    vk->texture_destroy(depth);
    vk->texture_destroy(color);
}

/* #351: 1D, 1D_ARRAY, CUBE, CUBE_ARRAY, 2D_MS creation + buffer copies, and
 * DEPTH32_FLOAT_STENCIL8 independent depth (4B) and stencil (1B) aspect blits. */
static void case_non2d_and_ds_copy(void) {
    const uint32_t copySampled = BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION;
    BtrcGpuError error = {0};

    /* 1D upload + readback. */
    BtrcGpuTexture* t1d = make_texture(BTRC_GPU_TEXTURE_1D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16, 1, 1, 1, 1, copySampled);
    BtrcGpuBuffer* b1dIn = make_buffer(16u * 4u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* b1dOut = make_buffer(16u * 4u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    uint8_t* p1d = vk->buffer_contents(b1dIn);
    for (uint32_t i = 0u; i < 64u; i++) { p1d[i] = (uint8_t)(i + 17u); }
    vk->buffer_did_modify(b1dIn, 0u, 64u);
    BtrcGpuTexelLayout lay1d = {0u, 64u, 1u};
    BtrcGpuTextureRegion reg1d = {t1d, 0u, 0u, 0u, 0u, 16u, 1u, 1u, BTRC_GPU_ASPECT_DEFAULT};
    BtrcGpuBatch* batch = begin();
    succeeded(vk->batch_copy_buffer_to_texture(batch, b1dIn, &lay1d, &reg1d, &error), &error, "1D upload");
    succeeded(vk->batch_copy_texture_to_buffer(batch, &reg1d, b1dOut, &lay1d, &error), &error, "1D readback");
    submit_and_wait(batch);
    if (memcmp(p1d, vk->buffer_contents(b1dOut), 64u) != 0) { fail("1D texture readback mismatch"); }

    /* 1D_ARRAY, CUBE, CUBE_ARRAY, 2D_MS creation + cube face round-trip. */
    BtrcGpuTexture* t1da = make_texture(BTRC_GPU_TEXTURE_1D_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 16, 1, 3, 1, 1, copySampled);
    BtrcGpuTexture* tcube = make_texture(BTRC_GPU_TEXTURE_CUBE, BTRC_GPU_FORMAT_RGBA8_UNORM, 8, 8, 6, 1, 1, copySampled);
    BtrcGpuTextureDescriptor caDesc = {BTRC_GPU_TEXTURE_CUBE_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 8, 8, 12, 1, 1, copySampled, "cubeArray"};
    BtrcGpuTexture* tcubea = vk->texture_create(device, &caDesc, &error);
    if (tcubea == NULL && error.status != BTRC_GPU_UNSUPPORTED) { succeeded(false, &error, "cube array create"); }
    BtrcGpuTexture* t2dms = make_texture(BTRC_GPU_TEXTURE_2D_MS, BTRC_GPU_FORMAT_RGBA8_UNORM, 8, 8, 1, 1, 4,
        BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_SAMPLED);

    BtrcGpuBuffer* faceIn = make_buffer(8u * 8u * 4u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* faceOut = make_buffer(8u * 8u * 4u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    uint8_t* fp = vk->buffer_contents(faceIn);
    for (uint32_t i = 0u; i < 256u; i++) { fp[i] = (uint8_t)(i ^ 0x55u); }
    vk->buffer_did_modify(faceIn, 0u, 256u);
    BtrcGpuTexelLayout faceLay = {0u, 32u, 8u};
    BtrcGpuTextureRegion cubeFace = {tcube, 0u, 0u, 0u, 5u, 8u, 8u, 1u, BTRC_GPU_ASPECT_DEFAULT};
    batch = begin();
    succeeded(vk->batch_copy_buffer_to_texture(batch, faceIn, &faceLay, &cubeFace, &error), &error, "cube face upload");
    succeeded(vk->batch_copy_texture_to_buffer(batch, &cubeFace, faceOut, &faceLay, &error), &error, "cube face readback");
    submit_and_wait(batch);
    if (memcmp(fp, vk->buffer_contents(faceOut), 256u) != 0) { fail("cube face 5 readback mismatch"); }

    /* DEPTH32_FLOAT_STENCIL8 independent depth (4B) and stencil (1B) aspect copies. */
    BtrcGpuTexture* ds = make_texture(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8, 16, 16, 1, 1, 1,
        BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION);
    BtrcGpuBuffer* dRead = make_buffer(16u * 16u * 4u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBuffer* sRead = make_buffer(16u * 16u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuRenderPassDescriptor dsPass;
    memset(&dsPass, 0, sizeof dsPass);
    dsPass.colorCount = 0u;
    dsPass.depthStencil = (BtrcGpuDepthStencilAttachment){
        .texture = ds, .depthLoad = BTRC_GPU_LOAD_CLEAR, .depthStore = BTRC_GPU_STORE_KEEP,
        .stencilLoad = BTRC_GPU_LOAD_CLEAR, .stencilStore = BTRC_GPU_STORE_KEEP,
        .clearDepth = 0.375f, .clearStencil = 0x5Au,
    };
    BtrcGpuTextureRegion dReg = {ds, 0u, 0u, 0u, 0u, 16u, 16u, 1u, BTRC_GPU_ASPECT_DEPTH};
    BtrcGpuTextureRegion sReg = {ds, 0u, 0u, 0u, 0u, 16u, 16u, 1u, BTRC_GPU_ASPECT_STENCIL};
    BtrcGpuTexelLayout dLay = {0u, 16u * 4u, 16u};
    BtrcGpuTexelLayout sLay = {0u, 16u, 16u};
    batch = begin();
    succeeded(vk->batch_render_begin(batch, &dsPass, &error), &error, "ds clear pass");
    vk->batch_render_end(batch);
    succeeded(vk->batch_copy_texture_to_buffer(batch, &dReg, dRead, &dLay, &error), &error, "depth readback");
    succeeded(vk->batch_copy_texture_to_buffer(batch, &sReg, sRead, &sLay, &error), &error, "stencil readback");
    submit_and_wait(batch);
    const float* dPx = vk->buffer_contents(dRead);
    const uint8_t* sPx = vk->buffer_contents(sRead);
    if (dPx[0] != 0.375f || dPx[255] != 0.375f) { fail("depth aspect expected 0.375, got %g and %g", (double)dPx[0], (double)dPx[255]); }
    if (sPx[0] != 0x5Au || sPx[255] != 0x5Au) { fail("stencil aspect expected 0x5A, got 0x%x and 0x%x", sPx[0], sPx[255]); }

    BtrcGpuBuffer* dWrite = make_buffer(16u * 16u * 4u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* sWrite = make_buffer(16u * 16u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    float* dw = vk->buffer_contents(dWrite);
    uint8_t* sw = vk->buffer_contents(sWrite);
    for (uint32_t i = 0u; i < 256u; i++) { dw[i] = 0.625f; sw[i] = 0xC3u; }
    vk->buffer_did_modify(dWrite, 0u, 16u * 16u * 4u);
    vk->buffer_did_modify(sWrite, 0u, 16u * 16u);
    batch = begin();
    succeeded(vk->batch_copy_buffer_to_texture(batch, dWrite, &dLay, &dReg, &error), &error, "depth upload");
    succeeded(vk->batch_copy_buffer_to_texture(batch, sWrite, &sLay, &sReg, &error), &error, "stencil upload");
    succeeded(vk->batch_copy_texture_to_buffer(batch, &dReg, dRead, &dLay, &error), &error, "depth readback 2");
    succeeded(vk->batch_copy_texture_to_buffer(batch, &sReg, sRead, &sLay, &error), &error, "stencil readback 2");
    submit_and_wait(batch);
    if (dPx[0] != 0.625f || dPx[255] != 0.625f) { fail("uploaded depth expected 0.625, got %g", (double)dPx[0]); }
    if (sPx[0] != 0xC3u || sPx[255] != 0xC3u) { fail("uploaded stencil expected 0xC3, got 0x%x", sPx[0]); }

    vk->buffer_destroy(sWrite);
    vk->buffer_destroy(dWrite);
    vk->buffer_destroy(sRead);
    vk->buffer_destroy(dRead);
    vk->texture_destroy(ds);
    vk->buffer_destroy(faceOut);
    vk->buffer_destroy(faceIn);
    vk->texture_destroy(t2dms);
    if (tcubea != NULL) { vk->texture_destroy(tcubea); }
    vk->texture_destroy(tcube);
    vk->texture_destroy(t1da);
    vk->buffer_destroy(b1dOut);
    vk->buffer_destroy(b1dIn);
    vk->texture_destroy(t1d);
}

/* Discrete-GPU SHARED mirror readback control (btrc#357): verifies
 * buffer_set_readback_limit, batch_note_readback_range (explicit subrange and
 * zero-length suppression), and automatic subrange tracking on copy_buffer so
 * host-owned tail regions (such as a lock-free ring) are never clobbered. */
static void case_shared_mirror_readback_control(void) {
    enum { TOTAL_WORDS = 1024, RING_BASE_WORDS = 512 };
    const uint64_t totalBytes = (uint64_t)TOTAL_WORDS * sizeof(uint32_t);
    const uint64_t ringBaseBytes = (uint64_t)RING_BASE_WORDS * sizeof(uint32_t);
    BtrcGpuPipeline* pipeline = compute_pipeline(&scaleValues__gpu);
    BtrcGpuBuffer* input = make_buffer(totalBytes, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* arena = make_buffer(totalBytes, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* patch = make_buffer(64u, ALL_BUFFER, BTRC_GPU_STORAGE_SHARED);

    float* inHost = vk->buffer_contents(input);
    uint32_t* arenaWords = vk->buffer_contents(arena);
    float* arenaFloats = vk->buffer_contents(arena);
    uint32_t* patchWords = vk->buffer_contents(patch);
    check(inHost != NULL && arenaWords != NULL && patchWords != NULL, "SHARED buffers must be host-mapped");

    for (uint32_t i = 0; i < TOTAL_WORDS; i++) { inHost[i] = (float)(i + 1u); }
    vk->buffer_did_modify(input, 0u, totalBytes);

    /* 1. Host writes sentinel ring words at [ringBaseBytes, totalBytes) without
     *    uploading them to VRAM, and caps automatic readback at ringBaseBytes. */
    memset(arenaWords, 0, (size_t)totalBytes);
    vk->buffer_did_modify(arena, 0u, totalBytes);
    for (uint32_t i = RING_BASE_WORDS; i < TOTAL_WORDS; i++) { arenaWords[i] = 0xCAFE0000u + i; }
    vk->buffer_set_readback_limit(arena, ringBaseBytes);

    BtrcGpuBatch* batch = begin();
    Call call;
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 3.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 2.0f);
    bind_buffer(&call, 1, input, 0u, totalBytes);
    bind_buffer(&call, 2, arena, 0u, totalBytes);
    dispatch(batch, pipeline, &call, TOTAL_WORDS, 1u, 1u);
    submit_and_wait(batch);

    for (uint32_t i = 0; i < RING_BASE_WORDS; i++) {
        float expected = (float)(i + 1u) * 3.0f + 2.0f;
        if (arenaFloats[i] != expected) { fail("limit readback word %u = %g (expected %g)", i, (double)arenaFloats[i], (double)expected); }
    }
    for (uint32_t i = RING_BASE_WORDS; i < TOTAL_WORDS; i++) {
        uint32_t expected = 0xCAFE0000u + i;
        if (arenaWords[i] != expected) { fail("host ring word %u was clobbered: 0x%08x != 0x%08x", i, arenaWords[i], expected); }
    }

    /* 2. Disable automatic readback (limit=0) and request only [256, 512) via
     *    batch_note_readback_range: surrounding host sentinels stay intact. */
    for (uint32_t i = 0; i < 64u; i++) { arenaWords[i] = 0xDEAD0000u + i; }
    for (uint32_t i = 128u; i < 256u; i++) { arenaWords[i] = 0xBEEF0000u + i; }
    vk->buffer_set_readback_limit(arena, 0u);

    batch = begin();
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 5.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 1.0f);
    bind_buffer(&call, 1, input, 0u, totalBytes);
    bind_buffer(&call, 2, arena, 0u, totalBytes);
    dispatch(batch, pipeline, &call, TOTAL_WORDS, 1u, 1u);
    vk->batch_note_readback_range(batch, arena, 256u, 256u);
    submit_and_wait(batch);

    for (uint32_t i = 0; i < 64u; i++) {
        if (arenaWords[i] != 0xDEAD0000u + i) { fail("pre-hint word %u clobbered: 0x%08x", i, arenaWords[i]); }
    }
    for (uint32_t i = 64u; i < 128u; i++) {
        float expected = (float)(i + 1u) * 5.0f + 1.0f;
        if (arenaFloats[i] != expected) { fail("hinted word %u = %g (expected %g)", i, (double)arenaFloats[i], (double)expected); }
    }
    for (uint32_t i = 128u; i < 256u; i++) {
        if (arenaWords[i] != 0xBEEF0000u + i) { fail("post-hint word %u clobbered: 0x%08x", i, arenaWords[i]); }
    }
    for (uint32_t i = RING_BASE_WORDS; i < TOTAL_WORDS; i++) {
        if (arenaWords[i] != 0xCAFE0000u + i) { fail("ring word %u clobbered during hinted batch", i); }
    }

    /* 3. Zero-length batch_note_readback_range suppresses automatic readback
     *    even when readbackLimit is restored to totalBytes. */
    vk->buffer_set_readback_limit(arena, totalBytes);
    for (uint32_t i = 0; i < 16u; i++) { arenaWords[i] = 0x12345600u + i; }
    batch = begin();
    call_init(&call, &scaleValues__gpu);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_scale, 7.0f);
    set_float(&call, STRUCT_scaleValues_GpuUniforms_offset, 0.0f);
    bind_buffer(&call, 1, input, 0u, totalBytes);
    bind_buffer(&call, 2, arena, 0u, totalBytes);
    dispatch(batch, pipeline, &call, TOTAL_WORDS, 1u, 1u);
    vk->batch_note_readback_range(batch, arena, 0u, 0u);
    submit_and_wait(batch);
    for (uint32_t i = 0; i < 16u; i++) {
        if (arenaWords[i] != 0x12345600u + i) { fail("zero-length hint failed to suppress readback at word %u", i); }
    }

    /* 4. Automatic subrange tracking on batch_copy_buffer mirrors only [128, 192). */
    for (uint32_t i = 0; i < 16u; i++) { patchWords[i] = 0x77AA0000u + i; }
    vk->buffer_did_modify(patch, 0u, 64u);
    batch = begin();
    BtrcGpuError error = {0};
    succeeded(vk->batch_copy_buffer(batch, patch, 0u, arena, 128u, 64u, &error), &error, "batch_copy_buffer");
    submit_and_wait(batch);
    for (uint32_t i = 0; i < 16u; i++) {
        if (arenaWords[32u + i] != 0x77AA0000u + i) { fail("copy subrange word %u = 0x%08x", i, arenaWords[32u + i]); }
        if (arenaWords[i] != 0x12345600u + i) { fail("copy clobbered untouched prefix word %u", i); }
    }
    for (uint32_t i = RING_BASE_WORDS; i < TOTAL_WORDS; i++) {
        if (arenaWords[i] != 0xCAFE0000u + i) { fail("copy clobbered untouched ring word %u", i); }
    }

    vk->buffer_destroy(patch);
    vk->buffer_destroy(arena);
    vk->buffer_destroy(input);
    vk->pipeline_destroy(pipeline);
}

/* ------------------------------------------------------------------ */

int main(int argc, char** argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <case> [variant]\n", argv[0]);
        return 2;
    }
    current = argv[1];
    open_device();
    const char* variant = argc > 2 ? argv[2] : "direct";
    if (strcmp(current, "available") == 0) {
        case_available();
    } else if (strcmp(current, "limits") == 0) {
        case_limits();
    } else if (strcmp(current, "storage") == 0) {
        case_storage();
    } else if (strcmp(current, "wrap_host") == 0) {
        case_wrap_host();
    } else if (strcmp(current, "barriers") == 0) {
        case_barriers();
    } else if (strcmp(current, "ring") == 0) {
        case_ring();
    } else if (strcmp(current, "layouts") == 0) {
        case_layouts();
    } else if (strcmp(current, "fence") == 0) {
        case_fence();
    } else if (strcmp(current, "control_flow") == 0) {
        case_control_flow();
    } else if (strcmp(current, "shared_memory") == 0) {
        case_shared_memory();
    } else if (strcmp(current, "atomics") == 0) {
        case_atomics();
    } else if (strcmp(current, "storage_types") == 0) {
        case_storage_types();
    } else if (strcmp(current, "sampling") == 0) {
        case_sampling();
    } else if (strcmp(current, "render") == 0) {
        case_render(variant);
    } else if (strcmp(current, "msaa") == 0) {
        case_msaa();
    } else if (strcmp(current, "depth_msaa") == 0) {
        case_depth_msaa(argc > 2 ? argv[2] : "depth");
    } else if (strcmp(current, "lifetime") == 0) {
        case_lifetime();
    } else if (strcmp(current, "indirect_barriers") == 0) {
        case_indirect_barriers();
    } else if (strcmp(current, "errors") == 0) {
        case_errors();
    } else if (strcmp(current, "general_blend_and_depth_only") == 0) {
        case_general_blend_and_depth_only();
    } else if (strcmp(current, "shared_dmabuf") == 0) {
        case_shared_dmabuf();
    } else if (strcmp(current, "storage_mips") == 0) {
        case_storage_mips();
    } else if (strcmp(current, "viewport_and_scissor") == 0) {
        case_viewport_and_scissor();
    } else if (strcmp(current, "separate_stencil") == 0) {
        case_separate_stencil();
    } else if (strcmp(current, "occlusion_queries") == 0) {
        case_occlusion_queries();
    } else if (strcmp(current, "non2d_and_ds_copy") == 0) {
        case_non2d_and_ds_copy();
    } else if (strcmp(current, "shared_mirror_readback_control") == 0) {
        case_shared_mirror_readback_control();
    } else if (strcmp(current, "validation_control") == 0) {
        case_validation_control();
    } else {
        fprintf(stderr, "unknown case %s\n", current);
        return 2;
    }
    vk->device_close(device);
    printf("PASS %s\n", current);
    return 0;
}
