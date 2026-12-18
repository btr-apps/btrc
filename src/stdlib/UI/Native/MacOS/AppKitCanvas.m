/* btrc-native-justification: bootstrap — the Core Graphics painter is C shared with UIKit and holds its list by value inside this view until it is ported to btrc. */
#import "AppKitCanvas.h"
#import "../Canvas2DQuartz.h"
#import <AppKit/AppKit.h>
#import <QuartzCore/QuartzCore.h>

@implementation BTRCCanvasView {
	BtrcCanvasQuartz _canvas;
}

+ (instancetype)makeView {
	BTRCCanvasView *view = [[BTRCCanvasView alloc] initWithFrame:NSZeroRect];
	view.wantsLayer = YES;
	view.layerContentsRedrawPolicy = NSViewLayerContentsRedrawDuringViewResize;
	/* Let Core Animation queue the Core Graphics calls instead of running them inside drawRect:. */
	view.layer.drawsAsynchronously = YES;
	return [view autorelease];
}

- (void)dealloc {
	btrcCanvasQuartzReset(&_canvas);
	[super dealloc];
}

- (BOOL)isFlipped { return YES; }

- (BOOL)isOpaque { return NO; }

- (void)beginDrawing { btrcCanvasQuartzReset(&_canvas); }

- (void)addNumber:(double)value { btrcCanvasListNumber(&_canvas.list, value); }

- (void)addImage:(const unsigned char *)rgba count:(unsigned long)count width:(int)width height:(int)height {
	/* A short buffer poisons the list, so endDrawing refuses it. */
	if (width <= 0 || height <= 0 || (unsigned long)width > count / 4ul / (unsigned long)height) {
		btrcCanvasListImage(&_canvas.list, rgba, 0, 0);
		return;
	}
	btrcCanvasListImage(&_canvas.list, rgba, width, height);
}

- (BOOL)endDrawing {
	BOOL accepted = btrcCanvasListCheck(&_canvas.list);
	if (!accepted) { btrcCanvasQuartzReset(&_canvas); }
	self.needsDisplay = YES;
	return accepted;
}

- (void)drawRect:(NSRect)dirty {
	NSRect clip = NSIntersectionRect(dirty, self.bounds);
	if (NSIsEmptyRect(clip)) { return; }
	CGContextRef context = NSGraphicsContext.currentContext.CGContext;
	if (!context) { return; }
	CGContextSaveGState(context);
	CGContextClipToRect(context, NSRectToCGRect(clip));
	btrcCanvasQuartzDraw(&_canvas, context);
	CGContextRestoreGState(context);
}

@end
