/* Exercise the actual private batch and retirement code with a controlled
 * timeline. The test replaces only realloc and the two Vulkan callbacks it
 * needs. No loader or GPU is required. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static unsigned growths;
static bool refuseGrowth;

static void* probe_grow(void* memory, size_t bytes) {
    growths++;
    return refuseGrowth ? NULL : realloc(memory, bytes);
}

#define realloc probe_grow
#include "VulkanDriver.c"
#undef realloc

#define CHECK(test) do { if (!(test)) { fprintf(stderr, "FAIL %d: %s\n", __LINE__, #test); exit(1); } } while (0)

static uint64_t completed;
static unsigned destroyed;
static unsigned released;
static unsigned descriptorPoolsCreated;
static unsigned descriptorSetsAllocated;
static unsigned descriptorSetsFreed;
static unsigned descriptorSetsUpdated;
static unsigned descriptorSetsBound;
static unsigned pushDescriptorsCalled;
static uint32_t lastDynamicOffset;
static uint32_t lastDynamicCount;
static uint32_t lastSet;
static unsigned fencesCreated;
static unsigned fencesReset;
static unsigned fencesDestroyed;
static unsigned queuePresents;
static unsigned lastPresentDamageCount;
static VkRectLayerKHR lastPresentRects[BTRC_GPU_MAX_DAMAGE_RECTS];
static bool lastPresentHadRegions;
static VkResult probe_queue_present(VkQueue queue, const VkPresentInfoKHR* info) {
    (void)queue;
    queuePresents++;
    lastPresentHadRegions = false;
    lastPresentDamageCount = 0u;
    const VkBaseInStructure* next = (const VkBaseInStructure*)info->pNext;
    while (next != NULL) {
        if (next->sType == VK_STRUCTURE_TYPE_PRESENT_REGIONS_KHR) {
            const VkPresentRegionsKHR* regions = (const VkPresentRegionsKHR*)next;
            lastPresentHadRegions = true;
            if (regions->swapchainCount > 0u && regions->pRegions != NULL) {
                lastPresentDamageCount = regions->pRegions[0].rectangleCount;
                uint32_t copy = lastPresentDamageCount < BTRC_GPU_MAX_DAMAGE_RECTS ? lastPresentDamageCount : BTRC_GPU_MAX_DAMAGE_RECTS;
                for (uint32_t i = 0u; i < copy; i++) {
                    lastPresentRects[i] = regions->pRegions[0].pRectangles[i];
                }
            }
            break;
        }
        next = next->pNext;
    }
    return VK_SUCCESS;
}
static VkResult probe_create_command_pool(VkDevice device, const VkCommandPoolCreateInfo* info, const VkAllocationCallbacks* alloc, VkCommandPool* out) {
    (void)device; (void)info; (void)alloc;
    *out = (VkCommandPool)(uintptr_t)0x301u;
    return VK_SUCCESS;
}
static VkResult probe_reset_command_pool(VkDevice device, VkCommandPool pool, VkCommandPoolResetFlags flags) {
    (void)device; (void)pool; (void)flags;
    return VK_SUCCESS;
}
static VkResult probe_allocate_command_buffers(VkDevice device, const VkCommandBufferAllocateInfo* info, VkCommandBuffer* out) {
    (void)device; (void)info;
    *out = (VkCommandBuffer)(uintptr_t)0x302u;
    return VK_SUCCESS;
}
static VkResult probe_begin_command_buffer(VkCommandBuffer cmd, const VkCommandBufferBeginInfo* info) {
    (void)cmd; (void)info;
    return VK_SUCCESS;
}
static VkResult probe_end_command_buffer(VkCommandBuffer cmd) {
    (void)cmd;
    return VK_SUCCESS;
}
static void probe_cmd_pipeline_barrier(VkCommandBuffer cmd, VkPipelineStageFlags s, VkPipelineStageFlags d, VkDependencyFlags f, uint32_t m, const VkMemoryBarrier* mb, uint32_t b, const VkBufferMemoryBarrier* bb, uint32_t i, const VkImageMemoryBarrier* ib) {
    (void)cmd; (void)s; (void)d; (void)f; (void)m; (void)mb; (void)b; (void)bb; (void)i; (void)ib;
}
static VkResult probe_queue_submit(VkQueue queue, uint32_t count, const VkSubmitInfo* submits, VkFence fence) {
    (void)queue; (void)count; (void)submits; (void)fence;
    return VK_SUCCESS;
}
static void probe_destroy_command_pool(VkDevice device, VkCommandPool pool, const VkAllocationCallbacks* alloc) {
    (void)device; (void)pool; (void)alloc;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_counter(VkDevice device, VkSemaphore semaphore, uint64_t* out) {
    (void)device;
    (void)semaphore;
    *out = completed;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy(VkDevice device, VkBuffer buffer, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)buffer;
    (void)allocator;
    destroyed++;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_create_descriptor_pool(VkDevice device, const VkDescriptorPoolCreateInfo* info, const VkAllocationCallbacks* allocator, VkDescriptorPool* out) {
    (void)device;
    (void)info;
    (void)allocator;
    descriptorPoolsCreated++;
    *out = (VkDescriptorPool)(uintptr_t)descriptorPoolsCreated;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy_descriptor_pool(VkDevice device, VkDescriptorPool pool, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)pool;
    (void)allocator;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_allocate_descriptor_sets(VkDevice device, const VkDescriptorSetAllocateInfo* info, VkDescriptorSet* out) {
    (void)device;
    (void)info;
    descriptorSetsAllocated++;
    *out = (VkDescriptorSet)(uintptr_t)(0x100u + descriptorSetsAllocated);
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_free_descriptor_sets(VkDevice device, VkDescriptorPool pool, uint32_t count, const VkDescriptorSet* sets) {
    (void)device;
    (void)pool;
    (void)sets;
    descriptorSetsFreed += count;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL probe_update_descriptor_sets(VkDevice device, uint32_t writeCount, const VkWriteDescriptorSet* writes, uint32_t copyCount, const VkCopyDescriptorSet* copies) {
    (void)device;
    (void)writeCount;
    (void)writes;
    (void)copyCount;
    (void)copies;
    descriptorSetsUpdated++;
}

static VKAPI_ATTR void VKAPI_CALL probe_cmd_bind_pipeline(VkCommandBuffer cmd, VkPipelineBindPoint point, VkPipeline pipeline) {
    (void)cmd;
    (void)point;
    (void)pipeline;
}

static VKAPI_ATTR void VKAPI_CALL probe_cmd_bind_descriptor_sets(VkCommandBuffer cmd, VkPipelineBindPoint point, VkPipelineLayout layout, uint32_t firstSet, uint32_t setCount, const VkDescriptorSet* sets, uint32_t dynamicCount, const uint32_t* dynamicOffsets) {
    (void)cmd;
    (void)point;
    (void)layout;
    lastSet = firstSet;
    (void)setCount;
    (void)sets;
    descriptorSetsBound++;
    lastDynamicCount = dynamicCount;
    lastDynamicOffset = dynamicCount > 0 ? dynamicOffsets[0] : 0u;
}

static VKAPI_ATTR void VKAPI_CALL probe_cmd_push_descriptor_set(VkCommandBuffer cmd, VkPipelineBindPoint point, VkPipelineLayout layout, uint32_t set, uint32_t writeCount, const VkWriteDescriptorSet* writes) {
    (void)cmd;
    (void)point;
    (void)layout;
    (void)set;
    (void)writeCount;
    (void)writes;
    pushDescriptorsCalled++;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy_set_layout(VkDevice device, VkDescriptorSetLayout layout, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)layout;
    (void)allocator;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy_pipeline_layout(VkDevice device, VkPipelineLayout layout, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)layout;
    (void)allocator;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy_pipeline(VkDevice device, VkPipeline pipeline, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)pipeline;
    (void)allocator;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_create_fence(VkDevice device, const VkFenceCreateInfo* info, const VkAllocationCallbacks* allocator, VkFence* out) {
    (void)device;
    (void)info;
    (void)allocator;
    fencesCreated++;
    *out = (VkFence)(uintptr_t)(0x200u + fencesCreated);
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_reset_fences(VkDevice device, uint32_t count, const VkFence* fences) {
    (void)device;
    (void)fences;
    fencesReset += count;
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL probe_get_fence_status(VkDevice device, VkFence fence) {
    (void)device;
    (void)fence;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL probe_destroy_fence(VkDevice device, VkFence fence, const VkAllocationCallbacks* allocator) {
    (void)device;
    (void)fence;
    (void)allocator;
    fencesDestroyed++;
}

static void probe_release(void* bytes, uint64_t size, void* context) {
    CHECK(bytes == &released && size == sizeof released && context == &destroyed);
    released++;
}

static BtrcGpuBatch* begin(BtrcGpuDevice* device) {
    BtrcGpuError error = {0};
    BtrcGpuBatch* batch = bvk_batch_begin(device, &error);
    CHECK(batch != NULL && !batch->exhausted && batch->objectCount == 0u);
    return batch;
}

/* Every record starts with room for eight two-resource copies. Replay
 * on different records, including one more than the free list retains. */
