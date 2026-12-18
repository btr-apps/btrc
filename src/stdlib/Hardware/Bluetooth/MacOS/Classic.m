/* btrc-native-justification: abi - IOBluetoothL2CAPChannel delegates on the shared run-loop thread and socketpair bridging to integer descriptors; ClassicPolicy.btrc owns the decisions. */
#import <Foundation/Foundation.h>
#import <IOBluetooth/IOBluetooth.h>
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <sys/socket.h>
#include <unistd.h>
#include "Classic.h"

#import "../Apple/RunLoop.h"
#include <string.h>
#include "../Native/AddressPolicy.generated.h"
#include "../Apple/ChannelQueuePolicy.generated.h"

static int classicPair(int *pair) { return socketpair(AF_UNIX, SOCK_DGRAM, 0, pair); }
static bool classicConfigure(int fd, int size) {
    if (fcntl(fd, F_SETFL, O_NONBLOCK) < 0 || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) return false;
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size));
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &size, sizeof(size));
    return true;
}
static uint64_t classicDeadline(long long nanos) { return dispatch_time(DISPATCH_TIME_NOW, nanos); }
static int classicProbe(int fd, void **owner);
static bool classicWait(void *owner, uint64_t deadline);
#include "ClassicPolicy.generated.h"

/* IOBluetooth delivers delegate messages on a run loop. The app-facing socket
 * preserves each incoming SDU as one datagram and is readable by PollSet. */
@class BTRCClassicEndpoint;
static NSMutableDictionary<NSNumber *, BTRCClassicEndpoint *> *endpoints;
static atomic_bool started;

@interface BTRCClassicEndpoint : NSObject <IOBluetoothL2CAPChannelDelegate> {
  @public
    BtChannelQueue pending;
}
@property(nonatomic) int fd, writer, psm, security, error, queued;
@property(nonatomic, strong) IOBluetoothL2CAPChannel *channel;
@property(nonatomic, strong) IOBluetoothUserNotification *notice;
@property(nonatomic, strong) IOBluetoothSDPServiceRecord *record;
@property(nonatomic, strong) dispatch_semaphore_t opened, room;
@property(nonatomic, strong) dispatch_queue_t writes;
- (void)close;
@end

static BTRCClassicEndpoint *endpoint(int psm) {
    if (!endpoints) { endpoints = [[NSMutableDictionary alloc] init]; atomic_store(&started, true); }
    int pair[2];
    if (!classicSockets(pair)) return nil;
    BTRCClassicEndpoint *entry = BTRC_BT_AUTORELEASE([[BTRCClassicEndpoint alloc] init]);
    entry.fd = pair[0];
    entry.writer = pair[1];
    entry.security = 1;
    entry.psm = psm;
    dispatch_semaphore_t opened = dispatch_semaphore_create(0), room = dispatch_semaphore_create(0);
    dispatch_queue_t writes = dispatch_queue_create("dev.btrc.bluetooth.l2cap.write", DISPATCH_QUEUE_SERIAL);
    entry.opened = opened; entry.room = room; entry.writes = writes;
    BTRC_BT_DROP(opened); BTRC_BT_DROP(room); BTRC_BT_DROP(writes);
    endpoints[@(entry.fd)] = entry;
    return entry;
}

static BOOL secureLink(IOBluetoothL2CAPChannel *channel, int level) {
    return classicLink(level, level == 1 ? 0 : [channel.device getEncryptionMode]);
}

