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
#define BTRC_DL_RETAIN_STMT(obj) ((void)(obj))
#define BTRC_DL_BRIDGE_TO_VOID(obj) ((__bridge void *)(obj))
#define BTRC_DL_BRIDGE_FROM_VOID(type, ptr) ((__bridge type)(ptr))
#else
#define BTRC_DL_RELEASE(obj) do { if ((obj) != nil) { [(obj) release]; } } while (0)
#define BTRC_DL_RETAIN(obj) ([(obj) retain])
#define BTRC_DL_RETAIN_STMT(obj) do { if ((obj) != nil) { [(obj) retain]; } } while (0)
#define BTRC_DL_BRIDGE_TO_VOID(obj) ((void *)(obj))
#define BTRC_DL_BRIDGE_FROM_VOID(type, ptr) ((type)(ptr))
#endif

static const void *kBtrcDisplayLinkKey = &kBtrcDisplayLinkKey;

struct BtrcDisplayLinkState {
	void *driver;
	BOOL hasPendingFrame;
	unsigned long long pendingTimestampNs;
	unsigned long long pendingTargetTimestampNs;
	int pendingRefreshMhz;
	double pendingScale;
	unsigned long long takenTimestampNs;
	unsigned long long takenTargetTimestampNs;
	int takenRefreshMhz;
	double takenScale;
	unsigned long long takenSequence;
	unsigned long long sequence;
};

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
	int _cachedRefreshMhz;
	double _cachedScale;
	struct BtrcDisplayLinkState _state;
}
- (void)startForWindow:(NSWindow *)window wakeNotification:(NSString *)wake;
- (void)attachWindow:(NSWindow *)window;
- (void)setWakeFn:(BtrcDisplayLinkWakeFn)wakeFn context:(void *)wakeContext;
- (void)setDirectActive:(BOOL)active;
- (void)stop;
- (void)refreshScreen;
- (BOOL)takeFrame;
@end

static unsigned long long btrcMonotonicNowNs(void) {
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0 || ts.tv_sec < 0) {
		double sec = CACurrentMediaTime();
		return sec > 0.0 ? (unsigned long long)(sec * 1000000000.0) : 0ULL;
	}
	return (unsigned long long)ts.tv_sec * 1000000000ULL + (unsigned long long)ts.tv_nsec;
}

static long long btrcMonotonicMinusUptimeNs(void) {
	struct timespec monoTs;
	struct timespec uptimeTs;
	if (clock_gettime(CLOCK_MONOTONIC, &monoTs) != 0 || clock_gettime(CLOCK_UPTIME_RAW, &uptimeTs) != 0) {
		return 0LL;
	}
	long long monoNow = (long long)monoTs.tv_sec * 1000000000LL + (long long)monoTs.tv_nsec;
	long long uptimeNow = (long long)uptimeTs.tv_sec * 1000000000LL + (long long)uptimeTs.tv_nsec;
	return monoNow - uptimeNow;
}

static unsigned long long btrcApplyClockOffsetNs(unsigned long long uptimeNs, long long offsetNs) {
	if (offsetNs >= 0LL) {
		return uptimeNs + (unsigned long long)offsetNs;
	}
	unsigned long long delta = (unsigned long long)(-offsetNs);
	return uptimeNs > delta ? (uptimeNs - delta) : 0ULL;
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
	double periodSec = 1.0 / 120.0;
	if (inOutputTime != NULL && inNow != NULL && inOutputTime->hostTime > inNow->hostTime) {
		double hostDt = (double)(inOutputTime->hostTime - inNow->hostTime) / (double)CVGetHostClockFrequency();
		if (hostDt >= 0.002 && hostDt <= 0.1) {
			periodSec = hostDt;
		}
	} else if (inNow != NULL && inNow->videoTimeScale > 0 && inNow->videoRefreshPeriod > 0) {
		double videoDt = (double)inNow->videoRefreshPeriod / (double)inNow->videoTimeScale;
		if (videoDt >= 0.002 && videoDt <= 0.1) {
			periodSec = videoDt;
		}
	}
	BTRC_DL_RETAIN_STMT(driver);
	dispatch_async(dispatch_get_main_queue(), ^{
		if (driver->_active && !atomic_load(&driver->_cvStopped) && driver->_window != nil) {
			int refreshMhz = driver->_cachedRefreshMhz > 0 ? driver->_cachedRefreshMhz : (int)llround(1000.0 / periodSec);
			if (refreshMhz <= 0) { refreshMhz = 120000; }
			unsigned long long periodNs = (unsigned long long)(periodSec * 1000000000.0);
			if (periodNs == 0ULL) { periodNs = 1000000000000ULL / (unsigned long long)refreshMhz; }
			double scale = driver->_cachedScale > 0.0 ? driver->_cachedScale : 1.0;
			driver->_state.pendingTimestampNs = tsNs;
			driver->_state.pendingTargetTimestampNs = tsNs + periodNs;
			driver->_state.pendingRefreshMhz = refreshMhz;
			driver->_state.pendingScale = scale;
			driver->_state.sequence += 1ULL;
			driver->_state.hasPendingFrame = YES;
			if (driver->_wakeFn != NULL) {
				driver->_wakeFn(driver->_wakeContext);
			} else if (driver->_wakeNotification != nil && driver->_wakeNotification.length > 0) {
				[[NSNotificationCenter defaultCenter] postNotificationName:driver->_wakeNotification object:nil];
			}
		}
		BTRC_DL_RELEASE(driver);
	});
	return kCVReturnSuccess;
}
#pragma clang diagnostic pop

