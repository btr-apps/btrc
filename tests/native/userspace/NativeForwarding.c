/* Supply just the platform side of the native request queue. No FSKit service
 * or mount is involved. The normal provider and forwarder own the replies. */
#include "../../../src/stdlib/System/FUSE/Native/Host.h"
#include <assert.h>
#include <fcntl.h>
#include <unistd.h>

static pthread_t worker;

static void release(BtrcFSHost host, long node, long handle) {
    BtrcFSResult result;
    BtrcFSRequest close = {.operation = BTRC_FS_CLOSE, .node = node, .handle = handle};
    assert(!btrcFSDispatch(host, &close, &result));
    assert(fcntl((int)handle, F_GETFD) == -1 && errno == EBADF);
}

static void *forward(void *arg) {
    BtrcFSHost host = arg;
    BtrcFSResult result;
    BtrcFSRequest create = {.operation = BTRC_FS_CREATE, .node = 1, .name = "draft", .flags = O_CREAT | O_RDWR,
                            .mode = 0600, .user = -1, .group = -1};
    assert(!btrcFSDispatch(host, &create, &result));
    long node = result.reply.node, handle = result.reply.handle;
    assert(node > 1 && fcntl((int)handle, F_GETFD) != -1);
    assert(btrcFSDispatch(host, &create, &result) == EEXIST);
    BtrcFSRequest write = {.operation = BTRC_FS_WRITE, .node = node, .handle = handle, .amount = 5,
                           .bytes = (const unsigned char *)"saved"};
    assert(!btrcFSDispatch(host, &write, &result) && result.reply.count == 5);
    release(host, node, handle);
    BtrcFSRequest open = {.operation = BTRC_FS_OPEN, .node = node, .flags = O_RDONLY};
    assert(!btrcFSDispatch(host, &open, &result));
    handle = result.reply.handle;
    assert(fcntl((int)handle, F_GETFD) != -1);
    BtrcFSRequest read = {.operation = BTRC_FS_READ, .node = node, .handle = handle, .amount = 16};
    assert(!btrcFSDispatch(host, &read, &result));
    assert(result.size == 5 && !memcmp(result.data, "saved", 5));
    free(result.data);
    release(host, node, handle);
    BtrcFSRequest forget = {.operation = BTRC_FS_FORGET, .node = node, .count = 1};
    assert(!btrcFSDispatch(host, &forget, &result));
    assert(btrcFSDispatch(host, &open, &result) == ESTALE);
    btrcFSDisconnected(host);
    return NULL;
}

int btrcFSPlatformOpen(BtrcFSHost host, const char *directory, const char *name, int writable, int links, int xattrs,
                       int others, int permissions, int uid, int gid) {
    (void)directory;
    (void)name;
    (void)links;
    (void)xattrs;
    (void)others;
    (void)permissions;
    (void)uid;
    (void)gid;
    assert(writable);
    return pthread_create(&worker, NULL, forward, host);
}
int btrcFSPlatformClose(BtrcFSHost host) {
    (void)host;
    return pthread_join(worker, NULL);
}
int btrcFSSupported(void) { return 1; }
int btrcFSBeginUnmount(BtrcFSHost host) {
    (void)host;
    return 0;
}
int btrcFSForgetName(BtrcFSHost host, long node, const char *name) {
    (void)host;
    (void)node;
    (void)name;
    return ENOTSUP;
}
int btrcFSForgetContents(BtrcFSHost host, long node, long offset, long length) {
    (void)host;
    (void)node;
    (void)offset;
    (void)length;
    return ENOTSUP;
}
