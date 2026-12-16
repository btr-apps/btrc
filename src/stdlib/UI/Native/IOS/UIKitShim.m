/* The UIKit side of the shim provider, for iOS and iPadOS; ../Shim/Shim.h is
 * the contract.
 *
 * UIKit owns the process: btrcUIKitMain is the program's entry (an app links
 * with -e _btrcUIKitMain), enters UIApplicationMain on the main thread and
 * never returns. The program's own main runs on a thread of its own. Each
 * function of the contract does its work on the main thread and returns when
 * that is done; what a person does comes back as events pushed onto the
 * queue below, which the program polls. No callback enters BTRC.
 *
 * A window is a UIWindow of the scene the program's windows live in, and
 * the scene gives it the whole of itself: the last window shown is the one
 * on the screen. Its content keeps clear of the bars and the sensor housing
 * (the safe area), and is a whole number of points each way. */
#import "UIKitShimPrivate.h"
#include "../Shim/ShimInjectUtil.h"
#include "../Shim/FolderDialogAdapter.h"

#import <CoreText/CoreText.h>
#import <GameController/GameController.h>
#import <QuartzCore/CAMetalLayer.h>
#import <QuartzCore/QuartzCore.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static void appleAddExtension(void* types, void* seen, const char* text, size_t length);
static const char* uiKitPickedPath(void* urls, int index, bool folder);
static void uiKitSetModifiers(unsigned int modifiers);
static bool uiKitPlacePointer(void* native, bool held, double* x, double* y);
static bool btrcUIKitMouseTellsButtons(void);
static bool uiKitTitleMatches(void* owner, void* name) {
	return [((BtrcUIKitWindow*)owner)->title isEqualToString:(NSString*)name];
}
static void uiKitPathPoint(void* path, bool move, double x, double y);
#include "../Apple/FilePickerPolicy.generated.h"
#include "UIKitShimPolicy.generated.h"

static bool shimEventAllowed(const void* source, unsigned int index);
static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool eventRecord);
static void shimReadEvent(unsigned int slot, void* output, const char* text);
static unsigned int shimEventType(unsigned int slot);
static unsigned int shimEventWindow(unsigned int slot);
static void shimShiftEvent(unsigned int from, unsigned int to);
#include "../Shim/ShimEventQueuePolicy.generated.h"

struct BtrcShimFileDialog {
	pthread_mutex_t lock;
	UIKitSelection selection;
	id delegate;
	UIViewController* picker;
};

static pthread_mutex_t btrcUIKitScopedLock = PTHREAD_MUTEX_INITIALIZER;
static NSMutableArray<NSURL*>* btrcUIKitScopedURLs;
static bool btrcUIKitScopedCleanupRegistered;

static void btrcUIKitReleaseSecurityScopes(void) {
	pthread_mutex_lock(&btrcUIKitScopedLock);
	for (NSURL* url in btrcUIKitScopedURLs) {
		[url stopAccessingSecurityScopedResource];
	}
	[btrcUIKitScopedURLs release];
	btrcUIKitScopedURLs = nil;
	pthread_mutex_unlock(&btrcUIKitScopedLock);
}

static void btrcUIKitAcquireSecurityScope(NSURL* url) {
	if (url == nil) { return; }
	pthread_mutex_lock(&btrcUIKitScopedLock);
	if (btrcUIKitScopedURLs == nil) {
		btrcUIKitScopedURLs = [[NSMutableArray alloc] init];
	}
	if (!btrcUIKitScopedCleanupRegistered) {
		btrcUIKitScopedCleanupRegistered = true;
		atexit(btrcUIKitReleaseSecurityScopes);
	}
	BOOL alreadyHeld = NO;
	for (NSURL* held in btrcUIKitScopedURLs) {
		if ([held.path isEqualToString:url.path]) {
			alreadyHeld = YES;
			break;
		}
	}
	if (!alreadyHeld && [url startAccessingSecurityScopedResource]) {
		[btrcUIKitScopedURLs addObject:url];
	}
	pthread_mutex_unlock(&btrcUIKitScopedLock);
}

static struct {
	BtrcShimEvent events[SHIM_QUEUE_CAPACITY];
	ShimEventQueue queue;
	pthread_mutex_t lock;
	pthread_cond_t arrived;
	unsigned long serial;
} btrcUIKitQueue = {.lock = PTHREAD_MUTEX_INITIALIZER, .arrived = PTHREAD_COND_INITIALIZER};

/* Whether a scene has connected for the program's windows; the scene itself
 * is the main thread's. */
static struct {
	pthread_mutex_t lock;
	pthread_cond_t changed;
	bool connected;
} btrcUIKitSession = {.lock = PTHREAD_MUTEX_INITIALIZER, .changed = PTHREAD_COND_INITIALIZER};

static pthread_t btrcUIKitThread;
static bool btrcUIKitRunning;
static bool btrcUIKitStarted;
static char btrcUIKitFailure[160];
static int btrcUIKitArgumentCount;
static char** btrcUIKitArguments;
static char btrcUIKitOutput[1024];
static volatile unsigned int btrcUIKitModifiers;
static void uiKitSetModifiers(unsigned int modifiers) { btrcUIKitModifiers = modifiers; }
static BtrcShimLiveResizeFn btrcUIKitLiveResize;
static int btrcUIKitCursorKind = BTRC_SHIM_CURSOR_DEFAULT;
static UIKitDynamicRange btrcUIKitRange;

/* The main thread's. */
/* A frame can never occupy more slots than the event queue. Reserve one
 * scratch buffer for all windows. Only live contacts touch these pages. */
static UIKitTouch btrcUIKitTouches[SHIM_QUEUE_CAPACITY];
static UIKitContact btrcUIKitContactSlots[SHIM_QUEUE_CAPACITY];
static UIKitContacts btrcUIKitContacts = {.slots = btrcUIKitContactSlots, .capacity = SHIM_QUEUE_CAPACITY};
static UIWindowScene* btrcUIKitScene;
static UIKitScene btrcUIKitStage;
static BOOL btrcUIKitDark = YES;

void btrcUIKitFail(const char* message) { snprintf(btrcUIKitFailure, sizeof btrcUIKitFailure, "%s", message); }

const char* btrcShimError(void) { return btrcUIKitFailure; }

void btrcUIKitOnMain(void (^work)(void)) {
	if (pthread_main_np() != 0) { work(); return; }
	dispatch_sync(dispatch_get_main_queue(), work);
}

NSString* btrcUIKitString(const char* text) {
	NSString* string = text == NULL ? nil : [[NSString alloc] initWithUTF8String:text];
	return string != nil ? string : [[NSString alloc] init];
}

/* The queue. */

static bool shimEventAllowed(const void* source, unsigned int index) {
	(void)source;
	(void)index;
	return true;
}

static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool eventRecord) {
	uiKitWriteEvent(&btrcUIKitQueue.events[slot], source, index, eventRecord);
}

static void shimReadEvent(unsigned int slot, void* output, const char* text) {
	BtrcShimEvent* event = output;
	*event = btrcUIKitQueue.events[slot];
	event->text = text;
}

static unsigned int shimEventType(unsigned int slot) { return btrcUIKitQueue.events[slot].type; }
static unsigned int shimEventWindow(unsigned int slot) { return btrcUIKitQueue.events[slot].window; }
static void shimShiftEvent(unsigned int from, unsigned int to) { btrcUIKitQueue.events[to] = btrcUIKitQueue.events[from]; }

static bool btrcUIKitPublish(const void* events, unsigned int count, const char* text, bool touch) {
	pthread_mutex_lock(&btrcUIKitQueue.lock);
	bool queued = shimEnqueue(&btrcUIKitQueue.queue, events, count, text, touch);
	btrcUIKitQueue.serial += count;
	pthread_cond_broadcast(&btrcUIKitQueue.arrived);
	pthread_mutex_unlock(&btrcUIKitQueue.lock);
	return queued;
}

bool btrcUIKitPush(const BtrcShimEvent* event, const char* text) {
	return btrcUIKitPublish(event, 1u, text, false);
}

void btrcUIKitPushWindow(BtrcUIKitWindow* window, unsigned int type) {
	uiKitNotify(window->identifier, type, NULL);
}

void btrcUIKitPushControl(BtrcUIKitControl* control, unsigned int type, int data, double value, NSString* text) {
	uiKitControl(control->window == nil ? 0u : control->window->identifier, control->identifier, type, data, value, text.UTF8String);
}

/* The main thread runs by itself: there is nothing to let run before looking. */
int btrcShimPollEvent(BtrcShimEvent* out) {
	pthread_mutex_lock(&btrcUIKitQueue.lock);
	int popped = shimDequeue(&btrcUIKitQueue.queue, out);
	pthread_mutex_unlock(&btrcUIKitQueue.lock);
	return popped;
}

static struct timespec btrcUIKitDeadline(int milliseconds) {
	struct timespec deadline;
	clock_gettime(CLOCK_REALTIME, &deadline);
	uiKitDeadline(&deadline.tv_sec, &deadline.tv_nsec, milliseconds);
	return deadline;
}

int btrcShimWaitEvent(BtrcShimEvent* out, int timeoutMilliseconds) {
	pthread_mutex_lock(&btrcUIKitQueue.lock);
	if (btrcUIKitQueue.queue.count == 0u) {
		if (timeoutMilliseconds < 0) { pthread_cond_wait(&btrcUIKitQueue.arrived, &btrcUIKitQueue.lock); }
		else if (timeoutMilliseconds > 0) {
			struct timespec deadline = btrcUIKitDeadline(timeoutMilliseconds);
			pthread_cond_timedwait(&btrcUIKitQueue.arrived, &btrcUIKitQueue.lock, &deadline);
		}
	}
	int popped = shimDequeue(&btrcUIKitQueue.queue, out);
	pthread_mutex_unlock(&btrcUIKitQueue.lock);
	return popped;
}

bool btrcShimPushWake(void) { return uiKitNotify(0u, BTRC_SHIM_EVENT_USER, NULL); }

/* iOS brings an app forward only at the person's request. */
bool btrcShimApplicationActivate(void) { return false; }

static unsigned int btrcUIKitModifierBits(UIKeyModifierFlags flags) {
	return ((flags & UIKeyModifierShift) != 0 ? BTRC_SHIM_MOD_SHIFT : 0u) | ((flags & UIKeyModifierControl) != 0 ? BTRC_SHIM_MOD_CTRL : 0u) | ((flags & UIKeyModifierAlternate) != 0 ? BTRC_SHIM_MOD_ALT : 0u) |
		((flags & UIKeyModifierCommand) != 0 ? BTRC_SHIM_MOD_GUI : 0u);
}

unsigned int btrcShimModState(void) { return btrcUIKitModifiers; }

/* Windows. */

static BtrcUIKitWindow* btrcUIKitTop(void) { return uiKitTop(&btrcUIKitStage); }

/* The alert on show, and what the program's thread waits on for it. */
static UIAlertController* btrcUIKitAlert;
static dispatch_semaphore_t btrcUIKitAlertDismissed;

static void btrcUIKitAlertFinished(void) {
	if (btrcUIKitAlert == nil) { return; }
	[btrcUIKitAlert release];
	btrcUIKitAlert = nil;
	dispatch_semaphore_signal(btrcUIKitAlertDismissed);
}

/* YES when the key was the alert's: Return and Escape dismiss it. */
static BOOL btrcUIKitAlertKeyDown(unsigned int key) {
	if (btrcUIKitAlert == nil) { return NO; }
	if (!uiKitDismissCommand(key)) { return NO; }
	if (!btrcUIKitAlert.beingDismissed) { [btrcUIKitAlert dismissViewControllerAnimated:YES completion:^{ btrcUIKitAlertFinished(); }]; }
	return YES;
}

static BOOL btrcUIKitPointerAttached = NO;

static void uiKitPathPoint(void* path, bool move, double x, double y) {
	if (move) { [(UIBezierPath*)path moveToPoint:CGPointMake(x, y)]; }
	else { [(UIBezierPath*)path addLineToPoint:CGPointMake(x, y)]; }
}

/* The view a window's drawn content is presented on: a CAMetalLayer in the
 * view's first subview, beneath the controls' slots, which are the subviews
 * after it. The layer is its own and no view's backing layer, because the
 * program's thread configures and presents it, and UIKit lets only the main
 * thread touch a layer a view answers for. */
