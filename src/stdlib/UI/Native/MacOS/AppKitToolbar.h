#ifndef BTRC_APPKIT_TOOLBAR_H
#define BTRC_APPKIT_TOOLBAR_H
#import <AppKit/AppKit.h>

NS_ASSUME_NONNULL_BEGIN

/* AppKit asks its delegate for each item as the provider appends it.
 * The item owns its native overflow representation. */
@interface BTRCWindowToolbar : NSObject <NSToolbarDelegate>
- (BOOL)attachToWindow:(NSWindow *)window;
- (void)detachFromWindow:(NSWindow *)window;
- (void)appendItem:(NSToolbarItem *)item;
- (void)appendSpace:(BOOL)flexible;
@end

@interface NSToolbarItem (BTRCCommands)
+ (NSToolbarItem *)btrcCommand:(NSString *)identifier label:(NSString *)label image:(nullable NSImage *)image toggle:(BOOL)toggle;
- (void)btrcSetLabel:(NSString *)label;
@end

NS_ASSUME_NONNULL_END
#endif
