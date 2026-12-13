#import "AppKitFrameReceiver.h"
#import <Foundation/Foundation.h>
#include <stdio.h>
#include <stdlib.h>

static void check(bool ok, const char *step) {
	if (ok) { return; }
	fprintf(stderr, "frame lease failed at %s\n", step);
	exit(1);
}

/* Transfer the only exported right. The producer keeps the surface, as it
 * would in a ring, and must not reuse it while any receiver still needs it. */
static void publish(mach_port_t destination, IOSurfaceRef surface) {
	SharedFrameMessage frame = {0};
	frame.header.msgh_bits = MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0);
	frame.header.msgh_size = sizeof(frame);
	frame.header.msgh_remote_port = destination;
	frame.header.msgh_id = 1;
	frame.body.msgh_descriptor_count = 1;
	frame.surface.name = IOSurfaceCreateMachPort(surface);
	check(MACH_PORT_VALID(frame.surface.name), "export");
	frame.surface.disposition = MACH_MSG_TYPE_MOVE_SEND;
	frame.surface.type = MACH_MSG_PORT_DESCRIPTOR;
	check(mach_msg(&frame.header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(frame), 0,
		MACH_PORT_NULL, 1000, MACH_PORT_NULL) == MACH_MSG_SUCCESS, "send");
	check(IOSurfaceIsInUse(surface), "message in flight");
}

static void expectReleased(IOSurfaceRef surface) {
	/* The kernel may retire the last Mach send right asynchronously. */
	for (int i = 0; i < 1000 && IOSurfaceIsInUse(surface); i++) { usleep(1000); }
	check(!IOSurfaceIsInUse(surface), "producer can reuse surface");
}

static IOSurfaceRef newSurface(unsigned format) {
	IOSurfaceRef surface = IOSurfaceCreate((CFDictionaryRef)@{
		(id)kIOSurfaceWidth: @64, (id)kIOSurfaceHeight: @32,
		(id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfacePixelFormat: @(format)
	});
	check(surface != NULL, "create surface");
	return surface;
}

int main(void) {
	@autoreleasepool {
		mach_port_t port = MACH_PORT_NULL;
		check(mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) == KERN_SUCCESS, "receive port");
		IOSurfaceRef original = newSurface(kCVPixelFormatType_32BGRA);
		publish(port, original);
		check(!receiveFrame(port, -1), "untrusted sender");
		expectReleased(original);

		publish(port, original);
		IOSurfaceRef held = receiveFrame(port, getpid());
		check(held && IOSurfaceIsInUse(original), "announced frame");
		/* A kernel reference may briefly hide a missing local use. */
		check(IOSurfaceGetUseCount(held) > 0, "receiver acquired a use");
		releaseReceivedFrame(held);
		expectReleased(original);

		publish(port, original);
		held = receiveFrame(port, getpid());
		check(held != NULL, "receive for display");
		CMSampleBufferRef sample = createSample(held);
		check(sample != NULL, "create sample");
		releaseReceivedFrame(held);
		check(IOSurfaceIsInUse(original), "queued sample");
		CVPixelBufferRef pixels = CVPixelBufferRetain(CMSampleBufferGetImageBuffer(sample));
		CFRelease(sample);
		check(pixels && IOSurfaceIsInUse(original), "renderer retained only the pixels");
		IOSurfaceRef backing = CVPixelBufferGetIOSurface(pixels);
		check(backing && IOSurfaceGetUseCount(backing) > 0, "pixel buffer holds a local use");
		CVPixelBufferRelease(pixels);
		expectReleased(original);
		CFRelease(original);

		IOSurfaceRef invalid = newSurface(kCVPixelFormatType_32RGBA);
		publish(port, invalid);
		held = receiveFrame(port, getpid());
		check(held && !createSample(held), "reject incompatible pixels");
		releaseReceivedFrame(held);
		expectReleased(invalid);
		CFRelease(invalid);
		check(mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS, "release port");
	}
	puts("PASS: shared frame lifetime");
	return 0;
}
