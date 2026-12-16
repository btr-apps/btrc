#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif

#import "AppKitTelemetry.h"
#include "../DriverKeys.h"

#import <AppKit/AppKit.h>
#import <Carbon/Carbon.h>
#import <IOKit/hidsystem/IOLLEvent.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import <dispatch/dispatch.h>
#import <objc/runtime.h>

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <float.h>
#include <limits.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/mach_vm.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <xlocale.h>

#include "../Shim/ShimTelemetryIO.h"
#include "../../../../runtime/gpu/gpu_telemetry_bridge.h"

#if __has_feature(objc_arc)
#define BTRC_TEL_LOCAL __attribute__((objc_precise_lifetime))
#define BTRC_TEL_RETAIN(obj) (obj)
#define BTRC_TEL_RELEASE(obj) ((void)(obj))
static void* btrcTelHold(id object) {
	return object != nil ? (void*)CFBridgingRetain(object) : NULL;
}
#else
#define BTRC_TEL_LOCAL
#define BTRC_TEL_RETAIN(obj) [(obj) retain]
#define BTRC_TEL_RELEASE(obj) do { if ((obj) != nil) { [(obj) release]; } } while (0)
static void* btrcTelHold(id object) {
	return object != nil ? (void*)[object retain] : NULL;
}
#endif

static void btrcTelUnhold(void* object) {
	if (object != NULL) {
		CFRelease((CFTypeRef)object);
	}
}

#define BTRC_TEL_MAX_STACK_FRAMES (sizeof(((BtrcShimHitchSample*)0)->frames) / sizeof(BtrcShimStackLine))

/* ------------------------------------------------------------------ */
/* Monotonic clock & growable JSON writer                              */
/* ------------------------------------------------------------------ */

/* NSString can contain a NUL. Emit it as a JSON escape and keep the
 * rest of the label. Never publish a partial string on encoding failure. */
static void btrcInspectString(BtrcJsonBuf* buf, void* object) {
	NSString* text = (__bridge NSString*)object;
	NSUInteger length = [text lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
	const char* utf8 = text.UTF8String;
	if ((utf8 == NULL || length == 0) && text.length != 0) {
		buf->failed = true;
		return;
	}
	btrcJsonAppendEscapedBytes(buf, utf8, length);
}

static void btrcJsonAppendDouble(BtrcJsonBuf* buf, double value) {
	/* JSON always uses a decimal point, regardless of the host locale.
	 * Allow a sign, DBL_MAX_10_EXP + 1 digits, a point, four digits and NUL. */
	char bytes[DBL_MAX_10_EXP + 8];
	int length = snprintf_l(bytes, sizeof(bytes), LC_C_LOCALE, "%.4f", isfinite(value) ? value : 0.0);
	if (length < 0 || (size_t)length >= sizeof(bytes)) {
		buf->failed = true;
		return;
	}
	btrcJsonAppendRaw(buf, bytes, (size_t)length);
}

static uint64_t btrcTelStripPtrAuth(uint64_t address);
static bool btrcTelReadFrame(uint64_t address, uint64_t* pair);

#include "AppKitTelemetryPolicy.generated.h"

static uint64_t telNativeNow(void) {
#if defined(CLOCK_MONOTONIC_RAW)
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts) == 0) {
		return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
	}
#endif
	mach_timebase_info_data_t info = {0};
	mach_timebase_info(&info);
	return btrcTelMachTime(mach_absolute_time(), info.numer, info.denom);
}

/* The public handle stays opaque. Both hosts transfer ownership of the
 * original byte buffer to the same btrc record without copying the text. */
static BtrcTelemetryBuffer* btrcJsonIntoBuffer(BtrcJsonBuf* buf) {
	return (BtrcTelemetryBuffer*)telemetryOwnJson(buf);
}

const char* btrcTelemetryBufferText(const BtrcTelemetryBuffer* buffer) {
	return btrcShimTelemetryBufferText((const BtrcShimTelemetryBuffer*)buffer);
}

void btrcTelemetryBufferRelease(BtrcTelemetryBuffer* buffer) {
	btrcShimTelemetryBufferRelease((BtrcShimTelemetryBuffer*)buffer);
}

/* ------------------------------------------------------------------ */
/* Shared Metal telemetry hook table (discovered via ObjC bridge)      */
/* ------------------------------------------------------------------ */

typedef struct BtrcMetalTelemetryHooks {
	const atomic_int* active;
	void (*recordNextDrawable)(uint64_t waitNs, int retried);
	void (*recordPresent)(double presentedTimeSec);
	void (*recordGpuExec)(double gpuExecMs, int hadError);
	void (*recordAllocatedBytes)(uint64_t bytes);
} BtrcMetalTelemetryHooks;

typedef struct BtrcTelemetryState {
	pthread_mutex_t lock;
	pthread_cond_t stopCond;
	pthread_cond_t sampleDoneCond;
	pthread_t watchdogThread;
	BtrcTelService service;
	atomic_int active;
	atomic_uint_fast64_t gpuAllocatedBytes;
	atomic_uint_fast64_t inputEventsReceived;
	thread_port_t mainMachThread;
	void* inputMonitorToken;
} BtrcTelemetryState;

static BtrcTelemetryState gTel = {
	.lock = PTHREAD_MUTEX_INITIALIZER,
	.stopCond = PTHREAD_COND_INITIALIZER,
	.sampleDoneCond = PTHREAD_COND_INITIALIZER,
};

static double btrcTelDisplayRate(CGDirectDisplayID display) {
	CGDisplayModeRef mode = CGDisplayCopyDisplayMode(display);
	if (mode == NULL) { return 0.0; }
	double hz = CGDisplayModeGetRefreshRate(mode);
	CGDisplayModeRelease(mode);
	return btrcShimReportedHz(hz) ? hz : 0.0;
}

static bool telNativeMainThread(void) { return [NSThread isMainThread]; }

static double telNativeDisplayHz(void) {
	if (telNativeMainThread()) {
		@autoreleasepool {
			NSScreen* screen = NSApp.keyWindow.screen;
			if (screen == nil) {
				for (NSWindow* win in NSApp.windows) {
					if (win.contentView != nil && win.screen != nil) { screen = win.screen; break; }
				}
			}
			if (screen == nil) { screen = NSScreen.mainScreen; }
			if (@available(macOS 12.0, *)) {
				NSInteger fps = screen.maximumFramesPerSecond;
				if (fps > 0) { return (double)fps; }
			}
			NSNumber* number = screen.deviceDescription[@"NSScreenNumber"];
			if (number != nil) {
				double hz = btrcTelDisplayRate(number.unsignedIntValue);
				if (hz > 0.0) { return hz; }
			}
		}
	}
	return btrcTelDisplayRate(CGMainDisplayID());
}