#if defined(__IPHONE_13_4)
@interface BtrcUIKitPointerDelegate : NSObject <UIPointerInteractionDelegate>
@end

static UIBezierPath* btrcUIKitCrosshairPath(void) {
	UIBezierPath* path = [UIBezierPath bezierPathWithRect:CGRectMake(-8.0, -1.0, 16.0, 2.0)];
	[path appendPath:[UIBezierPath bezierPathWithRect:CGRectMake(-1.0, -8.0, 2.0, 16.0)]];
	return path;
}

@implementation BtrcUIKitPointerDelegate
- (UIPointerStyle *)pointerInteraction:(UIPointerInteraction *)interaction styleForRegion:(UIPointerRegion *)region API_AVAILABLE(ios(13.4)) {
	(void)interaction;
	(void)region;
	int kind = btrcUIKitCursorKind;
	CGFloat radius = uiKitPointerRadius(kind);
	if (radius > 0.0) {
		CGRect box = CGRectMake(-radius, -radius, radius * 2.0, radius * 2.0);
		return [UIPointerStyle styleWithShape:[UIPointerShape shapeWithRoundedRect:box cornerRadius:radius] constrainedAxes:UIAxisNeither];
	}
	switch (kind) {
	case BTRC_SHIM_CURSOR_TEXT:
		return [UIPointerStyle styleWithShape:[UIPointerShape beamWithPreferredLength:18.0 axis:UIAxisVertical] constrainedAxes:UIAxisNeither];
	case BTRC_SHIM_CURSOR_COPY:
	case BTRC_SHIM_CURSOR_CROSSHAIR:
		return [UIPointerStyle styleWithShape:[UIPointerShape shapeWithPath:btrcUIKitCrosshairPath()] constrainedAxes:UIAxisNeither];
	case BTRC_SHIM_CURSOR_RESIZE_EW:
	case BTRC_SHIM_CURSOR_RESIZE_NS:
	case BTRC_SHIM_CURSOR_RESIZE_NWSE:
	case BTRC_SHIM_CURSOR_RESIZE_NESW: {
		UIBezierPath* path = [UIBezierPath bezierPath];
		if (uiKitResizePath(path, kind)) { [path closePath]; }
		return [UIPointerStyle styleWithShape:[UIPointerShape shapeWithPath:path] constrainedAxes:UIAxisNeither];
	}
	case BTRC_SHIM_CURSOR_NONE:
		return [UIPointerStyle hiddenPointerStyle];
	default:
		return [UIPointerStyle systemPointerStyle];
	}
}
@end
static BtrcUIKitPointerDelegate *btrcUIKitPointerDelegate = nil;
#endif

@interface BtrcUIKitContentView : UIView {
@public
	CAMetalLayer* metal;
	UIView* surface;
#if defined(__IPHONE_13_4)
	UIPointerInteraction* pointerInteraction;
#endif
}
@end

@implementation BtrcUIKitContentView
- (instancetype)initWithFrame:(CGRect)frame {
	self = [super initWithFrame:frame];
	if (self == nil) { return nil; }
	surface = [[UIView alloc] initWithFrame:self.bounds];
	surface.userInteractionEnabled = NO;
	metal = [[CAMetalLayer alloc] init];
	metal.opaque = YES;
	metal.frame = surface.bounds;
	/* It follows the view at once: nothing of it animates. */
	metal.actions = @{@"bounds" : NSNull.null, @"position" : NSNull.null, @"contents" : NSNull.null, @"contentsScale" : NSNull.null, @"hidden" : NSNull.null};
	[surface.layer addSublayer:metal];
	[self addSubview:surface];
#if defined(__IPHONE_13_4)
	if (@available(iOS 13.4, *)) {
		if (btrcUIKitPointerDelegate == nil) {
			btrcUIKitPointerDelegate = [[BtrcUIKitPointerDelegate alloc] init];
		}
		pointerInteraction = [[UIPointerInteraction alloc] initWithDelegate:btrcUIKitPointerDelegate];
		[self addInteraction:pointerInteraction];
	}
#endif
	return self;
}

- (void)dealloc {
#if defined(__IPHONE_13_4)
	if (pointerInteraction != nil) {
		[self removeInteraction:pointerInteraction];
		[pointerInteraction release];
	}
#endif
	[metal removeFromSuperlayer];
	[metal release];
	[surface release];
	[super dealloc];
}

- (void)layoutSubviews {
	[super layoutSubviews];
	if (!CGRectEqualToRect(surface.frame, self.bounds)) { surface.frame = self.bounds; }
	if (!CGRectEqualToRect(metal.frame, surface.bounds)) { metal.frame = surface.bounds; }
}
@end

/* A window's root: it fills the scene, keeps the content inside the safe
 * area, and hears the keyboard's close request. UIKit asks it what the
 * window's modes want of the system. */
@interface BtrcUIKitController : UIViewController {
@public
	BtrcUIKitWindow* owner;
}
@end

@interface BtrcUIKitRootController : BtrcUIKitController {
@public
	/* BTRC_SHIM_WINDOW_MODE_FULL_SCREEN is on: no status bar, and the home
	 * indicator hides itself. */
	BOOL fullScreen;
	/* The window asks for the pointer lock, or has it. */
	BOOL lockWanted;
}
@end

@interface BtrcUIKitSheetController : BtrcUIKitController <UIAdaptivePresentationControllerDelegate>
@end

/* The UIWindow itself: what a person does reaches the program's queue before
 * any view acts on it. */
@interface BtrcUIKitNativeWindow : UIWindow <UIGestureRecognizerDelegate> {
@public
	BtrcUIKitWindow* owner;
	UIKitWindowState order;
	UIKitPointer pointer;
	UIKitKeyboard keyboard;
	long long lastTouch;
	unsigned long hoverGeneration;
}
- (BOOL)observePresses:(UIPressesEvent*)event;
- (void)observeHover:(UIHoverGestureRecognizer*)hover;
- (void)observeScroll:(UIPanGestureRecognizer*)scroll;
- (void)observePinch:(UIPinchGestureRecognizer*)pinch;
@end

static UIKitWindowState* btrcUIKitOrder(BtrcUIKitWindow* window) {
	return window == nil ? NULL : &((BtrcUIKitNativeWindow*)window->native)->order;
}

static BtrcUIKitWindow* btrcUIKitHost(BtrcUIKitWindow* window) {
	return uiKitHost(&btrcUIKitStage, btrcUIKitOrder(window));
}

/* The pointer lock, of which the scene has one. The main thread's.
 *
 * A window asks by having its root controller prefer the lock; the system
 * grants it or not, and says so only when the scene's UIPointerLockState
 * changes. While the lock is on, the mouse's own movement comes from
 * GameController's GCMouse. */
static UIKitLock btrcUIKitLock;

static BOOL btrcUIKitLocked(BtrcUIKitWindow* window) { return uiKitLocked(&btrcUIKitLock, window); }
static void btrcUIKitLockEnd(int reason, BOOL report);
static void btrcUIKitFocusLost(BtrcUIKitWindow* window);

static void btrcUIKitPushMode(BtrcUIKitWindow* window, int mode, BOOL on, int reason) {
	uiKitMode(window->identifier, mode, on, reason);
}

@implementation BtrcUIKitWindow
- (instancetype)initWithTitle:(NSString*)name width:(int)width height:(int)height {
	self = [super init];
	if (self == nil) { return nil; }
	title = [name copy];
	askedWidth = width;
	askedHeight = height;
	placed = [[NSMutableArray alloc] init];
	BtrcUIKitNativeWindow* window = [[BtrcUIKitNativeWindow alloc] initWithWindowScene:btrcUIKitScene];
	window->owner = self;
	identifier = uiKitRegister(&btrcUIKitStage, &window->order, self);
	native = window;
	BtrcUIKitRootController* root = [[BtrcUIKitRootController alloc] init];
	root->owner = self;
	window.rootViewController = root;
	[root release];
	window.overrideUserInterfaceStyle = btrcUIKitDark ? UIUserInterfaceStyleDark : UIUserInterfaceStyleLight;
	content = [[BtrcUIKitContentView alloc] initWithFrame:CGRectMake(0.0, 0.0, (CGFloat)width, (CGFloat)height)];
	((BtrcUIKitContentView*)content)->metal.contentsScale = btrcUIKitScene.screen.scale;
	[root.view addSubview:content];
	UIHoverGestureRecognizer* hover = [[UIHoverGestureRecognizer alloc] initWithTarget:window action:@selector(observeHover:)];
	[content addGestureRecognizer:hover];
	[hover release];
	/* A wheel and a trackpad's two fingers, never a finger on the screen. */
	UIPanGestureRecognizer* scroll = [[UIPanGestureRecognizer alloc] initWithTarget:window action:@selector(observeScroll:)];
	scroll.allowedScrollTypesMask = UIScrollTypeMaskAll;
	scroll.allowedTouchTypes = @[];
	scroll.cancelsTouchesInView = NO;
	scroll.delegate = window;
	[content addGestureRecognizer:scroll];
	[scroll release];
	/* Indirect trackpad pinch runs simultaneously alongside scroll without cancelling touches. */
	UIPinchGestureRecognizer* pinch = [[UIPinchGestureRecognizer alloc] initWithTarget:window action:@selector(observePinch:)];
	pinch.allowedTouchTypes = @[@(UITouchTypeIndirect), @(UITouchTypeIndirectPointer)];
	pinch.cancelsTouchesInView = NO;
	pinch.delegate = window;
	[content addGestureRecognizer:pinch];
	[pinch release];
	return self;
}

- (void)dealloc {
	[title release];
	[placed release];
	[sheetController release];
	[content release];
	[native release];
	free(placing);
	free(rectangles);
	[super dealloc];
}

/* One request a press of Command-W, whichever of UIKit's two ways of hearing
 * the key reaches here first. */
- (void)closeRequested {
	uiKitClose(identifier, &closeAsked, CACurrentMediaTime());
}

/* The content is the safe area's whole points, once the window has been
 * shown; a new size is the program's to hear of. */
- (void)settle {
	if (!sized) { return; }
	UIView* root = sheetController != nil ? sheetController.view : native.rootViewController.view;
	CGRect safe = root.safeAreaLayoutGuide.layoutFrame;
	CGFloat scale = sheetController != nil ? sheetController.traitCollection.displayScale : native.traitCollection.displayScale;
	CAMetalLayer* metal = ((BtrcUIKitContentView*)content)->metal;
	CGRect previous = content.frame;
	UIKitLayout layout = uiKitLayout(safe.size.width, safe.size.height, scale, previous.size.width, previous.size.height,
		metal.contentsScale, !CGPointEqualToPoint(safe.origin, previous.origin), announced);
	if (layout.updateScale) { metal.contentsScale = scale; }
	if (layout.updateFrame) {
		content.frame = CGRectMake(safe.origin.x, safe.origin.y, layout.width, layout.height);
		[content layoutIfNeeded];
	}
	if (layout.announce) {
		announced = YES;
		uiKitResized(identifier);
	}
}
@end

static UIColor* btrcUIKitWindowBackground(BtrcUIKitWindow* window, UITraitCollection* traits) {
	UIKitBackground background = uiKitBackground(btrcUIKitDark,
		window != nil && window->hasCustomAppearance, window != nil && window->customDark,
		window != nil && window->native.overrideUserInterfaceStyle == UIUserInterfaceStyleUnspecified,
		traits.userInterfaceStyle == UIUserInterfaceStyleDark);
	return [UIColor colorWithRed:background.red green:background.green blue:background.blue alpha:1.0];
}

static NSArray<UIKeyCommand*>* btrcUIKitBuildKeyCommands(void) {
	NSMutableArray<UIKeyCommand*>* commands = [NSMutableArray array];
	UIKeyCommand* close = [UIKeyCommand keyCommandWithInput:@"w" modifierFlags:UIKeyModifierCommand action:@selector(btrcCloseRequested:)];
	close.wantsPriorityOverSystemBehavior = YES;
	close.discoverabilityTitle = @"Close Window";
	[commands addObject:close];
	NSArray<UIKeyCommand*>* menuCommands = btrcUIKitMenuKeyCommands();
	if (menuCommands.count > 0u) {
		[commands addObjectsFromArray:menuCommands];
	}
	return commands;
}

@implementation BtrcUIKitController
- (void)loadView {
	UIView* view = [[UIView alloc] initWithFrame:CGRectZero];
	self.view = view;
	[view release];
}

