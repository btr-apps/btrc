/* Textures, samplers, render passes, draws and surfaces through the front:
 * what it rejects, what it forwards, and how a surface frame lives. */
#include "front_test.h"
#include <math.h>

static void test_textures_and_samplers(BtrcGpuDevice* device) {
    BtrcGpuTextureDescriptor descriptor = front_texture_descriptor(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 64u, 32u, 1u, BTRC_GPU_TEXTURE_SAMPLED);
    BtrcGpuTextureDescriptor bad;
    BtrcGpuSamplerDescriptor sampler = {BTRC_GPU_FILTER_LINEAR, BTRC_GPU_FILTER_LINEAR, BTRC_GPU_FILTER_NEAREST, BTRC_GPU_ADDRESS_REPEAT, BTRC_GPU_ADDRESS_REPEAT, BTRC_GPU_ADDRESS_REPEAT, 1u, 0u};
    BtrcGpuSamplerDescriptor badSampler;
    BtrcGpuTexture* texture = NULL;
    BtrcGpuSampler* made = NULL;
#define REJECT_TEXTURE(change, text) \
    bad = descriptor; \
    change; \
    REJECTED(btrc_gpu_texture_create(device, &bad, &error_) != NULL, text)
    REJECT_TEXTURE(bad.width = 0u, "test texture");
    REJECT_TEXTURE(bad.width = 16385u, "between 1 and 16384");
    REJECT_TEXTURE(bad.format = BTRC_GPU_FORMAT_UNDEFINED, "format 0");
    REJECT_TEXTURE(bad.dimension = 9u, "dimension 9");
    REJECT_TEXTURE(bad.depthOrLayers = 2u, "layers or slices");
    REJECT_TEXTURE(bad.mipLevels = 8u, "allows 1 to 7");
    REJECT_TEXTURE(bad.mipLevels = 0u, "mip levels");
    REJECT_TEXTURE(bad.usage = 0u, "usage");
    REJECT_TEXTURE(bad.usage = 1u << 7, "usage");
    REJECT_TEXTURE(bad.sampleCount = 3u, "samples");
    REJECT_TEXTURE(bad.sampleCount = 4u, "multisampled");
    REJECT_TEXTURE((bad.format = BTRC_GPU_FORMAT_DEPTH32_FLOAT, bad.usage = BTRC_GPU_TEXTURE_STORAGE), "depth GPU texture");
    REJECT_TEXTURE((bad.dimension = BTRC_GPU_TEXTURE_2D_ARRAY, bad.depthOrLayers = 4096u), "layers or slices");
    REJECT_TEXTURE((bad.dimension = BTRC_GPU_TEXTURE_3D, bad.width = 4096u), "between 1 and 2048");
#undef REJECT_TEXTURE
    REJECTED(btrc_gpu_texture_create(device, NULL, &error_) != NULL, "descriptor");
    descriptor.mipLevels = 7u;
    ACCEPTED((texture = btrc_gpu_texture_create(device, &descriptor, &error_)) != NULL);
    btrc_gpu_texture_destroy(texture);

    badSampler = sampler;
    badSampler.magFilter = 3u;
    REJECTED(btrc_gpu_sampler_create(device, &badSampler, &error_) != NULL, "filter");
    badSampler = sampler;
    badSampler.addressW = 0u;
    REJECTED(btrc_gpu_sampler_create(device, &badSampler, &error_) != NULL, "address mode");
    badSampler = sampler;
    badSampler.maxAnisotropy = 0u;
    REJECTED(btrc_gpu_sampler_create(device, &badSampler, &error_) != NULL, "anisotropy");
    ACCEPTED((made = btrc_gpu_sampler_create(device, &sampler, &error_)) != NULL);
    btrc_gpu_sampler_destroy(made);
    btrc_gpu_sampler_destroy(NULL);
    printf("PASS textures and samplers\n");
}

static BtrcGpuRenderPassDescriptor pass_on(BtrcGpuTexture* color, BtrcGpuTexture* depth) {
    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    if (color != NULL) {
        pass.colorCount = 1u;
        pass.colors[0].texture = color;
        pass.colors[0].load = BTRC_GPU_LOAD_CLEAR;
        pass.colors[0].store = BTRC_GPU_STORE_KEEP;
    }
    if (depth != NULL) {
        pass.depthStencil.texture = depth;
        pass.depthStencil.depthLoad = BTRC_GPU_LOAD_CLEAR;
        pass.depthStencil.depthStore = BTRC_GPU_STORE_DISCARD;
        pass.depthStencil.stencilLoad = BTRC_GPU_LOAD_DISCARD;
        pass.depthStencil.stencilStore = BTRC_GPU_STORE_DISCARD;
        pass.depthStencil.clearDepth = 1.0f;
    }
    return pass;
}

static void test_render_passes(BtrcGpuDevice* device) {
    uint32_t target = BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE;
    BtrcGpuTexture* color = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 1u, target);
    BtrcGpuTexture* bgra = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_BGRA8_UNORM, 4u, 4u, 1u, target);
    BtrcGpuTexture* larger = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, target);
    BtrcGpuTexture* layers = front_new_texture(device, BTRC_GPU_TEXTURE_2D_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 3u, target);
    BtrcGpuTexture* depth = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT, 4u, 4u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* sampled = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 1u, BTRC_GPU_TEXTURE_SAMPLED);
    BtrcGpuTextureDescriptor multisampled = front_texture_descriptor(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* msaa;
    BtrcGpuBuffer* readback = front_new_buffer(device, 4u * 4u * 4u * 2u, 0u, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch = front_new_batch(device);
    BtrcGpuRenderPassDescriptor pass;
    BtrcGpuTextureRegion region;
    BtrcGpuTexelLayout layout = {0u, 16u, 4u};
    BtrcGpuError error;
    unsigned char* pixels;
    multisampled.sampleCount = 4u;
    msaa = btrc_gpu_texture_create(device, &multisampled, &error);
    CHECK(msaa != NULL);

    pass = pass_on(NULL, NULL);
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "at least one attachment");
    pass = pass_on(sampled, NULL);
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "must be a render target");
    pass = pass_on(depth, NULL);
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "color attachment");
    pass = pass_on(color, color);
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "depth attachment");
    pass = pass_on(layers, NULL);
    pass.colors[0].layer = 3u;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "layer 3");
    pass = pass_on(color, NULL);
    pass.colors[0].mipLevel = 1u;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "mip level 1");
    pass = pass_on(color, NULL);
    pass.colors[0].load = 0u;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "load or store action");
    pass = pass_on(color, NULL);
    pass.colorCount = 2u;
    pass.colors[1] = pass.colors[0];
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "one texture twice");
    pass.colors[1].texture = larger;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "differ in size or sample count");
    pass.colors[1].texture = msaa;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "differ in size or sample count");
    pass.colorCount = 9u;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "at most 8 colors");
    /* A resolve target is the single-sample twin of a multisampled one. */
    pass = pass_on(color, NULL);
    pass.colors[0].resolve = bgra;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "single-sample twin");
    pass = pass_on(msaa, NULL);
    pass.colors[0].resolve = bgra;
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "single-sample twin");
    pass.colors[0].resolve = color;
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    btrc_gpu_batch_render_end(batch);

    /* Two color targets and depth; the clears are visible after the batch. */
    pass = pass_on(color, depth);
    pass.colorCount = 2u;
    pass.colors[0].clear[0] = 1.0f;
    pass.colors[0].clear[3] = 1.0f;
    pass.colors[1] = pass.colors[0];
    pass.colors[1].texture = bgra;
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    btrc_gpu_batch_render_end(batch);
    /* Ending a pass twice is harmless. */
    btrc_gpu_batch_render_end(batch);
    CHECK(btrc_gpu_fake_call_count("batch_render_end") == 2u);
    memset(&region, 0, sizeof region);
    region.texture = color;
    region.width = 4u;
    region.height = 4u;
    region.depth = 1u;
    ACCEPTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, readback, &layout, &error_));
    region.texture = bgra;
    layout.offset = 64u;
    ACCEPTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, readback, &layout, &error_));
    CHECK(front_run_batch(batch));
    pixels = (unsigned char*)btrc_gpu_buffer_contents(readback);
    /* Red, as RGBA and as BGRA. */
    CHECK(pixels[0] == 255u && pixels[1] == 0u && pixels[2] == 0u && pixels[3] == 255u);
    CHECK(pixels[64] == 0u && pixels[66] == 255u && pixels[67] == 255u && pixels[127] == 255u);

    /* A batch submitted with its pass open fails, and is consumed. */
    batch = front_new_batch(device);
    pass = pass_on(color, NULL);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_batch_submit(batch, &error) == NULL);
    CHECK(error.status == BTRC_GPU_INVALID_ARGUMENT && strstr(error.message, "still open") != NULL);
    CHECK(btrc_gpu_fake_call_count("batch_discard") == 1u);

    btrc_gpu_buffer_destroy(readback);
    btrc_gpu_texture_destroy(color);
    btrc_gpu_texture_destroy(bgra);
    btrc_gpu_texture_destroy(larger);
    btrc_gpu_texture_destroy(layers);
    btrc_gpu_texture_destroy(depth);
    btrc_gpu_texture_destroy(sampled);
    btrc_gpu_texture_destroy(msaa);
    printf("PASS render passes\n");
}

/* A vertex stage with a uniform block, one vertex buffer and a buffer whose
 * length it reads; a pixel stage that samples a texture. */
typedef struct Corner {
    float position[4];
} Corner;

static const BtrcGpuBindingDescriptor vertex_bindings[] = {
    {"uniforms", 0u, BTRC_GPU_BINDING_UNIFORM_BLOCK, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 16u},
    {"instances", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, 0u, 8u},
};