static BtrcTelService* telNativeLock(void) {
	pthread_mutex_lock(&gTel.lock);
	return &gTel.service;
}

static void telNativeUnlock(void) { pthread_mutex_unlock(&gTel.lock); }
static bool telNativeActive(void) { return atomic_load_explicit(&gTel.active, memory_order_relaxed) != 0; }

static void btrcTelMetalRecordAllocatedBytes(uint64_t bytes) {
	atomic_store_explicit(&gTel.gpuAllocatedBytes, bytes, memory_order_relaxed);
}

static const BtrcMetalTelemetryHooks kBtrcMetalTelemetryHooks = {
	.active = &gTel.active,
	.recordNextDrawable = btrcTelMetalRecordNextDrawable,
	.recordPresent = btrcTelMetalRecordPresent,
	.recordGpuExec = btrcTelMetalRecordGpuExec,
	.recordAllocatedBytes = btrcTelMetalRecordAllocatedBytes,
};

static const BtrcGpuTelemetryHooks kAppKitGpuTelemetryHooks = {
	.record_acquire = btrcTelGpuBridgeAcquire,
	.record_present = btrcTelGpuBridgePresent,
	.record_execution = btrcTelGpuBridgeExecution,
	.record_error = btrcTelGpuBridgeError,
	.record_memory = btrcTelMetalRecordAllocatedBytes,
};

@interface BtrcTelemetryMetalBridge : NSObject
+ (NSValue*)btrcMetalHookTableValue;
@end

@implementation BtrcTelemetryMetalBridge
+ (NSValue*)btrcMetalHookTableValue {
	return [NSValue valueWithPointer:&kBtrcMetalTelemetryHooks];
}
@end

/* ------------------------------------------------------------------ */
/* Main-thread stack sampler (Mach suspend -> frame walk -> resume)    */
/* ------------------------------------------------------------------ */

static uint64_t btrcTelStripPtrAuth(uint64_t addr) {
#if defined(__arm64__) || defined(__aarch64__)
	/* Strip arm64e PAC signature bits if present while keeping canonical VA. */
	if ((addr >> 48) != 0ULL) {
		return addr & 0x00007FFFFFFFFFFFULL;
	}
#endif
	return addr;
}

static bool btrcTelReadFrame(uint64_t address, uint64_t* pair) {
	mach_vm_size_t copied = 0;
	mach_vm_size_t bytes = 2u * sizeof(*pair);
	return mach_vm_read_overwrite(mach_task_self(), address, bytes,
		(mach_vm_address_t)pair, &copied) == KERN_SUCCESS && copied == bytes;
}

static size_t btrcTelSampleThreadPcs(thread_port_t thread, uint64_t* pcs, size_t maxFrames) {
	if (thread == MACH_PORT_NULL || pcs == NULL || maxFrames == 0u) {
		return 0u;
	}
	if (thread_suspend(thread) != KERN_SUCCESS) {
		return 0u;
	}
	size_t count = 0u;
	uint64_t pc = 0ULL;
	uint64_t fp = 0ULL;
	uint64_t lr = 0ULL;
	bool haveState = false;

#if defined(__arm64__) || defined(__aarch64__)
	arm_thread_state64_t state;
	mach_msg_type_number_t stateCount = ARM_THREAD_STATE64_COUNT;
	if (thread_get_state(thread, ARM_THREAD_STATE64, (thread_state_t)&state, &stateCount) == KERN_SUCCESS) {
		pc = btrcTelStripPtrAuth((uint64_t)arm_thread_state64_get_pc(state));
		fp = btrcTelStripPtrAuth((uint64_t)arm_thread_state64_get_fp(state));
		lr = btrcTelStripPtrAuth((uint64_t)arm_thread_state64_get_lr(state));
		haveState = true;
	}
#elif defined(__x86_64__)
	x86_thread_state64_t state;
	mach_msg_type_number_t stateCount = x86_THREAD_STATE64_COUNT;
	if (thread_get_state(thread, x86_THREAD_STATE64, (thread_state_t)&state, &stateCount) == KERN_SUCCESS) {
		pc = (uint64_t)state.__rip;
		fp = (uint64_t)state.__rbp;
		haveState = true;
	}
#endif

	if (haveState) { count = btrcTelWalkFrames(pc, fp, lr, pcs, maxFrames); }
	thread_resume(thread);
	return count;
}

static size_t btrcTelCaptureSelfPcs(uint64_t* pcs, size_t maxFrames) {
	if (pcs == NULL || maxFrames == 0u) {
		return 0u;
	}
	size_t limit = maxFrames < BTRC_TEL_MAX_STACK_FRAMES ? maxFrames : BTRC_TEL_MAX_STACK_FRAMES;
	size_t count = 0u;
	@autoreleasepool {
		NSArray<NSNumber*>* addrs = [NSThread callStackReturnAddresses];
		for (NSNumber* num in addrs) {
			if (count >= limit) {
				break;
			}
			uint64_t pc = btrcTelStripPtrAuth((uint64_t)[num unsignedLongLongValue]);
			if (pc != 0ULL) {
				pcs[count++] = pc;
			}
		}
	}
	if (count == 0u) {
		uint64_t ret = btrcTelStripPtrAuth((uint64_t)(uintptr_t)__builtin_return_address(0));
		if (ret != 0ULL) {
			pcs[count++] = ret;
		}
	}
	return count;
}

static size_t telNativeCollect(bool current, uintptr_t generation, uint64_t* pcs, size_t limit) {
	if (current) { return btrcTelCaptureSelfPcs(pcs, limit); }

	/* A snapshot can overlap shutdown. Hold a separate send right while
	   sampling so releasing the service's right cannot retarget the sample. */
	BtrcTelService* service = telNativeLock();
	thread_port_t target = gTel.mainMachThread;
	bool retained = service->running && service->generation == generation && target != MACH_PORT_NULL &&
		mach_port_mod_refs(mach_task_self(), target, MACH_PORT_RIGHT_SEND, 1) == KERN_SUCCESS;
	telNativeUnlock();
	if (!retained) { return 0; }
	size_t count = btrcTelSampleThreadPcs(target, pcs, limit);
	mach_port_deallocate(mach_task_self(), target);
	return count;
}

static void telNativeFormatPc(uintptr_t pc, char* text, size_t capacity) {
	Dl_info info = {0};
	if (dladdr((const void*)pc, &info) != 0) {
		telemetryResolvedPc(text, capacity, pc, (uintptr_t)info.dli_saddr, info.dli_sname, info.dli_fname);
	} else {
		telemetryLocation(text, capacity, NULL, pc, NULL);
	}
}

static void telNativePost(uintptr_t sequence) {
	dispatch_async(dispatch_get_main_queue(), ^{ btrcTelAcknowledge(sequence); });
}

