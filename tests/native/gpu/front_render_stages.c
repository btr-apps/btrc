/* Exercise the shared front with an ABI 5 driver and a stage-aware one.
 * Geometry variants differ only by their third specialization tuple. */
#include "front_test.h"

static unsigned geometryCompiles;
static unsigned meshDraws;
static uint64_t selected[2];

static BtrcGpuPipeline* compile_stages(BtrcGpuDevice* device, const BtrcGpuRenderPipelineDescriptor* descriptor,
    const BtrcGpuRenderStages* stages, BtrcGpuError* error) {
    BtrcGpuRenderPipelineDescriptor base = *descriptor;
    if (stages->geometry != NULL) {
        CHECK(geometryCompiles < 2u);
        CHECK(stages->geometry->specializationValues != NULL);
        if (geometryCompiles < 2u) { selected[geometryCompiles++] = stages->geometry->specializationValues[0]; }
    } else {
        CHECK(descriptor->vertex == NULL && stages->mesh != NULL);
        base.vertex = stages->mesh;
    }
    return btrc_gpu_fake_driver()->render_pipeline_create(device, &base, error);
}

static bool draw_mesh(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
    uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
    (void)error;
    CHECK(batch != NULL && pipeline != NULL);
    CHECK(x == 2u && y == 3u && z == 4u);
    CHECK(arguments->shaders[0]->stage == BTRC_GPU_STAGE_MESH);
    if (arguments->reserved != 0u) {
        const BtrcGpuRenderStageArguments* extended = (const BtrcGpuRenderStageArguments*)(const void*)arguments;
        CHECK(extended->extra->stage == BTRC_GPU_STAGE_OBJECT);
        CHECK(front_word(extended->uniforms, 0u) == 13u);
    }
    meshDraws++;
    return true;
}

static void group(BtrcGpuShaderDescriptor* shader) {
    shader->workgroupSize[0] = 1u;
    shader->workgroupSize[1] = 1u;
    shader->workgroupSize[2] = 1u;
}

