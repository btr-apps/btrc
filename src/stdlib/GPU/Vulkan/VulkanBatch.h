/* Batches of the btrc Vulkan backend: recording, encoding with barriers,
 * submission and fences.
 *
 * Private to VulkanDriver.c, which includes this file once after its records
 * and resource functions. A batch records commands into its own list and
 * copies everything a command's argument pack points at. `batch_submit`
 * encodes the list into one Vulkan command buffer; that is where every
 * barrier and layout transition is decided, from the device's record of each
 * resource's last use, so batches recorded side by side still transition
 * resources in the order they are submitted.
 *
 * Nothing here allocates once a frame loop is warm. A retired batch record
 * goes back to the device with its arrays and its memory arena, and the next
 * batch_begin takes it again; command pools keep their command buffer, the
 * encoder's scratch lives on the device, framebuffers are cached per
 * attachment set, descriptor pools are reset and reused, and fence records
 * come from a pool.
 */
#ifndef BTRC_GPU_VULKAN_BATCH_H
#define BTRC_GPU_VULKAN_BATCH_H

/* A copied argument pack: the pipeline, the bound resources, and where each
 * stage's uniform block image sits in the staging ring. */
typedef struct BvkBindings {
    BtrcGpuPipeline* pipeline;
    BtrcGpuBoundResource* resources;
    uint32_t resourceCount;
    VkBuffer uniformBuffer[3];
    uint64_t uniformBufferId[3];
    VkDeviceSize uniformOffset[3];
} BvkBindings;

typedef struct BvkCommand {
    uint32_t kind;
    union {
        struct {
            BvkBindings bindings;
            uint32_t x;
            uint32_t y;
            uint32_t z;
            BtrcGpuBuffer* indirect; /* NULL for a direct dispatch */
            uint64_t offset;
        } dispatch;
        struct {
            BtrcGpuBuffer* source;
            BtrcGpuBuffer* destination;
            uint64_t sourceOffset;
            uint64_t destinationOffset;
            uint64_t size;
        } copyBuffer;
        struct {
            BtrcGpuTextureRegion source;
            BtrcGpuTextureRegion destination;
        } copyTexture;
        struct {
            BtrcGpuBuffer* buffer;
            BtrcGpuTexelLayout layout;
            BtrcGpuTextureRegion region;
        } copyTexels;
        BtrcGpuTexture* mipmaps;
        BtrcGpuRenderPassDescriptor* pass;
        struct {
            float x;
            float y;
            float width;
            float height;
            float minDepth;
            float maxDepth;
        } viewport;
        struct {
            uint32_t x;
            uint32_t y;
            uint32_t width;
            uint32_t height;
        } scissor;
        struct { uint32_t front; uint32_t back; } stencilReference;
        float blendConstants[4];
        struct {
            BtrcGpuTexture* texture;
            bool relinquish;
        } share;
        struct {
            BtrcGpuOcclusionPool* pool;
            uint32_t first;
            uint32_t count;
        } occlusionReset;
        struct {
            BtrcGpuOcclusionPool* pool;
            uint32_t slot;
            bool precise;
        } occlusion;
        struct {
            BtrcGpuBuffer* buffer;
            uint64_t offset;
            uint32_t index;  /* vertex buffer number */
            uint32_t format; /* BtrcGpuIndexFormat of an index buffer */
        } inputBuffer;
        struct {
            BvkBindings bindings;
            uint32_t count;
            uint32_t instances;
            uint32_t first;
            int32_t baseVertex;
            uint32_t firstInstance;
            BtrcGpuBuffer* indirect; /* NULL for a direct draw */
            uint64_t offset;
            uint32_t drawCount;
            uint32_t stride;
            bool indexed;
        } draw;
        struct {
            BtrcGpuSurface* surface;
            uint32_t damageCount;
            BtrcGpuDamageRect damage[BTRC_GPU_MAX_DAMAGE_RECTS];
        } present;
    } u;
} BvkCommand;

/* One block of a batch's arena. Blocks stay with the batch record. */
typedef struct BvkArenaBlock {
    struct BvkArenaBlock* next;
    size_t size;
    size_t used;
    max_align_t bytes[];
} BvkArenaBlock;


/* The initial eight copy commands can each retain a source and a target.
 * Every new batch has room for these, regardless of which record retires
 * first. Larger lists stay with their record across subsequent uses. */
#define BVK_INLINE_REFERENCES 16u

typedef struct BvkReadbackHint {
    BtrcGpuBuffer* buffer;
    uint64_t offset;
    uint64_t size;
} BvkReadbackHint;

struct BtrcGpuBatch {
    BtrcGpuDevice* device;
    BtrcGpuBatch* next;
    BtrcGpuBatch* nextFree;
    BvkCommand* commands;
    uint32_t commandCount;
    uint32_t commandCapacity;
    BvkReadbackHint* readbackHints;
    uint32_t readbackHintCount;
    uint32_t readbackHintCapacity;
    /* Memory the commands point at: a bump arena reset when the batch retires. */
    BvkArenaBlock* arena;
    BvkArenaBlock* arenaCurrent;
    /* Every object a command references, once per reference. */
    BvkObject* inlineObjects[BVK_INLINE_REFERENCES];
    BvkObject** objects;
    uint32_t objectCount;
    uint32_t objectCapacity;
    /* Staging ring chunks holding this batch's uniform block images. */
    BvkChunk* chunks;
    BvkCommandSet commandSet;
    uint32_t querySlot;        /* BVK_QUERY_SLOTS when the batch has no timestamps */
    VkDescriptorPool* descriptorPools;
    uint32_t descriptorPoolCount;
    uint32_t descriptorPoolCapacity;
    VkFramebuffer* framebuffers;
    uint32_t framebufferCount;
    uint32_t framebufferCapacity;
    uint64_t value;            /* the timeline value its submission signals */
    BvkSync* sync;             /* per-submission VkFence when !device->hasTimeline */
    BtrcGpuFence* submission; /* retains this batch's timing until retirement */
    bool submittedToQueue;     /* true once vkQueueSubmit succeeded */
    bool exhausted;            /* a command could not be recorded: memory ran out */
};