static struct timespec btrcTelDeadline(unsigned int ms) {
	struct timespec ts;
	clock_gettime(CLOCK_REALTIME, &ts);
	ts.tv_nsec += (long)ms * 1000000L;
	ts.tv_sec += ts.tv_nsec / 1000000000L;
	ts.tv_nsec %= 1000000000L;
	return ts;
}

static void telNativeTick(unsigned int ms) {
	struct timespec deadline = btrcTelDeadline(ms);
	pthread_cond_timedwait(&gTel.stopCond, &gTel.lock, &deadline);
}

static void telNativeWaitForSamples(unsigned int ms) {
	struct timespec deadline = btrcTelDeadline(ms);
	while (gTel.service.watch.sampling > 0) {
		if (pthread_cond_timedwait(&gTel.sampleDoneCond, &gTel.lock, &deadline) != 0) { break; }
	}
}

static void telNativeSampleDone(void) { pthread_cond_broadcast(&gTel.sampleDoneCond); }

static void* btrcTelWatchdogMain(void* unused) {
	(void)unused;
	btrcTelWatchdog();
	return NULL;
}

static void btrcTelInstallInputCounterOnMain(void) {
	if (![NSThread isMainThread]) {
		return;
	}
	if (gTel.inputMonitorToken != NULL) {
		return;
	}
	NSEventMask mask = NSEventMaskMouseMoved | NSEventMaskLeftMouseDown | NSEventMaskLeftMouseUp |
		NSEventMaskLeftMouseDragged | NSEventMaskRightMouseDown | NSEventMaskRightMouseUp |
		NSEventMaskRightMouseDragged | NSEventMaskOtherMouseDown | NSEventMaskOtherMouseUp |
		NSEventMaskOtherMouseDragged | NSEventMaskScrollWheel | NSEventMaskMagnify |
		NSEventMaskGesture | NSEventMaskKeyDown | NSEventMaskKeyUp;
	id token = [NSEvent addLocalMonitorForEventsMatchingMask:mask handler:^NSEvent*(NSEvent* event) {
		if (telNativeActive()) { atomic_fetch_add_explicit(&gTel.inputEventsReceived, 1ULL, memory_order_relaxed); }
		return event;
	}];
	gTel.inputMonitorToken = btrcTelHold(token);
}

static void btrcTelRemoveInputCounterOnMain(void) {
	if (![NSThread isMainThread]) {
		return;
	}
	if (gTel.inputMonitorToken != NULL) {
		id token = (__bridge id)gTel.inputMonitorToken;
		[NSEvent removeMonitor:token];
		btrcTelUnhold(gTel.inputMonitorToken);
		gTel.inputMonitorToken = NULL;
	}
}

/* Launch and interrupt run under the service lock. Joining and removing
   the event monitor must leave the main thread free to acknowledge pings. */
static bool telNativeLaunch(uintptr_t generation) {
	(void)[BtrcTelemetryMetalBridge btrcMetalHookTableValue];
	if (pthread_create(&gTel.watchdogThread, NULL, btrcTelWatchdogMain, NULL) != 0) { return false; }
	if (telNativeMainThread()) {
		gTel.mainMachThread = mach_thread_self();
		btrcTelInstallInputCounterOnMain();
	} else {
		dispatch_async(dispatch_get_main_queue(), ^{
			double hz = telNativeDisplayHz();
			BtrcTelService* service = telNativeLock();
			if (service->running && service->generation == generation && gTel.mainMachThread == MACH_PORT_NULL) {
				gTel.mainMachThread = mach_thread_self();
				btrcShimSetHz(&service->metrics, hz);
				btrcTelInstallInputCounterOnMain();
			}
			telNativeUnlock();
		});
	}
	atomic_store_explicit(&gTel.active, 1, memory_order_release);
	btrcGpuTelemetryRegister(&kAppKitGpuTelemetryHooks);
	return true;
}

static void telNativeInterrupt(void) {
	btrcGpuTelemetryClear();
	atomic_store_explicit(&gTel.active, 0, memory_order_release);
	pthread_cond_broadcast(&gTel.stopCond);
}

static void telNativeJoin(void) {
	pthread_join(gTel.watchdogThread, NULL);
	telNativeLock();
	thread_port_t target = gTel.mainMachThread;
	gTel.mainMachThread = MACH_PORT_NULL;
	telNativeUnlock();
	if (target != MACH_PORT_NULL) { mach_port_deallocate(mach_task_self(), target); }
	if (telNativeMainThread()) {
		btrcTelRemoveInputCounterOnMain();
	} else {
		dispatch_async(dispatch_get_main_queue(), ^{
			if (!btrcTelemetryIsRunning()) { btrcTelRemoveInputCounterOnMain(); }
		});
	}
}

bool btrcTelemetryIsRunning(void) {
	return atomic_load_explicit(&gTel.active, memory_order_acquire) != 0;
}

static void telNativeResetInputs(void) {
	atomic_store_explicit(&gTel.inputEventsReceived, 0ULL, memory_order_relaxed);
}

void btrcTelemetryRecordInputEvent(uint64_t count) {
	if (count == 0ULL) {
		return;
	}
	atomic_fetch_add_explicit(&gTel.inputEventsReceived, count, memory_order_relaxed);
}

static void btrcTelQueryVm(BtrcShimHostMetrics* host) {
	task_vm_info_data_t vm = {0};
	mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
	if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &count) == KERN_SUCCESS) {
		host->physMb = btrcShimMegabytes(vm.phys_footprint);
		host->internalMb = btrcShimMegabytes(vm.internal);
		host->compressedMb = btrcShimMegabytes(vm.compressed);
	}
}

static void telNativeHostUsage(BtrcShimHostMetrics* host) {
	btrcTelQueryVm(host);
	struct rusage usage;
	if (getrusage(RUSAGE_SELF, &usage) == 0) {
		host->cpuUserMs = btrcTelCpuMs(usage.ru_utime.tv_sec, usage.ru_utime.tv_usec);
		host->cpuSysMs = btrcTelCpuMs(usage.ru_stime.tv_sec, usage.ru_stime.tv_usec);
	}
}

BtrcTelemetryBuffer* btrcTelemetrySnapshotJson(void) {
	return (BtrcTelemetryBuffer*)btrcTelSnapshotJson();
}

uint64_t btrcTelemetryInputEventsReceived(void) {
	return atomic_load_explicit(&gTel.inputEventsReceived, memory_order_relaxed);
}

double btrcTelemetryPhysFootprintMb(void) {
	BtrcShimHostMetrics host = {0};
	btrcTelQueryVm(&host);
	return host.physMb;
}

static uint64_t telNativeGpuBytes(void) {
	return atomic_load_explicit(&gTel.gpuAllocatedBytes, memory_order_relaxed);
}

