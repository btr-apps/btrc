/* btrc-native-justification: abi - IOKit registry iteration and IOUSBHost device requests have no Objective-C projection in this package yet; UsbRegistryPolicy.btrc owns the matching decisions. */
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <IOKit/usb/USB.h>
#import <IOUSBHost/IOUSBHost.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "../Host.h"

#if __has_feature(objc_arc)
#define STORE_OWNED(object) ((__bridge_retained void *)(object))
#else
#define STORE_OWNED(object) ((void *)(object))
#endif

static unsigned macMatches(int vendor, int product) {
    CFMutableDictionaryRef match = [IOUSBHostDevice createMatchingDictionaryWithVendorID:@(vendor)
        productID:@(product) bcdDevice:nil deviceClass:nil deviceSubclass:nil deviceProtocol:nil speed:nil productIDArray:nil];
    io_iterator_t iter;
    return match && IOServiceGetMatchingServices(kIOMainPortDefault, match, &iter) == KERN_SUCCESS ? iter : 0;
}
static unsigned macChildren(void *owner) {
    IOUSBHostDevice *device = (__bridge IOUSBHostDevice *)owner;
    io_iterator_t iter;
    return IORegistryEntryGetChildIterator(device.ioService, kIOServicePlane, &iter) == KERN_SUCCESS ? iter : 0;
}
static unsigned macNext(unsigned iterator) { return IOIteratorNext(iterator); }
static void macRelease(unsigned service) { IOObjectRelease(service); }
static unsigned long long macEntry(unsigned service) {
    uint64_t entry;
    return IORegistryEntryGetRegistryEntryID(service, &entry) == KERN_SUCCESS ? entry : UINT64_MAX;
}
static unsigned macMatch(unsigned long long entry) {
    return IOServiceGetMatchingService(kIOMainPortDefault, IORegistryEntryIDMatching(entry));
}
static void *macDevice(unsigned service) {
    if (!IOObjectConformsTo(service, "IOUSBHostDevice")) return NULL;
    IOUSBHostDevice *device = [[IOUSBHostDevice alloc] initWithIOService:service options:IOUSBHostObjectInitOptionsNone
        queue:nil error:NULL interestHandler:nil];
    return STORE_OWNED(device);
}
static int macNumber(unsigned service) {
    if (!IOObjectConformsTo(service, "IOUSBHostInterface")) return -1;
    CFTypeRef property = IORegistryEntryCreateCFProperty(service, CFSTR("bInterfaceNumber"), NULL, 0);
    int actual = -1;
    if (property) {
        if (CFGetTypeID(property) != CFNumberGetTypeID() ||
            !CFNumberGetValue(property, kCFNumberIntType, &actual)) actual = -1;
        CFRelease(property);
    }
    return actual;
}
static void *macInterface(unsigned service) {
    IOUSBHostInterface *interface = [[IOUSBHostInterface alloc] initWithIOService:service
        options:IOUSBHostObjectInitOptionsNone queue:nil error:NULL interestHandler:nil];
    return STORE_OWNED(interface);
}
#include "UsbRegistryPolicy.generated.h"

static bool usbDropInterface(void *claim) {
    [(__bridge IOUSBHostInterface *)claim destroy];
    CFRelease(claim);
    return true;
}
static void usbEndHost(void *owner, void *primary) {
    (void)primary;
    [(__bridge IOUSBHostDevice *)owner destroy];
    CFRelease(owner);
}
static void *usbGetPipe(void *claim, int endpoint, int *kind) {
    IOUSBHostPipe *pipe = [(__bridge IOUSBHostInterface *)claim copyPipeWithAddress:endpoint error:NULL];
    if (pipe) *kind = pipe.descriptors->descriptor.bmAttributes & 3;
    return STORE_OWNED(pipe);
}
static void usbDropPipe(void *pipe) { CFRelease(pipe); }
static int usbNoAccess(void) { return -EACCES; }
static int usbNoEndpoint(void) { return -ENOENT; }
static int usbInvalid(void) { return -EINVAL; }
static int usbIOError(void) { return -EIO; }

static int failure(IOReturn status) {
    switch (status) {
    case kIOReturnTimeout: case kIOUSBTransactionTimeout: return -ETIMEDOUT;
    case kIOReturnNoDevice: case kIOReturnNotAttached: return -ENODEV;
    case kIOReturnNotPermitted: return -EACCES;
    case kIOUSBPipeStalled: return -EPIPE;
    case kIOReturnBadArgument: return -EINVAL;
    default: return -EIO;
    }
}

