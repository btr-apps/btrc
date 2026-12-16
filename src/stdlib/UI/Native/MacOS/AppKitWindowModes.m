/* Window modes for AppKit windows: full screen, pointer lock and keyboard
 * grab, with the same meaning as BtrcShimWindowMode in Shim/Shim.h.
 *
 * Each window keeps a BtrcWindowModeState as an associated object. Changes
 * and pointer movement are queued here, on the main thread, and the BTRC
 * window takes them in its next turn (btrcTakeModeChange,
 * btrcTakePointerMotion) after the wake notification it named.
 *
 * Full screen is the system's own (toggleFullScreen:), which moves the window
 * to a Space of its own. A request made while the application is not active
 * waits until it is, so a program that is starting, or one running in the
 * background, never takes the screen from the app the person is using.
 *
 * Pointer lock detaches the pointer from the mouse
 * (CGAssociateMouseAndMouseCursorPosition) and hides it; movement is the
 * mouse events' deltaX and deltaY, which carry the system's pointer
 * acceleration. Only the key window of the active application can take it.
 *
 * Keyboard grab is an event tap on the session's keyboard events, which needs
 * the Accessibility permission (CGPreflightPostEventAccess). While the window
 * is key, every key event is taken from the system, so the shortcuts it keeps
 * (Command-Tab, Command-Space, Mission Control keys) do not act, and is posted
 * to this application as an ordinary key event. The tap cannot take what the
 * system handles before the session (Control-Command-Q to lock the screen,
 * the power button, Command-Option-Escape's force quit window in some
 * releases) or anything while secure input is on.
 *
 * The lock and the grab end with FOCUS_LOST when the window stops being key
 * or the application stops being active, and do not come back by themselves. */

#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/runtime.h>
#include <stdbool.h>
#include <stdint.h>
#include "AppKit.h"

#if __has_feature(objc_arc)
#define BTRC_WM_RELEASE(obj) ((void)(obj))
#define BTRC_WM_BRIDGE_TO_VOID(obj) ((__bridge void *)(obj))
#define BTRC_WM_BRIDGE_FROM_VOID(type, ptr) ((__bridge type)(ptr))
#else
#define BTRC_WM_RELEASE(obj) do { if ((obj) != nil) { [(obj) release]; } } while (0)
#define BTRC_WM_BRIDGE_TO_VOID(obj) ((void *)(obj))
#define BTRC_WM_BRIDGE_FROM_VOID(type, ptr) ((type)(ptr))
#endif

static bool btrcWindowModesApplyInput(void *owner, int mode, bool on);
static void btrcWindowModesWakeHost(void *owner);

#include "AppKitWindowModesPolicy.generated.h"

static const void *kBtrcWindowModesKey = &kBtrcWindowModesKey;

@interface BtrcWindowModeState : NSObject {
@public
	__unsafe_unretained NSWindow *_window;
	NSString *_wake;
	BtrcWindowModes _modes;
	/* Pointer lock. */
	id _motionMonitor;
	BOOL _cursorHidden;
	BOOL _acceptedMouseMoved;
	/* Keyboard grab. */
	CFMachPortRef _tap;
	CFRunLoopSourceRef _tapSource;
	NSMutableArray *_observers;
}
- (instancetype)initWithWindow:(NSWindow *)window;
@end

static void btrcWindowModesWakeHost(void *owner) {
	BtrcWindowModeState *state = BTRC_WM_BRIDGE_FROM_VOID(BtrcWindowModeState *, owner);
	if (state->_wake != nil && state->_wake.length > 0) {
		[[NSNotificationCenter defaultCenter] postNotificationName:state->_wake object:nil];
	}
}

static BOOL btrcWindowModesCanHoldInput(BtrcWindowModeState *state) {
	NSWindow *window = state->_window;
	return window != nil && [NSApp isActive] && [window isKeyWindow] && [window isVisible] && ![window isMiniaturized];
}

static unsigned long long btrcWindowModesNow(void) {
	return (unsigned long long)([[NSProcessInfo processInfo] systemUptime] * 1000000000.0);
}

/* Pointer lock. */

static void btrcWindowModesUnlockPointer(BtrcWindowModeState *state) {
	if (state->_motionMonitor != nil) {
		[NSEvent removeMonitor:state->_motionMonitor];
		BTRC_WM_RELEASE(state->_motionMonitor);
		state->_motionMonitor = nil;
	}
	(void)CGAssociateMouseAndMouseCursorPosition(true);
	if (state->_cursorHidden) {
		[NSCursor unhide];
		state->_cursorHidden = NO;
	}
	if (state->_window != nil) { [state->_window setAcceptsMouseMovedEvents:state->_acceptedMouseMoved]; }
	btrcMotionReset(&state->_modes);
}