int btrcTelemetryProcessId(void) {
	return (int)getpid();
}

/* ------------------------------------------------------------------ */
/* Driver-only NSEvent local monitor registry & synthetic event types  */
/* ------------------------------------------------------------------ */

typedef NSEvent* (^BtrcMonitorBlock)(NSEvent*);

static BtrcTelMonitors gMonitors;
static bool gMonitorHookInstalled = false;

static id btrcOrigAddLocalMonitor(id self, SEL _cmd, NSEventMask mask, BtrcMonitorBlock block);
static void btrcOrigRemoveMonitor(id self, SEL _cmd, id monitor);

typedef id (*BtrcAddLocalMonitorImp)(id, SEL, NSEventMask, BtrcMonitorBlock);
typedef void (*BtrcRemoveMonitorImp)(id, SEL, id);

static BtrcAddLocalMonitorImp gOrigAddMonitor = NULL;
static BtrcRemoveMonitorImp gOrigRemoveMonitor = NULL;

static id btrcOrigAddLocalMonitor(id self, SEL _cmd, NSEventMask mask, BtrcMonitorBlock block) {
	id token = gOrigAddMonitor(self, _cmd, mask, block);
	if (token != nil && block != nil && [NSThread isMainThread]) {
		BtrcMonitorBlock copied = [block copy];
		btrcTelAddMonitor(&gMonitors, (__bridge void*)token, mask, btrcTelHold(copied));
		BTRC_TEL_RELEASE(copied);
	}
	return token;
}

static void btrcOrigRemoveMonitor(id self, SEL _cmd, id monitor) {
	if (monitor != nil && [NSThread isMainThread]) {
		btrcTelRemoveMonitor(&gMonitors, (__bridge void*)monitor);
	}
	gOrigRemoveMonitor(self, _cmd, monitor);
}

static void btrcDriverInstallMonitorHook(void) {
	if (gMonitorHookInstalled) {
		return;
	}
	Class meta = object_getClass([NSEvent class]);
	Method addMethod = class_getInstanceMethod(meta, @selector(addLocalMonitorForEventsMatchingMask:handler:));
	Method removeMethod = class_getInstanceMethod(meta, @selector(removeMonitor:));
	if (addMethod != NULL && removeMethod != NULL) {
		gOrigAddMonitor = (BtrcAddLocalMonitorImp)method_getImplementation(addMethod);
		gOrigRemoveMonitor = (BtrcRemoveMonitorImp)method_getImplementation(removeMethod);
		method_setImplementation(addMethod, (IMP)btrcOrigAddLocalMonitor);
		method_setImplementation(removeMethod, (IMP)btrcOrigRemoveMonitor);
		gMonitorHookInstalled = true;
	}
}

static bool btrcDispatchThroughLocalMonitors(id eventObj, NSEventMask eventBit) {
	if (![NSThread isMainThread] || eventObj == nil || gMonitors.count == 0u) { return false; }

	size_t end = gMonitors.count;
	gMonitors.depth++;
	NSEvent* current = (NSEvent*)eventObj;
	@try {
		for (size_t i = 0u; i < end && current != nil; i++) {
			void* handler = btrcTelMonitorAt(&gMonitors, i, eventBit, gTel.inputMonitorToken);
			if (handler == NULL) { continue; }
			/* A handler may unregister itself during the call. */
			BTRC_TEL_LOCAL BtrcMonitorBlock block = BTRC_TEL_RETAIN((__bridge BtrcMonitorBlock)handler);
			current = block(current);
			BTRC_TEL_RELEASE(block);
		}
	} @finally {
		gMonitors.depth--;
		btrcTelCompactMonitors(&gMonitors);
	}
	return current == nil;
}

@interface BtrcDriverTouch : NSObject
@property (nonatomic, assign) NSTouchType type;
@property (nonatomic, retain) NSNumber* identity;
@property (nonatomic, assign) NSTouchPhase phase;
@property (nonatomic, assign) NSPoint normalizedPosition;
@property (nonatomic, assign) NSSize deviceSize;
@end

@implementation BtrcDriverTouch
#if !__has_feature(objc_arc)
- (void)dealloc {
	[_identity release];
	_identity = nil;
	[super dealloc];
}
#endif
@end

@interface BtrcDriverEvent : NSObject
@property (nonatomic, assign) NSEventType type;
@property (nonatomic, assign) NSWindow* window;
@property (nonatomic, assign) NSPoint locationInWindow;
@property (nonatomic, assign) NSEventModifierFlags modifierFlags;
@property (nonatomic, assign) NSTimeInterval timestamp;
@property (nonatomic, assign) NSInteger buttonNumber;
@property (nonatomic, assign) NSInteger clickCount;
@property (nonatomic, assign) CGFloat scrollingDeltaX;
@property (nonatomic, assign) CGFloat scrollingDeltaY;
@property (nonatomic, assign) BOOL hasPreciseScrollingDeltas;
@property (nonatomic, assign) NSEventPhase phase;
@property (nonatomic, assign) NSEventPhase momentumPhase;
@property (nonatomic, assign) CGFloat magnification;
@property (nonatomic, assign) unsigned short keyCode;
@property (nonatomic, assign) BOOL isARepeat;
@property (nonatomic, retain) NSSet* syntheticTouches;
- (NSTrackingArea*)trackingArea;
- (NSSet*)touchesMatchingPhase:(NSTouchPhase)phase inView:(NSView*)view;
@end

@implementation BtrcDriverEvent
#if !__has_feature(objc_arc)
- (void)dealloc {
	[_syntheticTouches release];
	_syntheticTouches = nil;
	[super dealloc];
}
#endif
- (NSTrackingArea*)trackingArea {
	return nil;
}
- (NSSet*)touchesMatchingPhase:(NSTouchPhase)phase inView:(NSView*)view {
	(void)phase;
	(void)view;
	return self.syntheticTouches != nil ? self.syntheticTouches : [NSSet set];
}
@end

/* ------------------------------------------------------------------ */
/* Window selection, coordinate mapping & view tree inspection         */
/* ------------------------------------------------------------------ */

static bool btrcDriverAppWindow(NSWindow* win) {
	if (win.contentView == nil) { return false; }
	NSString* cls = NSStringFromClass([win class]);
	return ![cls hasPrefix:@"_"] && ![cls hasPrefix:@"NSStatusBar"] &&
		![cls hasPrefix:@"NSToolTip"] && ![cls hasPrefix:@"NSCarbonMenu"];
}

static NSWindow* btrcDriverWindowAt(int windowIndex) {
	if (![NSThread isMainThread]) { return nil; }
	NSWindow* first = nil;
	int index = 0;
	for (NSWindow* win in [NSApp windows]) {
		if (!btrcDriverAppWindow(win)) { continue; }
		if (first == nil) { first = win; }
		if (index++ == windowIndex) { return win; }
	}
	return first;
}

