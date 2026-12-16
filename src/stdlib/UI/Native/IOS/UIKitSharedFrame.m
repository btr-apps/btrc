#import "../SharedFrameIOSurface.h"
#import "../Shim/SharedFrame.h"
#import "SharedFrameXPC.h"
#import "UIKitShimPrivate.h"
#import <CoreImage/CoreImage.h>
#import <dispatch/dispatch.h>

/* Call the out-of-line dispatch_once. The SDK maps dispatch_once to an inline
 * wrapper ending in __builtin_assume(*predicate == ~0l), but on arm64
 * libdispatch can leave a quiescence generation in the predicate just after
 * the first call, so the assumption is false and clang 21's UBSan aborts.
 * The exported function has the same once-only semantics without it. */
#undef dispatch_once

/* Each occupied slot owns one retain. A successful take passes it to the
 * presenter. The session releases anything still queued at disconnect. */
@interface BTRCFrameSession : NSObject {
@public
	SharedFrameQueue queue;
	pid_t producer;
	unsigned int control;
@private
	IOSurface *_slots[FRAME_SLOT_COUNT];
}
- (BOOL)offer:(IOSurface *)surface;
- (IOSurface *)takeRetained;
@end

@implementation BTRCFrameSession
- (BOOL)offer:(IOSurface *)surface {
	int slot = frameOfferSlot(&queue);
	if (slot < 0) { return NO; }
	[surface retain];
	[_slots[slot] release];
	_slots[slot] = surface;
	return YES;
}
- (IOSurface *)takeRetained {
	int slot = frameTakeSlot(&queue);
	if (slot < 0) { return nil; }
	IOSurface *surface = _slots[slot];
	_slots[slot] = nil;
	return surface;
}
- (void)dealloc {
	for (int slot = 0; slot < FRAME_SLOT_COUNT; slot++) { [_slots[slot] release]; }
	[super dealloc];
}
@end

static void pushFrameWake(unsigned int window, unsigned int control) {
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED;
	event.window = window;
	event.control = control;
	btrcUIKitPush(&event, NULL);
}

/* XPC delivers on its own queue. The application thread owns the controls.
 * No thread holds this lock while rendering or calling a remote reply. */
static NSMutableDictionary<NSString *, BTRCFrameSession *> *sessions(void) {
	static NSMutableDictionary *table;
	static dispatch_once_t once;
	dispatch_once(&once, ^{ table = [NSMutableDictionary new]; });
	return table;
}

@implementation BTRCSharedFrameService
- (void)deliverFrame:(IOSurface *)surface toEndpoint:(NSString *)address reply:(void (^)(BOOL))reply {
	NSXPCConnection *caller = NSXPCConnection.currentConnection;
	BOOL accepted = NO;
	unsigned int window = 0, control = 0;
	if (caller && address && surface) {
		@synchronized (sessions()) {
			BTRCFrameSession *session = [sessions() objectForKey:address];
			if (session && session->producer == caller.processIdentifier &&
				btrcSharedFrameIOSurface((__bridge IOSurfaceRef)surface) && [session offer:surface]) {
				accepted = YES;
				window = session->queue.window;
				control = session->control;
			}
		}
	}
	/* The queue takes events from any thread. With no window the count waits. */
	if (window) { pushFrameWake(window, control); }
	reply(accepted);
}
@end

@interface BTRCFramePicture : UIImageView {
	char _endpoint[37];
}
@property(nonatomic, copy) NSString *address;
@property(nonatomic) int frameWidth;
@property(nonatomic) int frameHeight;
@property(nonatomic) unsigned int identifier;
@property(nonatomic) BOOL announcing;
@property(nonatomic) unsigned int window;
- (void)disconnect;
- (const char *)listen:(int)producerPid;
@end

