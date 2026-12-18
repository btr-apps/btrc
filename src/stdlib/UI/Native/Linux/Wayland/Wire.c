/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "WirePrivate.h"
#include "Window.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

long long btrcWaylandMilliseconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int connectSocket(void);
static void wireDisplayObject(BtrcWaylandWire *wire);

static int wireOpenWake(int socket) {
    int flags = fcntl(socket, F_GETFL);
    if (flags < 0 || fcntl(socket, F_SETFL, flags | O_NONBLOCK) < 0) { return -1; }
    return eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
}

static void wireAbortConnect(BtrcWaylandWire *wire) {
    int saved = errno;
    btrcWaylandDisconnect(wire);
    errno = saved;
}

static void wireReportError(BtrcWaylandWire *w, uint32_t code, uint32_t failed, const char *description) {
    snprintf(w->error, sizeof(w->error), "Wayland error %u on object %u: %.180s", code, failed, description);
}

static const char *wireNextText(void *args) { return va_arg(*(va_list *)args, const char *); }
static uint32_t wireNextWord(void *args, char kind) {
    return kind == 'u' ? va_arg(*(va_list *)args, uint32_t) : (uint32_t)va_arg(*(va_list *)args, int);
}
static int wireNextDescriptor(void *args) {
    return fcntl(va_arg(*(va_list *)args, int), F_DUPFD_CLOEXEC, 0);
}

static bool wireDispatch(const Object *target, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    return target->dispatch && target->dispatch(target->owner, id, opcode, event);
}

static long wireWrite(int socket, Request *r) {
    struct iovec data = {r->data + r->sent, r->size - r->sent};
    struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } control = {0};
    if (r->fd >= 0) {
        msg.msg_control = control.bytes;
        msg.msg_controllen = sizeof(control.bytes);
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof(int));
        memcpy(CMSG_DATA(c), &r->fd, sizeof(int));
    }
    ssize_t n;
    do { n = sendmsg(socket, &msg, MSG_NOSIGNAL); } while (n < 0 && errno == EINTR);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) { return 0; }
    return n > 0 ? n : -1;
}

static intptr_t wireReceive(BtrcWaylandWire *w, bool *overflow);
static int wireWait(BtrcWaylandWire *w, int timeout);
static void wireDrainWake(int fd);
static uint32_t wireCallback(BtrcWaylandWire *w, bool *done);
static bool wireSendSync(BtrcWaylandWire *w, uint32_t callback) {
    return btrcWaylandSend(w, 1, 0, "u", callback);
}

#include "WirePolicy.generated.h"

_Static_assert((int)WIRE_MESSAGE_LIMIT == (int)MAX_MESSAGE && (int)WIRE_QUEUE_LIMIT == (int)MAX_QUEUED_BYTES &&
               (int)WIRE_OFFER_LIMIT == (int)MAX_OFFERS && (int)WIRE_FD_LIMIT == (int)MAX_QUEUED_FDS, "Wayland wire limits");

static bool displayEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    (void)object;
    return wireDisplayEvent(owner, opcode, event);
}

static int connectSocket(void) {
    const char *provided = getenv("WAYLAND_SOCKET");
    if (provided) {
        char *end;
        errno = 0;
        long number = strtol(provided, &end, 10);
        if (!*provided || *end || errno || number < 0 || number > INT_MAX) { errno = EINVAL; return -1; }
        int fd = (int)number;
        if (fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) { return -1; }
        unsetenv("WAYLAND_SOCKET");
        return fd;
    }
    struct sockaddr_un address = {0};
    address.sun_family = AF_UNIX;
    btrc_Span_char path = {address.sun_path, sizeof address.sun_path};
    int result = wireAddress(path, getenv("WAYLAND_DISPLAY"), getenv("XDG_RUNTIME_DIR"));
    if (result != WIRE_PATH_OK) {
        errno = result == WIRE_PATH_MISSING ? ENOENT : ENAMETOOLONG;
        return -1;
    }
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) { return -1; }
    if (connect(fd, (struct sockaddr *)&address, sizeof(address)) < 0) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    return fd;
}