#define BVK_INLINE_SEMAPHORES 9u /* Four waits, four presents and the timeline. */

/* One buffer's combined accesses gathered for the next command before
 * `bvk_flush`. Keeping writes and reads separate lets a command that uses one
 * buffer in multiple roles (such as a storage binding and an indirect argument
 * buffer) emit one barrier from the buffer's prior committed state without a
 * read role hiding the command's writes from later commands. */
typedef struct BvkPendingBuffer {
    BtrcGpuBuffer* buffer;
    VkPipelineStageFlags writeStages;
    VkAccessFlags writeAccess;
    VkPipelineStageFlags readStages;
    VkAccessFlags readAccess;
} BvkPendingBuffer;

typedef struct BvkPendingImage {
    BtrcGpuTexture* texture;
    uint32_t level;
    uint32_t slice;
    VkImageLayout layout;
    VkPipelineStageFlags writeStages;
    VkAccessFlags writeAccess;
    VkPipelineStageFlags readStages;
    VkAccessFlags readAccess;
} BvkPendingImage;

typedef struct BvkPresentRequest {
    BtrcGpuSurface* surface;
    uint32_t damageCount;
    BtrcGpuDamageRect damage[BTRC_GPU_MAX_DAMAGE_RECTS];
} BvkPresentRequest;

typedef struct BvkEncoder {
    BtrcGpuBatch* batch;
    BtrcGpuDevice* device;
    VkCommandBuffer commands;
    /* Resource uses gathered for the next command, resolved in `bvk_flush`. */
    BvkPendingBuffer* pendingBuffers;
    uint32_t pendingBufferCount;
    uint32_t pendingBufferCapacity;
    BvkPendingImage* pendingImages;
    uint32_t pendingImageCount;
    uint32_t pendingImageCapacity;
    /* Barriers emitted by `bvk_flush` for the next command. */
    VkBufferMemoryBarrier* bufferBarriers;
    uint32_t bufferBarrierCount;
    uint32_t bufferBarrierCapacity;
    VkImageMemoryBarrier* imageBarriers;
    uint32_t imageBarrierCount;
    uint32_t imageBarrierCapacity;
    VkPipelineStageFlags sourceStages;
    VkPipelineStageFlags destinationStages;
    /* Mirrored SHARED buffers this batch writes. */
    BtrcGpuBuffer** written;
    uint32_t writtenCount;
    uint32_t writtenCapacity;
    /* Swapchains whose image this batch touches first, and those it presents. */
    BtrcGpuSurface** waits;
    uint32_t waitCount;
    uint32_t waitCapacity;
    BvkPresentRequest* presents;
    uint32_t presentCount;
    uint32_t presentCapacity;
    /* Reuse scratch for submissions that outgrow the inline arrays. */
    VkSemaphore* semaphores;
    uint32_t semaphoreCapacity;
    uint64_t* semaphoreValues;
    uint32_t valueCapacity;
    VkPipelineStageFlags* waitStages;
    uint32_t stageCapacity;
    /* The open render pass's target size, and the color targets it resolves. */
    uint32_t width;
    uint32_t height;
    uint32_t resolveMask;
    bool exhausted;
} BvkEncoder;

static uint64_t bvk_stage_alignment(const BtrcGpuDevice* device) { return device->limits.minStorageBufferOffsetAlignment; }
static uint64_t bvk_chunk_capacity(void) { return BVK_CHUNK_SIZE; }
static uint32_t bvk_batch_capacity(void) { return BVK_RECORD_POOL; }

static bool bvk_map_chunk(BtrcGpuDevice* device, BvkChunk* chunk, BtrcGpuError* error) {
    void* mapped = NULL;
    const VkMemoryPropertyFlags host = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    if (!bvk_buffer_allocate(device, chunk->size, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, host, 0,
                             &chunk->buffer, &chunk->memory, &chunk->memorySize, &mapped, error)) { return false; }
    chunk->bytes = mapped;
    return true;
}

static void bvk_bind_chunk(BvkBindings* bindings, uint32_t stage, BvkChunk* chunk) {
    bindings->uniformBuffer[stage] = chunk->buffer;
}

static bool bvk_mirrored(const BtrcGpuBuffer* buffer) { return buffer->mirror != VK_NULL_HANDLE; }
static uint32_t bvk_query_capacity(void) { return BVK_QUERY_SLOTS; }
static uint32_t bvk_inline_references(void) { return BVK_INLINE_REFERENCES; }
static size_t bvk_arena_alignment(void) { return _Alignof(max_align_t); }
static unsigned char* bvk_arena_bytes(BvkArenaBlock* block) { return (unsigned char*)block->bytes; }

static uint32_t bvk_write_access(void) { return BVK_WRITE_ACCESS; }

static bool bvk_emit_buffer(BvkEncoder* encoder, BtrcGpuBuffer* buffer, uint32_t source, uint32_t destination) {
    VkBufferMemoryBarrier* grown = bvk_grow(encoder->bufferBarriers, &encoder->bufferBarrierCapacity, encoder->bufferBarrierCount + 1, sizeof *grown);
    if (grown == NULL) { return false; }
    encoder->bufferBarriers = grown;
    encoder->bufferBarriers[encoder->bufferBarrierCount++] = (VkBufferMemoryBarrier){
        .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER,
        .srcAccessMask = source,
        .dstAccessMask = destination,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .buffer = buffer->buffer,
        .offset = 0,
        .size = VK_WHOLE_SIZE,
    };
    return true;
}

