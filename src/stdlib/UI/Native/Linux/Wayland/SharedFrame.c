/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Platform.h"
#include "Client.h"
#include "WirePrivate.h"
#include "../SharedFrame.h"
#include "../DmaBufReceiver.h"
#include "SharedFrameCapture.h"
#include "../../EmbeddedWebHost/BtrcEmbeddedWebHost.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct FrameImports FrameImports;
typedef struct Buffer Buffer;
typedef struct ReadMapping ReadMapping;
typedef struct FrameHost FrameHost;

static int duplicatePlane(int fd) { return fcntl(fd, F_DUPFD_CLOEXEC, 0); }

static bool planeIdentity(int fd, uint64_t *device, uint64_t *inode) {
    struct stat info;
    if (fd < 0 || fstat(fd, &info)) { return false; }
    *device = info.st_dev;
    *inode = info.st_ino;
    return true;
}

static bool readCpuStorage(int fd);
static bool hasCpuStorage(int fd);
static void *mapPlane(int fd, size_t length);
static void unmapPlane(int fd, void *memory, size_t length);
static void publishMapping(BtrcShimControl *picture, ReadMapping *mapping,
                           const BtrcDmaBufHeader *header, const BtrcWaylandDamage *damage);
static FrameImports *frameImports(void);
static unsigned char *mapFormats(int fd, uint32_t size);
static FrameHost *frameHost(void);
static void installCapture(BtrcLinuxFrameView *view);
static void installPump(void);
static void forgetStorage(void);
static uint32_t frameObject(BtrcWaylandWire *wire, int kind, void *owner);
static bool bindGlobal(BtrcWaylandWire *wire, uint32_t registry, uint32_t name, int kind, uint32_t version, uint32_t object);

static bool sendEmpty(BtrcWaylandWire *wire, uint32_t target, unsigned opcode) {
    return btrcWaylandSend(wire, target, opcode, "");
}

static bool sendId(BtrcWaylandWire *wire, uint32_t target, unsigned opcode, uint32_t id) {
    return btrcWaylandSend(wire, target, opcode, "u", id);
}

static bool sendPair(BtrcWaylandWire *wire, uint32_t target, unsigned opcode, int x, int y) {
    return btrcWaylandSend(wire, target, opcode, "ii", x, y);
}

static bool sendRect(BtrcWaylandWire *wire, uint32_t target, unsigned opcode, int x, int y, int width, int height) {
    return btrcWaylandSend(wire, target, opcode, "iiii", x, y, width, height);
}

static bool sendPlane(BtrcWaylandWire *wire, uint32_t params, const BtrcDmaBufFrame *frame, uint32_t i) {
    return btrcWaylandSend(wire, params, 1, "huuuuu", frame->fd[i], i, frame->header.plane[i].offset,
                           frame->header.plane[i].stride, (uint32_t)(frame->header.modifier >> 32),
                           (uint32_t)frame->header.modifier);
}

static bool sendBuffer(BtrcWaylandWire *wire, uint32_t params, uint32_t object, const BtrcDmaBufHeader *header) {
    return btrcWaylandSend(wire, params, 3, "uiiuu", object, (int32_t)header->width, (int32_t)header->height, header->fourcc, 0u);
}

static bool sendChild(BtrcWaylandWire *wire, uint32_t compositor, uint32_t child, uint32_t surface, uint32_t parent) {
    return btrcWaylandSend(wire, compositor, 1, "uuu", child, surface, parent);
}

static bool sendViewport(BtrcWaylandWire *wire, uint32_t viewporter, uint32_t viewport, uint32_t surface) {
    return btrcWaylandSend(wire, viewporter, 1, "uu", viewport, surface);
}

static bool sendAttachment(BtrcWaylandWire *wire, uint32_t surface, uint32_t object) {
    return btrcWaylandSend(wire, surface, 1, "uii", object, 0, 0);
}

static void arm(BtrcLinuxFrameView *view);
static void disarm(BtrcLinuxFrameView *view);
static void queueWake(BtrcLinuxFrameView *view);

_Static_assert((int)BTRC_DMABUF_MAX_DAMAGE <= (int)BTRC_WAYLAND_DAMAGE_RECTS, "DMA-BUF damage capacity");
#include "SharedFramePolicy.generated.h"