static void wireDisplayObject(BtrcWaylandWire *w) {
    w->accessibility = -1;
    w->objects[1] = (Object){.owner = w, .dispatch = displayEvent, .allocated = true};
}

const char *btrcWaylandError(const BtrcWaylandWire *w) { return w->error; }

uint32_t btrcWaylandObject(BtrcWaylandWire *w, const char *interface, void *owner, BtrcWaylandDispatch dispatch, uint32_t fdEvents) {
    uint32_t id = wireAllocate(w, interface);
    if (!id) { return 0; }
    w->objects[id] = (Object){.interface = interface, .owner = owner, .dispatch = dispatch, .fdEvents = fdEvents, .allocated = true};
    return id;
}

bool btrcWaylandOfferObject(BtrcWaylandWire *w, uint32_t device, uint32_t id, void *owner, BtrcWaylandDispatch dispatch) {
    Object *slot = wireOffer(w, id);
    if (!slot) { return false; }
    *slot = (Object){.allocated = true, .offerDevice = device, .interface = "wl_data_offer",
                     .owner = owner, .dispatch = dispatch};
    return true;
}

bool btrcWaylandSend(BtrcWaylandWire *w, uint32_t id, unsigned opcode, const char *signature, ...) {
    if (!wireCanSend(w, id, opcode)) { return false; }
    va_list args;
    va_start(args, signature);
    if (w->gpu) {
        bool ok = btrcWaylandGPUSend(w->gpu, id, opcode, signature, args);
        va_end(args);
        return ok;
    }
    Request *request = wireRequest(w, id, opcode, signature, &args);
    va_end(args);
    if (!request) { return false; }
    va_start(args, signature);
    bool ok = wireQueue(w, request, signature, &args);
    va_end(args);
    return ok;
}

static intptr_t wireReceive(BtrcWaylandWire *w, bool *overflow) {
    struct iovec data = {w->input + w->length, sizeof(w->input) - w->length};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int) * MAX_QUEUED_FDS)]; } control;
    struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1, .msg_control = control.bytes, .msg_controllen = sizeof(control.bytes)};
    ssize_t n;
    do { n = recvmsg(w->socket, &msg, MSG_CMSG_CLOEXEC); } while (n < 0 && errno == EINTR);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) { return 0; }
    if (n <= 0) { return -1; }
    *overflow = (msg.msg_flags & MSG_CTRUNC) != 0;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
        if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS) {
            if (!wireCollect(w, CMSG_DATA(c), c->cmsg_len - CMSG_LEN(0))) { *overflow = true; }
        }
    }
    return n;
}

bool btrcWaylandWake(BtrcWaylandWire *w) {
    uint64_t one = 1;
    ssize_t written;
    do { written = write(w->wake, &one, sizeof(one)); } while (written < 0 && errno == EINTR);
    return written == sizeof(one) || (written < 0 && errno == EAGAIN);
}

static int wireWait(BtrcWaylandWire *w, int timeout) {
    struct pollfd fds[] = {{w->socket, POLLIN | (w->first ? POLLOUT : 0), 0}, {w->wake, POLLIN, 0}, {w->auxiliary, POLLIN, 0}, {w->accessibility, POLLIN, 0}};
    int ready = poll(fds, 4, timeout);
    if (ready < 0 && errno == EINTR) { return 0; }
    if (ready <= 0) { return ready; }
    int events = WIRE_READY; /* Auxiliary or accessibility input also wakes the loop. */
    if (fds[0].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) { events |= WIRE_READ; }
    if (fds[0].revents & POLLOUT) { events |= WIRE_WRITE; }
    if (fds[1].revents & POLLIN) { events |= WIRE_WAKE; }
    return events;
}

static void wireDrainWake(int fd) {
    uint64_t count;
    ssize_t n;
    do { n = read(fd, &count, sizeof(count)); } while (n < 0 && errno == EINTR);
}

static bool roundtripDone(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    return wireRoundtripDone(owner, id, opcode, event);
}

static uint32_t wireCallback(BtrcWaylandWire *w, bool *done) {
    return btrcWaylandObject(w, "wl_callback", done, roundtripDone, 0);
}

void btrcWaylandWindowDidMap(BtrcWaylandWindow *window) { (void)window; }
