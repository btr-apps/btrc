/* btrc-native-justification: abi - the poll, recv and send errno handling Linux/LowEnergy.c shares with ChannelPolicy.btrc. */
#ifndef BTRC_BLUETOOTH_LE_POLL_H
#define BTRC_BLUETOOTH_LE_POLL_H
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <sys/socket.h>
#include <time.h>
#include <poll.h>

static inline int64_t leMillis(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}
static inline int lePoll(int fd, bool writing, int timeout) {
    struct pollfd item = {.fd = fd, .events = writing ? POLLOUT : POLLIN};
    int ready = poll(&item, 1, timeout);
    return ready < 0 && errno == EINTR ? -2 : ready;
}
static inline int leCount(ssize_t count) {
    return count >= 0 ? (int)count : errno == EINTR || errno == EAGAIN ? -1 : -2;
}
static inline int leReceive(int fd, unsigned char *data, int length) {
    return leCount(recv(fd, data, (size_t)length, 0));
}
static inline int leSend(int fd, const unsigned char *data, int length) {
    return leCount(send(fd, data, (size_t)length, MSG_NOSIGNAL));
}
#include "ChannelPolicy.generated.h"
#endif
