#import <AppKit/AppKit.h>

@interface NSProgressIndicator (BtrcColor)
- (void)btrcSetIndicatorColorCustom:(BOOL)custom red:(double)red green:(double)green blue:(double)blue alpha:(double)alpha;
- (void)btrcSyncIndicatorRunning:(BOOL)running;
@end

@interface NSTextField (BtrcBorderless)
- (void)btrcSetBorderless:(BOOL)borderless height:(double)height;
@end

@interface NSSlider (BtrcColors)
- (void)btrcSetAccentColorCustom:(BOOL)custom red:(double)red green:(double)green blue:(double)blue alpha:(double)alpha;
- (void)btrcSetTrackColorCustom:(BOOL)custom red:(double)red green:(double)green blue:(double)blue alpha:(double)alpha;
- (void)btrcReplaceStaleCell;
@end

@interface NSButton (BtrcIdentity)
- (long long)btrcObjectIdentity;
@end

@interface NSPopUpButton (BtrcSizing)
- (double)btrcIntrinsicHeight;
@end

@interface NSImageView (BtrcSourceRect)
+ (NSImageView *)btrcImageView;
- (void)btrcSetSourceRectX:(double)x y:(double)y width:(double)width height:(double)height;
- (void)btrcClearSourceRect;
@end
