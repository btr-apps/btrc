/* RealtimeKitPolicy.btrc owns the bus protocol, deadlines and scheduling
 * decisions. This translation unit supplies Linux socket and rlimit calls. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "RealtimeKit.h"
#include "../Native/WorkerPoolPlatform.h"

#include <errno.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static inline int ksPathCapacity(void) {
    return (int)sizeof(((struct sockaddr_un *)0)->sun_path);
}

static inline int ksConnect(const char *path, int length) {
    struct sockaddr_un target = {.sun_family = AF_UNIX};
    if (length <= 0 || (size_t)length >= sizeof target.sun_path) { return -1; }
    memcpy(target.sun_path, path, (size_t)length);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) { return -1; }
    if (connect(fd, (const struct sockaddr *)&target, sizeof target) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

/* One poll and at most one transfer. An interruption yields no bytes so
 * the caller computes a fresh timeout from the original call time. */
static inline int ksTransfer(int fd, unsigned char *data, int count, bool writing, int milliseconds) {
    struct pollfd wait = {fd, writing ? POLLOUT : POLLIN, 0};
    int ready = poll(&wait, 1, milliseconds);
    if (ready <= 0) { return ready < 0 && errno == EINTR ? 0 : -1; }
    ssize_t moved = writing ? send(fd, data, (size_t)count, MSG_NOSIGNAL)
                            : recv(fd, data, (size_t)count, 0);
    if (moved < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) { return 0; }
    return moved > 0 ? (int)moved : -1;
}

static inline int ksLimits(uint64_t *soft, uint64_t *hard) {
    struct rlimit limit;
    if (getrlimit(RLIMIT_RTTIME, &limit) != 0) { return 0; }
    *soft = limit.rlim_cur == RLIM_INFINITY ? UINT64_MAX : (uint64_t)limit.rlim_cur;
    *hard = limit.rlim_max == RLIM_INFINITY ? UINT64_MAX : (uint64_t)limit.rlim_max;
    return 1;
}

static inline int ksSetLimits(uint64_t soft, uint64_t hard) {
    struct rlimit limit = {.rlim_cur = (rlim_t)soft, .rlim_max = (rlim_t)hard};
    if ((uint64_t)limit.rlim_cur != soft || (uint64_t)limit.rlim_max != hard || limit.rlim_max == RLIM_INFINITY) {
        return 0;
    }
    return setrlimit(RLIMIT_RTTIME, &limit) == 0;
}

#include "RealtimeKitPolicy.generated.h"
