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

typedef enum BvkCommandKind {
    BVK_DISPATCH = 1,
    BVK_COPY_BUFFER,
    BVK_COPY_TEXTURE,
    BVK_COPY_BUFFER_TO_TEXTURE,
    BVK_COPY_TEXTURE_TO_BUFFER,
    BVK_GENERATE_MIPMAPS,
    BVK_RENDER_BEGIN,
    BVK_RENDER_END,
    BVK_SET_VIEWPORT,
    BVK_SET_SCISSOR,
    BVK_SET_STENCIL_REFERENCE,
    BVK_SET_BLEND_CONSTANTS,
    BVK_SET_VERTEX_BUFFER,
    BVK_SET_INDEX_BUFFER,
    BVK_DRAW,
    BVK_PRESENT,
    BVK_TEXTURE_SHARE,
    BVK_OCCLUSION_RESET,
    BVK_OCCLUSION_BEGIN,
    BVK_OCCLUSION_END
} BvkCommandKind;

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
            bool release;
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

#define BVK_ARENA_BLOCK (16u * 1024u)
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

/* ------------------------------------------------------------------ */
/* Recording                                                           */
/* ------------------------------------------------------------------ */

static BtrcGpuBatch* bvk_batch_begin(BtrcGpuDevice* device, BtrcGpuError* error) {
    bvk_collect(device);
    BtrcGpuBatch* batch = device->freeBatches;
    if (batch != NULL) {
        device->freeBatches = batch->nextFree;
        device->freeBatchCount--;
        batch->nextFree = NULL;
    } else {
        batch = calloc(1, sizeof *batch);
        if (batch == NULL) {
            bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory beginning a batch");
            return NULL;
        }
        batch->objects = batch->inlineObjects;
        batch->objectCapacity = BVK_INLINE_REFERENCES;
    }
    batch->device = device;
    batch->querySlot = BVK_QUERY_SLOTS;
    return batch;
}

/* Frees a batch record and its arrays; it holds no Vulkan objects then. */
static void bvk_batch_free(BtrcGpuBatch* batch) {
    while (batch->arena != NULL) {
        BvkArenaBlock* block = batch->arena;
        batch->arena = block->next;
        free(block);
    }
    free(batch->descriptorPools);
    free(batch->framebuffers);
    free(batch->readbackHints);
    if (batch->objects != batch->inlineObjects) { free(batch->objects); }
    free(batch->commands);
    free(batch);
}

/* Read completed queries only. A generation change means a later batch
 * reused this slot. Its former owner already cached the timing on the fence. */
static bool bvk_read_stamps(BtrcGpuDevice* device, uint32_t slot, uint64_t generation, uint64_t* begin, uint64_t* end) {
    if (slot >= BVK_QUERY_SLOTS || atomic_load(&device->lost)) { return false; }
    if (atomic_load_explicit(&device->queryGeneration[slot], memory_order_acquire) != generation) { return false; }
    uint64_t stamps[2] = {0, 0};
    VkResult result = device->vk.GetQueryPoolResults(device->device, device->timestamps, 2u * slot, 2u, sizeof stamps, stamps, sizeof stamps[0], VK_QUERY_RESULT_64_BIT);
    if (result != VK_SUCCESS) { return false; }
    *begin = stamps[0] & device->timestampMask;
    *end = stamps[1] & device->timestampMask;
    return atomic_load_explicit(&device->queryGeneration[slot], memory_order_acquire) == generation;
}

/* Consecutive batches can overlap. Charge those ticks to the predecessor,
 * even when a fence reader gets here before the device thread retires it. */
static uint64_t bvk_elapsed(BtrcGpuDevice* device, uint64_t begin, uint64_t end, uint64_t previous) {
    if (end >= begin && previous > begin && previous <= end) { begin = previous; }
    uint64_t ticks = (end - begin) & device->timestampMask;
    return (uint64_t)((double)ticks * device->timestampPeriod);
}

/* Batches retire in submission order. Save the duration and tell the next
 * batch where the overlap ends before allowing either query to be reused. */
static void bvk_save_timestamps(BtrcGpuBatch* batch) {
    BtrcGpuFence* fence = batch->submission;
    BtrcGpuDevice* device = batch->device;
    uint64_t begin, end;
    if (fence != NULL && bvk_read_stamps(device, fence->querySlot, fence->queryGeneration, &begin, &end)) {
        uint64_t ns = bvk_elapsed(device, begin, end, device->lastStampEnd);
        atomic_store_explicit(&fence->gpuNs, ns, memory_order_release);
        device->lastStampEnd = end;
        if (batch->next != NULL && batch->next->submission != NULL) {
            atomic_store_explicit(&batch->next->submission->previousEnd, end, memory_order_release);
        }
    }
}

/* Releases everything a batch holds and returns the record to the device for
 * the next batch_begin. Its staging chunks, descriptor pools and command set
 * go back to the device. */
static void bvk_batch_retire(BtrcGpuBatch* batch) {
    BtrcGpuDevice* device = batch->device;
    bvk_save_timestamps(batch);
    if (batch->querySlot < BVK_QUERY_SLOTS) {
        device->queryFree[device->queryFreeCount++] = batch->querySlot;
        batch->querySlot = BVK_QUERY_SLOTS;
    }
    if (device->pendingHead == batch) {
        device->pendingHead = batch->next;
        if (device->pendingHead == NULL) { device->pendingTail = NULL; }
    }
    while (batch->chunks != NULL) {
        BvkChunk* chunk = batch->chunks;
        batch->chunks = chunk->next;
        chunk->used = 0;
        chunk->next = device->freeChunks;
        device->freeChunks = chunk;
    }
    for (uint32_t index = 0; index < batch->descriptorPoolCount; index++) {
        VkDescriptorPool pool = batch->descriptorPools[index];
        VkDescriptorPool* grown = bvk_grow(device->freeDescriptorPools, &device->freeDescriptorPoolCapacity, device->freeDescriptorPoolCount + 1, sizeof *grown);
        if (grown != NULL && device->vk.ResetDescriptorPool(device->device, pool, 0) == VK_SUCCESS) {
            device->freeDescriptorPools = grown;
            device->freeDescriptorPools[device->freeDescriptorPoolCount++] = pool;
        } else {
            if (grown != NULL) { device->freeDescriptorPools = grown; }
            device->vk.DestroyDescriptorPool(device->device, pool, NULL);
        }
    }
    batch->descriptorPoolCount = 0;
    if (batch->commandSet.pool != VK_NULL_HANDLE) {
        BvkCommandSet* grown = bvk_grow(device->freeCommandSets, &device->freeCommandSetCapacity, device->freeCommandSetCount + 1, sizeof *grown);
        if (grown != NULL && device->vk.ResetCommandPool(device->device, batch->commandSet.pool, 0) == VK_SUCCESS) {
            device->freeCommandSets = grown;
            device->freeCommandSets[device->freeCommandSetCount++] = batch->commandSet;
        } else {
            if (grown != NULL) { device->freeCommandSets = grown; }
            device->vk.DestroyCommandPool(device->device, batch->commandSet.pool, NULL);
        }
        batch->commandSet = (BvkCommandSet){VK_NULL_HANDLE, VK_NULL_HANDLE};
    }
    for (uint32_t index = 0; index < batch->framebufferCount; index++) { device->vk.DestroyFramebuffer(device->device, batch->framebuffers[index], NULL); }
    batch->framebufferCount = 0;
    for (uint32_t index = 0; index < batch->objectCount; index++) { bvk_object_unuse(batch->objects[index]); }
    batch->objectCount = 0;
    batch->readbackHintCount = 0;
    for (BvkArenaBlock* block = batch->arena; block != NULL; block = block->next) { block->used = 0; }
    batch->arenaCurrent = batch->arena;
    if (batch->submission != NULL) {
        bvk_report_execution(batch->submission, atomic_load(&device->lost));
        bvk_fence_give(batch->submission);
        batch->submission = NULL;
    }
    if (batch->sync != NULL) {
        bvk_sync_release(device, batch->sync);
        batch->sync = NULL;
    }
    batch->commandCount = 0;
    batch->value = 0;
    batch->next = NULL;
    batch->submittedToQueue = false;
    batch->exhausted = false;
    if (device->freeBatchCount >= BVK_RECORD_POOL) {
        bvk_batch_free(batch);
        return;
    }
    batch->nextFree = device->freeBatches;
    device->freeBatches = batch;
    device->freeBatchCount++;
}

/* Retires the submitted batches whose work has completed. Device thread. */
static void bvk_collect(BtrcGpuDevice* device) {
    if (device->hasTimeline) {
        uint64_t done = 0;
        if (atomic_load(&device->lost) || device->vk.GetSemaphoreCounterValue(device->device, device->timeline, &done) != VK_SUCCESS) { done = UINT64_MAX; }
        while (device->pendingHead != NULL && device->pendingHead->value <= done) { bvk_batch_retire(device->pendingHead); }
        return;
    }
    if (atomic_load(&device->lost)) {
        while (device->pendingHead != NULL) { bvk_batch_retire(device->pendingHead); }
        return;
    }
    while (device->pendingHead != NULL) {
        BtrcGpuBatch* batch = device->pendingHead;
        if (batch->value <= atomic_load(&device->completed) || batch->sync == NULL) {
            bvk_batch_retire(batch);
            continue;
        }
        VkResult status = device->vk.GetFenceStatus(device->device, batch->sync->fence);
        if (status == VK_SUCCESS) {
            bvk_mark_completed(device, batch->value);
            bvk_batch_retire(batch);
        } else if (status == VK_NOT_READY) {
            break;
        } else {
            if (status == VK_ERROR_DEVICE_LOST) { atomic_store(&device->lost, true); }
            while (device->pendingHead != NULL) { bvk_batch_retire(device->pendingHead); }
            break;
        }
    }
}

static void bvk_batch_discard(BtrcGpuBatch* batch) {
    if (batch != NULL) { bvk_batch_retire(batch); }
}

/* Zeroed memory that lives until the batch retires, from the batch's arena. */
static void* bvk_batch_allocate(BtrcGpuBatch* batch, size_t size) {
    const size_t align = sizeof(max_align_t);
    size = (size > 0 ? size : 1) + align - 1;
    size -= size % align;
    BvkArenaBlock* block = batch->arenaCurrent;
    while (block != NULL && block->size - block->used < size) {
        block = block->next;
        if (block != NULL) { block->used = 0; }
    }
    if (block == NULL) {
        size_t capacity = size > BVK_ARENA_BLOCK ? size : BVK_ARENA_BLOCK;
        block = malloc(sizeof *block + capacity);
        if (block == NULL) { return NULL; }
        block->size = capacity;
        block->used = 0;
        /* Append so earlier blocks keep their order for the next reuse. */
        block->next = NULL;
        BvkArenaBlock** link = &batch->arena;
        while (*link != NULL) { link = &(*link)->next; }
        *link = block;
    }
    batch->arenaCurrent = block;
    unsigned char* bytes = (unsigned char*)block->bytes + block->used;
    block->used += size;
    memset(bytes, 0, size);
    return bytes;
}

/* Frees the device's record pools and encoder scratch. After DestroyDevice:
 * none of these hold Vulkan objects. */
static void bvk_encoder_free(struct BvkEncoder* encoder);
static void bvk_records_free(BtrcGpuDevice* device) {
    while (device->freeBatches != NULL) {
        BtrcGpuBatch* batch = device->freeBatches;
        device->freeBatches = batch->nextFree;
        bvk_batch_free(batch);
    }
    device->freeBatchCount = 0;
    while (device->freeFences != NULL) {
        BtrcGpuFence* fence = device->freeFences;
        device->freeFences = fence->nextFree;
        free(fence);
    }
    device->freeFenceCount = 0;
    bvk_encoder_free(device->encoder);
    device->encoder = NULL;
}

/* Keeps `object` alive until the batch retires. NULL is ignored. */
static bool bvk_batch_reference(BtrcGpuBatch* batch, BvkObject* object) {
    if (object == NULL) { return true; }
    if (object->uses == UINT32_MAX) { return false; }
    if (batch->objectCount == batch->objectCapacity) {
        /* Keep all existing holds intact until growth succeeds. Never
         * pass the embedded array to realloc, even on the first spill. */
        if (batch->objectCapacity > UINT32_MAX / 2u || SIZE_MAX / (batch->objectCapacity * 2u) < sizeof *batch->objects) { return false; }
        bool embedded = batch->objects == batch->inlineObjects;
        BvkObject** grown = bvk_grow(embedded ? NULL : batch->objects, &batch->objectCapacity, batch->objectCount + 1, sizeof *grown);
        if (grown == NULL) { return false; }
        if (embedded) { memcpy(grown, batch->inlineObjects, batch->objectCount * sizeof *grown); }
        batch->objects = grown;
    }
    batch->objects[batch->objectCount++] = object;
    object->uses++;
    return true;
}

static bool bvk_reference_buffer(BtrcGpuBatch* batch, BtrcGpuBuffer* buffer) { return buffer == NULL || bvk_batch_reference(batch, &buffer->object); }

static bool bvk_reference_texture(BtrcGpuBatch* batch, BtrcGpuTexture* texture) { return texture == NULL || bvk_batch_reference(batch, &texture->object); }

