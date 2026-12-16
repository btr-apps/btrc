/* The Wayland shared frame's compositor buffers, driven without a compositor.
 *
 * Each frame in planes the view has not shown before is imported as a new
 * wl_buffer, and a view keeps BUFFER_LIMIT of them. This imports more
 * distinct frames than that into one view, as place() does: take the
 * buffer, attach it, and let the compositor release the one shown before.
 * Check slot identity as well as lifetime. A reused address must never
 * hide that the cache evicted a buffer before its attachment.
 *
 * The source is included so its static helpers can be driven; the Wayland
 * wire and event loop are stubbed below. The DMA-BUF receiver comes
 * from the provider's link plan. */
#include "../../../../src/stdlib/UI/Native/Linux/Wayland/SharedFrame.c"

#include <assert.h>
#include <stdarg.h>

enum { OBJECT_LIMIT = 4096, FRAMES = 24 };
enum { XRGB8888 = 0x34325258, ARGB8888 = 0x34325241 };

static struct {
    void *owner;
    BtrcWaylandDispatch dispatch;
} objects[OBJECT_LIMIT];
static uint32_t nextObject = 2;
static uint32_t pendingCallback;
static uint32_t pendingParams;
static uint32_t child;
static BtrcWaylandDisplay *connection;
static BtrcShimWindow *host;
static bool mapped, refuseCommit, refuseImport;
static unsigned commits, damageCount, damageOpcode;
static int rectangles[BTRC_DMABUF_MAX_DAMAGE][4];

uint32_t btrcWaylandObject(BtrcWaylandWire *wire, const char *interface, void *owner, BtrcWaylandDispatch dispatch, uint32_t fdEventMask) {
    (void)wire;
    (void)fdEventMask;
    if (nextObject >= OBJECT_LIMIT) { return 0; }
    uint32_t id = nextObject++;
    objects[id].owner = owner;
    objects[id].dispatch = dispatch;
    if (strcmp(interface, "wl_callback") == 0) { pendingCallback = id; }
    if (strcmp(interface, "zwp_linux_buffer_params_v1") == 0) { pendingParams = id; }
    if (strcmp(interface, "wl_surface") == 0) { child = id; }
    return id;
}

bool btrcWaylandSend(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, const char *signature, ...) {
    (void)wire;
    if (object == child && opcode == 6) {
        if (refuseCommit) { return false; }
        ++commits;
    }
    if (object == child && (opcode == 2 || opcode == 9)) {
        assert(damageCount < BTRC_DMABUF_MAX_DAMAGE && !strcmp(signature, "iiii"));
        va_list args;
        va_start(args, signature);
        for (size_t i = 0; i < 4; ++i) { rectangles[damageCount][i] = va_arg(args, int); }
        va_end(args);
        damageOpcode = opcode;
        ++damageCount;
    }
    return object != 0;
}

void btrcWaylandRetire(BtrcWaylandWire *wire, uint32_t object) {
    (void)wire;
    if (object < OBJECT_LIMIT) { objects[object].owner = NULL; objects[object].dispatch = NULL; }
}

/* The compositor acknowledges the import, optionally reporting a refusal
 * on the parameters before answering the sync request. */
int btrcWaylandPoll(BtrcWaylandWire *wire, int timeoutMs) {
    (void)timeoutMs;
    uint32_t id = pendingCallback;
    pendingCallback = 0;
    if (!id || !objects[id].dispatch) { return -1; }
    BtrcWaylandEvent event = {wire, NULL, 0, true};
    if (refuseImport) {
        assert(objects[pendingParams].dispatch(objects[pendingParams].owner, pendingParams, 1, &event));
    }
    objects[id].dispatch(objects[id].owner, id, 0, &event);
    return 1;
}

long long btrcWaylandMilliseconds(void) { return 0; }
uint32_t btrcWaylandUint(BtrcWaylandEvent *event) { (void)event; return 0; }
bool btrcWaylandWake(BtrcWaylandWire *wire) { (void)wire; return true; }

