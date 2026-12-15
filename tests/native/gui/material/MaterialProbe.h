#import <AppKit/AppKit.h>
/* Reads this process's own windows: which system materials are in them,
 * whether AppKit gave each the backdrop layer that does its blur, how they
 * stack against the GPU view, and, when the screen is unlocked, what the
 * window server composited. Changes no setting. */
@interface MaterialProbe : NSObject
+ (int)materialViews;
+ (int)glassViews;
+ (int)backdropMaterials;
/* Compare with an active, unwrapped AppKit material in the same window.
 * The result is -1 until the reference itself is visible and layer-backed. */
+ (void)installReference;
+ (int)referenceBackdrop;
+ (void)removeReference;
/* Materials that follow the window's active state and so lack their blur
 * while the window is inactive. */
+ (int)inactiveFollowers;
/* Shows those as an active window would, so their blur can be checked. */
+ (void)activateFollowers;
+ (int)hiddenMaterials;
+ (int)materialsBelowMetal;
+ (int)transparentMetalLayers;
+ (void)describe;
+ (int)screenLocked;
+ (int)captureWindow;
+ (void)spin:(double)seconds;
@end
