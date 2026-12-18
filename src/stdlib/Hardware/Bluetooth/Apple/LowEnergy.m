/* btrc-native-justification: abi - CBPeripheralManager and CBL2CAPChannel stream delegates on the shared run-loop thread; ChannelQueuePolicy.btrc owns the queue decisions. */
#import "RunLoop.h"
#import <CoreBluetooth/CoreBluetooth.h>
#include "../LE.h"
#include <stdint.h>
#include <string.h>

#include "ChannelQueuePolicy.generated.h"

static uint64_t appleDeadline(long long nanos) { return dispatch_time(DISPATCH_TIME_NOW, nanos); }
static void *appleBegin(const char *, int, bool, bool);
static void appleEnd(void *, bool);
static bool appleTake(void *, int *, long long *);
static bool appleWait(void *, bool, uint64_t);
static int appleExchange(void *, unsigned char *, int, bool);
#include "CoreBluetoothPolicy.generated.h"

@class BTRCLEHost;
@interface BTRCLEPort : NSObject <NSStreamDelegate>
@property(nonatomic, strong) BTRCLEHost *host;
@property(nonatomic, strong) CBL2CAPChannel *channel;
@property(nonatomic, strong) dispatch_semaphore_t changed;
@property(nonatomic) BOOL listener, ended;
- (instancetype)initWithHost:(BTRCLEHost *)host channel:(CBL2CAPChannel *)channel;
- (void)close;
@end

@interface BTRCLEHost : NSObject <CBCentralManagerDelegate, CBPeripheralManagerDelegate, CBPeripheralDelegate> {
  @public
    BtChannelQueue incoming;
}
@property(nonatomic, strong) dispatch_semaphore_t changed;
@property(nonatomic, strong) dispatch_queue_t callbacks;
@property(nonatomic, strong) CBCentralManager *central;
@property(nonatomic, strong) CBPeripheralManager *server;
@property(nonatomic, strong) CBPeripheral *peer;
@property(nonatomic, strong) NSUUID *identifier;
@property(nonatomic) CBL2CAPPSM psm;
@property(nonatomic) BOOL encrypted, failed, stopped, requested;
- (void)stop;
@end

@implementation BTRCLEHost
- (instancetype)init {
    if ((self = [super init])) {
        _changed = dispatch_semaphore_create(0);
        _callbacks = dispatch_queue_create("dev.btrc.bluetooth.le.events", DISPATCH_QUEUE_SERIAL);
    }
    return self;
}
- (void)fail {
    _failed = YES;
    dispatch_semaphore_signal(_changed);
}
- (void)clearIncoming {
    while (incoming.count) {
        CFTypeRef ref = (CFTypeRef)(intptr_t)btPop(&incoming);
        CBL2CAPChannel *channel = (__bridge CBL2CAPChannel *)ref;
        [channel.inputStream close];
        [channel.outputStream close];
        CFRelease(ref);
    }
}
- (void)stop {
    if (_stopped) return;
    _stopped = YES;
    if (_psm && _server) [_server unpublishL2CAPChannel:_psm];
    if (_peer) [_central cancelPeripheralConnection:_peer];
    _central.delegate = nil;
    _server.delegate = nil;
    _peer.delegate = nil;
    [self clearIncoming];
    dispatch_semaphore_signal(_changed);
}
- (void)centralManagerDidUpdateState:(CBCentralManager *)central {
    btrcBluetoothOnRunLoop(^{
        CBManagerState state = central.state;
        int action = leRequest(self.stopped, self.requested, state == CBManagerStateUnknown ||
                               state == CBManagerStateResetting, state == CBManagerStatePoweredOn);
        if (action < 0) [self fail];
        if (action <= 0) return;
        self.requested = YES;
        self.peer = [central retrievePeripheralsWithIdentifiers:@[self.identifier]].firstObject;
        if (!self.peer) { [self fail]; return; }
        self.peer.delegate = self;
        [central connectPeripheral:self.peer options:nil];
    });
}
- (void)centralManager:(CBCentralManager *)central didConnectPeripheral:(CBPeripheral *)peer {
    (void)central;
    btrcBluetoothOnRunLoop(^{ if (!self.stopped) [peer openL2CAPChannel:self.psm]; });
}
- (void)centralManager:(CBCentralManager *)central didFailToConnectPeripheral:(CBPeripheral *)peer error:(NSError *)error {
    (void)central; (void)peer; (void)error;
    btrcBluetoothOnRunLoop(^{ [self fail]; });
}
- (void)centralManager:(CBCentralManager *)central didDisconnectPeripheral:(CBPeripheral *)peer error:(NSError *)error {
    (void)central; (void)peer; (void)error;
    btrcBluetoothOnRunLoop(^{ [self fail]; });
}
- (void)arrived:(CBL2CAPChannel *)channel error:(NSError *)error {
    btrcBluetoothOnRunLoop(^{
        if (!channel || error) { if (self.central) [self fail]; return; }
        if (!btMayAccept(&self->incoming, self.stopped)) {
            [channel.inputStream close]; [channel.outputStream close]; return;
        }
        btEnqueue(&self->incoming, (long long)(intptr_t)CFRetain((__bridge CFTypeRef)channel));
        dispatch_semaphore_signal(self.changed);
    });
}
- (void)peripheral:(CBPeripheral *)peripheral didOpenL2CAPChannel:(CBL2CAPChannel *)channel error:(NSError *)error {
    (void)peripheral;
    [self arrived:channel error:error];
}
- (void)peripheralManagerDidUpdateState:(CBPeripheralManager *)server {
    btrcBluetoothOnRunLoop(^{
        CBManagerState state = server.state;
        int action = leRequest(self.stopped, self.requested, state == CBManagerStateUnknown ||
                               state == CBManagerStateResetting, state == CBManagerStatePoweredOn);
        if (action < 0) [self fail];
        if (action <= 0) return;
        self.requested = YES;
        [server publishL2CAPChannelWithEncryption:self.encrypted];
    });
}
- (void)peripheralManager:(CBPeripheralManager *)server didPublishL2CAPChannel:(CBL2CAPPSM)psm error:(NSError *)error {
    btrcBluetoothOnRunLoop(^{
        if (self.stopped) { if (!error) [server unpublishL2CAPChannel:psm]; return; }
        if (error) { [self fail]; return; }
        self.psm = psm;
        dispatch_semaphore_signal(self.changed);
    });
}
- (void)peripheralManager:(CBPeripheralManager *)server didOpenL2CAPChannel:(CBL2CAPChannel *)channel error:(NSError *)error {
    (void)server;
    [self arrived:channel error:error];
}
- (void)dealloc {
    [self clearIncoming];
#if !__has_feature(objc_arc)
    [_changed release]; [_callbacks release]; [_central release]; [_server release];
    [_peer release]; [_identifier release]; [super dealloc];
#endif
}
@end