/* Each connection advertises DMA-BUF formats through its own registry.
 * Version 3 sends individual pairs. Version 4 sends feedback tranches
 * referencing a shared, native-endian table. */
static FrameImports imports;
static FrameImports *frameImports(void) { return &imports; }

static unsigned char *mapFormats(int fd, uint32_t size) {
    void *table = mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0);
    return table != MAP_FAILED ? table : NULL;
}

static const struct {
    const char *interface;
    BtrcWaylandDispatch dispatch;
    uint32_t descriptors;
} frameInterfaces[] = {
    [FRAME_DMABUF] = {"zwp_linux_dmabuf_v1", dmabufEvent, 0},
    [FRAME_FEEDBACK] = {"zwp_linux_dmabuf_feedback_v1", feedbackEvent, 1u << 1},
    [FRAME_REGISTRY] = {"wl_registry", importRegistryEvent, 0},
    [FRAME_CALLBACK] = {"wl_callback", answered, 0},
    [FRAME_PARAMS] = {"zwp_linux_buffer_params_v1", paramsEvent, 0},
    [FRAME_BUFFER] = {"wl_buffer", bufferEvent, 0},
    [FRAME_SUBCOMPOSITOR] = {"wl_subcompositor", NULL, 0},
    [FRAME_SURFACE] = {"wl_surface", childEvent, 0},
    [FRAME_SUBSURFACE] = {"wl_subsurface", NULL, 0},
    [FRAME_REGION] = {"wl_region", NULL, 0},
    [FRAME_VIEWPORT] = {"wp_viewport", NULL, 0}
};

static uint32_t frameObject(BtrcWaylandWire *wire, int kind, void *owner) {
    return btrcWaylandObject(wire, frameInterfaces[kind].interface, owner,
                             frameInterfaces[kind].dispatch, frameInterfaces[kind].descriptors);
}

static bool bindGlobal(BtrcWaylandWire *wire, uint32_t registry, uint32_t name, int kind, uint32_t version, uint32_t object) {
    return btrcWaylandSend(wire, registry, 0, "usuu", name, frameInterfaces[kind].interface, version, object);
}

static FrameHost *frameHost(void) {
    static FrameHost state;
    return &state;
}

/* ---- The software path ---- */

static bool synchronize(int fd, uint64_t action) {
    struct dma_buf_sync sync = {.flags = DMA_BUF_SYNC_READ | action};
    int result;
    do { result = ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync); } while (result < 0 && (errno == EINTR || errno == EAGAIN));
    return result == 0;
}

static void *mapPlane(int fd, size_t length) {
    void *memory = mmap(NULL, length, PROT_READ, MAP_SHARED, fd, 0);
    if (memory == MAP_FAILED) { return NULL; }
    if (memory && synchronize(fd, DMA_BUF_SYNC_START)) { return memory; }
    munmap(memory, length);
    return NULL;
}

static void unmapPlane(int fd, void *memory, size_t length) {
    synchronize(fd, DMA_BUF_SYNC_END);
    munmap(memory, length);
    close(fd);
}

static void releaseMapping(void *owner) { dropMapping(owner); }

/* Linear GPU resources can expose a CPU mapping of a different backing
 * store, even after a successful DMA_BUF_IOCTL_SYNC. Only sample buffers
 * allocated directly in system memory by these kernel exporters. */
static bool readCpuStorage(int fd) {
    char path[64], line[256];
    snprintf(path, sizeof(path), "/proc/self/fdinfo/%d", fd);
    FILE *info = fopen(path, "re");
    if (!info) { return false; }
    int supported = -1;
    while (supported < 0 && fgets(line, sizeof(line), info)) { supported = frameCpuExporter(line); }
    fclose(info);
    return supported == 1;
}

/* A producer cycles through a few buffers, so the answer for each is kept,
 * by inode, with a descriptor that keeps the kernel from giving the inode to
 * another buffer: a frame reads /proc only for a buffer it has not seen.
 * Like a view's imports, at most BUFFER_LIMIT are held, and they go when
 * the last view does. */
