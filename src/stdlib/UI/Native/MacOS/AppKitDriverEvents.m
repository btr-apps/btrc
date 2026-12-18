/* btrc-native-justification: abi — AppKit runs local event monitors only for
 * events it dequeues itself and has no public constructor for magnify,
 * gesture or phased scroll events, so the in-process app driver interposes
 * +[NSEvent addLocalMonitorForEventsMatchingMask:handler:] and hands monitors
 * stand-in event objects. Window choice, coordinates, control fallbacks and
 * key policy live in MacOS/AppKitDriver.btrc. */
#import "AppKitDriverEvents.h"
#import <objc/runtime.h>
#include "../DriverKeys.h"

#if __has_feature(objc_arc)
#define BTRC_DRIVER_RELEASE(obj) ((void)(obj))
#else
#define BTRC_DRIVER_RELEASE(obj) [(obj) release]
#endif

typedef NSEvent* _Nullable (^BtrcDriverMonitorBlock)(NSEvent*);

@interface BtrcDriverMonitor : NSObject
@property (nonatomic, assign) id token;
@property (nonatomic, assign) NSEventMask mask;
@property (nonatomic, copy) BtrcDriverMonitorBlock handler;
@end

@implementation BtrcDriverMonitor
#if !__has_feature(objc_arc)
- (void)dealloc {
	[_handler release];
	[super dealloc];
}
#endif
@end

/* A dispatch freezes only the end index. Removal clears an entry in place;
 * the outermost dispatch compacts the list afterward. */
static NSMutableArray<BtrcDriverMonitor*>* gMonitors;
static NSUInteger gDepth;
static BOOL gRemoved;

typedef id (*BtrcAddMonitorImp)(id, SEL, NSEventMask, BtrcDriverMonitorBlock);
typedef void (*BtrcRemoveMonitorImp)(id, SEL, id);
static BtrcAddMonitorImp gAddMonitor;
static BtrcRemoveMonitorImp gRemoveMonitor;

static void btrcDriverCompact(void) {
	if (gDepth != 0u || !gRemoved) { return; }
	NSIndexSet* gone = [gMonitors indexesOfObjectsPassingTest:^BOOL(BtrcDriverMonitor* entry, NSUInteger index, BOOL* stop) {
		(void)index;
		(void)stop;
		return entry.token == nil;
	}];
	[gMonitors removeObjectsAtIndexes:gone];
	gRemoved = NO;
}

static id btrcDriverAddMonitor(id self, SEL command, NSEventMask mask, BtrcDriverMonitorBlock block) {
	id token = gAddMonitor(self, command, mask, block);
	if (token != nil && block != nil && [NSThread isMainThread]) {
		BtrcDriverMonitor* entry = [[BtrcDriverMonitor alloc] init];
		entry.token = token;
		entry.mask = mask;
		entry.handler = block;
		[gMonitors addObject:entry];
		BTRC_DRIVER_RELEASE(entry);
	}
	return token;
}

static void btrcDriverRemoveMonitor(id self, SEL command, id monitor) {
	if (monitor != nil && [NSThread isMainThread]) {
		for (BtrcDriverMonitor* entry in gMonitors) {
			if (entry.token != monitor) { continue; }
			entry.token = nil;
			entry.handler = nil;
			gRemoved = YES;
			btrcDriverCompact();
			break;
		}
	}
	gRemoveMonitor(self, command, monitor);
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
	[super dealloc];
}
#endif
@end

/* Answers the NSEvent accessors that monitors read. */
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
- (nullable NSTrackingArea*)trackingArea;
- (NSSet*)touchesMatchingPhase:(NSTouchPhase)phase inView:(nullable NSView*)view;
@end

@implementation BtrcDriverEvent
#if !__has_feature(objc_arc)
- (void)dealloc {
	[_syntheticTouches release];
	[super dealloc];
}
#endif
- (NSTrackingArea*)trackingArea { return nil; }
- (NSSet*)touchesMatchingPhase:(NSTouchPhase)phase inView:(NSView*)view {
	(void)phase;
	(void)view;
	return self.syntheticTouches != nil ? self.syntheticTouches : [NSSet set];
}
@end

static BtrcDriverEvent* btrcDriverStandIn(NSEventType type, NSWindow* window, NSPoint location,
	NSEventModifierFlags flags, NSTimeInterval timestamp) {
	BtrcDriverEvent* event = [[BtrcDriverEvent alloc] init];
	event.type = type;
	event.window = window;
	event.locationInWindow = location;
	event.modifierFlags = flags;
	event.timestamp = timestamp;
	return event;
}

static BOOL btrcDriverDispatchOwned(BtrcDriverEvent* event, NSEventMask mask) {
	BOOL consumed = [BtrcDriverEvents dispatchEvent:(NSEvent*)event mask:mask];
	BTRC_DRIVER_RELEASE(event);
	return consumed;
}

static BtrcDriverTouch* btrcDriverMakeTouch(long long identity, NSTouchPhase phase, double x, double y, NSSize size) {
	BtrcDriverTouch* touch = [[BtrcDriverTouch alloc] init];
	touch.type = NSTouchTypeIndirect;
	touch.identity = [NSNumber numberWithLongLong:identity];
	touch.phase = phase;
	touch.normalizedPosition = NSMakePoint(x, y);
	touch.deviceSize = size;
	return touch;
}