@implementation BTRCClassicEndpoint
- (void)close {
    if (_fd < 0) return;
    [_notice unregister];
    [_record removeServiceRecord];
    [_channel setDelegate:nil];
    [_channel closeChannel];
    while (pending.count) [endpoints[@((int)btPop(&pending))] close];
    int fd = _fd;
    _fd = -1;
    close(fd);
    close(_writer);
    _writer = -1;
    dispatch_semaphore_signal(_opened);
    dispatch_semaphore_signal(_room);
    [endpoints removeObjectForKey:@(fd)];
}
- (void)lost:(int)error {
    _error = error;
    if (_fd >= 0) shutdown(_fd, SHUT_RDWR);
    dispatch_semaphore_signal(_opened);
    dispatch_semaphore_signal(_room);
}
- (void)l2capChannelOpenComplete:(IOBluetoothL2CAPChannel *)channel status:(IOReturn)status {
    if (status || !secureLink(channel, _security)) { [self lost:status ? ECONNREFUSED : EACCES]; return; }
    self.channel = channel;
    _error = 0;
    dispatch_semaphore_signal(_opened);
}
- (void)l2capChannelData:(IOBluetoothL2CAPChannel *)channel data:(void *)data length:(size_t)length {
    (void)channel;
    if (_writer < 0) return;
    if (length && send(_writer, data, length, 0) != (ssize_t)length) {
        [self lost:ENOBUFS];
        [_channel closeChannel];
    }
}
- (void)l2capChannelClosed:(IOBluetoothL2CAPChannel *)channel {
    (void)channel;
    [self lost:ECONNRESET];
}
- (void)incoming:(IOBluetoothUserNotification *)notice channel:(IOBluetoothL2CAPChannel *)channel {
    (void)notice;
    if (!btMayAccept(&pending, _fd < 0) || !secureLink(channel, _security)) { [channel closeChannel]; return; }
    BTRCClassicEndpoint *child = endpoint(0);
    if (!child) { [channel closeChannel]; return; }
    child.channel = channel;
    if ([channel setDelegate:child] != kIOReturnSuccess) { [child close]; return; }
    char signal = 1;
    if (send(_writer, &signal, 1, 0) != 1) { [child close]; return; }
    btEnqueue(&pending, child.fd);
}
#if !__has_feature(objc_arc)
- (void)dealloc {
    [_channel release]; [_notice release]; [_record release];
    [_opened release]; [_room release]; [_writes release];
    [super dealloc];
}
#endif
@end

int btrcMacClassicAvailable(void) {
    @autoreleasepool { return [IOBluetoothHostController defaultController] != nil; }
}

int btrcMacClassicBound(unsigned char *local, int psm, int *error) {
    __block int fd = -1;
    btrcBluetoothOnRunLoop(^{
        IOBluetoothHostController *controller = [IOBluetoothHostController defaultController];
        if (!controller) { *error = ENODEV; return; }
        BluetoothDeviceAddress addr;
        btReverse(local, addr.data);
        if (btNumber(local) != 0ULL) {
            BluetoothDeviceAddress own;
            if (IOBluetoothNSStringToDeviceAddress(controller.addressAsString, &own) || memcmp(&own, &addr, sizeof(addr))) {
                *error = EADDRNOTAVAIL; return;
            }
        }
        BTRCClassicEndpoint *entry = endpoint(psm);
        if (!entry) { *error = errno; return; }
        fd = entry.fd;
    });
    return fd;
}

int btrcMacClassicListen(int fd) {
    __block BOOL ok = NO;
    btrcBluetoothOnRunLoop(^{
        BTRCClassicEndpoint *entry = endpoints[@(fd)];
        if (!entry) return;
        uuid_t bytes;
        [[NSUUID UUID] getUUIDBytes:bytes];
        NSDictionary *record = @{
            @"0001 - ServiceClassIDList": @[[IOBluetoothSDPUUID uuidWithBytes:bytes length:16]],
            @"0004 - ProtocolDescriptorList": @[@[[IOBluetoothSDPUUID uuid16:0x0100], [NSNumber numberWithUnsignedShort:entry.psm]]]
        };
        entry.notice = [IOBluetoothL2CAPChannel registerForChannelOpenNotifications:entry selector:@selector(incoming:channel:)
            withPSM:entry.psm direction:kIOBluetoothUserNotificationChannelDirectionIncoming];
        if (!entry.notice) return;
        entry.record = [IOBluetoothSDPServiceRecord publishedServiceRecordWithDictionary:record];
        BluetoothL2CAPPSM assigned = 0;
        ok = entry.record && [entry.record getL2CAPPSM:&assigned] == kIOReturnSuccess && assigned == entry.psm;
    });
    return ok;
}

int btrcMacClassicAccept(int fd, unsigned char *remote) {
    __block int accepted = -1;
    btrcBluetoothOnRunLoop(^{
        BTRCClassicEndpoint *entry = endpoints[@(fd)];
        if (!entry || entry.error) { accepted = -2; return; }
        int childFd = (int)btFront(&entry->pending);
        if (childFd < 0) return;
        BTRCClassicEndpoint *child = endpoints[@(childFd)];
        char byte;
        if (recv(fd, &byte, 1, 0) != 1) { accepted = -2; return; }
        btPop(&entry->pending);
        const BluetoothDeviceAddress *address = [child.channel.device getAddress];
        if (!address || child.error || !secureLink(child.channel, entry.security)) { [child close]; return; }
        btReverse(address->data, remote);
        accepted = childFd;
    });
    return accepted;
}