- (void)viewDidLayoutSubviews {
	[super viewDidLayoutSubviews];
	self.view.backgroundColor = btrcUIKitWindowBackground(owner, self.traitCollection);
	[owner settle];
}

- (void)viewSafeAreaInsetsDidChange {
	[super viewSafeAreaInsetsDidChange];
	[self.view setNeedsLayout];
}

/* Command-W and menu bar shortcuts are listed here for hardware keyboards on
 * iPhone and iPad alike. */
- (NSArray<UIKeyCommand*>*)keyCommands {
	return btrcUIKitBuildKeyCommands();
}

- (void)btrcCloseRequested:(id)sender {
	(void)sender;
	if (owner != nil) { [owner closeRequested]; }
}

- (void)btrcChooseMenuCommand:(UIKeyCommand*)command {
	btrcUIKitMenuCommand(command);
}
@end

@implementation BtrcUIKitRootController
- (void)viewWillTransitionToSize:(CGSize)size withTransitionCoordinator:(id<UIViewControllerTransitionCoordinator>)coordinator {
	[super viewWillTransitionToSize:size withTransitionCoordinator:coordinator];
	BtrcUIKitWindow* win = owner;
	if (win == nil) { return; }
	btrcUIKitPushWindow(win, BTRC_SHIM_EVENT_WINDOW_LIVE_RESIZE_START);
	if (coordinator != nil) {
		[coordinator animateAlongsideTransition:nil completion:^(id<UIViewControllerTransitionCoordinatorContext> context) {
			(void)context;
			btrcUIKitPushWindow(win, BTRC_SHIM_EVENT_WINDOW_LIVE_RESIZE_END);
		}];
	} else {
		btrcUIKitPushWindow(win, BTRC_SHIM_EVENT_WINDOW_LIVE_RESIZE_END);
	}
}

- (BOOL)prefersStatusBarHidden { return fullScreen; }

- (BOOL)prefersHomeIndicatorAutoHidden { return fullScreen; }

- (UIRectEdge)preferredScreenEdgesDeferringSystemGestures { return fullScreen ? (UIRectEdgeTop | UIRectEdgeLeft | UIRectEdgeRight) : UIRectEdgeNone; }

- (BOOL)prefersPointerLocked { return lockWanted; }
@end

@implementation BtrcUIKitSheetController
- (void)presentationControllerDidDismiss:(UIPresentationController*)presentationController {
	(void)presentationController;
	BtrcUIKitWindow* window = owner;
	if (window == nil) { return; }
	owner = nil;
	btrcUIKitControlsLeave(window);
	[window->content removeFromSuperview];
	[window->native.rootViewController.view addSubview:window->content];
	UIViewController* oldSheet = window->sheetController;
	window->sheetController = nil;
	window->sheetParent = nil;
	[oldSheet release];
	bool top = uiKitRemove(&btrcUIKitStage, btrcUIKitOrder(window));
	if (top) { btrcUIKitFocusLost(window); }
	uiKitHidden(&btrcUIKitStage, window->identifier, true, top);
}
@end

static unsigned int btrcUIKitTouchPhase(UITouchPhase phase) {
	switch (phase) {
	case UITouchPhaseBegan: return BTRC_SHIM_TOUCH_BEGAN;
	case UITouchPhaseMoved: return BTRC_SHIM_TOUCH_MOVED;
	case UITouchPhaseEnded: return BTRC_SHIM_TOUCH_ENDED;
	case UITouchPhaseCancelled: return BTRC_SHIM_TOUCH_CANCELLED;
	default: return BTRC_SHIM_TOUCH_STATIONARY;
	}
}

@implementation BtrcUIKitNativeWindow
/* Publish each frame under one queue lock so a full queue cannot split it. */
- (void)observeTouches:(UIEvent*)event {
	NSSet<UITouch*>* touches = event.allTouches;
	unsigned int modifiers = btrcUIKitModifierBits(event.modifierFlags);
	if (touches.count == 0 || touches.count > SHIM_QUEUE_CAPACITY) { return; }
	CGSize surface = owner->content.bounds.size;
	UIKitFrame frame = {
		.touches = btrcUIKitTouches, .capacity = SHIM_QUEUE_CAPACITY,
		.window = owner->identifier, .modifiers = modifiers, .width = surface.width, .height = surface.height
	};
	for (UITouch* touch in touches) {
		CGPoint at = [touch locationInView:owner->content];
		UITouchType type = touch.type;
		UIKitTouch sample = {
			.object = touch, .phase = btrcUIKitTouchPhase(touch.phase), .clicks = (unsigned int)touch.tapCount,
			.direct = type == UITouchTypeDirect, .indirectPointer = type == UITouchTypeIndirectPointer,
			.indirect = type == UITouchTypeIndirect, .x = at.x, .y = at.y, .timestamp = touch.timestamp
		};
		if (!uiKitAppendTouch(&frame, &btrcUIKitContacts, &lastTouch, sample)) { return; }
	}
	btrcUIKitPublish(&frame, frame.count, NULL, true);
	bool secondary = false;
#if defined(__IPHONE_13_4)
	if (@available(iOS 13.4, *)) { secondary = (event.buttonMask & UIEventButtonMaskSecondary) != 0; }
#endif
	if (uiKitTouchPointers(&pointer, self, &frame, btrcUIKitLocked(owner), secondary)) {
		btrcUIKitPointerAttached = YES;
	}
}

- (void)leave {
	if (owner != nil) { owner->pointerInside = uiKitBoundary(owner->identifier, owner->pointerInside, false); }
}

/* Where the pointer or the finger is now; NO when that is outside the content. */
- (BOOL)pointAt:(CGPoint)at {
	hoverGeneration++;
	owner->pointerInside = uiKitBoundary(owner->identifier, owner->pointerInside, CGRectContainsPoint(owner->content.bounds, at));
	if (owner->pointerInside) { owner->pointer = at; }
	return owner->pointerInside;
}

/* The window gets first refusal. A control that handles a press keeps
 * its release too. */
- (BOOL)observePresses:(UIPressesEvent*)event {
	BOOL kept = NO;
	for (UIPress* press in event.allPresses) {
		UIKey* key = press.key;
		if (key == nil) { continue; }
		unsigned int usage = (unsigned int)key.keyCode;
		unsigned int modifiers = btrcUIKitModifierBits(key.modifierFlags);
		int action = uiKitPress(&keyboard, owner->identifier, usage, modifiers, press.phase == UIPressPhaseBegan,
			press.phase == UIPressPhaseEnded || press.phase == UIPressPhaseCancelled);
		if (action == UIKIT_TAKEN) { kept = YES; }
		if (action != UIKIT_DOWN) { continue; }
		NSString* typed = key.characters;
		if (!btrcUIKitDrawnTextActive(owner) && typed.length > 0 &&
			uiKitTextAllowed([typed characterAtIndex:0], modifiers) && ![typed hasPrefix:@"UIKeyInput"]) {
			uiKitNotify(owner->identifier, BTRC_SHIM_EVENT_TEXT_INPUT, typed.UTF8String);
		}
		unsigned int code = uiKitKey(usage);
		if (uiKitCloseCommand(usage, modifiers)) { [owner closeRequested]; }
		else if (!btrcUIKitAlertKeyDown(code) && !btrcUIKitControlsKeyDown(owner, code)) { continue; }
		uiKitTakeKey(&keyboard, usage);
		kept = YES;
	}
	return kept;
}

- (void)sendEvent:(UIEvent*)event {
	BOOL touching = owner != nil && event.type == UIEventTypeTouches;
	if (touching) { [self observeTouches:event]; }
	[super sendEvent:event];
	if (touching && pointer.primary == NULL) { btrcUIKitControlsTouchUp(); }
}

/* A pointer over the content with no button down. A hover ends when the
 * pointer leaves, and also when its button goes down, which is not leaving:
 * the press that follows says so. */
- (void)observeHover:(UIHoverGestureRecognizer*)hover {
	if (owner == nil) { return; }
	btrcUIKitPointerAttached = YES;
	/* A locked pointer is held where it was: it neither moves nor leaves. */
	if (btrcUIKitLocked(owner)) { return; }
	if (hover.state == UIGestureRecognizerStateBegan || hover.state == UIGestureRecognizerStateChanged) {
		CGPoint at = [hover locationInView:owner->content];
		if ([self pointAt:at]) { uiKitPointer(owner->identifier, BTRC_SHIM_EVENT_MOUSE_MOTION, at.x, at.y, 0u, 0u, btrcUIKitModifierBits(hover.modifierFlags), false); }
		return;
	}
	if (hover.state == UIGestureRecognizerStateEnded || hover.state == UIGestureRecognizerStateCancelled) {
		unsigned long generation = ++hoverGeneration;
		BtrcUIKitNativeWindow* window = [self retain];
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, UIKIT_HOVER_MS * (int64_t)NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
			if (window->hoverGeneration == generation && !btrcUIKitLocked(window->owner)) { [window leave]; }
			[window release];
		});
	}
}

- (BOOL)gestureRecognizer:(UIGestureRecognizer*)gestureRecognizer shouldRecognizeSimultaneouslyWithGestureRecognizer:(UIGestureRecognizer*)otherGestureRecognizer {
	(void)gestureRecognizer;
	(void)otherGestureRecognizer;
	return YES;
}

/* A wheel's notches and a trackpad's fingers arrive as the points they would
 * move a document by: a notch is a gesture of its own, which begins with the
 * whole of it. */
- (void)observeScroll:(UIPanGestureRecognizer*)scroll {
	if (owner == nil || (scroll.state != UIGestureRecognizerStateBegan && scroll.state != UIGestureRecognizerStateChanged)) { return; }
	btrcUIKitPointerAttached = YES;
	CGPoint whole = [scroll translationInView:owner->content];
	CGPoint place = [scroll locationInView:owner->content];
	uiKitScroll(&pointer, self, owner->identifier, scroll.state == UIGestureRecognizerStateBegan, btrcUIKitLocked(owner),
		place.x, place.y, whole.x, whole.y, btrcUIKitModifierBits(scroll.modifierFlags));
}

- (void)observePinch:(UIPinchGestureRecognizer*)pinch {
	if (owner == nil) { return; }
	unsigned int phase = 0u;
	switch (pinch.state) {
	case UIGestureRecognizerStateBegan: phase = 1u; break;
	case UIGestureRecognizerStateChanged: phase = 2u; break;
	case UIGestureRecognizerStateEnded: phase = 3u; break;
	case UIGestureRecognizerStateCancelled: phase = 4u; break;
	default: return;
	}
	btrcUIKitPointerAttached = YES;
	CGPoint at = [pinch locationInView:owner->content];
	CGSize surface = owner->content.bounds.size;
	uiKitPinch(owner->identifier, phase, at.x, at.y, surface.width, surface.height, pinch.scale,
		CACurrentMediaTime(), btrcUIKitModifierBits(pinch.modifierFlags));
}
@end

static bool uiKitPlacePointer(void* native, bool held, double* x, double* y) {
	BtrcUIKitNativeWindow* window = native;
	if (!held) { return [window pointAt:CGPointMake(*x, *y)]; }
	*x = window->owner->pointer.x;
	*y = window->owner->pointer.y;
	return true;
}

UIViewController* btrcUIKitPresenter(BtrcUIKitWindow* window) {
	return window->sheetController != nil ? window->sheetController : window->native.rootViewController;
}

static UIViewController* btrcUIKitFrontPresenter(BtrcUIKitWindow* host) {
	UIViewController* presenter = btrcUIKitPresenter(host);
	while (presenter.presentedViewController != nil) { presenter = presenter.presentedViewController; }
	return presenter;
}

/* The locked mouse, through GameController. Its handlers run on the main
 * queue, which is a GCDevice's handlerQueue unless a program changes it, and
 * are set only while the lock is on. */

static void btrcUIKitMouseMoved(float deltaX, float deltaY) {
	BtrcUIKitWindow* window = btrcUIKitLock.owner;
	if (window != nil) { uiKitRelativeMotion(&btrcUIKitLock, window->identifier, deltaX, deltaY, btrcUIKitModifiers); }
}

