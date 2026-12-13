#import "AppKitFrameReceiver.h"
#import "AppKitSharedFrame.h"
#import <QuartzCore/QuartzCore.h>
#include <dispatch/dispatch.h>
#include <objc/message.h>
#include <servers/bootstrap.h>

/* Frames held for a target that has been told about them and not shown yet. */
enum { ANNOUNCED_FRAME_LIMIT = 2 };

#if __has_feature(objc_arc)
#define BTRC_BRIDGE_ID(cf) ((__bridge id)(cf))
#define BTRC_BRIDGE_VOID(obj) ((__bridge void *)(obj))
#else
#define BTRC_BRIDGE_ID(cf) ((id)(cf))
#define BTRC_BRIDGE_VOID(obj) ((void *)(obj))
#endif

@implementation BTRCSharedFrameHost {
	mach_port_t _port;
	pid_t _producer;
	/* Direct CALayer presenting IOSurfaceRef via layer.contents with zero
	 * per-frame CVPixelBuffer or CMSampleBuffer allocations. */
	CALayer *_display;
	IOSurfaceRef _presented;
	int _width;
	int _height;
	unsigned long long _bufferId;
	dispatch_source_t _source;
	BOOL _sourceSuspended;
	BOOL *_sourceOwnsPort;
	BOOL _announcing;
	IOSurfaceRef _held[ANNOUNCED_FRAME_LIMIT];
	int _heldCount;
	int _announcements;
	/* Zero-copy multi-view mirroring: mirrors share the primary's IOSurfaceRef
	 * directly on their own CALayer without copying pixels or holding a second
	 * Mach receive port. Entries are non-retaining NSValues so closing a mirror
	 * view detaches cleanly without extending its lifetime. */
	BTRCSharedFrameHost *_mirrorParent;
	NSMutableArray<NSValue *> *_mirrors;
}

+ (instancetype)makeView {
#if __has_feature(objc_arc)
	return [self new];
#else
	return [[self new] autorelease];
#endif
}

- (CALayer *)ensureDisplayLayer {
	if (_display) { return _display; }
	CALayer *layer = [CALayer layer];
	layer.contentsGravity = kCAGravityResizeAspect;
	layer.autoresizingMask = kCALayerWidthSizable | kCALayerHeightSizable;
	layer.masksToBounds = YES;
	layer.actions = @{
		@"contents": [NSNull null],
		@"bounds": [NSNull null],
		@"position": [NSNull null],
	};
	self.wantsLayer = YES;
	layer.frame = self.bounds;
	[self.layer addSublayer:layer];
	_display = layer;
#if !__has_feature(objc_arc)
	[_display retain];
#endif
	return _display;
}

- (void)clearDisplayLayer {
	if (!_display) { return; }
	_display.contents = nil;
	[_display removeFromSuperlayer];
#if !__has_feature(objc_arc)
	[_display release];
#endif
	_display = nil;
}

- (void)layout {
	[super layout];
	if (_display) {
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		_display.frame = self.bounds;
		[CATransaction commit];
	}
}

/* Updates this view's CALayer contents directly from an IOSurfaceRef. Must be
 * called inside a CATransaction with actions disabled. */
- (void)applySurface:(nullable IOSurfaceRef)surface width:(int)width height:(int)height bufferId:(unsigned long long)bufferId {
	CALayer *layer = surface ? [self ensureDisplayLayer] : _display;
	if (layer) {
		id next = surface ? BTRC_BRIDGE_ID(surface) : nil;
		if (next && layer.contents == next) {
			/* Re-presenting the same IOSurface object must still mark the layer dirty. */
			layer.contents = nil;
		}
		layer.contents = next;
	}
	_width = width;
	_height = height;
	_bufferId = bufferId;
}

- (void)addMirror:(BTRCSharedFrameHost *)mirror {
	if (!mirror || mirror == self) { return; }
	if (!_mirrors) { _mirrors = [NSMutableArray new]; }
	[_mirrors addObject:[NSValue valueWithNonretainedObject:mirror]];
}

- (void)removeMirror:(BTRCSharedFrameHost *)mirror {
	if (!_mirrors || !mirror) { return; }
	for (NSInteger i = (NSInteger)_mirrors.count - 1; i >= 0; i--) {
		if (_mirrors[(NSUInteger)i].nonretainedObjectValue == BTRC_BRIDGE_VOID(mirror)) {
			[_mirrors removeObjectAtIndex:(NSUInteger)i];
		}
	}
}