/* Appends a zeroed command; NULL when memory runs out. */
static BvkCommand* bvk_batch_push(BtrcGpuBatch* batch, uint32_t kind) {
    BvkCommand* grown = bvk_grow(batch->commands, &batch->commandCapacity, batch->commandCount + 1, sizeof *batch->commands);
    if (grown == NULL) {
        batch->exhausted = true;
        return NULL;
    }
    batch->commands = grown;
    BvkCommand* command = &batch->commands[batch->commandCount++];
    memset(command, 0, sizeof *command);
    command->kind = kind;
    return command;
}

static bool bvk_record_failed(BtrcGpuBatch* batch, BtrcGpuError* error) {
    batch->exhausted = true;
    bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory recording a command");
    return false;
}

/* Copies `size` bytes into the staging ring and says where they went. */
static bool bvk_stage(BtrcGpuBatch* batch, const void* bytes, VkDeviceSize size, VkBuffer* buffer, uint64_t* bufferId, VkDeviceSize* offset, BtrcGpuError* error) {
    BtrcGpuDevice* device = batch->device;
    VkDeviceSize alignment = device->limits.minStorageBufferOffsetAlignment > 0 ? device->limits.minStorageBufferOffsetAlignment : 1;
    BvkChunk* chunk = batch->chunks;
    VkDeviceSize start = chunk != NULL ? (chunk->used + alignment - 1) / alignment * alignment : 0;
    if (chunk == NULL || start + size > chunk->size) {
        /* Take a free chunk that fits, or make one. */
        BvkChunk** link = &device->freeChunks;
        while (*link != NULL && (*link)->size < size) { link = &(*link)->next; }
        chunk = *link;
        if (chunk != NULL) {
            *link = chunk->next;
        } else {
            chunk = calloc(1, sizeof *chunk);
            if (chunk == NULL) { return bvk_record_failed(batch, error); }
            chunk->id = ++device->nextObjectId;
            chunk->size = size > BVK_CHUNK_SIZE ? size : BVK_CHUNK_SIZE;
            void* mapped = NULL;
            const VkMemoryPropertyFlags host = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
            if (!bvk_buffer_allocate(device, chunk->size, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, host, 0, &chunk->buffer, &chunk->memory, &chunk->memorySize, &mapped, error)) {
                free(chunk);
                batch->exhausted = true;
                return false;
            }
            chunk->bytes = mapped;
        }
        chunk->next = batch->chunks;
        batch->chunks = chunk;
        start = 0;
    }
    memcpy(chunk->bytes + start, bytes, (size_t)size);
    chunk->used = start + size;
    *buffer = chunk->buffer;
    *bufferId = chunk->id;
    *offset = start;
    return true;
}

/* Copies an argument pack into the batch: the pack's storage ends with the
 * call that passed it. */
static bool bvk_capture(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, BvkBindings* bindings, BtrcGpuError* error) {
    bindings->pipeline = pipeline;
    if (!bvk_batch_reference(batch, &pipeline->object)) { return bvk_record_failed(batch, error); }
    bindings->resourceCount = arguments->resourceCount;
    if (arguments->resourceCount > 0) {
        bindings->resources = bvk_batch_allocate(batch, arguments->resourceCount * sizeof *bindings->resources);
        if (bindings->resources == NULL) { return bvk_record_failed(batch, error); }
        memcpy(bindings->resources, arguments->resources, arguments->resourceCount * sizeof *bindings->resources);
    }
    for (uint32_t index = 0; index < arguments->resourceCount; index++) {
        const BtrcGpuBoundResource* resource = &arguments->resources[index];
        bool kept = bvk_reference_buffer(batch, resource->buffer) && bvk_reference_texture(batch, resource->texture);
        if (kept && resource->sampler != NULL) { kept = bvk_batch_reference(batch, &resource->sampler->object); }
        if (!kept) { return bvk_record_failed(batch, error); }
    }
    for (uint32_t stage = 0; stage < pipeline->stageCount; stage++) {
        uint32_t size = pipeline->shaders[stage]->uniformSize;
        if (size == 0) { continue; }
        /* A stage whose block the call left NULL reads zeros, never stale
         * ring bytes. */
        const void* image = stage == 2u
            ? ((const BtrcGpuRenderStageArguments*)(const void*)arguments)->uniforms
            : arguments->uniforms[stage];
        if (image == NULL) { image = bvk_batch_allocate(batch, size); }
        if (image == NULL) { return bvk_record_failed(batch, error); }
        if (!bvk_stage(batch, image, size, &bindings->uniformBuffer[stage], &bindings->uniformBufferId[stage], &bindings->uniformOffset[stage], error)) { return false; }
    }
    return true;
}

static bool bvk_batch_dispatch(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_DISPATCH);
    if (command == NULL) { return bvk_record_failed(batch, error); }
    command->u.dispatch.x = x;
    command->u.dispatch.y = y;
    command->u.dispatch.z = z;
    return bvk_capture(batch, pipeline, arguments, &command->u.dispatch.bindings, error);
}

static bool bvk_batch_dispatch_indirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, BtrcGpuBuffer* indirect, uint64_t offset, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_DISPATCH);
    if (command == NULL || !bvk_reference_buffer(batch, indirect)) { return bvk_record_failed(batch, error); }
    command->u.dispatch.indirect = indirect;
    command->u.dispatch.offset = offset;
    return bvk_capture(batch, pipeline, arguments, &command->u.dispatch.bindings, error);
}

static bool bvk_batch_copy_buffer(BtrcGpuBatch* batch, BtrcGpuBuffer* source, uint64_t sourceOffset, BtrcGpuBuffer* destination, uint64_t destinationOffset, uint64_t size, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_COPY_BUFFER);
    if (command == NULL || !bvk_reference_buffer(batch, source) || !bvk_reference_buffer(batch, destination)) { return bvk_record_failed(batch, error); }
    command->u.copyBuffer.source = source;
    command->u.copyBuffer.destination = destination;
    command->u.copyBuffer.sourceOffset = sourceOffset;
    command->u.copyBuffer.destinationOffset = destinationOffset;
    command->u.copyBuffer.size = size;
    return true;
}

static bool bvk_batch_copy_texture(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_COPY_TEXTURE);
    if (command == NULL || !bvk_reference_texture(batch, source->texture) || !bvk_reference_texture(batch, destination->texture)) { return bvk_record_failed(batch, error); }
    command->u.copyTexture.source = *source;
    command->u.copyTexture.destination = *destination;
    return true;
}

static bool bvk_batch_copy_buffer_to_texture(BtrcGpuBatch* batch, BtrcGpuBuffer* source, const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_COPY_BUFFER_TO_TEXTURE);
    if (command == NULL || !bvk_reference_buffer(batch, source) || !bvk_reference_texture(batch, destination->texture)) { return bvk_record_failed(batch, error); }
    command->u.copyTexels.buffer = source;
    command->u.copyTexels.layout = *layout;
    command->u.copyTexels.region = *destination;
    return true;
}

static bool bvk_batch_copy_texture_to_buffer(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, BtrcGpuBuffer* destination, const BtrcGpuTexelLayout* layout, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_COPY_TEXTURE_TO_BUFFER);
    if (command == NULL || !bvk_reference_buffer(batch, destination) || !bvk_reference_texture(batch, source->texture)) { return bvk_record_failed(batch, error); }
    command->u.copyTexels.buffer = destination;
    command->u.copyTexels.layout = *layout;
    command->u.copyTexels.region = *source;
    return true;
}

static bool bvk_batch_generate_mipmaps(BtrcGpuBatch* batch, BtrcGpuTexture* texture, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_GENERATE_MIPMAPS);
    if (command == NULL || !bvk_reference_texture(batch, texture)) { return bvk_record_failed(batch, error); }
    command->u.mipmaps = texture;
    return true;
}

static bool bvk_batch_render_begin(BtrcGpuBatch* batch, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_RENDER_BEGIN);
    BtrcGpuRenderPassDescriptor* pass = command != NULL ? bvk_batch_allocate(batch, sizeof *pass) : NULL;
    if (pass == NULL) { return bvk_record_failed(batch, error); }
    *pass = *descriptor;
    command->u.pass = pass;
    bool kept = bvk_reference_texture(batch, descriptor->depthStencil.texture);
    if (descriptor->occlusionPool != NULL) {
        kept = kept && bvk_batch_reference(batch, &descriptor->occlusionPool->object);
    }
    for (uint32_t index = 0; index < descriptor->colorCount && kept; index++) {
        kept = bvk_reference_texture(batch, descriptor->colors[index].texture) && bvk_reference_texture(batch, descriptor->colors[index].resolve);
    }
    return kept || bvk_record_failed(batch, error);
}

static void bvk_batch_render_end(BtrcGpuBatch* batch) { bvk_batch_push(batch, BVK_RENDER_END); }

static bool bvk_batch_occlusion_reset(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_OCCLUSION_RESET);
    if (command == NULL || !bvk_batch_reference(batch, &pool->object)) { return bvk_record_failed(batch, error); }
    command->u.occlusionReset.pool = pool;
    command->u.occlusionReset.first = first;
    command->u.occlusionReset.count = count;
    return true;
}

static bool bvk_batch_occlusion_begin(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t slot, bool precise, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_OCCLUSION_BEGIN);
    if (command == NULL || !bvk_batch_reference(batch, &pool->object)) { return bvk_record_failed(batch, error); }
    command->u.occlusion.pool = pool;
    command->u.occlusion.slot = slot;
    command->u.occlusion.precise = precise;
    return true;
}

static bool bvk_batch_occlusion_end(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t slot, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_OCCLUSION_END);
    if (command == NULL || !bvk_batch_reference(batch, &pool->object)) { return bvk_record_failed(batch, error); }
    command->u.occlusion.pool = pool;
    command->u.occlusion.slot = slot;
    command->u.occlusion.precise = false;
    return true;
}

static void bvk_batch_set_viewport(BtrcGpuBatch* batch, float x, float y, float width, float height, float minDepth, float maxDepth) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_VIEWPORT);
    if (command == NULL) { return; }
    command->u.viewport.x = x;
    command->u.viewport.y = y;
    command->u.viewport.width = width;
    command->u.viewport.height = height;
    command->u.viewport.minDepth = minDepth;
    command->u.viewport.maxDepth = maxDepth;
}

static void bvk_batch_set_scissor(BtrcGpuBatch* batch, uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_SCISSOR);
    if (command == NULL) { return; }
    command->u.scissor.x = x;
    command->u.scissor.y = y;
    command->u.scissor.width = width;
    command->u.scissor.height = height;
}

static void bvk_batch_set_stencil_reference(BtrcGpuBatch* batch, uint32_t reference) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_STENCIL_REFERENCE);
    if (command != NULL) {
        command->u.stencilReference.front = reference;
        command->u.stencilReference.back = reference;
    }
}

static void bvk_batch_set_stencil_reference_separate(BtrcGpuBatch* batch, uint32_t frontReference, uint32_t backReference) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_STENCIL_REFERENCE);
    if (command != NULL) {
        command->u.stencilReference.front = frontReference;
        command->u.stencilReference.back = backReference;
    }
}

static void bvk_batch_set_blend_constants(BtrcGpuBatch* batch, float r, float g, float b, float a) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_BLEND_CONSTANTS);
    if (command == NULL) { return; }
    command->u.blendConstants[0] = r;
    command->u.blendConstants[1] = g;
    command->u.blendConstants[2] = b;
    command->u.blendConstants[3] = a;
}

#if defined(__linux__) && !defined(__ANDROID__)
static bool bvk_batch_texture_share(BtrcGpuBatch* batch, BtrcGpuTexture* texture, bool release, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_TEXTURE_SHARE);
    if (command == NULL || !bvk_reference_texture(batch, texture)) { return bvk_record_failed(batch, error); }
    command->u.share.texture = texture;
    command->u.share.release = release;
    return true;
}
#endif

static void bvk_batch_set_vertex_buffer(BtrcGpuBatch* batch, uint32_t index, BtrcGpuBuffer* buffer, uint64_t offset) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_VERTEX_BUFFER);
    if (command == NULL) { return; }
    if (!bvk_reference_buffer(batch, buffer)) { batch->exhausted = true; }
    command->u.inputBuffer.buffer = buffer;
    command->u.inputBuffer.offset = offset;
    command->u.inputBuffer.index = index;
}

static void bvk_batch_set_index_buffer(BtrcGpuBatch* batch, BtrcGpuBuffer* buffer, uint32_t format, uint64_t offset) {
    BvkCommand* command = bvk_batch_push(batch, BVK_SET_INDEX_BUFFER);
    if (command == NULL) { return; }
    if (!bvk_reference_buffer(batch, buffer)) { batch->exhausted = true; }
    command->u.inputBuffer.buffer = buffer;
    command->u.inputBuffer.offset = offset;
    command->u.inputBuffer.format = format;
}

static bool bvk_batch_draw(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t vertexCount, uint32_t instanceCount, uint32_t firstVertex, uint32_t firstInstance, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_DRAW);
    if (command == NULL) { return bvk_record_failed(batch, error); }
    command->u.draw.count = vertexCount;
    command->u.draw.instances = instanceCount;
    command->u.draw.first = firstVertex;
    command->u.draw.firstInstance = firstInstance;
    return bvk_capture(batch, pipeline, arguments, &command->u.draw.bindings, error);
}

