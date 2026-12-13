#pragma once
#import "../SharedFrameIOSurface.h"
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#include <bsm/libbsm.h>
#include <mach/mach.h>
#include <unistd.h>

typedef struct {
	mach_msg_header_t header;
	mach_msg_body_t body;
	mach_msg_port_descriptor_t surface;
} SharedFrameMessage;

/* Take one message from the port without waiting. False means the queue was
 * empty. A message that is not a frame from the producer leaves *surface NULL. */
static inline bool receiveMessage(mach_port_t port, pid_t producer, IOSurfaceRef *surface) {
	*surface = NULL;
	union {
		SharedFrameMessage frame;
		uint8_t bytes[sizeof(SharedFrameMessage) + sizeof(mach_msg_audit_trailer_t)];
	} message = {0};
	mach_msg_header_t *header = &message.frame.header;
	mach_msg_option_t options = MACH_RCV_MSG | MACH_RCV_TIMEOUT |
		MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) | MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT);
	if (mach_msg(header, options, 0, sizeof(message), port, 0, MACH_PORT_NULL) != MACH_MSG_SUCCESS) { return false; }
	if (header->msgh_size == sizeof(SharedFrameMessage) && header->msgh_id == 1 &&
		(header->msgh_bits & MACH_MSGH_BITS_COMPLEX) && message.frame.body.msgh_descriptor_count == 1 &&
		message.frame.surface.type == MACH_MSG_PORT_DESCRIPTOR && message.frame.surface.disposition == MACH_MSG_TYPE_PORT_SEND) {
		const mach_msg_audit_trailer_t *trailer = (const void *)(message.bytes + sizeof(SharedFrameMessage));
		if (trailer->msgh_trailer_type == MACH_MSG_TRAILER_FORMAT_0 &&
			trailer->msgh_trailer_size >= sizeof(*trailer) && audit_token_to_pid(trailer->msgh_audit) == producer &&
			audit_token_to_euid(trailer->msgh_audit) == geteuid()) {
			*surface = IOSurfaceLookupFromMachPort(message.frame.surface.name);
			/* The port holds a global use until mach_msg_destroy. A raw
			 * IOSurfaceRef alone does not prevent producer-side recycling. */
			if (*surface) { IOSurfaceIncrementUseCount(*surface); }
		}
	}
	mach_msg_destroy(header);
	return true;
}

static inline IOSurfaceRef receiveFrame(mach_port_t port, pid_t producer) {
	IOSurfaceRef surface = NULL;
	while (receiveMessage(port, producer, &surface) && !surface) { }
	return surface;
}

/* Every successful lookup owns one reference and one use. The caller
 * drops both on rejection, disconnect or after Core Video takes its use. */
static inline void releaseReceivedFrame(IOSurfaceRef surface) {
	IOSurfaceDecrementUseCount(surface);
	CFRelease(surface);
}

/* CVPixelBufferCreateWithIOSurface tracks use for a surface imported via
 * a Mach port. The pixel buffer can outlive the sample in the renderer. */
static inline CMSampleBufferRef createSample(IOSurfaceRef surface) {
	if (!btrcSharedFrameIOSurface(surface)) { return NULL; }
	CVPixelBufferRef pixels = NULL;
	CMVideoFormatDescriptionRef format = NULL;
	CMSampleBufferRef sample = NULL;
	CMSampleTimingInfo timing = { kCMTimeInvalid, CMClockGetTime(CMClockGetHostTimeClock()), kCMTimeInvalid };
	if (CVPixelBufferCreateWithIOSurface(NULL, surface, NULL, &pixels) == kCVReturnSuccess &&
		CMVideoFormatDescriptionCreateForImageBuffer(NULL, pixels, &format) == noErr &&
		CMSampleBufferCreateReadyWithImageBuffer(NULL, pixels, format, &timing, &sample) == noErr) {
		CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sample, true);
		CFDictionarySetValue((CFMutableDictionaryRef)CFArrayGetValueAtIndex(attachments, 0),
			kCMSampleAttachmentKey_DisplayImmediately, kCFBooleanTrue);
	}
	if (format) { CFRelease(format); }
	if (pixels) { CFRelease(pixels); }
	return sample;
}
