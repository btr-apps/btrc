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
 * receiver's descriptor and counts each valid frame once. It reads two ahead
 * at most, so a producer that outruns the consumer fills the socket's queue
 * and its nonblocking sendmsg fails with EAGAIN. */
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
    BtrcDmaBufExtension extension;
    int fd[4];
    BtrcDmaBufRect damage[BTRC_DMABUF_MAX_DAMAGE];
} BtrcDmaBufFrame;

typedef struct BtrcDmaBufReceiver BtrcDmaBufReceiver;
BtrcDmaBufReceiver* btrcDmaBufListen(int producerPid);
const char* btrcDmaBufAddress(BtrcDmaBufReceiver* receiver);
void btrcDmaBufDisconnect(BtrcDmaBufReceiver* receiver);
bool btrcDmaBufReceive(BtrcDmaBufReceiver* receiver, BtrcDmaBufFrame* frame);
/* As btrcDmaBufReceive, telling an empty queue from a refused datagram:
 * 1 with a frame, 0 when none is ready (nothing waits, or the next frame
 * waits on its acquire point), -1 when one waited and was refused. */
int btrcDmaBufTake(BtrcDmaBufReceiver* receiver, BtrcDmaBufFrame* frame);
/* Readable when a datagram waits or a held frame's acquire point signals.
 * The receiver keeps it. */
int btrcDmaBufDescriptor(BtrcDmaBufReceiver* receiver);
/* Closes the frame's descriptors and lets go of its release point. */
void btrcDmaBufRelease(BtrcDmaBufFrame* frame);
/* Another hold on the frame's release point, for whatever reads its planes
 * after the frame itself is released: NULL when the frame names none. */
BtrcDmaBufLease* btrcDmaBufHold(const BtrcDmaBufFrame* frame);
/* Ends one hold. The last signals the release point. */
void btrcDmaBufLetGo(BtrcDmaBufLease* lease);

/* What the process's receivers have done, for telemetry. Application
 * thread, as every receiver call. */
typedef struct {
    /* Delivered frames by how their acquire point was waited for, and frames
     * refused because it never signaled or could not be awaited. */
    uint64_t implicit, signaled, eventfd, blocking, unacquired;
    /* Release points signaled, and of those, how many behind fences of
     * reads still running when the last holder let go. */
    uint64_t released, fenced;
    enum BtrcDmaBufWait lastWait;
    /* Whether a render node is open for syncobjs: only while a stream uses
     * them or a release point is held. */
    bool syncDeviceOpen;
} BtrcDmaBufStatistics;
void btrcDmaBufStatistics(BtrcDmaBufStatistics* statistics);
#endif