static const BtrcGpuBindingDescriptor pixel_bindings[] = {
    {"atlas", 0u, BTRC_GPU_BINDING_SAMPLED_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
};

static const BtrcGpuVertexAttribute attributes[] = {{"position", 0u, BTRC_GPU_VERTEX_FLOAT4, 0u, 0u}};
static const BtrcGpuVertexBufferLayout vertex_buffers[] = {{sizeof(Corner), BTRC_GPU_STEP_VERTEX}};

static void test_draws(BtrcGpuDevice* device) {
    static BtrcGpuShaderDescriptor vertex;
    static BtrcGpuShaderDescriptor pixel;
    BtrcGpuTexture* target = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 64u, 32u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* atlas = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, BTRC_GPU_TEXTURE_SAMPLED);
    BtrcGpuBuffer* instances = front_new_buffer(device, 80u, BTRC_GPU_BUFFER_STORAGE, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* corners = front_new_buffer(device, 6u * sizeof(Corner), BTRC_GPU_BUFFER_VERTEX, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* indices = front_new_buffer(device, 12u, BTRC_GPU_BUFFER_INDEX, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuBuffer* draws = front_new_buffer(device, 80u, BTRC_GPU_BUFFER_INDIRECT, BTRC_GPU_STORAGE_SHARED);
    BtrcGpuRenderPipelineDescriptor state;
    BtrcGpuPipeline* pipeline = NULL;
    BtrcGpuRenderPassDescriptor pass = pass_on(target, NULL);
    BtrcGpuBoundResource resources[2];
    unsigned char uniforms[16];
    BtrcGpuArguments arguments;
    BtrcGpuBatch* batch = front_new_batch(device);
    BtrcGpuError error;
    vertex = front_shader(BTRC_GPU_STAGE_VERTEX, "place", vertex_bindings, 2u, 16u);
    pixel = front_shader(BTRC_GPU_STAGE_PIXEL, "shade", pixel_bindings, 1u, 0u);
    static const uint32_t type[] = {BTRC_GPU_SPECIALIZE_U32};
    uint64_t vertexValue = 3u, pixelValue = 5u;
    uint32_t variants = btrc_gpu_fake_call_count("render_pipeline_create");
    vertex.specializationTypes = pixel.specializationTypes = type;
    vertex.specializationCount = pixel.specializationCount = 1u;
    vertex.attributes = attributes;
    vertex.attributeCount = 1u;
    vertex.vertexBuffers = vertex_buffers;
    vertex.vertexBufferCount = 1u;
    memset(&state, 0, sizeof state);
    state.vertex = &vertex;
    state.pixel = &pixel;
    state.colorTargetCount = 1u;
    state.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    state.blend[0] = BTRC_GPU_BLEND_PREMULTIPLIED;
    state.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    state.cullMode = BTRC_GPU_CULL_BACK;
    state.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    state.sampleCount = 1u;
    ACCEPTED((pipeline = btrc_gpu_render_pipeline_create(device, &state, &error_)) != NULL);
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == variants);
    memset(uniforms, 0xEE, sizeof uniforms);
    resources[0] = front_bound_buffer(1u, BTRC_GPU_STAGE_VERTEX, instances);
    resources[1] = front_bound_texture(0u, BTRC_GPU_STAGE_PIXEL, atlas);
    arguments = front_arguments(&vertex, &pixel, uniforms, NULL, resources, 2u);
    arguments.specializationCount[0] = arguments.specializationCount[1] = 1u;
    arguments.specializationValues[0] = &vertexValue;
    arguments.specializationValues[1] = &pixelValue;

    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    /* Every vertex buffer the vertex shader reads must be set. */
    REJECTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_), "'place' reads 1 vertex buffers");
    btrc_gpu_batch_set_vertex_buffer(batch, 0u, corners, 0u);
    REJECTED(btrc_gpu_batch_draw_indexed(batch, pipeline, &arguments, 6u, 1u, 0u, 0, 0u, &error_), "without an index buffer");
    btrc_gpu_batch_set_index_buffer(batch, indices, BTRC_GPU_INDEX_UINT16, 0u);
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, 64.0f, 32.0f, 0.0f, 1.0f);
    btrc_gpu_batch_set_scissor(batch, 8u, 8u, 16u, 16u);
    btrc_gpu_batch_set_stencil_reference(batch, 3u);
    btrc_gpu_batch_set_stencil_reference_separate(batch, 5u, 9u);
    CHECK(strstr(btrc_gpu_fake_log(), "batch_set_stencil_reference_separate front=5 back=9") != NULL);
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 10u, 0u, 0u, &error_));
    /* The vertex stage's length word is written like a compute stage's, and
     * a draw has no dispatch header. */
    CHECK(front_word(uniforms, 0u) == 10u && uniforms[4] == 0xEE);
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == variants + 1u);
    pixelValue = 7u;
    ACCEPTED(btrc_gpu_batch_draw_indexed(batch, pipeline, &arguments, 6u, 1u, 0u, 0, 0u, &error_));
    vertexValue = 5u;
    ACCEPTED(btrc_gpu_batch_draw_indirect(batch, pipeline, &arguments, draws, 0u, 4u, 20u, true, &error_));
    vertexValue = 3u; pixelValue = 5u;
    ACCEPTED(btrc_gpu_batch_draw_indirect(batch, pipeline, &arguments, draws, 16u, 4u, 16u, false, &error_));
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == variants + 3u);
    REJECTED(btrc_gpu_batch_draw_indirect(batch, pipeline, &arguments, draws, 0u, 5u, 20u, true, &error_), "do not fit");
    REJECTED(btrc_gpu_batch_draw_indirect(batch, pipeline, &arguments, draws, 0u, 1u, 12u, false, &error_), "do not fit");
    REJECTED(btrc_gpu_batch_draw_indirect(batch, pipeline, &arguments, corners, 0u, 1u, 16u, false, &error_), "indirect usage");
    /* A draw of nothing is checked and dropped. */
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 0u, 1u, 0u, 0u, &error_));
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 0u, 0u, 0u, &error_));
    CHECK(btrc_gpu_fake_call_count("batch_draw") == 1u && btrc_gpu_fake_call_count("batch_draw_indexed") == 1u && btrc_gpu_fake_call_count("batch_draw_indirect") == 2u);
    CHECK(btrc_gpu_fake_call_count("batch_set_viewport") == 1u && btrc_gpu_fake_call_count("batch_set_scissor") == 1u && btrc_gpu_fake_call_count("batch_set_stencil_reference") == 1u);
    /* A draw's resources are checked like a dispatch's. */
    arguments.resourceCount = 1u;
    REJECTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_), "nothing is bound to parameter 'atlas'");
    arguments.resourceCount = 2u;
    REJECTED(btrc_gpu_batch_draw(batch, NULL, &arguments, 6u, 1u, 0u, 0u, &error_), "render pipeline");
    btrc_gpu_batch_render_end(batch);

    /* A new pass forgets the buffers of the last one. */
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    REJECTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_), "vertex buffers");
    /* Oversized viewports (including negative origins, equal/reversed depths,
     * zero width, and negative height for Y-flip) are accepted, and oversized
     * scissors are clamped to the pass bounds rather than rejected. */
    btrc_gpu_batch_set_vertex_buffer(batch, 0u, corners, 0u);
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, 256.0f, 256.0f, 0.0f, 0.0f);
    btrc_gpu_batch_set_viewport(batch, -16.0f, -8.0f, 128.0f, 64.0f, 1.0f, 0.0f);
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, 0.0f, 32.0f, 0.0f, 1.0f);
    btrc_gpu_batch_set_viewport(batch, 0.0f, 32.0f, 64.0f, -32.0f, 0.0f, 1.0f);
    CHECK(btrc_gpu_fake_call_count("batch_set_viewport") == 5u);
    btrc_gpu_batch_set_scissor(batch, 60u, 0u, 16u, 16u);
    CHECK(strstr(btrc_gpu_fake_log(), "batch_set_scissor x=60 y=0 width=4 height=16") != NULL);
    btrc_gpu_batch_set_scissor(batch, 100u, 0u, 16u, 16u);
    CHECK(strstr(btrc_gpu_fake_log(), "batch_set_scissor x=0 y=0 width=0 height=0") != NULL);
    btrc_gpu_batch_set_scissor(batch, 10u, 8u, UINT32_MAX, UINT32_MAX);
    CHECK(strstr(btrc_gpu_fake_log(), "batch_set_scissor x=10 y=8 width=54 height=24") != NULL);
    CHECK(btrc_gpu_fake_call_count("batch_set_scissor") == 4u);
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_));
    /* A rejected setter is reported by the next draw and by submit. */
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, 64.0f, 32.0f, 0.0f, 1.5f);
    CHECK(btrc_gpu_fake_call_count("batch_set_viewport") == 5u);
    REJECTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_), "viewport");
    btrc_gpu_batch_render_end(batch);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_batch_submit(batch, &error) == NULL);
    CHECK(error.status == BTRC_GPU_INVALID_ARGUMENT && strstr(error.message, "viewport") != NULL);

    /* Calling separate stencil reference outside a render pass defers an error. */
    batch = front_new_batch(device);
    btrc_gpu_batch_set_stencil_reference_separate(batch, 1u, 2u);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_batch_submit(batch, &error) == NULL && strstr(error.message, "outside a render pass") != NULL);

    batch = front_new_batch(device);
    btrc_gpu_batch_set_scissor(batch, 0u, 0u, 1u, 1u);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_batch_submit(batch, &error) == NULL && strstr(error.message, "outside a render pass") != NULL);

    batch = front_new_batch(device);
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, 1.0f, 1.0f, 0.0f, 1.0f);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_batch_submit(batch, &error) == NULL && strstr(error.message, "outside a render pass") != NULL);
    batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    btrc_gpu_batch_set_viewport(batch, 0.0f, 0.0f, -1.0f, 32.0f, 0.0f, 1.0f);
    btrc_gpu_batch_set_viewport(batch, NAN, 0.0f, 64.0f, 32.0f, 0.0f, 1.0f);
    btrc_gpu_batch_set_viewport(batch, 0.0f, INFINITY, 64.0f, 32.0f, 0.0f, 1.0f);
    btrc_gpu_batch_set_vertex_buffer(batch, 8u, corners, 0u);
    btrc_gpu_batch_set_index_buffer(batch, corners, BTRC_GPU_INDEX_UINT32, 0u);
    REJECTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 6u, 1u, 0u, 0u, &error_), "viewport");
    btrc_gpu_batch_discard(batch);
    CHECK(btrc_gpu_fake_call_count("batch_set_viewport") == 5u && btrc_gpu_fake_call_count("batch_set_vertex_buffer") == 2u && btrc_gpu_fake_call_count("batch_set_index_buffer") == 1u);

    btrc_gpu_pipeline_destroy(pipeline);
    btrc_gpu_pipeline_destroy(NULL);
    btrc_gpu_buffer_destroy(draws);
    btrc_gpu_buffer_destroy(indices);
    btrc_gpu_buffer_destroy(corners);
    btrc_gpu_buffer_destroy(instances);
    btrc_gpu_texture_destroy(atlas);
    btrc_gpu_texture_destroy(target);
    printf("PASS draws\n");
}

