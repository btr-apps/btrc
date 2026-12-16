#import <AppKit/AppKit.h>
#import <CoreVideo/CoreVideo.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <time.h>
#include "AppKit.h"
#include "AppKitTelemetry.h"

#if __has_feature(objc_arc)
#define BTRC_DL_RELEASE(obj) ((void)(obj))
#define BTRC_DL_RETAIN(obj) (obj)
#define BTRC_DL_BRIDGE_TO_VOID(obj) ((__bridge void *)(obj))
#define BTRC_DL_BRIDGE_FROM_VOID(type, ptr) ((__bridge type)(ptr))
#else
#define BTRC_DL_RELEASE(obj) do { if ((obj) != nil) { [(obj) release]; } } while (0)
#define BTRC_DL_RETAIN(obj) ([(obj) retain])
#define BTRC_DL_BRIDGE_TO_VOID(obj) ((void *)(obj))
#define BTRC_DL_BRIDGE_FROM_VOID(type, ptr) ((type)(ptr))
#endif

static const void *kBtrcDisplayLinkKey = &kBtrcDisplayLinkKey;

@interface BtrcDisplayLinkDriver : NSObject {
@public
	NSWindow *_window;
	NSString *_wakeNotification;
	BtrcDisplayLinkWakeFn _wakeFn;
	void *_wakeContext;
	BOOL _active;
	id _caLink;
	CVDisplayLinkRef _cvLink;
	_Atomic bool _cvStopped;
	CFRunLoopSourceRef _cvSource;
	_Atomic unsigned long long _cvTimestampNs;
	_Atomic unsigned long long _cvDurationNs;
	struct BtrcDisplayLinkState _state;
}
- (void)attachWindow:(NSWindow *)window wake:(NSString *)notificationName;
- (void)publish:(unsigned long long)timestamp target:(unsigned long long)target;
- (void)setWakeFn:(BtrcDisplayLinkWakeFn)wakeFn context:(void *)wakeContext;
- (void)setDirectActive:(BOOL)active;
- (void)stop;
- (void)refreshScreen;
@end

static unsigned long long btrcMonotonicNowNs(void);
#include "AppKitDisplayLinkPolicy.generated.h"

static unsigned long long btrcMonotonicNowNs(void) {
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0 || ts.tv_sec < 0) {
		return displayTimeNs(CACurrentMediaTime());
	}
	return displayClockNs(ts.tv_sec, ts.tv_nsec);
}

static long long btrcMonotonicMinusUptimeNs(void) {
	struct timespec monoTs;
	struct timespec uptimeTs;
	if (clock_gettime(CLOCK_MONOTONIC, &monoTs) != 0 || clock_gettime(CLOCK_UPTIME_RAW, &uptimeTs) != 0) {
		return 0LL;
	}
	return displayClockOffset(monoTs.tv_sec, monoTs.tv_nsec, uptimeTs.tv_sec, uptimeTs.tv_nsec);
}

/* Core Video runs on its own thread. Signal one persistent main-loop
 * source so a stalled UI never queues a block per missed refresh. */
static void btrcCVServiceFrame(void *context) {
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, context);
	if (atomic_load(&driver->_cvStopped)) { return; }
	unsigned long long timestamp = atomic_load_explicit(&driver->_cvTimestampNs, memory_order_acquire);
	unsigned long long period = atomic_load_explicit(&driver->_cvDurationNs, memory_order_relaxed);
	if (timestamp > driver->_state.timestampNs) { [driver publish:timestamp target:timestamp + period]; }
}

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
static CVReturn btrcCVDisplayLinkCallback(
	CVDisplayLinkRef link,
	const CVTimeStamp *inNow,
	const CVTimeStamp *inOutputTime,
	CVOptionFlags flagsIn,
	CVOptionFlags *flagsOut,
	void *displayLinkContext
) {
	(void)link;
	(void)flagsIn;
	(void)flagsOut;
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, displayLinkContext);
	if (driver == NULL || atomic_load(&driver->_cvStopped)) {
		return kCVReturnSuccess;
	}
	unsigned long long tsNs = btrcMonotonicNowNs();
	const CVTimeStamp *stamp = inOutputTime != NULL ? inOutputTime : inNow;
	bool valid = stamp != NULL && (stamp->flags & kCVTimeStampVideoRefreshPeriodValid) != 0;
	unsigned long long period = videoRefreshNs(valid, valid ? stamp->videoRefreshPeriod : 0, valid ? stamp->videoTimeScale : 0,
		inNow != NULL ? inNow->hostTime : 0, inOutputTime != NULL && inNow != NULL ? inOutputTime->hostTime : 0);
	atomic_store_explicit(&driver->_cvDurationNs, period, memory_order_relaxed);
	atomic_store_explicit(&driver->_cvTimestampNs, tsNs, memory_order_release);
	CFRunLoopSourceSignal(driver->_cvSource);
	CFRunLoopWakeUp(CFRunLoopGetMain());
	return kCVReturnSuccess;
}
#pragma clang diagnostic pop