static void check_pool(BtrcGpuDevice* device) {
    BtrcGpuBatch* batches[BVK_RECORD_POOL + 1u];
    BvkObject resources[16] = {0};
    for (unsigned round = 0; round < 2; ++round) {
        for (unsigned i = 0; i <= BVK_RECORD_POOL; ++i) {
            BtrcGpuBatch* batch = begin(device);
            batches[i] = batch;
            CHECK(batch->objects == batch->inlineObjects && batch->objectCapacity >= 16u);
            CHECK(bvk_batch_reference(batch, NULL) && batch->objectCount == 0u);
            for (unsigned j = 0; j < 16u; ++j) {
                CHECK(bvk_batch_reference(batch, &resources[j]));
                CHECK(resources[j].uses == i + 1u && batch->objects[j] == &resources[j]);
            }
        }
        for (unsigned i = 0; i <= BVK_RECORD_POOL; ++i) {
            bvk_batch_discard(batches[round ? BVK_RECORD_POOL - i : i]);
            for (unsigned j = 0; j < 16u; ++j) { CHECK(resources[j].uses == BVK_RECORD_POOL - i); }
        }
        CHECK(device->freeBatchCount == BVK_RECORD_POOL && growths == 0u);
    }
}

/* Fail the second hold of a command. The earlier hold remains valid and
 * must retire exactly once, including the references to repeated objects. */