static bool bvk_emit_image(BvkEncoder* encoder, const BvkPendingImage* pending, uint32_t previous, uint32_t source, uint32_t destination, bool acquire) {
    BtrcGpuTexture* texture = pending->texture;
    VkImageMemoryBarrier* grown = bvk_grow(encoder->imageBarriers, &encoder->imageBarrierCapacity, encoder->imageBarrierCount + 1, sizeof *grown);
    if (grown == NULL) { return false; }
    encoder->imageBarriers = grown;
    uint32_t externalQueue = texture->device->foreignQueue ? VK_QUEUE_FAMILY_FOREIGN_EXT : VK_QUEUE_FAMILY_EXTERNAL;
    encoder->imageBarriers[encoder->imageBarrierCount++] = (VkImageMemoryBarrier){
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = source,
        .dstAccessMask = destination,
        .oldLayout = previous,
        .newLayout = pending->layout,
        .srcQueueFamilyIndex = acquire ? externalQueue : VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = acquire ? texture->device->queueFamily : VK_QUEUE_FAMILY_IGNORED,
        .image = texture->image,
        .subresourceRange = {texture->aspect, pending->level, 1, pending->slice, 1},
    };
    return true;
}

static void bvk_emit_barriers(BvkEncoder* encoder) {
    VkPipelineStageFlags source = encoder->sourceStages != 0 ? encoder->sourceStages : (VkPipelineStageFlags)VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT;
    encoder->device->vk.CmdPipelineBarrier(encoder->commands, source, encoder->destinationStages, 0, 0, NULL, encoder->bufferBarrierCount, encoder->bufferBarriers, encoder->imageBarrierCount, encoder->imageBarriers);
}

static void bvk_reset_query(BvkEncoder* encoder, BtrcGpuOcclusionPool* pool, uint32_t slot, uint32_t count) {
    encoder->device->vk.CmdResetQueryPool(encoder->commands, pool->pool, slot, count);
}

static uint32_t bvk_buffer_kind(void) { return BVK_KIND_BUFFER; }

static void bvk_copy_mirror(BvkEncoder* encoder, BtrcGpuBuffer* buffer, uint64_t offset, uint64_t length, bool upload) {
    VkBufferCopy region = {offset, offset, length};
    encoder->device->vk.CmdCopyBuffer(encoder->commands, upload ? buffer->mirror : buffer->buffer,
                                     upload ? buffer->buffer : buffer->mirror, 1, &region);
}