static void test_surfaces(BtrcGpuDevice* device) {
    int window = 0;
    BtrcGpuSurfaceSource source = {BTRC_GPU_SURFACE_METAL_LAYER, 0u, &window, NULL};
    BtrcGpuSurfaceSource empty = {BTRC_GPU_SURFACE_WAYLAND, 0u, NULL, NULL};
    BtrcGpuSurfaceConfiguration configuration = {320u, 200u, BTRC_GPU_FORMAT_UNDEFINED, BTRC_GPU_PRESENT_VSYNC, false, false, false, BTRC_GPU_COLOR_SPACE_DEFAULT};
    BtrcGpuSurfaceConfiguration bad;
    BtrcGpuSurface* surface = NULL;
    BtrcGpuSurfaceFrame frame;
    BtrcGpuSurfaceFrame next;
    BtrcGpuTextureDescriptor described;
    BtrcGpuRenderPassDescriptor pass;
    BtrcGpuTextureRegion region;
    BtrcGpuTexelLayout layout = {0u, 320u * 4u, 200u};
    BtrcGpuBuffer* readback = front_new_buffer(device, 320u * 200u * 4u, 0u, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch;
    memset(&frame, 0, sizeof frame);
    memset(&next, 0, sizeof next);
    REJECTED(btrc_gpu_surface_create(device, &empty, &error_) != NULL, "native object");
    REJECTED(btrc_gpu_surface_create(device, NULL, &error_) != NULL, "surface source");
    ACCEPTED((surface = btrc_gpu_surface_create(device, &source, &error_)) != NULL);
    REJECTED(btrc_gpu_surface_acquire(surface, &frame, &error_), "not configured");
    bad = configuration;
    bad.width = 0u;
    REJECTED(btrc_gpu_surface_configure(surface, &bad, &error_), "0 x 200");
    bad = configuration;
    bad.format = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    REJECTED(btrc_gpu_surface_configure(surface, &bad, &error_), "format 17");
    bad = configuration;
    bad.presentMode = 0u;
    REJECTED(btrc_gpu_surface_configure(surface, &bad, &error_), "present mode 0");
    ACCEPTED(btrc_gpu_surface_configure(surface, &configuration, &error_));

    /* The frame is an ordinary render target of the surface's size. */
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    CHECK(frame.texture != NULL && frame.width == 320u && frame.height == 200u && frame.format == BTRC_GPU_FORMAT_BGRA8_UNORM);
    btrc_gpu_texture_describe(frame.texture, &described);
    CHECK(described.width == 320u && described.format == BTRC_GPU_FORMAT_BGRA8_UNORM && described.usage == BTRC_GPU_TEXTURE_RENDER_TARGET);
    REJECTED(btrc_gpu_surface_acquire(surface, &next, &error_), "neither presented nor discarded");
    batch = front_new_batch(device);
    pass = pass_on(frame.texture, NULL);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    REJECTED(btrc_gpu_batch_present(batch, surface, &error_), "inside a render pass");
    btrc_gpu_batch_render_end(batch);
    /* Not configured as readable, so the frame is not a copy source. */
    memset(&region, 0, sizeof region);
    region.texture = frame.texture;
    region.width = 320u;
    region.height = 200u;
    region.depth = 1u;
    REJECTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, readback, &layout, &error_), "copy-source usage");
    ACCEPTED(btrc_gpu_batch_present(batch, surface, &error_));
    /* Presenting ends the frame: it cannot be named again or presented twice. */
    REJECTED(btrc_gpu_batch_render_begin(batch, &pass, &error_), "already presented");
    REJECTED(btrc_gpu_batch_present(batch, surface, &error_), "no acquired frame");
    CHECK(front_run_batch(batch));
    /* Destroying a frame's texture is the surface's business. */
    btrc_gpu_texture_destroy(frame.texture);

    /* A readable configuration makes the next frame a copy source. */
    configuration.readable = true;
    configuration.extendedRange = true;
    ACCEPTED(btrc_gpu_surface_configure(surface, &configuration, &error_));
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    CHECK(frame.format == BTRC_GPU_FORMAT_RGBA16_FLOAT && frame.extendedRange);
    btrc_gpu_texture_describe(frame.texture, &described);
    CHECK(described.usage == (BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE));
    /* A frame that is not presented goes back to the backend once. */
    btrc_gpu_surface_discard(surface);
    btrc_gpu_surface_discard(surface);
    CHECK(btrc_gpu_fake_call_count("surface_discard") == 1u);
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    /* Reconfiguring, like destroying, gives back an outstanding frame. */
    ACCEPTED(btrc_gpu_surface_configure(surface, &configuration, &error_));
    CHECK(btrc_gpu_fake_call_count("surface_discard") == 2u);
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    btrc_gpu_surface_destroy(surface);
    CHECK(btrc_gpu_fake_call_count("surface_discard") == 3u && btrc_gpu_fake_call_count("surface_destroy") == 1u);
    btrc_gpu_surface_destroy(NULL);
    btrc_gpu_buffer_destroy(readback);
    printf("PASS surfaces\n");
}

/* Color spaces: the front validates the space and bounds the capability
 * mask; whether the display presents a space is the backend's answer. */
static void test_surface_color_spaces(BtrcGpuDevice* device) {
    int window = 0;
    BtrcGpuSurfaceSource source = {BTRC_GPU_SURFACE_METAL_LAYER, 0u, &window, NULL};
    BtrcGpuSurfaceConfiguration configuration = {320u, 200u, BTRC_GPU_FORMAT_UNDEFINED, BTRC_GPU_PRESENT_VSYNC, false, false, false, BTRC_GPU_COLOR_SPACE_DEFAULT};
    BtrcGpuSurfaceConfiguration bad;
    BtrcGpuSurfaceCapabilities capabilities;
    BtrcGpuSurfaceFrame frame;
    BtrcGpuError refused;
    BtrcGpuSurface* surface = NULL;
    const uint32_t standard = (1u << BTRC_GPU_COLOR_SPACE_DEFAULT) | (1u << BTRC_GPU_COLOR_SPACE_SRGB);
    memset(&frame, 0, sizeof frame);
    memset(&capabilities, 0, sizeof capabilities);
    ACCEPTED((surface = btrc_gpu_surface_create(device, &source, &error_)) != NULL);
    bad = configuration;
    bad.colorSpace = BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16 + 1u;
    REJECTED(btrc_gpu_surface_configure(surface, &bad, &error_), "color space 5");
    /* A named space selects the range by itself. */
    bad = configuration;
    bad.colorSpace = BTRC_GPU_COLOR_SPACE_SRGB;
    bad.extendedRange = true;
    REJECTED(btrc_gpu_surface_configure(surface, &bad, &error_), "color space alone");

    /* The mask always holds DEFAULT and SRGB, whatever the backend says, and
     * never a bit past the last color space. */
    REJECTED(btrc_gpu_surface_capabilities(surface, NULL, &error_), "a record");
    REJECTED(btrc_gpu_surface_capabilities(NULL, &capabilities, &error_), "the surface");
    btrc_gpu_fake_set_color_spaces(0u);
    ACCEPTED(btrc_gpu_surface_capabilities(surface, &capabilities, &error_));
    CHECK(capabilities.colorSpaces == standard);
    btrc_gpu_fake_set_color_spaces(0xffffffffu);
    ACCEPTED(btrc_gpu_surface_capabilities(surface, &capabilities, &error_));
    CHECK(capabilities.colorSpaces == (1u << (BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16 + 1u)) - 1u);

    /* A space the display lacks is refused by the backend; one it has
     * reaches the frame with the format the space implies. */
    btrc_gpu_fake_set_color_spaces(standard | (1u << BTRC_GPU_COLOR_SPACE_DISPLAY_P3));
    bad = configuration;
    bad.colorSpace = BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16;
    memset(&refused, 0, sizeof refused);
    CHECK(!btrc_gpu_surface_configure(surface, &bad, &refused) && refused.status == BTRC_GPU_UNSUPPORTED);
    bad.colorSpace = BTRC_GPU_COLOR_SPACE_DISPLAY_P3;
    ACCEPTED(btrc_gpu_surface_configure(surface, &bad, &error_));
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    CHECK(frame.colorSpace == BTRC_GPU_COLOR_SPACE_DISPLAY_P3 && frame.format == BTRC_GPU_FORMAT_BGRA8_UNORM && !frame.extendedRange);
    btrc_gpu_fake_set_color_spaces(standard | (1u << BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16));
    bad.colorSpace = BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16;
    ACCEPTED(btrc_gpu_surface_configure(surface, &bad, &error_));
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    CHECK(frame.colorSpace == BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16 && frame.format == BTRC_GPU_FORMAT_RGBA16_FLOAT && frame.extendedRange);
    /* The unnamed space keeps the frame a surface always had. */
    ACCEPTED(btrc_gpu_surface_configure(surface, &configuration, &error_));
    ACCEPTED(btrc_gpu_surface_acquire(surface, &frame, &error_));
    CHECK(frame.colorSpace == BTRC_GPU_COLOR_SPACE_DEFAULT && frame.format == BTRC_GPU_FORMAT_BGRA8_UNORM && !frame.extendedRange);
    btrc_gpu_surface_destroy(surface);
    printf("PASS surface color spaces\n");
}

/* A6 retry regression: rejecting the zero specialization tuple does not poison
 * the cache; a nonzero draw succeeds, and a later zero draw retries and installs
 * exactly one more variant. */