static void check_partial_failure(BtrcGpuDevice* device) {
    BtrcGpuBatch* batch = begin(device);
    BtrcGpuBuffer src = {0};
    BtrcGpuBuffer dst = {0};
    BtrcGpuError error = {0};
    CHECK(bvk_batch_copy_buffer(batch, &src, 0, &dst, 0, 4, &error));
    while (batch->objectCount + 1u < batch->objectCapacity) { CHECK(bvk_reference_buffer(batch, &src)); }
    unsigned prior = growths;
    refuseGrowth = true;
    CHECK(!bvk_batch_copy_buffer(batch, &src, 0, &dst, 0, 4, &error));
    refuseGrowth = false;
    CHECK(growths == prior + 1u && error.status == BTRC_GPU_OUT_OF_MEMORY && batch->exhausted);
    CHECK(batch->objects == batch->inlineObjects && batch->objectCount == BVK_INLINE_REFERENCES);
    CHECK(src.object.uses == BVK_INLINE_REFERENCES - 1u && dst.object.uses == 1u);
    bvk_batch_discard(batch);
    CHECK(src.object.uses == 0u && dst.object.uses == 0u);
}

static void check_spill(BtrcGpuDevice* device) {
    BvkObject resources[2 * BVK_INLINE_REFERENCES + 1] = {0};
    BvkObject saturated = {.uses = UINT32_MAX};
    BtrcGpuBatch* batch = begin(device);
    CHECK(!bvk_batch_reference(batch, &saturated) && saturated.uses == UINT32_MAX && batch->objectCount == 0u);
    unsigned prior = growths;
    for (unsigned i = 0; i < 2u * BVK_INLINE_REFERENCES; ++i) { CHECK(bvk_batch_reference(batch, &resources[i])); }
    CHECK(growths == prior + 1u && batch->objects != batch->inlineObjects);
    BvkObject** first = batch->objects;
    refuseGrowth = true;
    CHECK(!bvk_batch_reference(batch, &resources[2u * BVK_INLINE_REFERENCES]));
    refuseGrowth = false;
    CHECK(batch->objects == first && batch->objectCapacity == 2u * BVK_INLINE_REFERENCES);
    CHECK(batch->objectCount == batch->objectCapacity && resources[2u * BVK_INLINE_REFERENCES].uses == 0u);
    CHECK(bvk_batch_reference(batch, &resources[2u * BVK_INLINE_REFERENCES]));
    CHECK(growths == prior + 3u);
    BvkObject** retained = batch->objects;
    for (unsigned i = 0; i <= 2u * BVK_INLINE_REFERENCES; ++i) {
        CHECK(batch->objects[i] == &resources[i] && resources[i].uses == 1u);
    }
    bvk_batch_discard(batch);
    prior = growths;
    BtrcGpuBatch* next = begin(device);
    CHECK(next == batch && next->objects == retained);
    for (unsigned i = 0; i <= 2u * BVK_INLINE_REFERENCES; ++i) {
        CHECK(resources[i].uses == 0u);
        CHECK(bvk_batch_reference(next, &resources[i]));
    }
    CHECK(growths == prior);
    bvk_batch_discard(next);
    for (unsigned i = 0; i <= 2u * BVK_INLINE_REFERENCES; ++i) { CHECK(resources[i].uses == 0u); }
}