- (nullable BTRCSharedFrameHost *)createMirrorView {
	if (_mirrorParent) { return [_mirrorParent createMirrorView]; }
	BTRCSharedFrameHost *mirror = [BTRCSharedFrameHost makeView];
	if (!mirror) { return nil; }
	mirror->_mirrorParent = self;
	[self addMirror:mirror];
	if (_presented) {
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		[mirror applySurface:_presented width:_width height:_height bufferId:_bufferId];
		[CATransaction commit];
	}
	return mirror;
}

/* While it watches, the source owns the receive right: a cancelled source may
 * still be registered with the kernel, so its cancel handler is the one place
 * the right can be released. Stopping the watch alone takes the right back. */
- (void)watchPort {
	if (_source || !_port || !_announcing) { return; }
	mach_port_t port = _port;
	dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, port, 0, dispatch_get_main_queue());
	if (!source) { return; }
#if __has_feature(objc_arc)
	__weak BTRCSharedFrameHost *host = self;
#else
	__block BTRCSharedFrameHost *host = self;
#endif
	dispatch_source_set_event_handler(source, ^{ [host receivePublished:source]; });
	BOOL *ownsPort = malloc(sizeof *ownsPort);
	if (!ownsPort) {
#if !__has_feature(objc_arc)
		dispatch_release(source);
#endif
		return;
	}
	*ownsPort = YES;
	dispatch_source_set_cancel_handler(source, ^{
		if (*ownsPort) { mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1); }
		free(ownsPort);
	});
	_sourceOwnsPort = ownsPort;
	_source = source;
	_sourceSuspended = NO;
	dispatch_resume(source);
}

/* Stop watching. The port stays open only when the caller keeps listening. */
- (void)unwatchPort:(BOOL)keepPort {
	dispatch_source_t source = _source;
	if (!source) { return; }
	_source = NULL;
	if (keepPort) { *_sourceOwnsPort = NO; }
	_sourceOwnsPort = NULL;
	if (_sourceSuspended) { dispatch_resume(source); _sourceSuspended = NO; }
	dispatch_source_cancel(source);
#if !__has_feature(objc_arc)
	dispatch_release(source);
#endif
}

/* Main queue. Move published frames from the port into the held slots and
 * tell the target once for each. A full hold stops the source, so the port's
 * own two-message queue fills and the producer's send times out. */
- (void)receivePublished:(dispatch_source_t)source {
	if (source != _source) { return; }
	int accepted = 0;
	while (_heldCount < ANNOUNCED_FRAME_LIMIT) {
		IOSurfaceRef surface = NULL;
		if (!receiveMessage(_port, _producer, &surface)) { break; }
		if (!surface) { continue; }
		if (!btrcSharedFrameIOSurface(surface)) { releaseReceivedFrame(surface); continue; }
		_held[_heldCount++] = surface;
		accepted++;
	}
	if (_heldCount == ANNOUNCED_FRAME_LIMIT && !_sourceSuspended) { dispatch_suspend(source); _sourceSuspended = YES; }
	_announcements += accepted;
	id target = _target;
	SEL action = _action;
	if (accepted && target && action) { ((void (*)(id, SEL, id))objc_msgSend)(target, action, self); }
}

- (void)setAnnouncing:(BOOL)announcing {
	if (_mirrorParent || _announcing == announcing) { return; }
	_announcing = announcing;
	if (announcing) { [self watchPort]; }
	else { [self unwatchPort:YES]; _announcements = 0; }
}

- (BOOL)takeAnnouncement {
	if (_announcements <= 0) { return NO; }
	_announcements--;
	return YES;
}

- (NSString *)listenToProcess:(int)pid {
	if (_mirrorParent || pid <= 0) { return nil; }
	NSString *name = [@"org.btrc.frame." stringByAppendingString:NSUUID.UUID.UUIDString];
	mach_port_t port = MACH_PORT_NULL;
	if (bootstrap_check_in(bootstrap_port, name.UTF8String, &port) != KERN_SUCCESS) { return nil; }
	mach_port_limits_t limits = { .mpl_qlimit = 2 };
	if (mach_port_set_attributes(mach_task_self(), port, MACH_PORT_LIMITS_INFO,
		(mach_port_info_t)&limits, MACH_PORT_LIMITS_INFO_COUNT) != KERN_SUCCESS) {
		mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1);
		return nil;
	}
	[self disconnect];
	[self ensureDisplayLayer];
	_port = port;
	_producer = pid;
	[self watchPort];
	return name;
}