static bool bvk_bind(BvkEncoder* encoder, const BvkBindings* bindings, BtrcGpuError* error);
typedef struct BvkRenderTargets {
    BvkPassKey key;
    VkImageView views[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
    VkClearValue clears[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
} BvkRenderTargets;

static uint32_t bvk_texel_width(uint32_t format) {
    return bvk_format(format).texelSize;
}

static float bvk_min_width(void) {
    return FLT_MIN;
}

static void bvk_emit_blit(BvkEncoder* encoder, BtrcGpuTexture* texture, uint32_t level, uint32_t depth);
static void bvk_emit_draw_indexed(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdDrawIndexed(encoder->commands, command->u.draw.count, command->u.draw.instances, command->u.draw.first, command->u.draw.baseVertex, command->u.draw.firstInstance);
}

static void bvk_emit_draw(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdDraw(encoder->commands, command->u.draw.count, command->u.draw.instances, command->u.draw.first, command->u.draw.firstInstance);
}

static void bvk_emit_dispatch_indirect(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdDispatchIndirect(encoder->commands, command->u.dispatch.indirect->buffer, command->u.dispatch.offset);
}

static void bvk_emit_dispatch(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdDispatch(encoder->commands, command->u.dispatch.x, command->u.dispatch.y, command->u.dispatch.z);
}

static void bvk_emit_end_render_pass(BvkEncoder* encoder) {
    encoder->device->vk.CmdEndRenderPass(encoder->commands);
}

static void bvk_emit_set_blend_constants(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdSetBlendConstants(encoder->commands, command->u.blendConstants);
}

static void bvk_emit_end_query(BvkEncoder* encoder, const BvkCommand* command) {
    encoder->device->vk.CmdEndQuery(encoder->commands, command->u.occlusion.pool->pool, command->u.occlusion.slot);
}

static void bvk_emit_indexed_indirect(BvkEncoder* encoder, const BvkCommand* command, uint64_t offset, uint32_t each) {
    encoder->device->vk.CmdDrawIndexedIndirect(encoder->commands, command->u.draw.indirect->buffer, offset, each, command->u.draw.stride);
}

static void bvk_emit_draw_indirect(BvkEncoder* encoder, const BvkCommand* command, uint64_t offset, uint32_t each) {
    encoder->device->vk.CmdDrawIndirect(encoder->commands, command->u.draw.indirect->buffer, offset, each, command->u.draw.stride);
}

static void bvk_emit_copy_buffer(BvkEncoder* encoder, const BvkCommand* command);
static void bvk_emit_copy_image(BvkEncoder* encoder, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination);
struct BvkTexelCopy;
static void bvk_emit_texels(BvkEncoder* encoder, const BvkCommand* command, const struct BvkTexelCopy* plan, bool upload);
static void bvk_emit_viewport(BvkEncoder* encoder, const BvkCommand* command, float width) {
    VkViewport viewport = {command->u.viewport.x, command->u.viewport.y, width, command->u.viewport.height, command->u.viewport.minDepth, command->u.viewport.maxDepth};
    encoder->device->vk.CmdSetViewport(encoder->commands, 0, 1, &viewport);
}

static void bvk_emit_scissor(BvkEncoder* encoder, uint32_t sx, uint32_t sy, uint32_t sw, uint32_t sh) {
    VkRect2D scissor = {{(int32_t)sx, (int32_t)sy}, {sw, sh}};
    encoder->device->vk.CmdSetScissor(encoder->commands, 0, 1, &scissor);
}

static void bvk_emit_vertex(BvkEncoder* encoder, const BvkCommand* command) {
    uint64_t offset = command->u.inputBuffer.offset;
    encoder->device->vk.CmdBindVertexBuffers(encoder->commands, command->u.inputBuffer.index, 1, &command->u.inputBuffer.buffer->buffer, &offset);
}

static void bvk_emit_index(BvkEncoder* encoder, const BvkCommand* command, uint32_t type) {
    encoder->device->vk.CmdBindIndexBuffer(encoder->commands, command->u.inputBuffer.buffer->buffer, command->u.inputBuffer.offset, type);
}

static void bvk_emit_begin_query(BvkEncoder* encoder, const BvkCommand* command, uint32_t flags) {
    encoder->device->vk.CmdBeginQuery(encoder->commands, command->u.occlusion.pool->pool, command->u.occlusion.slot, flags);
}

static void bvk_emit_stencil(BvkEncoder* encoder, uint32_t face, uint32_t reference) {
    encoder->device->vk.CmdSetStencilReference(encoder->commands, face, reference);
}

static void bvk_emit_share(BvkEncoder* encoder, BtrcGpuTexture* texture, bool release, uint32_t sourceStages, uint32_t targetStages, uint32_t source, uint32_t target) {
    BtrcGpuDevice* device = encoder->device;
    uint32_t external = device->foreignQueue ? VK_QUEUE_FAMILY_FOREIGN_EXT : VK_QUEUE_FAMILY_EXTERNAL;
    VkImageMemoryBarrier barrier = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = source,
        .dstAccessMask = target,
        .oldLayout = texture->uses[0].layout,
        .newLayout = VK_IMAGE_LAYOUT_GENERAL,
        .srcQueueFamilyIndex = release ? device->queueFamily : external,
        .dstQueueFamilyIndex = release ? external : device->queueFamily,
        .image = texture->image,
        .subresourceRange = {texture->aspect, 0, 1, 0, 1},
    };
    device->vk.CmdPipelineBarrier(encoder->commands, sourceStages, targetStages, 0, 0, NULL, 0, NULL, 1, &barrier);
}

static bool bvk_query_stamps(BtrcGpuDevice* device, uint32_t slot, uint64_t* stamps) {
    return device->vk.GetQueryPoolResults(device->device, device->timestamps, 2u * slot, 2u,
        2u * sizeof *stamps, stamps, sizeof *stamps, VK_QUERY_RESULT_64_BIT) == VK_SUCCESS;
}

static inline _Atomic(uint32_t)* bvk_fence_refs(BtrcGpuFence* f) { return &f->refs; }
static inline _Atomic(bool)* bvk_fence_report(BtrcGpuFence* f) { return &f->reportExecution; }
static inline _Atomic(uint64_t)* bvk_fence_time(BtrcGpuFence* f) { return &f->gpuNs; }
static inline _Atomic(uint64_t)* bvk_fence_previous(BtrcGpuFence* f) { return &f->previousEnd; }

static int bvk_timeline_counter(BtrcGpuDevice* device, uint64_t* done) {
    return device->vk.GetSemaphoreCounterValue(device->device, device->timeline, done);
}

static int bvk_sync_status(BtrcGpuDevice* device, BvkSync* sync) {
    return device->vk.GetFenceStatus(device->device, sync->fence);
}

_Static_assert(BTRC_GPU_EXECUTION_UNAVAILABLE == UINT64_MAX, "GPU timing sentinel changed");

static uint32_t bvk_inline_semaphores(void) {
    return BVK_INLINE_SEMAPHORES;
}

static size_t bvk_semaphore_width(void) {
    return sizeof(VkSemaphore);
}

static inline _Atomic(uint64_t)* bvk_query_word(BtrcGpuDevice* device, uint32_t slot) {
    return &device->queryGeneration[slot];
}

static void bvk_host_barrier(BvkEncoder* encoder);
static bool bvk_end_commands(BvkEncoder* encoder, BtrcGpuError* error) {
    return bvk_check(encoder->device, encoder->device->vk.EndCommandBuffer(encoder->commands), "vkEndCommandBuffer", error);
}

static bool bvk_submit_native(BvkEncoder* encoder, BvkSync* sync, uint64_t value, BtrcGpuError* error);
static int bvk_present_native(BtrcGpuDevice* device, const BvkPresentRequest* request, uint32_t count);
static uint32_t bvk_color_numeric(uint32_t format) {
    return bvk_format(format).numeric;
}

static bool bvk_attach_view(BvkRenderTargets* targets, uint32_t index, BtrcGpuTexture* texture, uint32_t layer, uint32_t level, BtrcGpuError* error) {
    targets->views[index] = bvk_texture_view(texture, layer, level, error);
    return targets->views[index] != VK_NULL_HANDLE;
}

static bool bvk_emit_render_begin(BvkEncoder* encoder, const BvkRenderTargets* targets, uint32_t count, uint32_t width, uint32_t height, BtrcGpuError* error);
static size_t bvk_descriptor_pool_width(void) {
    return sizeof(VkDescriptorPool);
}

static bool bvk_recycle_descriptor_pool(BtrcGpuBatch* batch, uint32_t index, bool keep) {
    BtrcGpuDevice* device = batch->device;
    VkDescriptorPool pool = batch->descriptorPools[index];
    if (keep && device->vk.ResetDescriptorPool(device->device, pool, 0) == VK_SUCCESS) {
        device->freeDescriptorPools[device->freeDescriptorPoolCount] = pool;
        return true;
    }
    device->vk.DestroyDescriptorPool(device->device, pool, NULL);
    return false;
}

static bool bvk_owns_commands(BtrcGpuBatch* batch) {
    return batch->commandSet.pool != VK_NULL_HANDLE;
}

static bool bvk_reset_commands(BtrcGpuBatch* batch) {
    BtrcGpuDevice* device = batch->device;
    return device->vk.ResetCommandPool(device->device, batch->commandSet.pool, 0) == VK_SUCCESS;
}

static void bvk_destroy_commands(BtrcGpuBatch* batch) {
    batch->device->vk.DestroyCommandPool(batch->device->device, batch->commandSet.pool, NULL);
}

static void bvk_destroy_framebuffer(BtrcGpuBatch* batch, uint32_t index) {
    batch->device->vk.DestroyFramebuffer(batch->device->device, batch->framebuffers[index], NULL);
}

typedef struct BvkDescriptorRequest {
    VkDescriptorSetLayout layout;
    VkDescriptorSet set;
    VkWriteDescriptorSet* writes;
    BvkDescriptorBindingKey keys[BTRC_GPU_MAX_BINDING_SLOTS];
    uint64_t layoutId;
    uint32_t stage;
    uint32_t count;
} BvkDescriptorRequest;

static bool bvk_same_layout(const BvkDescriptorEntry* entry, const BvkDescriptorRequest* request) {
    return entry->layout == request->layout;
}

static void bvk_reuse_set(BvkDescriptorRequest* request, const BvkDescriptorEntry* entry) {
    request->set = entry->set;
}

static void bvk_cache_set(BvkDescriptorEntry* entry, const BvkDescriptorRequest* request) {
    entry->layout = request->layout;
    entry->set = request->set;
}

static void bvk_write_set(BtrcGpuDevice* device, BvkDescriptorRequest* request) {
    for (uint32_t w = 0; w < request->count; w++) { request->writes[w].dstSet = request->set; }
    device->vk.UpdateDescriptorSets(device->device, request->count, request->writes, 0, NULL);
}

static int32_t bvk_allocate_set(BtrcGpuBatch* batch, BvkDescriptorRequest* request, bool cached) {
    BtrcGpuDevice* device = batch->device;
    VkDescriptorSetAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = cached ? device->cacheDescriptorPool : batch->descriptorPools[batch->descriptorPoolCount - 1],
        .descriptorSetCount = 1,
        .pSetLayouts = &request->layout,
    };
    return device->vk.AllocateDescriptorSets(device->device, &allocate, &request->set);
}