/* One resource outlives its owner and remains in use by an inline record
 * after the spilled record is retired. Only the second completion frees it. */
static void check_retirement(BtrcGpuDevice* device) {
    BtrcGpuBuffer* buffer = calloc(1, sizeof *buffer);
    CHECK(buffer != NULL);
    buffer->device = device;
    buffer->object.kind = BVK_KIND_BUFFER;
    buffer->release = probe_release;
    buffer->releaseContext = &destroyed;
    buffer->hostBytes = &released;
    buffer->size = sizeof released;
    BtrcGpuBatch* a = begin(device);
    BtrcGpuBatch* b = begin(device);
    CHECK(a->objects != a->inlineObjects && b->objects == b->inlineObjects);
    for (unsigned i = 0; i < BVK_INLINE_REFERENCES + 1u; ++i) { CHECK(bvk_reference_buffer(a, buffer)); }
    CHECK(bvk_reference_buffer(b, buffer));
    a->submittedToQueue = true;
    b->submittedToQueue = true;
    a->value = 1;
    b->value = 2;
    a->next = b;
    device->pendingHead = a;
    device->pendingTail = b;
    bvk_buffer_destroy(buffer);
    CHECK(buffer->object.destroyed && released == 0u && destroyed == 0u);
    completed = 1;
    bvk_collect(device);
    CHECK(device->pendingHead == b && buffer->object.uses == 1u && destroyed == 0u && released == 0u);
    completed = 2;
    bvk_collect(device);
    CHECK(device->pendingHead == NULL && device->pendingTail == NULL && destroyed == 1u && released == 1u);
}

/* Verify push descriptors allocate zero sets, cached stages reuse one set
 * across changing dynamic uniform offsets, and pipeline teardown frees cached
 * sets before destroying the layout. */