static bool bvk_batch_draw_indexed(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t indexCount, uint32_t instanceCount, uint32_t firstIndex, int32_t baseVertex, uint32_t firstInstance, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_DRAW);
    if (command == NULL) { return bvk_record_failed(batch, error); }
    command->u.draw.indexed = true;
    command->u.draw.count = indexCount;
    command->u.draw.instances = instanceCount;
    command->u.draw.first = firstIndex;
    command->u.draw.baseVertex = baseVertex;
    command->u.draw.firstInstance = firstInstance;
    return bvk_capture(batch, pipeline, arguments, &command->u.draw.bindings, error);
}

static bool bvk_batch_draw_indirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, BtrcGpuBuffer* indirect, uint64_t offset, uint32_t drawCount, uint32_t stride, bool indexed, BtrcGpuError* error) {
    BvkCommand* command = bvk_batch_push(batch, BVK_DRAW);
    if (command == NULL || !bvk_reference_buffer(batch, indirect)) { return bvk_record_failed(batch, error); }
    command->u.draw.indexed = indexed;
    command->u.draw.indirect = indirect;
    command->u.draw.offset = offset;
    command->u.draw.drawCount = drawCount;
    command->u.draw.stride = stride;
    return bvk_capture(batch, pipeline, arguments, &command->u.draw.bindings, error);
}

static bool bvk_batch_present_damaged(BtrcGpuBatch* batch, BtrcGpuSurface* surface, const BtrcGpuDamageRect* rects, uint32_t rectCount, BtrcGpuError* error) {
    if (!surface->holding) {
        bvk_fail(error, BTRC_GPU_INVALID_ARGUMENT, "Vulkan: the surface has no acquired frame to present");
        return false;
    }
    BvkCommand* command = bvk_batch_push(batch, BVK_PRESENT);
    if (command == NULL || !bvk_reference_texture(batch, surface->images[surface->current])) { return bvk_record_failed(batch, error); }
    command->u.present.surface = surface;
    uint32_t count = rectCount > BTRC_GPU_MAX_DAMAGE_RECTS ? BTRC_GPU_MAX_DAMAGE_RECTS : rectCount;
    command->u.present.damageCount = (rects != NULL) ? count : 0u;
    if (command->u.present.damageCount > 0u) {
        memcpy(command->u.present.damage, rects, command->u.present.damageCount * sizeof *rects);
    }
    return true;
}

static bool bvk_batch_present(BtrcGpuBatch* batch, BtrcGpuSurface* surface, BtrcGpuError* error) {
    return bvk_batch_present_damaged(batch, surface, NULL, 0u, error);
}

/* ------------------------------------------------------------------ */
/* Encoding                                                            */
/* ------------------------------------------------------------------ */

#define BVK_INLINE_SURFACES 4u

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
    /* The open render pass's target size, and the color targets it resolves. */
    uint32_t width;
    uint32_t height;
    uint32_t resolveMask;
    bool exhausted;
} BvkEncoder;

static void bvk_batch_note_readback_range(BtrcGpuBatch* batch, BtrcGpuBuffer* buffer, uint64_t offset, uint64_t size) {
    if (batch == NULL || buffer == NULL || buffer->mirror == VK_NULL_HANDLE || offset > buffer->size) { return; }
    if (size > buffer->size - offset) { size = buffer->size - offset; }
    if (!bvk_batch_reference(batch, &buffer->object)) { return; }
    BvkReadbackHint* grown = bvk_grow(batch->readbackHints, &batch->readbackHintCapacity, batch->readbackHintCount + 1u, sizeof *grown);
    if (grown == NULL) {
        batch->exhausted = true;
        return;
    }
    batch->readbackHints = grown;
    batch->readbackHints[batch->readbackHintCount++] = (BvkReadbackHint){buffer, offset, size};
}

/* Declares a use of `buffer` (and optionally a written byte subrange
 * `[offset, offset + size)`) by the command about to be encoded. Uses of the
 * same buffer before `bvk_flush` coalesce so every role sees the buffer's prior
 * writes and a read role never overwrites a write role. */
static void bvk_use_buffer_range(BvkEncoder* encoder, BtrcGpuBuffer* buffer, VkPipelineStageFlags stages, VkAccessFlags access, uint64_t offset, uint64_t size) {
    VkAccessFlags writeAccess = access & BVK_WRITE_ACCESS;
    VkAccessFlags readAccess = access & (VkAccessFlags)~BVK_WRITE_ACCESS;
    if (writeAccess != 0 && buffer->mirror != VK_NULL_HANDLE) {
        if (!buffer->written) {
            BtrcGpuBuffer** grown = bvk_grow(encoder->written, &encoder->writtenCapacity, encoder->writtenCount + 1, sizeof *encoder->written);
            if (grown == NULL) {
                encoder->exhausted = true;
                return;
            }
            encoder->written = grown;
            encoder->written[encoder->writtenCount++] = buffer;
            buffer->written = true;
            buffer->writtenBegin = UINT64_MAX;
            buffer->writtenEnd = 0u;
        }
        if (offset < buffer->size && size > 0u) {
            uint64_t end = size > buffer->size - offset ? buffer->size : offset + size;
            if (offset < buffer->writtenBegin) { buffer->writtenBegin = offset; }
            if (end > buffer->writtenEnd) { buffer->writtenEnd = end; }
        }
    }
    BvkPendingBuffer* entry = NULL;
    for (uint32_t index = 0; index < encoder->pendingBufferCount; index++) {
        if (encoder->pendingBuffers[index].buffer == buffer) {
            entry = &encoder->pendingBuffers[index];
            break;
        }
    }
    if (entry == NULL) {
        BvkPendingBuffer* grown = bvk_grow(encoder->pendingBuffers, &encoder->pendingBufferCapacity, encoder->pendingBufferCount + 1, sizeof *encoder->pendingBuffers);
        if (grown == NULL) {
            encoder->exhausted = true;
            return;
        }
        encoder->pendingBuffers = grown;
        entry = &encoder->pendingBuffers[encoder->pendingBufferCount++];
        memset(entry, 0, sizeof *entry);
        entry->buffer = buffer;
    }
    if (writeAccess != 0) {
        entry->writeStages |= stages;
        entry->writeAccess |= writeAccess;
    }
    if (readAccess != 0) {
        entry->readStages |= stages;
        entry->readAccess |= readAccess;
    }
}

static void bvk_use_buffer(BvkEncoder* encoder, BtrcGpuBuffer* buffer, VkPipelineStageFlags stages, VkAccessFlags access) {
    bvk_use_buffer_range(encoder, buffer, stages, access, 0u, buffer->size);
}

/* The first submission to touch an acquired swapchain image waits for it. */
static void bvk_note_surface(BvkEncoder* encoder, BtrcGpuSurface* surface) {
    if (!surface->waitPending) { return; }
    for (uint32_t index = 0; index < encoder->waitCount; index++) {
        if (encoder->waits[index] == surface) { return; }
    }
    BtrcGpuSurface** grown = bvk_grow(encoder->waits, &encoder->waitCapacity, encoder->waitCount + 1, sizeof *encoder->waits);
    if (grown == NULL) {
        encoder->exhausted = true;
        return;
    }
    encoder->waits = grown;
    encoder->waits[encoder->waitCount++] = surface;
}

/* Declares a use of a range of texture subresources by the command about to be
 * encoded. Uses of the same subresource and layout coalesce before `bvk_flush`. */
static void bvk_use_image(BvkEncoder* encoder, BtrcGpuTexture* texture, uint32_t mip, uint32_t mipCount, uint32_t layer, uint32_t layerCount, VkImageLayout layout, VkPipelineStageFlags stages, VkAccessFlags access) {
    if (texture->surface != NULL) { bvk_note_surface(encoder, texture->surface); }
    VkAccessFlags writeAccess = access & BVK_WRITE_ACCESS;
    VkAccessFlags readAccess = access & (VkAccessFlags)~BVK_WRITE_ACCESS;
    for (uint32_t level = mip; level < mip + mipCount && level < texture->mips; level++) {
        for (uint32_t slice = layer; slice < layer + layerCount && slice < texture->layers; slice++) {
            BvkPendingImage* entry = NULL;
            for (uint32_t index = 0; index < encoder->pendingImageCount; index++) {
                BvkPendingImage* candidate = &encoder->pendingImages[index];
                if (candidate->texture == texture && candidate->level == level && candidate->slice == slice && candidate->layout == layout) {
                    entry = candidate;
                    break;
                }
            }
            if (entry == NULL) {
                BvkPendingImage* grown = bvk_grow(encoder->pendingImages, &encoder->pendingImageCapacity, encoder->pendingImageCount + 1, sizeof *encoder->pendingImages);
                if (grown == NULL) {
                    encoder->exhausted = true;
                    return;
                }
                encoder->pendingImages = grown;
                entry = &encoder->pendingImages[encoder->pendingImageCount++];
                memset(entry, 0, sizeof *entry);
                entry->texture = texture;
                entry->level = level;
                entry->slice = slice;
                entry->layout = layout;
            }
            if (writeAccess != 0) {
                entry->writeStages |= stages;
                entry->writeAccess |= writeAccess;
            }
            if (readAccess != 0 || access == 0) {
                entry->readStages |= stages;
                entry->readAccess |= readAccess;
            }
        }
    }
}

static void bvk_flush_buffer(BvkEncoder* encoder, const BvkPendingBuffer* pending) {
    BtrcGpuBuffer* buffer = pending->buffer;
    BvkUse* use = &buffer->use;
    VkPipelineStageFlags nextStages = pending->writeStages | pending->readStages;
    VkAccessFlags nextAccess = pending->writeAccess | pending->readAccess;
    bool writes = pending->writeAccess != 0;

    if (use->waitStages == 0 && use->writeStages == 0) {
        if (writes) {
            use->writeStages = pending->writeStages;
            use->writeAccess = pending->writeAccess;
            use->waitStages = nextStages;
            use->visibleStages = 0;
            use->visibleAccess = 0;
        } else {
            use->waitStages = pending->readStages;
            use->visibleStages = pending->readStages;
            use->visibleAccess = pending->readAccess;
        }
        return;
    }

    if (!writes) {
        if (use->writeStages == 0) {
            use->waitStages |= pending->readStages;
            use->visibleStages |= pending->readStages;
            use->visibleAccess |= pending->readAccess;
            return;
        }
        bool covered = (use->visibleStages & pending->readStages) == pending->readStages
            && (use->visibleAccess & pending->readAccess) == pending->readAccess;
        if (covered) { return; }
        VkBufferMemoryBarrier* grown = bvk_grow(encoder->bufferBarriers, &encoder->bufferBarrierCapacity, encoder->bufferBarrierCount + 1, sizeof *encoder->bufferBarriers);
        if (grown == NULL) {
            encoder->exhausted = true;
            return;
        }
        encoder->bufferBarriers = grown;
        encoder->bufferBarriers[encoder->bufferBarrierCount++] = (VkBufferMemoryBarrier){
            .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER,
            .srcAccessMask = use->writeAccess,
            .dstAccessMask = pending->readAccess,
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .buffer = buffer->buffer,
            .offset = 0,
            .size = VK_WHOLE_SIZE,
        };
        encoder->sourceStages |= use->writeStages;
        encoder->destinationStages |= pending->readStages;
        use->waitStages |= pending->readStages;
        use->visibleStages |= pending->readStages;
        use->visibleAccess |= pending->readAccess;
        return;
    }

    if (use->writeAccess != 0) {
        VkBufferMemoryBarrier* grown = bvk_grow(encoder->bufferBarriers, &encoder->bufferBarrierCapacity, encoder->bufferBarrierCount + 1, sizeof *encoder->bufferBarriers);
        if (grown == NULL) {
            encoder->exhausted = true;
            return;
        }
        encoder->bufferBarriers = grown;
        encoder->bufferBarriers[encoder->bufferBarrierCount++] = (VkBufferMemoryBarrier){
            .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER,
            .srcAccessMask = use->writeAccess,
            .dstAccessMask = nextAccess,
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .buffer = buffer->buffer,
            .offset = 0,
            .size = VK_WHOLE_SIZE,
        };
        encoder->sourceStages |= use->waitStages | use->writeStages;
        encoder->destinationStages |= nextStages;
    } else {
        /* Pure write-after-read: an execution dependency is sufficient. */
        encoder->sourceStages |= use->waitStages;
        encoder->destinationStages |= pending->writeStages;
    }
    use->writeStages = pending->writeStages;
    use->writeAccess = pending->writeAccess;
    use->waitStages = nextStages;
    use->visibleStages = 0;
    use->visibleAccess = 0;
}