static bool bvk_check_set(BtrcGpuDevice* device, int32_t result, BtrcGpuError* error) {
    return bvk_check(device, (VkResult)result, "vkAllocateDescriptorSets", error);
}

static void bvk_take_pool(BtrcGpuBatch* batch, uint32_t index) {
    batch->descriptorPools[batch->descriptorPoolCount] = batch->device->freeDescriptorPools[index];
}

static bool bvk_has_cache_pool(const BtrcGpuDevice* device) {
    return device->cacheDescriptorPool != VK_NULL_HANDLE;
}

static int bvk_create_pool(BtrcGpuBatch* batch, bool cached) {
    BtrcGpuDevice* device = batch->device;
    uint32_t capacity = cached ? BVK_DESCRIPTOR_CACHE : BVK_POOL_SETS;
    const VkDescriptorPoolSize sizes[] = {
        {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 8u * capacity},
        {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC, capacity},
        {VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 16u * capacity},
        {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 8u * capacity},
        {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 8u * capacity},
        {VK_DESCRIPTOR_TYPE_SAMPLER, 4u * capacity},
    };
    VkDescriptorPoolCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .flags = cached ? VK_DESCRIPTOR_POOL_CREATE_FREE_DESCRIPTOR_SET_BIT : 0u,
        .maxSets = capacity,
        .poolSizeCount = sizeof sizes / sizeof sizes[0],
        .pPoolSizes = sizes,
    };
    VkDescriptorPool pool = VK_NULL_HANDLE;
    VkResult result = device->vk.CreateDescriptorPool(device->device, &create, NULL, &pool);
    if (result == VK_SUCCESS) {
        if (cached) { device->cacheDescriptorPool = pool; }
        else { batch->descriptorPools[batch->descriptorPoolCount] = pool; }
    }
    return result;
}

static bool bvk_create_commands(BtrcGpuBatch* batch, BtrcGpuError* error) {
    BtrcGpuDevice* device = batch->device;
    VkCommandPoolCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags = VK_COMMAND_POOL_CREATE_TRANSIENT_BIT,
        .queueFamilyIndex = device->queueFamily,
    };
    if (!bvk_check(device, device->vk.CreateCommandPool(device->device, &create, NULL, &batch->commandSet.pool), "vkCreateCommandPool", error)) { return false; }
    VkCommandBufferAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = batch->commandSet.pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    if (!bvk_check(device, device->vk.AllocateCommandBuffers(device->device, &allocate, &batch->commandSet.buffer), "vkAllocateCommandBuffers", error)) {
        device->vk.DestroyCommandPool(device->device, batch->commandSet.pool, NULL);
        batch->commandSet.pool = VK_NULL_HANDLE;
        return false;
    }
    return true;
}

static bool bvk_begin_commands(BvkEncoder* encoder, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    encoder->commands = encoder->batch->commandSet.buffer;
    VkCommandBufferBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
    };
    return bvk_check(device, device->vk.BeginCommandBuffer(encoder->commands, &begin), "vkBeginCommandBuffer", error);
}

static void bvk_start_stamp(BvkEncoder* encoder, uint32_t slot) {
    BtrcGpuDevice* device = encoder->device;
    device->vk.CmdResetQueryPool(encoder->commands, device->timestamps, 2u * slot, 2u);
    device->vk.CmdWriteTimestamp(encoder->commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, device->timestamps, 2u * slot);
}

static void bvk_end_stamp(BvkEncoder* encoder, uint32_t slot) {
    encoder->device->vk.CmdWriteTimestamp(encoder->commands, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, encoder->device->timestamps, 2u * slot + 1u);
}

#define bvk_batch_error bvk_fail
#include "VulkanBatchPolicy.generated.h"
#undef bvk_batch_error

/* Binds an argument pack's pipeline and one descriptor set per stage that
 * has bindings: set s holds stage s. Push-descriptor stages push directly
 * into the command buffer; cached stages reuse sets with dynamic uniform
 * offsets. */