static void check_descriptor_cache_and_push(BtrcGpuDevice* device) {
    static const BtrcGpuBindingDescriptor vertBindings[2] = {
        {.slot = 0u, .kind = BTRC_GPU_BINDING_UNIFORM_BLOCK, .access = BTRC_GPU_ACCESS_READ},
        {.slot = 1u, .kind = BTRC_GPU_BINDING_BUFFER, .access = BTRC_GPU_ACCESS_READ},
    };
    static const BtrcGpuBindingDescriptor fragBindings[2] = {
        {.slot = 0u, .kind = BTRC_GPU_BINDING_UNIFORM_BLOCK, .access = BTRC_GPU_ACCESS_READ},
        {.slot = 1u, .kind = BTRC_GPU_BINDING_SAMPLED_TEXTURE, .access = BTRC_GPU_ACCESS_READ},
    };
    BtrcGpuShaderDescriptor vert = {.stage = BTRC_GPU_STAGE_VERTEX, .bindings = vertBindings, .bindingCount = 2u, .uniformSize = 64u};
    BtrcGpuShaderDescriptor frag = {.stage = BTRC_GPU_STAGE_PIXEL, .bindings = fragBindings, .bindingCount = 2u, .uniformSize = 64u};
    BtrcGpuPipeline* pipeline = calloc(1, sizeof *pipeline);
    CHECK(pipeline != NULL);
    pipeline->object.kind = BVK_KIND_PIPELINE;
    pipeline->object.id = ++device->nextObjectId;
    pipeline->device = device;
    pipeline->bindPoint = VK_PIPELINE_BIND_POINT_COMPUTE; /* bypasses render-variant lookup */
    pipeline->pipeline = (VkPipeline)(uintptr_t)0x301u;
    pipeline->layout = (VkPipelineLayout)(uintptr_t)0x302u;
    pipeline->stageCount = 2u;
    pipeline->shaders[0] = &vert;
    pipeline->shaders[1] = &frag;
    pipeline->setLayouts[0] = (VkDescriptorSetLayout)(uintptr_t)0x401u;
    pipeline->setLayouts[1] = (VkDescriptorSetLayout)(uintptr_t)0x402u;
    pipeline->pushStage[0] = false;
    pipeline->pushStage[1] = true;
    pipeline->dynamicUniform[0] = true;
    pipeline->dynamicUniform[1] = false;

    BtrcGpuBuffer instances = {.object = {.kind = BVK_KIND_BUFFER, .id = ++device->nextObjectId}, .buffer = (VkBuffer)(uintptr_t)0x501u, .size = 4096u};
    BtrcGpuTexture atlas = {.object = {.kind = BVK_KIND_TEXTURE, .id = ++device->nextObjectId}, .view = (VkImageView)(uintptr_t)0x502u};
    BtrcGpuBoundResource resources[3] = {
        {.slot = 1u, .stage = BTRC_GPU_STAGE_VERTEX, .buffer = &instances, .offset = 0u, .size = 4096u},
        {.slot = 1u, .stage = BTRC_GPU_STAGE_PIXEL, .texture = &atlas},
        {.slot = 1u, .stage = BTRC_GPU_STAGE_GEOMETRY, .buffer = &instances, .offset = 0u, .size = 4096u},
    };
    BvkBindings bindings = {
        .pipeline = pipeline,
        .resources = resources,
        .resourceCount = 2u,
        .uniformBuffer = {(VkBuffer)(uintptr_t)0x601u, (VkBuffer)(uintptr_t)0x601u},
        .uniformBufferId = {++device->nextObjectId, 0u},
    };
    bindings.uniformBufferId[1] = bindings.uniformBufferId[0];

    BtrcGpuBatch* batch = begin(device);
    BvkEncoder encoder = {.batch = batch, .device = device, .commands = (VkCommandBuffer)(uintptr_t)0x701u};
    BtrcGpuError error = {0};
    for (uint32_t draw = 0u; draw < 64u; draw++) {
        bindings.uniformOffset[0] = (VkDeviceSize)draw * 256u;
        bindings.uniformOffset[1] = (VkDeviceSize)draw * 256u + 64u;
        CHECK(bvk_bind(&encoder, &bindings, &error));
        CHECK(lastDynamicCount == 1u && lastDynamicOffset == draw * 256u);
    }
    CHECK(pushDescriptorsCalled == 64u);
    CHECK(descriptorSetsAllocated == 1u && descriptorSetsUpdated == 1u && descriptorSetsBound == 64u);

    /* Identical bindings in vertex and geometry must occupy separate sets.
     * Updating the geometry offset should still reuse both cached sets. */
    BtrcGpuShaderDescriptor geometry = vert;
    geometry.stage = BTRC_GPU_STAGE_GEOMETRY;
    CHECK(bvk_shader_stage(geometry.stage) == VK_SHADER_STAGE_GEOMETRY_BIT);
    CHECK(bvk_pipeline_stage(geometry.stage) == VK_PIPELINE_STAGE_GEOMETRY_SHADER_BIT);
    pipeline->shaders[2] = &geometry;
    pipeline->stageCount = 3u;
    pipeline->setLayouts[2] = (VkDescriptorSetLayout)(uintptr_t)0x403u;
    pipeline->dynamicUniform[2] = true;
    bindings.resourceCount = 3u;
    bindings.uniformBuffer[2] = bindings.uniformBuffer[0];
    bindings.uniformBufferId[2] = bindings.uniformBufferId[0];
    for (uint32_t draw = 0u; draw < 2u; draw++) {
        bindings.uniformOffset[2] = (VkDeviceSize)draw * 256u;
        CHECK(bvk_bind(&encoder, &bindings, &error));
        CHECK(lastSet == 2u && lastDynamicCount == 1u && lastDynamicOffset == draw * 256u);
        CHECK(descriptorSetsAllocated == 2u && descriptorSetsUpdated == 2u);
    }
    bvk_batch_discard(batch);
    bvk_pipeline_free(pipeline);
    CHECK(descriptorSetsFreed == 2u);
}