static BOOL btrcWindowModesLockPointer(BtrcWindowModeState *state) {
	NSWindow *window = state->_window;
	NSView *content = [window contentView];
	if (content == nil) { return NO; }
	/* Hold the pointer over the middle of the content, so buttons pressed while
	 * it is locked land in this window. */
	NSRect bounds = [content convertRect:[content bounds] toView:nil];
	NSRect onScreen = [window convertRectToScreen:bounds];
	NSScreen *primary = [[NSScreen screens] count] > 0 ? [[NSScreen screens] objectAtIndex:0] : nil;
	if (primary == nil) { return NO; }
	CGPoint middle = CGPointMake(NSMidX(onScreen), NSMaxY([primary frame]) - NSMidY(onScreen));
	if (CGWarpMouseCursorPosition(middle) != kCGErrorSuccess) { return NO; }
	if (CGAssociateMouseAndMouseCursorPosition(false) != kCGErrorSuccess) { return NO; }
	state->_acceptedMouseMoved = [window acceptsMouseMovedEvents];
	[window setAcceptsMouseMovedEvents:YES];
	[NSCursor hide];
	state->_cursorHidden = YES;
	NSEventMask mask = NSEventMaskMouseMoved | NSEventMaskLeftMouseDragged | NSEventMaskRightMouseDragged | NSEventMaskOtherMouseDragged;
	BtrcWindowModeState *owner = state;
	id monitor = [NSEvent addLocalMonitorForEventsMatchingMask:mask handler:^NSEvent *(NSEvent *event) {
		if (!owner->_modes.active[BTRC_WM_POINTER_LOCK]) { return event; }
		btrcMotionAdd(&owner->_modes, [event deltaX], [event deltaY], [event timestamp]);
		/* Absolute movement does not reach the views while the lock is on. */
		return nil;
	}];
	if (monitor == nil) {
		btrcWindowModesUnlockPointer(state);
		return NO;
	}
#if !__has_feature(objc_arc)
	[monitor retain];
#endif
	state->_motionMonitor = monitor;
	return YES;
}

/* Keyboard grab. */

static CGEventRef btrcWindowModesTap(CGEventTapProxy proxy, CGEventType type, CGEventRef event, void *context) {
	(void)proxy;
	BtrcWindowModeState *state = BTRC_WM_BRIDGE_FROM_VOID(BtrcWindowModeState *, context);
	if (type == kCGEventTapDisabledByTimeout) {
		if (state->_tap != NULL) { CGEventTapEnable(state->_tap, true); }
		return event;
	}
	if (type == kCGEventTapDisabledByUserInput) { return event; }
	if (!state->_modes.active[BTRC_WM_KEYBOARD_GRAB] || !btrcWindowModesCanHoldInput(state)) { return event; }
	if (type != kCGEventKeyDown && type != kCGEventKeyUp && type != kCGEventFlagsChanged) { return event; }
	NSEvent *key = [NSEvent eventWithCGEvent:event];
	if (key == nil) { return event; }
	[NSApp postEvent:key atStart:NO];
	return NULL;
}

static void btrcWindowModesUngrab(BtrcWindowModeState *state) {
	if (state->_tapSource != NULL) {
		CFRunLoopRemoveSource(CFRunLoopGetMain(), state->_tapSource, kCFRunLoopCommonModes);
		CFRelease(state->_tapSource);
		state->_tapSource = NULL;
	}
	if (state->_tap != NULL) {
		CGEventTapEnable(state->_tap, false);
		CFMachPortInvalidate(state->_tap);
		CFRelease(state->_tap);
		state->_tap = NULL;
	}
}

static BOOL btrcWindowModesGrab(BtrcWindowModeState *state) {
	CGEventMask mask = CGEventMaskBit(kCGEventKeyDown) | CGEventMaskBit(kCGEventKeyUp) | CGEventMaskBit(kCGEventFlagsChanged);
	state->_tap = CGEventTapCreate(kCGSessionEventTap, kCGHeadInsertEventTap, kCGEventTapOptionDefault, mask, btrcWindowModesTap, BTRC_WM_BRIDGE_TO_VOID(state));
	if (state->_tap == NULL) { return NO; }
	state->_tapSource = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, state->_tap, 0);
	if (state->_tapSource == NULL) {
		btrcWindowModesUngrab(state);
		return NO;
	}
	CFRunLoopAddSource(CFRunLoopGetMain(), state->_tapSource, kCFRunLoopCommonModes);
	CGEventTapEnable(state->_tap, true);
	return YES;
}