static bool bvk_bind(BvkEncoder* encoder, const BvkBindings* bindings, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    BtrcGpuPipeline* pipeline = bindings->pipeline;
    VkPipeline handle = pipeline->pipeline;
    if (pipeline->bindPoint == VK_PIPELINE_BIND_POINT_GRAPHICS) {
        handle = bvk_render_variant(pipeline, encoder->resolveMask, error);
        if (handle == VK_NULL_HANDLE) { return false; }
    }
    device->vk.CmdBindPipeline(encoder->commands, pipeline->bindPoint, handle);
    for (uint32_t index = 0; index < pipeline->stageCount; index++) {
        const BtrcGpuShaderDescriptor* shader = pipeline->shaders[index];
        if (shader->bindingCount == 0) { continue; }
        bool isPush = pipeline->pushStage[index];
        bool useDynamic = pipeline->dynamicUniform[index];
        VkWriteDescriptorSet writes[BTRC_GPU_MAX_BINDING_SLOTS];
        VkDescriptorBufferInfo buffers[BTRC_GPU_MAX_BINDING_SLOTS];
        VkDescriptorImageInfo images[BTRC_GPU_MAX_BINDING_SLOTS];
        BvkDescriptorRequest request;
        uint32_t dynamicOffsets[BTRC_GPU_MAX_BINDING_SLOTS];
        uint32_t dynamicCount = 0;
        uint32_t count = 0;
        for (uint32_t row = 0; row < shader->bindingCount && row < BTRC_GPU_MAX_BINDING_SLOTS; row++) {
            const BtrcGpuBindingDescriptor* binding = &shader->bindings[row];
            const BtrcGpuBoundResource* resource = bvk_bound(bindings, shader->stage, binding->slot);
            VkDescriptorType descType = bvk_descriptor_type(binding->kind);
            if (!isPush && useDynamic && binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) {
                descType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC;
            }
            VkWriteDescriptorSet write = {
                .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
                .dstSet = VK_NULL_HANDLE,
                .dstBinding = binding->slot,
                .descriptorCount = 1,
                .descriptorType = descType,
            };
            BvkDescriptorBindingKey key = {.slot = binding->slot, .kind = binding->kind};
            if (binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) {
                if (bindings->uniformBuffer[index] == VK_NULL_HANDLE) { continue; }
                VkDeviceSize boundOffset = (!isPush && useDynamic) ? 0u : bindings->uniformOffset[index];
                buffers[count] = (VkDescriptorBufferInfo){bindings->uniformBuffer[index], boundOffset, shader->uniformSize};
                write.pBufferInfo = &buffers[count];
                key.primary = bindings->uniformBufferId[index];
                key.secondary = boundOffset;
                key.range = shader->uniformSize;
                if (!isPush && useDynamic) { dynamicOffsets[dynamicCount++] = (uint32_t)bindings->uniformOffset[index]; }
            } else if (resource == NULL) {
                continue;
            } else if (binding->kind == BTRC_GPU_BINDING_BUFFER) {
                VkDeviceSize range = resource->size != 0 ? resource->size : resource->buffer->size - resource->offset;
                buffers[count] = (VkDescriptorBufferInfo){resource->buffer->buffer, resource->offset, range};
                write.pBufferInfo = &buffers[count];
                key.primary = resource->buffer->object.id;
                key.secondary = resource->offset;
                key.range = range;
            } else if (binding->kind == BTRC_GPU_BINDING_SAMPLER) {
                images[count] = (VkDescriptorImageInfo){resource->sampler->sampler, VK_NULL_HANDLE, VK_IMAGE_LAYOUT_UNDEFINED};
                write.pImageInfo = &images[count];
                key.primary = resource->sampler->object.id;
            } else {
                VkSampler sampler = VK_NULL_HANDLE;
                uint64_t samplerId = 0u;
                if (binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) {
                    sampler = resource->sampler != NULL ? resource->sampler->sampler : device->defaultSampler;
                    samplerId = resource->sampler != NULL ? resource->sampler->object.id : 0u;
                }
                bool storage = binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE;
                VkImageLayout layout = storage ? VK_IMAGE_LAYOUT_GENERAL : VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
                VkImageView imageView = (storage && resource->texture->storageView != VK_NULL_HANDLE) ? resource->texture->storageView : resource->texture->view;
                images[count] = (VkDescriptorImageInfo){sampler, imageView, layout};
                write.pImageInfo = &images[count];
                key.primary = resource->texture->object.id;
                key.secondary = samplerId;
            }
            request.keys[count] = key;
            writes[count++] = write;
        }
        if (isPush) {
            device->vk.CmdPushDescriptorSetKHR(encoder->commands, pipeline->bindPoint, pipeline->layout, index, count, writes);
        } else {
            request.layout = pipeline->setLayouts[index];
            request.layoutId = pipeline->object.id;
            request.stage = index;
            request.writes = writes;
            request.count = count;
            if (!bvk_descriptor_cache_acquire(encoder, &request, BVK_DESCRIPTOR_BUCKETS, BVK_DESCRIPTOR_WAYS, error)) {
                return false;
            }
            device->vk.CmdBindDescriptorSets(encoder->commands, pipeline->bindPoint, pipeline->layout, index, 1, &request.set,
                                            dynamicCount, dynamicCount > 0 ? dynamicOffsets : NULL);
        }
    }
    return true;
}

/* A region's `z` and `depth` are array layers, or slices of a 3D texture. */
static VkImageSubresourceLayers bvk_region_layers(const BtrcGpuTextureRegion* region, VkImageAspectFlags aspect) {
    bool volume = bvk_volume(region->texture);
    return (VkImageSubresourceLayers){aspect, region->mipLevel, volume ? 0u : region->z, volume ? 1u : region->depth};
}

static VkOffset3D bvk_region_offset(const BtrcGpuTextureRegion* region) { return (VkOffset3D){(int32_t)region->x, (int32_t)region->y, bvk_volume(region->texture) ? (int32_t)region->z : 0}; }

static VkExtent3D bvk_region_extent(const BtrcGpuTextureRegion* region) { return (VkExtent3D){region->width, region->height, bvk_volume(region->texture) ? region->depth : 1u}; }

