#ifndef BTRC_DMABUF_RECEIVER_H
#define BTRC_DMABUF_RECEIVER_H
#include <stdint.h>
#include <stdbool.h>

/* One local Unix datagram per completed, immutable image. SCM_RIGHTS carries
 * one fd per plane in order. All fields are little-endian.
 *
 * BTF1 consists of the 64-byte header alone, with damageCount zero.
 * BTF4 adds a 32-byte color and synchronization extension (all zero for
 * this implicit-sync receiver) and 1 to 16 rectangles. The count is at byte 28.
 * Each contains four uint32_t fields: x, y, width, height. Coordinates
 * are buffer pixels from the top left, before scaling or clipping. The
 * rectangles cover every pixel changed since the last successful send to
 * this endpoint, even if intervening sends failed or used another buffer.
 * Send BTF1 for a new subscription, a mode change or uncertain history.
 * Both versions carry a complete image so the receiver can always recover.
 *
 * The datagram is the signal: a view that announces frames watches the
 * socket and counts each valid datagram once. It reads two ahead at most, so
 * a producer that outruns the consumer fills the socket's queue and its
 * nonblocking sendmsg fails with EAGAIN. */
typedef struct {
    uint32_t magic, width, height, fourcc;
    uint64_t modifier;
    uint32_t planes, damageCount;
    struct { uint32_t stride, offset; } plane[4];
} BtrcDmaBufHeader;

enum { BTRC_DMABUF_MAX_DAMAGE = 16 };
typedef struct {
    uint32_t x, y, width, height;
} BtrcDmaBufRect;

typedef struct {
    BtrcDmaBufHeader header;
    int fd[4];
    BtrcDmaBufRect damage[BTRC_DMABUF_MAX_DAMAGE];
} BtrcDmaBufFrame;

typedef struct BtrcDmaBufReceiver BtrcDmaBufReceiver;
BtrcDmaBufReceiver* btrcDmaBufListen(int producerPid);
const char* btrcDmaBufAddress(BtrcDmaBufReceiver* receiver);
void btrcDmaBufDisconnect(BtrcDmaBufReceiver* receiver);
bool btrcDmaBufReceive(BtrcDmaBufReceiver* receiver, BtrcDmaBufFrame* frame);
/* As btrcDmaBufReceive, telling an empty queue from a refused datagram:
 * 1 with a frame, 0 when nothing waits, -1 when one waited and was refused. */
int btrcDmaBufTake(BtrcDmaBufReceiver* receiver, BtrcDmaBufFrame* frame);
/* The socket, readable when a datagram waits. The receiver keeps it. */
int btrcDmaBufDescriptor(BtrcDmaBufReceiver* receiver);
void btrcDmaBufRelease(BtrcDmaBufFrame* frame);
#endif
