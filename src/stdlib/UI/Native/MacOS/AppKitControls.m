#import "AppKitControls.h"
#import "AppKit.h"
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include "AppKitControlsPolicy.generated.h"

/* ── Tinted NSProgressIndicator overlay ─────────────────────────────────── */

static const void *kBtrcSpinnerViewKey = &kBtrcSpinnerViewKey;
static const void *kBtrcSpinnerRunningKey = &kBtrcSpinnerRunningKey;

@class BtrcTintedSpinnerView;

@interface BtrcSpinnerTimerTarget : NSObject {
@public
	BtrcTintedSpinnerView *_view;
}
- (void)tick:(NSTimer *)timer;
@end

@interface BtrcTintedSpinnerView : NSView {
	NSColor *_color;
	BOOL _running;
	BtrcSpinner _spinner;
	NSTimer *_timer;
	BtrcSpinnerTimerTarget *_timerTarget;
}
- (void)setTintColor:(NSColor *)color;
- (void)setRunning:(BOOL)running;
- (void)advancePhase;
@end

@implementation BtrcSpinnerTimerTarget
- (void)tick:(NSTimer *)timer {
	(void)timer;
	if (_view != nil) { [_view advancePhase]; }
}
@end

@implementation BtrcTintedSpinnerView

- (instancetype)initWithFrame:(NSRect)frame {
	self = [super initWithFrame:frame];
	if (self != nil) {
		self.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
		_color = [[NSColor labelColor] retain];
		_running = NO;
		_timer = nil;
		_timerTarget = nil;
		self.hidden = YES;
	}
	return self;
}

- (void)stopTimer {
	if (_timerTarget != nil) { _timerTarget->_view = nil; }
	if (_timer != nil) {
		[_timer invalidate];
		[_timer release];
		_timer = nil;
	}
	if (_timerTarget != nil) {
		[_timerTarget release];
		_timerTarget = nil;
	}
}

- (void)startTimerIfNeeded {
	if (!_running || self.window == nil || _timer != nil) { return; }
	_timerTarget = [[BtrcSpinnerTimerTarget alloc] init];
	_timerTarget->_view = self;
	_timer = [[NSTimer timerWithTimeInterval:btrcSpinnerInterval()
	                                  target:_timerTarget
	                                selector:@selector(tick:)
	                                userInfo:nil
	                                 repeats:YES] retain];
	[[NSRunLoop mainRunLoop] addTimer:_timer forMode:NSRunLoopCommonModes];
}

- (void)dealloc {
	[self stopTimer];
	[_color release];
	_color = nil;
	[super dealloc];
}

- (void)viewDidMoveToWindow {
	[super viewDidMoveToWindow];
	if (self.window == nil) { [self stopTimer]; }
	else { [self startTimerIfNeeded]; }
}

- (BOOL)isOpaque { return NO; }

- (NSView *)hitTest:(NSPoint)point {
	(void)point;
	return nil;
}

- (void)setTintColor:(NSColor *)color {
	if (color == nil) { return; }
	[color retain];
	[_color release];
	_color = color;
	[self setNeedsDisplay:YES];
}

- (void)setRunning:(BOOL)running {
	_running = running;
	self.hidden = !running;
	if (running) {
		[self startTimerIfNeeded];
		[self setNeedsDisplay:YES];
	} else {
		[self stopTimer];
	}
}

- (void)advancePhase {
	btrcSpinnerTick(&_spinner);
	[self setNeedsDisplay:YES];
}

- (void)drawRect:(NSRect)dirtyRect {
	(void)dirtyRect;
	if (!_running || _color == nil) { return; }
	NSRect bounds = self.bounds;
	if (!btrcSpinnerFit(&_spinner, NSMidX(bounds), NSMidY(bounds), NSWidth(bounds), NSHeight(bounds))) { return; }
	CGContextRef context = [NSGraphicsContext currentContext].CGContext;
	if (context == NULL) { return; }
	CGContextSaveGState(context);
	CGContextSetStrokeColorWithColor(context, _color.CGColor);
	CGContextSetLineWidth(context, _spinner.stroke);
	CGContextSetLineCap(context, kCGLineCapRound);
	for (int i = 0; i < BTRC_SPINNER_SPOKES; i++) {
		const BtrcSpoke *spoke = &_spinner.spokes[i];
		CGPoint line[] = {{spoke->x, spoke->y}, {spoke->endX, spoke->endY}};
		CGContextSetAlpha(context, btrcSpinnerAlpha(&_spinner, i));
		CGContextStrokeLineSegments(context, line, 2);
	}
	CGContextRestoreGState(context);
}

