#import <AppKit/AppKit.h>
#import <CoreFoundation/CoreFoundation.h>
#import <CoreGraphics/CoreGraphics.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>

/* The SDK selector is unavailable before macOS 15. Keep the weak-link
 * availability check here until generated adapters can guard introductions. */
@implementation NSCursor (BtrcAvailability)
+ (NSCursor *)btrcDiagonalResizeFromLeft:(BOOL)left {
#if defined(__MAC_15_0) && __MAC_OS_X_VERSION_MAX_ALLOWED >= __MAC_15_0
	if (@available(macOS 15.0, *)) {
		return [NSCursor frameResizeCursorFromPosition:(left ? NSCursorFrameResizePositionTopLeft : NSCursorFrameResizePositionTopRight)
			inDirections:NSCursorFrameResizeDirectionsAll];
	}
#endif
	return [NSCursor crosshairCursor];
}
@end

@implementation NSWindow (BtrcDisplay)
- (int)btrcRefreshRateMillihertz {
	NSScreen *screen = self.screen != nil ? self.screen : [NSScreen mainScreen];
	if (screen == nil) { return 0; }
	if (@available(macOS 12.0, *)) {
		NSInteger fps = [screen maximumFramesPerSecond];
		if (fps > 0) { return (int)(fps * 1000); }
	}
	NSNumber *num = screen.deviceDescription[@"NSScreenNumber"];
	if (num != nil) {
		CGDirectDisplayID did = (CGDirectDisplayID)[num unsignedIntValue];
		CGDisplayModeRef mode = CGDisplayCopyDisplayMode(did);
		if (mode != NULL) {
			double hz = CGDisplayModeGetRefreshRate(mode);
			CGDisplayModeRelease(mode);
			if (hz > 0.0) { return (int)llround(hz * 1000.0); }
		}
	}
	return 0;
}

- (long long)btrcDisplayId {
	NSScreen *screen = self.screen != nil ? self.screen : [NSScreen mainScreen];
	if (screen == nil) { return 0; }
	NSNumber *num = screen.deviceDescription[@"NSScreenNumber"];
	return num != nil ? (long long)[num unsignedIntValue] : 0;
}

@end

@implementation NSView (BtrcCapture)
- (void)btrcCacheDisplayInRect:(NSRect)rect toBitmapImageRep:(NSBitmapImageRep *)bitmap {
	[self cacheDisplayInRect:rect toBitmapImageRep:bitmap];
	if (!self.isOpaque && self.window != nil && self.window.backgroundColor != nil) {
		NSColor *background = self.window.backgroundColor;
		NSGraphicsContext *previous = [NSGraphicsContext currentContext];
		NSGraphicsContext *context = [NSGraphicsContext graphicsContextWithBitmapImageRep:bitmap];
		if (context != nil) {
			[NSGraphicsContext setCurrentContext:context];
			CGFloat fillWidth = fmax((CGFloat)bitmap.pixelsWide, bitmap.size.width);
			CGFloat fillHeight = fmax((CGFloat)bitmap.pixelsHigh, bitmap.size.height);
			NSRect fillRect = NSMakeRect(0.0, 0.0, fillWidth, fillHeight);
			NSAppearance *effective = self.effectiveAppearance;
			void (^fill)(void) = ^{
				[background setFill];
				NSRectFillUsingOperation(fillRect, NSCompositingOperationDestinationOver);
			};
			if (effective != nil) {
				[effective performAsCurrentDrawingAppearance:fill];
			} else {
				fill();
			}
			[context flushGraphics];
			[NSGraphicsContext setCurrentContext:previous];
		}
	}
}
@end

@implementation NSApplication (BtrcActivation)
/* Narrow availability bridge for the activation selector introduced in Sonoma. */
- (void)btrcRequestActivation {
	if (@available(macOS 14.0, *)) {
		[self activate];
	} else {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
		[self activateIgnoringOtherApps:YES];
#pragma clang diagnostic pop
	}
}
@end
