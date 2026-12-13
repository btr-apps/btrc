/* The upload ring (docs/design/gpu-native.md, "The upload ring"): bytes
 * reserved in shared staging pages, copies recorded into one batch that the
 * next submit sends first, pages reused once the GPU is done with them, and
 * nothing new allocated by a steady stream of uploads. */
#include "front_test.h"

/* Copies `size` bytes of a DEVICE buffer into a readback buffer and returns
 * the readback buffer, whose contents the caller reads and destroys. */
static BtrcGpuBuffer* read_buffer(BtrcGpuDevice* device, BtrcGpuBuffer* source, uint64_t size) {
    BtrcGpuBuffer* readback = front_new_buffer(device, size, 0u, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch = front_new_batch(device);
    ACCEPTED(btrc_gpu_batch_copy_buffer(batch, source, 0u, readback, 0u, size, &error_));
    CHECK(front_run_batch(batch));
    return readback;
}

static void test_buffer_uploads(BtrcGpuDevice* device) {
    uint32_t usage = BTRC_GPU_BUFFER_STORAGE | BTRC_GPU_BUFFER_COPY_SOURCE | BTRC_GPU_BUFFER_COPY_DESTINATION;
    BtrcGpuBuffer* target = front_new_buffer(device, 256u, usage, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuUploadSpan first;
    BtrcGpuUploadSpan second;
    BtrcGpuUploadStatistics statistics;
    BtrcGpuError error;
    memset(&error, 0, sizeof error);
    unsigned char* bytes = (unsigned char*)btrc_gpu_upload_reserve(device, 64u, 16u, &first, &error);
    CHECK(bytes != NULL && first.bytes == bytes && first.size == 64u && first.offset == 0u && first.buffer != NULL);
    for (uint32_t index = 0u; index < 64u; index++) { bytes[index] = (unsigned char)(index + 1u); }
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &first, target, 0u, &error_));
    /* A second reservation shares the page, at the alignment asked for. */
    bytes = (unsigned char*)btrc_gpu_upload_reserve(device, 8u, 256u, &second, &error);
    CHECK(bytes != NULL && second.buffer == first.buffer && second.offset == 256u);
    memset(bytes, 0xAB, 8u);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &second, target, 128u, &error_));
    /* Nothing is submitted until a batch is. */
    CHECK(btrc_gpu_fake_call_count("batch_submit") == 0u);

    BtrcGpuBuffer* readback = read_buffer(device, target, 256u);
    /* The copies went first, in their own submit. */
    CHECK(btrc_gpu_fake_call_count("batch_submit") == 2u);
    const unsigned char* result = (const unsigned char*)btrc_gpu_buffer_contents(readback);
    CHECK(result != NULL && result[0] == 1u && result[63] == 64u && result[64] == 0u && result[128] == 0xABu && result[135] == 0xABu && result[136] == 0u);
    btrc_gpu_buffer_destroy(readback);

    btrc_gpu_upload_statistics(device, &statistics);
    CHECK(statistics.pages == 1u && statistics.pageBytes == 4u * 1024u * 1024u);
    CHECK(statistics.flushes == 1u && statistics.copies == 2u && statistics.bytes == 72u);
    /* A flush with nothing recorded submits nothing. */
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    CHECK(btrc_gpu_fake_call_count("batch_submit") == 2u);

    REJECTED(btrc_gpu_upload_reserve(device, 0u, 16u, &first, &error_) != NULL, "a size");
    REJECTED(btrc_gpu_upload_reserve(device, 16u, 48u, &first, &error_) != NULL, "power of two");
    REJECTED(btrc_gpu_upload_reserve(device, 16u, 131072u, &first, &error_) != NULL, "power of two");
    REJECTED(btrc_gpu_upload_reserve(NULL, 16u, 16u, &first, &error_) != NULL, "needs a device");
    BtrcGpuUploadSpan forged = {bytes, target, 0u, 8u};
    REJECTED(btrc_gpu_upload_commit_buffer(device, &forged, target, 0u, &error_), "not one this device");
    btrc_gpu_buffer_destroy(target);
    printf("PASS buffer uploads\n");
}