@implementation BtrcDisplayLinkDriver

- (instancetype)init {
	self = [super init];
	if (self != nil) {
		atomic_init(&_cvStopped, true);
		_cachedRefreshMhz = 120000;
		_cachedScale = 1.0;
		_state.driver = BTRC_DL_BRIDGE_TO_VOID(self);
		_state.takenScale = 1.0;
		_state.pendingScale = 1.0;
	}
	return self;
}

- (void)updateCachedScreenMetrics:(NSWindow *)window {
	if (window == nil) { return; }
	int mhz = [window btrcRefreshRateMillihertz];
	_cachedRefreshMhz = mhz > 0 ? mhz : 120000;
	double scale = [window backingScaleFactor];
	_cachedScale = scale > 0.0 ? scale : 1.0;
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
			int maxMhz = _cachedRefreshMhz;
			if (maxMhz >= 60000) {
				float maxHz = (float)maxMhz / 1000.0f;
				link.preferredFrameRateRange = CAFrameRateRangeMake(fminf(60.0f, maxHz), maxHz, maxHz);
			}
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
		atomic_store(&_cvStopped, false);
		CVDisplayLinkSetOutputCallback(cv, btrcCVDisplayLinkCallback, BTRC_DL_BRIDGE_TO_VOID(self));
		if (CVDisplayLinkStart(cv) == kCVReturnSuccess) {
			_cvLink = cv;
		} else {
			atomic_store(&_cvStopped, true);
			CVDisplayLinkRelease(cv);
		}
	}
#pragma clang diagnostic pop
}

- (void)attachWindow:(NSWindow *)window {
	_window = window;
	[self updateCachedScreenMetrics:window];
}

- (void)setWakeFn:(BtrcDisplayLinkWakeFn)wakeFn context:(void *)wakeContext {
	_wakeFn = wakeFn;
	_wakeContext = wakeContext;
}

- (void)setDirectActive:(BOOL)active {
	if (!active) {
		_active = NO;
		_state.hasPendingFrame = NO;
		[self stopNativeLink];
		return;
	}
	if (_window == nil) { return; }
	if (_active && (_caLink != nil || _cvLink != NULL)) { return; }
	_active = YES;
	[self startNativeLinkForWindow:_window];
}

- (void)startForWindow:(NSWindow *)window wakeNotification:(NSString *)wake {
	_window = window;
	if (_wakeNotification != wake) {
		NSString *copy = wake != nil ? [wake copy] : nil;
		BTRC_DL_RELEASE(_wakeNotification);
		_wakeNotification = copy;
	}
	if (_active && (_caLink != nil || _cvLink != NULL)) {
		return;
	}
	_active = YES;
	[self startNativeLinkForWindow:window];
}

- (void)refreshScreen {
	if (_window == nil) { return; }
	[self updateCachedScreenMetrics:_window];
	if (!_active) { return; }
	[self startNativeLinkForWindow:_window];
}

- (void)stop {
	_active = NO;
	_state.hasPendingFrame = NO;
	_wakeFn = NULL;
	_wakeContext = NULL;
	[self stopNativeLink];
	_window = nil;
}

#if defined(__MAC_14_0) && __MAC_OS_X_VERSION_MAX_ALLOWED >= __MAC_14_0
- (void)onCADisplayLink:(CADisplayLink *)link API_AVAILABLE(macos(14.0)) {
	if (!_active || _window == nil) { return; }
	CFTimeInterval ts = link.timestamp;
	CFTimeInterval targetTs = link.targetTimestamp;
	if (!(ts > 0.0)) { ts = CACurrentMediaTime(); }
	int refreshMhz = _cachedRefreshMhz > 0 ? _cachedRefreshMhz : 120000;
	double dt = targetTs - ts;
	if (dt >= 0.002 && dt <= 0.1) {
		int measuredMhz = (int)llround(1000.0 / dt);
		if (measuredMhz >= 10000 && measuredMhz <= 500000) {
			refreshMhz = measuredMhz;
		}
	}
	long long clockOffsetNs = btrcMonotonicMinusUptimeNs();
	unsigned long long tsUptimeNs = ts > 0.0 ? (unsigned long long)(ts * 1000000000.0) : 0ULL;
	unsigned long long tsNs = tsUptimeNs > 0ULL ? btrcApplyClockOffsetNs(tsUptimeNs, clockOffsetNs) : btrcMonotonicNowNs();
	unsigned long long targetNs = targetTs > ts
		? btrcApplyClockOffsetNs((unsigned long long)(targetTs * 1000000000.0), clockOffsetNs)
		: (tsNs + (1000000000000ULL / (unsigned long long)refreshMhz));
	double scale = _cachedScale > 0.0 ? _cachedScale : 1.0;
	_state.pendingTimestampNs = tsNs;
	_state.pendingTargetTimestampNs = targetNs;
	_state.pendingRefreshMhz = refreshMhz;
	_state.pendingScale = scale;
	_state.sequence += 1ULL;
	_state.hasPendingFrame = YES;
	if (_wakeFn != NULL) {
		_wakeFn(_wakeContext);
	} else if (_wakeNotification != nil && _wakeNotification.length > 0) {
		[[NSNotificationCenter defaultCenter] postNotificationName:_wakeNotification object:nil];
	}
}
#endif

