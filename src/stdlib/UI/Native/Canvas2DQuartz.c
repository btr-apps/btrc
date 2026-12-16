#include "Canvas2DQuartz.h"

#include <CoreText/CoreText.h>

static void quartzAddBox(void *context, const BtrcCanvasShape *shape) {
	CGRect box = CGRectMake(shape->x, shape->y, shape->width, shape->height);
	if (shape->kind == BTRC_CANVAS_RECT) { CGContextAddRect(context, box); return; }
	CGPathRef rounded = CGPathCreateWithRoundedRect(box, shape->radius, shape->radius, NULL);
	CGContextAddPath(context, rounded);
	CGPathRelease(rounded);
}

static void quartzClipEmpty(void *context) { CGContextClipToRect(context, CGRectZero); }

static void quartzPaintGradient(void *context, void *gradient, bool radial, const double *g) {
	CGGradientDrawingOptions beyond = kCGGradientDrawsBeforeStartLocation | kCGGradientDrawsAfterEndLocation;
	if (radial) { CGContextDrawRadialGradient(context, gradient, CGPointMake(g[0], g[1]), 0.0, CGPointMake(g[0], g[1]), g[2], beyond); }
	else { CGContextDrawLinearGradient(context, gradient, CGPointMake(g[0], g[1]), CGPointMake(g[2], g[3]), beyond); }
}

static void *quartzImageAt(void *canvas, int index) { return ((BtrcCanvasQuartz *)canvas)->images[index]; }

static void quartzSetImage(void *canvas, int index, void *image) { ((BtrcCanvasQuartz *)canvas)->images[index] = image; }

static void *quartzCreateImage(void *space, const BtrcCanvasImage *image, size_t stride, size_t length) {
	CGDataProviderRef provider = CGDataProviderCreateWithData(NULL, image->pixels, length, NULL);
	if (!provider) { return NULL; }
	CGImageRef decoded = CGImageCreate((size_t)image->width, (size_t)image->height, 8, 32, stride, space, (CGBitmapInfo)kCGImageAlphaLast | kCGBitmapByteOrderDefault, provider, NULL, true, kCGRenderingIntentDefault);
	CGDataProviderRelease(provider);
	return decoded;
}

static void quartzPaintImage(void *context, void *image, double x, double bottom, double width, double height) {
	CGContextConcatCTM(context, CGAffineTransformMake(1.0, 0.0, 0.0, -1.0, x, bottom));
	CGContextDrawImage(context, CGRectMake(0.0, 0.0, width, height), image);
}

#include "Canvas2DQuartzPolicy.generated.h"

void btrcCanvasQuartzReset(BtrcCanvasQuartz *canvas) {
	quartzResetImages(canvas);
	btrcCanvasListReset(&canvas->list);
}

static void save(void *context) { CGContextSaveGState(((Quartz *)context)->context); }

static void restore(void *context) { CGContextRestoreGState(((Quartz *)context)->context); }

static void transform(void *context, const double m[6]) {
	CGContextConcatCTM(((Quartz *)context)->context, CGAffineTransformMake(m[0], m[1], m[2], m[3], m[4], m[5]));
}

static void clip(void *context, const BtrcCanvasShape *shape) { quartzClip(context, shape); }

static void fillColor(void *context, const double rgba[4]) { quartzColor(context, rgba, false); }

static void fillLinear(void *context, const double line[4], const BtrcCanvasStop *stops, int count) { quartzGradient(context, false, line, stops, count); }

static void fillRadial(void *context, const double circle[3], const BtrcCanvasStop *stops, int count) { quartzGradient(context, true, circle, stops, count); }

static void fill(void *context, const BtrcCanvasShape *shape) { quartzFill(context, shape); }

static void strokeColor(void *context, const double rgba[4]) { quartzColor(context, rgba, true); }

static void strokeWidth(void *context, double width) { CGContextSetLineWidth(((Quartz *)context)->context, width); }

static void stroke(void *context, const BtrcCanvasShape *shape) { quartzStroke(context, shape); }

