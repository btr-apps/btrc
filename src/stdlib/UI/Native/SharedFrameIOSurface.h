#ifndef BTRC_SHARED_FRAME_IOSURFACE_H
#define BTRC_SHARED_FRAME_IOSURFACE_H

#include "SharedFrameLayout.h"
/* The reference API alone: iOS has no IOSurface.h umbrella. */
#include <IOSurface/IOSurfaceRef.h>
#include <CoreVideo/CVPixelBuffer.h>

static inline bool btrcSharedFrameIOSurface(IOSurfaceRef surface) {
    return sharedFramePackedBGRA(IOSurfaceGetPixelFormat(surface) == kCVPixelFormatType_32BGRA,
            IOSurfaceGetPlaneCount(surface), IOSurfaceGetBytesPerElement(surface),
            IOSurfaceGetElementWidth(surface), IOSurfaceGetElementHeight(surface))
        && btrcSharedFrameStorage(IOSurfaceGetWidth(surface), IOSurfaceGetHeight(surface),
            IOSurfaceGetBytesPerRow(surface), IOSurfaceGetAllocSize(surface));
}

#endif