static void test_texture_uploads(BtrcGpuDevice* device) {
    uint32_t usage = BTRC_GPU_TEXTURE_SAMPLED | BTRC_GPU_TEXTURE_COPY_SOURCE | BTRC_GPU_TEXTURE_COPY_DESTINATION;
    BtrcGpuTexture* texture = front_new_texture(device, BTRC_GPU_TEXTURE_2D, BTRC_GPU_FORMAT_RGBA8_UNORM, 5u, 3u, 1u, usage);
    BtrcGpuTextureRegion region;
    BtrcGpuUploadSpan span;
    BtrcGpuTexelLayout layout;
    BtrcGpuError error;
    unsigned char rows[3][20];
    memset(&region, 0, sizeof region);
    memset(&error, 0, sizeof error);
    region.texture = texture;
    region.width = 5u;
    region.height = 3u;
    region.depth = 1u;
    for (uint32_t row = 0u; row < 3u; row++) {
        for (uint32_t column = 0u; column < 20u; column++) { rows[row][column] = (unsigned char)(row * 20u + column); }
    }
    ACCEPTED(btrc_gpu_upload_texture(device, &region, rows, 20u, 60u, &error_));

    /* Rows sit 256 bytes apart in the ring, as Direct3D 12 copies them. */
    unsigned char* bytes = (unsigned char*)btrc_gpu_upload_reserve_texture(device, &region, &span, &layout, &error);
    CHECK(bytes != NULL && layout.bytesPerRow == 256u && layout.rowsPerImage >= 3u && span.offset % 512u == 0u);

    BtrcGpuBuffer* readback = front_new_buffer(device, 60u, 0u, BTRC_GPU_STORAGE_READBACK);
    BtrcGpuBatch* batch = front_new_batch(device);
    BtrcGpuTexelLayout packed = {0u, 20u, 3u};
    ACCEPTED(btrc_gpu_batch_copy_texture_to_buffer(batch, &region, readback, &packed, &error_));
    CHECK(front_run_batch(batch));
    const unsigned char* result = (const unsigned char*)btrc_gpu_buffer_contents(readback);
    CHECK(result != NULL && memcmp(result, rows, 60u) == 0);
    btrc_gpu_buffer_destroy(readback);

    REJECTED(btrc_gpu_upload_texture(device, &region, rows, 16u, 60u, &error_), "do not hold");
    region.width = 0u;
    REJECTED(btrc_gpu_upload_reserve_texture(device, &region, &span, &layout, &error_) != NULL, "non-empty region");
    btrc_gpu_texture_destroy(texture);
    printf("PASS texture uploads\n");
}

/* Pages stay with their copies until the fence of the flush that sent them
 * signals, then serve new reservations. */
static void test_page_reuse(BtrcGpuDevice* device) {
    uint32_t usage = BTRC_GPU_BUFFER_STORAGE | BTRC_GPU_BUFFER_COPY_DESTINATION;
    uint64_t half = 3u * 1024u * 1024u;
    BtrcGpuBuffer* target = front_new_buffer(device, half, usage, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuUploadSpan span;
    BtrcGpuUploadStatistics before;
    BtrcGpuUploadStatistics after;
    BtrcGpuError error;
    memset(&error, 0, sizeof error);
    btrc_gpu_upload_statistics(device, &before);
    btrc_gpu_fake_set_fence_mode(1u);
    /* Three flushes of 3 MiB each, pending: each needs a page of its own. */
    for (int round = 0; round < 3; round++) {
        CHECK(btrc_gpu_upload_reserve(device, half, 16u, &span, &error) != NULL);
        ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
        ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    }
    btrc_gpu_upload_statistics(device, &after);
    CHECK(after.pages - before.pages == 2u);
    btrc_gpu_fake_release_fences();
    btrc_gpu_fake_set_fence_mode(0u);
    /* With the GPU done, a long run of uploads allocates no page. */
    for (int round = 0; round < 64; round++) {
        CHECK(btrc_gpu_upload_reserve(device, half, 16u, &span, &error) != NULL);
        ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
        ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    }
    btrc_gpu_upload_statistics(device, &before);
    CHECK(before.pages == after.pages && before.flushes - after.flushes == 64u);
    btrc_gpu_buffer_destroy(target);
    printf("PASS page reuse\n");
}

/* One 4 MiB page can serve a fresh 2 MiB upload while the GPU finishes
 * its previous tail. A following upload must not run into that tail. */
static void test_page_wrap(void) {
    BtrcGpuDevice* device = front_open_device();
    const uint64_t half = 2u * 1024u * 1024u;
    BtrcGpuBuffer* target = front_new_buffer(device, half, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuUploadSpan span;
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &span, &error_) != NULL);
    BtrcGpuBuffer* page = span.buffer;
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));

    btrc_gpu_fake_set_fence_mode(1u);
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &span, &error_) != NULL);
    CHECK(span.buffer == page && span.offset == half);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    ACCEPTED(btrc_gpu_upload_reserve(device, half - 16u, 16u, &span, &error_) != NULL);
    CHECK(span.buffer == page && span.offset == 0u);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_reserve(device, 32u, 16u, &span, &error_) != NULL);
    CHECK(span.buffer != page);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    btrc_gpu_fake_release_fences();
    btrc_gpu_fake_set_fence_mode(0u);
    btrc_gpu_buffer_destroy(target);
    btrc_gpu_device_close(device);
    printf("PASS page wrap\n");
}