/* A button of the locked mouse, at the place the pointer is held. */
static void btrcUIKitMouseButton(unsigned int button, BOOL down) {
	BtrcUIKitWindow* window = btrcUIKitLock.owner;
	if (!btrcUIKitLocked(window)) { return; }
	BtrcUIKitNativeWindow* native = (BtrcUIKitNativeWindow*)window->native;
	uiKitButton(&native->pointer, window->identifier, button, down, window->pointer.x, window->pointer.y, 1u, btrcUIKitModifiers, false);
}

static void btrcUIKitMouseListen(GCMouse* mouse) API_AVAILABLE(ios(14.0)) {
	GCMouseInput* input = mouse.mouseInput;
	if (input == nil) { return; }
	input.mouseMovedHandler = ^(GCMouseInput* moved, float deltaX, float deltaY) {
		(void)moved;
		btrcUIKitMouseMoved(deltaX, deltaY);
	};
	input.leftButton.pressedChangedHandler = ^(GCControllerButtonInput* button, float value, BOOL down) {
		(void)button;
		(void)value;
		btrcUIKitMouseButton(1u, down);
	};
	input.middleButton.pressedChangedHandler = ^(GCControllerButtonInput* button, float value, BOOL down) {
		(void)button;
		(void)value;
		btrcUIKitMouseButton(2u, down);
	};
	input.rightButton.pressedChangedHandler = ^(GCControllerButtonInput* button, float value, BOOL down) {
		(void)button;
		(void)value;
		btrcUIKitMouseButton(3u, down);
	};
}

static void btrcUIKitMouseIgnore(GCMouse* mouse) API_AVAILABLE(ios(14.0)) {
	GCMouseInput* input = mouse.mouseInput;
	if (input == nil) { return; }
	input.mouseMovedHandler = nil;
	input.leftButton.pressedChangedHandler = nil;
	input.middleButton.pressedChangedHandler = nil;
	input.rightButton.pressedChangedHandler = nil;
}

/* Whether a mouse is there to tell of its own buttons while it is locked.
 * Then a press of the locked pointer that UIKit also delivers as a touch is
 * not a second press. */
static bool btrcUIKitMouseTellsButtons(void) {
	if (@available(iOS 14.0, *)) { return GCMouse.mice.count > 0u; }
	return NO;
}

static void btrcUIKitPreferLock(BtrcUIKitWindow* window, BOOL wanted) API_AVAILABLE(ios(14.0)) {
	BtrcUIKitRootController* root = (BtrcUIKitRootController*)window->native.rootViewController;
	if (root->lockWanted == wanted) { return; }
	root->lockWanted = wanted;
	[root setNeedsUpdateOfPrefersPointerLocked];
}

/* The system granted the lock the owner asked for. */
static void btrcUIKitLockGranted(void) API_AVAILABLE(ios(14.0)) {
	BtrcUIKitWindow* window = btrcUIKitLock.owner;
	for (GCMouse* mouse in GCMouse.mice) { btrcUIKitMouseListen(mouse); }
	btrcUIKitPushMode(window, BTRC_SHIM_WINDOW_MODE_POINTER_LOCK, YES, BTRC_SHIM_WINDOW_MODE_REQUESTED);
}

/* The owner's lock or its request for one is over, and stays over: the
 * window no longer prefers the lock, so the system does not give it back.
 * A request that was never granted is answered as refused, whatever ended
 * it; `report` is NO when the contract asks for no event. */
static void btrcUIKitLockEnd(int reason, BOOL report) {
	BtrcUIKitWindow* window = btrcUIKitLock.owner;
	if (window == nil) { return; }
	BOOL on = uiKitEndLock(&btrcUIKitLock);
	if (@available(iOS 14.0, *)) {
		btrcUIKitPreferLock(window, NO);
		if (on) {
			for (GCMouse* mouse in GCMouse.mice) { btrcUIKitMouseIgnore(mouse); }
		}
	}
	if (report) {
		BtrcUIKitNativeWindow* native = (BtrcUIKitNativeWindow*)window->native;
		uiKitReportLockEnd(&native->pointer, window->identifier, on, reason, window->pointer.x, window->pointer.y, btrcUIKitModifiers);
	}
}

/* The scene's UIPointerLockState changed. A lock the system took away is
 * reported a moment later, as the scene's loss of the person's attention if
 * it lost that too and as the person's own doing otherwise: UIKit gives no
 * reason, and does not say which of the two it tells of first. */
static void btrcUIKitLockChanged(void) API_AVAILABLE(ios(14.0)) {
	UIPointerLockState* state = btrcUIKitScene.pointerLockState;
	int action = uiKitObserveLock(&btrcUIKitLock, state.locked);
	if (action == UIKIT_LOCK_GRANTED) { btrcUIKitLockGranted(); }
	if (action != UIKIT_LOCK_LOSS_PENDING) { return; }
	unsigned long asked = btrcUIKitLock.generation;
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, UIKIT_LOSS_MS * (int64_t)NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
		int reason = uiKitLossReason(&btrcUIKitLock, asked, btrcUIKitStage.active);
		if (reason >= 0) { btrcUIKitLockEnd(reason, YES); }
	});
}

/* Ask the system for the lock, for the window on show in an active scene:
 * no other window's root controller is the one the system asks. The
 * preference "may or may not be honored" (UIViewController.h) and nothing
 * tells of one that is not, so a request not granted in
 * UIKIT_GRANT_MS is withdrawn and answered as refused. */
static void btrcUIKitLockRequest(BtrcUIKitWindow* window) API_AVAILABLE(ios(14.0)) {
	/* A sheet, an alert or a picker over the window is what the system asks instead. */
	UIPointerLockState* state = btrcUIKitScene.pointerLockState;
	if (!uiKitCanLock(state != nil, btrcUIKitStage.active, btrcUIKitTop() == window, window->sheetController != nil, window->native.rootViewController.presentedViewController != nil)) {
		btrcUIKitPushMode(window, BTRC_SHIM_WINDOW_MODE_POINTER_LOCK, NO, BTRC_SHIM_WINDOW_MODE_REFUSED);
		return;
	}
	btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_FOCUS_LOST, YES);
	unsigned long asked = uiKitAsk(&btrcUIKitLock, window);
	btrcUIKitPreferLock(window, YES);
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, UIKIT_GRANT_MS * (int64_t)NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
		int action = uiKitGrantDeadline(&btrcUIKitLock, asked, btrcUIKitScene.pointerLockState.locked);
		if (action == UIKIT_LOCK_GRANTED) { btrcUIKitLockGranted(); }
		if (action == UIKIT_LOCK_REFUSED) { btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_REFUSED, YES); }
	});
}

/* The window stopped being the one a person is using, which ends its lock. */
static void btrcUIKitFocusLost(BtrcUIKitWindow* window) {
	btrcUIKitPushWindow(window, BTRC_SHIM_EVENT_WINDOW_FOCUS_LOST);
	if (btrcUIKitLock.owner == window) { btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_FOCUS_LOST, YES); }
}

/* An alert or a picker is about to cover the window, and the system would
 * take the lock away for it with no reason given: it ends here, as the loss
 * of the person's attention it is. */
static void btrcUIKitLockYield(void) { btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_FOCUS_LOST, YES); }

/* Full screen. A window already has the whole of its scene, so the mode is
 * what the root controller asks of the system's bars: no status bar, and a
 * home indicator that hides itself until the screen is touched. The content
 * stays inside the safe area, which grows by what the bars gave up. Nothing
 * here makes a scene larger: a scene that is a window on an iPad's stage, or
 * one side of a split screen, keeps its size and its window controls, and
 * UIKit has no request that would give it the screen. No person can turn
 * the mode off through the system, so only requests change it. */
static void btrcUIKitFullScreenApply(BtrcUIKitRootController* root) {
	[root setNeedsStatusBarAppearanceUpdate];
	[root setNeedsUpdateOfHomeIndicatorAutoHidden];
	[root setNeedsUpdateOfScreenEdgesDeferringSystemGestures];
}

static void btrcUIKitFullScreenSet(BtrcUIKitWindow* window, BOOL on) {
	BtrcUIKitRootController* root = (BtrcUIKitRootController*)window->native.rootViewController;
	if (!uiKitChangeFullScreen(window->identifier, root->fullScreen, on, window->sheetController != nil)) { return; }
	root->fullScreen = on;
	btrcUIKitFullScreenApply(root);
	btrcUIKitPushMode(window, BTRC_SHIM_WINDOW_MODE_FULL_SCREEN, on, BTRC_SHIM_WINDOW_MODE_REQUESTED);
}

/* The layer the driver surface is made on (UIKitSurface.c). */
void* btrcUIKitContentLayer(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block void* layer = NULL;
	btrcUIKitOnMain(^{ layer = ((BtrcUIKitContentView*)window->content)->metal; });
	return layer;
}

/* Put the windows on show in the scene, the last one shown in front. */
static void btrcUIKitArrange(void) {
	BtrcUIKitWindow* top = btrcUIKitTop();
	if (top == nil) { return; }
	if (top->sheetController != nil) {
		BtrcUIKitWindow* host = top->sheetParent;
		while (host != nil && host->sheetParent != nil) { host = host->sheetParent; }
		if (host != nil) { [host->native makeKeyAndVisible]; }
		[top->sheetController.view setNeedsLayout];
		[top->sheetController.view layoutIfNeeded];
		return;
	}
	[top->native makeKeyAndVisible];
	btrcUIKitFullScreenApply((BtrcUIKitRootController*)top->native.rootViewController);
	btrcUIKitScene.title = top->title;
	[top->native.rootViewController.view setNeedsLayout];
	[top->native layoutIfNeeded];
}

/* The scene the program's windows live in, and the session's delegates. */

static void btrcUIKitAdopt(UIWindowScene* scene) {
	/* A lock is one scene's. */
	btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_FOCUS_LOST, YES);
	btrcUIKitLock.held = NO;
	[scene retain];
	[btrcUIKitScene release];
	btrcUIKitScene = scene;
	if (uiKitAdopt(&btrcUIKitStage, scene.activationState == UISceneActivationStateForegroundActive, CACurrentMediaTime())) {
		fprintf(stderr, "btrc: the program's windows live in a second scene (%lu connected)\n", (unsigned long)UIApplication.sharedApplication.connectedScenes.count);
		fflush(stderr);
	}
	for (UIKitWindowState* item = btrcUIKitStage.first; item != NULL; item = item->later) {
		BtrcUIKitWindow* window = item->owner;
		window->native.windowScene = scene;
		if (!item->shown || window->sheetController != nil) { window->native.hidden = YES; }
	}
	btrcUIKitArrange();
	pthread_mutex_lock(&btrcUIKitSession.lock);
	btrcUIKitSession.connected = true;
	pthread_cond_broadcast(&btrcUIKitSession.changed);
	pthread_mutex_unlock(&btrcUIKitSession.lock);
}

@interface BtrcUIKitSceneDelegate : UIResponder <UIWindowSceneDelegate>
@end

@implementation BtrcUIKitSceneDelegate
- (void)scene:(UIScene*)scene willConnectToSession:(UISceneSession*)session options:(UISceneConnectionOptions*)options {
	(void)options;
	if (![scene isKindOfClass:UIWindowScene.class]) { return; }
	int action = uiKitConnect(&btrcUIKitStage, btrcUIKitScene != nil, UIApplication.sharedApplication.supportsMultipleScenes);
	if (action == UIKIT_REQUEST_SCENE) {
		for (UISceneSession* stale in UIApplication.sharedApplication.openSessions) {
			if (stale != session) { [UIApplication.sharedApplication requestSceneSessionDestruction:stale options:nil errorHandler:nil]; }
		}
		[UIApplication.sharedApplication activateSceneSessionForRequest:[UISceneSessionActivationRequest request] errorHandler:^(NSError* error) {
			(void)error;
			/* No second scene is to be had: the program has this one. */
			btrcUIKitStage.awaitingSecond = false;
			btrcUIKitAdopt((UIWindowScene*)scene);
		}];
		return;
	}
	if (action == UIKIT_ADOPT_SCENE) { btrcUIKitAdopt((UIWindowScene*)scene); }
}

/* The system took the scene away: the windows it showed are asked to close,
 * and live on in another scene if there is one. */
- (void)sceneDidDisconnect:(UIScene*)scene {
	if (scene != btrcUIKitScene) { return; }
	uiKitDisconnect(&btrcUIKitStage);
	UIWindowScene* next = nil;
	for (UIScene* other in UIApplication.sharedApplication.connectedScenes) {
		if (other != scene && [other isKindOfClass:UIWindowScene.class]) { next = (UIWindowScene*)other; break; }
	}
	if (next != nil) { btrcUIKitAdopt(next); }
}