int btrcMacClassicConnect(int fd, unsigned char *remote, int psm, int timeout, int *error) {
    __block dispatch_semaphore_t opened = NULL;
    btrcBluetoothOnRunLoop(^{
        BTRCClassicEndpoint *entry = endpoints[@(fd)];
        if (!entry) { *error = EBADF; return; }
        BluetoothDeviceAddress address;
        btReverse(remote, address.data);
        IOBluetoothDevice *device = [IOBluetoothDevice deviceWithAddress:&address];
        IOBluetoothL2CAPChannel *channel = nil;
        entry.error = EINPROGRESS;
        if (!device || [device openL2CAPChannelAsync:&channel withPSM:psm delegate:entry] != kIOReturnSuccess) {
            *error = ECONNREFUSED; return;
        }
        entry.channel = channel;
        opened = entry.opened;
    });
    if (!opened) return -1;
    dispatch_time_t end = classicDeadline(btWaitNanos(timeout));
    if (dispatch_semaphore_wait(opened, end)) { *error = ETIMEDOUT; return -1; }
    btrcBluetoothOnRunLoop(^{ BTRCClassicEndpoint *entry = endpoints[@(fd)]; *error = entry ? entry.error : EBADF; });
    return *error ? -1 : 0;
}

int btrcMacClassicSecure(int fd, int level, int *error) {
    if (!classicLevel(level)) { *error = ENOTSUP; return 0; }
    __block BOOL ok = NO;
    btrcBluetoothOnRunLoop(^{ BTRCClassicEndpoint *entry = endpoints[@(fd)]; if (entry) { entry.security = level; ok = YES; } });
    if (!ok) *error = EBADF;
    return ok;
}

int btrcMacClassicError(int fd) {
    if (atomic_load(&started)) {
        __block BOOL found = NO;
        __block int err = 0;
        btrcBluetoothOnRunLoop(^{
            BTRCClassicEndpoint *entry = endpoints[@(fd)];
            if (entry) { found = YES; err = entry.error; }
        });
        if (found) return err;
    }
    int soerr = 0;
    socklen_t len = sizeof(soerr);
    if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &len) == 0) return soerr;
    return errno;
}

int btrcMacClassicUnsent(int fd) {
    if (!atomic_load(&started)) return 0;
    __block int bytes = 0;
    btrcBluetoothOnRunLoop(^{ bytes = endpoints[@(fd)].queued; });
    return bytes;
}

int btrcMacClassicWrite(int fd, const unsigned char *data, int length) {
    if (!atomic_load(&started)) return -3;
    __block int result = -3;
    btrcBluetoothOnRunLoop(^{
        BTRCClassicEndpoint *entry = endpoints[@(fd)];
        if (!entry) return;
        IOBluetoothL2CAPChannel *channel = entry.channel;
        result = classicWriteStatus(entry.error || !channel, entry.queued, length, channel.outgoingMTU);
        if (result <= 0) return;
        NSData *packet = [NSData dataWithBytes:data length:length];
        entry.queued += length;
        dispatch_async(entry.writes, ^{
            @autoreleasepool {
                IOReturn status = [channel writeSync:(void *)packet.bytes length:(UInt16)packet.length];
                btrcBluetoothOnRunLoop(^{
                    entry.queued -= length;
                    if (status) [entry lost:EIO];
                    dispatch_semaphore_signal(entry.room);
                });
            }
        });
    });
    return result;
}

static int classicProbe(int fd, void **owner) {
    __block int ready = -3;
    btrcBluetoothOnRunLoop(^{
        BTRCClassicEndpoint *entry = endpoints[@(fd)];
        if (!entry) return;
        ready = entry.error || classicRoom(entry.queued);
        if (!ready) *owner = (void *)CFRetain((__bridge CFTypeRef)entry);
    });
    return ready;
}
static bool classicWait(void *owner, uint64_t deadline) {
    BTRCClassicEndpoint *entry = (__bridge BTRCClassicEndpoint *)owner;
    bool signaled = dispatch_semaphore_wait(entry.room, deadline) == 0;
    CFRelease(owner);
    return signaled;
}

int btrcMacClassicWriteReady(int fd, int timeout) {
    return atomic_load(&started) ? classicReady(fd, timeout) : -3;
}

int btrcMacClassicClose(int fd) {
    if (!atomic_load(&started)) return 0;
    __block BOOL owned = NO;
    btrcBluetoothOnRunLoop(^{ BTRCClassicEndpoint *entry = endpoints[@(fd)]; if (entry) { owned = YES; [entry close]; } });
    return owned;
}