/* The system interface font at a size, at one of the four weights a drawing may ask for. */
static CTFontRef fontFor(double size, int weight) {
	CTFontRef base = CTFontCreateUIFontForLanguage(kCTFontUIFontSystem, size, NULL);
	CGFloat heaviness = quartzFontWeight(weight);
	if (!base || heaviness == 0.0) { return base; }
	CFNumberRef number = CFNumberCreate(NULL, kCFNumberCGFloatType, &heaviness);
	CFDictionaryRef traits = CFDictionaryCreate(NULL, (const void *[]){kCTFontWeightTrait}, (const void *[]){number}, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionaryRef attributes = CFDictionaryCreate(NULL, (const void *[]){kCTFontTraitsAttribute}, (const void *[]){traits}, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CTFontDescriptorRef plain = CTFontCopyFontDescriptor(base);
	CTFontDescriptorRef heavier = CTFontDescriptorCreateCopyWithAttributes(plain, attributes);
	CTFontRef font = CTFontCreateWithFontDescriptor(heavier, size, NULL);
	CFRelease(heavier);
	CFRelease(plain);
	CFRelease(attributes);
	CFRelease(traits);
	CFRelease(number);
	if (!font) { return base; }
	CFRelease(base);
	return font;
}

static void text(void *context, const char *utf8, double x, double y, double size, int weight) {
	Quartz *quartz = context;
	CFStringRef string = CFStringCreateWithCString(NULL, utf8, kCFStringEncodingUTF8);
	CTFontRef font = fontFor(size, weight);
	if (!string || !font) {
		if (string) { CFRelease(string); }
		if (font) { CFRelease(font); }
		return;
	}
	CFDictionaryRef attributes = CFDictionaryCreate(NULL, (const void *[]){kCTFontAttributeName, kCTForegroundColorFromContextAttributeName}, (const void *[]){font, kCFBooleanTrue}, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFAttributedStringRef attributed = CFAttributedStringCreate(NULL, string, attributes);
	CTLineRef line = CTLineCreateWithAttributedString(attributed);
	/* Core Text draws with y upwards from the baseline: turn the line over about it. */
	CGAffineTransform upright = CGAffineTransformMake(1.0, 0.0, 0.0, -1.0, x, y + CTFontGetAscent(font));
	CGContextSaveGState(quartz->context);
	CGContextConcatCTM(quartz->context, upright);
	CGContextSetTextMatrix(quartz->context, CGAffineTransformIdentity);
	CGContextSetTextPosition(quartz->context, 0.0, 0.0);
	if (quartz->gradient) {
		CGContextSetTextDrawingMode(quartz->context, kCGTextClip);
		CTLineDraw(line, quartz->context);
		CGContextConcatCTM(quartz->context, CGAffineTransformInvert(upright));
		quartzPaintGradient(quartz->context, quartz->gradient, quartz->radial, quartz->geometry);
	} else {
		CGContextSetTextDrawingMode(quartz->context, kCGTextFill);
		CTLineDraw(line, quartz->context);
	}
	CGContextRestoreGState(quartz->context);
	CFRelease(line);
	CFRelease(attributed);
	CFRelease(attributes);
	CFRelease(font);
	CFRelease(string);
}

static void image(void *context, int index, const BtrcCanvasImage *image, double x, double y, double width, double height) {
	quartzImage(context, index, image, x, y, width, height);
}

void btrcCanvasQuartzDraw(BtrcCanvasQuartz *canvas, CGContextRef context) {
	Quartz quartz = {.canvas = canvas, .context = context, .space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB)};
	if (!quartz.space) { return; }
	CGContextSaveGState(context);
	CGContextSetLineJoin(context, kCGLineJoinRound);
	CGContextSetLineCap(context, kCGLineCapRound);
	CGContextSetLineWidth(context, 1.0);
	fillColor(&quartz, (const double[4]){0.0, 0.0, 0.0, 255.0});
	strokeColor(&quartz, (const double[4]){0.0, 0.0, 0.0, 255.0});
	BtrcCanvasPainter painter = {&quartz, save, restore, transform, clip, fillColor, fillLinear, fillRadial, strokeColor, strokeWidth, fill, stroke, text, image};
	btrcCanvasListReplay(&canvas->list, &painter);
	quartzDropGradient(&quartz);
	CGContextRestoreGState(context);
	CGColorSpaceRelease(quartz.space);
}
