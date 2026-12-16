#import <AppKit/AppKit.h>

@interface ToolbarProbe : NSObject
+ (BOOL)verifySetup;
+ (BOOL)searchOverflowed;
+ (BOOL)searchFocused;
+ (BOOL)chooseFind;
+ (BOOL)searchDisabled;
+ (BOOL)queueDraft;
+ (BOOL)verifySort:(int)step;
+ (BOOL)press;
+ (BOOL)verifyCancelled;
@end