/* Non-timeline fallback reuses pooled VkFence objects across sequential submits. */
static void check_sync_pool(BtrcGpuDevice* device) {
    BtrcGpuError error = {0};
    for (uint64_t i = 1u; i <= 32u; i++) {
        BvkSync* sync = bvk_sync_take(device, i, &error);
        CHECK(sync != NULL && sync->fence != VK_NULL_HANDLE);
        sync->submitted = true;
        bvk_sync_release(device, sync);
    }
    CHECK(fencesCreated == 1u && fencesReset == 31u && fencesDestroyed == 0u && device->freeSyncCount == 1u);
    device->closing = true;
    while (device->freeSyncs != NULL) {
        BvkSync* sync = device->freeSyncs;
        device->freeSyncs = sync->nextFree;
        device->vk.DestroyFence(device->device, sync->fence, NULL);
        free(sync);
    }
    device->freeSyncCount = 0u;
    CHECK(fencesDestroyed == 1u);
}

/* Incremental present attaches VkPresentRegionsKHR with clamped damage rects
 * to VkPresentInfoKHR.pNext and tracks per-image presentSerial for bufferAge. */
static void check_incremental_present(BtrcGpuDevice* device) {
    BtrcGpuError error = {0};
    BtrcGpuTexture img0 = {0};
    BtrcGpuTexture img1 = {0};
    BvkImageUse use0 = {0};
    BvkImageUse use1 = {0};
    img0.object.kind = BVK_KIND_TEXTURE;
    img0.object.id = ++device->nextObjectId;
    img0.device = device;
    img0.layers = 1u;
    img0.mips = 1u;
    img0.aspect = VK_IMAGE_ASPECT_COLOR_BIT;
    img0.uses = &use0;
    img1.object.kind = BVK_KIND_TEXTURE;
    img1.object.id = ++device->nextObjectId;
    img1.device = device;
    img1.layers = 1u;
    img1.mips = 1u;
    img1.aspect = VK_IMAGE_ASPECT_COLOR_BIT;
    img1.uses = &use1;

    BtrcGpuTexture* images[2] = {&img0, &img1};
    uint64_t serials[2] = {0u, 0u};
    BtrcGpuSurface surface = {0};
    surface.device = device;
    surface.swapchain = (VkSwapchainKHR)(uintptr_t)0x401u;
    surface.rendered = (VkSemaphore)(uintptr_t)0x402u;
    surface.images = images;
    surface.imagePresentSerial = serials;
    surface.imageCount = 2u;
    surface.width = 128u;
    surface.height = 96u;
    surface.format = BTRC_GPU_FORMAT_BGRA8_UNORM;
    surface.presentMode = VK_PRESENT_MODE_FIFO_KHR;

    device->incrementalPresent = true;
    device->queue = (VkQueue)(uintptr_t)0x403u;
    device->timeline = (VkSemaphore)(uintptr_t)0x404u;

    /* Present image 0 with two damage rectangles (second extends past edge). */
    surface.current = 0u;
    surface.holding = true;
    BtrcGpuBatch* batch = bvk_batch_begin(device, &error);
    CHECK(batch != NULL);
    BtrcGpuDamageRect rects[2] = {
        {10u, 20u, 30u, 40u},
        {100u, 50u, 200u, 100u},
    };
    CHECK(bvk_batch_present_damaged(batch, &surface, rects, 2u, &error));
    BtrcGpuFence* fence1 = bvk_batch_submit(batch, &error);
    CHECK(fence1 != NULL);
    CHECK(queuePresents == 1u && lastPresentHadRegions && lastPresentDamageCount == 2u);
    CHECK(lastPresentRects[0].offset.x == 10 && lastPresentRects[0].offset.y == 20 && lastPresentRects[0].extent.width == 30u && lastPresentRects[0].extent.height == 40u);
    CHECK(lastPresentRects[1].offset.x == 100 && lastPresentRects[1].offset.y == 50 && lastPresentRects[1].extent.width == 28u && lastPresentRects[1].extent.height == 46u);
    CHECK(surface.presentSerial == 1u && serials[0] == 1u && serials[1] == 0u);

    /* Present image 1 full-frame (no VkPresentRegionsKHR attached). */
    surface.current = 1u;
    surface.holding = true;
    batch = bvk_batch_begin(device, &error);
    CHECK(batch != NULL);
    CHECK(bvk_batch_present(batch, &surface, &error));
    BtrcGpuFence* fence2 = bvk_batch_submit(batch, &error);
    CHECK(fence2 != NULL);
    CHECK(queuePresents == 2u && !lastPresentHadRegions);
    CHECK(surface.presentSerial == 2u && serials[0] == 1u && serials[1] == 2u);

    /* Re-acquiring image 0 while already holding reports bufferAge == 2. */
    surface.current = 0u;
    surface.holding = true;
    BtrcGpuSurfaceFrame acquired = {0};
    CHECK(bvk_surface_acquire(&surface, &acquired, &error));
    CHECK(acquired.bufferAge == 2u);

    /* Retire pending submissions before destroying local stack textures. */
    completed = atomic_load(&device->submitted);
    bvk_collect(device);
    bvk_fence_destroy(fence1);
    bvk_fence_destroy(fence2);
    for (uint32_t i = 0u; i < device->freeCommandSetCount; i++) {
        device->vk.DestroyCommandPool(device->device, device->freeCommandSets[i].pool, NULL);
    }
    free(device->freeCommandSets);
    device->freeCommandSets = NULL;
    device->freeCommandSetCount = 0u;
    device->freeCommandSetCapacity = 0u;
}