/* Open spans keep their half out of wraparound and their page out of reclaim
 * until committed or cancelled, so a worker may write across flushes. */
static void test_open_spans_and_cancel(void) {
    BtrcGpuDevice* device = front_open_device();
    const uint64_t half = 2u * 1024u * 1024u;
    BtrcGpuBuffer* target = front_new_buffer(device, half, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuUploadSpan openFirst, tail, probe, big;
    BtrcGpuUploadSpan firstDone, openSecond, wrapFirst, cross;

    /* Hold an open span in the first half while the second half flushes. */
    ACCEPTED(btrc_gpu_upload_reserve(device, 64u, 16u, &openFirst, &error_) != NULL);
    BtrcGpuBuffer* page0 = openFirst.buffer;
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &tail, &error_) != NULL);
    CHECK(tail.buffer == page0);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &tail, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    /* The flush completed, but openFirst is still open: cannot wrap into page0. */
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &probe, &error_) != NULL);
    CHECK(probe.buffer != page0);
    btrc_gpu_upload_cancel(device, &probe);
    /* Cancelling openFirst frees page0 for reclaim. */
    btrc_gpu_upload_cancel(device, &openFirst);
    ACCEPTED(btrc_gpu_upload_reserve(device, 3u * 1024u * 1024u, 16u, &big, &error_) != NULL);
    CHECK(big.buffer == page0);
    btrc_gpu_upload_cancel(device, &big);
    btrc_gpu_buffer_destroy(target);
    btrc_gpu_device_close(device);

    /* Hold an open span in the second half: wrap into first half is allowed,
     * crossing into second half must park the page. */
    device = front_open_device();
    target = front_new_buffer(device, half, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE);
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &firstDone, &error_) != NULL);
    BtrcGpuBuffer* page = firstDone.buffer;
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &firstDone, target, 0u, &error_));
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    ACCEPTED(btrc_gpu_upload_reserve(device, half, 16u, &openSecond, &error_) != NULL);
    CHECK(openSecond.buffer == page && openSecond.offset == half);
    ACCEPTED(btrc_gpu_upload_reserve(device, half - 16u, 16u, &wrapFirst, &error_) != NULL);
    CHECK(wrapFirst.buffer == page && wrapFirst.offset == 0u);
    btrc_gpu_upload_cancel(device, &wrapFirst);
    ACCEPTED(btrc_gpu_upload_reserve(device, 32u, 16u, &cross, &error_) != NULL);
    CHECK(cross.buffer != page);
    btrc_gpu_upload_cancel(device, &cross);
    btrc_gpu_upload_cancel(device, &openSecond);
    btrc_gpu_buffer_destroy(target);
    btrc_gpu_device_close(device);
    printf("PASS open spans and cancel\n");
}

/* Committed copies are queued until flush; destroying a target drops its
 * queued copies, and closing the device drops remaining ones without opening
 * a backend batch. */
static void test_close_with_pending_copies(void) {
    BtrcGpuDevice* device = front_open_device();
    BtrcGpuBuffer* dropped = front_new_buffer(device, 64u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuBuffer* live = front_new_buffer(device, 64u, BTRC_GPU_BUFFER_COPY_DESTINATION, BTRC_GPU_STORAGE_DEVICE);
    BtrcGpuUploadSpan span;
    BtrcGpuError error;
    memset(&error, 0, sizeof error);
    CHECK(btrc_gpu_upload_reserve(device, 64u, 16u, &span, &error) != NULL);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, dropped, 0u, &error_));
    btrc_gpu_buffer_destroy(dropped);
    /* Flushing after the destination was destroyed submits nothing. */
    ACCEPTED(btrc_gpu_upload_flush(device, &error_));
    CHECK(btrc_gpu_fake_call_count("batch_begin") == 0u && btrc_gpu_fake_call_count("batch_submit") == 0u);

    CHECK(btrc_gpu_upload_reserve(device, 64u, 16u, &span, &error) != NULL);
    ACCEPTED(btrc_gpu_upload_commit_buffer(device, &span, live, 0u, &error_));
    btrc_gpu_buffer_destroy(live);
    btrc_gpu_device_close(device);
    CHECK(btrc_gpu_fake_call_count("batch_begin") == 0u);
    CHECK(btrc_gpu_fake_call_count("batch_submit") == 0u);
    CHECK(btrc_gpu_fake_call_count("batch_discard") == 0u);
    printf("PASS close with pending copies\n");
}

int main(void) {
    btrc_gpu_fake_install();
    BtrcGpuDevice* device = front_open_device();
    test_buffer_uploads(device);
    test_texture_uploads(device);
    test_page_reuse(device);
    btrc_gpu_device_close(device);
    test_page_wrap();
    test_open_spans_and_cancel();
    btrc_gpu_fake_reset();
    test_close_with_pending_copies();
    return front_finish("front_uploads");
}
