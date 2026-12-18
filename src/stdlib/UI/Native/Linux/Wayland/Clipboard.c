/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Clipboard.h"
#include "../../ClipboardRead.h"
#include <poll.h>
#include <time.h>
#include "WirePrivate.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

struct BtrcClipboardText {
    _Atomic size_t refs;
    size_t size;
    char bytes[];
};

static void clipDropText(BtrcClipboardText *text) {
    if (text && atomic_fetch_sub(&text->refs, 1) == 1) { free(text); }
}

static long long clipReceive(int fd, char *bytes, size_t size);
static bool clipWait(int fd, int timeout);
static long long clipWrite(int fd, const char *bytes, size_t size, bool pipe);
static void destroy(BtrcWaylandWire *wire, uint32_t id, unsigned opcode);
static BtrcClipboardTransfer **clipTransfers(BtrcWaylandDisplay *display) { return &display->transfers; }

static bool clipNonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && fcntl(fd, F_SETFL, flags | O_NONBLOCK) >= 0;
}

static int clipWatchTransfer(BtrcWaylandDisplay *display, BtrcClipboardTransfer *transfer);
static bool clipStartWorker(BtrcClipboardTransfer *transfer);
static int clipReady(BtrcWaylandDisplay *display, BtrcClipboardTransfer **ready, int capacity);
static BtrcWaylandClipboard *currentClipboard(void);
static BtrcClipboardText *clipAllocateText(size_t size);
static void clipRetain(BtrcClipboardText *text);
static bool clipOffer(BtrcWaylandWire *wire, uint32_t device, uint32_t id, BtrcClipboardOffer *offer);
static uint32_t clipSource(BtrcWaylandWire *wire, BtrcClipboardSource *source);
static uint32_t clipDevice(BtrcWaylandDisplay *display, BtrcWaylandClipboard *clip);
static bool clipBind(BtrcWaylandDisplay *display, uint32_t device, uint32_t seat);
static bool clipAdvertise(BtrcWaylandWire *wire, uint32_t source, const char *mime);
static bool clipPublish(BtrcWaylandClipboard *clip, uint32_t source);
static bool clipSocketPair(int *fds) { return socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) == 0; }
static bool clipWatchReader(BtrcWaylandDisplay *display, int fd);
static bool clipSendReader(BtrcWaylandWire *wire, uint32_t id, const char *mime, int fd);

#include "ClipboardPolicy.generated.h"

static void destroy(BtrcWaylandWire *wire, uint32_t id, unsigned opcode) {
    if (id) { btrcWaylandSend(wire, id, opcode, ""); btrcWaylandRetire(wire, id); }
}

static bool watch(BtrcWaylandDisplay *display, int fd, uint32_t events, void *owner) {
    BtrcWaylandWire *wire = display->wire;
    if (wire->auxiliary < 0) { wire->auxiliary = epoll_create1(EPOLL_CLOEXEC); }
    struct epoll_event event = {.events = events, .data.ptr = owner};
    return wire->auxiliary >= 0 && epoll_ctl(wire->auxiliary, EPOLL_CTL_ADD, fd, &event) == 0;
}

/* A receiver can close its pipe at any time. Keep the process's SIGPIPE
 * disposition and this thread's pre-existing pending signals intact. */
static ssize_t pipeWrite(int fd, const char *bytes, size_t size) {
    sigset_t signal, previous, pending;
    sigemptyset(&signal);
    sigaddset(&signal, SIGPIPE);
    if (pthread_sigmask(SIG_BLOCK, &signal, &previous)) { errno = EIO; return -1; }
    sigpending(&pending);
    ssize_t count = write(fd, bytes, size);
    int error = errno;
    if (count < 0 && error == EPIPE && !sigismember(&pending, SIGPIPE)) {
        struct timespec zero = {0};
        while (sigtimedwait(&signal, NULL, &zero) < 0 && errno == EINTR) { }
    }
    pthread_sigmask(SIG_SETMASK, &previous, NULL);
    errno = error;
    return count;
}

static long long clipIoResult(ssize_t count) {
    if (count >= 0) { return count; }
    if (errno == EINTR) { return CLIP_INTERRUPTED; }
    if (errno == EAGAIN || errno == EWOULDBLOCK) { return CLIP_AGAIN; }
    return CLIP_FAILED;
}