enum { STORAGE_LIMIT = BUFFER_LIMIT };
static BtrcFrameStorage storage[STORAGE_LIMIT];
static int storageCount;
static unsigned long long storageClock;

static void forgetStorage(void) {
    for (int i = 0; i < storageCount; i++) { close(storage[i].fd); }
    storageCount = 0;
}

static bool hasCpuStorage(int fd) {
    uint64_t device, inode;
    if (!planeIdentity(fd, &device, &inode)) { return false; }
    return cachedCpuStorage(storage, &storageCount, STORAGE_LIMIT, &storageClock, fd, device, inode);
}

static void publishMapping(BtrcShimControl *picture, ReadMapping *mapping,
                           const BtrcDmaBufHeader *header, const BtrcWaylandDamage *damage) {
    enum BtrcWaylandPixelLayout layout = frameXrgb(header->fourcc) ? BTRC_WL_DRM_XRGB : BTRC_WL_DRM_ARGB;
    btrcWaylandPictureStorage(picture, (unsigned char *)mapping->memory + header->plane[0].offset,
                              header->plane[0].stride, (int)header->width, (int)header->height,
                              layout, mapping, releaseMapping, damage);
}

/* Every announcing view's socket, armed for one report. The set itself is a
 * member of the wire's auxiliary set, which the event loop sleeps on. */
static int watch = -1;

static void queueWake(BtrcLinuxFrameView *view) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (!display) { return; }
    btrcWaylandQueueEvent(display, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED, .window = view->queue.window, .control = view->id});
}

/* Arm the view's socket for one report, in a set the event loop sleeps on. */
static void arm(BtrcLinuxFrameView *view) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (!display || !view->receiver) { return; }
    BtrcWaylandWire *wire = display->wire;
    if (watch < 0) { watch = epoll_create1(EPOLL_CLOEXEC); }
    if (wire->auxiliary < 0) { wire->auxiliary = epoll_create1(EPOLL_CLOEXEC); }
    if (watch < 0 || wire->auxiliary < 0) { return; }
    /* The wire's other watchers skip an entry that names no owner. */
    struct epoll_event nested = {.events = EPOLLIN, .data.ptr = NULL};
    if (epoll_ctl(wire->auxiliary, EPOLL_CTL_ADD, watch, &nested) && errno != EEXIST) { return; }
    int fd = btrcDmaBufDescriptor(view->receiver);
    struct epoll_event event = {.events = EPOLLIN | EPOLLONESHOT, .data.ptr = view};
    if (epoll_ctl(watch, EPOLL_CTL_MOD, fd, &event) && errno == ENOENT) { epoll_ctl(watch, EPOLL_CTL_ADD, fd, &event); }
}

static void disarm(BtrcLinuxFrameView *view) {
    if (view->receiver && watch >= 0) { epoll_ctl(watch, EPOLL_CTL_DEL, btrcDmaBufDescriptor(view->receiver), NULL); }
}

/* Runs on every turn of the event loop, before it sleeps and after it wakes. */
static int pump(void *context) {
    (void)context;
    if (watch >= 0) {
        struct epoll_event events[8];
        int ready = epoll_wait(watch, events, 8, 0);
        for (int i = 0; i < ready; i++) { frameReady(events[i].data.ptr); }
    }
    placeFrames(frameHost()->views);
    return -1;
}

/* The scene asks for the pixels of a direct frame while it draws a capture. */
static enum BtrcWaylandCaptureResult capturePicture(void *owner, BtrcWaylandCapturedPicture *picture) {
    BtrcLinuxFrameView *view = owner;
    if (!view->direct) { return BTRC_WL_CAPTURE_NOTHING; }
    if (!view->reader || !view->reader(&view->current, picture)) { return BTRC_WL_CAPTURE_FAILED; }
    picture->stacking = view->stacking;
    return BTRC_WL_CAPTURE_PIXELS;
}

void btrcLinuxFrameSetReader(BtrcLinuxFrameView *view, BtrcLinuxFrameReader reader) { view->reader = reader; }

static void installCapture(BtrcLinuxFrameView *view) {
    btrcWaylandPictureCaptureSource(view->picture, capturePicture, view);
}

static void installPump(void) { btrcShimExternalRegisterPoller(pump, NULL); }
