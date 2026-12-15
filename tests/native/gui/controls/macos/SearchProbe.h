#import <AppKit/AppKit.h>

@interface SearchProbe : NSObject
+ (BOOL)systemStyle:(NSView *)view;
+ (BOOL)typeDraft:(NSView *)view;
+ (BOOL)sameEditor:(NSView *)view;
+ (BOOL)clear:(NSView *)view;
+ (BOOL)command:(NSView *)view submit:(BOOL)submit;
+ (BOOL)customStyle:(NSView *)view;
@end