static NSWindow* btrcDriverInputWindow(int index) {
	NSWindow* win = btrcDriverWindowAt(index);
	if (win != nil) { btrcTelemetryRecordInputEvent(1ULL); }
	return win;
}

static NSPoint btrcDriverTopLeftToWindowPoint(NSWindow* win, double x, double y) {
	NSView* content = win.contentView;
	if (content == nil) {
		return NSMakePoint((CGFloat)x, (CGFloat)y);
	}
	NSRect bounds = content.bounds;
	CGFloat cx = bounds.origin.x + (CGFloat)x;
	CGFloat cy = btrcTelWindowY(y, bounds.origin.y, bounds.size.height, content.isFlipped);
	return [content convertPoint:NSMakePoint(cx, cy) toView:nil];
}

static NSView* btrcDriverHitTestContent(NSWindow* win, NSPoint winLoc) {
	NSView* content = win.contentView;
	if (content == nil) {
		return nil;
	}
	NSView* superview = content.superview;
	NSPoint hitPt = superview != nil ? [superview convertPoint:winLoc fromView:nil] : winLoc;
	return [content hitTest:hitPt];
}

static NSEventModifierFlags btrcDriverModifierFlags(unsigned int modifiers) {
	NSEventModifierFlags flags = 0;
	if ((modifiers & 1u) != 0u) {
		flags |= NSEventModifierFlagShift;
	}
	if ((modifiers & 2u) != 0u) {
		flags |= NSEventModifierFlagControl;
	}
	if ((modifiers & 4u) != 0u) {
		flags |= NSEventModifierFlagOption;
	}
	if ((modifiers & 8u) != 0u) {
		flags |= NSEventModifierFlagCommand;
	}
	return flags;
}

static NSEventPhase btrcDriverEventPhase(int phase) {
	switch (phase) {
	case 1: return NSEventPhaseBegan;
	case 2: return NSEventPhaseChanged;
	case 3: return NSEventPhaseEnded;
	case 4: return NSEventPhaseCancelled;
	case 5: return NSEventPhaseMayBegin;
	case 6: return NSEventPhaseStationary;
	default: return NSEventPhaseNone;
	}
}

static NSTouchPhase btrcDriverTouchPhase(int touchPhase) {
	switch (touchPhase) {
	case 0: return NSTouchPhaseBegan;
	case 1: return NSTouchPhaseMoved;
	case 2: return NSTouchPhaseStationary;
	case 3: return NSTouchPhaseEnded;
	default: return NSTouchPhaseCancelled;
	}
}

static void* btrcTelOptionalString(NSString* text) {
	return text.length > 0 ? (__bridge void*)text : NULL;
}

static void btrcInspectViewRecursive(BtrcJsonBuf* j, NSView* view, NSView* content, int depth) {
	if (view == nil || depth > 32) {
		/* The caller has begun an array element. Reject this snapshot
		 * as a whole instead of emitting a missing child or a stray comma. */
		j->failed = true;
		return;
	}
	NSRect r = [view convertRect:view.bounds toView:content];
	NSRect cb = content.bounds;
	BtrcTelView item = {
		.role = "view",
		.x = r.origin.x,
		.y = r.origin.y,
		.width = r.size.width,
		.height = r.size.height,
		.visible = !view.hiddenOrHasHiddenAncestor,
		.localVisible = !view.hidden,
	};
	bool secure = [view isKindOfClass:[NSSecureTextField class]];
	BTRC_TEL_LOCAL NSString* titleStr = nil;
	BTRC_TEL_LOCAL NSString* textStr = nil;
	BTRC_TEL_LOCAL NSString* valueStr = nil;
	if ([view isKindOfClass:[NSPopUpButton class]]) {
		item.role = "select";
		NSPopUpButton* pop = (NSPopUpButton*)view;
		titleStr = pop.titleOfSelectedItem;
		textStr = titleStr;
		item.hasEnabled = true;
		item.enabled = pop.enabled;
		item.hasNumber = true;
		item.number = (double)pop.indexOfSelectedItem;
	} else if ([view isKindOfClass:[NSSwitch class]]) {
		item.role = "switch";
		NSSwitch* sw = (NSSwitch*)view;
		item.hasEnabled = true;
		item.enabled = sw.enabled;
		valueStr = (sw.state == NSControlStateValueOn) ? @"on" : @"off";
	} else if ([view isKindOfClass:[NSSegmentedControl class]]) {
		item.role = "radiogroup";
		NSSegmentedControl* seg = (NSSegmentedControl*)view;
		item.hasEnabled = true;
		item.enabled = seg.enabled;
		item.hasNumber = true;
		item.number = (double)seg.selectedSegment;
		if (seg.selectedSegment >= 0 && seg.selectedSegment < seg.segmentCount) {
			titleStr = [seg labelForSegment:seg.selectedSegment];
			textStr = titleStr;
		}
	} else if ([view isKindOfClass:[NSButton class]]) {
		item.role = "button";
		NSButton* btn = (NSButton*)view;
		titleStr = btn.title;
		textStr = btn.title;
		item.hasEnabled = true;
		item.enabled = btn.enabled;
		valueStr = (btn.state == NSControlStateValueOn) ? @"on" : @"off";
	} else if ([view isKindOfClass:[NSSlider class]]) {
		item.role = "slider";
		NSSlider* sl = (NSSlider*)view;
		item.hasEnabled = true;
		item.enabled = sl.enabled;
		item.hasNumber = true;
		item.number = sl.doubleValue;
		valueStr = [NSString stringWithFormat:@"%.4f", sl.doubleValue];
	} else if ([view isKindOfClass:[NSTextField class]]) {
		NSTextField* tf = (NSTextField*)view;
		item.role = tf.editable ? "text_field" : "label";
		titleStr = tf.placeholderString;
		/* Secure drafts stay in AppKit, including the field editor. */
		if (!secure) { textStr = tf.stringValue; valueStr = textStr; }
		item.hasEnabled = true;
		item.enabled = tf.enabled;
	} else if ([view isKindOfClass:[NSScrollView class]]) {
		item.role = "scroll_view";
	} else if ([view isKindOfClass:[NSStackView class]]) {
		item.role = "stack";
	} else if ([view isKindOfClass:[NSGridView class]]) {
		item.role = "grid";
	} else if ([view isKindOfClass:[NSBox class]]) {
		item.role = "panel";
	} else if ([view isKindOfClass:[NSImageView class]]) {
		item.role = "image_view";
	} else if ([view isKindOfClass:[NSProgressIndicator class]]) {
		item.role = "progress_indicator";
	} else if ([view isKindOfClass:[NSLevelIndicator class]]) {
		item.role = "level_indicator";
		NSLevelIndicator* li = (NSLevelIndicator*)view;
		item.hasNumber = true;
		item.number = li.doubleValue;
	} else if (view.layer != nil && [view.layer isKindOfClass:[CAMetalLayer class]]) {
		item.role = "gpu_view";
	} else if (view.subviews.count > 0u) {
		item.role = "container";
	}

	BTRC_TEL_LOCAL NSString* clsName = NSStringFromClass([view class]);
	BTRC_TEL_LOCAL NSString* accLabel = view.accessibilityLabel;
	BTRC_TEL_LOCAL NSString* tip = view.toolTip;
	item.className = (__bridge void*)clsName;
	item.title = btrcTelOptionalString(titleStr);
	item.text = btrcTelOptionalString(textStr);
	item.value = btrcTelOptionalString(valueStr);
	item.label = btrcTelOptionalString(accLabel);
	item.tip = btrcTelOptionalString(tip);
	btrcTelBeginView(j, &item, cb.origin.x, cb.origin.y, cb.size.height, content.isFlipped);
	if (secure) { btrcJsonAppendStr(j, "]}"); return; }
	NSArray<NSView*>* children = nil;
	if ([view isKindOfClass:[NSScrollView class]]) {
		NSView* doc = ((NSScrollView*)view).documentView;
		children = doc != nil ? @[doc] : @[];
	} else if ([view isKindOfClass:[NSBox class]]) {
		NSView* boxContent = ((NSBox*)view).contentView;
		children = boxContent != nil ? boxContent.subviews : @[];
	} else {
		children = view.subviews;
	}
	bool firstChild = true;
	for (NSView* child in children) {
		if ([child isKindOfClass:[NSScroller class]]) {
			continue;
		}
		if (!firstChild) {
			btrcJsonAppendRaw(j, ",", 1u);
		}
		firstChild = false;
		btrcInspectViewRecursive(j, child, content, depth + 1);
		if (j->failed) { return; }
	}
	btrcJsonAppendStr(j, "]}");
}