- (void)sceneDidBecomeActive:(UIScene*)scene {
	if (scene == btrcUIKitScene) { uiKitActivate(&btrcUIKitStage, CACurrentMediaTime()); }
}

- (void)sceneWillResignActive:(UIScene*)scene {
	if (scene != btrcUIKitScene) { return; }
	BtrcUIKitWindow* top = uiKitResign(&btrcUIKitStage);
	if (top != nil) { btrcUIKitFocusLost(top); }
}
@end

/* The program's main, on a thread of its own. When it returns the process
 * ends with its result, which a test host finds beside what it printed. */
extern int main(int count, char** arguments);

static void* btrcUIKitProgram(void* unused) {
	(void)unused;
	int result = main(btrcUIKitArgumentCount, btrcUIKitArguments);
	fflush(stdout);
	fflush(stderr);
	if (btrcUIKitOutput[0] != '\0') {
		char partial[1100];
		char path[1100];
		snprintf(partial, sizeof partial, "%s/exit.partial", btrcUIKitOutput);
		snprintf(path, sizeof path, "%s/exit.txt", btrcUIKitOutput);
		FILE* status = fopen(partial, "w");
		if (status != NULL) {
			fprintf(status, "%d\n", result);
			fclose(status);
			rename(partial, path);
		}
	}
	exit(result);
}

/* The application itself: every key of a hardware keyboard is the window on
 * show's first, before the scene's key window or any view acts on it. */
@interface BtrcUIKitProcess : UIApplication
@end

@implementation BtrcUIKitProcess
/* A keyboard's keys come as presses events of a type of their own, so the
 * class is what tells them, and a press that is a key has its key. */
- (void)sendEvent:(UIEvent*)event {
	if ([event isKindOfClass:UIPressesEvent.class]) {
		BtrcUIKitWindow* top = btrcUIKitTop();
		if (top != nil && [(BtrcUIKitNativeWindow*)top->native observePresses:(UIPressesEvent*)event]) { return; }
	}
	[super sendEvent:event];
}
@end

@interface BtrcUIKitApplication : UIResponder <UIApplicationDelegate>
@end

@implementation BtrcUIKitApplication
- (void)buildMenuWithBuilder:(id<UIMenuBuilder>)builder {
	[super buildMenuWithBuilder:builder];
	btrcUIKitBuildMenus(builder);
}

- (void)btrcChooseMenuCommand:(UIKeyCommand *)command { btrcUIKitMenuCommand(command); }

- (BOOL)application:(UIApplication*)application didFinishLaunchingWithOptions:(NSDictionary<UIApplicationLaunchOptionsKey, id>*)options {
	(void)application;
	(void)options;
	if (@available(iOS 14.0, *)) {
		/* The observers last as long as the process. */
		[NSNotificationCenter.defaultCenter addObserverForName:UIPointerLockStateDidChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification* note) {
			if (note.userInfo[UIPointerLockStateSceneUserInfoKey] == btrcUIKitScene) { btrcUIKitLockChanged(); }
		}];
		[NSNotificationCenter.defaultCenter addObserverForName:GCMouseDidConnectNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification* note) {
			if (btrcUIKitLock.on && [note.object isKindOfClass:GCMouse.class]) { btrcUIKitMouseListen((GCMouse*)note.object); }
		}];
	}
	pthread_attr_t attributes;
	pthread_t program;
	pthread_attr_init(&attributes);
	pthread_attr_setstacksize(&attributes, 16u * 1024u * 1024u);
	btrcUIKitRunning = pthread_create(&program, &attributes, btrcUIKitProgram, NULL) == 0;
	pthread_attr_destroy(&attributes);
	if (btrcUIKitRunning) { pthread_detach(program); }
	return btrcUIKitRunning ? YES : NO;
}

- (UISceneConfiguration*)application:(UIApplication*)application configurationForConnectingSceneSession:(UISceneSession*)session options:(UISceneConnectionOptions*)options {
	(void)application;
	(void)options;
	UISceneConfiguration* configuration = [[[UISceneConfiguration alloc] initWithName:@"btrc" sessionRole:session.role] autorelease];
	configuration.delegateClass = BtrcUIKitSceneDelegate.class;
	return configuration;
}
@end

/* The entry of a BTRC program that is an app. BTRC_SHIM_OUTPUT names a
 * directory that receives what the program prints (stdout.txt, stderr.txt)
 * and, when its main returns, its result (exit.txt): an app has no terminal.
 * BTRC_SHIM_SCENE=second puts the program's windows in a second scene, where
 * the system has more than one to give. */
int btrcUIKitMain(int count, char** arguments) {
	const char* output = getenv("BTRC_SHIM_OUTPUT");
	if (output != NULL && output[0] != '\0' && strlen(output) < sizeof btrcUIKitOutput) {
		char path[1100];
		snprintf(btrcUIKitOutput, sizeof btrcUIKitOutput, "%s", output);
		snprintf(path, sizeof path, "%s/stdout.txt", output);
		if (freopen(path, "w", stdout) == NULL) { return 127; }
		snprintf(path, sizeof path, "%s/stderr.txt", output);
		if (freopen(path, "w", stderr) == NULL) { return 127; }
	}
	const char* scene = getenv("BTRC_SHIM_SCENE");
	btrcUIKitStage.wantsSecond = scene != NULL && strcmp(scene, "second") == 0;
	btrcUIKitArgumentCount = count;
	btrcUIKitArguments = arguments;
	@autoreleasepool {
		return UIApplicationMain(count, arguments, NSStringFromClass(BtrcUIKitProcess.class), NSStringFromClass(BtrcUIKitApplication.class));
	}
}

static bool btrcUIKitAwaitScene(void) {
	struct timespec deadline = btrcUIKitDeadline(UIKIT_SCENE_MS);
	pthread_mutex_lock(&btrcUIKitSession.lock);
	while (!btrcUIKitSession.connected) {
		if (pthread_cond_timedwait(&btrcUIKitSession.changed, &btrcUIKitSession.lock, &deadline) != 0) { break; }
	}
	bool connected = btrcUIKitSession.connected;
	pthread_mutex_unlock(&btrcUIKitSession.lock);
	return connected;
}

bool btrcShimInit(void) {
	if (btrcUIKitStarted) { return pthread_equal(btrcUIKitThread, pthread_self()) != 0; }
	if (!btrcUIKitRunning || pthread_main_np() != 0) { btrcUIKitFail("the program was not started by btrcUIKitMain: an app links with -e _btrcUIKitMain"); return false; }
	btrcUIKitThread = pthread_self();
	btrcUIKitStarted = true;
	return true;
}

bool btrcShimIsMainThread(void) { return !btrcUIKitStarted || pthread_equal(btrcUIKitThread, pthread_self()) != 0; }

unsigned long long btrcShimTicksNS(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) {
	btrcUIKitLiveResize = callback;
}

static void btrcUIKitApplyAppearance(BtrcUIKitWindow* window, UIUserInterfaceStyle style) {
	window->native.overrideUserInterfaceStyle = style;
	window->sheetController.overrideUserInterfaceStyle = style;
	[window->sheetController.view setNeedsLayout];
	[window->native.rootViewController.view setNeedsLayout];
}

void btrcShimSetDarkAppearance(bool dark) {
	if (!btrcUIKitRunning) { return; }
	btrcUIKitOnMain(^{
		btrcUIKitDark = dark ? YES : NO;
		for (UIKitWindowState* item = btrcUIKitStage.first; item != NULL; item = item->later) {
			BtrcUIKitWindow* window = item->owner;
			if (window->hasCustomAppearance) { continue; }
			btrcUIKitApplyAppearance(window, dark ? UIUserInterfaceStyleDark : UIUserInterfaceStyleLight);
		}
	});
}

void btrcShimWindowSetDarkAppearance(BtrcShimWindow* handle, bool dark) {
	if (handle == NULL || !btrcUIKitRunning) { return; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		window->hasCustomAppearance = YES;
		window->customDark = dark ? YES : NO;
		btrcUIKitApplyAppearance(window, dark ? UIUserInterfaceStyleDark : UIUserInterfaceStyleLight);
	});
}

void btrcShimWindowInheritAppearance(BtrcShimWindow* handle) {
	if (handle == NULL || !btrcUIKitRunning) { return; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		window->hasCustomAppearance = NO;
		btrcUIKitApplyAppearance(window, UIUserInterfaceStyleUnspecified);
	});
}

BtrcShimWindow* btrcShimWindowCreate(const char* title, int width, int height) {
	if (!btrcUIKitAwaitScene()) { btrcUIKitFail("the system connected no scene for a window"); return NULL; }
	__block BtrcUIKitWindow* made = nil;
	NSString* name = btrcUIKitString(title);
	btrcUIKitOnMain(^{
		made = [[BtrcUIKitWindow alloc] initWithTitle:name width:width height:height];
	});
	[name release];
	if (made == nil) { btrcUIKitFail("out of memory"); }
	return (BtrcShimWindow*)(void*)made;
}

static void btrcUIKitDismissSheet(BtrcUIKitWindow* window, BOOL animated) {
	if (window->sheetController == nil) { return; }
	BtrcUIKitSheetController* sheet = (BtrcUIKitSheetController*)window->sheetController;
	sheet->owner = nil;
	window->sheetController = nil;
	window->sheetParent = nil;
	if (sheet.presentingViewController != nil && !sheet.beingDismissed) {
		[sheet dismissViewControllerAnimated:animated completion:nil];
	}
	[window->content removeFromSuperview];
	[window->native.rootViewController.view addSubview:window->content];
	[sheet release];
}

static void btrcUIKitStopDisplayLinkOnMain(BtrcUIKitWindow* window) {
	if (window == nil) { return; }
	window->displayFrameActive = NO;
	if (window->displayLink != nil) {
		window->displayLink.paused = YES;
		[window->displayLink invalidate];
		[window->displayLink release];
		window->displayLink = nil;
	}
	if (window->displayLinkTarget != nil) {
		[window->displayLinkTarget release];
		window->displayLinkTarget = nil;
	}
}

BOOL btrcUIKitHardwareKeyHeld(BtrcUIKitWindow* window) {
	BtrcUIKitNativeWindow* native = (BtrcUIKitNativeWindow*)window->native;
	return native != nil && native->keyboard.held > 0;
}

void btrcShimWindowDestroy(BtrcShimWindow* handle) {
	if (handle == NULL) { return; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		/* Its modes end with it, and without events. */
		if (btrcUIKitLock.owner == window) { btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_REQUESTED, NO); }
		btrcUIKitStopDisplayLinkOnMain(window);
		btrcUIKitControlsLeave(window);
		btrcUIKitDrawnTextForget(window);
		btrcUIKitDrawnForget(window);
		btrcUIKitDismissSheet(window, NO);
		for (BtrcUIKitSlot* slot in window->placed) {
			if (slot->owner != nil) { slot->owner->window = nil; }
			[slot removeFromSuperview];
		}
		[window->placed removeAllObjects];
		uiKitUnregister(&btrcUIKitStage, btrcUIKitOrder(window));
		BtrcUIKitNativeWindow* native = (BtrcUIKitNativeWindow*)window->native;
		uiKitForgetContacts(&btrcUIKitContacts, window->identifier);
		native->owner = nil;
		((BtrcUIKitRootController*)native.rootViewController)->owner = nil;
		native.hidden = YES;
		native.windowScene = nil;
		btrcUIKitArrange();
		[window release];
	});
}

unsigned int btrcShimWindowId(BtrcShimWindow* window) { return btrcUIKitWindow(window)->identifier; }

static BtrcUIKitSheetController* btrcUIKitMakeSheet(BtrcUIKitWindow* window, BtrcUIKitWindow* parent) {
	btrcUIKitFullScreenSet(window, NO);
	BtrcUIKitSheetController* sheet = [[BtrcUIKitSheetController alloc] init];
	sheet->owner = window;
	sheet.modalPresentationStyle = UIModalPresentationFormSheet;
	UIKitExtent size = uiKitSheetSize(window->askedWidth, window->askedHeight);
	sheet.preferredContentSize = CGSizeMake(size.width, size.height);
	sheet.overrideUserInterfaceStyle = window->native.overrideUserInterfaceStyle;
	[window->content removeFromSuperview];
	[sheet.view addSubview:window->content];
	window->sheetParent = parent;
	window->sheetController = sheet;
	window->announced = NO;
	return sheet;
}

