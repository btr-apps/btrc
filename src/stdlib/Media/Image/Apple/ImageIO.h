#pragma once

#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>

static inline CGImageSourceRef btrcImageSourceCreateWithMutableData(CFMutableDataRef data, CFDictionaryRef options) {
    return CGImageSourceCreateWithData((CFDataRef)data, options);
}

/* Keep the stored orientation, as for the full SystemImageDecoder raster. */
static inline CGImageRef btrcImageSourceCreateThumbnail(CGImageSourceRef source, int maxEdge) {
    if (!source || maxEdge <= 0) return NULL;
    CFNumberRef edge = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &maxEdge);
    if (!edge) return NULL;
    const void *keys[] = {kCGImageSourceThumbnailMaxPixelSize, kCGImageSourceCreateThumbnailFromImageAlways,
                          kCGImageSourceCreateThumbnailWithTransform, kCGImageSourceShouldCache};
    const void *values[] = {edge, kCFBooleanTrue, kCFBooleanFalse, kCFBooleanFalse};
    CFDictionaryRef options = CFDictionaryCreate(kCFAllocatorDefault, keys, values, 4,
                                                 &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(edge);
    if (!options) return NULL;
    CGImageRef image = CGImageSourceCreateThumbnailAtIndex(source, 0, options);
    CFRelease(options);
    return image;
}
