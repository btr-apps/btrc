/* One texel, one ordinary write, then 64 atomic increments through the public front. */
#include "btrc_gpu_backend_access.h"
#include <stdio.h>
#include <string.h>

#define REQUIRE(condition) do { \
    if (!(condition)) { fprintf(stderr, "%s: %s\n", #condition, error.message); return 1; } \
} while (0)

static const char increment[] =
    "#include <metal_stdlib>\n"
    "#if __METAL_VERSION__ < 310\n#error texture atomics need MSL 3.1\n#endif\n"
    "using namespace metal;\n"
    "kernel void addOne(texture2d<uint, access::read_write> t [[texture(0)]]) {\n"
    "    t.atomic_fetch_add(uint2(0), uint4(1, 0, 0, 0));\n"
    "}\n";

static const char ordinary[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "kernel void storeOne(texture2d<uint, access::write> t [[texture(0)]]) {\n"
    "    t.write(uint4(1, 0, 0, 0), uint2(0));\n"
    "}\n";

static const BtrcGpuShaderPayload payloads[] = {
    {BTRC_GPU_PAYLOAD_MSL_SOURCE, 0u, ordinary, sizeof ordinary, "storeOne"},
    {BTRC_GPU_PAYLOAD_MSL_SOURCE, 0u, increment, sizeof increment, "addOne"},
};

static const BtrcGpuBindingDescriptor bindings[] = {
    {"t", 0u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_WRITE, 0u, BTRC_GPU_TEXTURE_2D,
        BTRC_GPU_SAMPLE_UINT, BTRC_GPU_FORMAT_R32_UINT, BTRC_GPU_NO_LENGTH, 0u},
    {"t", 0u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_READ_WRITE, BTRC_GPU_BINDING_ATOMIC,
        BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_UINT, BTRC_GPU_FORMAT_R32_UINT, BTRC_GPU_NO_LENGTH, 0u},
};

static const BtrcGpuShaderDescriptor shaders[] = {
    {
        .abi = BTRC_GPU_DRIVER_ABI, .name = "storeOne", .stage = BTRC_GPU_STAGE_COMPUTE,
        .payloadCount = 1u, .payloads = &payloads[0], .bindingCount = 1u, .bindings = &bindings[0],
        .workgroupSize = {1u, 1u, 1u}, .dispatchShape = BTRC_GPU_DISPATCH_GROUPS,
    },
    {
        .abi = BTRC_GPU_DRIVER_ABI, .name = "addOne", .stage = BTRC_GPU_STAGE_COMPUTE,
        .payloadCount = 1u, .payloads = &payloads[1], .bindingCount = 1u, .bindings = &bindings[1],
        .workgroupSize = {8u, 1u, 1u}, .dispatchShape = BTRC_GPU_DISPATCH_GROUPS,
        .requiredFeatures = BTRC_GPU_FEATURE_TEXTURE_ATOMIC,
    },
};

int main(void) {
    BtrcGpuError error = {0};
    const BtrcGpuDriver* driver = btrc_gpu_metal_driver();
    btrc_gpu_override_backends(&driver, 1u);
    BtrcGpuDeviceDescriptor request = {.backend = driver->backend, .deviceIndex = -1};
    BtrcGpuDevice* device = btrc_gpu_device_open(&request, &error);
    REQUIRE(device != NULL);
    BtrcGpuDeviceInfo info;
    btrc_gpu_device_info(device, &info);
    bool supported = (info.features & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) != 0u;
    BtrcGpuTextureDescriptor desc = {
        .dimension = BTRC_GPU_TEXTURE_2D, .format = BTRC_GPU_FORMAT_R32_UINT,
        .width = 1u, .height = 1u, .depthOrLayers = 1u, .mipLevels = 1u, .sampleCount = 1u,
        .usage = BTRC_GPU_TEXTURE_STORAGE | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION,
    };
    BtrcGpuBufferDescriptor upload = {
        .size = 256u, .usage = BTRC_GPU_BUFFER_COPY_SOURCE, .storage = BTRC_GPU_STORAGE_UPLOAD,
    };
    BtrcGpuBufferDescriptor readback = {
        .size = 256u, .usage = BTRC_GPU_BUFFER_COPY_DESTINATION, .storage = BTRC_GPU_STORAGE_READBACK,
    };
    BtrcGpuBuffer* zeros = btrc_gpu_buffer_create(device, &upload, &error);
    REQUIRE(zeros != NULL && btrc_gpu_buffer_contents(zeros) != NULL);
    memset(btrc_gpu_buffer_contents(zeros), 0, 256u);
    btrc_gpu_buffer_did_modify(zeros, 0u, 256u);
    BtrcGpuBuffer* result = btrc_gpu_buffer_create(device, &readback, &error);
    REQUIRE(result != NULL);
    for (unsigned i = 0u; i < 2u; ++i) {
        if (i == 1u) { desc.usage |= BTRC_GPU_TEXTURE_ATOMIC; }
        BtrcGpuTexture* texture = btrc_gpu_texture_create(device, &desc, &error);
        if (i == 1u && !supported) {
            REQUIRE(texture == NULL && error.status == BTRC_GPU_UNSUPPORTED);
            printf("INFO texture atomics unsupported on %s\n", info.name);
            break;
        }
        REQUIRE(texture != NULL);
        BtrcGpuBatch* batch = btrc_gpu_batch_begin(device, &error);
        REQUIRE(batch != NULL);
        BtrcGpuTextureRegion region = {.texture = texture, .width = 1u, .height = 1u, .depth = 1u};
        BtrcGpuTexelLayout layout = {.bytesPerRow = 256u, .rowsPerImage = 1u};
        REQUIRE(btrc_gpu_batch_copy_buffer_to_texture(batch, zeros, &layout, &region, &error));
        BtrcGpuBoundResource resource = {.stage = BTRC_GPU_STAGE_COMPUTE, .texture = texture};
        BtrcGpuArguments args = {.shaders = {&shaders[i]}, .resourceCount = 1u, .resources = &resource};
        uint32_t groups = i == 0u ? 1u : 8u;
        REQUIRE(btrc_gpu_batch_dispatch_groups(batch, &args, groups, 1u, 1u, &error));
        REQUIRE(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, result, &layout, &error));
        BtrcGpuFence* fence = btrc_gpu_batch_submit(batch, &error);
        REQUIRE(fence != NULL && btrc_gpu_fence_wait(fence, UINT64_C(10000000000), &error) == BTRC_GPU_FENCE_SIGNALED);
        const uint32_t* word = btrc_gpu_buffer_contents(result);
        REQUIRE(word != NULL);
        printf("INFO %s = %u on %s\n", shaders[i].name, *word, info.name);
        REQUIRE(*word == groups * shaders[i].workgroupSize[0]);
        btrc_gpu_fence_destroy(fence);
        btrc_gpu_texture_destroy(texture);
    }
    btrc_gpu_buffer_destroy(result);
    btrc_gpu_buffer_destroy(zeros);
    btrc_gpu_device_close(device);
    puts("PASS texture-atomics");
    return 0;
}
