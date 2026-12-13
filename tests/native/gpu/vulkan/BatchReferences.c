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

int main(void) {
    BtrcGpuDevice device = {0};
    device.hasTimeline = true;
    atomic_init(&device.lost, false);
    device.vk.GetSemaphoreCounterValue = probe_counter;
    device.vk.DestroyBuffer = probe_destroy;
    check_pool(&device);
    check_partial_failure(&device);
    check_spill(&device);
    check_retirement(&device);
    bvk_records_free(&device);
    CHECK(device.freeBatches == NULL && device.freeBatchCount == 0u && destroyed == 1u && released == 1u);
    puts("PASS Vulkan inline references, spill, cancellation and retirement");
    return 0;
}