int main(void) {
    uint32_t type = BTRC_GPU_SPECIALIZE_U32;
    BtrcGpuBindingDescriptor uniform = {
        .name = "color", .kind = BTRC_GPU_BINDING_UNIFORM_BLOCK, .access = BTRC_GPU_ACCESS_READ, .elementSize = 4u,
    };
    BtrcGpuShaderDescriptor vertex = front_shader(BTRC_GPU_STAGE_VERTEX, "vertex", NULL, 0u, 0u);
    BtrcGpuShaderDescriptor pixel = front_shader(BTRC_GPU_STAGE_PIXEL, "pixel", NULL, 0u, 0u);
    BtrcGpuShaderDescriptor geometry = front_shader(BTRC_GPU_STAGE_GEOMETRY, "geometry", &uniform, 1u, 4u);
    BtrcGpuShaderDescriptor mesh = front_shader(BTRC_GPU_STAGE_MESH, "mesh", NULL, 0u, 0u);
    BtrcGpuShaderDescriptor object = front_shader(BTRC_GPU_STAGE_OBJECT, "object", &uniform, 1u, 4u);
    vertex.interfaceHash = 11u;
    pixel.interfaceHash = geometry.interfaceHash = mesh.interfaceHash = 22u;
    geometry.specializationTypes = &type;
    geometry.specializationCount = 1u;
    group(&object);
    BtrcGpuRenderPipelineDescriptor state = {
        .vertex = &vertex, .pixel = &pixel, .colorTargetCount = 1u,
        .colorFormats = {BTRC_GPU_FORMAT_RGBA8_UNORM}, .blend = {BTRC_GPU_BLEND_NONE},
        .topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST, .cullMode = BTRC_GPU_CULL_NONE,
        .frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE, .sampleCount = 1u,
    };
    BtrcGpuRenderStages stages = {
        .version = BTRC_GPU_RENDER_STAGES_API, .size = sizeof stages,
        .geometry = &geometry, .geometryInputHash = vertex.interfaceHash,
    };
    btrc_gpu_fake_install();
    BtrcGpuDevice* device = front_open_device();
#define CREATE btrc_gpu_render_pipeline_create_stages(device, &state, &stages, &error_)
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, CREATE, "GEOMETRY");
    stages.size--;
    REJECTED(CREATE, "incompatible");
    stages.size++;
    stages.version++;
    REJECTED(CREATE, "incompatible");
    stages.version--;
    stages.object = &object;
    REJECTED(CREATE, "optional object");
    stages.object = NULL;
    stages.mesh = &mesh;
    REJECTED(CREATE, "vertex + geometry");
    stages.geometry = NULL;
    stages.geometryInputHash = 0u;
    REJECTED(CREATE, "vertex + geometry");
    state.vertex = NULL;
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, CREATE, "MESH");
    btrc_gpu_device_close(device);

    BtrcGpuRenderStageDriver driver = {
        .base = *btrc_gpu_fake_driver(), .size = sizeof driver, .version = BTRC_GPU_RENDER_STAGES_API,
        .create = compile_stages, .draw_mesh = draw_mesh,
    };
    const BtrcGpuDriver* drivers[] = {&driver.base};
    btrc_gpu_override_backends(drivers, 1u);
    btrc_gpu_fake_set_features(BTRC_GPU_FEATURE_RENDER | BTRC_GPU_FEATURE_GEOMETRY | BTRC_GPU_FEATURE_MESH);
    device = front_open_device();
    driver.size--;
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, CREATE, "extension");
    driver.size++;
    REJECTED(CREATE, "threadgroup");
    group(&mesh);
    BtrcGpuTexture* color = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM,
        4u, 4u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuRenderPassDescriptor pass = {
        .colorCount = 1u, .colors = {{.texture = color, .load = BTRC_GPU_LOAD_CLEAR, .store = BTRC_GPU_STORE_KEEP}},
    };
    BtrcGpuBatch* batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    BtrcGpuPipeline* meshOnly = NULL;
    ACCEPTED((meshOnly = CREATE) != NULL);
    BtrcGpuArguments args = front_arguments(&mesh, &pixel, NULL, NULL, NULL, 0u);
    REJECTED(btrc_gpu_batch_draw(batch, meshOnly, &args, 3u, 1u, 0u, 0u, &error_), "mesh draws");
    ACCEPTED(btrc_gpu_batch_draw_mesh(batch, meshOnly, &args, 2u, 3u, 4u, &error_));
    stages.object = &object;
    BtrcGpuPipeline* withObject = NULL;
    ACCEPTED((withObject = CREATE) != NULL);
    REJECTED(btrc_gpu_batch_draw_mesh(batch, withObject, &args, 2u, 3u, 4u, &error_), "sized");
    uint32_t word = 13u;
    BtrcGpuRenderStageArguments extended = {.base = args, .extra = &object, .uniforms = &word};
    const BtrcGpuArguments* packed = btrc_gpu_render_stage_arguments(&extended);
    ACCEPTED(btrc_gpu_batch_draw_mesh(batch, withObject, packed, 2u, 3u, 4u, &error_));
    CHECK(meshDraws == 2u);

    state.vertex = &vertex;
    stages.mesh = NULL;
    stages.object = NULL;
    stages.geometry = &geometry;
    REJECTED(CREATE, "does not consume");
    stages.geometryInputHash = vertex.interfaceHash;
    geometry.interfaceHash++;
    REJECTED(CREATE, "interface struct geometry");
    geometry.interfaceHash--;
    BtrcGpuPipeline* withGeometry = NULL;
    ACCEPTED((withGeometry = CREATE) != NULL);
    extended.base.shaders[0] = &vertex;
#define DRAW btrc_gpu_batch_draw(batch, withGeometry, packed, 3u, 1u, 0u, 0u, &error_)
    REJECTED(DRAW, "extra stage");
    extended.extra = &geometry;
    REJECTED(DRAW, "specialization values");
    uint64_t spec = 7u;
    extended.specializationCount = 1u;
    extended.specializationValues = &spec;
    extended.uniforms = NULL;
    REJECTED(DRAW, "uniform block");
    extended.uniforms = &word;
    ACCEPTED(DRAW);
    spec = 9u;
    ACCEPTED(DRAW);
    spec = 7u;
    ACCEPTED(DRAW);
    CHECK(geometryCompiles == 2u && selected[0] == 7u && selected[1] == 9u);
    btrc_gpu_batch_render_end(batch);
    CHECK(front_run_batch(batch));
    btrc_gpu_pipeline_destroy(withGeometry);
    btrc_gpu_pipeline_destroy(withObject);
    btrc_gpu_pipeline_destroy(meshOnly);
    btrc_gpu_texture_destroy(color);
    btrc_gpu_device_close(device);
    return front_finish("front_render_stages");
}
