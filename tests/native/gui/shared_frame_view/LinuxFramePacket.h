/* Independent BTF1 and BTF4 encoder for the EGL and kernel-buffer test producers. */
#ifndef BTRC_TEST_LINUX_FRAME_PACKET_H
#define BTRC_TEST_LINUX_FRAME_PACKET_H
#include <endian.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#define REQUIRE(x) do { if (!(x)) { fprintf(stderr, "%s failed at line %d\n", #x, __LINE__); exit(1); } } while (0)

static void sendFramePacket(const char* path, int backingFd, unsigned width, unsigned height, uint32_t fourcc,
                            uint32_t stride, uint32_t offset, const uint32_t *damage, uint32_t count) {
    /* Encode one linear DRM plane independently of the receiver. An invalid
     * request points past the end of a real DMA-BUF of the right format. */
    REQUIRE(count <= 16);
    uint32_t words[24 + 16 * 4] = {0, htole32(width), htole32(height), htole32(fourcc),
                                   0, 0, htole32(1), htole32(count), htole32(stride), htole32(offset)};
    memcpy(words, count ? "BTF4" : "BTF1", 4);
    for (uint32_t i = 0; i < count * 4; ++i) { words[24 + i] = htole32(damage[i]); }
    struct sockaddr_un peer = { .sun_family = AF_UNIX };
    REQUIRE(strlen(path) < sizeof peer.sun_path);
    strcpy(peer.sun_path, path);
    struct iovec payload = {words, (count ? 24 + count * 4 : 16) * sizeof *words};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof backingFd)]; } control;
    struct msghdr msg = { .msg_name = &peer, .msg_namelen = sizeof peer, .msg_iov = &payload, .msg_iovlen = 1,
        .msg_control = control.bytes, .msg_controllen = CMSG_SPACE(count * sizeof(int)) };
    struct cmsghdr* c = CMSG_FIRSTHDR(&msg);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(count * sizeof(int));
    memcpy(CMSG_DATA(c), sent, count * sizeof(int));
    int sock = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    REQUIRE(sock >= 0);
    ssize_t size = sendmsg(sock, &msg, MSG_DONTWAIT);
    if (size < 0 && (errno == ENOENT || errno == ECONNREFUSED)) { puts("closed"); }
    else { REQUIRE(size == (ssize_t)payload.iov_len); puts("sent"); }
    close(sock);
    fflush(stdout);
}

static void sendFrame(const char* path, int backingFd, unsigned width, unsigned height, uint32_t fourcc, uint32_t stride, uint32_t offset) {
    sendFramePacket(path, backingFd, width, height, fourcc, stride, offset, NULL, 0);
}
#endif