static void test_specialization_retry(BtrcGpuDevice* device) {
    static const BtrcGpuBindingDescriptor spec_bindings[] = {
        {"uniforms", 0u, BTRC_GPU_BINDING_UNIFORM_BLOCK, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 16u},
    };
    static const uint32_t spec_type[] = {BTRC_GPU_SPECIALIZE_U32};
    static BtrcGpuShaderDescriptor vertex;
    static BtrcGpuShaderDescriptor pixel;
    uint64_t zero = 0u, nonzero_v = 3u, nonzero_p = 5u;
    unsigned char uniforms[16];
    BtrcGpuTexture* target = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 4u, 4u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuRenderPassDescriptor pass = pass_on(target, NULL);
    BtrcGpuRenderPipelineDescriptor state;
    BtrcGpuArguments arguments;
    BtrcGpuPipeline* pipeline = NULL;
    BtrcGpuBatch* batch = front_new_batch(device);
    uint32_t creates = btrc_gpu_fake_call_count("render_pipeline_create");
    vertex = front_shader(BTRC_GPU_STAGE_VERTEX, "spec_v", spec_bindings, 1u, 16u);
    pixel = front_shader(BTRC_GPU_STAGE_PIXEL, "spec_p", spec_bindings, 1u, 16u);
    vertex.specializationTypes = pixel.specializationTypes = spec_type;
    vertex.specializationCount = pixel.specializationCount = 1u;
    memset(uniforms, 0, sizeof uniforms);
    memset(&state, 0, sizeof state);
    state.vertex = &vertex;
    state.pixel = &pixel;
    state.colorTargetCount = 1u;
    state.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    state.blend[0] = BTRC_GPU_BLEND_PREMULTIPLIED;
    state.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    state.cullMode = BTRC_GPU_CULL_BACK;
    state.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    state.sampleCount = 1u;
    ACCEPTED((pipeline = btrc_gpu_render_pipeline_create(device, &state, &error_)) != NULL);
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    arguments = front_arguments(&vertex, &pixel, uniforms, uniforms, NULL, 0u);
    arguments.specializationCount[0] = arguments.specializationCount[1] = 1u;
    arguments.specializationValues[0] = &zero;
    arguments.specializationValues[1] = &zero;
    btrc_gpu_fake_set_reject_zero_specialization(true);
    { BtrcGpuError retry_err = {0}; CHECK(!btrc_gpu_batch_draw(batch, pipeline, &arguments, 3u, 1u, 0u, 0u, &retry_err)); CHECK(retry_err.status == BTRC_GPU_SHADER_REJECTED && strstr(retry_err.message, "zero specialization") != NULL); }
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates + 1u);
    arguments.specializationValues[0] = &nonzero_v;
    arguments.specializationValues[1] = &nonzero_p;
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 3u, 1u, 0u, 0u, &error_));
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates + 2u);
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 3u, 1u, 0u, 0u, &error_));
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates + 2u);
    btrc_gpu_fake_set_reject_zero_specialization(false);
    arguments.specializationValues[0] = &zero;
    arguments.specializationValues[1] = &zero;
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 3u, 1u, 0u, 0u, &error_));
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates + 3u);
    ACCEPTED(btrc_gpu_batch_draw(batch, pipeline, &arguments, 3u, 1u, 0u, 0u, &error_));
    CHECK(btrc_gpu_fake_call_count("render_pipeline_create") == creates + 3u);
    btrc_gpu_batch_render_end(batch);
    btrc_gpu_batch_discard(batch);
    btrc_gpu_pipeline_destroy(pipeline);
    btrc_gpu_texture_destroy(target);
    printf("PASS specialization retry\n");
}

static void test_damaged_present(BtrcGpuDevice* device) {
    int window = 0;
    BtrcGpuSurfaceSource source = {BTRC_GPU_SURFACE_METAL_LAYER, 0u, &window, NULL};
    BtrcGpuSurfaceConfiguration config = {128u, 96u, BTRC_GPU_FORMAT_BGRA8_UNORM, BTRC_GPU_PRESENT_VSYNC, false, false, false, BTRC_GPU_COLOR_SPACE_SRGB};
    BtrcGpuError error = {0};
    BtrcGpuSurface* surface = btrc_gpu_surface_create(device, &source, &error);
    CHECK(surface != NULL && btrc_gpu_surface_configure(surface, &config, &error));

    /* bufferAge is forwarded through btrc_gpu_surface_acquire. */
    btrc_gpu_fake_set_buffer_age(2u);
    BtrcGpuSurfaceFrame frame = {0};
    CHECK(btrc_gpu_surface_acquire(surface, &frame, &error));
    CHECK(frame.bufferAge == 2u);

    /* Partial rect reaches batch_present_damaged; NULL rects rejected. */
    BtrcGpuBatch* batch = front_new_batch(device);
    REJECTED(btrc_gpu_batch_present_damaged(batch, surface, NULL, 1u, &error_), "damage rectangle array");
    BtrcGpuDamageRect partial[2] = {{4u, 8u, 32u, 24u}, {90u, 70u, 100u, 50u}};
    CHECK(btrc_gpu_batch_present_damaged(batch, surface, partial, 2u, &error));
    CHECK(btrc_gpu_fake_call_count("batch_present_damaged") == 1u);
    CHECK(btrc_gpu_fake_last_damage_count() == 2u);
    CHECK(front_run_batch(batch));

    /* Overflow (> 16 rects) collapses into 1 bounding rect. */
    CHECK(btrc_gpu_surface_acquire(surface, &frame, &error));
    batch = front_new_batch(device);
    BtrcGpuDamageRect many[20];
    for (uint32_t i = 0u; i < 20u; i++) { many[i] = (BtrcGpuDamageRect){i * 4u, 2u, 2u, 2u}; }
    CHECK(btrc_gpu_batch_present_damaged(batch, surface, many, 20u, &error));
    CHECK(btrc_gpu_fake_call_count("batch_present_damaged") == 2u);
    CHECK(btrc_gpu_fake_last_damage_count() == 1u);
    CHECK(front_run_batch(batch));

    /* Full-frame rect delegates to batch_present instead of batch_present_damaged. */
    CHECK(btrc_gpu_surface_acquire(surface, &frame, &error));
    batch = front_new_batch(device);
    BtrcGpuDamageRect fullRect = {0u, 0u, 128u, 96u};
    uint32_t plainBefore = btrc_gpu_fake_call_count("batch_present");
    CHECK(btrc_gpu_batch_present_damaged(batch, surface, &fullRect, 1u, &error));
    CHECK(btrc_gpu_fake_call_count("batch_present") == plainBefore + 1u);
    CHECK(btrc_gpu_fake_call_count("batch_present_damaged") == 2u);
    CHECK(front_run_batch(batch));

    btrc_gpu_surface_destroy(surface);
    btrc_gpu_fake_set_buffer_age(0u);
    printf("PASS damaged present\n");
}

static uint32_t last_dmabuf_format;
static uint32_t dmabuf_import_calls;

static BtrcGpuTexture* stub_dmabuf_import(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* texture, const BtrcGpuDmaBufDescriptor* image, BtrcGpuError* error) {
    (void)image;
    dmabuf_import_calls++;
    last_dmabuf_format = texture->format;
    return btrc_gpu_fake_driver()->texture_create(device, texture, error);
}

static void test_dmabuf_import(void) {
    BtrcGpuError error = {0};
    BtrcGpuDmaBufDescriptor valid = {0};
    valid.width = 64u;
    valid.height = 32u;
    valid.fourcc = 0x34325258u; /* XRGB8888 -> BGRA8_UNORM */
    valid.planeCount = 1u;
    valid.usage = BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_COPY_SOURCE;
    valid.planes[0].fd = 3;
    valid.planes[0].stride = 256u;
    valid.label = "dmabuf-test";

    /* Without backend support (fake_driver has texture_import_dmabuf == NULL). */
    btrc_gpu_fake_install();
    BtrcGpuDevice* plainDevice = front_open_device();
    REJECTED(btrc_gpu_texture_import_dmabuf(NULL, &valid, &error_) != NULL, "needs a device");
    REJECTED(btrc_gpu_texture_import_dmabuf(plainDevice, NULL, &error_) != NULL, "needs a device");
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_texture_import_dmabuf(plainDevice, &valid, &error_) != NULL, "imports no DMA-BUF");
    btrc_gpu_device_close(plainDevice);

    /* With backend support: exercise every front validation check and fourcc mapping. */
    BtrcGpuDriver dmabufDriver = *btrc_gpu_fake_driver();
    dmabufDriver.texture_import_dmabuf = stub_dmabuf_import;
    const BtrcGpuDriver* tables[1] = {&dmabufDriver};
    btrc_gpu_fake_reset();
    btrc_gpu_override_backends(tables, 1u);
    BtrcGpuDevice* device = front_open_device();

    BtrcGpuDmaBufDescriptor bad = valid;
    bad.fourcc = 0x11223344u;
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "DRM format");

    bad = valid;
    bad.width = 0u;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "each edge must be between 1");

    bad = valid;
    bad.usage = BTRC_GPU_TEXTURE_RENDER_TARGET;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "sampled or copied from");

    bad = valid;
    bad.planeCount = 0u;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "1 to 4 are allowed");

    bad = valid;
    bad.planeCount = 5u;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "1 to 4 are allowed");

    bad = valid;
    bad.planes[0].fd = -1;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "needs a descriptor and a row stride");

    bad = valid;
    bad.planes[0].stride = 0u;
    REJECTED(btrc_gpu_texture_import_dmabuf(device, &bad, &error_) != NULL, "needs a descriptor and a row stride");

    dmabuf_import_calls = 0u;
    last_dmabuf_format = 0u;
    BtrcGpuTexture* bgra = btrc_gpu_texture_import_dmabuf(device, &valid, &error);
    CHECK(bgra != NULL && dmabuf_import_calls == 1u && last_dmabuf_format == BTRC_GPU_FORMAT_BGRA8_UNORM);
    BtrcGpuTextureDescriptor described = {0};
    btrc_gpu_texture_describe(bgra, &described);
    CHECK(described.format == BTRC_GPU_FORMAT_BGRA8_UNORM && described.width == 64u && described.height == 32u);
    btrc_gpu_texture_destroy(bgra);

    valid.fourcc = 0x34324241u; /* ABGR8888 -> RGBA8_UNORM */
    BtrcGpuTexture* rgba = btrc_gpu_texture_import_dmabuf(device, &valid, &error);
    CHECK(rgba != NULL && dmabuf_import_calls == 2u && last_dmabuf_format == BTRC_GPU_FORMAT_RGBA8_UNORM);
    btrc_gpu_texture_destroy(rgba);

    btrc_gpu_device_close(device);
    btrc_gpu_fake_install();
    printf("PASS dmabuf import\n");
}

