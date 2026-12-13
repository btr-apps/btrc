/* The Wayland shared frame asks /proc whether a linear buffer lives in system
 * memory once per buffer, not once per frame.
 *
 * The source is included so its static helpers can be driven; the Wayland
 * wire, the event loop and the DMA-BUF receiver are stubbed below, and
 * fopen is wrapped (-Wl,--wrap=fopen) to count the /proc reads. */
#define _GNU_SOURCE
#include "../../../../src/stdlib/UI/Native/Linux/Wayland/SharedFrame.c"

#include <assert.h>
#include <sys/mman.h>

static int opened;
FILE *__real_fopen(const char *path, const char *mode);
FILE *__wrap_fopen(const char *path, const char *mode) {
    if (!strncmp(path, "/proc/self/fdinfo/", 18)) { ++opened; }
    return __real_fopen(path, mode);
}

uint32_t btrcWaylandObject(BtrcWaylandWire *wire, const char *interface, void *owner, BtrcWaylandDispatch dispatch, uint32_t fdEventMask) {
    (void)wire; (void)interface; (void)owner; (void)dispatch; (void)fdEventMask;
    return 0;
}
bool btrcWaylandSend(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, const char *signature, ...) {
    (void)wire; (void)object; (void)opcode; (void)signature;
    return false;
}
void btrcWaylandRetire(BtrcWaylandWire *wire, uint32_t object) { (void)wire; (void)object; }
int btrcWaylandPoll(BtrcWaylandWire *wire, int timeoutMs) { (void)wire; (void)timeoutMs; return -1; }
long long btrcWaylandMilliseconds(void) { return 0; }
uint32_t btrcWaylandUint(BtrcWaylandEvent *event) { (void)event; return 0; }
bool btrcWaylandWake(BtrcWaylandWire *wire) { (void)wire; return true; }
const void *btrcWaylandArray(BtrcWaylandEvent *event, uint32_t *size) { (void)event; *size = 0; return NULL; }
int btrcWaylandFd(BtrcWaylandEvent *event) { (void)event; return -1; }
const char *btrcWaylandString(BtrcWaylandEvent *event) { (void)event; return ""; }
BtrcWaylandDisplay *btrcWaylandPlatformDisplay(void) { return NULL; }
BtrcShimWindow *btrcWaylandPlatformWindows(void) { return NULL; }
bool btrcWaylandWindowMapped(const BtrcWaylandWindow *window) { (void)window; return false; }
bool btrcWaylandQueueEvent(BtrcWaylandDisplay *display, BtrcShimEvent event) { (void)display; (void)event; return false; }
void btrcWaylandPictureStorage(BtrcShimControl *picture, unsigned char *pixels, size_t stride, int width, int height,
                               enum BtrcWaylandPixelLayout layout, void *owner, void (*release)(void *), const BtrcWaylandDamage *damage) {
    (void)damage;
    (void)picture; (void)pixels; (void)stride; (void)width; (void)height; (void)layout; (void)owner; (void)release;
}
void btrcWaylandPictureCaptureSource(BtrcShimControl *picture, BtrcWaylandPictureCapture capture, void *owner) {
    (void)picture; (void)capture; (void)owner;
}
BtrcShimControl *btrcShimPictureCreate(unsigned int id) { (void)id; return NULL; }
void btrcShimPictureSet(BtrcShimControl *picture, const unsigned char *pixels, int width, int height) {
    (void)picture; (void)pixels; (void)width; (void)height;
}
void btrcShimControlDestroy(BtrcShimControl *control) { (void)control; }
void btrcShimExternalRegisterPoller(int (*poll)(void *context), void *context) { (void)poll; (void)context; }
BtrcDmaBufReceiver *btrcDmaBufListen(int producerPid) { (void)producerPid; return NULL; }
const char *btrcDmaBufAddress(BtrcDmaBufReceiver *receiver) { (void)receiver; return NULL; }
void btrcDmaBufDisconnect(BtrcDmaBufReceiver *receiver) { (void)receiver; }
int btrcDmaBufTake(BtrcDmaBufReceiver *receiver, BtrcDmaBufFrame *frame) { (void)receiver; (void)frame; return 0; }
int btrcDmaBufDescriptor(BtrcDmaBufReceiver *receiver) { (void)receiver; return -1; }
void btrcDmaBufRelease(BtrcDmaBufFrame *frame) { (void)frame; }
BtrcDmaBufLease *btrcDmaBufHold(const BtrcDmaBufFrame *frame) { (void)frame; return NULL; }
void btrcDmaBufLetGo(BtrcDmaBufLease *lease) { (void)lease; }

static int buffer(void) {
    int fd = memfd_create("btrc-shared-frame-storage", MFD_CLOEXEC);
    assert(fd >= 0);
    return fd;
}

int main(void) {
    /* A memfd is not a DMA-BUF from udmabuf or a system heap: not sampled. */
    int first = buffer();
    assert(!hasCpuStorage(first) && opened == 1);
    for (int frame = 0; frame < 100; frame++) { assert(!hasCpuStorage(first)); }
    assert(opened == 1);
    /* Another descriptor for the same buffer is the same buffer. */
    int again = dup(first);
    assert(!hasCpuStorage(again) && opened == 1);
    /* A producer's ring of buffers reads /proc once for each. */
    int ring[STORAGE_LIMIT];
    for (int i = 0; i < STORAGE_LIMIT; i++) { ring[i] = buffer(); }
    for (int frame = 0; frame < 4 * STORAGE_LIMIT; frame++) { assert(!hasCpuStorage(ring[frame % STORAGE_LIMIT])); }
    assert(opened == 1 + STORAGE_LIMIT && storageCount == STORAGE_LIMIT);
    /* The cache keeps at most STORAGE_LIMIT buffers and drops the oldest. */
    int extra = buffer();
    assert(!hasCpuStorage(extra) && opened == 2 + STORAGE_LIMIT && storageCount == STORAGE_LIMIT);
    forgetStorage();
    assert(storageCount == 0);
    close(first); close(again); close(extra);
    for (int i = 0; i < STORAGE_LIMIT; i++) { close(ring[i]); }
    printf("read /proc %d times for %d buffers\n", opened, STORAGE_LIMIT + 2);
    return 0;
}
