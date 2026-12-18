/* btrc-native-justification: bootstrap — the Core Graphics painter is C shared with UIKit and holds its list by value inside this view until it is ported to btrc. */
#pragma once
#import <AppKit/NSView.h>

/* A layer-backed view that keeps one recorded drawing and redraws it with
 * Core Graphics whenever AppKit asks: after a new drawing, a resize or a
 * change of backing scale. The program records; it never repaints.
 *
 * A drawing arrives between beginDrawing and endDrawing as the numbers of
 * Library.UI.Native.Canvas2D and the images they name, in order. */
@interface BTRCCanvasView : NSView
+ (nullable instancetype)makeView;
- (void)beginDrawing;
- (void)addNumber:(double)value;
/* `count` is the byte length of `rgba`, which holds width * height RGBA pixels. */
- (void)addImage:(nonnull const unsigned char *)rgba count:(unsigned long)count width:(int)width height:(int)height;
/* NO when the drawing is malformed or too large; the view is then empty. */
- (BOOL)endDrawing;
@end