BtrcTelemetryBuffer* btrcDriverInspectWindowsJson(void) {
	@autoreleasepool {
		BtrcJsonBuf j;
		btrcJsonInit(&j, 2048u);
		btrcJsonAppendStr(&j, "[");
		NSUInteger i = 0u;
		for (NSWindow* win in [NSApp windows]) {
			if (j.failed) { break; }
			if (!btrcDriverAppWindow(win)) { continue; }
			NSView* content = win.contentView;
			NSRect bounds = content != nil ? content.bounds : NSZeroRect;
			BTRC_TEL_LOCAL NSString* title = win.title ?: @"";
			btrcTelBeginWindow(&j, i++, (__bridge void*)title, bounds.size.width, bounds.size.height,
				win.backingScaleFactor, win.visible, win.keyWindow);
			if (content != nil) {
				for (NSUInteger s = 0u; !j.failed && s < content.subviews.count; s++) {
					if (s > 0u) {
						btrcJsonAppendRaw(&j, ",", 1u);
					}
					btrcInspectViewRecursive(&j, content.subviews[s], content, 0);
				}
			}
			btrcJsonAppendStr(&j, "]}");
		}
		btrcJsonAppendStr(&j, "]");
		return btrcJsonIntoBuffer(&j);
	}
}

/* ------------------------------------------------------------------ */
/* Native AppKit event injection (pointer, scroll, magnify, touch, key)*/
/* ------------------------------------------------------------------ */

static NSInteger gDriverEventSeq = 1;

bool btrcDriverInjectPointer(
	int windowIndex,
	int action,
	int button,
	double x,
	double y,
	int clickCount,
	unsigned int modifiers,
	double timestampSec
) {
	@autoreleasepool {
		NSWindow* win = btrcDriverInputWindow(windowIndex);
		if (win == nil) { return false; }

		static const NSEventType types[3][4] = {
			{NSEventTypeMouseMoved, NSEventTypeLeftMouseDown, NSEventTypeLeftMouseUp, NSEventTypeLeftMouseDragged},
			{NSEventTypeMouseMoved, NSEventTypeRightMouseDown, NSEventTypeRightMouseUp, NSEventTypeRightMouseDragged},
			{NSEventTypeMouseMoved, NSEventTypeOtherMouseDown, NSEventTypeOtherMouseUp, NSEventTypeOtherMouseDragged},
		};
		BtrcTelPointer pointer = btrcTelPointer(action, button, clickCount);
		NSEventType evType = types[pointer.button][pointer.phase];
		NSEventMask evMask = NSEventMaskFromType(evType);

		NSPoint winLoc = btrcDriverTopLeftToWindowPoint(win, x, y);
		NSEventModifierFlags flags = btrcDriverModifierFlags(modifiers);
		NSTimeInterval ts = timestampSec > 0.0 ? timestampSec : CACurrentMediaTime();

		NSEvent* realEvent = [NSEvent mouseEventWithType:evType
			location:winLoc
			modifierFlags:flags
			timestamp:ts
			windowNumber:win.windowNumber
			context:nil
			eventNumber:gDriverEventSeq++
			clickCount:pointer.clicks
			pressure:pointer.pressure];

		id dispatchObj = realEvent;
		BtrcDriverEvent* fallback = nil;
		if (realEvent == nil || realEvent.window != win) {
			fallback = [[BtrcDriverEvent alloc] init];
			fallback.type = evType;
			fallback.window = win;
			fallback.locationInWindow = winLoc;
			fallback.modifierFlags = flags;
			fallback.timestamp = ts;
			fallback.buttonNumber = pointer.button;
			fallback.clickCount = pointer.clicks;
			dispatchObj = fallback;
		}

		bool consumed = btrcDispatchThroughLocalMonitors(dispatchObj, evMask);
		BTRC_TEL_RELEASE(fallback);
		if (consumed) {
			return true;
		}

		/* Native AppKit control fallback (safe in background/headless Accessory mode). */
		NSView* hit = btrcDriverHitTestContent(win, winLoc);
		NSView* cursor = hit;
		while (cursor != nil && cursor != win.contentView) {
			if ([cursor isKindOfClass:[NSButton class]] && ![cursor isKindOfClass:[NSPopUpButton class]]) {
				NSButton* btn = (NSButton*)cursor;
				if (action == 1 && button == 1 && btn.enabled) {
					[btn performClick:nil];
					return true;
				}
				return false;
			}
			if ([cursor isKindOfClass:[NSSlider class]]) {
				NSSlider* sl = (NSSlider*)cursor;
				if (pointer.phase != 0 && sl.enabled) {
					NSPoint local = [sl convertPoint:winLoc fromView:nil];
					[sl setDoubleValue:btrcTelSliderValue(local.x, sl.bounds.size.width, sl.minValue, sl.maxValue)];
					if (sl.target != nil && sl.action != NULL) {
						[NSApp sendAction:sl.action to:sl.target from:sl];
					}
					return true;
				}
				return false;
			}
			if ([cursor isKindOfClass:[NSTextField class]]) {
				NSTextField* tf = (NSTextField*)cursor;
				if (action == 1 && tf.editable && tf.enabled) {
					[win makeFirstResponder:tf];
					return true;
				}
				return false;
			}
			cursor = cursor.superview;
		}
		return false;
	}
}

