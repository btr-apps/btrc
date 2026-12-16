#import <AppKit/AppKit.h>

@interface NSWindow (BtrcDisplay)
- (int)btrcRefreshRateMillihertz;
- (long long)btrcDisplayId;
@end

@interface NSWindow (BtrcDisplayLink)
- (unsigned long long)btrcAttachDisplayLinkWithWakeNotification:(NSString *)notificationName;
@end

/* Full screen, pointer lock and keyboard grab (AppKitWindowModes.m). Modes
 * and reasons are the values of BtrcShimWindowMode and
 * BtrcShimWindowModeReason in Shim/Shim.h. */
@interface NSWindow (BtrcModes)
- (BOOL)btrcSupportsMode:(int)mode;
- (void)btrcWatchModesWithWakeNotification:(NSString *)wake;
- (void)btrcRequestMode:(int)mode on:(BOOL)on wakeNotification:(NSString *)wake;
- (BOOL)btrcModeActive:(int)mode;
- (BOOL)btrcTakeModeChange;
- (int)btrcModeChangeMode;
- (BOOL)btrcModeChangeActive;
- (int)btrcModeChangeReason;
- (BOOL)btrcTakePointerMotion;
- (double)btrcPointerMotionDeltaX;
- (double)btrcPointerMotionDeltaY;
- (unsigned long long)btrcPointerMotionTimestampNs;
- (void)btrcEndModes;
@end

@interface NSCursor (BtrcAvailability)
+ (NSCursor *)btrcDiagonalResizeFromLeft:(BOOL)left;
@end

@interface NSView (BtrcCapture)
- (void)btrcCacheDisplayInRect:(NSRect)rect toBitmapImageRep:(NSBitmapImageRep *)bitmap;
@end

@interface NSApplication (BtrcActivation)
- (void)btrcRequestActivation;
@end

#import "AppKitControls.h"
#import "AppKitTelemetry.h"