static bool btrcWindowModesApplyInput(void *owner, int mode, bool on) {
	BtrcWindowModeState *state = BTRC_WM_BRIDGE_FROM_VOID(BtrcWindowModeState *, owner);
	if (mode == BTRC_WM_POINTER_LOCK) {
		if (on) { return btrcWindowModesCanHoldInput(state) && btrcWindowModesLockPointer(state); }
		btrcWindowModesUnlockPointer(state);
	} else {
		if (on) { return CGPreflightPostEventAccess() && btrcWindowModesCanHoldInput(state) && btrcWindowModesGrab(state); }
		btrcWindowModesUngrab(state);
	}
	return false;
}

/* Full screen. */

static BOOL btrcWindowModesIsFullScreen(BtrcWindowModeState *state) {
	return state->_window != nil && ([state->_window styleMask] & NSWindowStyleMaskFullScreen) != 0;
}

static void btrcWindowModesStartFullScreen(BtrcWindowModeState *state);

/* The system has not started or finished a transition it was asked for. */
static void btrcWindowModesFullScreenDeadline(BtrcWindowModeState *state, unsigned long long generation, BOOL started) {
	NSTimeInterval delay = btrcFullScreenTimeout(started);
	BtrcWindowModeState *owner = state;
#if !__has_feature(objc_arc)
	[owner retain];
#endif
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(delay * (double)NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
		if (btrcFullScreenDue(&owner->_modes, generation, started)) {
			btrcFullScreenExpired(&owner->_modes, btrcWindowModesIsFullScreen(owner));
		}
		BTRC_WM_RELEASE(owner);
	});
}

static void btrcWindowModesStartFullScreen(BtrcWindowModeState *state) {
	NSWindow *window = state->_window;
	if (!btrcFullScreenBegin(&state->_modes, btrcWindowModesIsFullScreen(state), [NSApp isActive])) { return; }
	if (state->_modes.wanted) {
		[window setCollectionBehavior:([window collectionBehavior] | NSWindowCollectionBehaviorFullScreenPrimary)];
	}
	[window toggleFullScreen:nil];
	btrcWindowModesFullScreenDeadline(state, state->_modes.generation, NO);
}

static void btrcWindowModesFullScreenChanged(BtrcWindowModeState *state, BOOL on) {
	if (btrcFullScreenChanged(&state->_modes, on)) { btrcWindowModesStartFullScreen(state); }
}

@implementation BtrcWindowModeState

- (instancetype)initWithWindow:(NSWindow *)window {
	self = [super init];
	if (self == nil) { return nil; }
	_window = window;
	/* The person may have put the window in full screen before anything asked. */
	btrcModesBegin(&_modes, BTRC_WM_BRIDGE_TO_VOID(self), btrcWindowModesIsFullScreen(self));
	_observers = [[NSMutableArray alloc] init];
	NSNotificationCenter *center = [NSNotificationCenter defaultCenter];
	BtrcWindowModeState *owner = self;
	NSOperationQueue *main = [NSOperationQueue mainQueue];
	void (^observe)(NSNotificationName, id, void (^)(NSNotification *)) = ^(NSNotificationName name, id object, void (^block)(NSNotification *)) {
		id token = [center addObserverForName:name object:object queue:main usingBlock:block];
		if (token != nil) { [owner->_observers addObject:token]; }
	};
	void (^started)(NSNotification *) = ^(NSNotification *note) {
		(void)note;
		if (btrcFullScreenStarted(&owner->_modes)) {
			btrcWindowModesFullScreenDeadline(owner, owner->_modes.generation, YES);
		}
	};
	observe(NSWindowWillEnterFullScreenNotification, window, started);
	observe(NSWindowWillExitFullScreenNotification, window, started);
	observe(NSWindowDidEnterFullScreenNotification, window, ^(NSNotification *note) {
		(void)note;
		btrcWindowModesFullScreenChanged(owner, YES);
	});
	observe(NSWindowDidExitFullScreenNotification, window, ^(NSNotification *note) {
		(void)note;
		btrcWindowModesFullScreenChanged(owner, NO);
	});
	void (^lostFocus)(NSNotification *) = ^(NSNotification *note) {
		(void)note;
		btrcModesLostFocus(&owner->_modes);
	};
	observe(NSWindowDidResignKeyNotification, window, lostFocus);
	observe(NSWindowDidMiniaturizeNotification, window, lostFocus);
	observe(NSApplicationDidResignActiveNotification, nil, lostFocus);
	observe(NSApplicationDidBecomeActiveNotification, nil, ^(NSNotification *note) {
		(void)note;
		if (btrcModesActivated(&owner->_modes)) { btrcWindowModesStartFullScreen(owner); }
	});
	return self;
}

