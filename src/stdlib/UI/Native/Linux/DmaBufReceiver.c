/* btrc-native-justification: hardware — receives DMA-BUF descriptors over SCM_RIGHTS and is also built into the C++ Qt module, which cannot link BTRC. */
/* Plain C11 that also compiles as C++, so a toolkit module written in C++
 * builds it into itself (Toolkits/Qt/SharedFrame.cpp). */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "DmaBufReceiver.h"
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <poll.h>
#include <linux/sync_file.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#ifdef __cplusplus
static_assert(sizeof(BtrcDmaBufHeader) == 64, "DMA-BUF header size");
static_assert(sizeof(BtrcDmaBufExtension) == 32, "DMA-BUF extension size");
#else
_Static_assert(sizeof(BtrcDmaBufHeader) == 64, "DMA-BUF header size");
_Static_assert(sizeof(BtrcDmaBufExtension) == 32, "DMA-BUF extension size");
#endif

/* The DRM syncobj interface of include/uapi/drm/drm.h, declared here so the
 * receiver builds against kernel headers older than the eventfd ioctl (6.6). */
typedef struct { uint64_t capability, value; } DrmGetCap;
typedef struct { uint32_t handle, flags; } DrmSyncobjCreate;
typedef struct { uint32_t handle, flags; int32_t fd; uint32_t pad; } DrmSyncobjHandle;
typedef struct { uint32_t handle, pad; } DrmSyncobjDestroy;
typedef struct { uint32_t source, target; uint64_t sourcePoint, targetPoint; uint32_t flags, pad; } DrmSyncobjTransfer;
typedef struct { uint64_t handles, points; int64_t timeout; uint32_t count, flags, first, pad; } DrmSyncobjTimelineWait;
typedef struct { uint64_t handles, points; uint32_t count, flags; } DrmSyncobjTimelineArray;
typedef struct { uint32_t handle, flags; uint64_t point; int32_t fd; uint32_t pad; } DrmSyncobjEventfd;
#define SYNC_GET_CAP _IOWR('d', 0x0C, DrmGetCap)
#define SYNC_CREATE _IOWR('d', 0xBF, DrmSyncobjCreate)
#define SYNC_DESTROY _IOWR('d', 0xC0, DrmSyncobjDestroy)
#define SYNC_FD_TO_HANDLE _IOWR('d', 0xC2, DrmSyncobjHandle)
#define SYNC_TIMELINE_WAIT _IOWR('d', 0xCA, DrmSyncobjTimelineWait)
#define SYNC_TRANSFER _IOWR('d', 0xCC, DrmSyncobjTransfer)
#define SYNC_TIMELINE_SIGNAL _IOWR('d', 0xCD, DrmSyncobjTimelineArray)
#define SYNC_EVENTFD _IOWR('d', 0xCF, DrmSyncobjEventfd)
enum {
    CAP_SYNCOBJ_TIMELINE = 0x14, WAIT_FOR_SUBMIT = 1 << 1, IMPORT_SYNC_FILE = 1 << 0
};

static int dmaOpenNode(int index) {
    char path[32];
    snprintf(path, sizeof path, "/dev/dri/renderD%d", index);
    return open(path, O_RDWR | O_CLOEXEC);
}

static bool dmaHasTimeline(int drm) {
    DrmGetCap cap = { CAP_SYNCOBJ_TIMELINE, 0 };
    return ioctl(drm, SYNC_GET_CAP, &cap) == 0 && cap.value;
}

static void dmaDestroy(int drm, uint32_t handle) {
    DrmSyncobjDestroy destroy = { handle, 0 };
    ioctl(drm, SYNC_DESTROY, &destroy);
}

static bool dmaWatch(int watch, int fd) {
    struct epoll_event event;
    memset(&event, 0, sizeof event);
    event.events = EPOLLIN;
    return epoll_ctl(watch, EPOLL_CTL_ADD, fd, &event) == 0;
}

struct BtrcDmaBufReceiver {
    /* The socket, and the set the owner watches: the socket, or while a
     * frame is held, the eventfd its acquire point signals. */
    int socket, watch;
    /* The stream sends syncobjs: the receiver uses the sync device until a
     * frame arrives without one, or the stream ends. */
    bool explicitStream;
    pid_t producer;
    bool holding;
    bool skipped;
    BtrcDmaBufFrame held;
    uint32_t heldSyncobj;
    int heldEvent;
    long long heldDeadline;
    char directory[sizeof("/tmp/btrc-frame-XXXXXX")];
    struct sockaddr_un address;
};