@implementation BtrcDisplayLinkDriver

- (instancetype)init {
	self = [super init];
	if (self != nil) {
		atomic_init(&_cvStopped, true);
		atomic_init(&_cvTimestampNs, 0ULL);
		atomic_init(&_cvDurationNs, 0ULL);
		_state.driver = BTRC_DL_BRIDGE_TO_VOID(self);
		_state.scale = 1.0;
	}
	return self;
}

- (void)updateCachedScreenMetrics:(NSWindow *)window {
	if (window == nil) { return; }
	_state.nominalMillihertz = [window btrcRefreshRateMillihertz];
	double scale = [window backingScaleFactor];
	_state.scale = scale > 0.0 ? scale : 1.0;
}

- (void)publish:(unsigned long long)timestamp target:(unsigned long long)target {
	if (!_active || _window == nil) { return; }
	_state.timestampNs = timestamp;
	_state.targetNs = target;
	_state.sequence++;
	_state.pending = true;
	if (_wakeFn != NULL) { _wakeFn(_wakeContext); }
	else if (_wakeNotification.length > 0) {
		[[NSNotificationCenter defaultCenter] postNotificationName:_wakeNotification object:nil];
	}
}

- (void)stopNativeLink {
	if (_caLink != nil) {
#if defined(__MAC_14_0) && __MAC_OS_X_VERSION_MAX_ALLOWED >= __MAC_14_0
		if (@available(macOS 14.0, *)) {
			[(CADisplayLink *)_caLink invalidate];
		}
#endif
		BTRC_DL_RELEASE(_caLink);
		_caLink = nil;
	}
	if (_cvLink != NULL) {
		atomic_store(&_cvStopped, true);
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
		CVDisplayLinkStop(_cvLink);
		CVDisplayLinkRelease(_cvLink);
#pragma clang diagnostic pop
		_cvLink = NULL;
	}
	if (_cvSource != NULL) {
		CFRunLoopSourceInvalidate(_cvSource);
		CFRelease(_cvSource);
		_cvSource = NULL;
	}
	_state.pending = false;
}