static uint32_t shared_create_calls;
static uint32_t shared_share_calls;
static bool shared_last_release;
static int shared_surface_sentinel;

static BtrcGpuTexture* stub_shared_create(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuSharedTexture* shared, BtrcGpuError* error) {
    BtrcGpuTexture* created = btrc_gpu_fake_driver()->texture_create(device, descriptor, error);
    if (created == NULL) { return NULL; }
    shared_create_calls++;
    shared->ioSurface = &shared_surface_sentinel;
    shared->dmabufFd = -1;
    shared->fourcc = 0x42475241u;
    shared->stride = ((descriptor->width * 4u) + 63u) & ~63u;
    shared->offset = 0u;
    shared->modifier = 0u;
    return created;
}

static bool stub_batch_texture_share(BtrcGpuBatch* batch, BtrcGpuTexture* texture, bool release, BtrcGpuError* error) {
    (void)batch;
    (void)texture;
    (void)error;
    shared_share_calls++;
    shared_last_release = release;
    return true;
}

static void test_shared_texture(void) {
    BtrcGpuError error = {0};
    BtrcGpuSharedTexture handle = {0};
    BtrcGpuTextureDescriptor valid = front_texture_descriptor(
        BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_BGRA8_UNORM, 48u, 24u, 1u,
        BTRC_GPU_TEXTURE_COPY_DESTINATION | BTRC_GPU_TEXTURE_RENDER_TARGET);

    /* Without backend support (fake_driver lacks SHARED_TEXTURE and hook). */
    btrc_gpu_fake_install();
    BtrcGpuDevice* plainDevice = front_open_device();
    handle.ioSurface = &shared_surface_sentinel;
    handle.dmabufFd = 7;
    REJECTED(btrc_gpu_texture_create_shared(NULL, &valid, &handle, &error_) != NULL, "shared handle");
    CHECK(handle.ioSurface == NULL && handle.dmabufFd == -1);
    REJECTED(btrc_gpu_texture_create_shared(plainDevice, NULL, &handle, &error_) != NULL, "shared handle");
    REJECTED(btrc_gpu_texture_create_shared(plainDevice, &valid, NULL, &error_) != NULL, "shared handle");
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_texture_create_shared(plainDevice, &valid, &handle, &error_) != NULL, "no shared textures");
    btrc_gpu_device_close(plainDevice);

    /* With backend support: exercise every front validation check and share barrier. */
    BtrcGpuDriver sharedDriver = *btrc_gpu_fake_driver();
    sharedDriver.texture_create_shared = stub_shared_create;
    sharedDriver.batch_texture_share = stub_batch_texture_share;
    const BtrcGpuDriver* tables[1] = {&sharedDriver};
    btrc_gpu_fake_reset();
    btrc_gpu_fake_set_features(BTRC_GPU_FEATURE_RENDER | BTRC_GPU_FEATURE_SHARED_TEXTURE);
    btrc_gpu_override_backends(tables, 1u);
    BtrcGpuDevice* device = front_open_device();

    BtrcGpuTextureDescriptor bad = valid;
    bad.dimension = BTRC_GPU_TEXTURE_3D;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "2D texture with one layer");
    bad = valid;
    bad.depthOrLayers = 2u;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "2D texture with one layer");
    bad = valid;
    bad.mipLevels = 2u;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "one mip level");
    bad = valid;
    bad.sampleCount = 4u;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "one sample");
    bad = valid;
    bad.format = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "color texture format");
    bad = valid;
    bad.width = 0u;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "each edge must be between 1");
    bad = valid;
    bad.usage = 0u;
    REJECTED(btrc_gpu_texture_create_shared(device, &bad, &handle, &error_) != NULL, "existing usage");

    shared_create_calls = 0u;
    shared_share_calls = 0u;
    BtrcGpuTexture* sharedTex = btrc_gpu_texture_create_shared(device, &valid, &handle, &error);
    CHECK(sharedTex != NULL && shared_create_calls == 1u);
    CHECK(handle.ioSurface == &shared_surface_sentinel && handle.dmabufFd == -1 && handle.stride == 192u);
    BtrcGpuTextureDescriptor described = {0};
    btrc_gpu_texture_describe(sharedTex, &described);
    CHECK(described.format == BTRC_GPU_FORMAT_BGRA8_UNORM && described.width == 48u && described.height == 24u);

    BtrcGpuTexture* regularTex = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_BGRA8_UNORM, 48u, 24u, 1u, BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuBatch* batch = front_new_batch(device);
    REJECTED(btrc_gpu_batch_texture_share(NULL, sharedTex, true, &error_), "GPU batch");
    REJECTED(btrc_gpu_batch_texture_share(batch, NULL, true, &error_), "needs a texture");
    REJECTED(btrc_gpu_batch_texture_share(batch, regularTex, true, &error_), "btrc_gpu_texture_create_shared");

    BtrcGpuRenderPassDescriptor pass = pass_on(regularTex, NULL);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    REJECTED(btrc_gpu_batch_texture_share(batch, sharedTex, true, &error_), "inside a render pass");
    btrc_gpu_batch_render_end(batch);

    CHECK(btrc_gpu_batch_texture_share(batch, sharedTex, false, &error));
    CHECK(shared_share_calls == 1u && !shared_last_release);
    CHECK(btrc_gpu_batch_texture_share(batch, sharedTex, true, &error));
    CHECK(shared_share_calls == 2u && shared_last_release);
    CHECK(front_run_batch(batch));

    btrc_gpu_texture_destroy(regularTex);
    btrc_gpu_texture_destroy(sharedTex);
    btrc_gpu_device_close(device);
    btrc_gpu_fake_install();
    printf("PASS shared texture\n");
}

static void test_general_blend_and_depth_only(void) {
    btrc_gpu_fake_install();
    BtrcGpuDevice* device = front_open_device();
    BtrcGpuShaderDescriptor vertex = front_shader(BTRC_GPU_STAGE_VERTEX, "vtx", NULL, 0u, 0u);
    BtrcGpuShaderDescriptor pixel = front_shader(BTRC_GPU_STAGE_PIXEL, "px", NULL, 0u, 0u);
    BtrcGpuShaderDescriptor depthPixel = front_shader(BTRC_GPU_STAGE_PIXEL, "dpx", NULL, 0u, 0u);
    depthPixel.colorTargetCount = 0u;

    BtrcGpuRenderPipelineDescriptor state;
    memset(&state, 0, sizeof state);
    state.vertex = &vertex;
    state.pixel = &pixel;
    state.colorTargetCount = 1u;
    state.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    state.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    state.cullMode = BTRC_GPU_CULL_NONE;
    state.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    state.sampleCount = 1u;

    /* General blend state validation: writeMask out of range and invalid factors/ops rejected. */
    BtrcGpuBlendState bs[1];
    memset(bs, 0, sizeof bs);
    bs[0].colorWriteMask = 0x10u;
    state.blendStates = bs;
    REJECTED(btrc_gpu_render_pipeline_create(device, &state, &error_) != NULL, "general blend state");

    bs[0].colorWriteMask = 0u; /* colorWriteMask == 0 with blend disabled is valid */
    BtrcGpuPipeline* zeroMask = NULL;
    ACCEPTED((zeroMask = btrc_gpu_render_pipeline_create(device, &state, &error_)) != NULL);
    btrc_gpu_pipeline_destroy(zeroMask);

    bs[0].blendEnable = true;
    bs[0].srcColor = 0u;
    bs[0].dstColor = BTRC_GPU_BLEND_FACTOR_ONE;
    bs[0].colorOp = BTRC_GPU_BLEND_OP_ADD;
    bs[0].srcAlpha = BTRC_GPU_BLEND_FACTOR_ONE;
    bs[0].dstAlpha = BTRC_GPU_BLEND_FACTOR_ZERO;
    bs[0].alphaOp = BTRC_GPU_BLEND_OP_ADD;
    bs[0].colorWriteMask = BTRC_GPU_COLOR_WRITE_R | BTRC_GPU_COLOR_WRITE_A;
    REJECTED(btrc_gpu_render_pipeline_create(device, &state, &error_) != NULL, "general blend state");

    bs[0].srcColor = BTRC_GPU_BLEND_FACTOR_CONSTANT_COLOR;
    bs[0].dstColor = BTRC_GPU_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR;
    bs[0].colorOp = BTRC_GPU_BLEND_OP_REVERSE_SUBTRACT;
    BtrcGpuPipeline* generalBlend = NULL;
    ACCEPTED((generalBlend = btrc_gpu_render_pipeline_create(device, &state, &error_)) != NULL);

    /* Blend constants setter rejected outside render pass (deferred), forwarded inside. */
    BtrcGpuTexture* color = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* depth = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT, 8u, 8u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuArguments colorArgs = front_arguments(&vertex, &pixel, NULL, NULL, NULL, 0u);
    BtrcGpuBatch* badBatch = front_new_batch(device);
    btrc_gpu_batch_set_blend_constants(badBatch, 0.25f, 0.5f, 0.75f, 1.0f);
    BtrcGpuRenderPassDescriptor colorPass = pass_on(color, NULL);
    ACCEPTED(btrc_gpu_batch_render_begin(badBatch, &colorPass, &error_));
    REJECTED(btrc_gpu_batch_draw(badBatch, generalBlend, &colorArgs, 3u, 1u, 0u, 0u, &error_), "outside a render pass");
    btrc_gpu_batch_render_end(badBatch);
    btrc_gpu_batch_discard(badBatch);

    uint32_t beforeBlendConst = btrc_gpu_fake_call_count("batch_set_blend_constants");
    BtrcGpuBatch* batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &colorPass, &error_));
    btrc_gpu_batch_set_blend_constants(batch, 0.25f, 0.5f, 0.75f, 1.0f);
    ACCEPTED(btrc_gpu_batch_draw(batch, generalBlend, &colorArgs, 3u, 1u, 0u, 0u, &error_));
    btrc_gpu_batch_render_end(batch);
    CHECK(btrc_gpu_fake_call_count("batch_set_blend_constants") == beforeBlendConst + 1u);

    /* Depth-only render pipelines (colorTargetCount == 0 with depth format). */
    BtrcGpuRenderPipelineDescriptor depthState = state;
    depthState.blendStates = NULL;
    depthState.colorTargetCount = 0u;
    depthState.depthStencilFormat = BTRC_GPU_FORMAT_UNDEFINED;
    depthState.pixel = &depthPixel;
    REJECTED(btrc_gpu_render_pipeline_create(device, &depthState, &error_) != NULL, "at least one color target or a depth attachment");

    depthState.pixel = NULL;
    depthState.colorTargetCount = 1u;
    depthState.depthStencilFormat = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    depthState.depthCompare = BTRC_GPU_COMPARE_LESS;
    depthState.depthWrite = true;
    REJECTED(btrc_gpu_render_pipeline_create(device, &depthState, &error_) != NULL, "depth-only");

    depthState.colorTargetCount = 0u;
    BtrcGpuPipeline* depthOnlyNoPixel = NULL;
    ACCEPTED((depthOnlyNoPixel = btrc_gpu_render_pipeline_create(device, &depthState, &error_)) != NULL);

    depthState.pixel = &depthPixel;
    BtrcGpuPipeline* depthOnlyWithPixel = NULL;
    ACCEPTED((depthOnlyWithPixel = btrc_gpu_render_pipeline_create(device, &depthState, &error_)) != NULL);

    BtrcGpuRenderPassDescriptor depthPass = pass_on(NULL, depth);
    BtrcGpuArguments depthArgsNoPixel = front_arguments(&vertex, NULL, NULL, NULL, NULL, 0u);
    BtrcGpuArguments depthArgsWithPixel = front_arguments(&vertex, &depthPixel, NULL, NULL, NULL, 0u);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &depthPass, &error_));
    ACCEPTED(btrc_gpu_batch_draw(batch, depthOnlyNoPixel, &depthArgsNoPixel, 3u, 1u, 0u, 0u, &error_));
    ACCEPTED(btrc_gpu_batch_draw(batch, depthOnlyWithPixel, &depthArgsWithPixel, 3u, 1u, 0u, 0u, &error_));
    btrc_gpu_batch_render_end(batch);
    CHECK(front_run_batch(batch));

    btrc_gpu_pipeline_destroy(depthOnlyWithPixel);
    btrc_gpu_pipeline_destroy(depthOnlyNoPixel);
    btrc_gpu_pipeline_destroy(generalBlend);
    btrc_gpu_texture_destroy(depth);
    btrc_gpu_texture_destroy(color);
    btrc_gpu_device_close(device);
    printf("PASS general blend and depth only\n");
}

