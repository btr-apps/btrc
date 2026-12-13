/* Waiting (docs/design/gpu-native.md, section 5.5): a wait is bounded by
 * monotonic time, running out of time is not a failure and cancels nothing,
 * a failed fence reports its cause, and neither a fence nor a device is
 * bound to the thread that made it. */
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "front_test.h"

#include <pthread.h>
#include <time.h>

#define MILLISECOND 1000000u

static uint64_t monotonic_nanoseconds(void) {
    struct timespec now;
    (void)clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000000000u + (uint64_t)now.tv_nsec;
}

static BtrcGpuFence* submit_copy(BtrcGpuDevice* device, BtrcGpuBuffer* source, BtrcGpuBuffer* destination) {
    BtrcGpuBatch* batch = front_new_batch(device);
    BtrcGpuError error;
    BtrcGpuFence* fence;
    if (!btrc_gpu_batch_copy_buffer(batch, source, 0u, destination, 0u, 16u, &error)) { exit(2); }
    fence = btrc_gpu_batch_submit(batch, &error);
    if (fence == NULL) { exit(2); }
    return fence;
}

static void* release_after_delay(void* unused) {
    struct timespec delay = {0, 100 * (long)MILLISECOND};
    (void)unused;
    (void)nanosleep(&delay, NULL);
    btrc_gpu_fake_release_fences();
    return NULL;
}

typedef struct Worker {
    BtrcGpuDevice* device;
    BtrcGpuFence* fence;
    bool succeeded;
} Worker;