static void bvk_flush_image(BvkEncoder* encoder, const BvkPendingImage* pending) {
    BtrcGpuTexture* texture = pending->texture;
    BvkImageUse* use = &texture->uses[pending->level * texture->layers + pending->slice];
    VkPipelineStageFlags nextStages = pending->writeStages | pending->readStages;
    VkAccessFlags nextAccess = pending->writeAccess | pending->readAccess;
    bool writes = pending->writeAccess != 0;
    /* An imported DMA-BUF's first use takes it over from its producer,
     * which makes the producer's writes visible; the barrier is needed even
     * where the layout stays. */
    bool acquire = texture->foreignOwned;
    bool layoutChanged = use->layout != pending->layout || acquire;

    if (!layoutChanged && !writes) {
        if (use->syncStages == 0) {
            use->waitStages |= pending->readStages;
            use->visibleStages |= pending->readStages;
            use->visibleAccess |= pending->readAccess;
            return;
        }
        bool covered = pending->readAccess != 0
            && (use->visibleStages & pending->readStages) == pending->readStages
            && (use->visibleAccess & pending->readAccess) == pending->readAccess;
        if (covered) { return; }
        VkImageMemoryBarrier* grown = bvk_grow(encoder->imageBarriers, &encoder->imageBarrierCapacity, encoder->imageBarrierCount + 1, sizeof *encoder->imageBarriers);
        if (grown == NULL) {
            encoder->exhausted = true;
            return;
        }
        encoder->imageBarriers = grown;
        encoder->imageBarriers[encoder->imageBarrierCount++] = (VkImageMemoryBarrier){
            .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
            .srcAccessMask = use->writeAccess,
            .dstAccessMask = pending->readAccess,
            .oldLayout = use->layout,
            .newLayout = pending->layout,
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .image = texture->image,
            .subresourceRange = {texture->aspect, pending->level, 1, pending->slice, 1},
        };
        encoder->sourceStages |= use->syncStages;
        encoder->destinationStages |= pending->readStages;
        use->waitStages |= pending->readStages;
        use->visibleStages |= pending->readStages;
        use->visibleAccess |= pending->readAccess;
        return;
    }

    VkImageMemoryBarrier* grown = bvk_grow(encoder->imageBarriers, &encoder->imageBarrierCapacity, encoder->imageBarrierCount + 1, sizeof *encoder->imageBarriers);
    if (grown == NULL) {
        encoder->exhausted = true;
        return;
    }
    encoder->imageBarriers = grown;
    VkPipelineStageFlags srcStages = use->waitStages | use->syncStages;
    if (srcStages == 0) { srcStages = VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT; }
    uint32_t externalQueue = texture->device->foreignQueue ? VK_QUEUE_FAMILY_FOREIGN_EXT : VK_QUEUE_FAMILY_EXTERNAL;
    encoder->imageBarriers[encoder->imageBarrierCount++] = (VkImageMemoryBarrier){
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = use->writeAccess,
        .dstAccessMask = nextAccess,
        .oldLayout = use->layout,
        .newLayout = pending->layout,
        .srcQueueFamilyIndex = acquire ? externalQueue : VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = acquire ? texture->device->queueFamily : VK_QUEUE_FAMILY_IGNORED,
        .image = texture->image,
        .subresourceRange = {texture->aspect, pending->level, 1, pending->slice, 1},
    };
    encoder->sourceStages |= srcStages;
    encoder->destinationStages |= nextStages;
    texture->foreignOwned = false;
    use->layout = pending->layout;
    if (writes) {
        use->syncStages = pending->writeStages;
        use->writeAccess = pending->writeAccess;
        use->waitStages = nextStages;
        use->visibleStages = 0;
        use->visibleAccess = 0;
    } else {
        /* Read-only layout transition (or present): later reads in other stages
         * chain after `nextStages` to wait for the layout transition and gain
         * visibility of its writes. */
        use->syncStages = nextStages;
        use->writeAccess = 0;
        use->waitStages = nextStages;
        use->visibleStages = pending->readAccess != 0 ? pending->readStages : 0;
        use->visibleAccess = pending->readAccess;
    }
}

/* Resolves the command's gathered uses against prior committed state and puts
 * the resulting pipeline barrier before the command about to be encoded. */
static void bvk_flush(BvkEncoder* encoder) {
    for (uint32_t index = 0; index < encoder->pendingBufferCount; index++) { bvk_flush_buffer(encoder, &encoder->pendingBuffers[index]); }
    for (uint32_t index = 0; index < encoder->pendingImageCount; index++) { bvk_flush_image(encoder, &encoder->pendingImages[index]); }
    encoder->pendingBufferCount = 0;
    encoder->pendingImageCount = 0;
    if (encoder->sourceStages == 0 && encoder->bufferBarrierCount == 0 && encoder->imageBarrierCount == 0) { return; }
    VkPipelineStageFlags source = encoder->sourceStages != 0 ? encoder->sourceStages : (VkPipelineStageFlags)VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT;
    encoder->device->vk.CmdPipelineBarrier(encoder->commands, source, encoder->destinationStages, 0, 0, NULL, encoder->bufferBarrierCount, encoder->bufferBarriers, encoder->imageBarrierCount, encoder->imageBarriers);
    encoder->bufferBarrierCount = 0;
    encoder->imageBarrierCount = 0;
    encoder->sourceStages = 0;
    encoder->destinationStages = 0;
}

static VkPipelineStageFlags bvk_pipeline_stage(uint32_t stage) {
    if (stage == BTRC_GPU_STAGE_VERTEX) { return VK_PIPELINE_STAGE_VERTEX_SHADER_BIT; }
    if (stage == BTRC_GPU_STAGE_GEOMETRY) { return VK_PIPELINE_STAGE_GEOMETRY_SHADER_BIT; }
    if (stage == BTRC_GPU_STAGE_PIXEL) { return VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT; }
    return VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;
}

/* The resource an argument pack binds to one slot of one stage. */
static const BtrcGpuBoundResource* bvk_bound(const BvkBindings* bindings, uint32_t stage, uint32_t slot) {
    for (uint32_t index = 0; index < bindings->resourceCount; index++) {
        if (bindings->resources[index].slot == slot && bindings->resources[index].stage == stage) { return &bindings->resources[index]; }
    }
    return NULL;
}

/* Declares every use an argument pack's shaders make of its resources: the
 * access of each binding is the one its descriptor row states. */
static void bvk_use_bindings(BvkEncoder* encoder, const BvkBindings* bindings) {
    for (uint32_t index = 0; index < bindings->pipeline->stageCount; index++) {
        const BtrcGpuShaderDescriptor* shader = bindings->pipeline->shaders[index];
        VkPipelineStageFlags stages = bvk_pipeline_stage(shader->stage);
        for (uint32_t row = 0; row < shader->bindingCount; row++) {
            const BtrcGpuBindingDescriptor* binding = &shader->bindings[row];
            const BtrcGpuBoundResource* resource = bvk_bound(bindings, shader->stage, binding->slot);
            if (resource == NULL) { continue; }
            VkAccessFlags access = VK_ACCESS_SHADER_READ_BIT;
            if (binding->access == BTRC_GPU_ACCESS_WRITE) { access = VK_ACCESS_SHADER_WRITE_BIT; }
            if (binding->access == BTRC_GPU_ACCESS_READ_WRITE) { access = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT; }
            if (binding->kind == BTRC_GPU_BINDING_BUFFER && resource->buffer != NULL) {
                uint64_t span = resource->size != 0u ? resource->size : (resource->offset < resource->buffer->size ? resource->buffer->size - resource->offset : 0u);
                bvk_use_buffer_range(encoder, resource->buffer, stages, access, resource->offset, span);
            } else if ((binding->kind == BTRC_GPU_BINDING_TEXTURE || binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) && resource->texture != NULL) {
                BtrcGpuTexture* texture = resource->texture;
                bvk_use_image(encoder, texture, 0, texture->mips, 0, texture->layers, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL, stages, VK_ACCESS_SHADER_READ_BIT);
            } else if (binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE && resource->texture != NULL) {
                BtrcGpuTexture* texture = resource->texture;
                bvk_use_image(encoder, texture, 0, 1, 0, texture->layers, VK_IMAGE_LAYOUT_GENERAL, stages, access);
            }
        }
    }
}

/* Allocates a descriptor set from the batch's pools, taking another pool
 * from the device when the current one is full. */
static bool bvk_descriptor_set(BvkEncoder* encoder, VkDescriptorSetLayout layout, VkDescriptorSet* set, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    for (int attempt = 0; attempt < 2; attempt++) {
        if (batch->descriptorPoolCount > 0 && attempt == 0) {
            VkDescriptorSetAllocateInfo allocate = {
                .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                .descriptorPool = batch->descriptorPools[batch->descriptorPoolCount - 1],
                .descriptorSetCount = 1,
                .pSetLayouts = &layout,
            };
            VkResult result = device->vk.AllocateDescriptorSets(device->device, &allocate, set);
            if (result == VK_SUCCESS) { return true; }
            if (result != VK_ERROR_OUT_OF_POOL_MEMORY && result != VK_ERROR_FRAGMENTED_POOL) { return bvk_check(device, result, "vkAllocateDescriptorSets", error); }
        }
        VkDescriptorPool* grown = bvk_grow(batch->descriptorPools, &batch->descriptorPoolCapacity, batch->descriptorPoolCount + 1, sizeof *batch->descriptorPools);
        if (grown == NULL) {
            bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory taking a descriptor pool");
            return false;
        }
        batch->descriptorPools = grown;
        VkDescriptorPool pool = VK_NULL_HANDLE;
        if (device->freeDescriptorPoolCount > 0) {
            pool = device->freeDescriptorPools[--device->freeDescriptorPoolCount];
        } else {
            const VkDescriptorPoolSize sizes[] = {
                {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 8u * BVK_POOL_SETS},
                {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC, BVK_POOL_SETS},
                {VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 16u * BVK_POOL_SETS},
                {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 8u * BVK_POOL_SETS},
                {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 8u * BVK_POOL_SETS},
                {VK_DESCRIPTOR_TYPE_SAMPLER, 4u * BVK_POOL_SETS},
            };
            VkDescriptorPoolCreateInfo create = {
                .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                .maxSets = BVK_POOL_SETS,
                .poolSizeCount = sizeof sizes / sizeof sizes[0],
                .pPoolSizes = sizes,
            };
            if (!bvk_check(device, device->vk.CreateDescriptorPool(device->device, &create, NULL, &pool), "vkCreateDescriptorPool", error)) { return false; }
        }
        batch->descriptorPools[batch->descriptorPoolCount++] = pool;
        VkDescriptorSetAllocateInfo allocate = {
            .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
            .descriptorPool = pool,
            .descriptorSetCount = 1,
            .pSetLayouts = &layout,
        };
        return bvk_check(device, device->vk.AllocateDescriptorSets(device->device, &allocate, set), "vkAllocateDescriptorSets", error);
    }
    return false;
}

static uint64_t bvk_hash_u64(uint64_t hash, uint64_t value) {
    hash ^= value;
    hash *= 1099511628211ull;
    return hash;
}

static uint64_t bvk_descriptor_key_hash(uint64_t layoutId, uint32_t stage, const BvkDescriptorBindingKey* keys, uint32_t count) {
    uint64_t hash = 14695981039346656037ull;
    hash = bvk_hash_u64(hash, layoutId);
    hash = bvk_hash_u64(hash, stage);
    hash = bvk_hash_u64(hash, count);
    for (uint32_t index = 0; index < count; index++) {
        hash = bvk_hash_u64(hash, ((uint64_t)keys[index].slot << 32) | keys[index].kind);
        hash = bvk_hash_u64(hash, keys[index].primary);
        hash = bvk_hash_u64(hash, keys[index].secondary);
        hash = bvk_hash_u64(hash, keys[index].range);
    }
    return hash;
}

/* Lazily prepares the device's persistent descriptor cache and pool. */
static bool bvk_descriptor_cache_ready(BtrcGpuDevice* device, BtrcGpuError* error) {
    if (device->descriptorCache == NULL) {
        device->descriptorCache = calloc(BVK_DESCRIPTOR_CACHE, sizeof *device->descriptorCache);
        if (device->descriptorCache == NULL) {
            bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory allocating the descriptor cache");
            return false;
        }
    }
    if (device->cacheDescriptorPool == VK_NULL_HANDLE) {
        const VkDescriptorPoolSize sizes[] = {
            {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 8u * BVK_DESCRIPTOR_CACHE},
            {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC, BVK_DESCRIPTOR_CACHE},
            {VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 16u * BVK_DESCRIPTOR_CACHE},
            {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 8u * BVK_DESCRIPTOR_CACHE},
            {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 8u * BVK_DESCRIPTOR_CACHE},
            {VK_DESCRIPTOR_TYPE_SAMPLER, 4u * BVK_DESCRIPTOR_CACHE},
        };
        VkDescriptorPoolCreateInfo create = {
            .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
            .flags = VK_DESCRIPTOR_POOL_CREATE_FREE_DESCRIPTOR_SET_BIT,
            .maxSets = BVK_DESCRIPTOR_CACHE,
            .poolSizeCount = sizeof sizes / sizeof sizes[0],
            .pPoolSizes = sizes,
        };
        if (!bvk_check(device, device->vk.CreateDescriptorPool(device->device, &create, NULL, &device->cacheDescriptorPool), "vkCreateDescriptorPool", error)) {
            return false;
        }
    }
    return true;
}

/* Looks up or populates a cached descriptor set for one stage. Falls back to
 * the batch's transient pool when every way in the bucket is still in flight. */