static long long clipWrite(int fd, const char *bytes, size_t size, bool pipe) {
    return clipIoResult(pipe ? pipeWrite(fd, bytes, size) : write(fd, bytes, size));
}

static long long clipReceive(int fd, char *bytes, size_t size) {
    return clipIoResult(recv(fd, bytes, size, MSG_DONTWAIT));
}

static bool clipWait(int fd, int timeout) {
    struct pollfd item = {fd, POLLIN, 0};
    int ready = poll(&item, 1, timeout);
    return ready > 0 || (ready < 0 && errno == EINTR);
}

/* Decode packed epoll events here, including the synchronous reader's null tag. */
static int clipReady(BtrcWaylandDisplay *display, BtrcClipboardTransfer **ready, int capacity) {
    int poller = display->wire->auxiliary;
    if (poller < 0 || capacity > CLIP_READY_BATCH) { return 0; }
    struct epoll_event events[CLIP_READY_BATCH];
    int count = epoll_wait(poller, events, capacity, 0);
    for (int i = 0; i < count; ++i) { ready[i] = events[i].data.ptr; }
    return count;
}

static int clipWatchTransfer(BtrcWaylandDisplay *display, BtrcClipboardTransfer *transfer) {
    if (watch(display, transfer->fd, EPOLLOUT, transfer)) { return CLIP_WATCHED; }
    struct stat info;
    if (errno == EPERM && !fstat(transfer->fd, &info) && S_ISREG(info.st_mode)) { return CLIP_FILE; }
    return CLIP_FAILED;
}

static bool clipStartWorker(BtrcClipboardTransfer *transfer) {
    pthread_t worker;
    if (pthread_create(&worker, NULL, writeFile, transfer)) { return false; }
    pthread_detach(worker);
    return true;
}

static BtrcWaylandClipboard *(*currentClipboardProvider)(void);

void btrcWaylandSetCurrentClipboardProvider(BtrcWaylandClipboard *(*provider)(void)) {
    currentClipboardProvider = provider;
}

static BtrcWaylandClipboard *currentClipboard(void) {
    return currentClipboardProvider ? currentClipboardProvider() : NULL;
}

void btrcWaylandClipboardChanged(BtrcWaylandClipboard *clip) {
    static long long next;
    next = clipNextRevision(next);
    clip->revision = next;
}

static BtrcClipboardText *clipAllocateText(size_t size) {
    if (size > SIZE_MAX - sizeof(BtrcClipboardText) - 1) { return NULL; }
    BtrcClipboardText *value = malloc(sizeof(*value) + size + 1);
    if (!value) { return NULL; }
    value->refs = 1;
    value->size = size;
    return value;
}

static void clipRetain(BtrcClipboardText *text) { atomic_fetch_add(&text->refs, 1); }

static bool clipOffer(BtrcWaylandWire *wire, uint32_t device, uint32_t id, BtrcClipboardOffer *offer) {
    return btrcWaylandOfferObject(wire, device, id, offer, offerEvent);
}

static uint32_t clipSource(BtrcWaylandWire *wire, BtrcClipboardSource *source) {
    uint32_t id = btrcWaylandObject(wire, "wl_data_source", source, sourceEvent, 1u << 1);
    if (id && !btrcWaylandSend(wire, source->clip->display->dataManager, 0, "u", id)) {
        destroy(wire, id, 1);
        return 0;
    }
    return id;
}

static uint32_t clipDevice(BtrcWaylandDisplay *display, BtrcWaylandClipboard *clip) {
    return btrcWaylandObject(display->wire, "wl_data_device", clip, deviceEvent, 0);
}

static bool clipBind(BtrcWaylandDisplay *display, uint32_t device, uint32_t seat) {
    return btrcWaylandSend(display->wire, display->dataManager, 1, "uu", device, seat);
}

static bool clipAdvertise(BtrcWaylandWire *wire, uint32_t source, const char *mime) {
    return btrcWaylandSend(wire, source, 0, "s", mime);
}

static bool clipPublish(BtrcWaylandClipboard *clip, uint32_t source) {
    return btrcWaylandSend(clip->display->wire, clip->device, 1, "uu", source, clip->serial);
}

static bool clipWatchReader(BtrcWaylandDisplay *display, int fd) {
    return watch(display, fd, EPOLLIN, NULL);
}

static bool clipSendReader(BtrcWaylandWire *wire, uint32_t id, const char *mime, int fd) {
    return btrcWaylandSend(wire, id, 1, "sh", mime, fd);
}