static void btrcUIKitPresent(BtrcUIKitWindow* window, BtrcUIKitWindow* parent) {
	UIKitWindowState* order = btrcUIKitOrder(window);
	int action = uiKitPresentation(order, btrcUIKitOrder(parent));
	if (action == UIKIT_ALREADY_SHOWN) { return; }
	UIViewController* presenter = action == UIKIT_SHOW_SHEET ? btrcUIKitFrontPresenter(parent) : nil;
	BtrcUIKitWindow* before = btrcUIKitTop();
	if (before != nil) { btrcUIKitFocusLost(before); }
	BtrcUIKitSheetController* sheet = action == UIKIT_SHOW_SHEET ? btrcUIKitMakeSheet(window, parent) : nil;
	window->sized = YES;
	uiKitShow(&btrcUIKitStage, order);
	if (sheet != nil) {
		sheet.presentationController.delegate = sheet;
		[presenter presentViewController:sheet animated:YES completion:nil];
	} else { btrcUIKitArrange(); }
	uiKitShown(window->identifier, btrcUIKitStage.active);
}

bool btrcShimWindowShow(BtrcShimWindow* handle) {
	if (handle == NULL) { return false; }
	btrcUIKitOnMain(^{ btrcUIKitPresent(btrcUIKitWindow(handle), nil); });
	return true;
}

bool btrcShimWindowPresentSheet(BtrcShimWindow* handle, BtrcShimWindow* parentHandle) {
	if (handle == NULL || parentHandle == NULL || handle == parentHandle) { return false; }
	btrcUIKitOnMain(^{ btrcUIKitPresent(btrcUIKitWindow(handle), btrcUIKitWindow(parentHandle)); });
	return true;
}

bool btrcShimWindowHide(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		UIKitWindowState* order = btrcUIKitOrder(window);
		if (order == NULL || !order->shown) { return; }
		btrcUIKitControlsLeave(window);
		if (window->sheetController != nil) {
			[window->sheetController.view endEditing:YES];
			btrcUIKitDismissSheet(window, YES);
		} else {
			[window->native endEditing:YES];
		}
		bool top = uiKitRemove(&btrcUIKitStage, order);
		window->native.hidden = YES;
		btrcUIKitArrange();
		if (top) { btrcUIKitFocusLost(window); }
		uiKitHidden(&btrcUIKitStage, window->identifier, false, top);
	});
	return true;
}

bool btrcShimWindowIsHidden(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block bool shown = false;
	btrcUIKitOnMain(^{ shown = window != nil && btrcUIKitOrder(window)->shown; });
	return !shown;
}

bool btrcShimWindowIsMinimized(BtrcShimWindow* window) { (void)window; return false; }

void btrcShimWindowSetTitle(BtrcShimWindow* handle, const char* title) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	NSString* name = btrcUIKitString(title);
	btrcUIKitOnMain(^{
		[window->title release];
		window->title = [name copy];
		if (btrcUIKitTop() == window) { btrcUIKitScene.title = window->title; }
	});
	[name release];
}

/* The scene gives every window the whole of itself: a size asked for is the
 * window's until it is first shown, and no more. */
void btrcShimWindowSetSize(BtrcShimWindow* handle, int width, int height) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		window->askedWidth = width;
		window->askedHeight = height;
		if (!window->sized) {
			window->content.frame = CGRectMake(0.0, 0.0, (CGFloat)width, (CGFloat)height);
			[window->content layoutIfNeeded];
		}
	});
}

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) {
	(void)window;
	(void)width;
	(void)height;
}

/* {width, height} of the content in points, and its pixels to a point. */
static UIKitExtent btrcUIKitExtent(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block UIKitExtent extent;
	btrcUIKitOnMain(^{
		CGSize size = window->content.bounds.size;
		CGFloat scale = ((BtrcUIKitContentView*)window->content)->metal.contentsScale;
		extent = uiKitExtent(window->sized, size.width, size.height, scale, window->askedWidth, window->askedHeight);
	});
	return extent;
}

int btrcShimWindowWidth(BtrcShimWindow* window) { return (int)btrcUIKitExtent(window).width; }
int btrcShimWindowHeight(BtrcShimWindow* window) { return (int)btrcUIKitExtent(window).height; }

int btrcShimWindowPixelWidth(BtrcShimWindow* window) {
	UIKitExtent extent = btrcUIKitExtent(window);
	return uiKitPixels(extent.width, extent.scale);
}

int btrcShimWindowPixelHeight(BtrcShimWindow* window) {
	UIKitExtent extent = btrcUIKitExtent(window);
	return uiKitPixels(extent.height, extent.scale);
}

double btrcShimWindowPixelDensity(BtrcShimWindow* window) { return btrcUIKitExtent(window).scale; }

static UIScreen *btrcUIKitWindowScreen(BtrcUIKitWindow *window) {
	if (window != nil && window->native != nil && window->native.screen != nil) {
		return window->native.screen;
	}
	return [UIScreen mainScreen];
}

int btrcShimWindowRefreshRateMillihertz(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block int mhz = 0;
	btrcUIKitOnMain(^{ mhz = uiKitRefresh(btrcUIKitWindowScreen(window).maximumFramesPerSecond); });
	return mhz;
}

long long btrcShimWindowDisplayId(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block long long did = 0;
	btrcUIKitOnMain(^{
		UIScreen *screen = btrcUIKitWindowScreen(window);
		did = (long long)(uintptr_t)screen;
	});
	return did;
}

void btrcShimWindowSafeAreaInsets(BtrcShimWindow* handle, double* top, double* bottom, double* left, double* right) {
	__block UIEdgeInsets insets = UIEdgeInsetsZero;
	BtrcUIKitWindow* window = handle != NULL ? btrcUIKitWindow(handle) : nil;
	if (window != nil) {
		btrcUIKitOnMain(^{
			UIView* root = window->sheetController != nil ? window->sheetController.view : window->native.rootViewController.view;
			if (root != nil) { insets = root.safeAreaInsets; }
		});
	}
	if (top != NULL) { *top = (double)insets.top; }
	if (bottom != NULL) { *bottom = (double)insets.bottom; }
	if (left != NULL) { *left = (double)insets.left; }
	if (right != NULL) { *right = (double)insets.right; }
}

int btrcShimInputModality(void) {
	return btrcUIKitPointerAttached ? 2 : 1;
}

@interface BtrcUIKitDisplayLinkTarget : NSObject {
@public
	BtrcUIKitWindow* owner;
}
- (void)step:(CADisplayLink*)link;
@end

@implementation BtrcUIKitDisplayLinkTarget
- (void)step:(CADisplayLink*)link {
	BtrcUIKitWindow* window = self->owner;
	if (window == nil || !window->displayFrameActive) { return; }
	CFTimeInterval ts = link.timestamp;
	if (!(ts > 0.0)) { ts = CACurrentMediaTime(); }
	UIScreen* screen = btrcUIKitWindowScreen(window);
	uiKitDisplayFrame(window->identifier, ++window->displayFrameSeq, ts, link.targetTimestamp, screen.maximumFramesPerSecond, screen.scale);
}
@end

void btrcShimWindowSetDisplayFrameActive(BtrcShimWindow* handle, bool active) {
	if (handle == NULL) { return; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		if (!active) {
			btrcUIKitStopDisplayLinkOnMain(window);
			return;
		}
		window->displayFrameActive = YES;
		if (window->displayLink != nil) {
			window->displayLink.paused = NO;
			return;
		}
		BtrcUIKitDisplayLinkTarget* target = [[BtrcUIKitDisplayLinkTarget alloc] init];
		target->owner = window;
		CADisplayLink* link = [CADisplayLink displayLinkWithTarget:target selector:@selector(step:)];
		if (link == nil) {
			[target release];
			return;
		}
#if defined(__IPHONE_15_0)
		if (@available(iOS 15.0, *)) {
			UIScreen* screen = btrcUIKitWindowScreen(window);
			UIKitRefreshRange range = uiKitRefreshRange(screen.maximumFramesPerSecond);
			link.preferredFrameRateRange = CAFrameRateRangeMake(range.minimum, range.maximum, range.maximum);
		}
#endif
		[link addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
		link.paused = NO;
		window->displayLinkTarget = target;
		window->displayLink = [link retain];
	});
}

void btrcShimWindowSetCursor(BtrcShimWindow* handle, int cursor) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		btrcUIKitCursorKind = cursor;
		if (window != nil) { window->cursorKind = cursor; }
#if defined(__IPHONE_13_4)
		if (@available(iOS 13.4, *)) {
			if (window != nil && [window->content isKindOfClass:[BtrcUIKitContentView class]]) {
				BtrcUIKitContentView* view = (BtrcUIKitContentView*)window->content;
				[view->pointerInteraction invalidate];
			}
		}
#else
		(void)window;
#endif
	});
}

/* Valid refusal (VR): UIKit UIPointerShape supports system shapes and Bezier paths, not arbitrary RGBA pixel bitmaps. */
bool btrcShimWindowSetPixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
	(void)window;
	(void)rgba;
	(void)width;
	(void)height;
	(void)hotX;
	(void)hotY;
	(void)scale;
	return false;
}

/* Window modes. iOS has no keyboard grab: the system keeps its own key
 * combinations and offers a program no way to have them. */
bool btrcShimWindowSupportsMode(BtrcShimWindow* handle, int mode) {
	(void)handle;
	if (mode == BTRC_SHIM_WINDOW_MODE_FULL_SCREEN) { return true; }
	if (mode != BTRC_SHIM_WINDOW_MODE_POINTER_LOCK || !btrcUIKitRunning) { return false; }
	__block bool supported = false;
	if (@available(iOS 14.0, *)) {
		btrcUIKitOnMain(^{ supported = btrcUIKitScene != nil && btrcUIKitScene.pointerLockState != nil; });
	}
	return supported;
}

void btrcShimWindowRequestMode(BtrcShimWindow* handle, int mode, bool on) {
	if (handle == NULL) { return; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		bool supportsLock = false;
		if (@available(iOS 14.0, *)) { supportsLock = true; }
		switch (uiKitModeAction(mode, on, supportsLock, btrcUIKitLock.owner == window)) {
		case UIKIT_APPLY_FULLSCREEN:
			btrcUIKitFullScreenSet(window, on);
			break;
		case UIKIT_WITHDRAW_LOCK:
			btrcUIKitLockEnd(BTRC_SHIM_WINDOW_MODE_REQUESTED, btrcUIKitLock.on);
			break;
		case UIKIT_REQUEST_LOCK:
			if (@available(iOS 14.0, *)) { btrcUIKitLockRequest(window); }
			break;
		case UIKIT_REFUSE_MODE:
			btrcUIKitPushMode(window, mode, NO, BTRC_SHIM_WINDOW_MODE_REFUSED);
			break;
		}
	});
}

bool btrcShimWindowModeActive(BtrcShimWindow* handle, int mode) {
	if (handle == NULL) { return false; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block bool active = false;
	btrcUIKitOnMain(^{
		if (mode == BTRC_SHIM_WINDOW_MODE_FULL_SCREEN) { active = ((BtrcUIKitRootController*)window->native.rootViewController)->fullScreen; }
		else if (mode == BTRC_SHIM_WINDOW_MODE_POINTER_LOCK) { active = btrcUIKitLocked(window); }
	});
	return active;
}

static void btrcUIKitRunAlert(BtrcShimWindow* handle, const char* title, const char* message, void (^configure)(UIAlertController*)) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	NSString* heading = btrcUIKitString(title);
	NSString* body = btrcUIKitString(message);
	dispatch_semaphore_t dismissed = dispatch_semaphore_create(0);
	__block BOOL presented = NO;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* host = btrcUIKitHost(window);
		if (host == nil || btrcUIKitAlert != nil) { return; }
		UIViewController* presenter = btrcUIKitFrontPresenter(host);
		UIAlertController* alert = [UIAlertController alertControllerWithTitle:heading message:body preferredStyle:UIAlertControllerStyleAlert];
		configure(alert);
		btrcUIKitAlert = [alert retain];
		btrcUIKitAlertDismissed = dismissed;
		btrcUIKitLockYield();
		[presenter presentViewController:alert animated:YES completion:nil];
		presented = YES;
	});
	if (presented) { dispatch_semaphore_wait(dismissed, DISPATCH_TIME_FOREVER); }
	dispatch_release(dismissed);
	[heading release];
	[body release];
}