static bool dmaOpenEndpoint(BtrcDmaBufReceiver* receiver) {
    strcpy(receiver->directory, "/tmp/btrc-frame-XXXXXX");
    if (!mkdtemp(receiver->directory)) { return false; }
    receiver->address.sun_family = AF_UNIX;
    snprintf(receiver->address.sun_path, sizeof receiver->address.sun_path,
             "%s/frames", receiver->directory);
    receiver->socket = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    receiver->watch = epoll_create1(EPOLL_CLOEXEC);
    int enabled = 1;
    return receiver->socket >= 0 && receiver->watch >= 0 &&
        setsockopt(receiver->socket, SOL_SOCKET, SO_PASSCRED, &enabled, sizeof enabled) == 0 &&
        bind(receiver->socket, (struct sockaddr*)&receiver->address, sizeof receiver->address) == 0;
}

static void dmaRemoveEndpoint(BtrcDmaBufReceiver* receiver) {
    if (receiver->address.sun_family == AF_UNIX) {
        unlink(receiver->address.sun_path);
        rmdir(receiver->directory);
    }
}

const char* btrcDmaBufAddress(BtrcDmaBufReceiver* receiver) {
    return receiver->address.sun_path;
}

static int dmaExportFence(int fd, bool includeReaders) {
    uint32_t access = includeReaders ? DMA_BUF_SYNC_WRITE : DMA_BUF_SYNC_READ;
    struct dma_buf_export_sync_file exported = { access, -1 };
    return ioctl(fd, DMA_BUF_IOCTL_EXPORT_SYNC_FILE, &exported) == 0 ? exported.fd : -1;
}

static int dmaMergeFences(int first, int second) {
    struct sync_merge_data merged = { "btrc release", second, -1, 0, 0 };
    return ioctl(first, SYNC_IOC_MERGE, &merged) == 0 ? merged.fence : -1;
}

static int dmaPollFence(int fd) {
    struct pollfd fence = { fd, POLLIN, 0 };
    int status = poll(&fence, 1, 0);
    if (status <= 0) { return status; }
    return (fence.revents & POLLIN) && !(fence.revents & POLLERR) ? 1 : -1;
}

static uint32_t dmaCreateSyncobj(int drm) {
    DrmSyncobjCreate temporary = { 0, 0 };
    return ioctl(drm, SYNC_CREATE, &temporary) == 0 ? temporary.handle : 0;
}

static bool dmaTransferFence(int drm, uint32_t source, int fence, uint32_t handle, uint64_t point) {
    DrmSyncobjHandle imported = { source, IMPORT_SYNC_FILE, fence, 0 };
    DrmSyncobjTransfer transfer = { source, handle, 0, point, 0, 0 };
    return ioctl(drm, SYNC_FD_TO_HANDLE, &imported) == 0 && ioctl(drm, SYNC_TRANSFER, &transfer) == 0;
}

static bool dmaSignal(int drm, uint32_t handle, uint64_t point) {
    DrmSyncobjTimelineArray signal = { (uint64_t)(uintptr_t)&handle, (uint64_t)(uintptr_t)&point, 1, 0 };
    return ioctl(drm, SYNC_TIMELINE_SIGNAL, &signal) == 0;
}

/* ---- Acquire points ---- */

static int64_t dmaNowNs(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (int64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}

static long long milliseconds(void) { return dmaNowNs() / 1000000; }

static uint32_t dmaImport(int drm, int fd) {
    DrmSyncobjHandle imported = { 0, 0, fd, 0 };
    return ioctl(drm, SYNC_FD_TO_HANDLE, &imported) == 0 ? imported.handle : 0;
}

/* 1 once the point has signaled, 0 before, -1 on an error. The timeout is
 * absolute on CLOCK_MONOTONIC, and 0 only looks. */
static int reached(int drm, uint32_t handle, uint64_t point, int64_t timeout) {
    DrmSyncobjTimelineWait wait = { (uint64_t)(uintptr_t)&handle, (uint64_t)(uintptr_t)&point, timeout, 1, WAIT_FOR_SUBMIT, 0, 0 };
    if (ioctl(drm, SYNC_TIMELINE_WAIT, &wait) == 0) { return 1; }
    return errno == ETIME || errno == EINTR ? 0 : -1;
}

static void dmaUnwatch(int watch, int fd) { epoll_ctl(watch, EPOLL_CTL_DEL, fd, NULL); }

static int dmaEvent(void) { return eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK); }