@implementation BTRCFramePicture
- (const char *)listen:(int)producerPid {
	[self disconnect];
	if (producerPid <= 0) { return NULL; }
	NSString *address = NSUUID.UUID.UUIDString;
	if (![address getCString:_endpoint maxLength:sizeof(_endpoint) encoding:NSASCIIStringEncoding]) { return NULL; }
	BTRCFrameSession *session = [[BTRCFrameSession new] autorelease];
	if (!session) { return NULL; }
	session->producer = producerPid;
	session->control = _identifier;
	frameAnnouncements(&session->queue, _announcing, _window);
	self.address = address;
	@synchronized (sessions()) { [sessions() setObject:session forKey:address]; }
	return _endpoint;
}
- (void)disconnect {
	if (_address) {
		@synchronized (sessions()) { [sessions() removeObjectForKey:_address]; }
		self.address = nil;
	}
	self.image = nil;
	_frameWidth = _frameHeight = 0;
}
- (void)dealloc {
	[self disconnect];
	[super dealloc];
}
@end

static BTRCFramePicture *picture(BtrcShimControl *control) {
	return (BTRCFramePicture *)btrcUIKitControl(control)->view;
}

const char *btrcShimFrameTransport(void) { return "iosurface-xpc"; }

BtrcShimControl *btrcShimFrameCreate(unsigned int identifier) {
	__block BtrcShimControl *control = NULL;
	btrcUIKitOnMain(^{
		BTRCFramePicture *view = [[[BTRCFramePicture alloc] initWithFrame:CGRectZero] autorelease];
		view.contentMode = UIViewContentModeScaleAspectFit;
		view.identifier = identifier;
		control = btrcUIKitControlAdopt(BTRC_UIKIT_PICTURE, identifier, view);
	});
	return control;
}

const char *btrcShimFrameListen(BtrcShimControl *control, int producerPid) {
	__block const char *result = NULL;
	btrcUIKitOnMain(^{ result = [picture(control) listen:producerPid]; });
	return result;
}

void btrcShimFrameDisconnect(BtrcShimControl *control) {
	btrcUIKitOnMain(^{ [picture(control) disconnect]; });
}

bool btrcShimFramePresent(BtrcShimControl *control) {
	__block bool accepted = false;
	btrcUIKitOnMain(^{
		BTRCFramePicture *view = picture(control);
		if (!view.address) { return; }
		IOSurface *surface;
		@synchronized (sessions()) {
			BTRCFrameSession *session = [sessions() objectForKey:view.address];
			surface = [session takeRetained];
		}
		if (surface) {
			CIImage *image = [CIImage imageWithIOSurface:(IOSurfaceRef)surface];
			if (image) {
				view.image = [UIImage imageWithCIImage:image];
				view.frameWidth = (int)surface.width;
				view.frameHeight = (int)surface.height;
				accepted = YES;
			}
			[surface release];
		}
	});
	return accepted;
}

void btrcShimFrameAnnounce(BtrcShimControl *control, bool announcing, unsigned int window) {
	btrcUIKitOnMain(^{
		BTRCFramePicture *view = picture(control);
		view.announcing = announcing;
		view.window = announcing ? window : 0;
		if (!view.address) { return; }
		unsigned int waiting = 0;
		@synchronized (sessions()) {
			BTRCFrameSession *session = [sessions() objectForKey:view.address];
			if (session) {
				frameAnnouncements(&session->queue, announcing, window);
				waiting = session->queue.announcements;
			}
		}
		if (waiting && view.window) { pushFrameWake(view.window, view.identifier); }
	});
}

bool btrcShimFrameTakeAnnouncement(BtrcShimControl *control) {
	__block bool taken = false;
	btrcUIKitOnMain(^{
		BTRCFramePicture *view = picture(control);
		if (!view.address) { return; }
		@synchronized (sessions()) {
			BTRCFrameSession *session = [sessions() objectForKey:view.address];
			taken = session && frameTakeAnnouncement(&session->queue);
		}
	});
	return taken;
}

int btrcShimFrameWidth(BtrcShimControl *control) {
	__block int width;
	btrcUIKitOnMain(^{ width = picture(control).frameWidth; });
	return width;
}

int btrcShimFrameHeight(BtrcShimControl *control) {
	__block int height;
	btrcUIKitOnMain(^{ height = picture(control).frameHeight; });
	return height;
}