@implementation BtrcDriverEvents
+ (void)installMonitorHook {
	if (gMonitors != nil) { return; }
	Class meta = object_getClass([NSEvent class]);
	Method add = class_getInstanceMethod(meta, @selector(addLocalMonitorForEventsMatchingMask:handler:));
	Method remove = class_getInstanceMethod(meta, @selector(removeMonitor:));
	if (add == NULL || remove == NULL) { return; }
	gMonitors = [[NSMutableArray alloc] init];
	gAddMonitor = (BtrcAddMonitorImp)method_getImplementation(add);
	gRemoveMonitor = (BtrcRemoveMonitorImp)method_getImplementation(remove);
	method_setImplementation(add, (IMP)btrcDriverAddMonitor);
	method_setImplementation(remove, (IMP)btrcDriverRemoveMonitor);
}

+ (BOOL)dispatchEvent:(NSEvent*)event mask:(NSEventMask)mask {
	if (![NSThread isMainThread] || gMonitors.count == 0u) { return NO; }
	NSUInteger end = gMonitors.count;
	NSEvent* current = event;
	gDepth++;
	@try {
		for (NSUInteger index = 0u; index < end && current != nil; index++) {
			BtrcDriverMonitor* entry = gMonitors[index];
			if (entry.token == nil || (entry.mask & mask) == 0u) { continue; }
			/* A handler may remove itself during the call. */
			BtrcDriverMonitorBlock block = [entry.handler copy];
			current = block(current);
			BTRC_DRIVER_RELEASE(block);
		}
	} @finally {
		gDepth--;
		btrcDriverCompact();
	}
	return current == nil;
}

+ (BOOL)dispatchStandInOfType:(NSEventType)type window:(NSWindow*)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	buttonNumber:(NSInteger)button clickCount:(NSInteger)clicks keyCode:(unsigned short)keyCode {
	BtrcDriverEvent* event = btrcDriverStandIn(type, window, location, flags, timestamp);
	event.buttonNumber = button;
	event.clickCount = clicks;
	event.keyCode = keyCode;
	return btrcDriverDispatchOwned(event, NSEventMaskFromType(type));
}

+ (BOOL)dispatchScrollInWindow:(NSWindow*)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	deltaX:(double)deltaX deltaY:(double)deltaY precise:(BOOL)precise
	phase:(NSEventPhase)phase momentumPhase:(NSEventPhase)momentumPhase {
	BtrcDriverEvent* event = btrcDriverStandIn(NSEventTypeScrollWheel, window, location, flags, timestamp);
	event.scrollingDeltaX = (CGFloat)deltaX;
	event.scrollingDeltaY = (CGFloat)deltaY;
	event.hasPreciseScrollingDeltas = precise;
	event.phase = phase;
	event.momentumPhase = momentumPhase;
	return btrcDriverDispatchOwned(event, NSEventMaskScrollWheel);
}

+ (BOOL)dispatchMagnifyInWindow:(NSWindow*)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	magnification:(double)magnification phase:(NSEventPhase)phase {
	BtrcDriverEvent* event = btrcDriverStandIn(NSEventTypeMagnify, window, location, flags, timestamp);
	event.magnification = (CGFloat)magnification;
	event.phase = phase;
	return btrcDriverDispatchOwned(event, NSEventMaskMagnify);
}

+ (BOOL)dispatchTouchesInWindow:(NSWindow*)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp phase:(NSTouchPhase)phase
	firstIdentity:(long long)firstIdentity firstX:(double)firstX firstY:(double)firstY
	secondIdentity:(long long)secondIdentity secondX:(double)secondX secondY:(double)secondY
	deviceWidth:(double)deviceWidth deviceHeight:(double)deviceHeight {
	NSSize size = NSMakeSize(deviceWidth, deviceHeight);
	BtrcDriverTouch* first = btrcDriverMakeTouch(firstIdentity, phase, firstX, firstY, size);
	BtrcDriverTouch* second = btrcDriverMakeTouch(secondIdentity, phase, secondX, secondY, size);
	BtrcDriverEvent* event = btrcDriverStandIn(NSEventTypeGesture, window, location, flags, timestamp);
	event.syntheticTouches = [NSSet setWithObjects:first, second, nil];
	BTRC_DRIVER_RELEASE(first);
	BTRC_DRIVER_RELEASE(second);
	return btrcDriverDispatchOwned(event, NSEventMaskGesture);
}

+ (long)keyCodeNamed:(NSString*)name {
	const BtrcDriverKey* key = btrcDriverKeyNamed(name.UTF8String);
	return key == NULL || key->macVirtual == BTRC_DRIVER_KEY_NO_CODE ? -1L : (long)key->macVirtual;
}

+ (long)keyUsageNamed:(NSString*)name {
	const BtrcDriverKey* key = btrcDriverKeyNamed(name.UTF8String);
	return key == NULL ? 0L : (long)key->usage;
}

+ (NSString*)keyCanonicalName:(NSString*)name {
	const BtrcDriverKey* key = btrcDriverKeyNamed(name.UTF8String);
	return key == NULL ? nil : [NSString stringWithUTF8String:key->name];
}
@end