static bool dmaNotify(int drm, uint32_t handle, uint64_t point, int event) {
    DrmSyncobjEventfd notify = { handle, 0, point, event, 0 };
    return ioctl(drm, SYNC_EVENTFD, &notify) == 0;
}

static bool dmaBufferInode(int fd, uint64_t* inode) {
    struct stat info;
    if (fstat(fd, &info) != 0) { return false; }
    *inode = info.st_ino;
    return true;
}

static int dmaDuplicate(int fd) { return fcntl(fd, F_DUPFD_CLOEXEC, 0); }

static long long dmaLength(int fd) {
    off_t length = lseek(fd, 0, SEEK_END);
    if (length >= 0) { lseek(fd, 0, SEEK_SET); }
    return length;
}

static uint32_t dmaUser(void) { return getuid(); }
static uint32_t dmaHost32(uint32_t word) { return le32toh(word); }
static uint64_t dmaHost64(uint64_t word) { return le64toh(word); }
static BtrcDmaBufStatistics* dmaStatistics(void) {
    static BtrcDmaBufStatistics statistics;
    return &statistics;
}
static void dmaWaitKind(BtrcDmaBufFrame* frame, int kind) { frame->wait = (enum BtrcDmaBufWait)kind; }

#include "DmaBufReceiverPolicy.generated.h"

#ifdef __cplusplus
static_assert((int)DMA_MAX_DAMAGE == (int)BTRC_DMABUF_MAX_DAMAGE, "DMA-BUF packet limits");
#else
_Static_assert((int)DMA_MAX_DAMAGE == (int)BTRC_DMABUF_MAX_DAMAGE, "DMA-BUF packet limits");
#endif

static inline DmaDevice* dmaDevice(void) {
    static DmaDevice device = { -1, 0 };
    return &device;
}

static inline int dmaReadMessage(BtrcDmaBufReceiver* receiver, BtrcDmaBufFrame* frame) {
    union {
        struct cmsghdr align;
        char data[CMSG_SPACE(sizeof(struct ucred)) + CMSG_SPACE(DMA_DESCRIPTOR_LIMIT * sizeof(int))];
    } ancillary;
    struct iovec payload[3] = { { &frame->header, sizeof frame->header },
                                { &frame->extension, sizeof frame->extension },
                                { frame->damage, sizeof frame->damage } };
    struct msghdr msg;
    memset(&msg, 0, sizeof msg);
    msg.msg_iov = payload;
    msg.msg_iovlen = 3;
    msg.msg_control = ancillary.data;
    msg.msg_controllen = sizeof ancillary.data;
    ssize_t size = recvmsg(receiver->socket, &msg, MSG_CMSG_CLOEXEC);
    if (size < 0) { return 0; }

    int fds[DMA_DESCRIPTOR_LIMIT];
    btrc_Span_int descriptors = { fds, sizeof fds / sizeof fds[0] };
    DmaMessage message = { (size_t)size, 0, 0, 0, (msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) != 0 };
    for (struct cmsghdr* c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
        if (c->cmsg_level != SOL_SOCKET) { continue; }
        if (c->cmsg_type == SCM_CREDENTIALS && c->cmsg_len == CMSG_LEN(sizeof(struct ucred))) {
            struct ucred peer;
            memcpy(&peer, CMSG_DATA(c), sizeof peer);
            message.pid = peer.pid;
            message.uid = peer.uid;
        } else if (c->cmsg_type == SCM_RIGHTS) {
            size_t n = (c->cmsg_len - CMSG_LEN(0)) / sizeof(int);
            for (size_t i = 0; i < n; ++i) {
                int fd;
                memcpy(&fd, CMSG_DATA(c) + i * sizeof fd, sizeof fd);
                dmaCollect(&message, descriptors, fd);
            }
        }
    }

    return dmaAccept(receiver, frame, &message, descriptors);
}