static bool bvk_descriptor_cache_acquire(BvkEncoder* encoder, VkDescriptorSetLayout layout, uint64_t layoutId, uint32_t stage, const BvkDescriptorBindingKey* keys, uint32_t keyCount, VkWriteDescriptorSet* writes, uint32_t writeCount, VkDescriptorSet* outSet, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    uint64_t submitValue = atomic_load(&device->submitted) + 1u;
    uint64_t hash = bvk_descriptor_key_hash(layoutId, stage, keys, keyCount);
    if (bvk_descriptor_cache_ready(device, error)) {
        uint32_t base = (uint32_t)(hash & (BVK_DESCRIPTOR_BUCKETS - 1u)) * BVK_DESCRIPTOR_WAYS;
        BvkDescriptorEntry* victim = NULL;
        for (uint32_t way = 0; way < BVK_DESCRIPTOR_WAYS; way++) {
            BvkDescriptorEntry* entry = &device->descriptorCache[base + way];
            if (entry->used && entry->hash == hash && entry->layoutId == layoutId && entry->stage == stage
                && entry->bindingCount == keyCount
                && (keyCount == 0 || memcmp(entry->bindings, keys, keyCount * sizeof *keys) == 0)) {
                entry->lastValue = submitValue;
                *outSet = entry->set;
                return true;
            }
            if (!entry->used) {
                victim = entry;
            } else if (victim == NULL && bvk_submission_complete(device, entry->lastValue)) {
                victim = entry;
            } else if (victim != NULL && victim->used && bvk_submission_complete(device, entry->lastValue)) {
                /* Prefer reusing a completed entry with the same set layout so
                 * no vkFreeDescriptorSets / vkAllocateDescriptorSets runs. */
                bool entrySame = entry->layout == layout;
                bool victimSame = victim->layout == layout;
                if ((entrySame && !victimSame) || (entrySame == victimSame && entry->lastValue < victim->lastValue)) {
                    victim = entry;
                }
            }
        }
        if (victim != NULL) {
            bool ready = true;
            if (!victim->used || victim->layout != layout) {
                if (victim->used && victim->set != VK_NULL_HANDLE) {
                    device->vk.FreeDescriptorSets(device->device, device->cacheDescriptorPool, 1, &victim->set);
                    victim->set = VK_NULL_HANDLE;
                    victim->used = false;
                }
                VkDescriptorSetAllocateInfo allocate = {
                    .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                    .descriptorPool = device->cacheDescriptorPool,
                    .descriptorSetCount = 1,
                    .pSetLayouts = &layout,
                };
                VkResult allocResult = device->vk.AllocateDescriptorSets(device->device, &allocate, &victim->set);
                if (allocResult == VK_ERROR_OUT_OF_POOL_MEMORY || allocResult == VK_ERROR_FRAGMENTED_POOL) {
                    victim->set = VK_NULL_HANDLE;
                    victim->used = false;
                    ready = false;
                } else if (!bvk_check(device, allocResult, "vkAllocateDescriptorSets", error)) {
                    return false;
                }
            }
            if (ready) {
                for (uint32_t w = 0; w < writeCount; w++) { writes[w].dstSet = victim->set; }
                device->vk.UpdateDescriptorSets(device->device, writeCount, writes, 0, NULL);
                victim->hash = hash;
                victim->layout = layout;
                victim->layoutId = layoutId;
                victim->stage = stage;
                victim->bindingCount = keyCount;
                if (keyCount > 0) { memcpy(victim->bindings, keys, keyCount * sizeof *keys); }
                victim->lastValue = submitValue;
                victim->used = true;
                *outSet = victim->set;
                return true;
            }
        }
    }
    VkDescriptorSet set = VK_NULL_HANDLE;
    if (!bvk_descriptor_set(encoder, layout, &set, error)) { return false; }
    for (uint32_t w = 0; w < writeCount; w++) { writes[w].dstSet = set; }
    device->vk.UpdateDescriptorSets(device->device, writeCount, writes, 0, NULL);
    *outSet = set;
    return true;
}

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
        BvkDescriptorBindingKey keys[BTRC_GPU_MAX_BINDING_SLOTS];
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
            keys[count] = key;
            writes[count++] = write;
        }
        if (isPush) {
            device->vk.CmdPushDescriptorSetKHR(encoder->commands, pipeline->bindPoint, pipeline->layout, index, count, writes);
        } else {
            VkDescriptorSet set = VK_NULL_HANDLE;
            if (!bvk_descriptor_cache_acquire(encoder, pipeline->setLayouts[index], pipeline->object.id, index, keys, count, writes, count, &set, error)) {
                return false;
            }
            device->vk.CmdBindDescriptorSets(encoder->commands, pipeline->bindPoint, pipeline->layout, index, 1, &set, dynamicCount, dynamicCount > 0 ? dynamicOffsets : NULL);
        }
    }
    return true;
}

static bool bvk_volume(const BtrcGpuTexture* texture) { return texture->descriptor.dimension == BTRC_GPU_TEXTURE_3D; }

/* A region's `z` and `depth` are array layers, or slices of a 3D texture. */
static VkImageSubresourceLayers bvk_region_layers(const BtrcGpuTextureRegion* region, VkImageAspectFlags aspect) {
    bool volume = bvk_volume(region->texture);
    return (VkImageSubresourceLayers){aspect, region->mipLevel, volume ? 0u : region->z, volume ? 1u : region->depth};
}

static VkOffset3D bvk_region_offset(const BtrcGpuTextureRegion* region) { return (VkOffset3D){(int32_t)region->x, (int32_t)region->y, bvk_volume(region->texture) ? (int32_t)region->z : 0}; }

static VkExtent3D bvk_region_extent(const BtrcGpuTextureRegion* region) { return (VkExtent3D){region->width, region->height, bvk_volume(region->texture) ? region->depth : 1u}; }

static void bvk_use_region(BvkEncoder* encoder, const BtrcGpuTextureRegion* region, VkImageLayout layout, VkAccessFlags access) {
    bool volume = bvk_volume(region->texture);
    bvk_use_image(encoder, region->texture, region->mipLevel, 1, volume ? 0u : region->z, volume ? 1u : region->depth, layout, VK_PIPELINE_STAGE_TRANSFER_BIT, access);
}

static uint64_t bvk_texel_copy_bytes(const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* region) {
    BtrcGpuTexture* texture = region->texture;
    uint32_t texel = bvk_format(texture->descriptor.format)->texelSize;
    if ((texture->aspect & VK_IMAGE_ASPECT_STENCIL_BIT) != 0 && region->aspect == BTRC_GPU_ASPECT_STENCIL) {
        texel = 1u;
    } else if ((texture->aspect & VK_IMAGE_ASPECT_DEPTH_BIT) != 0) {
        texel = 4u;
    }
    uint64_t rowBytes = layout->bytesPerRow != 0u ? (uint64_t)layout->bytesPerRow : (uint64_t)region->width * (uint64_t)texel;
    uint64_t rowsPerImage = layout->rowsPerImage != 0u ? (uint64_t)layout->rowsPerImage : (uint64_t)region->height;
    uint64_t slices = region->depth > 0u ? (uint64_t)region->depth : 1u;
    uint64_t height = region->height > 0u ? (uint64_t)region->height : 1u;
    uint64_t lastRowBytes = (uint64_t)region->width * (uint64_t)texel;
    return (slices - 1u) * rowsPerImage * rowBytes + (height - 1u) * rowBytes + lastRowBytes;
}

static VkBufferImageCopy bvk_texel_copy(const BtrcGpuTexelLayout* layout, const BtrcGpuTextureRegion* region) {
    BtrcGpuTexture* texture = region->texture;
    VkImageAspectFlags aspect = texture->aspect;
    uint32_t texel = bvk_format(texture->descriptor.format)->texelSize;
    if ((texture->aspect & VK_IMAGE_ASPECT_STENCIL_BIT) != 0 && region->aspect == BTRC_GPU_ASPECT_STENCIL) {
        aspect = VK_IMAGE_ASPECT_STENCIL_BIT;
        texel = 1u;
    } else if ((texture->aspect & VK_IMAGE_ASPECT_DEPTH_BIT) != 0) {
        aspect = VK_IMAGE_ASPECT_DEPTH_BIT;
        texel = 4u;
    }
    return (VkBufferImageCopy){
        .bufferOffset = layout->offset,
        .bufferRowLength = texel != 0 ? layout->bytesPerRow / texel : 0,
        .bufferImageHeight = layout->rowsPerImage,
        .imageSubresource = bvk_region_layers(region, aspect),
        .imageOffset = bvk_region_offset(region),
        .imageExtent = bvk_region_extent(region),
    };
}

static uint32_t bvk_mip_extent(uint32_t extent, uint32_t level) {
    uint32_t reduced = extent >> level;
    return reduced > 0 ? reduced : 1u;
}

