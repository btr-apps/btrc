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
struct BtrcClipboardTransfer {
    BtrcClipboardTransfer *next;
    BtrcClipboardText *text;
    size_t offset;
    int fd;
};

static void clipDropText(BtrcClipboardText *text) {
    if (text && atomic_fetch_sub(&text->refs, 1) == 1) { free(text); }
}

static long long clipReceive(int fd, char *bytes, size_t size);
static bool clipWait(int fd, int timeout);
static long long clipWrite(int fd, const char *bytes, size_t size, bool pipe);
static void destroy(BtrcWaylandWire *wire, uint32_t id, unsigned opcode);
static void sendText(BtrcClipboardSource *source, int fd);
static BtrcWaylandClipboard *currentClipboard(void);
static BtrcClipboardText *clipText(const char *text);
static void clipRetain(BtrcClipboardText *text);
static bool clipOffer(BtrcWaylandWire *wire, uint32_t device, uint32_t id, BtrcClipboardOffer *offer);
static uint32_t clipSource(BtrcWaylandWire *wire, BtrcClipboardSource *source);
static uint32_t clipDevice(BtrcWaylandDisplay *display, BtrcWaylandClipboard *clip);
static bool clipBind(BtrcWaylandDisplay *display, uint32_t device, uint32_t seat);
static bool clipAdvertise(BtrcWaylandWire *wire, uint32_t source, const char *mime);
static bool clipPublish(BtrcWaylandClipboard *clip, uint32_t source);
static int clipSocket(BtrcWaylandDisplay *display, uint32_t id, const char *mime, bool synchronous);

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

static void freeTransfer(BtrcWaylandDisplay *d, BtrcClipboardTransfer *t) {
    BtrcClipboardTransfer **where = &d->transfers;
    while (*where && *where != t) { where = &(*where)->next; }
    if (*where) { *where = t->next; }
    close(t->fd);
    clipDropText(t->text);
    free(t);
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

void btrcWaylandClipboardTransfers(BtrcWaylandDisplay *d) {
    if (!d->transfers || d->wire->auxiliary < 0) { return; }
    struct epoll_event events[16];
    int ready = epoll_wait(d->wire->auxiliary, events, 16, 0);
    for (int i = 0; i < ready; ++i) {
        BtrcClipboardTransfer *t = events[i].data.ptr;
        if (!t) { continue; } /* the synchronous reader has its own descriptor */
        if (!clipTransfer(t->fd, t->text->bytes, t->text->size, &t->offset, true)) {
            freeTransfer(d, t);
        }
    }
}

void btrcWaylandClipboardStop(BtrcWaylandDisplay *d) { while (d->transfers) { freeTransfer(d, d->transfers); } }

/* epoll cannot watch regular files. A recipient may supply one directly,
 * including a remote-mounted file. Do its writes away from the GUI thread.
 * The worker owns only its descriptor and an immutable text reference. */
static void *writeFile(void *context) {
    BtrcClipboardTransfer *transfer = context;
    clipTransfer(transfer->fd, transfer->text->bytes, transfer->text->size, &transfer->offset, false);
    close(transfer->fd);
    clipDropText(transfer->text);
    free(transfer);
    return NULL;
}

static void sendText(BtrcClipboardSource *source, int fd) {
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) { close(fd); return; }
    BtrcClipboardTransfer *transfer = calloc(1, sizeof(*transfer));
    if (!transfer) { close(fd); return; }
    transfer->fd = fd;
    transfer->text = source->text;
    clipRetain(transfer->text);
    BtrcWaylandDisplay *display = source->clip->display;
    if (watch(display, fd, EPOLLOUT, transfer)) {
        transfer->next = display->transfers;
        display->transfers = transfer;
        return;
    }
    struct stat info;
    if (errno == EPERM && !fstat(fd, &info) && S_ISREG(info.st_mode)) {
        pthread_t worker;
        if (!pthread_create(&worker, NULL, writeFile, transfer)) { pthread_detach(worker); return; }
    }
    close(fd);
    clipDropText(transfer->text);
    free(transfer);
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

static BtrcClipboardText *clipText(const char *text) {
    size_t size = strlen(text);
    if (size > SIZE_MAX - sizeof(BtrcClipboardText) - 1) { return NULL; }
    BtrcClipboardText *value = malloc(sizeof(*value) + size + 1);
    if (!value) { return NULL; }
    value->refs = 1;
    value->size = size;
    memcpy(value->bytes, text, size + 1);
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

static int clipSocket(BtrcWaylandDisplay *display, uint32_t id, const char *mime, bool synchronous) {
    int fds[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds)) { return -1; }
    bool sent = (!synchronous || watch(display, fds[0], EPOLLIN, NULL)) &&
        btrcWaylandSend(display->wire, id, 1, "sh", mime, fds[1]);
    close(fds[1]);
    if (!sent) { close(fds[0]); return -1; }
    return fds[0];
}
