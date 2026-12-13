/* What the Linux device watcher waits on: inotify on /dev/snd, where udev
 * creates and removes a card's nodes, and the sound server's socket. */
#ifndef BTRC_AUDIO_LINUX_DEVICE_CHANGES_H
#define BTRC_AUDIO_LINUX_DEVICE_CHANGES_H
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <poll.h>
#include <sys/inotify.h>
#include <unistd.h>

/* An inotify descriptor watching /dev/snd for nodes created and removed, or
 * -errno when there is no /dev/snd or inotify refuses. */
static inline int btrcSoundNodesWatch(void) {
    int fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (fd < 0) return -errno;
    if (inotify_add_watch(fd, "/dev/snd", IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO) < 0) {
        int error = errno;
        close(fd);
        return -error;
    }
    return fd;
}

/* Reads every queued inotify record; 1 when there was one, 0 when none, -errno
 * when the descriptor failed. */
static inline int btrcSoundNodesDrain(int fd) {
    _Alignas(struct inotify_event) char records[4096];
    int seen = 0;
    for (;;) {
        ssize_t count = read(fd, records, sizeof records);
        if (count > 0) {
            seen = 1;
            continue;
        }
        if (count < 0 && errno == EINTR) continue;
        if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return seen;
        return count == 0 ? seen : -errno;
    }
}

/* Waits up to timeoutMillis for either descriptor (a negative one is ignored).
 * Sets bit 1 for the first, bit 2 for the second, and bit 4 when the second
 * hung up or failed. Returns -errno on failure. */
static inline int btrcDeviceChangesPoll(int first, int second, int timeoutMillis) {
    struct pollfd watched[2] = {{first, POLLIN, 0}, {second, POLLIN, 0}};
    for (;;) {
        int ready = poll(watched, 2, timeoutMillis);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0) return -errno;
        int bits = 0;
        if (first >= 0 && (watched[0].revents & (POLLIN | POLLERR | POLLHUP))) bits |= 1;
        if (second >= 0 && (watched[1].revents & POLLIN)) bits |= 2;
        if (second >= 0 && (watched[1].revents & (POLLERR | POLLHUP | POLLNVAL))) bits |= 4;
        return bits;
    }
}

static inline void btrcDeviceChangesClose(int fd) {
    if (fd >= 0) close(fd);
}

#endif