static void bvk_encode_mipmaps(BvkEncoder* encoder, BtrcGpuTexture* texture) {
    const BtrcGpuTextureDescriptor* descriptor = &texture->descriptor;
    uint32_t depth = bvk_volume(texture) ? descriptor->depthOrLayers : 1u;
    for (uint32_t level = 1; level < texture->mips; level++) {
        bvk_use_image(encoder, texture, level - 1, 1, 0, texture->layers, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
        bvk_use_image(encoder, texture, level, 1, 0, texture->layers, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT);
        bvk_flush(encoder);
        VkImageBlit blit = {
            .srcSubresource = {texture->aspect, level - 1, 0, texture->layers},
            .srcOffsets = {{0, 0, 0}, {(int32_t)bvk_mip_extent(descriptor->width, level - 1), (int32_t)bvk_mip_extent(descriptor->height, level - 1), (int32_t)bvk_mip_extent(depth, level - 1)}},
            .dstSubresource = {texture->aspect, level, 0, texture->layers},
            .dstOffsets = {{0, 0, 0}, {(int32_t)bvk_mip_extent(descriptor->width, level), (int32_t)bvk_mip_extent(descriptor->height, level), (int32_t)bvk_mip_extent(depth, level)}},
        };
        encoder->device->vk.CmdBlitImage(encoder->commands, texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &blit, VK_FILTER_LINEAR);
    }
}

/* The layer of an attachment's view: a 3D texture's slice is a layer of its
 * 2D view, and its use record has one layer. */
static uint32_t bvk_attachment_layer(const BtrcGpuTexture* texture, uint32_t layer) { return bvk_volume(texture) ? 0u : layer; }

static void bvk_use_color(BvkEncoder* encoder, BtrcGpuTexture* texture, uint32_t layer, uint32_t mip) {
    const VkAccessFlags access = VK_ACCESS_COLOR_ATTACHMENT_READ_BIT | VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
    bvk_use_image(encoder, texture, mip, 1, bvk_attachment_layer(texture, layer), 1, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, access);
}

/* Begins the render pass that opens at command `position`. Every use the
 * pass makes (attachments, the resources of each draw, vertex, index and
 * indirect buffers) is declared and settled first: no barrier can be put
 * inside a pass. */
/* The framebuffer for `pass` over `views`: the device's cached one, else a
 * new one cached in a free entry, in one the GPU is done with, or, when every
 * entry is in flight, kept by the batch and destroyed when it retires. */
static VkFramebuffer bvk_framebuffer(BvkEncoder* encoder, VkRenderPass pass, const VkImageView* views, uint32_t count, uint32_t width, uint32_t height, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    uint64_t value = atomic_load(&device->submitted) + 1;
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

static bool bvk_encode_render_begin(BvkEncoder* encoder, uint32_t position, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    const BtrcGpuRenderPassDescriptor* descriptor = batch->commands[position].u.pass;
    const BtrcGpuDepthStencilAttachment* depth = &descriptor->depthStencil;

    BvkPassKey key;
    memset(&key, 0, sizeof key);
    key.colorCount = descriptor->colorCount;
    key.samples = 1;
    VkImageView views[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
    VkClearValue clears[2 * BTRC_GPU_MAX_COLOR_TARGETS + 1];
    memset(clears, 0, sizeof clears);
    uint32_t count = 0;
    uint32_t width = 0;
    uint32_t height = 0;
    uint32_t resolveMask = 0;
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        BtrcGpuTexture* texture = color->texture;
        const BvkFormat* format = bvk_format(texture->descriptor.format);
        key.colors[index] = texture->format;
        key.colorLoad[index] = (uint8_t)color->load;
        key.colorStore[index] = (uint8_t)color->store;
        key.resolve[index] = color->resolve != NULL ? 1 : 0;
        if (color->resolve != NULL) { resolveMask |= 1u << index; }
        key.samples = texture->descriptor.sampleCount;
        width = bvk_mip_extent(texture->descriptor.width, color->mipLevel);
        height = bvk_mip_extent(texture->descriptor.height, color->mipLevel);
        bvk_use_color(encoder, texture, color->layer, color->mipLevel);
        views[count] = bvk_texture_view(texture, color->layer, color->mipLevel, error);
        if (views[count] == VK_NULL_HANDLE) { return false; }
        for (uint32_t channel = 0; channel < 4; channel++) {
            if (format->numeric == 1) {
                clears[count].color.uint32[channel] = (uint32_t)color->clear[channel];
            } else if (format->numeric == 2) {
                clears[count].color.int32[channel] = (int32_t)color->clear[channel];
            } else {
                clears[count].color.float32[channel] = color->clear[channel];
            }
        }
        count++;
    }
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        if (color->resolve == NULL) { continue; }
        /* The resolve target takes the attachment's layer and level where it has them. */
        uint32_t layer = color->layer < color->resolve->descriptor.depthOrLayers ? color->layer : 0u;
        uint32_t mip = color->mipLevel < color->resolve->mips ? color->mipLevel : 0u;
        bvk_use_color(encoder, color->resolve, layer, mip);
        views[count] = bvk_texture_view(color->resolve, layer, mip, error);
        if (views[count] == VK_NULL_HANDLE) { return false; }
        count++;
    }
    if (depth->texture != NULL) {
        BtrcGpuTexture* texture = depth->texture;
        key.depth = texture->format;
        key.depthLoad = (uint8_t)depth->depthLoad;
        key.depthStore = (uint8_t)depth->depthStore;
        key.stencilLoad = (uint8_t)depth->stencilLoad;
        key.stencilStore = (uint8_t)depth->stencilStore;
        key.samples = texture->descriptor.sampleCount;
        if (width == 0) {
            width = texture->descriptor.width;
            height = texture->descriptor.height;
        }
        const VkPipelineStageFlags stages = VK_PIPELINE_STAGE_EARLY_FRAGMENT_TESTS_BIT | VK_PIPELINE_STAGE_LATE_FRAGMENT_TESTS_BIT;
        const VkAccessFlags access = VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_READ_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT;
        bvk_use_image(encoder, texture, 0, 1, 0, 1, VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL, stages, access);
        views[count] = bvk_texture_view(texture, 0, 0, error);
        if (views[count] == VK_NULL_HANDLE) { return false; }
        clears[count].depthStencil.depth = depth->clearDepth;
        clears[count].depthStencil.stencil = depth->clearStencil;
        count++;
    }

    for (uint32_t index = position + 1; index < batch->commandCount && batch->commands[index].kind != BVK_RENDER_END; index++) {
        const BvkCommand* command = &batch->commands[index];
        if (command->kind == BVK_DRAW) {
            bvk_use_bindings(encoder, &command->u.draw.bindings);
            if (command->u.draw.indirect != NULL) { bvk_use_buffer(encoder, command->u.draw.indirect, VK_PIPELINE_STAGE_DRAW_INDIRECT_BIT, VK_ACCESS_INDIRECT_COMMAND_READ_BIT); }
        } else if (command->kind == BVK_SET_VERTEX_BUFFER && command->u.inputBuffer.buffer != NULL) {
            bvk_use_buffer(encoder, command->u.inputBuffer.buffer, VK_PIPELINE_STAGE_VERTEX_INPUT_BIT, VK_ACCESS_VERTEX_ATTRIBUTE_READ_BIT);
        } else if (command->kind == BVK_SET_INDEX_BUFFER && command->u.inputBuffer.buffer != NULL) {
            bvk_use_buffer(encoder, command->u.inputBuffer.buffer, VK_PIPELINE_STAGE_VERTEX_INPUT_BIT, VK_ACCESS_INDEX_READ_BIT);
        } else if (command->kind == BVK_OCCLUSION_BEGIN) {
            BtrcGpuOcclusionPool* pool = command->u.occlusion.pool;
            uint32_t slot = command->u.occlusion.slot;
            if (pool->dirtyReset[slot] != 0u || pool->written[slot] != 0u) {
                device->vk.CmdResetQueryPool(encoder->commands, pool->pool, slot, 1u);
                pool->dirtyReset[slot] = 0u;
                pool->written[slot] = 0u;
            }
        }
    }
    bvk_flush(encoder);

    VkRenderPass pass = bvk_render_pass(device, &key, error);
    if (pass == VK_NULL_HANDLE) { return false; }
    VkFramebuffer framebuffer = bvk_framebuffer(encoder, pass, views, count, width, height, error);
    if (framebuffer == VK_NULL_HANDLE) { return false; }
    VkRenderPassBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO,
        .renderPass = pass,
        .framebuffer = framebuffer,
        .renderArea = {{0, 0}, {width, height}},
        .clearValueCount = count,
        .pClearValues = clears,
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
    encoder->width = width;
    encoder->height = height;
    encoder->resolveMask = resolveMask;
    return true;
}

static bool bvk_encode_draw(BvkEncoder* encoder, const BvkCommand* command, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    if (!bvk_bind(encoder, &command->u.draw.bindings, error)) { return false; }
    if (command->u.draw.indirect == NULL) {
        if (command->u.draw.indexed) {
            device->vk.CmdDrawIndexed(encoder->commands, command->u.draw.count, command->u.draw.instances, command->u.draw.first, command->u.draw.baseVertex, command->u.draw.firstInstance);
        } else {
            device->vk.CmdDraw(encoder->commands, command->u.draw.count, command->u.draw.instances, command->u.draw.first, command->u.draw.firstInstance);
        }
        return true;
    }
    /* Without multiDrawIndirect each draw of the buffer is its own command. */
    VkBuffer indirect = command->u.draw.indirect->buffer;
    uint32_t calls = device->multiDrawIndirect ? 1u : command->u.draw.drawCount;
    uint32_t each = device->multiDrawIndirect ? command->u.draw.drawCount : 1u;
    for (uint32_t call = 0; call < calls; call++) {
        VkDeviceSize offset = command->u.draw.offset + (VkDeviceSize)call * command->u.draw.stride;
        if (command->u.draw.indexed) {
            device->vk.CmdDrawIndexedIndirect(encoder->commands, indirect, offset, each, command->u.draw.stride);
        } else {
            device->vk.CmdDrawIndirect(encoder->commands, indirect, offset, each, command->u.draw.stride);
        }
    }
    return true;
}

static bool bvk_encode_command(BvkEncoder* encoder, uint32_t position, BtrcGpuError* error) {
    BtrcGpuDevice* device = encoder->device;
    const BvkCommand* command = &encoder->batch->commands[position];
    switch (command->kind) {
        case BVK_DISPATCH: {
            bvk_use_bindings(encoder, &command->u.dispatch.bindings);
            if (command->u.dispatch.indirect != NULL) { bvk_use_buffer(encoder, command->u.dispatch.indirect, VK_PIPELINE_STAGE_DRAW_INDIRECT_BIT, VK_ACCESS_INDIRECT_COMMAND_READ_BIT); }
            bvk_flush(encoder);
            if (!bvk_bind(encoder, &command->u.dispatch.bindings, error)) { return false; }
            if (command->u.dispatch.indirect != NULL) {
                device->vk.CmdDispatchIndirect(encoder->commands, command->u.dispatch.indirect->buffer, command->u.dispatch.offset);
            } else {
                device->vk.CmdDispatch(encoder->commands, command->u.dispatch.x, command->u.dispatch.y, command->u.dispatch.z);
            }
            return true;
        }
        case BVK_COPY_BUFFER: {
            bvk_use_buffer(encoder, command->u.copyBuffer.source, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
            bvk_use_buffer_range(encoder, command->u.copyBuffer.destination, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT,
                command->u.copyBuffer.destinationOffset, command->u.copyBuffer.size);
            bvk_flush(encoder);
            VkBufferCopy region = {command->u.copyBuffer.sourceOffset, command->u.copyBuffer.destinationOffset, command->u.copyBuffer.size};
            device->vk.CmdCopyBuffer(encoder->commands, command->u.copyBuffer.source->buffer, command->u.copyBuffer.destination->buffer, 1, &region);
            return true;
        }
        case BVK_COPY_TEXTURE: {
            const BtrcGpuTextureRegion* source = &command->u.copyTexture.source;
            const BtrcGpuTextureRegion* destination = &command->u.copyTexture.destination;
            bvk_use_region(encoder, source, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_ACCESS_TRANSFER_READ_BIT);
            bvk_use_region(encoder, destination, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_ACCESS_TRANSFER_WRITE_BIT);
            bvk_flush(encoder);
            VkImageCopy region = {
                .srcSubresource = bvk_region_layers(source, source->texture->aspect),
                .srcOffset = bvk_region_offset(source),
                .dstSubresource = bvk_region_layers(destination, destination->texture->aspect),
                .dstOffset = bvk_region_offset(destination),
                .extent = bvk_region_extent(source),
            };
            device->vk.CmdCopyImage(encoder->commands, source->texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, destination->texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
            return true;
        }
        case BVK_COPY_BUFFER_TO_TEXTURE: {
            const BtrcGpuTextureRegion* region = &command->u.copyTexels.region;
            bvk_use_buffer(encoder, command->u.copyTexels.buffer, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
            bvk_use_region(encoder, region, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_ACCESS_TRANSFER_WRITE_BIT);
            bvk_flush(encoder);
            VkBufferImageCopy copy = bvk_texel_copy(&command->u.copyTexels.layout, region);
            device->vk.CmdCopyBufferToImage(encoder->commands, command->u.copyTexels.buffer->buffer, region->texture->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &copy);
            return true;
        }
        case BVK_COPY_TEXTURE_TO_BUFFER: {
            const BtrcGpuTextureRegion* region = &command->u.copyTexels.region;
            bvk_use_region(encoder, region, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_ACCESS_TRANSFER_READ_BIT);
            bvk_use_buffer_range(encoder, command->u.copyTexels.buffer, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT,
                command->u.copyTexels.layout.offset, bvk_texel_copy_bytes(&command->u.copyTexels.layout, region));
            bvk_flush(encoder);
            VkBufferImageCopy copy = bvk_texel_copy(&command->u.copyTexels.layout, region);
            device->vk.CmdCopyImageToBuffer(encoder->commands, region->texture->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, command->u.copyTexels.buffer->buffer, 1, &copy);
            return true;
        }
        case BVK_GENERATE_MIPMAPS:
            bvk_encode_mipmaps(encoder, command->u.mipmaps);
            return true;
        case BVK_RENDER_BEGIN:
            return bvk_encode_render_begin(encoder, position, error);
        case BVK_RENDER_END:
            device->vk.CmdEndRenderPass(encoder->commands);
            encoder->width = 0u;
            encoder->height = 0u;
            return true;
        case BVK_SET_VIEWPORT: {
            /* Vulkan 1.1+ allows positive, zero, or negative height, while
             * width must be strictly positive (VUID-VkViewport-width-01770). */
            float width = command->u.viewport.width == 0.0f ? FLT_MIN : command->u.viewport.width;
            VkViewport viewport = {command->u.viewport.x, command->u.viewport.y, width, command->u.viewport.height, command->u.viewport.minDepth, command->u.viewport.maxDepth};
            device->vk.CmdSetViewport(encoder->commands, 0, 1, &viewport);
            return true;
        }
        case BVK_SET_SCISSOR: {
            uint32_t sx = command->u.scissor.x;
            uint32_t sy = command->u.scissor.y;
            uint32_t sw = command->u.scissor.width;
            uint32_t sh = command->u.scissor.height;
            if (encoder->width > 0u && encoder->height > 0u) {
                if (sx >= encoder->width || sy >= encoder->height) {
                    sx = 0u;
                    sy = 0u;
                    sw = 0u;
                    sh = 0u;
                } else {
                    uint32_t maxW = encoder->width - sx;
                    uint32_t maxH = encoder->height - sy;
                    if (sw > maxW) { sw = maxW; }
                    if (sh > maxH) { sh = maxH; }
                }
            }
            VkRect2D scissor = {{(int32_t)sx, (int32_t)sy}, {sw, sh}};
            device->vk.CmdSetScissor(encoder->commands, 0, 1, &scissor);
            return true;
        }
        case BVK_SET_STENCIL_REFERENCE:
            if (command->u.stencilReference.front == command->u.stencilReference.back) {
                device->vk.CmdSetStencilReference(encoder->commands, VK_STENCIL_FACE_FRONT_AND_BACK, command->u.stencilReference.front);
            } else {
                device->vk.CmdSetStencilReference(encoder->commands, VK_STENCIL_FACE_FRONT_BIT, command->u.stencilReference.front);
                device->vk.CmdSetStencilReference(encoder->commands, VK_STENCIL_FACE_BACK_BIT, command->u.stencilReference.back);
            }
            return true;
        case BVK_SET_BLEND_CONSTANTS:
            device->vk.CmdSetBlendConstants(encoder->commands, command->u.blendConstants);
            return true;
        case BVK_OCCLUSION_RESET: {
            BtrcGpuOcclusionPool* pool = command->u.occlusionReset.pool;
            uint32_t first = command->u.occlusionReset.first;
            uint32_t count = command->u.occlusionReset.count;
            device->vk.CmdResetQueryPool(encoder->commands, pool->pool, first, count);
            memset(pool->dirtyReset + first, 0, (size_t)count);
            memset(pool->written + first, 0, (size_t)count);
            return true;
        }
        case BVK_OCCLUSION_BEGIN: {
            VkQueryControlFlags flags = (command->u.occlusion.precise && device->occlusionQueryPrecise) ? VK_QUERY_CONTROL_PRECISE_BIT : 0u;
            device->vk.CmdBeginQuery(encoder->commands, command->u.occlusion.pool->pool, command->u.occlusion.slot, flags);
            return true;
        }
        case BVK_OCCLUSION_END:
            device->vk.CmdEndQuery(encoder->commands, command->u.occlusion.pool->pool, command->u.occlusion.slot);
            command->u.occlusion.pool->written[command->u.occlusion.slot] = 1u;
            return true;
        case BVK_TEXTURE_SHARE: {
            BtrcGpuTexture* texture = command->u.share.texture;
            BvkImageUse* use = &texture->uses[0];
            uint32_t externalQueue = device->foreignQueue ? VK_QUEUE_FAMILY_FOREIGN_EXT : VK_QUEUE_FAMILY_EXTERNAL;
            if (command->u.share.release) {
                if (texture->foreignOwned) { return true; }
                VkPipelineStageFlags srcStages = use->waitStages | use->syncStages;
                if (srcStages == 0) { srcStages = VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT; }
                VkImageMemoryBarrier barrier = {
                    .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
                    .srcAccessMask = use->writeAccess,
                    .dstAccessMask = 0,
                    .oldLayout = use->layout,
                    .newLayout = VK_IMAGE_LAYOUT_GENERAL,
                    .srcQueueFamilyIndex = device->queueFamily,
                    .dstQueueFamilyIndex = externalQueue,
                    .image = texture->image,
                    .subresourceRange = {texture->aspect, 0u, 1u, 0u, 1u},
                };
                device->vk.CmdPipelineBarrier(encoder->commands, srcStages, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0, NULL, 0, NULL, 1, &barrier);
                use->layout = VK_IMAGE_LAYOUT_GENERAL;
                use->syncStages = 0;
                use->writeAccess = 0;
                use->waitStages = 0;
                use->visibleStages = 0;
                use->visibleAccess = 0;
                texture->foreignOwned = true;
            } else if (texture->foreignOwned) {
                VkPipelineStageFlags dstStages = VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT
                    | VK_PIPELINE_STAGE_VERTEX_SHADER_BIT | VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;
                if ((device->info.features & BTRC_GPU_FEATURE_GEOMETRY) != 0u) { dstStages |= VK_PIPELINE_STAGE_GEOMETRY_SHADER_BIT; }
                VkImageMemoryBarrier barrier = {
                    .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
                    .srcAccessMask = 0,
                    .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT | VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT,
                    .oldLayout = use->layout,
                    .newLayout = VK_IMAGE_LAYOUT_GENERAL,
                    .srcQueueFamilyIndex = externalQueue,
                    .dstQueueFamilyIndex = device->queueFamily,
                    .image = texture->image,
                    .subresourceRange = {texture->aspect, 0u, 1u, 0u, 1u},
                };
                device->vk.CmdPipelineBarrier(encoder->commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, dstStages, 0, 0, NULL, 0, NULL, 1, &barrier);
                use->layout = VK_IMAGE_LAYOUT_GENERAL;
                use->syncStages = dstStages;
                use->writeAccess = 0;
                use->waitStages = dstStages;
                use->visibleStages = 0;
                use->visibleAccess = 0;
                texture->foreignOwned = false;
            }
            return true;
        }
        case BVK_SET_VERTEX_BUFFER: {
            VkDeviceSize offset = command->u.inputBuffer.offset;
            device->vk.CmdBindVertexBuffers(encoder->commands, command->u.inputBuffer.index, 1, &command->u.inputBuffer.buffer->buffer, &offset);
            return true;
        }
        case BVK_SET_INDEX_BUFFER: {
            VkIndexType type = command->u.inputBuffer.format == BTRC_GPU_INDEX_UINT16 ? VK_INDEX_TYPE_UINT16 : VK_INDEX_TYPE_UINT32;
            device->vk.CmdBindIndexBuffer(encoder->commands, command->u.inputBuffer.buffer->buffer, command->u.inputBuffer.offset, type);
            return true;
        }
        case BVK_DRAW:
            return bvk_encode_draw(encoder, command, error);
        case BVK_PRESENT: {
            BtrcGpuSurface* surface = command->u.present.surface;
            BtrcGpuTexture* texture = surface->images[surface->current];
            bvk_use_image(encoder, texture, 0, 1, 0, 1, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0);
            bvk_flush(encoder);
            BvkPresentRequest* grown = bvk_grow(encoder->presents, &encoder->presentCapacity, encoder->presentCount + 1, sizeof *encoder->presents);
            if (grown == NULL) {
                encoder->exhausted = true;
                bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory tracking present surfaces");
                return false;
            }
            encoder->presents = grown;
            BvkPresentRequest* req = &encoder->presents[encoder->presentCount++];
            req->surface = surface;
            req->damageCount = command->u.present.damageCount;
            if (req->damageCount > 0u) {
                memcpy(req->damage, command->u.present.damage, req->damageCount * sizeof req->damage[0]);
            }
            return true;
        }
        default:
            bvk_fail(error, BTRC_GPU_INTERNAL, "Vulkan: a batch holds an unknown command");
            return false;
    }
}

/* Copies the host's changes to every mirrored SHARED buffer the batch
 * references to the device, before the batch's own commands. */
static void bvk_encode_uploads(BvkEncoder* encoder) {
    BtrcGpuBatch* batch = encoder->batch;
    uint64_t encoding = ++encoder->device->encodings;
    for (uint32_t index = 0; index < batch->objectCount; index++) {
        if (batch->objects[index]->kind != BVK_KIND_BUFFER) { continue; }
        BtrcGpuBuffer* buffer = (BtrcGpuBuffer*)batch->objects[index];
        if (buffer->mirror == VK_NULL_HANDLE || buffer->visited == encoding) { continue; }
        buffer->visited = encoding;
        if (buffer->dirtyEnd <= buffer->dirtyBegin) { continue; }
        bvk_use_buffer(encoder, buffer, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT);
        bvk_flush(encoder);
        VkBufferCopy region = {buffer->dirtyBegin, buffer->dirtyBegin, buffer->dirtyEnd - buffer->dirtyBegin};
        encoder->device->vk.CmdCopyBuffer(encoder->commands, buffer->mirror, buffer->buffer, 1, &region);
        buffer->dirtyBegin = 0;
        buffer->dirtyEnd = 0;
    }
    /* The upload itself is not a write the host needs back. */
    for (uint32_t index = 0; index < encoder->writtenCount; index++) {
        encoder->written[index]->written = false;
        encoder->written[index]->writtenBegin = UINT64_MAX;
        encoder->written[index]->writtenEnd = 0u;
    }
    encoder->writtenCount = 0;
}

/* Copies every mirrored SHARED buffer the batch wrote back to its mirror,
 * after the batch's own commands, respecting per-batch readback hints and
 * per-buffer readback limits so host-managed regions are never clobbered. */
static void bvk_encode_readbacks(BvkEncoder* encoder) {
    BtrcGpuBatch* batch = encoder->batch;
    uint64_t hintEncoding = ++encoder->device->encodings;
    for (uint32_t index = 0; index < batch->readbackHintCount; index++) {
        BvkReadbackHint* hint = &batch->readbackHints[index];
        BtrcGpuBuffer* buffer = hint->buffer;
        if (buffer == NULL || buffer->mirror == VK_NULL_HANDLE) { continue; }
        buffer->readbackHinted = hintEncoding;
        if (hint->size == 0u || hint->offset >= buffer->size) { continue; }
        uint64_t length = hint->size > buffer->size - hint->offset ? buffer->size - hint->offset : hint->size;
        bvk_use_buffer(encoder, buffer, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
        bvk_flush(encoder);
        VkBufferCopy region = {hint->offset, hint->offset, length};
        encoder->device->vk.CmdCopyBuffer(encoder->commands, buffer->buffer, buffer->mirror, 1, &region);
    }
    for (uint32_t index = 0; index < encoder->writtenCount; index++) {
        BtrcGpuBuffer* buffer = encoder->written[index];
        uint64_t begin = buffer->writtenBegin;
        uint64_t end = buffer->writtenEnd;
        buffer->written = false;
        buffer->writtenBegin = UINT64_MAX;
        buffer->writtenEnd = 0u;
        if (buffer->readbackHinted == hintEncoding) { continue; }
        if (end > buffer->readbackLimit) { end = buffer->readbackLimit; }
        if (begin >= end) { continue; }
        bvk_use_buffer(encoder, buffer, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
        bvk_flush(encoder);
        VkBufferCopy region = {begin, begin, end - begin};
        encoder->device->vk.CmdCopyBuffer(encoder->commands, buffer->buffer, buffer->mirror, 1, &region);
    }
    encoder->writtenCount = 0;
}

/* Takes a command pool for the batch and begins its one command buffer. */
static bool bvk_begin_commands(BvkEncoder* encoder, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    if (device->freeCommandSetCount > 0) {
        batch->commandSet = device->freeCommandSets[--device->freeCommandSetCount];
    } else {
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
    }
    encoder->commands = batch->commandSet.buffer;
    VkCommandBufferBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
    };
    if (!bvk_check(device, device->vk.BeginCommandBuffer(encoder->commands, &begin), "vkBeginCommandBuffer", error)) { return false; }
    /* The batch's GPU time: a timestamp before its first command and one
     * after its last. */
    if (device->queryFreeCount > 0) {
        uint32_t slot = device->queryFree[--device->queryFreeCount];
        atomic_fetch_add_explicit(&device->queryGeneration[slot], 1u, memory_order_acq_rel);
        batch->querySlot = slot;
        device->vk.CmdResetQueryPool(encoder->commands, device->timestamps, 2u * slot, 2u);
        device->vk.CmdWriteTimestamp(encoder->commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, device->timestamps, 2u * slot);
    }
    return true;
}

static bool bvk_encode(BvkEncoder* encoder, BtrcGpuError* error) {
    if (!bvk_begin_commands(encoder, error)) { return false; }
    bvk_encode_uploads(encoder);
    for (uint32_t position = 0; position < encoder->batch->commandCount; position++) {
        if (!bvk_encode_command(encoder, position, error)) { return false; }
    }
    bvk_encode_readbacks(encoder);
    /* Device writes reach host-visible memory (READBACK and SHARED buffers,
     * mirrors) only through a barrier to the host stage; waiting for the
     * timeline does not make them available by itself. */
    VkMemoryBarrier host = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT,
    };
    encoder->device->vk.CmdPipelineBarrier(encoder->commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &host, 0, NULL, 0, NULL);
    uint32_t slot = encoder->batch->querySlot;
    if (slot < BVK_QUERY_SLOTS) { encoder->device->vk.CmdWriteTimestamp(encoder->commands, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, encoder->device->timestamps, 2u * slot + 1u); }
    if (encoder->exhausted) {
        bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory encoding a batch");
        return false;
    }
    return bvk_check(encoder->device, encoder->device->vk.EndCommandBuffer(encoder->commands), "vkEndCommandBuffer", error);
}

/* ------------------------------------------------------------------ */
/* Submission and fences                                               */
/* ------------------------------------------------------------------ */

/* The device's encoder, its scratch arrays emptied for `batch`. */
static BvkEncoder* bvk_encoder_take(BtrcGpuDevice* device, BtrcGpuBatch* batch) {
    BvkEncoder* encoder = device->encoder;
    if (encoder == NULL) {
        encoder = calloc(1, sizeof *encoder);
        if (encoder == NULL) { return NULL; }
        device->encoder = encoder;
    }
    encoder->batch = batch;
    encoder->device = device;
    encoder->commands = VK_NULL_HANDLE;
    encoder->pendingBufferCount = 0;
    encoder->pendingImageCount = 0;
    encoder->bufferBarrierCount = 0;
    encoder->imageBarrierCount = 0;
    encoder->sourceStages = 0;
    encoder->destinationStages = 0;
    encoder->writtenCount = 0;
    encoder->waitCount = 0;
    encoder->presentCount = 0;
    encoder->width = 0;
    encoder->height = 0;
    encoder->resolveMask = 0;
    encoder->exhausted = false;
    return encoder;
}

static void bvk_encoder_free(BvkEncoder* encoder) {
    if (encoder == NULL) { return; }
    free(encoder->pendingBuffers);
    free(encoder->pendingImages);
    free(encoder->bufferBarriers);
    free(encoder->imageBarriers);
    free(encoder->written);
    free(encoder->waits);
    free(encoder->presents);
    free(encoder);
}

/* A fence record from the device's pool, or a new one. */
static BtrcGpuFence* bvk_fence_take(BtrcGpuDevice* device) {
    bvk_fence_lock(device);
    BtrcGpuFence* fence = device->freeFences;
    if (fence != NULL) {
        device->freeFences = fence->nextFree;
        device->freeFenceCount--;
    }
    bvk_fence_unlock(device);
    if (fence == NULL) { fence = malloc(sizeof *fence); }
    if (fence == NULL) { return NULL; }
    memset(fence, 0, sizeof *fence);
    fence->device = device;
    fence->querySlot = BVK_QUERY_SLOTS;
    atomic_init(&fence->refs, 1u);
    atomic_init(&fence->reportExecution, false);
    atomic_init(&fence->gpuNs, BTRC_GPU_EXECUTION_UNAVAILABLE);
    return fence;
}

/* Returns a fence record to the pool. Any thread. */
static void bvk_fence_give(BtrcGpuFence* fence) {
    if (fence == NULL || atomic_fetch_sub_explicit(&fence->refs, 1u, memory_order_acq_rel) != 1u) { return; }
    BtrcGpuDevice* device = fence->device;
    bvk_fence_lock(device);
    bool kept = device->freeFenceCount < BVK_RECORD_POOL;
    if (kept) {
        fence->nextFree = device->freeFences;
        device->freeFences = fence;
        device->freeFenceCount++;
    }
    bvk_fence_unlock(device);
    if (!kept) { free(fence); }
}

static BtrcGpuFence* bvk_batch_submit(BtrcGpuBatch* batch, BtrcGpuError* error) {
    BtrcGpuDevice* device = batch->device;
    bvk_collect(device);
    BtrcGpuFence* fence = batch->exhausted ? NULL : bvk_fence_take(device);
    BvkEncoder* encoder = fence != NULL ? bvk_encoder_take(device, batch) : NULL;
    if (encoder == NULL) {
        bvk_fence_give(fence);
        bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory submitting a batch");
        bvk_batch_retire(batch);
        return NULL;
    }
    if (!bvk_encode(encoder, error)) {
        bvk_fence_give(fence);
        bvk_batch_retire(batch);
        return NULL;
    }

    uint64_t value = atomic_load(&device->submitted) + 1;
    VkSemaphore inlineWaits[BVK_INLINE_SURFACES];
    VkPipelineStageFlags inlineWaitStages[BVK_INLINE_SURFACES];
    uint64_t inlineWaitValues[BVK_INLINE_SURFACES];
    VkSemaphore inlineSignals[BVK_INLINE_SURFACES + 1];
    uint64_t inlineSignalValues[BVK_INLINE_SURFACES + 1];

    VkSemaphore* waits = inlineWaits;
    VkPipelineStageFlags* waitStages = inlineWaitStages;
    uint64_t* waitValues = inlineWaitValues;
    VkSemaphore* signals = inlineSignals;
    uint64_t* signalValues = inlineSignalValues;
    uint32_t totalSignals = encoder->presentCount + (device->hasTimeline ? 1u : 0u);
    if (encoder->waitCount > BVK_INLINE_SURFACES) {
        waits = (VkSemaphore*)calloc(encoder->waitCount, sizeof *waits);
        waitStages = (VkPipelineStageFlags*)calloc(encoder->waitCount, sizeof *waitStages);
        waitValues = (uint64_t*)calloc(encoder->waitCount, sizeof *waitValues);
    }
    if (totalSignals > BVK_INLINE_SURFACES + 1u) {
        signals = (VkSemaphore*)calloc(totalSignals, sizeof *signals);
        signalValues = (uint64_t*)calloc(totalSignals, sizeof *signalValues);
    }
    if (waits == NULL || waitStages == NULL || waitValues == NULL || signals == NULL || signalValues == NULL) {
        if (waits != inlineWaits) { free(waits); }
        if (waitStages != inlineWaitStages) { free(waitStages); }
        if (waitValues != inlineWaitValues) { free(waitValues); }
        if (signals != inlineSignals) { free(signals); }
        if (signalValues != inlineSignalValues) { free(signalValues); }
        bvk_fence_give(fence);
        bvk_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Vulkan: out of memory allocating submission semaphores");
        bvk_batch_retire(batch);
        return NULL;
    }
    for (uint32_t index = 0; index < encoder->waitCount; index++) {
        waits[index] = encoder->waits[index]->acquired;
        waitStages[index] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
        waitValues[index] = 0;
    }
    BvkSync* sync = NULL;
    VkFence submitFence = VK_NULL_HANDLE;
    uint32_t signalCount = 0;
    if (device->hasTimeline) {
        signals[0] = device->timeline;
        signalValues[0] = value;
        signalCount = 1;
    } else {
        sync = bvk_sync_take(device, value, error);
        if (sync == NULL) {
            if (waits != inlineWaits) { free(waits); }
            if (waitStages != inlineWaitStages) { free(waitStages); }
            if (waitValues != inlineWaitValues) { free(waitValues); }
            if (signals != inlineSignals) { free(signals); }
            if (signalValues != inlineSignalValues) { free(signalValues); }
            bvk_fence_give(fence);
            bvk_batch_retire(batch);
            return NULL;
        }
        submitFence = sync->fence;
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
    bool telemetryActive = btrcGpuTelemetryIsActive();
    bool submitted = bvk_check(device, device->vk.QueueSubmit(device->queue, 1, &submit, submitFence), "vkQueueSubmit", error);
    if (waits != inlineWaits) { free(waits); }
    if (waitStages != inlineWaitStages) { free(waitStages); }
    if (waitValues != inlineWaitValues) { free(waitValues); }
    if (signals != inlineSignals) { free(signals); }
    if (signalValues != inlineSignalValues) { free(signalValues); }
    if (!submitted) {
        if (telemetryActive) {
            btrcGpuTelemetryEmitExecution(BTRC_GPU_EXECUTION_UNAVAILABLE, true);
        }
        bvk_sync_release(device, sync);
        bvk_fence_give(fence);
        bvk_batch_retire(batch);
        return NULL;
    }
    uint64_t queryGeneration = batch->querySlot < BVK_QUERY_SLOTS ? (uint64_t)atomic_load(&device->queryGeneration[batch->querySlot]) : 0u;
    if (sync != NULL) {
        sync->submitted = true;
        bvk_fence_lock(device);
        BvkSync* previous = device->lastSync;
        device->lastSync = bvk_sync_retain(sync);
        bvk_fence_unlock(device);
        bvk_sync_release(device, previous);
    }
    atomic_store(&device->submitted, value);
    for (uint32_t index = 0; index < encoder->waitCount; index++) {
        BtrcGpuSurface* surface = encoder->waits[index];
        surface->waitPending = false;
        if (surface->acquireValues != NULL && surface->acquiredSlot < surface->semaphoreCount) {
            surface->acquireValues[surface->acquiredSlot] = value;
        }
    }
    for (uint32_t index = 0; index < encoder->presentCount; index++) {
        const BvkPresentRequest* request = &encoder->presents[index];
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
        if (device->incrementalPresent && request->damageCount > 0u) {
            uint32_t clampedCount = 0u;
            for (uint32_t r = 0u; r < request->damageCount && r < BTRC_GPU_MAX_DAMAGE_RECTS; r++) {
                uint32_t x = request->damage[r].x;
                uint32_t y = request->damage[r].y;
                uint32_t w = request->damage[r].width;
                uint32_t h = request->damage[r].height;
                if (w == 0u || h == 0u || x >= surface->width || y >= surface->height) { continue; }
                if (w > surface->width - x) { w = surface->width - x; }
                if (h > surface->height - y) { h = surface->height - y; }
                vkRects[clampedCount++] = (VkRectLayerKHR){
                    .offset = {(int32_t)x, (int32_t)y},
                    .extent = {w, h},
                    .layer = 0,
                };
            }
            if (clampedCount > 0u) {
                region.rectangleCount = clampedCount;
                region.pRectangles = vkRects;
                present.pNext = &regions;
            }
        }
        VkResult result = device->vk.QueuePresentKHR(device->queue, &present);
        /* The frame is gone either way; the next acquire reports the reason. */
        if (result == VK_SUBOPTIMAL_KHR || result == VK_ERROR_OUT_OF_DATE_KHR || result == VK_ERROR_SURFACE_LOST_KHR) {
            surface->outdated = true;
        }
        if (result == VK_ERROR_DEVICE_LOST) { atomic_store(&device->lost, true); }
        if (result == VK_SUCCESS || result == VK_SUBOPTIMAL_KHR) {
            surface->presentSerial++;
            if (surface->imagePresentSerial != NULL && surface->current < surface->imageCount) {
                surface->imagePresentSerial[surface->current] = surface->presentSerial;
            }
            if (btrcGpuTelemetryIsActive()) {
                uint64_t presentNs = bvk_now_ns();
                uint64_t prevNs = surface->lastPresentNs;
                uint64_t intervalNs = (prevNs != 0ull && presentNs >= prevNs) ? (presentNs - prevNs) : 0ull;
                surface->lastPresentNs = presentNs;
                btrcGpuTelemetryEmitPresent(presentNs, intervalNs);
            } else {
                surface->lastPresentNs = 0ull;
            }
        } else if (result != VK_ERROR_OUT_OF_DATE_KHR) {
            /* Out of date after a resize is not an error: the next acquire
             * counts the retry and the caller recreates the swapchain. */
            btrcGpuTelemetryEmitError((int32_t)bvk_status(result));
        }
        surface->holding = false;
    }
    batch->value = value;
    batch->sync = bvk_sync_retain(sync);
    atomic_store_explicit(&fence->refs, 2u, memory_order_relaxed);
    atomic_store_explicit(&fence->reportExecution, telemetryActive, memory_order_relaxed);
    batch->submission = fence;
    batch->submittedToQueue = true;
    batch->next = NULL;
    BtrcGpuFence* previousFence = device->pendingTail != NULL ? device->pendingTail->submission : NULL;
    fence->previousSlot = previousFence != NULL ? previousFence->querySlot : BVK_QUERY_SLOTS;
    fence->previousGeneration = previousFence != NULL ? previousFence->queryGeneration : 0u;
    atomic_init(&fence->previousEnd, device->lastStampEnd);
    if (device->pendingTail != NULL) {
        device->pendingTail->next = batch;
    } else {
        device->pendingHead = batch;
    }
    device->pendingTail = batch;
    fence->value = value;
    fence->sync = sync;
    fence->querySlot = batch->querySlot;
    fence->queryGeneration = queryGeneration;
    return fence;
}

static BtrcGpuFenceState bvk_fence_state(BtrcGpuFence* fence) {
    BtrcGpuDevice* device = fence->device;
    if (atomic_load(&device->lost)) {
        bvk_report_execution(fence, true);
        return BTRC_GPU_FENCE_FAILED;
    }
    if (device->hasTimeline) {
        uint64_t done = 0;
        VkResult result = device->vk.GetSemaphoreCounterValue(device->device, device->timeline, &done);
        if (result != VK_SUCCESS) {
            if (result == VK_ERROR_DEVICE_LOST) { atomic_store(&device->lost, true); }
            btrcGpuTelemetryEmitError((int32_t)bvk_status(result));
            bvk_report_execution(fence, true);
            return BTRC_GPU_FENCE_FAILED;
        }
        if (done >= fence->value) {
            bvk_report_execution(fence, false);
            return BTRC_GPU_FENCE_SIGNALED;
        }
        return BTRC_GPU_FENCE_PENDING;
    }
    if (fence->sync == NULL || atomic_load(&device->completed) >= fence->value) {
        bvk_report_execution(fence, false);
        return BTRC_GPU_FENCE_SIGNALED;
    }
    VkResult result = device->vk.GetFenceStatus(device->device, fence->sync->fence);
    if (result == VK_SUCCESS) {
        bvk_mark_completed(device, fence->value);
        bvk_report_execution(fence, false);
        return BTRC_GPU_FENCE_SIGNALED;
    }
    if (result == VK_NOT_READY) { return BTRC_GPU_FENCE_PENDING; }
    if (result == VK_ERROR_DEVICE_LOST) { atomic_store(&device->lost, true); }
    btrcGpuTelemetryEmitError((int32_t)bvk_status(result));
    bvk_report_execution(fence, true);
    return BTRC_GPU_FENCE_FAILED;
}

static BtrcGpuFenceState bvk_fence_wait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    BtrcGpuFenceState state = fence->device->hasTimeline
        ? bvk_wait_value(fence->device, fence->value, timeoutNanoseconds, error)
        : bvk_wait_sync(fence->device, fence->sync, timeoutNanoseconds, error);
    if (state != BTRC_GPU_FENCE_PENDING) {
        bvk_report_execution(fence, state == BTRC_GPU_FENCE_FAILED);
    }
    return state;
}

static void bvk_fence_destroy(BtrcGpuFence* fence) {
    if (fence == NULL) { return; }
    if (fence->sync != NULL) { bvk_sync_release(fence->device, fence->sync); }
    bvk_fence_give(fence);
}

/* A user can observe completion before or after the batch retires. The first
 * reader saves the duration. If a query was recycled during the read, the
 * retiring batch already stored the result on this fence. */
static bool bvk_finished_gpu_time(BtrcGpuFence* fence, uint64_t* nanoseconds) {
    uint_fast64_t ns = atomic_load_explicit(&fence->gpuNs, memory_order_acquire);
    if (ns == BTRC_GPU_EXECUTION_UNAVAILABLE) {
        uint64_t begin, end;
        if (bvk_read_stamps(fence->device, fence->querySlot, fence->queryGeneration, &begin, &end)) {
            uint64_t unused, previous;
            if (!bvk_read_stamps(fence->device, fence->previousSlot, fence->previousGeneration, &unused, &previous)) {
                previous = atomic_load_explicit(&fence->previousEnd, memory_order_acquire);
            }
            uint64_t measured = bvk_elapsed(fence->device, begin, end, previous);
            if (atomic_compare_exchange_strong(&fence->gpuNs, &ns, measured)) { ns = measured; }
        } else {
            ns = atomic_load_explicit(&fence->gpuNs, memory_order_acquire);
        }
    }
    if (ns == BTRC_GPU_EXECUTION_UNAVAILABLE) { return false; }
    *nanoseconds = (uint64_t)ns;
    return true;
}

static bool bvk_fence_gpu_time(BtrcGpuFence* fence, uint64_t* nanoseconds) {
    if (!bvk_submission_complete(fence->device, fence->value)) { return false; }
    return bvk_finished_gpu_time(fence, nanoseconds);
}

#endif /* BTRC_GPU_VULKAN_BATCH_H */