/* Cross-stage storage buffers bound READ_WRITE to both vertex and pixel stages
 * are accepted, while same-stage write-aliasing and cross-stage texture write-
 * aliasing remain rejected (#349). */
static void test_cross_stage_storage_buffers(BtrcGpuDevice* device) {
    static const BtrcGpuBindingDescriptor rwVertexBindings[] = {
        {"arena", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ_WRITE, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
    };
    static const BtrcGpuBindingDescriptor rwPixelBindings[] = {
        {"arena", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ_WRITE, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
    };
    static const BtrcGpuBindingDescriptor roVertexBindings[] = {
        {"arena", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
    };
    static const BtrcGpuBindingDescriptor sameStagePixelBindings[] = {
        {"src", 0u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
        {"dst", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ_WRITE, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
    };
    static const BtrcGpuBindingDescriptor texVertexBindings[] = {
        {"sampled", 0u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_FORMAT_UNDEFINED, BTRC_GPU_NO_LENGTH, 0u},
    };
    static const BtrcGpuBindingDescriptor texPixelBindings[] = {
        {"storage", 0u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_WRITE, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_FORMAT_RGBA8_UNORM, BTRC_GPU_NO_LENGTH, 0u},
    };
    static const BtrcGpuBindingDescriptor storageTexVertexBindings[] = {
        {"storage0", 0u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_READ_WRITE, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_FORMAT_RGBA8_UNORM, BTRC_GPU_NO_LENGTH, 0u},
    };
    static const BtrcGpuBindingDescriptor sameStageStorageTexPixelBindings[] = {
        {"storage0", 0u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_FORMAT_RGBA8_UNORM, BTRC_GPU_NO_LENGTH, 0u},
        {"storage1", 1u, BTRC_GPU_BINDING_STORAGE_TEXTURE, BTRC_GPU_ACCESS_READ_WRITE, 0u, BTRC_GPU_TEXTURE_2D, BTRC_GPU_SAMPLE_FLOAT, BTRC_GPU_FORMAT_RGBA8_UNORM, BTRC_GPU_NO_LENGTH, 0u},
    };

    BtrcGpuShaderDescriptor rwVs = front_shader(BTRC_GPU_STAGE_VERTEX, "arenaRwVs", rwVertexBindings, 1u, 0u);
    BtrcGpuShaderDescriptor roVs = front_shader(BTRC_GPU_STAGE_VERTEX, "arenaRoVs", roVertexBindings, 1u, 0u);
    BtrcGpuShaderDescriptor rwPs = front_shader(BTRC_GPU_STAGE_PIXEL, "arenaRwPs", rwPixelBindings, 1u, 0u);
    BtrcGpuShaderDescriptor samePs = front_shader(BTRC_GPU_STAGE_PIXEL, "sameStagePs", sameStagePixelBindings, 2u, 0u);
    BtrcGpuShaderDescriptor texVs = front_shader(BTRC_GPU_STAGE_VERTEX, "texAliasVs", texVertexBindings, 1u, 0u);
    BtrcGpuShaderDescriptor texPs = front_shader(BTRC_GPU_STAGE_PIXEL, "texAliasPs", texPixelBindings, 1u, 0u);
    BtrcGpuShaderDescriptor storageTexVs = front_shader(BTRC_GPU_STAGE_VERTEX, "storageTexVs", storageTexVertexBindings, 1u, 0u);
    BtrcGpuShaderDescriptor sameStorageTexPs = front_shader(BTRC_GPU_STAGE_PIXEL, "sameStorageTexPs", sameStageStorageTexPixelBindings, 2u, 0u);
    rwVs.interfaceHash = roVs.interfaceHash = rwPs.interfaceHash = samePs.interfaceHash = texVs.interfaceHash = texPs.interfaceHash = storageTexVs.interfaceHash = sameStorageTexPs.interfaceHash = 77u;
    rwPs.colorTargetCount = samePs.colorTargetCount = texPs.colorTargetCount = sameStorageTexPs.colorTargetCount = 1u;

    BtrcGpuTexture* target = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 16u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuTexture* image = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 16u, 1u, BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_STORAGE);
    BtrcGpuBuffer* arena = front_new_buffer(device, 256u, BTRC_GPU_BUFFER_STORAGE, BTRC_GPU_STORAGE_SHARED);

    BtrcGpuRenderPipelineDescriptor desc;
    memset(&desc, 0, sizeof desc);
    desc.colorTargetCount = 1u;
    desc.colorFormats[0] = BTRC_GPU_FORMAT_RGBA8_UNORM;
    desc.blend[0] = BTRC_GPU_BLEND_NONE;
    desc.topology = BTRC_GPU_TOPOLOGY_TRIANGLE_LIST;
    desc.cullMode = BTRC_GPU_CULL_NONE;
    desc.frontFace = BTRC_GPU_FRONT_COUNTER_CLOCKWISE;
    desc.sampleCount = 1u;

    desc.vertex = &rwVs; desc.pixel = &rwPs;
    BtrcGpuPipeline* rwPipe = NULL;
    ACCEPTED((rwPipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);
    desc.vertex = &roVs; desc.pixel = &rwPs;
    BtrcGpuPipeline* roRwPipe = NULL;
    ACCEPTED((roRwPipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);
    desc.vertex = &roVs; desc.pixel = &samePs;
    BtrcGpuPipeline* samePipe = NULL;
    ACCEPTED((samePipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);
    desc.vertex = &texVs; desc.pixel = &texPs;
    BtrcGpuPipeline* texPipe = NULL;
    ACCEPTED((texPipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);
    desc.vertex = &storageTexVs; desc.pixel = &texPs;
    BtrcGpuPipeline* crossStorageTexPipe = NULL;
    ACCEPTED((crossStorageTexPipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);
    desc.vertex = &storageTexVs; desc.pixel = &sameStorageTexPs;
    BtrcGpuPipeline* sameStorageTexPipe = NULL;
    ACCEPTED((sameStorageTexPipe = btrc_gpu_render_pipeline_create(device, &desc, &error_)) != NULL);

    BtrcGpuRenderPassDescriptor pass;
    memset(&pass, 0, sizeof pass);
    pass.colorCount = 1u;
    pass.colors[0].texture = target;
    pass.colors[0].load = BTRC_GPU_LOAD_CLEAR;
    pass.colors[0].store = BTRC_GPU_STORE_KEEP;

    BtrcGpuBatch* batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));

    /* 1. Cross-stage READ_WRITE + READ_WRITE buffer sharing -> ACCEPTED. */
    BtrcGpuBoundResource rwRes[2] = {
        front_bound_buffer(1u, BTRC_GPU_STAGE_VERTEX, arena),
        front_bound_buffer(1u, BTRC_GPU_STAGE_PIXEL, arena),
    };
    BtrcGpuArguments rwArgs = front_arguments(&rwVs, &rwPs, NULL, NULL, rwRes, 2u);
    ACCEPTED(btrc_gpu_batch_draw(batch, rwPipe, &rwArgs, 3u, 1u, 0u, 0u, &error_));

    /* 2. Cross-stage READ + READ_WRITE buffer sharing -> ACCEPTED. */
    BtrcGpuArguments roRwArgs = front_arguments(&roVs, &rwPs, NULL, NULL, rwRes, 2u);
    ACCEPTED(btrc_gpu_batch_draw(batch, roRwPipe, &roRwArgs, 3u, 1u, 0u, 0u, &error_));

    /* 3. Same-stage READ + READ_WRITE buffer aliasing -> REJECTED. */
    BtrcGpuBoundResource sameRes[3] = {
        front_bound_buffer(1u, BTRC_GPU_STAGE_VERTEX, arena),
        front_bound_buffer(0u, BTRC_GPU_STAGE_PIXEL, arena),
        front_bound_buffer(1u, BTRC_GPU_STAGE_PIXEL, arena),
    };
    BtrcGpuArguments sameArgs = front_arguments(&roVs, &samePs, NULL, NULL, sameRes, 3u);
    REJECTED(btrc_gpu_batch_draw(batch, samePipe, &sameArgs, 3u, 1u, 0u, 0u, &error_), "one of them writes it");

    /* 4. Cross-stage texture read + storage write aliasing -> REJECTED. */
    BtrcGpuBoundResource texRes[2] = {
        front_bound_texture(0u, BTRC_GPU_STAGE_VERTEX, image),
        front_bound_texture(0u, BTRC_GPU_STAGE_PIXEL, image),
    };
    BtrcGpuArguments texArgs = front_arguments(&texVs, &texPs, NULL, NULL, texRes, 2u);
    REJECTED(btrc_gpu_batch_draw(batch, texPipe, &texArgs, 3u, 1u, 0u, 0u, &error_), "one of them writes it");

    /* 5. Cross-stage STORAGE_TEXTURE + STORAGE_TEXTURE sharing (VS + FS, #360) -> ACCEPTED. */
    BtrcGpuArguments crossStorageTexArgs = front_arguments(&storageTexVs, &texPs, NULL, NULL, texRes, 2u);
    ACCEPTED(btrc_gpu_batch_draw(batch, crossStorageTexPipe, &crossStorageTexArgs, 3u, 1u, 0u, 0u, &error_));

    /* 6. Same-stage STORAGE_TEXTURE aliasing -> STILL REJECTED. */
    BtrcGpuBoundResource sameStorageTexRes[3] = {
        front_bound_texture(0u, BTRC_GPU_STAGE_VERTEX, image),
        front_bound_texture(0u, BTRC_GPU_STAGE_PIXEL, image),
        front_bound_texture(1u, BTRC_GPU_STAGE_PIXEL, image),
    };
    BtrcGpuArguments sameStorageTexArgs = front_arguments(&storageTexVs, &sameStorageTexPs, NULL, NULL, sameStorageTexRes, 3u);
    REJECTED(btrc_gpu_batch_draw(batch, sameStorageTexPipe, &sameStorageTexArgs, 3u, 1u, 0u, 0u, &error_), "one of them writes it");

    btrc_gpu_batch_render_end(batch);
    btrc_gpu_batch_discard(batch);
    btrc_gpu_pipeline_destroy(sameStorageTexPipe);
    btrc_gpu_pipeline_destroy(crossStorageTexPipe);
    btrc_gpu_pipeline_destroy(texPipe);
    btrc_gpu_pipeline_destroy(samePipe);
    btrc_gpu_pipeline_destroy(roRwPipe);
    btrc_gpu_pipeline_destroy(rwPipe);
    btrc_gpu_buffer_destroy(arena);
    btrc_gpu_texture_destroy(image);
    btrc_gpu_texture_destroy(target);
    printf("PASS cross-stage storage buffers\n");
}

/* Hardware occlusion query pool validation and recording round-trip. */
static void test_occlusion_queries(BtrcGpuDevice* device) {
    BtrcGpuTexture* target = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 16u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET);
    BtrcGpuOcclusionPool* pool = NULL;
    BtrcGpuOcclusionPool* other = NULL;
    uint64_t samples[4] = {99u, 99u, 99u, 99u};

    REJECTED(btrc_gpu_occlusion_pool_create(NULL, 4u, &error_) != NULL, "GPU device");
    REJECTED(btrc_gpu_occlusion_pool_create(device, 0u, &error_) != NULL, "1 to 65536");
    REJECTED(btrc_gpu_occlusion_pool_create(device, 65537u, &error_) != NULL, "1 to 65536");
    ACCEPTED((pool = btrc_gpu_occlusion_pool_create(device, 4u, &error_)) != NULL);
    ACCEPTED((other = btrc_gpu_occlusion_pool_create(device, 2u, &error_)) != NULL);

    /* Bounds & argument checks on host reset and read. */
    REJECTED(btrc_gpu_occlusion_pool_reset(device, pool, 5u, 1u, &error_), "lies outside");
    REJECTED(btrc_gpu_occlusion_pool_reset(device, pool, 2u, 3u, &error_), "lies outside");
    REJECTED(btrc_gpu_occlusion_pool_read(device, pool, 0u, 4u, NULL, &error_), "output sample array");
    REJECTED(btrc_gpu_occlusion_pool_read(device, pool, 3u, 2u, samples, &error_), "lies outside");
    ACCEPTED(btrc_gpu_occlusion_pool_reset(device, pool, 4u, 0u, &error_));
    ACCEPTED(btrc_gpu_occlusion_pool_read(device, pool, 4u, 0u, NULL, &error_));

    /* Pool starts cleared to zero. */
    ACCEPTED(btrc_gpu_occlusion_pool_read(device, pool, 0u, 4u, samples, &error_));
    CHECK(samples[0] == 0u && samples[1] == 0u && samples[2] == 0u && samples[3] == 0u);

    /* Begin/end require an open render pass with that pool attached. */
    BtrcGpuBatch* batch = front_new_batch(device);
    REJECTED(btrc_gpu_batch_occlusion_begin(batch, pool, 0u, true, &error_), "open render pass");
    REJECTED(btrc_gpu_batch_occlusion_end(batch, pool, 0u, &error_), "no occlusion query is active");
    BtrcGpuRenderPassDescriptor passWithout = pass_on(target, NULL);
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &passWithout, &error_));
    REJECTED(btrc_gpu_batch_occlusion_reset(batch, pool, 0u, 4u, &error_), "outside an open render pass");
    REJECTED(btrc_gpu_batch_occlusion_begin(batch, pool, 0u, true, &error_), "attaching that occlusion pool");
    btrc_gpu_batch_render_end(batch);
    btrc_gpu_batch_discard(batch);

    /* Valid batch: GPU reset, precise + boolean + zero + untouched slots, plus nesting/mismatch checks. */
    batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_occlusion_reset(batch, pool, 0u, 4u, &error_));
    BtrcGpuRenderPassDescriptor pass = pass_on(target, NULL);
    pass.occlusionPool = pool;
    ACCEPTED(btrc_gpu_batch_render_begin(batch, &pass, &error_));
    REJECTED(btrc_gpu_batch_occlusion_begin(batch, other, 0u, true, &error_), "attaching that occlusion pool");
    REJECTED(btrc_gpu_batch_occlusion_begin(batch, pool, 4u, true, &error_), "lies outside");

    btrc_gpu_fake_set_occlusion_result(1234u);
    ACCEPTED(btrc_gpu_batch_occlusion_begin(batch, pool, 0u, true, &error_));
    REJECTED(btrc_gpu_batch_occlusion_begin(batch, pool, 1u, true, &error_), "already active");
    REJECTED(btrc_gpu_batch_occlusion_end(batch, pool, 1u, &error_), "does not match active slot");
    ACCEPTED(btrc_gpu_batch_occlusion_end(batch, pool, 0u, &error_));

    ACCEPTED(btrc_gpu_batch_occlusion_begin(batch, pool, 1u, false, &error_));
    ACCEPTED(btrc_gpu_batch_occlusion_end(batch, pool, 1u, &error_));

    btrc_gpu_fake_set_occlusion_result(0u);
    ACCEPTED(btrc_gpu_batch_occlusion_begin(batch, pool, 2u, true, &error_));
    /* Ending the render pass defensively closes an unclosed query instead of leaving stuck state. */
    btrc_gpu_batch_render_end(batch);
    CHECK(front_run_batch(batch));

    ACCEPTED(btrc_gpu_occlusion_pool_read(device, pool, 0u, 4u, samples, &error_));
    CHECK(samples[0] == 1234u && samples[1] == 1u && samples[2] == 0u && samples[3] == 0u);

    /* Host reset zeroes the requested slice only. */
    ACCEPTED(btrc_gpu_occlusion_pool_reset(device, pool, 0u, 1u, &error_));
    ACCEPTED(btrc_gpu_occlusion_pool_read(device, pool, 0u, 4u, samples, &error_));
    CHECK(samples[0] == 0u && samples[1] == 1u && samples[2] == 0u && samples[3] == 0u);

    btrc_gpu_occlusion_pool_destroy(other);
    btrc_gpu_occlusion_pool_destroy(pool);
    btrc_gpu_texture_destroy(target);
    printf("PASS occlusion queries\n");
}

/* #351: 32 binding slots, Metal separate buffer/sampler table at slot 0,
 * 1D/1D_ARRAY/CUBE/CUBE_ARRAY/2D_MS dimensions, and DEPTH32_FLOAT_STENCIL8
 * independent depth/stencil aspect buffer-texture copies. */
static void test_dimensions_slots_and_ds_aspects(BtrcGpuDevice* device) {
    BtrcGpuTextureDescriptor desc;
    BtrcGpuTexture* t1d = NULL;
    BtrcGpuTexture* t1da = NULL;
    BtrcGpuTexture* tcube = NULL;
    BtrcGpuTexture* tcubea = NULL;
    BtrcGpuTexture* t2dms = NULL;
    BtrcGpuTexture* t2dSingle = NULL;
    BtrcGpuTexture* ds = NULL;
    BtrcGpuTexture* dOnly = NULL;

    /* Invalid edge cases for new dimensions. */
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_1D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 2u, 1u, BTRC_GPU_TEXTURE_SAMPLED);
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "height 1");
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_1D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 1u, 2u, BTRC_GPU_TEXTURE_SAMPLED);
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "layers or slices");
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_CUBE, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 4u, 6u, BTRC_GPU_TEXTURE_SAMPLED);
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "square");
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_CUBE, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 5u, BTRC_GPU_TEXTURE_SAMPLED);
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "layers or slices");
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_CUBE_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 10u, BTRC_GPU_TEXTURE_SAMPLED);
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "layers or slices");
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_2D_MS, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_SAMPLED);
    desc.sampleCount = 1u;
    REJECTED(btrc_gpu_texture_create(device, &desc, &error_) != NULL, "sampleCount > 1");

    /* Valid creations for all 5 new dimensions. */
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_1D, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 1u, 1u, BTRC_GPU_TEXTURE_SAMPLED);
    ACCEPTED((t1d = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_1D_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 16u, 1u, 4u, BTRC_GPU_TEXTURE_SAMPLED);
    ACCEPTED((t1da = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_CUBE, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 6u, BTRC_GPU_TEXTURE_SAMPLED);
    ACCEPTED((tcube = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_CUBE_ARRAY, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 12u, BTRC_GPU_TEXTURE_SAMPLED);
    ACCEPTED((tcubea = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_2D_MS, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_SAMPLED);
    desc.sampleCount = 4u;
    ACCEPTED((t2dms = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    t2dSingle = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 8u, 8u, 1u, BTRC_GPU_TEXTURE_SAMPLED);

    /* High slots 16..22 + Metal slot-0 uniform & slot-0 sampler coexistence. */
    static const BtrcGpuBindingDescriptor highBindings[] = {
        {"u", 0u, BTRC_GPU_BINDING_UNIFORM_BLOCK, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 16u},
        {"nsmp", 0u, BTRC_GPU_BINDING_SAMPLER, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 0u},
        {"arena", 1u, BTRC_GPU_BINDING_BUFFER, BTRC_GPU_ACCESS_READ_WRITE, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 4u},
        {"nt0", 16u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_1D, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
        {"nt1", 17u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_1D_ARRAY, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
        {"nt3", 19u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_CUBE, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
        {"nt5", 21u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_CUBE_ARRAY, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
        {"nt6", 22u, BTRC_GPU_BINDING_TEXTURE, BTRC_GPU_ACCESS_READ, 0u, BTRC_GPU_TEXTURE_2D_MS, BTRC_GPU_SAMPLE_FLOAT, 0u, BTRC_GPU_NO_LENGTH, 0u},
    };
    static BtrcGpuShaderDescriptor highShader;
    highShader = front_shader(BTRC_GPU_STAGE_COMPUTE, "nativeTexturesHighSlots", highBindings, 8u, 16u);
    BtrcGpuSamplerDescriptor smpDesc = {BTRC_GPU_FILTER_LINEAR, BTRC_GPU_FILTER_LINEAR, BTRC_GPU_FILTER_NEAREST, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, BTRC_GPU_ADDRESS_CLAMP_TO_EDGE, 1u, 0u};
    BtrcGpuSampler* sampler = NULL;
    ACCEPTED((sampler = btrc_gpu_sampler_create(device, &smpDesc, &error_)) != NULL);
    BtrcGpuBuffer* arena = front_new_buffer(device, 64u, BTRC_GPU_BUFFER_STORAGE, BTRC_GPU_STORAGE_SHARED);
    unsigned char uniforms[16] = {0};
    BtrcGpuBoundResource res[7];
    memset(res, 0, sizeof res);
    res[0].slot = 0u; res[0].stage = BTRC_GPU_STAGE_COMPUTE; res[0].sampler = sampler;
    res[1] = front_bound_buffer(1u, BTRC_GPU_STAGE_COMPUTE, arena);
    res[2] = front_bound_texture(16u, BTRC_GPU_STAGE_COMPUTE, t1d);
    res[3] = front_bound_texture(17u, BTRC_GPU_STAGE_COMPUTE, t1da);
    res[4] = front_bound_texture(19u, BTRC_GPU_STAGE_COMPUTE, tcube);
    res[5] = front_bound_texture(21u, BTRC_GPU_STAGE_COMPUTE, tcubea);
    res[6] = front_bound_texture(22u, BTRC_GPU_STAGE_COMPUTE, t2dms);
    BtrcGpuArguments args = front_arguments(&highShader, NULL, uniforms, NULL, res, 7u);
    BtrcGpuBatch* batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_dispatch_elements(batch, &args, 1u, &error_));
    /* Single-sample 2D rejected for 2D_MS binding. */
    res[6] = front_bound_texture(22u, BTRC_GPU_STAGE_COMPUTE, t2dSingle);
    REJECTED(btrc_gpu_batch_dispatch_elements(batch, &args, 1u, &error_), "multisampled 2D texture");
    /* Metal sampler slot >= 16 rejected. */
    static const BtrcGpuBindingDescriptor badSmpBindings[] = {
        {"nsmp", 16u, BTRC_GPU_BINDING_SAMPLER, BTRC_GPU_ACCESS_READ, 0u, 0u, 0u, 0u, BTRC_GPU_NO_LENGTH, 0u},
    };
    static BtrcGpuShaderDescriptor badSmpShader;
    badSmpShader = front_shader(BTRC_GPU_STAGE_COMPUTE, "badMetalSamplerSlot", badSmpBindings, 1u, 0u);
    REJECTED(btrc_gpu_device_prepare(device, &badSmpShader, &error_), "sampler slots 0 to 15");
    btrc_gpu_batch_discard(batch);

    /* DEPTH32_FLOAT_STENCIL8 independent depth (4B) and stencil (1B) aspect copies. */
    desc = front_texture_descriptor(BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8, 4u, 2u, 1u,
        BTRC_GPU_TEXTURE_RENDER_TARGET | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION);
    ACCEPTED((ds = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    desc.format = BTRC_GPU_FORMAT_DEPTH32_FLOAT;
    ACCEPTED((dOnly = btrc_gpu_texture_create(device, &desc, &error_)) != NULL);
    BtrcGpuBuffer* depthIn = front_new_buffer(device, 32u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* depthOut = front_new_buffer(device, 32u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBuffer* stencilIn = front_new_buffer(device, 8u, BTRC_GPU_BUFFER_COPY_SOURCE, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* stencilOut = front_new_buffer(device, 8u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_READBACK);
    float* dSrc = (float*)btrc_gpu_buffer_contents(depthIn);
    unsigned char* sSrc = (unsigned char*)btrc_gpu_buffer_contents(stencilIn);
    for (uint32_t i = 0u; i < 8u; i++) {
        dSrc[i] = 0.125f * (float)(i + 1u);
        sSrc[i] = (unsigned char)(0xA0u + i);
    }
    BtrcGpuTextureRegion dRegion = {ds, 0u, 0u, 0u, 0u, 4u, 2u, 1u, BTRC_GPU_ASPECT_DEPTH};
    BtrcGpuTextureRegion sRegion = {ds, 0u, 0u, 0u, 0u, 4u, 2u, 1u, BTRC_GPU_ASPECT_STENCIL};
    BtrcGpuTexelLayout dLayout = {0u, 16u, 2u};
    BtrcGpuTexelLayout sLayout = {0u, 4u, 2u};
    batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_copy_buffer_to_texture(batch, depthIn, &dLayout, &dRegion, &error_));
    ACCEPTED(btrc_gpu_batch_copy_buffer_to_texture(batch, stencilIn, &sLayout, &sRegion, &error_));
    ACCEPTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &dRegion, depthOut, &dLayout, &error_));
    ACCEPTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &sRegion, stencilOut, &sLayout, &error_));
    /* Invalid aspect checks. */
    BtrcGpuTextureRegion badAspect = {dOnly, 0u, 0u, 0u, 0u, 4u, 2u, 1u, BTRC_GPU_ASPECT_STENCIL};
    REJECTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &badAspect, stencilOut, &sLayout, &error_), "no stencil aspect");
    badAspect.texture = ds; badAspect.aspect = 3u;
    REJECTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &badAspect, depthOut, &dLayout, &error_), "aspect 3");
    CHECK(front_run_batch(batch));
    const float* dDst = (const float*)btrc_gpu_buffer_contents(depthOut);
    const unsigned char* sDst = (const unsigned char*)btrc_gpu_buffer_contents(stencilOut);
    for (uint32_t i = 0u; i < 8u; i++) {
        CHECK(dDst[i] == 0.125f * (float)(i + 1u));
        CHECK(sDst[i] == (unsigned char)(0xA0u + i));
    }

    btrc_gpu_buffer_destroy(stencilOut);
    btrc_gpu_buffer_destroy(stencilIn);
    btrc_gpu_buffer_destroy(depthOut);
    btrc_gpu_buffer_destroy(depthIn);
    btrc_gpu_texture_destroy(dOnly);
    btrc_gpu_texture_destroy(ds);
    btrc_gpu_buffer_destroy(arena);
    btrc_gpu_sampler_destroy(sampler);
    btrc_gpu_texture_destroy(t2dSingle);
    btrc_gpu_texture_destroy(t2dms);
    btrc_gpu_texture_destroy(tcubea);
    btrc_gpu_texture_destroy(tcube);
    btrc_gpu_texture_destroy(t1da);
    btrc_gpu_texture_destroy(t1d);
    printf("PASS dimensions slots and depth-stencil aspects\n");
}

/* A compute-only device has no pipelines, passes or surfaces to offer. */
static void test_without_render(void) {
    int window = 0;
    BtrcGpuSurfaceSource source = {BTRC_GPU_SURFACE_METAL_LAYER, 0u, &window, NULL};
    BtrcGpuRenderPipelineDescriptor state;
    BtrcGpuRenderPassDescriptor pass;
    BtrcGpuDevice* device;
    BtrcGpuBatch* batch;
    btrc_gpu_fake_set_features(0u);
    device = front_open_device();
    batch = front_new_batch(device);
    memset(&state, 0, sizeof state);
    memset(&pass, 0, sizeof pass);
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_render_pipeline_create(device, &state, &error_) != NULL, "no vertex and pixel stages");
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_batch_render_begin(batch, &pass, &error_), "no render passes");
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_surface_create(device, &source, &error_) != NULL, "cannot present");
    REJECTED_AS(BTRC_GPU_UNSUPPORTED, btrc_gpu_occlusion_pool_create(device, 4u, &error_) != NULL, "occlusion query pools");
    btrc_gpu_batch_discard(batch);
    btrc_gpu_device_close(device);
    printf("PASS without render\n");
}

int main(void) {
    BtrcGpuDevice* device;
    btrc_gpu_fake_install();
    device = front_open_device();
    test_textures_and_samplers(device);
    btrc_gpu_fake_reset();
    test_render_passes(device);
    btrc_gpu_fake_reset();
    test_draws(device);
    btrc_gpu_fake_reset();
    test_specialization_retry(device);
    btrc_gpu_fake_reset();
    test_surfaces(device);
    btrc_gpu_fake_reset();
    test_surface_color_spaces(device);
    btrc_gpu_fake_reset();
    test_damaged_present(device);
    btrc_gpu_fake_reset();
    test_cross_stage_storage_buffers(device);
    btrc_gpu_fake_reset();
    test_occlusion_queries(device);
    btrc_gpu_fake_reset();
    test_dimensions_slots_and_ds_aspects(device);
    btrc_gpu_device_close(device);
    test_dmabuf_import();
    test_shared_texture();
    test_general_blend_and_depth_only();
    test_without_render();
    return front_finish("front_render");
}