/* Not reached by the buffer cache. */
const void *btrcWaylandArray(BtrcWaylandEvent *event, uint32_t *size) { (void)event; *size = 0; return NULL; }
int btrcWaylandFd(BtrcWaylandEvent *event) { (void)event; return -1; }
const char *btrcWaylandString(BtrcWaylandEvent *event) { (void)event; return ""; }
BtrcWaylandDisplay *btrcWaylandPlatformDisplay(void) { return connection; }
BtrcShimWindow *btrcWaylandPlatformWindows(void) { return host; }
bool btrcWaylandWindowMapped(const BtrcWaylandWindow *window) { (void)window; return mapped; }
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
const char *btrcDmaBufAddress(BtrcDmaBufReceiver *receiver) { (void)receiver; return ""; }
void btrcDmaBufDisconnect(BtrcDmaBufReceiver *receiver) { (void)receiver; }
struct BtrcDmaBufReceiver { BtrcDmaBufFrame frame; };
int btrcDmaBufTake(BtrcDmaBufReceiver *receiver, BtrcDmaBufFrame *frame) { *frame = receiver->frame; return 1; }
int btrcDmaBufDescriptor(BtrcDmaBufReceiver *receiver) { (void)receiver; return -1; }
void btrcDmaBufRelease(BtrcDmaBufFrame *frame) { (void)frame; }
BtrcDmaBufLease *btrcDmaBufHold(const BtrcDmaBufFrame *frame) { (void)frame; return NULL; }
void btrcDmaBufLetGo(BtrcDmaBufLease *lease) { (void)lease; }

/* Drive the actual presentation path, including a clipped 2x viewport.
 * Buffer damage stays in source coordinates. */
