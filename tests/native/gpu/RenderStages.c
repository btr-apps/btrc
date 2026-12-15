/* One direct, offscreen draw through the public ABI. A point becomes a
 * full-screen triangle in the geometry shader. Metal emits the triangle
 * from one mesh group. The stage under test reads the color uniform. */
#include "btrc_gpu_backend_access.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define REQUIRE(condition) do { \
    if (!(condition)) { fprintf(stderr, "%s: %s\n", #condition, error.message); return 1; } \
} while (0)

#ifdef TEST_METAL_MESH
static const char source[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "struct V { float4 position [[position]]; float4 color; };\n"
    "using Triangle = metal::mesh<V, void, 3, 1, topology::triangle>;\n"
    "inline void emitTriangle(Triangle outMesh, float4 tint) {\n"
    "  outMesh.set_vertex(0, V{float4(-1, -1, 0, 1), tint});\n"
    "  outMesh.set_vertex(1, V{float4(3, -1, 0, 1), tint});\n"
    "  outMesh.set_vertex(2, V{float4(-1, 3, 0, 1), tint});\n"
    "  outMesh.set_index(0, 0); outMesh.set_index(1, 1); outMesh.set_index(2, 2);\n"
    "  outMesh.set_primitive_count(1);\n"
    "}\n"
    "[[mesh]] void produce(Triangle outMesh, constant float4& tint [[buffer(0)]]) { emitTriangle(outMesh, tint); }\n"
    "[[object]] void launch(object_data float4& p [[payload]], mesh_grid_properties grid,\n"
    "                      constant float4& tint [[buffer(0)]]) {\n"
    "  p = tint; grid.set_threadgroups_per_grid(uint3(1));\n"
    "}\n"
    "[[mesh]] void receive(Triangle outMesh, const object_data float4& p [[payload]]) { emitTriangle(outMesh, p); }\n"
    "fragment float4 paint(V in [[stage_in]]) { return in.color; }\n";
#endif

int main(int argc, char** argv) {
    BtrcGpuError error = {0};
#ifdef TEST_METAL_MESH
    bool object = argc == 2 && strcmp(argv[1], "object") == 0;
    const BtrcGpuDriver* driver = btrc_gpu_metal_driver();
    const uint32_t feature = BTRC_GPU_FEATURE_MESH;
    BtrcGpuShaderPayload payload = {BTRC_GPU_PAYLOAD_MSL_SOURCE, 0u, source, sizeof source, "produce"};
#else
    const BtrcGpuDriver* driver = btrc_gpu_vulkan_driver();
    const uint32_t feature = BTRC_GPU_FEATURE_GEOMETRY;
    REQUIRE(argc == 3);
    FILE* file = fopen(argv[2], "rb");
    REQUIRE(file != NULL && fseek(file, 0, SEEK_END) == 0);
    long length = ftell(file);
    REQUIRE(length > 0 && length % 4 == 0);
    rewind(file);
    void* code = malloc((size_t)length);
    REQUIRE(code != NULL && fread(code, 1, (size_t)length, file) == (size_t)length);
    fclose(file);
    BtrcGpuShaderPayload payload = {BTRC_GPU_PAYLOAD_SPIRV, 0u, code, (uint64_t)length, "produce"};
#endif
    btrc_gpu_override_backends(&driver, 1u);
    BtrcGpuDeviceDescriptor request = {.backend = driver->backend, .deviceIndex = -1};
    BtrcGpuDevice* device = btrc_gpu_device_open(&request, &error);
    REQUIRE(device != NULL);
    BtrcGpuDeviceInfo info;
    btrc_gpu_device_info(device, &info);
    BtrcGpuShaderPayload paint = payload;
    paint.entry = "paint";
    BtrcGpuShaderDescriptor pixel = {
        .abi = BTRC_GPU_DRIVER_ABI, .stage = BTRC_GPU_STAGE_PIXEL, .name = "paint",
        .payloadCount = 1u, .payloads = &paint, .colorTargetCount = 1u, .interfaceHash = 2u,
    };
    float tint[] = {0.0f, 1.0f, 0.0f, 1.0f};
    BtrcGpuBindingDescriptor binding = {
        .kind = BTRC_GPU_BINDING_UNIFORM_BLOCK, .name = "tint", .access = BTRC_GPU_ACCESS_READ, .elementSize = sizeof tint,
    };
    BtrcGpuShaderDescriptor produce = {
        .abi = BTRC_GPU_DRIVER_ABI, .name = "produce", .payloadCount = 1u, .payloads = &payload,
        .bindingCount = 1u, .bindings = &binding, .uniformSize = sizeof tint, .interfaceHash = 2u,
        .workgroupSize = {1u, 1u, 1u},
    };
    BtrcGpuRenderPipelineDescriptor state = {
        .pixel = &pixel, .colorTargetCount = 1u, .colorFormats = {BTRC_GPU_FORMAT_RGBA8_UNORM},
        .blend = {BTRC_GPU_BLEND_NONE}, .cullMode = BTRC_GPU_CULL_NONE,
        .frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE, .sampleCount = 1u,
    };
    BtrcGpuRenderStages stages = {.version = BTRC_GPU_RENDER_STAGES_API, .size = sizeof stages};
#ifdef TEST_METAL_MESH
    produce.stage = BTRC_GPU_STAGE_MESH;
    stages.mesh = &produce;
    state.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    BtrcGpuRenderStageArguments args = {.base = {.shaders = {&produce, &pixel}, .uniforms = {tint, NULL}}};
    BtrcGpuShaderPayload launch = payload;
    launch.entry = "launch";
    BtrcGpuShaderDescriptor task = produce;
    if (object) {
        task.name = "launch";
        task.payloads = &launch;
        task.stage = BTRC_GPU_STAGE_OBJECT;
        stages.object = &task;
        payload.entry = "receive";
        produce.name = "receive";
        produce.bindingCount = 0u;
        produce.bindings = NULL;
        produce.uniformSize = 0u;
        args.base.uniforms[0] = NULL;
        args.extra = &task;
        args.uniforms = tint;
    }
#else
    BtrcGpuShaderPayload point = payload;
    point.entry = "point";
    BtrcGpuShaderDescriptor vertex = {
        .abi = BTRC_GPU_DRIVER_ABI, .stage = BTRC_GPU_STAGE_VERTEX, .name = "point",
        .payloadCount = 1u, .payloads = &point, .interfaceHash = 1u,
    };
    produce.stage = BTRC_GPU_STAGE_GEOMETRY;
    stages.geometry = &produce;
    stages.geometryInputHash = vertex.interfaceHash;
    state.vertex = &vertex;
    state.topology = BTRC_GPU_TOPOLOGY_POINT_LIST;
    BtrcGpuRenderStageArguments args = {.base = {.shaders = {&vertex, &pixel}}, .extra = &produce, .uniforms = tint};
#endif
    BtrcGpuPipeline* pipeline = btrc_gpu_render_pipeline_create_stages(device, &state, &stages, &error);
    if ((info.features & feature) == 0u) {
        REQUIRE(pipeline == NULL && error.status == BTRC_GPU_UNSUPPORTED);
        printf("INFO capability=unsupported on %s\n", info.name);
    } else {
        REQUIRE(pipeline != NULL);
        enum { SIDE = 8, BYTES = 4 * SIDE * SIDE };
        BtrcGpuTextureDescriptor target = {
            .dimension = BTRC_GPU_TEXTURE_2D, .format = BTRC_GPU_FORMAT_RGBA8_UNORM,
            .width = SIDE, .height = SIDE, .depthOrLayers = 1u, .mipLevels = 1u, .sampleCount = 1u,
            .usage = BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE,
        };
        BtrcGpuTexture* color = btrc_gpu_texture_create(device, &target, &error);
        REQUIRE(color != NULL);
        BtrcGpuBufferDescriptor readback = {
            .size = BYTES, .usage = BTRC_GPU_BUFFER_COPY_DESTINATION, .storage = BTRC_GPU_STORAGE_READBACK,
        };
        BtrcGpuBuffer* result = btrc_gpu_buffer_create(device, &readback, &error);
        REQUIRE(result != NULL);
        BtrcGpuBatch* batch = btrc_gpu_batch_begin(device, &error);
        REQUIRE(batch != NULL);
        BtrcGpuRenderPassDescriptor pass = {
            .colorCount = 1u, .colors = {{.texture = color, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP}},
        };
        REQUIRE(btrc_gpu_batch_render_begin(batch, &pass, &error));
#ifdef TEST_METAL_MESH
        const BtrcGpuArguments* packed = object ? btrc_gpu_render_stage_arguments(&args) : &args.base;
        REQUIRE(btrc_gpu_batch_draw_mesh(batch, pipeline, packed, 1u, 1u, 1u, &error));
#else
        REQUIRE(btrc_gpu_batch_draw(batch, pipeline, btrc_gpu_render_stage_arguments(&args), 1u, 1u, 0u, 0u, &error));
#endif
        btrc_gpu_batch_render_end(batch);
        BtrcGpuTextureRegion region = {.texture = color, .width = SIDE, .height = SIDE, .depth = 1u};
        BtrcGpuTexelLayout layout = {.bytesPerRow = SIDE * 4u, .rowsPerImage = SIDE};
        REQUIRE(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, result, &layout, &error));
        BtrcGpuFence* fence = btrc_gpu_batch_submit(batch, &error);
        REQUIRE(fence != NULL && btrc_gpu_fence_wait(fence, UINT64_C(10000000000), &error) == BTRC_GPU_FENCE_SIGNALED);
        const unsigned char* pixels = btrc_gpu_buffer_contents(result);
        REQUIRE(pixels != NULL);
        for (size_t offset = 0; offset < BYTES; offset += 4u) {
            const unsigned char expected[] = {0u, 255u, 0u, 255u};
            REQUIRE(memcmp(pixels + offset, expected, sizeof expected) == 0);
        }
        printf("INFO pixels=%d on %s\n", SIDE * SIDE, info.name);
        btrc_gpu_fence_destroy(fence);
        btrc_gpu_buffer_destroy(result);
        btrc_gpu_texture_destroy(color);
        btrc_gpu_pipeline_destroy(pipeline);
    }
    btrc_gpu_device_close(device);
#ifndef TEST_METAL_MESH
    free(code);
#endif
    puts("PASS render-stages");
    return 0;
}