bool btrcDriverInjectScroll(
	int windowIndex,
	double x,
	double y,
	double deltaX,
	double deltaY,
	bool precise,
	int phase,
	int momentumPhase,
	unsigned int modifiers,
	double timestampSec
) {
	@autoreleasepool {
		NSWindow* win = btrcDriverInputWindow(windowIndex);
		if (win == nil) { return false; }

		NSPoint winLoc = btrcDriverTopLeftToWindowPoint(win, x, y);
		BtrcDriverEvent* ev = [[BtrcDriverEvent alloc] init];
		ev.type = NSEventTypeScrollWheel;
		ev.window = win;
		ev.locationInWindow = winLoc;
		ev.modifierFlags = btrcDriverModifierFlags(modifiers);
		ev.timestamp = timestampSec > 0.0 ? timestampSec : CACurrentMediaTime();
		ev.scrollingDeltaX = (CGFloat)deltaX;
		ev.scrollingDeltaY = (CGFloat)deltaY;
		ev.hasPreciseScrollingDeltas = precise ? YES : NO;
		ev.phase = btrcDriverEventPhase(phase);
		ev.momentumPhase = btrcDriverEventPhase(momentumPhase);

		bool consumed = btrcDispatchThroughLocalMonitors(ev, NSEventMaskScrollWheel);
		BTRC_TEL_RELEASE(ev);
		if (consumed) {
			return true;
		}

		/* Native NSScrollView fallback when no onScroll monitor consumed the wheel event. */
		NSView* cursor = btrcDriverHitTestContent(win, winLoc);
		while (cursor != nil) {
			if ([cursor isKindOfClass:[NSScrollView class]]) {
				NSScrollView* sv = (NSScrollView*)cursor;
				NSClipView* clip = sv.contentView;
				NSView* doc = sv.documentView;
				if (clip != nil && doc != nil) {
					NSRect bounds = clip.bounds;
					NSSize size = doc.frame.size;
					[clip scrollToPoint:NSMakePoint(
						btrcTelScrollOrigin(bounds.origin.x, deltaX, size.width, bounds.size.width),
						btrcTelScrollOrigin(bounds.origin.y, deltaY, size.height, bounds.size.height))];
					[sv reflectScrolledClipView:clip];
					return true;
				}
				break;
			}
			cursor = cursor.superview;
		}
		return false;
	}
}

bool btrcDriverInjectMagnify(
	int windowIndex,
	double x,
	double y,
	double magnification,
	int phase,
	unsigned int modifiers,
	double timestampSec
) {
	@autoreleasepool {
		NSWindow* win = btrcDriverInputWindow(windowIndex);
		if (win == nil) { return false; }

		NSPoint winLoc = btrcDriverTopLeftToWindowPoint(win, x, y);
		BtrcDriverEvent* ev = [[BtrcDriverEvent alloc] init];
		ev.type = NSEventTypeMagnify;
		ev.window = win;
		ev.locationInWindow = winLoc;
		ev.modifierFlags = btrcDriverModifierFlags(modifiers);
		ev.timestamp = timestampSec > 0.0 ? timestampSec : CACurrentMediaTime();
		ev.magnification = (CGFloat)magnification;
		ev.phase = btrcDriverEventPhase(phase);

		bool consumed = btrcDispatchThroughLocalMonitors(ev, NSEventMaskMagnify);
		BTRC_TEL_RELEASE(ev);
		return consumed;
	}
}

bool btrcDriverInjectTwoFingerTouch(
	int windowIndex,
	double x,
	double y,
	int touchPhase,
	long long id1,
	double normX1,
	double normY1,
	long long id2,
	double normX2,
	double normY2,
	double surfaceWidth,
	double surfaceHeight,
	unsigned int modifiers,
	double timestampSec
) {
	@autoreleasepool {
		NSWindow* win = btrcDriverInputWindow(windowIndex);
		if (win == nil) { return false; }

		NSTouchPhase nsPhase = btrcDriverTouchPhase(touchPhase);
		NSSize view = win.contentView.bounds.size;
		BtrcTelTouch touch = btrcTelTouch(x, y, view.width, view.height,
			surfaceWidth, surfaceHeight, normY1, normY2);
		NSSize surf = NSMakeSize(touch.width, touch.height);

		BtrcDriverTouch* t1 = [[BtrcDriverTouch alloc] init];
		t1.type = NSTouchTypeIndirect;
		t1.identity = [NSNumber numberWithLongLong:id1];
		t1.phase = nsPhase;
		t1.normalizedPosition = NSMakePoint(normX1, touch.firstY);
		t1.deviceSize = surf;

		BtrcDriverTouch* t2 = [[BtrcDriverTouch alloc] init];
		t2.type = NSTouchTypeIndirect;
		t2.identity = [NSNumber numberWithLongLong:id2];
		t2.phase = nsPhase;
		t2.normalizedPosition = NSMakePoint(normX2, touch.secondY);
		t2.deviceSize = surf;

		BtrcDriverEvent* ev = [[BtrcDriverEvent alloc] init];
		ev.type = NSEventTypeGesture;
		ev.window = win;
		ev.locationInWindow = btrcDriverTopLeftToWindowPoint(win, touch.x, touch.y);
		ev.modifierFlags = btrcDriverModifierFlags(modifiers);
		ev.timestamp = timestampSec > 0.0 ? timestampSec : CACurrentMediaTime();
		ev.syntheticTouches = [NSSet setWithObjects:t1, t2, nil];

		BTRC_TEL_RELEASE(t1);
		BTRC_TEL_RELEASE(t2);

		bool consumed = btrcDispatchThroughLocalMonitors(ev, NSEventMaskGesture);
		BTRC_TEL_RELEASE(ev);
		return consumed;
	}
}