static void checkDamage(void) {
    BtrcWaylandDisplay display = {.registry = 1, .compositor = 1, .compositorVersion = 4, .viewporter = 1, .subcompositorName = 1};
    BtrcWaylandWindow parent = {.display = &display, .id = 10, .surface = 11};
    BtrcWaylandPlacement placement = {.frame = {0, 0, 128, 128}, .clip = {16, 20, 96, 80}};
    BtrcShimWindow window = {.native = &parent, .visible = {.items = &placement, .count = 1}};
    connection = &display;
    host = &window;
    mapped = true;
    imports.searched = true;
    imports.display = &display;
    imports.name = imports.global = 1;
    frameOffer(&imports.offered, XRGB8888, 1);
    int fd = memfd_create("shared-frame-damage", MFD_CLOEXEC);
    assert(fd >= 0);
    BtrcDmaBufReceiver receiver = {.frame = {
        .header = {.width = 64, .height = 64, .fourcc = XRGB8888, .modifier = 1, .planes = 1,
                   .plane = {{256, 0}}, .damageCount = 2},
        .fd = {fd, -1, -1, -1}, .damage = {{12, 14, 3, 2}, {48, 32, 5, 9}}}};
    BtrcLinuxFrameView view = {.receiver = &receiver};
    const int full[] = {0, 0, 64, 64};
    assert(btrcLinuxFramePresent(&view) && btrcLinuxFrameDirect(&view));
    assert(commits == 1 && damageOpcode == 9 && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    for (unsigned i = 0; i < 120; i++) {
        damageCount = 0;
        assert(btrcLinuxFramePresent(&view));
        assert(commits == i + 2 && damageOpcode == 9 && damageCount == 2);
        assert(!memcmp(rectangles[0], (int[]){12, 14, 3, 2}, sizeof full));
        assert(!memcmp(rectangles[1], (int[]){48, 32, 5, 9}, sizeof full));
        place(&view);
        assert(commits == i + 2);
    }
    damageCount = 0;
    receiver.frame.header.fourcc = ARGB8888;
    assert(!btrcLinuxFramePresent(&view) && !damageCount);
    receiver.frame.header.fourcc = XRGB8888;
    assert(btrcLinuxFramePresent(&view) && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    damageCount = 0;
    mapped = false;
    assert(btrcLinuxFramePresent(&view) && !damageCount && !btrcLinuxFrameDirect(&view));
    mapped = true;
    assert(btrcLinuxFramePresent(&view) && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    damageCount = 0;
    placement.clip.width = 88;
    assert(btrcLinuxFramePresent(&view) && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    damageCount = 0;
    display.compositorVersion = 3;
    assert(btrcLinuxFramePresent(&view) && damageOpcode == 2 && damageCount == 1);
    assert(!memcmp(rectangles[0], (int[]){0, 0, 88, 80}, sizeof full));
    display.compositorVersion = 4;
    refuseCommit = true;
    assert(!btrcLinuxFramePresent(&view) && !btrcLinuxFrameDirect(&view));
    refuseCommit = false;
    damageCount = 0;
    assert(btrcLinuxFramePresent(&view) && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    /* Exhaust the cache without releasing any earlier frames. Keep the
     * attached buffer visible until one release lets the newest through. */
    Buffer *first = view.attached;
    uint32_t firstObject = first->object;
    int pressure[BUFFER_LIMIT + 1];
    for (int i = 0; i <= BUFFER_LIMIT; ++i) {
        pressure[i] = memfd_create("shared-frame-pressure", MFD_CLOEXEC);
        assert(pressure[i] >= 0);
        receiver.frame.fd[0] = pressure[i];
        damageCount = 0;
        unsigned previous = commits;
        Buffer *shown = view.attached;
        assert(btrcLinuxFramePresent(&view));
        if (i < BUFFER_LIMIT - 1) {
            assert(commits == previous + 1 && damageCount == 2);
        } else {
            assert(view.fresh && view.placement.placed && view.attached == shown && commits == previous && !damageCount);
        }
    }
    assert(bufferEvent(first, first->object, 0, NULL));
    place(&view);
    assert(btrcLinuxFrameDirect(&view) && damageCount == 1 && !memcmp(rectangles[0], full, sizeof full));
    /* The first slot was released and reused for the waiting frame. A
     * delayed callback for its old object cannot release the new lease. */
    assert(view.attached == first && first->object != firstObject && first->busy);
    assert(bufferEvent(first, firstObject, 0, NULL) && first->busy);
    struct stat latest;
    assert(!fstat(pressure[BUFFER_LIMIT], &latest) && view.attached->key.plane[0].inode == latest.st_ino);
    leaveDirect(&view);
    dropChild(&view, true);
    for (int i = 0; i <= BUFFER_LIMIT; ++i) { close(pressure[i]); }
    forgetImports();
    close(fd);
    connection = NULL;
    host = NULL;
}

int main(void) {
    checkDamage();
    BtrcWaylandDisplay display;
    memset(&display, 0, sizeof display);
    BtrcLinuxFrameView view;
    memset(&view, 0, sizeof view);
    view.display = &display;
    imports.global = 1;
    /* Every frame stays open, so each one's planes are a distinct file. */
    int planes[FRAMES];
    for (int index = 0; index < FRAMES; index++) {
        planes[index] = memfd_create("shared-frame", MFD_CLOEXEC);
        if (planes[index] < 0) { perror("memfd_create"); return 2; }
        BtrcDmaBufFrame frame;
        memset(&frame, 0, sizeof frame);
        frame.header.width = 64;
        frame.header.height = 64;
        frame.header.fourcc = XRGB8888;
        frame.header.planes = 1;
        frame.header.plane[0].stride = 256;
        frame.fd[0] = planes[index];
        bool waiting;
        Buffer *buffer = bufferFor(&view, &frame, &waiting);
        if (!buffer) { fprintf(stderr, "frame %d was not imported\n", index); return 1; }
        /* What place() does with it: attach the buffer, then the compositor
         * releases the one it showed before. */
        if (!buffer->object) { fprintf(stderr, "frame %d has no wl_buffer\n", index); return 1; }
        Buffer *previous = view.attached;
        struct stat identity;
        assert(!fstat(planes[index], &identity));
        assert(buffer != previous && buffer->key.plane[0].inode == identity.st_ino);
        buffer->busy = true;
        buffer->used = ++view.clock;
        view.attached = buffer;
        if (previous && previous != buffer) {
            BtrcWaylandEvent released = {display.wire, NULL, 0, true};
            bufferEvent(previous, previous->object, 0, &released);
        }
    }
    size_t kept = 0;
    bool newestKept = false;
    for (int i = 0; i < BUFFER_LIMIT; i++) {
        Buffer *buffer = &view.slots[i];
        if (!buffer->key.planes) { continue; }
        kept++;
        if (buffer == view.attached) { newestKept = true; }
    }
    if (kept != BUFFER_LIMIT || !newestKept) {
        fprintf(stderr, "the view keeps %zu buffers%s\n", kept, newestKept ? "" : " and lost the attached one");
        return 1;
    }
    for (int i = 0; i < BUFFER_LIMIT; i++) { freeBuffer(&view, &view.slots[i], true); }
    refuseImport = true;
    for (int index = 0; index < FRAMES; index++) {
        BtrcDmaBufFrame frame = {.header = {.width = 64, .height = 64, .fourcc = XRGB8888, .planes = 1, .plane = {{256, 0}}},
                                 .fd = {planes[index], -1, -1, -1}};
        bool waiting;
        assert(!bufferFor(&view, &frame, &waiting) && !waiting);
        uint32_t afterRefusal = nextObject;
        assert(!bufferFor(&view, &frame, &waiting) && !waiting && afterRefusal == nextObject);
        size_t refused = 0;
        for (int i = 0; i < BUFFER_LIMIT; i++) {
            Buffer *buffer = &view.slots[i];
            if (!buffer->key.planes) { continue; }
            assert(buffer->refused && !buffer->object && buffer->descriptor >= 0);
            ++refused;
        }
        assert(refused == (size_t)(index < BUFFER_LIMIT ? index + 1 : BUFFER_LIMIT));
    }
    for (int i = 0; i < BUFFER_LIMIT; i++) { freeBuffer(&view, &view.slots[i], true); }
    for (int index = 0; index < FRAMES; index++) { close(planes[index]); }
    printf("imported %d frames, kept %zu\n", FRAMES, kept);
    return 0;
}