int main(void) {
    BtrcGpuDevice device = {0};
    device.device = (VkDevice)(uintptr_t)0x1u;
    device.hasTimeline = true;
    device.pushDescriptors = true;
    atomic_init(&device.lost, false);
#if defined(_WIN32)
    InitializeCriticalSection(&device.fenceLock);
#else
    pthread_mutex_init(&device.fenceLock, NULL);
#endif
    device.fenceLockReady = true;
    device.vk.GetSemaphoreCounterValue = probe_counter;
    device.vk.DestroyBuffer = probe_destroy;
    device.vk.CreateDescriptorPool = probe_create_descriptor_pool;
    device.vk.DestroyDescriptorPool = probe_destroy_descriptor_pool;
    device.vk.AllocateDescriptorSets = probe_allocate_descriptor_sets;
    device.vk.FreeDescriptorSets = probe_free_descriptor_sets;
    device.vk.UpdateDescriptorSets = probe_update_descriptor_sets;
    device.vk.CmdBindPipeline = probe_cmd_bind_pipeline;
    device.vk.CmdBindDescriptorSets = probe_cmd_bind_descriptor_sets;
    device.vk.CmdPushDescriptorSetKHR = probe_cmd_push_descriptor_set;
    device.vk.DestroyDescriptorSetLayout = probe_destroy_set_layout;
    device.vk.DestroyPipelineLayout = probe_destroy_pipeline_layout;
    device.vk.DestroyPipeline = probe_destroy_pipeline;
    device.vk.CreateFence = probe_create_fence;
    device.vk.ResetFences = probe_reset_fences;
    device.vk.GetFenceStatus = probe_get_fence_status;
    device.vk.DestroyFence = probe_destroy_fence;
    device.vk.CreateCommandPool = probe_create_command_pool;
    device.vk.ResetCommandPool = probe_reset_command_pool;
    device.vk.DestroyCommandPool = probe_destroy_command_pool;
    device.vk.AllocateCommandBuffers = probe_allocate_command_buffers;
    device.vk.BeginCommandBuffer = probe_begin_command_buffer;
    device.vk.EndCommandBuffer = probe_end_command_buffer;
    device.vk.CmdPipelineBarrier = probe_cmd_pipeline_barrier;
    device.vk.QueueSubmit = probe_queue_submit;
    device.vk.QueuePresentKHR = probe_queue_present;
    check_pool(&device);
    check_partial_failure(&device);
    check_spill(&device);
    check_retirement(&device);
    check_descriptor_cache_and_push(&device);
    check_incremental_present(&device);
    check_sync_pool(&device);
    free(device.descriptorCache);
    bvk_records_free(&device);
#if defined(_WIN32)
    DeleteCriticalSection(&device.fenceLock);
#else
    pthread_mutex_destroy(&device.fenceLock);
#endif
    CHECK(device.freeBatches == NULL && device.freeBatchCount == 0u && destroyed == 1u && released == 1u);
    puts("PASS Vulkan inline references, spill, cancellation and retirement");
    return 0;
}
