#import <AppKit/AppKit.h>

@interface NSProgressIndicator (BtrcColor)
- (void)btrcSetIndicatorColorCustom:(BOOL)custom red:(double)red green:(double)green blue:(double)blue alpha:(double)alpha;
- (void)btrcSyncIndicatorRunning:(BOOL)running;
@end

@interface BtrcAccentSliderCell : NSSliderCell {
	BOOL _hasAccent;
	NSColor *_accentColor;
	BOOL _hasTrack;
	NSColor *_trackColor;
}
@property (nonatomic, assign) BOOL hasAccent;
@property (nonatomic, retain) NSColor *accentColor;
@property (nonatomic, assign) BOOL hasTrack;
@property (nonatomic, retain) NSColor *trackColor;
@end

@interface NSButton (BtrcIdentity)
- (long long)btrcObjectIdentity;
@end

@interface NSImageView (BtrcSourceRect)
+ (NSImageView *)btrcImageView;
- (void)btrcSetSourceRectX:(double)x y:(double)y width:(double)width height:(double)height;
- (void)btrcClearSourceRect;
@end

@interface NSSegmentedControl (BtrcSegmented)
+ (NSSegmentedControl *)btrcSegmentedControl;
- (void)btrcSetSegmentCount:(NSInteger)count;
- (void)btrcSetLabel:(NSString *)label forSegment:(NSInteger)index;
- (void)btrcSetSymbol:(NSString *)symbolName forSegment:(NSInteger)index;
- (void)btrcSetEnabled:(BOOL)enabled forSegment:(NSInteger)index;
- (void)btrcSelectSegmentProgrammatic:(NSInteger)index;
- (BOOL)btrcActivateSegment:(NSInteger)index;
@end