@implementation BTRCLEPort
- (instancetype)initWithHost:(BTRCLEHost *)host channel:(CBL2CAPChannel *)channel {
    if ((self = [super init])) {
        self.host = host;
        self.channel = channel;
        self.listener = channel == nil;
        _changed = dispatch_semaphore_create(0);
        if (channel) {
            channel.inputStream.delegate = self;
            channel.outputStream.delegate = self;
            NSRunLoop *loop = [NSRunLoop currentRunLoop];
            [channel.inputStream scheduleInRunLoop:loop forMode:NSDefaultRunLoopMode];
            [channel.outputStream scheduleInRunLoop:loop forMode:NSDefaultRunLoopMode];
            [channel.inputStream open]; [channel.outputStream open];
        }
    }
    return self;
}
- (void)stream:(NSStream *)stream handleEvent:(NSStreamEvent)event {
    (void)stream; (void)event;
    dispatch_semaphore_signal(_changed);
}
- (void)close {
    if (_ended) return;
    _ended = YES;
    if (_listener || _host.central) [_host stop];
    if (_channel) {
        for (NSStream *stream in @[_channel.inputStream, _channel.outputStream]) {
            stream.delegate = nil;
            [stream close];
            [stream removeFromRunLoop:[NSRunLoop currentRunLoop] forMode:NSDefaultRunLoopMode];
        }
    }
    dispatch_semaphore_signal(_changed);
}
#if !__has_feature(objc_arc)
- (void)dealloc { [_host release]; [_channel release]; [_changed release]; [super dealloc]; }
#endif
@end

static long long port(BTRCLEHost *host, CBL2CAPChannel *channel) {
    BTRCLEPort *entry = [[BTRCLEPort alloc] initWithHost:host channel:channel];
    if (!entry) return -1;
    long long handle = (long long)(intptr_t)CFRetain((__bridge CFTypeRef)entry);
    BTRC_BT_DROP(entry);
    return handle;
}

int btrcLEAvailable(void) {
    @autoreleasepool {
        if (![[NSBundle mainBundle] objectForInfoDictionaryKey:@"NSBluetoothAlwaysUsageDescription"]) return 0;
        return CBManager.authorization != CBManagerAuthorizationDenied && CBManager.authorization != CBManagerAuthorizationRestricted;
    }
}