int btrcShimWindowConfirm(BtrcShimWindow* handle, const char* title, const char* message, const char* packedButtons, int count) {
	NSString* packed = btrcUIKitString(packedButtons);
	__block int chosen = -1;
	btrcUIKitRunAlert(handle, title, message, ^(UIAlertController* alert) {
		NSArray<NSString*>* labels = (count > 0 && packed.length > 0) ? [packed componentsSeparatedByString:@"\x1f"] : @[@"OK"];
		NSUInteger limit = uiKitButtonCount(count, labels.count);
		for (NSUInteger i = 0; i < limit; i++) {
			int idx = (int)i;
			UIAlertAction* act = [UIAlertAction actionWithTitle:labels[i] style:UIAlertActionStyleDefault handler:^(UIAlertAction* action) {
				(void)action;
				chosen = idx;
				btrcUIKitAlertFinished();
			}];
			[alert addAction:act];
			if (i == 0) { alert.preferredAction = act; }
		}
	});
	[packed release];
	return chosen;
}

char* btrcShimWindowPrompt(BtrcShimWindow* handle, const char* title, const char* message, const char* defaultValue, const char* placeholder, const char* confirmLabel, const char* cancelLabel) {
	NSString* defVal = btrcUIKitString(defaultValue);
	NSString* phVal = btrcUIKitString(placeholder);
	NSString* okTitle = btrcUIKitString(uiKitLabel(confirmLabel, "OK"));
	NSString* cancelTitle = btrcUIKitString(uiKitLabel(cancelLabel, "Cancel"));
	__block char* result = NULL;
	btrcUIKitRunAlert(handle, title, message, ^(UIAlertController* alert) {
		[alert addTextFieldWithConfigurationHandler:^(UITextField* field) {
			field.text = defVal;
			if (phVal.length > 0) { field.placeholder = phVal; }
		}];
		UIAlertAction* cancelAct = [UIAlertAction actionWithTitle:cancelTitle style:UIAlertActionStyleCancel handler:^(UIAlertAction* action) {
			(void)action;
			btrcUIKitAlertFinished();
		}];
		UIAlertAction* okAct = [UIAlertAction actionWithTitle:okTitle style:UIAlertActionStyleDefault handler:^(UIAlertAction* action) {
			(void)action;
			UITextField* field = btrcUIKitAlert.textFields.firstObject;
			const char* utf = (field != nil && field.text != nil) ? field.text.UTF8String : "";
			if (utf != NULL) { result = strdup(utf); }
			btrcUIKitAlertFinished();
		}];
		[alert addAction:cancelAct];
		[alert addAction:okAct];
		alert.preferredAction = okAct;
	});
	[defVal release];
	[phVal release];
	[okTitle release];
	[cancelTitle release];
	return result;
}

void btrcShimWindowSetExtendedDynamicRange(BtrcShimWindow* handle, bool enabled) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		btrcUIKitRange.enabled = enabled;
		if (@available(iOS 16.0, *)) {
			CAMetalLayer *metal = (window != nil && [window->content isKindOfClass:[BtrcUIKitContentView class]]) ? ((BtrcUIKitContentView *)window->content)->metal : nil;
			if (metal != nil) {
				/* A layer whose frames are extended linear keeps its extended
				 * range when the preference is withdrawn: the frames need it. */
				metal.wantsExtendedDynamicRangeContent = uiKitExtended(&btrcUIKitRange);
			}
		}
	});
}

/* The Metal driver sets the layer's color space, pixel format and extended
 * range when it configures the surface. What is kept here is whether frames
 * carry values above SDR white: it decides the headroom the window reports
 * and keeps btrcShimWindowSetExtendedDynamicRange from taking the range away. */
void btrcShimWindowSetColorSpace(BtrcShimWindow* handle, int colorSpace) {
	(void)handle;
	btrcUIKitOnMain(^{ btrcUIKitRange.extendedSpace = colorSpace == 3; });
}

static double btrcUIKitHeadroom(BtrcShimWindow* handle, bool potential) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block double headroom = 1.0;
	btrcUIKitOnMain(^{
		if (!potential && !uiKitExtended(&btrcUIKitRange)) { return; }
		if (@available(iOS 16.0, *)) {
			UIScreen* screen = btrcUIKitWindowScreen(window);
			headroom = uiKitHeadroom(potential ? screen.potentialEDRHeadroom : screen.currentEDRHeadroom);
		}
	});
	return headroom;
}

double btrcShimWindowCurrentEdrHeadroom(BtrcShimWindow* handle) { return btrcUIKitHeadroom(handle, false); }
double btrcShimWindowPotentialEdrHeadroom(BtrcShimWindow* handle) { return btrcUIKitHeadroom(handle, true); }

void btrcShimWindowShowMessage(BtrcShimWindow* handle, const char* title, const char* message) {
	(void)btrcShimWindowConfirm(handle, title, message, NULL, 0);
}

/* Frames are presented on the window's surface, never as pictures. */
bool btrcShimWindowSupportsSoftware(BtrcShimWindow* window) { (void)window; return false; }

bool btrcShimWindowShowsPictures(BtrcShimWindow* window) { (void)window; return false; }

void btrcShimWindowShowPicture(BtrcShimWindow* window, const unsigned char* pixels, int pixelWidth, int pixelHeight) {
	(void)window;
	(void)pixels;
	(void)pixelWidth;
	(void)pixelHeight;
}

bool btrcShimSetClipboardText(const char* text) {
	if (text == NULL) { return false; }
	NSString* string = btrcUIKitString(text);
	btrcUIKitOnMain(^{ UIPasteboard.generalPasteboard.string = string; });
	[string release];
	return true;
}

char* btrcShimGetClipboardText(void) {
	__block char* copy = NULL;
	btrcUIKitOnMain(^{
		NSString* string = UIPasteboard.generalPasteboard.hasStrings ? UIPasteboard.generalPasteboard.string : nil;
		if (string != nil) { copy = strdup(string.UTF8String); }
	});
	return copy;
}

bool btrcShimHasClipboardText(void) {
	__block bool has = false;
	btrcUIKitOnMain(^{ has = UIPasteboard.generalPasteboard.hasStrings; });
	return has;
}

void btrcShimFree(char* text) { free(text); }

/* Core Text draws the line as coverage; the picture is that coverage as
 * white's alpha. */
unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	if (text == NULL || width == NULL || height == NULL || pixelSize <= 0.0) { btrcUIKitFail("invalid text run"); return NULL; }
	unsigned char* pixels = NULL;
	CFStringRef string = CFStringCreateWithCString(kCFAllocatorDefault, text, kCFStringEncodingUTF8);
	CTFontRef font = CTFontCreateUIFontForLanguage(bold ? kCTFontUIFontEmphasizedSystem : kCTFontUIFontSystem, (CGFloat)pixelSize, NULL);
	if (string != NULL && font != NULL) {
		const void* keys[] = {kCTFontAttributeName, kCTForegroundColorFromContextAttributeName};
		const void* values[] = {font, kCFBooleanTrue};
		CFDictionaryRef attributes = CFDictionaryCreate(kCFAllocatorDefault, keys, values, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
		CFAttributedStringRef attributed = CFAttributedStringCreate(kCFAllocatorDefault, string, attributes);
		CTLineRef line = CTLineCreateWithAttributedString(attributed);
		CGFloat ascent = 0.0, descent = 0.0, leading = 0.0;
		double advance = CTLineGetTypographicBounds(line, &ascent, &descent, &leading);
		UIKitTextRun run = uiKitMeasure(advance, ascent, descent, lineHeight);
		if (run.count != 0u) {
			unsigned char* coverage = calloc(run.count, 1u);
			CGContextRef context = coverage == NULL ? NULL : CGBitmapContextCreate(coverage, (size_t)run.width, (size_t)run.height, 8u, (size_t)run.width, NULL, (CGBitmapInfo)kCGImageAlphaOnly);
			if (context != NULL) {
				/* The context's origin is its bottom left; its first row is its top. */
				CGContextSetTextPosition(context, 0.0, run.baseline);
				CTLineDraw(line, context);
				CGContextRelease(context);
				pixels = uiKitTextPixels(coverage, run);
				*width = run.width;
				*height = run.height;
			}
			free(coverage);
		}
		CFRelease(line);
		CFRelease(attributed);
		CFRelease(attributes);
	}
	if (font != NULL) { CFRelease(font); }
	if (string != NULL) { CFRelease(string); }
	if (pixels == NULL) { btrcUIKitFail("the text run cannot be drawn"); }
	return pixels;
}

void btrcShimFreePixels(unsigned char* pixels) { free(pixels); }

/* Directory and file pickers use UIDocumentPickerViewController. Folders are
 * opened with UTTypeFolder and security-scoped access is retained for the
 * lifetime of the process so callers can read the chosen folder by path. */
@interface BtrcUIKitFilePickerDelegate : NSObject <UIDocumentPickerDelegate, UIAdaptivePresentationControllerDelegate> {
@public
	BtrcShimFileDialog* dialog;
}
@end

static const char* uiKitPickedPath(void* urls, int index, bool folder) {
	NSURL* url = [(NSArray*)urls objectAtIndex:(NSUInteger)index];
	if (folder) { btrcUIKitAcquireSecurityScope(url); }
	return url.path.UTF8String;
}

@implementation BtrcUIKitFilePickerDelegate
- (void)documentPicker:(UIDocumentPickerViewController*)controller didPickDocumentsAtURLs:(NSArray<NSURL*>*)urls {
	(void)controller;
	BtrcShimFileDialog* target = self->dialog;
	if (target == NULL) { return; }
	pthread_mutex_lock(&target->lock);
	uiKitPicked(&target->selection, urls, urls.count);
	pthread_mutex_unlock(&target->lock);
	btrcShimPushWake();
}

- (void)cancelSelection {
	BtrcShimFileDialog* target = self->dialog;
	if (target == NULL) { return; }
	pthread_mutex_lock(&target->lock);
	uiKitCancel(&target->selection);
	pthread_mutex_unlock(&target->lock);
	btrcShimPushWake();
}

- (void)documentPickerWasCancelled:(UIDocumentPickerViewController*)controller {
	(void)controller;
	[self cancelSelection];
}

- (void)presentationControllerDidDismiss:(UIPresentationController*)presentationController {
	(void)presentationController;
	[self cancelSelection];
}
@end

static void appleAddExtension(void* types, void* seen, const char* text, size_t length) {
	NSString* ext = [[NSString alloc] initWithBytes:text length:length encoding:NSUTF8StringEncoding];
	if (ext == nil) { return; }
	NSString* lower = ext.lowercaseString;
	if (![(NSMutableSet*)seen containsObject:lower]) {
		[(NSMutableSet*)seen addObject:lower];
		UTType* type = [UTType typeWithFilenameExtension:lower];
		if (type != nil) { [(NSMutableArray*)types addObject:type]; }
	}
	[ext release];
}

static NSArray<UTType*>* btrcUIKitFileTypes(const char* filters) {
	NSMutableArray<UTType*>* types = [[NSMutableArray alloc] init];
	if (filters != NULL && filters[0] != 0) {
		NSMutableSet<NSString*>* seen = [[NSMutableSet alloc] init];
		appleExtensions(types, seen, filters);
		[seen release];
	}
	if ([types count] == 0) { [types addObject:UTTypeItem]; }
	return types;
}

