/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "SharedFrameCapture.h"
#include "SharedFrameGles.h"
#include "../../../../../runtime/gpu/btrc_gpu_driver.h"
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* A capture of a frame the compositor shows directly. The frame never
 * passes through this process's memory, and the compositor gives no pixels
 * back, so the capture reads the frame's planes itself and hands the rows to
 * the scene, by one of two routes:
 *
 *   * Vulkan (Library.GPU's DMA-BUF import) for 8-bit RGB in a layout the
 *     driver lists for Vulkan: the image is copied into a buffer it reads;
 *   * EGL and OpenGL ES (SharedFrameGles.c) for everything else: layouts
 *     Vulkan will not import, such as NVIDIA's compressed default, 10-bit
 *     RGB, and YUV, which it converts with the frame's encoding and range,
 *     from the planes' samples where their layout allows ("egl-planes" in
 *     the telemetry) and through the driver otherwise.
 *
 * The route is picked per format and modifier: Vulkan first where it may
 * apply, and the route that read a pair is remembered for the next frame.
 * The remembered routes and the receivers' counts are the view's telemetry
 * (btrcLinuxFrameTelemetry).
 *
 * The Vulkan device is the first that imports the frame, so a software
 * device listed before the GPU that rendered it is passed over. It stays
 * open for the next capture. Application thread. */

static BtrcGpuDevice *openVulkan(int index) {
    BtrcGpuDeviceDescriptor wanted = {.backend = BTRC_GPU_BACKEND_VULKAN, .deviceIndex = index};
    return btrc_gpu_device_open(&wanted, NULL);
}

static BtrcGpuTexture *importOn(BtrcGpuDevice *on, const BtrcGpuDmaBufDescriptor *image, bool *unsupported) {
    BtrcGpuError error = {0};
    BtrcGpuTexture *texture = btrc_gpu_texture_import_dmabuf(on, image, &error);
    *unsupported = !texture && error.status == BTRC_GPU_UNSUPPORTED;
    return texture;
}

static long long frameNow(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (long long)time.tv_sec * 1000 + time.tv_nsec / 1000000;
}

/* Only an interrupted wait is retried. */
static int pollPlane(int fd, int timeout) {
    struct pollfd wait = {.fd = fd, .events = POLLIN};
    int ready = poll(&wait, 1, timeout);
    return ready < 0 && errno == EINTR ? -1 : ready > 0;
}

static BtrcGpuBuffer *captureBuffer(BtrcGpuDevice *device, size_t size) {
    BtrcGpuBufferDescriptor wanted = {.size = size, .usage = BTRC_GPU_BUFFER_COPY_DESTINATION,
        .storage = BTRC_GPU_STORAGE_READBACK, .label = "shared frame capture"};
    return btrc_gpu_buffer_create(device, &wanted, NULL);
}

static bool captureCopy(BtrcGpuBatch *batch, BtrcGpuTexture *texture, BtrcGpuBuffer *buffer,
                        uint32_t width, uint32_t height, uint32_t rowBytes) {
    BtrcGpuTextureRegion region = {.texture = texture, .width = width, .height = height, .depth = 1};
    BtrcGpuTexelLayout layout = {.bytesPerRow = rowBytes, .rowsPerImage = height};
    return btrc_gpu_batch_copy_texture_to_buffer(batch, &region, buffer, &layout, NULL);
}

static bool captureSignaled(BtrcGpuFence *fence, uint64_t timeoutNs) {
    return btrc_gpu_fence_wait(fence, timeoutNs, NULL) == BTRC_GPU_FENCE_SIGNALED;
}

static void describeFrame(const BtrcDmaBufFrame *frame, BtrcGpuDmaBufDescriptor *image) {
    const BtrcDmaBufHeader *header = &frame->header;
    *image = (BtrcGpuDmaBufDescriptor){
        .width = header->width,
        .height = header->height,
        .fourcc = header->fourcc,
        .planeCount = header->planes,
        .modifier = header->modifier,
        .usage = BTRC_GPU_TEXTURE_COPY_SOURCE,
        .label = "shared frame",
    };
    for (uint32_t i = 0; i < header->planes; i++) {
        image->planes[i] = (BtrcGpuDmaBufPlane){.fd = frame->fd[i], .offset = header->plane[i].offset, .stride = header->plane[i].stride};
    }
}

static BtrcGpuBatch *captureBegin(BtrcGpuDevice *device) { return btrc_gpu_batch_begin(device, NULL); }
static BtrcGpuFence *captureSubmit(BtrcGpuBatch *batch) { return btrc_gpu_batch_submit(batch, NULL); }
static void captureDiscard(BtrcGpuBatch *batch) { btrc_gpu_batch_discard(batch); }
static void captureDestroyFence(BtrcGpuFence *fence) { btrc_gpu_fence_destroy(fence); }
static void captureDestroyBuffer(BtrcGpuBuffer *buffer) { btrc_gpu_buffer_destroy(buffer); }
static uint64_t captureBufferSize(BtrcGpuBuffer *buffer) { return btrc_gpu_buffer_size(buffer); }
static const unsigned char *captureContents(BtrcGpuBuffer *buffer) { return btrc_gpu_buffer_contents(buffer); }

#define closeVulkan btrc_gpu_device_close
#define destroyTexture btrc_gpu_texture_destroy
#define captureCounts snprintf
#define captureEntry snprintf
#include "SharedFrameCapturePolicy.generated.h"
#undef closeVulkan
#undef destroyTexture
#undef captureCounts
#undef captureEntry

_Static_assert((int)FRAME_SIGNALED == (int)BTRC_DMABUF_SIGNALED &&
               (int)FRAME_EVENTFD == (int)BTRC_DMABUF_EVENTFD &&
               (int)FRAME_BLOCKING == (int)BTRC_DMABUF_BLOCKING, "DMA-BUF wait codes");

static FrameCapture capture;

static bool readFrame(const BtrcDmaBufFrame *frame, BtrcWaylandCapturedPicture *picture) {
    unsigned char *rows = captureRows(&capture, frame);
    if (!rows) { return false; }
    const BtrcDmaBufHeader *header = &frame->header;
    *picture = (BtrcWaylandCapturedPicture){
        .pixels = rows,
        .stride = (size_t)header->width * 4,
        .width = (int)header->width,
        .height = (int)header->height,
        .layout = frameHasAlpha(header->fourcc) ? BTRC_WL_DRM_ARGB : BTRC_WL_DRM_XRGB,
    };
    return true;
}

void btrcLinuxFrameCaptureWithGpu(BtrcLinuxFrameView *view) { btrcLinuxFrameSetReader(view, readFrame); }

const char *btrcLinuxFrameTelemetry(void) {
    static char text[4096];
    frameTelemetry(&capture, text, sizeof text);
    return text;
}