static void *appleBegin(const char *peer, int psm, bool encrypted, bool listen) {
    NSUUID *identifier = nil;
    if (!listen) {
        identifier = BTRC_BT_AUTORELEASE([[NSUUID alloc] initWithUUIDString:[NSString stringWithUTF8String:peer]]);
        if (!identifier) return NULL;
    }
    BTRCLEHost *host = [[BTRCLEHost alloc] init];
    if (!host) return NULL;
    btrcBluetoothOnRunLoop(^{
        if (listen) {
            host.encrypted = encrypted;
            CBPeripheralManager *server = [[CBPeripheralManager alloc] initWithDelegate:host queue:host.callbacks
                options:@{CBPeripheralManagerOptionShowPowerAlertKey:@NO}];
            host.server = server;
            BTRC_BT_DROP(server);
        } else {
            host.identifier = identifier;
            host.psm = (CBL2CAPPSM)psm;
            CBCentralManager *central = [[CBCentralManager alloc] initWithDelegate:host queue:host.callbacks
                options:@{CBCentralManagerOptionShowPowerAlertKey:@NO}];
            host.central = central;
            BTRC_BT_DROP(central);
        }
    });
    void *owner = (void *)CFRetain((__bridge CFTypeRef)host);
    BTRC_BT_DROP(host);
    return owner;
}

static void appleEnd(void *owner, bool stop) {
    BTRCLEHost *host = (__bridge BTRCLEHost *)owner;
    if (stop) btrcBluetoothOnRunLoop(^{ [host stop]; });
    CFRelease(owner);
}

static bool appleTake(void *owner, int *assigned, long long *result) {
    BTRCLEHost *host = (__bridge BTRCLEHost *)owner;
    __block bool ready = false;
    btrcBluetoothOnRunLoop(^{
        if (host.failed || host.stopped) { ready = true; return; }
        if (assigned) {
            if (!host.psm) return;
            *assigned = host.psm;
            *result = port(host, nil);
        } else {
            if (!host->incoming.count) return;
            CFTypeRef ref = (CFTypeRef)(intptr_t)btPop(&host->incoming);
            *result = port(host, (__bridge CBL2CAPChannel *)ref);
            CFRelease(ref);
        }
        ready = true;
    });
    return ready;
}

static bool appleWait(void *owner, bool host, uint64_t until) {
    dispatch_semaphore_t changed = host ? ((__bridge BTRCLEHost *)owner).changed
                                        : ((__bridge BTRCLEPort *)owner).changed;
    return dispatch_semaphore_wait(changed, until) == 0;
}

long long btrcLEConnect(const char *peer, int psm, int encryption, int timeout) {
    @autoreleasepool { return leEstablish(peer, psm, encryption != 0, timeout, NULL); }
}
long long btrcLEListen(int encryption, int timeout, int *assigned) {
    @autoreleasepool { return leEstablish(NULL, 0, encryption != 0, timeout, assigned); }
}
long long btrcLEAccept(long long handle, int timeout) {
    BTRCLEPort *listener = (__bridge BTRCLEPort *)(void *)(intptr_t)handle;
    return leAcceptChannel((__bridge void *)listener.host, timeout);
}

char *btrcLEPeer(long long handle) {
    BTRCLEPort *entry = (__bridge BTRCLEPort *)(void *)(intptr_t)handle;
    __block char *peer = NULL;
    btrcBluetoothOnRunLoop(^{
        NSString *name = entry.channel.peer.identifier.UUIDString;
        if (name) peer = strdup(name.UTF8String);
    });
    return peer;
}

static int appleExchange(void *owner, unsigned char *data, int size, bool writing) {
    BTRCLEPort *entry = (__bridge BTRCLEPort *)owner;
    __block int result = -1;
    btrcBluetoothOnRunLoop(^{
        NSInputStream *input = entry.channel.inputStream;
        NSOutputStream *output = entry.channel.outputStream;
        NSStreamStatus status = writing ? output.streamStatus : input.streamStatus;
        result = leStreamState(entry.ended || entry.host.failed || status == NSStreamStatusError,
                               status == NSStreamStatusAtEnd || status == NSStreamStatusClosed, writing);
        if (result == -1 && (writing ? output.hasSpaceAvailable : input.hasBytesAvailable)) {
            NSInteger count = writing ? [output write:data maxLength:size] : [input read:data maxLength:size];
            result = leStreamCount(count, size);
        }
    });
    return result;
}

int btrcLERead(long long channel, unsigned char *data, int capacity, int timeout) {
    return leStreamTransfer((void *)(intptr_t)channel, data, capacity, timeout, false);
}
int btrcLEWrite(long long channel, unsigned char *data, int length, int timeout) {
    return leStreamTransfer((void *)(intptr_t)channel, data, length, timeout, true);
}
void btrcLEClose(long long handle) {
    BTRCLEPort *entry = (__bridge BTRCLEPort *)(void *)(intptr_t)handle;
    btrcBluetoothOnRunLoop(^{ [entry close]; });
    CFRelease((CFTypeRef)(intptr_t)handle);
}
