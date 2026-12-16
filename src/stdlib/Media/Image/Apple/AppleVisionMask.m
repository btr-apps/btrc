#include "AppleImageIOCodec.h"
#import <Vision/Vision.h>

// Keep Vision's autoreleased request graph inside a single native call.
// Both branches return one owned reference to the unmodified system mask.
CVPixelBufferRef btrcCopyVisionMask(CGImageRef image, int personOnly) {
	@autoreleasepool {
		VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:image options:@{}];
		if (!handler) return NULL;
		CVPixelBufferRef result = NULL;
		if (!personOnly) {
			if (@available(macOS 14.0, iOS 17.0, *)) {
				VNGenerateForegroundInstanceMaskRequest *request = [[VNGenerateForegroundInstanceMaskRequest alloc] init];
				if ([handler performRequests:@[request] error:NULL]) {
					VNInstanceMaskObservation *mask = request.results.firstObject;
					if (mask.allInstances.count) {
						result = [mask generateScaledMaskForImageForInstances:mask.allInstances fromRequestHandler:handler error:NULL];
					}
				}
#if !__has_feature(objc_arc)
				[request release];
#endif
			}
		} else {
			if (@available(macOS 12.0, iOS 15.0, *)) {
				VNGeneratePersonSegmentationRequest *request = [[VNGeneratePersonSegmentationRequest alloc] init];
				request.qualityLevel = VNGeneratePersonSegmentationRequestQualityLevelBalanced;
				request.outputPixelFormat = kCVPixelFormatType_OneComponent8;
				if ([handler performRequests:@[request] error:NULL]) {
					CVPixelBufferRef pixels = request.results.firstObject.pixelBuffer;
					if (pixels) result = CVPixelBufferRetain(pixels);
				}
#if !__has_feature(objc_arc)
				[request release];
#endif
			}
		}
#if !__has_feature(objc_arc)
		[handler release];
#endif
		return result;
	}
}