- (void)startNativeLinkForWindow:(NSWindow *)window {
	[self stopNativeLink];
	if (window == nil) { return; }
	[self updateCachedScreenMetrics:window];
#if defined(__MAC_14_0) && __MAC_OS_X_VERSION_MAX_ALLOWED >= __MAC_14_0
	if (@available(macOS 14.0, *)) {
		CADisplayLink *link = nil;
		NSView *view = window.contentView;
		if (view != nil && window.screen != nil) {
			link = [view displayLinkWithTarget:self selector:@selector(onCADisplayLink:)];
		}
		if (link == nil) {
			link = [window displayLinkWithTarget:self selector:@selector(onCADisplayLink:)];
		}
		if (link == nil && [NSScreen mainScreen] != nil) {
			link = [[NSScreen mainScreen] displayLinkWithTarget:self selector:@selector(onCADisplayLink:)];
		}
		if (link != nil) {
			float maxHz = displayPreferredHz(_state.nominalMillihertz);
			if (maxHz > 0.0f) { link.preferredFrameRateRange = CAFrameRateRangeMake(60.0f, maxHz, maxHz); }
			[link addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
			_caLink = BTRC_DL_RETAIN(link);
			return;
		}
	}
#endif
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
	CVDisplayLinkRef cv = NULL;
	if (CVDisplayLinkCreateWithActiveCGDisplays(&cv) == kCVReturnSuccess && cv != NULL) {
		long long did = [window btrcDisplayId];
		if (did > 0) {
			CVDisplayLinkSetCurrentCGDisplay(cv, (CGDirectDisplayID)did);
		}
		CFRunLoopSourceContext context = {0};
		context.info = BTRC_DL_BRIDGE_TO_VOID(self);
		context.perform = btrcCVServiceFrame;
		_cvSource = CFRunLoopSourceCreate(NULL, 0, &context);
		if (_cvSource == NULL) { CVDisplayLinkRelease(cv); return; }
		CFRunLoopAddSource(CFRunLoopGetMain(), _cvSource, kCFRunLoopCommonModes);
		_cvLink = cv;
		atomic_store(&_cvStopped, false);
		if (CVDisplayLinkSetOutputCallback(cv, btrcCVDisplayLinkCallback, context.info) != kCVReturnSuccess ||
			CVDisplayLinkStart(cv) != kCVReturnSuccess) { [self stopNativeLink]; }
	}
#pragma clang diagnostic pop
}

- (void)attachWindow:(NSWindow *)window wake:(NSString *)notificationName {
	_window = window;
	BTRC_DL_RELEASE(_wakeNotification);
	_wakeNotification = [notificationName copy];
}

- (void)setWakeFn:(BtrcDisplayLinkWakeFn)wakeFn context:(void *)wakeContext {
	_wakeFn = wakeFn;
	_wakeContext = wakeContext;
}

- (void)setDirectActive:(BOOL)active {
	switch (displayLinkChange(active, _window != nil, _active, _caLink != nil || _cvLink != NULL)) {
	case DISPLAY_LINK_STOP:
		_active = NO;
		[self stopNativeLink];
		break;
	case DISPLAY_LINK_START:
		_active = YES;
		[self startNativeLinkForWindow:_window];
		break;
	default: break;
	}
}

- (void)refreshScreen {
	if (_window != nil && _active) { [self startNativeLinkForWindow:_window]; }
}

- (void)stop {
	_active = NO;
	_wakeFn = NULL;
	_wakeContext = NULL;
	[self stopNativeLink];
	_window = nil;
}

#if defined(__MAC_14_0) && __MAC_OS_X_VERSION_MAX_ALLOWED >= __MAC_14_0
- (void)onCADisplayLink:(CADisplayLink *)link API_AVAILABLE(macos(14.0)) {
	if (!_active || _window == nil) { return; }
	AppKitFrameTime frame = animationFrameTime(link.timestamp, link.targetTimestamp, link.duration, btrcMonotonicMinusUptimeNs());
	[self publish:frame.timestamp target:frame.target];
}
#endif

#if !__has_feature(objc_arc)
- (void)dealloc {
	[self stop];
	BTRC_DL_RELEASE(_wakeNotification);
	_wakeNotification = nil;
	[super dealloc];
}
#endif

@end

BtrcDisplayLinkState *btrcDisplayLinkFromHandle(unsigned long long handle) {
	return (BtrcDisplayLinkState *)(uintptr_t)handle;
}

void btrcDisplayLinkSetWake(BtrcDisplayLinkState *state, BtrcDisplayLinkWakeFn wakeFn, void *wakeContext) {
	if (state == NULL || state->driver == NULL) { return; }
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, state->driver);
	[driver setWakeFn:wakeFn context:wakeContext];
}

void btrcDisplayLinkSetActive(BtrcDisplayLinkState *state, bool active) {
	if (state == NULL || state->driver == NULL) { return; }
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, state->driver);
	[driver setDirectActive:(active ? YES : NO)];
}

void btrcDisplayLinkRefreshScreen(BtrcDisplayLinkState *state) {
	if (state == NULL || state->driver == NULL) { return; }
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, state->driver);
	[driver refreshScreen];
}

void btrcDisplayLinkDetach(BtrcDisplayLinkState *state) {
	if (state == NULL || state->driver == NULL) { return; }
	BtrcDisplayLinkDriver *driver = BTRC_DL_BRIDGE_FROM_VOID(BtrcDisplayLinkDriver *, state->driver);
	[driver stop];
}

@implementation NSWindow (BtrcDisplayLink)
- (unsigned long long)btrcAttachDisplayLinkWithWakeNotification:(NSString *)notificationName {
	BtrcDisplayLinkDriver *driver = objc_getAssociatedObject(self, kBtrcDisplayLinkKey);
	if (driver == nil) {
		driver = [[BtrcDisplayLinkDriver alloc] init];
		if (driver == nil) { return 0ULL; }
		objc_setAssociatedObject(self, kBtrcDisplayLinkKey, driver, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
		BTRC_DL_RELEASE(driver);
	}
	[driver attachWindow:self wake:notificationName];
	return (unsigned long long)(uintptr_t)&driver->_state;
}
@end