- (void)end {
	if (_modes.active[BTRC_WM_POINTER_LOCK]) { btrcWindowModesUnlockPointer(self); }
	btrcWindowModesUngrab(self);
	for (id token in _observers) { [[NSNotificationCenter defaultCenter] removeObserver:token]; }
	[_observers removeAllObjects];
	btrcModesEnd(&_modes);
	_window = nil;
}

#if !__has_feature(objc_arc)
- (void)dealloc {
	[_observers release];
	[_wake release];
	[super dealloc];
}
#endif

@end

static BtrcWindowModeState *btrcWindowModesFor(NSWindow *window, BOOL create) {
	if (window == nil) { return nil; }
	BtrcWindowModeState *state = objc_getAssociatedObject(window, kBtrcWindowModesKey);
	if (state == nil && create) {
		state = [[BtrcWindowModeState alloc] initWithWindow:window];
		objc_setAssociatedObject(window, kBtrcWindowModesKey, state, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
		BTRC_WM_RELEASE(state);
	}
	return state;
}

static BtrcWindowModeState *btrcWindowModesWatch(NSWindow *window, NSString *wake) {
	BtrcWindowModeState *state = btrcWindowModesFor(window, YES);
	if (state == nil || state->_window == nil) { return nil; }
	if (wake != state->_wake) {
		NSString *copy = [wake copy];
		BTRC_WM_RELEASE(state->_wake);
		state->_wake = copy;
	}
	return state;
}

@implementation NSWindow (BtrcModes)

- (BOOL)btrcSupportsMode:(int)mode {
	if (mode == BTRC_WM_FULL_SCREEN || mode == BTRC_WM_POINTER_LOCK) { return YES; }
	if (mode == BTRC_WM_KEYBOARD_GRAB) { return CGPreflightPostEventAccess() ? YES : NO; }
	return NO;
}

- (void)btrcWatchModesWithWakeNotification:(NSString *)wake {
	(void)btrcWindowModesWatch(self, wake);
}

- (void)btrcRequestMode:(int)mode on:(BOOL)on wakeNotification:(NSString *)wake {
	if (!btrcModeValid(mode)) { return; }
	BtrcWindowModeState *state = btrcWindowModesWatch(self, wake);
	if (state != nil && btrcModeRequest(&state->_modes, mode, on)) {
		btrcWindowModesStartFullScreen(state);
	}
}

- (BOOL)btrcModeActive:(int)mode {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	if (state == nil) { return mode == BTRC_WM_FULL_SCREEN && ([self styleMask] & NSWindowStyleMaskFullScreen) != 0; }
	return btrcModeActive(&state->_modes, mode);
}

- (BOOL)btrcTakeModeChange {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil && btrcModeTake(&state->_modes);
}

- (int)btrcModeChangeMode {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil ? state->_modes.taken.mode : 0;
}

- (BOOL)btrcModeChangeActive {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil && state->_modes.taken.active;
}

- (int)btrcModeChangeReason {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil ? state->_modes.taken.reason : 0;
}

- (BOOL)btrcTakePointerMotion {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	if (state == nil || !btrcMotionTake(&state->_modes)) { return NO; }
	if (state->_modes.motion.timestamp == 0) { state->_modes.motion.timestamp = btrcWindowModesNow(); }
	return YES;
}

- (double)btrcPointerMotionDeltaX {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil ? state->_modes.motion.x : 0.0;
}

- (double)btrcPointerMotionDeltaY {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil ? state->_modes.motion.y : 0.0;
}

- (unsigned long long)btrcPointerMotionTimestampNs {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	return state != nil ? state->_modes.motion.timestamp : 0ULL;
}

- (void)btrcEndModes {
	BtrcWindowModeState *state = btrcWindowModesFor(self, NO);
	if (state == nil) { return; }
	[state end];
	objc_setAssociatedObject(self, kBtrcWindowModesKey, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}

@end