static long long usbRequest(void *owner, void *primary, void *target, int type, int request, int value, int index,
                            unsigned char *data, int length, int timeout) {
    (void)primary; (void)target;
    IOUSBHostDevice *device = (__bridge IOUSBHostDevice *)owner;
    IOUSBDeviceRequest setup = {.bmRequestType = type, .bRequest = request, .wValue = value, .wIndex = index, .wLength = length};
    NSMutableData *buffer = [NSMutableData dataWithBytesNoCopy:data length:length freeWhenDone:NO];
    NSUInteger count = 0;
    NSError *error = nil;
    if (![device sendDeviceRequest:setup data:buffer bytesTransferred:&count completionTimeout:timeout / 1000.0 error:&error])
        return failure((IOReturn)error.code);
    return (long long)count;
}

/* IOUSBHost requires a zero device timeout on interrupt pipes. Keep the
 * transfer buffer alive in the completion block if the caller times out. */
static int timedInterrupt(IOUSBHostPipe *pipe, bool input, unsigned char *data, int length, int timeout) {
    NSMutableData *buffer = [NSMutableData dataWithLength:length];
    if (!input) memcpy(buffer.mutableBytes, data, length);
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block int result = -EIO;
    NSError *error = nil;
    BOOL queued = [pipe enqueueIORequestWithData:buffer completionTimeout:0 error:&error
        completionHandler:^(IOReturn status, NSUInteger count) {
            result = status ? failure(status) : count <= buffer.length ? (int)count : -EIO;
            dispatch_semaphore_signal(done);
        }];
    if (!queued) result = failure((IOReturn)error.code);
    else if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, (int64_t)timeout * NSEC_PER_MSEC))) {
        [pipe abortWithOption:IOUSBHostAbortOptionAsynchronous error:NULL];
#if !__has_feature(objc_arc)
        dispatch_release(done);
#endif
        return -ETIMEDOUT;
    } else if (input && result > 0) memcpy(data, buffer.bytes, (size_t)result);
#if !__has_feature(objc_arc)
    dispatch_release(done);
#endif
    return result;
}

static long long usbSend(void *owner, void *primary, void *target, int endpoint, bool input, bool interrupt,
                         unsigned char *data, int length, int timeout) {
    (void)owner; (void)primary; (void)endpoint;
    IOUSBHostPipe *pipe = (__bridge IOUSBHostPipe *)target;
    if (interrupt) return timedInterrupt(pipe, input, data, length, timeout);
    NSError *error = nil;
    NSUInteger count = 0;
    NSMutableData *buffer = [NSMutableData dataWithBytesNoCopy:data length:length freeWhenDone:NO];
    BOOL ok = [pipe sendIORequestWithData:buffer bytesTransferred:&count completionTimeout:timeout / 1000.0 error:&error];
    return ok ? (long long)count : failure((IOReturn)error.code);
}
#include "../Native/HostPolicy.generated.h"

int btrcUSBHostAvailable(void) { return 1; }
char *btrcUSBHostFind(int vendor, int product) {
    @autoreleasepool { return macUsbFind(vendor, product); }
}
long long btrcUSBHostOpen(const char *location) {
    @autoreleasepool {
        void *device = macUsbOpen(location);
        UsbHostState *host = device ? usbOwn(device, device, false) : NULL;
        return host ? (long long)(intptr_t)host : -1;
    }
}
void btrcUSBHostClose(long long handle) {
    @autoreleasepool { usbClose((UsbHostState *)(intptr_t)handle); }
}
int btrcUSBHostClaim(long long handle, int number) {
    @autoreleasepool { return usbClaim((UsbHostState *)(intptr_t)handle, number); }
}
int btrcUSBHostUnclaim(long long handle, int number) {
    @autoreleasepool { return usbUnclaim((UsbHostState *)(intptr_t)handle, number); }
}
int btrcUSBHostControl(long long handle, int type, int request, int value, int index,
                       unsigned char *data, int length, int timeout) {
    @autoreleasepool {
        return usbControl((UsbHostState *)(intptr_t)handle, type, request, value, index, data, length, timeout);
    }
}
int btrcUSBHostTransfer(long long handle, int endpoint, unsigned char *data, int length, int timeout) {
    @autoreleasepool { return usbTransfer((UsbHostState *)(intptr_t)handle, endpoint, data, length, timeout); }
}