- (BOOL)presentPending {
	if (_mirrorParent || !_port) { return NO; }
	IOSurfaceRef surface = NULL;
	if (_heldCount > 0) {
		surface = _held[0];
		_heldCount--;
		for (int i = 0; i < _heldCount; i++) { _held[i] = _held[i + 1]; }
		if (_sourceSuspended && _source) { _sourceSuspended = NO; dispatch_resume(_source); }
	} else if (!_source) {
		surface = receiveFrame(_port, _producer);
	}
	if (!surface) { return NO; }
	if (!btrcSharedFrameIOSurface(surface)) {
		releaseReceivedFrame(surface);
		return NO;
	}
	int w = (int)IOSurfaceGetWidth(surface);
	int h = (int)IOSurfaceGetHeight(surface);
	unsigned long long bid = (unsigned long long)IOSurfaceGetID(surface);

	/* Present directly onto CALayer.contents (and all mirrors) inside one
	 * disabled-actions transaction: zero CVPixelBuffer/CMSampleBuffer allocs. */
	[CATransaction begin];
	[CATransaction setDisableActions:YES];
	[self applySurface:surface width:w height:h bufferId:bid];
	if (_mirrors) {
		for (NSValue *entry in _mirrors) {
			BTRCSharedFrameHost *mirror = (BTRCSharedFrameHost *)entry.nonretainedObjectValue;
			if (mirror) {
				[mirror applySurface:surface width:w height:h bufferId:bid];
			}
		}
	}
	[CATransaction commit];

	/* Transfer the received surface's retain + use count to _presented, then
	 * release the previous surface so IOSurfaceIsInUse drops once replaced. */
	IOSurfaceRef previous = _presented;
	_presented = surface;
	if (previous) { releaseReceivedFrame(previous); }
	return YES;
}

- (int)frameWidth { return _width; }
- (int)frameHeight { return _height; }
- (unsigned long long)frameBufferId { return _bufferId; }

- (void)disconnect {
	if (_mirrorParent) {
		[_mirrorParent removeMirror:self];
		_mirrorParent = nil;
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		[self clearDisplayLayer];
		[CATransaction commit];
		_width = _height = 0;
		_bufferId = 0;
		return;
	}
	if (_source) { [self unwatchPort:NO]; }
	else if (_port) { mach_port_mod_refs(mach_task_self(), _port, MACH_PORT_RIGHT_RECEIVE, -1); }
	_port = MACH_PORT_NULL;
	while (_heldCount > 0) { releaseReceivedFrame(_held[--_heldCount]); }
	_announcements = 0;
	[CATransaction begin];
	[CATransaction setDisableActions:YES];
	[self clearDisplayLayer];
	if (_mirrors) {
		for (NSValue *entry in _mirrors) {
			BTRCSharedFrameHost *mirror = (BTRCSharedFrameHost *)entry.nonretainedObjectValue;
			if (mirror) { [mirror applySurface:NULL width:0 height:0 bufferId:0]; }
		}
	}
	[CATransaction commit];
	if (_presented) {
		releaseReceivedFrame(_presented);
		_presented = NULL;
	}
	_width = _height = 0;
	_bufferId = 0;
}

- (void)dealloc {
	_target = nil;
	if (_mirrorParent) {
		[self disconnect];
	} else {
		[self disconnect];
		if (_mirrors) {
			for (NSValue *entry in _mirrors) {
				BTRCSharedFrameHost *mirror = (BTRCSharedFrameHost *)entry.nonretainedObjectValue;
				if (mirror) { mirror->_mirrorParent = nil; }
			}
			[_mirrors removeAllObjects];
#if !__has_feature(objc_arc)
			[_mirrors release];
#endif
			_mirrors = nil;
		}
	}
#if !__has_feature(objc_arc)
	[super dealloc];
#endif
}
@end