@end

@implementation NSProgressIndicator (BtrcColor)

- (void)btrcSetIndicatorColorCustom:(BOOL)custom red:(double)red green:(double)green blue:(double)blue alpha:(double)alpha {
	NSNumber *runningNum = objc_getAssociatedObject(self, kBtrcSpinnerRunningKey);
	BOOL running = runningNum != nil ? [runningNum boolValue] : NO;
	BtrcTintedSpinnerView *overlay = objc_getAssociatedObject(self, kBtrcSpinnerViewKey);
	if (!custom) {
		if (overlay != nil) {
			[overlay setRunning:NO];
			[overlay removeFromSuperview];
			objc_setAssociatedObject(self, kBtrcSpinnerViewKey, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
		}
		if (running) { [self startAnimation:nil]; }
		else { [self stopAnimation:nil]; }
		[self setNeedsDisplay:YES];
		return;
	}
	[self stopAnimation:nil];
	NSColor *color = [NSColor colorWithSRGBRed:(CGFloat)red green:(CGFloat)green blue:(CGFloat)blue alpha:(CGFloat)alpha];
	if (overlay == nil) {
		overlay = [[BtrcTintedSpinnerView alloc] initWithFrame:self.bounds];
		[self addSubview:overlay];
		objc_setAssociatedObject(self, kBtrcSpinnerViewKey, overlay, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
		[overlay release];
	}
	overlay.frame = self.bounds;
	[overlay setTintColor:color];
	[overlay setRunning:running];
	[self setNeedsDisplay:YES];
}

- (void)btrcSyncIndicatorRunning:(BOOL)running {
	objc_setAssociatedObject(self, kBtrcSpinnerRunningKey, [NSNumber numberWithBool:running], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	BtrcTintedSpinnerView *overlay = objc_getAssociatedObject(self, kBtrcSpinnerViewKey);
	if (overlay != nil) {
		[self stopAnimation:nil];
		overlay.frame = self.bounds;
		[overlay setRunning:running];
	} else if (running) {
		[self startAnimation:nil];
	} else {
		[self stopAnimation:nil];
	}
}

@end

/* ── Custom accent/track NSSliderCell ───────────────────────────────────── */

@implementation BtrcAccentSliderCell
@synthesize hasAccent = _hasAccent;
@synthesize accentColor = _accentColor;
@synthesize hasTrack = _hasTrack;
@synthesize trackColor = _trackColor;

- (void)dealloc {
	[_accentColor release];
	_accentColor = nil;
	[_trackColor release];
	_trackColor = nil;
	[super dealloc];
}

- (void)drawBarInside:(NSRect)rect flipped:(BOOL)flipped {
	if (!_hasAccent && !_hasTrack) {
		[super drawBarInside:rect flipped:flipped];
		return;
	}
	NSRect knob = [self knobRectFlipped:flipped];
	BtrcSliderBar bar = btrcSliderBar(NSMinX(rect), NSMidY(rect), NSWidth(rect), NSMidX(knob), self.isEnabled);
	NSRect trackRect = NSMakeRect(NSMinX(rect), bar.y, NSWidth(rect), bar.height);
	NSColor *inactive = _hasTrack && _trackColor != nil
		? _trackColor
		: [NSColor colorWithSRGBRed:0.5 green:0.5 blue:0.5 alpha:0.35];
	[[inactive colorWithAlphaComponent:[inactive alphaComponent] * bar.opacity] setFill];
	[[NSBezierPath bezierPathWithRoundedRect:trackRect xRadius:bar.radius yRadius:bar.radius] fill];

	if (bar.fill > 0.0) {
		NSColor *active = _hasAccent && _accentColor != nil
			? _accentColor
			: [NSColor controlAccentColor];
		[[active colorWithAlphaComponent:[active alphaComponent] * bar.opacity] setFill];
		NSRect activeRect = NSMakeRect(NSMinX(rect), bar.y, bar.fill, bar.height);
		[[NSBezierPath bezierPathWithRoundedRect:activeRect xRadius:bar.radius yRadius:bar.radius] fill];
	}
}

@end

@implementation NSButton (BtrcIdentity)

- (long long)btrcObjectIdentity {
	return (long long)(intptr_t)self;
}

@end

/* ── Zero-alloc CALayer sub-rect NSImageView ────────────────────────────── */

@interface BtrcImageView : NSImageView {
	NSImage *_sourceImage;
	CGImageRef _cachedCGImage;
	CALayer *_cropLayer;
	BtrcCrop _crop;
	BOOL _cropLayerImageDirty;
}
- (void)btrcApplySourceRectX:(double)x y:(double)y width:(double)width height:(double)height;
- (void)btrcResetSourceRect;
@end

@implementation BtrcImageView

- (instancetype)initWithFrame:(NSRect)frame {
	self = [super initWithFrame:frame];
	if (self != nil) {
		_sourceImage = nil;
		_cachedCGImage = NULL;
		_cropLayer = nil;
		_cropLayerImageDirty = NO;
		btrcCropReset(&_crop);
	}
	return self;
}

- (void)dealloc {
	if (_cropLayer != nil) {
		[_cropLayer removeFromSuperlayer];
		[_cropLayer release];
		_cropLayer = nil;
	}
	if (_cachedCGImage != NULL) {
		CGImageRelease(_cachedCGImage);
		_cachedCGImage = NULL;
	}
	[_sourceImage release];
	_sourceImage = nil;
	[super dealloc];
}

- (NSImage *)image {
	return _sourceImage;
}

- (void)btrcEnsureCGImage {
	if (_cachedCGImage != NULL || _sourceImage == nil) { return; }
	CGImageRef cg = [_sourceImage CGImageForProposedRect:NULL context:nil hints:nil];
	if (cg != NULL) {
		_cachedCGImage = CGImageRetain(cg);
		_cropLayerImageDirty = YES;
	}
}

- (void)btrcSyncCropLayer {
	if (!_crop.active) {
		if (_cropLayer != nil) {
			[CATransaction begin];
			[CATransaction setDisableActions:YES];
			_cropLayer.hidden = YES;
			_cropLayer.contents = nil;
			_cropLayerImageDirty = YES;
			[CATransaction commit];
		}
		return;
	}
	[self btrcEnsureCGImage];
	if (!self.wantsLayer) { self.wantsLayer = YES; }
	CALayer *hostLayer = self.layer;
	if (hostLayer == nil) { return; }
	if (_cropLayer == nil) {
		_cropLayer = [[CALayer alloc] init];
		_cropLayer.contentsGravity = kCAGravityResize;
		_cropLayer.magnificationFilter = kCAFilterLinear;
		_cropLayer.minificationFilter = kCAFilterLinear;
		_cropLayer.masksToBounds = YES;
		[hostLayer addSublayer:_cropLayer];
		_cropLayerImageDirty = YES;
	} else if (_cropLayer.superlayer != hostLayer) {
		[_cropLayer removeFromSuperlayer];
		[hostLayer addSublayer:_cropLayer];
	}
	[CATransaction begin];
	[CATransaction setDisableActions:YES];
	if (_cachedCGImage == NULL) {
		_cropLayer.hidden = YES;
		_cropLayer.contents = nil;
		_cropLayerImageDirty = YES;
	} else {
		if (_cropLayerImageDirty) {
			_cropLayer.contents = (id)_cachedCGImage;
			_cropLayerImageDirty = NO;
		}
		NSRect bounds = self.bounds;
		BtrcCropFrame frame;
		BOOL visible = btrcCropFit(&_crop, CGImageGetWidth(_cachedCGImage), CGImageGetHeight(_cachedCGImage),
			NSWidth(bounds), NSHeight(bounds), [_cropLayer contentsAreFlipped], &frame);
		if (visible) {
			_cropLayer.frame = CGRectMake(frame.x, frame.y, frame.width, frame.height);
			_cropLayer.contentsRect = CGRectMake(_crop.x, frame.contentsY, _crop.width, _crop.height);
		}
		_cropLayer.hidden = !visible;
	}
	[CATransaction commit];
}

- (void)setImage:(NSImage *)image {
	if (image != _sourceImage) {
		[image retain];
		[_sourceImage release];
		_sourceImage = image;
	}
	if (_cachedCGImage != NULL) {
		CGImageRelease(_cachedCGImage);
		_cachedCGImage = NULL;
	}
	_cropLayerImageDirty = YES;
	if (_crop.active) {
		[super setImage:nil];
		[self btrcSyncCropLayer];
	} else {
		[super setImage:image];
	}
}

- (void)layout {
	[super layout];
	if (_crop.active) { [self btrcSyncCropLayer]; }
}

- (void)setFrameSize:(NSSize)newSize {
	[super setFrameSize:newSize];
	if (_crop.active) { [self btrcSyncCropLayer]; }
}

- (void)viewDidMoveToWindow {
	[super viewDidMoveToWindow];
	if (_crop.active) { [self btrcSyncCropLayer]; }
}

- (void)btrcApplySourceRectX:(double)x y:(double)y width:(double)width height:(double)height {
	int change = btrcCropSet(&_crop, x, y, width, height);
	if (change == BTRC_CROP_UNCHANGED) { return; }
	if (change == BTRC_CROP_BEGIN) { [super setImage:nil]; }
	[self btrcSyncCropLayer];
}

- (void)btrcResetSourceRect {
	if (!btrcCropReset(&_crop)) { return; }
	[self btrcSyncCropLayer];
	[super setImage:_sourceImage];
}

@end

@implementation NSImageView (BtrcSourceRect)

+ (NSImageView *)btrcImageView {
	return [[[BtrcImageView alloc] initWithFrame:NSZeroRect] autorelease];
}

- (void)btrcSetSourceRectX:(double)x y:(double)y width:(double)width height:(double)height {
	if ([self isKindOfClass:[BtrcImageView class]]) {
		[(BtrcImageView *)self btrcApplySourceRectX:x y:y width:width height:height];
	}
}

- (void)btrcClearSourceRect {
	if ([self isKindOfClass:[BtrcImageView class]]) {
		[(BtrcImageView *)self btrcResetSourceRect];
	}
}

@end

/* ── Native NSSegmentedControl helpers ──────────────────────────────────── */

@implementation NSSegmentedControl (BtrcSegmented)

+ (NSSegmentedControl *)btrcSegmentedControl {
	NSSegmentedControl *control = [[[NSSegmentedControl alloc] initWithFrame:NSZeroRect] autorelease];
	if (control != nil) {
		[control setTrackingMode:NSSegmentSwitchTrackingSelectOne];
		[control setSegmentStyle:NSSegmentStyleAutomatic];
		[control setSegmentDistribution:NSSegmentDistributionFit];
		[control setControlSize:NSControlSizeRegular];
	}
	return control;
}

- (void)btrcSetSegmentCount:(NSInteger)count {
	[self setSegmentCount:(count < 0 ? 0 : count)];
}

- (void)btrcSetLabel:(NSString *)label forSegment:(NSInteger)index {
	if (!btrcSegmentValid(index, [self segmentCount])) { return; }
	[self setLabel:(label != nil ? label : @"") forSegment:index];
}

- (void)btrcSetSymbol:(NSString *)symbolName forSegment:(NSInteger)index {
	if (!btrcSegmentValid(index, [self segmentCount])) { return; }
	if (symbolName == nil || [symbolName length] == 0) {
		[self setImage:nil forSegment:index];
		return;
	}
	NSImage *image = nil;
	if (@available(macOS 11.0, *)) {
		image = [NSImage imageWithSystemSymbolName:symbolName accessibilityDescription:nil];
	}
	[self setImage:image forSegment:index];
	if (image != nil) {
		[self setImageScaling:NSImageScaleProportionallyDown forSegment:index];
	}
}

- (void)btrcSetEnabled:(BOOL)enabled forSegment:(NSInteger)index {
	if (!btrcSegmentValid(index, [self segmentCount])) { return; }
	[self setEnabled:enabled forSegment:index];
}

- (void)btrcSelectSegmentProgrammatic:(NSInteger)index {
	if (!btrcSegmentValid(index, [self segmentCount])) {
		[self setSelectedSegment:-1];
		return;
	}
	[self setSelected:YES forSegment:index];
}

- (BOOL)btrcActivateSegment:(NSInteger)index {
	if (![self isEnabled] || !btrcSegmentValid(index, [self segmentCount]) || ![self isEnabledForSegment:index]) { return NO; }
	[self setSelectedSegment:index];
	if ([self action] != NULL && [self target] != nil) {
		[self sendAction:[self action] to:[self target]];
	}
	return YES;
}

@end