BtrcShimFileDialog* btrcShimFileDialogOpen(BtrcShimWindow* handle, int mode, const char* title, const char* initialDirectory, const char* defaultName, const char* filters, bool canCreateDirectories) {
	(void)title;
	(void)defaultName;
	(void)canCreateDirectories;
	BtrcShimFileDialog* dialog = calloc(1, sizeof *dialog);
	if (dialog == NULL) { return NULL; }
	pthread_mutex_init(&dialog->lock, NULL);
	ApplePickerMode options = applePickerMode(mode, false);
	if (!options.supported) {
		btrcUIKitFail("iOS document picker supports opening files and folders");
		dialog->selection.state = UIKIT_UNAVAILABLE;
		return dialog;
	}
	BOOL isFolder = options.folders;
	dialog->selection.folder = isFolder;
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	NSString* initialPath = (initialDirectory != NULL && initialDirectory[0] != '\0') ? btrcUIKitString(initialDirectory) : nil;
	NSArray<UTType*>* types = isFolder ? [[NSArray alloc] initWithObjects:UTTypeFolder, nil] : btrcUIKitFileTypes(filters);
	BtrcUIKitFilePickerDelegate* delegate = [[BtrcUIKitFilePickerDelegate alloc] init];
	delegate->dialog = dialog;
	dialog->delegate = delegate;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* host = btrcUIKitHost(window);
		if (host == nil) {
			pthread_mutex_lock(&dialog->lock);
			dialog->selection.state = UIKIT_UNAVAILABLE;
			btrcUIKitFail("no active iOS window to present the file picker");
			pthread_mutex_unlock(&dialog->lock);
			return;
		}
		UIViewController* presenter = btrcUIKitFrontPresenter(host);
		UIDocumentPickerViewController* picker = isFolder
			? [[UIDocumentPickerViewController alloc] initForOpeningContentTypes:types]
			: [[UIDocumentPickerViewController alloc] initForOpeningContentTypes:types asCopy:YES];
		picker.allowsMultipleSelection = options.multiple;
		if (initialPath != nil && initialPath.length > 0u) {
			picker.directoryURL = [NSURL fileURLWithPath:initialPath];
		}
		picker.delegate = delegate;
		picker.presentationController.delegate = delegate;
		dialog->picker = picker;
		btrcUIKitLockYield();
		[presenter presentViewController:picker animated:YES completion:nil];
	});
	[initialPath release];
	[types release];
	return dialog;
}

int btrcShimFileDialogState(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return UIKIT_FAILED; }
	pthread_mutex_lock(&dialog->lock);
	int state = dialog->selection.state;
	pthread_mutex_unlock(&dialog->lock);
	return state;
}

int btrcShimFileDialogPathCount(const BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return 0; }
	return dialog->selection.count;
}

const char* btrcShimFileDialogPathAt(const BtrcShimFileDialog* dialog, int index) {
	return dialog == NULL ? "" : uiKitPathAt(&dialog->selection, index);
}

void btrcShimFileDialogRelease(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return; }
	BtrcUIKitFilePickerDelegate* delegate = (BtrcUIKitFilePickerDelegate*)dialog->delegate;
	UIViewController* picker = dialog->picker;
	if (delegate != nil || picker != nil) {
		btrcUIKitOnMain(^{
			if (delegate != nil) { delegate->dialog = NULL; }
			if (picker != nil) {
				if (picker.presentingViewController != nil && !picker.beingDismissed) {
					[picker dismissViewControllerAnimated:YES completion:nil];
				}
				[picker release];
			}
		});
		[delegate release];
	}
	uiKitClearPaths(&dialog->selection);
	pthread_mutex_destroy(&dialog->lock);
	free(dialog);
}

/* Automation. */

int btrcShimAutomationDisplay(void) { return BTRC_SHIM_DISPLAY_IOS; }

int btrcShimTouchCapability(void) { return BTRC_SHIM_TOUCH_SUPPORTS_DIRECT | BTRC_SHIM_TOUCH_SUPPORTS_INDIRECT; }
const char* btrcShimTouchLimitation(void) { return "UIKit reports indirect pointer interactions, without individual trackpad finger positions"; }

static BtrcUIKitWindow* btrcUIKitWindowWith(unsigned int identifier) {
	return uiKitWindowWith(&btrcUIKitStage, identifier);
}

unsigned int btrcShimWindowNamed(const char* title) {
	__block unsigned int found = 0u;
	NSString* name = btrcUIKitString(title);
	btrcUIKitOnMain(^{ found = uiKitNamed(&btrcUIKitStage, name); });
	[name release];
	return found;
}

unsigned long btrcShimAutomationSerial(void) {
	pthread_mutex_lock(&btrcUIKitQueue.lock);
	unsigned long serial = btrcUIKitQueue.serial;
	pthread_mutex_unlock(&btrcUIKitQueue.lock);
	return serial;
}

/* Wait until something arrives after `serial` and arrivals then pause, or the timeout passes. */
int btrcShimAutomationAwait(unsigned long serial, int timeoutMilliseconds) {
	struct timespec deadline = btrcUIKitDeadline(timeoutMilliseconds);
	int arrived = 0;
	pthread_mutex_lock(&btrcUIKitQueue.lock);
	while (btrcUIKitQueue.serial == serial) {
		if (pthread_cond_timedwait(&btrcUIKitQueue.arrived, &btrcUIKitQueue.lock, &deadline) != 0) { break; }
	}
	if (btrcUIKitQueue.serial != serial) {
		arrived = 1;
		for (;;) {
			unsigned long seen = btrcUIKitQueue.serial;
			struct timespec pause = btrcUIKitDeadline(UIKIT_SETTLE_MS);
			pthread_cond_timedwait(&btrcUIKitQueue.arrived, &btrcUIKitQueue.lock, &pause);
			if (btrcUIKitQueue.serial == seen) { break; }
		}
	}
	pthread_mutex_unlock(&btrcUIKitQueue.lock);
	return arrived;
}

int btrcShimAutomationPointer(unsigned int identifier, double* x, double* y) {
	__block int inside = 0;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* window = btrcUIKitWindowWith(identifier);
		if (window == nil) { return; }
		inside = window->pointerInside ? 1 : 0;
		*x = window->pointer.x;
		*y = window->pointer.y;
	});
	return inside;
}

int btrcShimAutomationWindows(void) {
	__block int count = 0;
	btrcUIKitOnMain(^{ count = btrcUIKitStage.windows; });
	return count;
}

int btrcShimAutomationTextFocused(unsigned int identifier) {
	__block int focused = 0;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* window = btrcUIKitWindowWith(identifier);
		focused = window != nil && btrcUIKitControlsTextFocused(window) ? 1 : 0;
	});
	return focused;
}

/* Where the window's content is on the screen, in the screen's points, when
 * it is the window on show and the scene is the one a person is using; and
 * the screen's size. For a tool that sends input to the screen. The system
 * brings a scene to the screen with an animation of its own, during which
 * the scene is not yet where it will be: the answer waits that out. */
int btrcUIKitAutomationOrigin(unsigned int identifier, double* x, double* y) {
	__block int shown = 0;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* window = btrcUIKitWindowWith(identifier);
		if (window == nil || btrcUIKitTop() != window || window->native.windowScene == nil) { return; }
		if (!uiKitSceneReady(&btrcUIKitStage, CACurrentMediaTime())) { return; }
		CGPoint origin = [window->content convertPoint:CGPointZero toCoordinateSpace:window->native.windowScene.screen.coordinateSpace];
		*x = origin.x;
		*y = origin.y;
		shown = 1;
	});
	return shown;
}

/* The frame, in the screen's points, of the scene's part of the screen as
 * the window on show fills it, once the scene has arrived there: 1 when the
 * scene is as wide as a tablet's own (a regular width), 2 when it is as
 * narrow as a phone's (compact), 0 when nothing has been on show yet. With
 * no window on show any more, the scene the last one lived in answers for
 * itself: the system keeps it as that window left it. */
int btrcUIKitAutomationScene(double* x, double* y, double* width, double* height) {
	__block int kind = 0;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* window = btrcUIKitTop();
		UIWindowScene* scene = window != nil ? window->native.windowScene : (btrcUIKitStage.shows != 0 ? btrcUIKitScene : nil);
		if (scene == nil) { return; }
		if (!uiKitSceneReady(&btrcUIKitStage, CACurrentMediaTime())) { return; }
		id<UICoordinateSpace> part = window != nil ? (id<UICoordinateSpace>)window->native : scene.coordinateSpace;
		CGRect frame = [part convertRect:part.bounds toCoordinateSpace:scene.screen.coordinateSpace];
		*x = frame.origin.x;
		*y = frame.origin.y;
		*width = frame.size.width;
		*height = frame.size.height;
		UITraitCollection* traits = window != nil ? window->native.traitCollection : scene.traitCollection;
		kind = traits.horizontalSizeClass == UIUserInterfaceSizeClassCompact ? 2 : 1;
	});
	return kind;
}

/* How many times the program has put a window on show. */
int btrcUIKitAutomationShows(void) {
	__block int shows = 0;
	btrcUIKitOnMain(^{ shows = btrcUIKitStage.shows; });
	return shows;
}

void btrcUIKitAutomationScreen(double* width, double* height) {
	btrcUIKitOnMain(^{
		CGSize size = btrcUIKitScene == nil ? CGSizeZero : btrcUIKitScene.screen.bounds.size;
		*width = size.width;
		*height = size.height;
	});
}

static bool btrcUIKitWindowExists(unsigned int windowId) {
	__block bool found = false;
	btrcUIKitOnMain(^{ found = btrcUIKitWindowWith(windowId) != nil; });
	return found;
}

static bool btrcUIKitInjectEmit(void* ctx, const BtrcShimEvent* event, const char* text) {
	(void)ctx;
	return btrcUIKitPush(event, text);
}

bool btrcShimInjectClick(unsigned int windowId, double x, double y, int button, int clickCount) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	return btrcShimEmitClickEvents(btrcUIKitInjectEmit, NULL, windowId, x, y, button, clickCount);
}

bool btrcShimInjectDrag(unsigned int windowId, double fromX, double fromY, double toX, double toY, int steps) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	return btrcShimEmitDragEvents(btrcUIKitInjectEmit, NULL, windowId, fromX, fromY, toX, toY, steps);
}

bool btrcShimInjectScroll(unsigned int windowId, double x, double y, double dx, double dy, bool momentum) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	return btrcShimEmitScrollEvents(btrcUIKitInjectEmit, NULL, windowId, x, y, dx, dy, momentum);
}

bool btrcShimInjectTwoFingerSwipe(unsigned int windowId, double x, double y, double dx, double dy, int steps) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitTwoFingerSwipeEvents(btrcUIKitInjectEmit, NULL, windowId, x, y, dx, dy, steps, nowSec);
}

bool btrcShimInjectPinch(unsigned int windowId, double x, double y, double magnification, int steps) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitPinchEvents(btrcUIKitInjectEmit, NULL, windowId, x, y, magnification, steps, nowSec);
}

bool btrcShimInjectKey(unsigned int windowId, const char* keyName, const char* text, unsigned int modifiers) {
	if (!btrcUIKitWindowExists(windowId)) { return false; }
	return btrcShimEmitKeyEvents(btrcUIKitInjectEmit, NULL, windowId, keyName, text, modifiers);
}

unsigned char* btrcShimCaptureWindowRgba(unsigned int windowId, int* outWidth, int* outHeight) {
	if (outWidth == NULL || outHeight == NULL) { return NULL; }
	*outWidth = 0;
	*outHeight = 0;
	__block unsigned char* rgba = NULL;
	__block int capturedW = 0;
	__block int capturedH = 0;
	btrcUIKitOnMain(^{
		BtrcUIKitWindow* window = btrcUIKitWindowWith(windowId);
		if (window == nil || window->content == nil) { return; }
		CGSize size = window->content.bounds.size;
		CGFloat scale = window->native.screen != nil ? window->native.screen.scale : UIScreen.mainScreen.scale;
		UIKitCapture capture = uiKitCapture(size.width, size.height, scale, window->askedWidth, window->askedHeight);
		if (capture.bytes == 0) { return; }
		unsigned char* pixels = calloc(1u, capture.bytes);
		if (pixels == NULL) { return; }
		CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
		CGContextRef ctx = CGBitmapContextCreate(
			pixels,
			(size_t)capture.width,
			(size_t)capture.height,
			8u,
			capture.stride,
			space,
			(CGBitmapInfo)kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
		);
		CGColorSpaceRelease(space);
		if (ctx != NULL) {
			if (capture.draw) {
				CGContextTranslateCTM(ctx, 0.0, (CGFloat)capture.height);
				CGContextScaleCTM(ctx, (CGFloat)capture.scaleX, (CGFloat)capture.scaleY);
				[window->content.layer renderInContext:ctx];
			}
			CGContextRelease(ctx);
		}
		rgba = pixels;
		capturedW = capture.width;
		capturedH = capture.height;
	});
	*outWidth = capturedW;
	*outHeight = capturedH;
	return rgba;
}