/* Uses a device and waits on a fence, both made by the main thread. */
static void* work_on_another_thread(void* context) {
    Worker* worker = (Worker*)context;
    BtrcGpuBuffer* source = front_new_buffer(worker->device, 16u, 0u, BTRC_GPU_STORAGE_UPLOAD);
    BtrcGpuBuffer* destination = front_new_buffer(worker->device, 16u, 0u, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch = front_new_batch(worker->device);
    BtrcGpuError error;
    unsigned char* bytes = (unsigned char*)btrc_gpu_buffer_contents(source);
    memset(&error, 0, sizeof error);
    memset(bytes, 0x5A, 16u);
    btrc_gpu_buffer_did_modify(source, 0u, 16u);
    worker->succeeded = btrc_gpu_batch_copy_buffer(batch, source, 0u, destination, 0u, 16u, &error) && front_run_batch(batch);
    worker->succeeded = worker->succeeded && ((unsigned char*)btrc_gpu_buffer_contents(destination))[15] == 0x5A;
    worker->succeeded = worker->succeeded && btrc_gpu_fence_wait(worker->fence, UINT64_MAX, &error) == BTRC_GPU_FENCE_SIGNALED;
    worker->succeeded = worker->succeeded && btrc_gpu_device_wait_idle(worker->device, UINT64_MAX, &error);
    btrc_gpu_buffer_destroy(source);
    btrc_gpu_buffer_destroy(destination);
    return NULL;
}

int main(void) {
    BtrcGpuDevice* device;
    BtrcGpuBuffer* source;
    BtrcGpuBuffer* destination;
    BtrcGpuFence* fence;
    BtrcGpuError error;
    pthread_t thread;
    Worker worker;
    uint64_t started;
    uint64_t elapsed;
    btrc_gpu_fake_install();
    device = front_open_device();
    source = front_new_buffer(device, 16u, 0u, BTRC_GPU_STORAGE_UPLOAD);
    destination = front_new_buffer(device, 16u, 0u, BTRC_GPU_STORAGE_READBACK);

    /* Signaled work. */
    fence = submit_copy(device, source, destination);
    CHECK(btrc_gpu_fence_state(fence) == BTRC_GPU_FENCE_SIGNALED);
    CHECK(btrc_gpu_fence_wait(fence, 0u, &error) == BTRC_GPU_FENCE_SIGNALED);
    CHECK(btrc_gpu_device_wait_idle(device, 0u, &error));
    btrc_gpu_fence_destroy(fence);
    printf("PASS signaled\n");

    /* Work that does not finish: the wait gives up after its time and says
     * so without an error, and the fence can be waited on again. */
    btrc_gpu_fake_set_fence_mode(1u);
    fence = submit_copy(device, source, destination);
    memset(&error, 0x7F, sizeof error);
    error.status = BTRC_GPU_OK;
    started = monotonic_nanoseconds();
    CHECK(btrc_gpu_fence_wait(fence, 50u * MILLISECOND, &error) == BTRC_GPU_FENCE_PENDING);
    elapsed = monotonic_nanoseconds() - started;
    CHECK(elapsed >= 50u * MILLISECOND);
    CHECK(elapsed < 5000u * (uint64_t)MILLISECOND);
    CHECK(error.status == BTRC_GPU_OK && error.message[0] == 0x7F);
    CHECK(btrc_gpu_fence_state(fence) == BTRC_GPU_FENCE_PENDING);
    CHECK(btrc_gpu_fence_wait(fence, 0u, &error) == BTRC_GPU_FENCE_PENDING);
    memset(&error, 0, sizeof error);
    started = monotonic_nanoseconds();
    CHECK(!btrc_gpu_device_wait_idle(device, 20u * MILLISECOND, &error));
    CHECK(monotonic_nanoseconds() - started >= 20u * MILLISECOND);
    CHECK(error.status == BTRC_GPU_TIMEOUT);
    printf("PASS timeout\n");

    /* A later signal, from another thread, ends an unbounded wait. */
    CHECK(pthread_create(&thread, NULL, release_after_delay, NULL) == 0);
    started = monotonic_nanoseconds();
    CHECK(btrc_gpu_fence_wait(fence, UINT64_MAX, &error) == BTRC_GPU_FENCE_SIGNALED);
    CHECK(monotonic_nanoseconds() - started >= 50u * MILLISECOND);
    CHECK(pthread_join(thread, NULL) == 0);
    CHECK(btrc_gpu_fence_state(fence) == BTRC_GPU_FENCE_SIGNALED);
    CHECK(btrc_gpu_device_wait_idle(device, 0u, &error));
    btrc_gpu_fence_destroy(fence);
    printf("PASS later signal\n");

    /* Failed work reports its cause. */
    btrc_gpu_fake_set_fence_mode(2u);
    fence = submit_copy(device, source, destination);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_fence_state(fence) == BTRC_GPU_FENCE_FAILED);
    CHECK(btrc_gpu_fence_wait(fence, 50u * MILLISECOND, &error) == BTRC_GPU_FENCE_FAILED);
    CHECK(error.status != BTRC_GPU_OK && strcmp(error.message, "fake fence failure") == 0);
    btrc_gpu_fence_destroy(fence);
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_fence_wait(NULL, 0u, &error) == BTRC_GPU_FENCE_FAILED && error.status == BTRC_GPU_INVALID_ARGUMENT);
    CHECK(btrc_gpu_fence_state(NULL) == BTRC_GPU_FENCE_FAILED);
    btrc_gpu_fence_destroy(NULL);
    printf("PASS failure\n");

    /* A device made here works on another thread, which also waits on a
     * fence made here while this thread releases it. */
    btrc_gpu_fake_set_fence_mode(1u);
    fence = submit_copy(device, source, destination);
    btrc_gpu_fake_set_fence_mode(0u);
    worker.device = device;
    worker.fence = fence;
    worker.succeeded = false;
    CHECK(pthread_create(&thread, NULL, work_on_another_thread, &worker) == 0);
    (void)release_after_delay(NULL);
    CHECK(pthread_join(thread, NULL) == 0);
    CHECK(worker.succeeded);
    btrc_gpu_fence_destroy(fence);
    printf("PASS another thread\n");

    /* Per-buffer wait: waits only on the last batch that wrote the buffer,
     * never calls device_wait_idle, and returns immediately when untouched. */
    {
        BtrcGpuBuffer* untouched = front_new_buffer(device, 16u, BTRC_GPU_BUFFER_STORAGE, BTRC_GPU_STORAGE_SHARED);
        BtrcGpuBuffer* targetA = front_new_buffer(device, 16u, 0u, BTRC_GPU_STORAGE_READBACK);
        BtrcGpuBuffer* targetB = front_new_buffer(device, 16u, 0u, BTRC_GPU_STORAGE_READBACK);
        uint32_t idleBefore = btrc_gpu_fake_call_count("device_wait_idle");
        uint32_t fenceWaitBefore = btrc_gpu_fake_call_count("fence_wait");

        /* Batch A writes targetA and completes; Batch B writes targetB and stays pending. */
        btrc_gpu_fake_set_fence_mode(0u);
        BtrcGpuFence* fenceA = submit_copy(device, source, targetA);
        btrc_gpu_fake_set_fence_mode(1u);
        BtrcGpuFence* fenceB = submit_copy(device, source, targetB);

        /* Untouched buffer: zero wait, zero fence_wait, zero device_wait_idle. */
        CHECK(btrc_gpu_buffer_wait(untouched, 0u, &error));
        CHECK(btrc_gpu_fake_call_count("device_wait_idle") == idleBefore);
        CHECK(btrc_gpu_fake_call_count("fence_wait") == fenceWaitBefore);

        /* targetA completed even though unrelated Batch B is still pending. */
        CHECK(btrc_gpu_buffer_wait(targetA, 0u, &error));
        CHECK(btrc_gpu_fake_call_count("device_wait_idle") == idleBefore);
        /* A second wait on targetA skips fence_wait since its lastWrite cleared. */
        uint32_t afterFirstWait = btrc_gpu_fake_call_count("fence_wait");
        CHECK(btrc_gpu_buffer_wait(targetA, 0u, &error));
        CHECK(btrc_gpu_fake_call_count("fence_wait") == afterFirstWait);

        /* targetB is still pending: times out without calling device_wait_idle. */
        memset(&error, 0, sizeof error);
        CHECK(!btrc_gpu_buffer_wait(targetB, 20u * MILLISECOND, &error));
        CHECK(error.status == BTRC_GPU_TIMEOUT);
        CHECK(btrc_gpu_fake_call_count("device_wait_idle") == idleBefore);

        /* Releasing fences lets targetB wait succeed. */
        btrc_gpu_fake_release_fences();
        CHECK(btrc_gpu_buffer_wait(targetB, UINT64_MAX, &error));
        CHECK(btrc_gpu_fake_call_count("device_wait_idle") == idleBefore);

        /* Destroying a buffer while an open batch recorded a write to it must not crash on discard. */
        BtrcGpuBuffer* ephemeral = front_new_buffer(device, 16u, 0u, BTRC_GPU_STORAGE_READBACK);
        BtrcGpuBatch* discardedBatch = front_new_batch(device);
        CHECK(btrc_gpu_batch_copy_buffer(discardedBatch, source, 0u, ephemeral, 0u, 16u, &error));
        btrc_gpu_buffer_destroy(ephemeral);
        btrc_gpu_batch_discard(discardedBatch);

        /* NULL buffer fails cleanly. */
        memset(&error, 0, sizeof error);
        CHECK(!btrc_gpu_buffer_wait(NULL, 0u, &error) && error.status == BTRC_GPU_INVALID_ARGUMENT);

        btrc_gpu_fence_destroy(fenceA);
        btrc_gpu_fence_destroy(fenceB);
        btrc_gpu_buffer_destroy(untouched);
        btrc_gpu_buffer_destroy(targetA);
        btrc_gpu_buffer_destroy(targetB);
        btrc_gpu_fake_set_fence_mode(0u);
    }
    printf("PASS buffer wait\n");

    btrc_gpu_buffer_destroy(source);
    btrc_gpu_buffer_destroy(destination);
    btrc_gpu_device_close(device);
    return front_finish("front_waits");
}
