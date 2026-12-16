#pragma once

#include "ImageIO.h"
#include <CoreVideo/CoreVideo.h>

// Vision uses Objective-C availability checks and autoreleased observations.
// Only the returned pixel buffer crosses the ABI, with a +1 claim.
CVPixelBufferRef btrcCopyVisionMask(CGImageRef image, int personOnly);
