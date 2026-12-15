#import <AppKit/AppKit.h>

@interface ToolbarProbe : NSObject
+ (BOOL)verifySetup;
+ (BOOL)verifyOverflow;
+ (BOOL)sendActions;
+ (BOOL)press;
+ (BOOL)verifyCancelled;
@end