static VkBufferImageCopy bvk_texel_copy(const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* region, const BvkTexelCopy* copy) {
    return (VkBufferImageCopy){
        .bufferOffset = layout->offset,
        .bufferRowLength = copy->texel != 0 ? layout->bytesPerRow / copy->texel : 0,
        .bufferImageHeight = layout->rowsPerImage,
        .imageSubresource = bvk_region_layers(region, copy->aspect),
        .imageOffset = bvk_region_offset(region),
        .imageExtent = bvk_region_extent(region),
    };
}

static void bvk_emit_copy_buffer(BvkEncoder* encoder, const BvkCommand* command) {
    VkBufferCopy region = {command->u.copyBuffer.sourceOffset, command->u.copyBuffer.destinationOffset, command->u.copyBuffer.size};
    encoder->device->vk.CmdCopyBuffer(encoder->commands, command->u.copyBuffer.source->buffer, command->u.copyBuffer.destination->buffer, 1, &region);
}

static void bvk_emit_copy_image(BvkEncoder* encoder, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination) {
    VkImageCopy region = {
        .srcSubresource = bvk_region_layers(source, source->texture->aspect),
        .srcOffset = bvk_region_offset(source),
        .dstSubresource = bvk_region_layers(destination, destination->texture->aspect),
        .dstOffset = bvk_region_offset(destination),
        .extent = bvk_region_extent(source),
    };
    encoder->device->vk.CmdCopyImage(encoder->commands, source->texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, destination->texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
}

static void bvk_emit_texels(BvkEncoder* encoder, const BvkCommand* command, const BvkTexelCopy* plan, bool upload) {
    const BtrcGpuTextureRegion* region = &command->u.copyTexels.region;
    VkBufferImageCopy copy = bvk_texel_copy(&command->u.copyTexels.layout, region, plan);
    VkBuffer buffer = command->u.copyTexels.buffer->buffer;
    if (upload) {
        encoder->device->vk.CmdCopyBufferToImage(encoder->commands, buffer, region->texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &copy);
    } else {
        encoder->device->vk.CmdCopyImageToBuffer(encoder->commands, region->texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, buffer, 1, &copy);
    }
}

static void bvk_emit_blit(BvkEncoder* encoder, BtrcGpuTexture* texture, uint32_t level, uint32_t depth) {
    const BtrcGpuTextureDescriptor* descriptor = &texture->descriptor;
    VkImageBlit blit = {
        .srcSubresource = {texture->aspect, level - 1, 0, texture->layers},
        .srcOffsets = {{0, 0, 0}, {(int32_t)bvk_mip_extent(descriptor->width, level - 1), (int32_t)bvk_mip_extent(descriptor->height, level - 1), (int32_t)bvk_mip_extent(depth, level - 1)}},
        .dstSubresource = {texture->aspect, level, 0, texture->layers},
        .dstOffsets = {{0, 0, 0}, {(int32_t)bvk_mip_extent(descriptor->width, level), (int32_t)bvk_mip_extent(descriptor->height, level), (int32_t)bvk_mip_extent(depth, level)}},
    };
    encoder->device->vk.CmdBlitImage(encoder->commands, texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &blit, VK_FILTER_LINEAR);
}

/* The framebuffer for `pass` over `views`: the device's cached one, else a
 * new one cached in a free entry, in one the GPU is done with, or, when every
 * entry is in flight, kept by the batch and destroyed when it retires. */
static VkFramebuffer bvk_framebuffer(BvkEncoder* encoder, VkRenderPass pass, const VkImageView* views, uint32_t count, uint32_t width, uint32_t height, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    uint64_t value = bvk_submitted(device) + 1;
    for (uint32_t index = 0; index < device->framebufferCount; index++) {
        BvkFramebuffer* entry = &device->framebuffers[index];
        if (entry->pass != pass || entry->viewCount != count || entry->width != width || entry->height != height) { continue; }
        if (memcmp(entry->views, views, count * sizeof *views) != 0) { continue; }
        entry->lastValue = value;
        return entry->framebuffer;
    }
    VkFramebufferCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO,
        .renderPass = pass,
        .attachmentCount = count,
        .pAttachments = views,
        .width = width,
        .height = height,
        .layers = 1,
    };
    VkFramebuffer framebuffer = VK_NULL_HANDLE;
    if (!bvk_check(device, device->vk.CreateFramebuffer(device->device, &create, NULL, &framebuffer), "vkCreateFramebuffer", error)) { return VK_NULL_HANDLE; }
    BvkFramebuffer* slot = NULL;
    if (device->framebufferCount < BVK_FRAMEBUFFER_CACHE) {
        slot = &device->framebuffers[device->framebufferCount++];
    } else {
        for (uint32_t index = 0; index < device->framebufferCount && slot == NULL; index++) {
            if (bvk_submission_complete(device, device->framebuffers[index].lastValue)) { slot = &device->framebuffers[index]; }
        }
        if (slot != NULL) { device->vk.DestroyFramebuffer(device->device, slot->framebuffer, NULL); }
    }
    if (slot == NULL) {
        VkFramebuffer* grown = bvk_grow(batch->framebuffers, &batch->framebufferCapacity, batch->framebufferCount + 1, sizeof *batch->framebuffers);
        if (grown == NULL) {
            device->vk.DestroyFramebuffer(device->device, framebuffer, NULL);
            bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory creating a framebuffer");
            return VK_NULL_HANDLE;
        }
        batch->framebuffers = grown;
        batch->framebuffers[batch->framebufferCount++] = framebuffer;
        return framebuffer;
    }
    slot->framebuffer = framebuffer;
    slot->pass = pass;
    slot->viewCount = count;
    slot->width = width;
    slot->height = height;
    slot->lastValue = value;
    memcpy(slot->views, views, count * sizeof *views);
    return framebuffer;
}