- (BOOL)takeFrame {
	if (!_state.hasPendingFrame) { return NO; }
	_state.hasPendingFrame = NO;
	_state.takenTimestampNs = _state.pendingTimestampNs;
	_state.takenTargetTimestampNs = _state.pendingTargetTimestampNs;
	_state.takenRefreshMhz = _state.pendingRefreshMhz;
	_state.takenScale = _state.pendingScale;
	_state.takenSequence = _state.sequence;
	return YES;
}

#if !__has_feature(objc_arc)
- (void)dealloc {
	[self stop];
	BTRC_DL_RELEASE(_wakeNotification);
	_wakeNotification = nil;
	[super dealloc];
}
#endif

@end

static BtrcDisplayLinkDriver *btrcDisplayLinkForWindow(NSWindow *window, BOOL create) {
	if (window == nil) { return nil; }
	BtrcDisplayLinkDriver *driver = objc_getAssociatedObject(window, kBtrcDisplayLinkKey);
	if (driver == nil && create) {
		driver = [[BtrcDisplayLinkDriver alloc] init];
		objc_setAssociatedObject(window, kBtrcDisplayLinkKey, driver, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
		BTRC_DL_RELEASE(driver);
	}
	return driver;
}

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

bool btrcDisplayLinkTake(BtrcDisplayLinkState *state) {
	if (state == NULL || !state->hasPendingFrame) { return false; }
	state->hasPendingFrame = NO;
	state->takenTimestampNs = state->pendingTimestampNs;
	state->takenTargetTimestampNs = state->pendingTargetTimestampNs;
	state->takenRefreshMhz = state->pendingRefreshMhz;
	state->takenScale = state->pendingScale;
	state->takenSequence = state->sequence;
	return true;
}

unsigned long long btrcDisplayLinkTimestampNs(const BtrcDisplayLinkState *state) {
	return state != NULL ? state->takenTimestampNs : 0ULL;
}

unsigned long long btrcDisplayLinkTargetTimestampNs(const BtrcDisplayLinkState *state) {
	return state != NULL ? state->takenTargetTimestampNs : 0ULL;
}

int btrcDisplayLinkRefreshRateMillihertz(const BtrcDisplayLinkState *state) {
	return state != NULL ? state->takenRefreshMhz : 0;
}

double btrcDisplayLinkDisplayScale(const BtrcDisplayLinkState *state) {
	return state != NULL ? state->takenScale : 1.0;
}

unsigned long long btrcDisplayLinkSequence(const BtrcDisplayLinkState *state) {
	return state != NULL ? state->takenSequence : 0ULL;
}

@implementation NSWindow (BtrcDisplayLink)

- (unsigned long long)btrcAttachDisplayLink {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, YES);
	if (driver == nil) { return 0ULL; }
	[driver attachWindow:self];
	return (unsigned long long)(uintptr_t)&driver->_state;
}

- (void)btrcSetDisplayFrameActive:(BOOL)active wakeNotification:(NSString *)notificationName {
	if (!active) {
		BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
		if (driver != nil) {
			[driver stop];
		}
		return;
	}
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, YES);
	if (driver != nil) {
		[driver startForWindow:self wakeNotification:notificationName];
	}
}

- (void)btrcRefreshDisplayFrameScreen {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	if (driver != nil) {
		[driver refreshScreen];
	}
}

- (BOOL)btrcTakeDisplayFrame {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil && [driver takeFrame];
}

- (unsigned long long)btrcDisplayFrameTimestampNs {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil ? driver->_state.takenTimestampNs : 0ULL;
}

- (unsigned long long)btrcDisplayFrameTargetTimestampNs {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil ? driver->_state.takenTargetTimestampNs : 0ULL;
}

- (int)btrcDisplayFrameRefreshRateMillihertz {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil ? driver->_state.takenRefreshMhz : 0;
}

- (double)btrcDisplayFrameDisplayScale {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil ? driver->_state.takenScale : 1.0;
}

- (unsigned long long)btrcDisplayFrameSequence {
	BtrcDisplayLinkDriver *driver = btrcDisplayLinkForWindow(self, NO);
	return driver != nil ? driver->_state.takenSequence : 0ULL;
}

@end