/* The modifier flags a modifier key sets while held, device bit included; 0 for other keys. */
static NSEventModifierFlags btrcDriverModifierKeyFlags(unsigned short code) {
	switch (code) {
	case kVK_Shift: return NSEventModifierFlagShift | NX_DEVICELSHIFTKEYMASK;
	case kVK_RightShift: return NSEventModifierFlagShift | NX_DEVICERSHIFTKEYMASK;
	case kVK_Control: return NSEventModifierFlagControl | NX_DEVICELCTLKEYMASK;
	case kVK_RightControl: return NSEventModifierFlagControl | NX_DEVICERCTLKEYMASK;
	case kVK_Option: return NSEventModifierFlagOption | NX_DEVICELALTKEYMASK;
	case kVK_RightOption: return NSEventModifierFlagOption | NX_DEVICERALTKEYMASK;
	case kVK_Command: return NSEventModifierFlagCommand | NX_DEVICELCMDKEYMASK;
	case kVK_RightCommand: return NSEventModifierFlagCommand | NX_DEVICERCMDKEYMASK;
	case kVK_CapsLock: return NSEventModifierFlagCapsLock;
	default: return 0;
	}
}

/* Resolves a driver key name through DriverKeys.h to its macOS virtual key
 * code and default characters; false for unknown names and keys a Mac
 * keyboard lacks. */
static bool btrcDriverResolveKeyCode(const char* name, unsigned short* outCode, const char** outChars) {
	const BtrcDriverKey* key = btrcDriverKeyNamed(name);
	if (key == NULL || key->macVirtual == BTRC_DRIVER_KEY_NO_CODE) {
		return false;
	}
	*outCode = key->macVirtual;
	*outChars = btrcTelKeyCharacters(key->usage, key->name, name);
	return true;
}

static bool btrcDriverDispatchKey(NSWindow* win, NSEventType type, NSEventModifierFlags flags,
	NSTimeInterval timestamp, NSString* chars, unsigned short code) {
	NSEvent* event = [NSEvent keyEventWithType:type
		location:NSZeroPoint
		modifierFlags:flags
		timestamp:timestamp
		windowNumber:win.windowNumber
		context:nil
		characters:chars
		charactersIgnoringModifiers:chars
		isARepeat:NO
		keyCode:code];
	NSEventMask mask = NSEventMaskFromType(type);
	if (event != nil && event.window == win) {
		return btrcDispatchThroughLocalMonitors(event, mask);
	}
	BtrcDriverEvent* fallback = [[BtrcDriverEvent alloc] init];
	fallback.type = type;
	fallback.window = win;
	fallback.modifierFlags = flags;
	fallback.timestamp = timestamp;
	fallback.keyCode = code;
	bool consumed = btrcDispatchThroughLocalMonitors(fallback, mask);
	BTRC_TEL_RELEASE(fallback);
	return consumed;
}

bool btrcDriverInjectKey(
	int windowIndex,
	const char* keyName,
	unsigned int modifiers,
	const char* text
) {
	@autoreleasepool {
		NSWindow* win = btrcDriverInputWindow(windowIndex);
		if (win == nil) { return false; }

		unsigned short code = 0u;
		const char* defaultChars = "";
		bool mapped = btrcDriverResolveKeyCode(keyName, &code, &defaultChars);
		const char* typed = btrcTelTypedText(text, NULL);
		NSString* chars = [NSString stringWithUTF8String:typed != NULL ? typed : defaultChars];
		if (chars == nil) { chars = @""; }

		bool consumed = false;
		if (mapped) {
			NSTimeInterval ts = CACurrentMediaTime();
			BtrcTelKeyPair pair = btrcTelKeyPair(btrcDriverModifierFlags(modifiers), btrcDriverModifierKeyFlags(code), ts);
			if (pair.modifier) { chars = @""; }
			consumed = btrcDriverDispatchKey(win, pair.modifier ? NSEventTypeFlagsChanged : NSEventTypeKeyDown,
				pair.down, ts, chars, code);
			(void)btrcDriverDispatchKey(win, pair.modifier ? NSEventTypeFlagsChanged : NSEventTypeKeyUp,
				pair.up, pair.releasedAt, chars, code);
		}

		if (!consumed && typed != NULL) {
			NSResponder* first = win.firstResponder;
			if ([first isKindOfClass:[NSTextView class]] && ((NSTextView*)first).editable) {
				[(NSTextView*)first insertText:chars replacementRange:NSMakeRange(NSNotFound, 0)];
				consumed = true;
			} else if ([first isKindOfClass:[NSTextField class]] && ((NSTextField*)first).editable) {
				NSTextField* tf = (NSTextField*)first;
				NSString* existing = tf.stringValue != nil ? tf.stringValue : @"";
				tf.stringValue = [existing stringByAppendingString:chars];
				consumed = true;
			}
		}
		return consumed;
	}
}

double btrcDriverMonotonicSeconds(void) {
	return (double)telNativeNow() / 1e9;
}

/* ------------------------------------------------------------------ */
/* AppKit driver synchronization and main-queue dispatch               */
/* ------------------------------------------------------------------ */

#include "../Shim/DriverSocket.h"

static pthread_mutex_t gDriverLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gDriverResponse = PTHREAD_COND_INITIALIZER;

static BtrcDriverChannel* driverLock(void) {
	pthread_mutex_lock(&gDriverLock);
	return &gDriver.channel;
}

static void driverUnlock(void) { pthread_mutex_unlock(&gDriverLock); }
static void driverWait(void) { pthread_cond_wait(&gDriverResponse, &gDriverLock); }
static void driverSignal(void) { pthread_cond_broadcast(&gDriverResponse); }
static void driverJoin(void) { pthread_join(gDriver.thread, NULL); }

static bool driverPost(uintptr_t sequence) {
	dispatch_async(dispatch_get_main_queue(), ^{ driverWakeOnUi((void*)sequence); });
	return true;
}

bool btrcDriverStart(const char* socketPath, BtrcDriverWakeCallback wakeCallback) {
	if (wakeCallback == NULL || socketPath == NULL || *socketPath == 0) { return false; }
	btrcDriverInstallMonitorHook();
	return driverOpen(socketPath, wakeCallback, false);
}

void btrcDriverStop(void) { btrcShimDriverStop(); }
bool btrcDriverIsRunning(void) { return btrcShimDriverIsRunning(); }

BtrcTelemetryBuffer* btrcDriverTakePendingRequest(void) {
	return (BtrcTelemetryBuffer*)btrcShimDriverTakePendingRequest();
}

void btrcDriverCompleteResponse(const char* jsonResponse) {
	btrcShimDriverCompleteResponse(jsonResponse);
}

void btrcDriverCompleteScreenshotResponse(int requestId, bool hasRequestId,
	const char* path, const unsigned char* rgba, int width, int height) {
	btrcShimDriverCompleteScreenshotResponse(requestId, hasRequestId, path, rgba, width, height);
}

void btrcMacOSUiDestroyDispatch(BtrcMacOSUiDestroyFn destroyFn, void* obj) {
	if (destroyFn == NULL) { return; }
	dispatch_async(dispatch_get_main_queue(), ^{
		destroyFn(obj);
	});
}