static bool bvk_emit_render_begin(BvkEncoder* encoder, const BvkRenderTargets* targets, uint32_t count, uint32_t width, uint32_t height, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    VkRenderPass pass = bvk_render_pass(device, &targets->key, error);
    if (pass == VK_NULL_HANDLE) { return false; }
    VkFramebuffer framebuffer = bvk_framebuffer(encoder, pass, targets->views, count, width, height, error);
    if (framebuffer == VK_NULL_HANDLE) { return false; }
    VkRenderPassBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO,
        .renderPass = pass,
        .framebuffer = framebuffer,
        .renderArea = {{0, 0}, {width, height}},
        .clearValueCount = count,
        .pClearValues = targets->clears,
    };
    device->vk.CmdBeginRenderPass(encoder->commands, &begin, VK_SUBPASS_CONTENTS_INLINE);
    /* Draw state starts fresh: the viewport and scissor cover the target. */
    VkViewport viewport = {0.0f, 0.0f, (float)width, (float)height, 0.0f, 1.0f};
    VkRect2D scissor = {{0, 0}, {width, height}};
    device->vk.CmdSetViewport(encoder->commands, 0, 1, &viewport);
    device->vk.CmdSetScissor(encoder->commands, 0, 1, &scissor);
    device->vk.CmdSetStencilReference(encoder->commands, VK_STENCIL_FACE_FRONT_AND_BACK, 0);
    const float zeroBlend[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    device->vk.CmdSetBlendConstants(encoder->commands, zeroBlend);
    return true;
}

static void bvk_host_barrier(BvkEncoder* encoder) {
    /* Device writes reach host-visible memory (READBACK and SHARED buffers,
     * mirrors) only through a barrier to the host stage; waiting for the
     * timeline does not make them available by itself. */
    VkMemoryBarrier host = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT,
    };
    encoder->device->vk.CmdPipelineBarrier(encoder->commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &host, 0, NULL, 0, NULL);
}

static bool bvk_submit_native(BvkEncoder* encoder, BvkSync* sync, uint64_t value, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    VkSemaphore handles[BVK_INLINE_SEMAPHORES];
    VkPipelineStageFlags stages[BVK_INLINE_SEMAPHORES];
    uint64_t values[BVK_INLINE_SEMAPHORES];
    VkSemaphore* waits = encoder->semaphores != NULL ? encoder->semaphores : handles;
    VkPipelineStageFlags* waitStages = encoder->waitStages != NULL ? encoder->waitStages : stages;
    uint64_t* waitValues = encoder->semaphoreValues != NULL ? encoder->semaphoreValues : values;
    VkSemaphore* signals = waits + encoder->waitCount;
    uint64_t* signalValues = waitValues + encoder->waitCount;
    for (uint32_t index = 0; index < encoder->waitCount; index++) {
        waits[index] = encoder->waits[index]->acquired;
        waitStages[index] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
        waitValues[index] = 0;
    }
    uint32_t signalCount = 0;
    if (device->hasTimeline) {
        signals[0] = device->timeline;
        signalValues[0] = value;
        signalCount = 1;
    }
    for (uint32_t index = 0; index < encoder->presentCount; index++) {
        signals[signalCount] = encoder->presents[index].surface->rendered;
        signalValues[signalCount] = 0;
        signalCount++;
    }
    VkTimelineSemaphoreSubmitInfo timeline = {
        .sType = VK_STRUCTURE_TYPE_TIMELINE_SEMAPHORE_SUBMIT_INFO,
        .waitSemaphoreValueCount = encoder->waitCount,
        .pWaitSemaphoreValues = waitValues,
        .signalSemaphoreValueCount = signalCount,
        .pSignalSemaphoreValues = signalValues,
    };
    VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .pNext = device->hasTimeline ? &timeline : NULL,
        .waitSemaphoreCount = encoder->waitCount,
        .pWaitSemaphores = waits,
        .pWaitDstStageMask = waitStages,
        .commandBufferCount = 1,
        .pCommandBuffers = &encoder->commands,
        .signalSemaphoreCount = signalCount,
        .pSignalSemaphores = signals,
    };
    VkFence fence = sync != NULL ? sync->fence : VK_NULL_HANDLE;
    return bvk_check(device, device->vk.QueueSubmit(device->queue, 1, &submit, fence), "vkQueueSubmit", error);
}

static int bvk_present_native(BtrcGpuDevice* device, const BvkPresentRequest* request, uint32_t count) {
    BtrcGpuSurface* surface = request->surface;
    VkRectLayerKHR vkRects[BTRC_GPU_MAX_DAMAGE_RECTS];
    VkPresentRegionKHR region = {0};
    VkPresentRegionsKHR regions = {
        .sType = VK_STRUCTURE_TYPE_PRESENT_REGIONS_KHR,
        .swapchainCount = 1,
        .pRegions = &region,
    };
    VkPresentInfoKHR present = {
        .sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR,
        .waitSemaphoreCount = 1,
        .pWaitSemaphores = &surface->rendered,
        .swapchainCount = 1,
        .pSwapchains = &surface->swapchain,
        .pImageIndices = &surface->current,
    };
    if (count > 0) {
        for (uint32_t i = 0; i < count; i++) {
            const BtrcGpuDamageRect* rect = &request->damage[i];
            vkRects[i] = (VkRectLayerKHR){
                .offset = {(int32_t)rect->x, (int32_t)rect->y},
                .extent = {rect->width, rect->height},
                .layer = 0,
            };
        }
        region.rectangleCount = count;
        region.pRectangles = vkRects;
        present.pNext = &regions;
    }
    return device->vk.QueuePresentKHR(device->queue, &present);
}

static BtrcGpuFenceState bvk_fence_state(BtrcGpuFence* fence) {
    return (BtrcGpuFenceState)bvk_poll_fence(fence);
}

static BtrcGpuFenceState bvk_fence_wait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    return (BtrcGpuFenceState)bvk_wait_fence(fence, timeoutNanoseconds, error);
}

#endif /* BTRC_GPU_VULKAN_BATCH_H */
