/* btrc-native-justification: abi — a frame arrives as a Mach message with a port descriptor and an audit trailer, whose layout and checks no btrc projection can express.
 *
 * A producer publishes one frame as one Mach message to the bootstrap service
 * the receiver checked in: message id 1, complex, with one port descriptor
 * holding a send right made by IOSurfaceCreateMachPort. The port queues two
 * messages, so a consumer that is behind makes the producer's timed send
 * fail. The producer keeps the IOSurface and releases its exported right;
 * once its own GPU work has finished it may reuse the storage only when
 * IOSurfaceIsInUse returns false. Uses overlap from the Mach message through
 * every held or presented frame, so this is a reuse condition, not a
 * presentation receipt.
 *
 * MacOSSharedFrameView keeps the policy: the two held frames, announcements
 * and mirrors. This header only receives, validates and watches. */
#pragma once
#include "../SharedFrameIOSurface.h"
#include <bsm/libbsm.h>
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <servers/bootstrap.h>
#include <stdbool.h>
#include <stdlib.h>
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

/* Every received frame owns one reference and one use; each further claim
 * takes both again, and dropping a claim drops both. */
static inline void retainReceivedFrame(IOSurfaceRef surface) {
	CFRetain(surface);
	IOSurfaceIncrementUseCount(surface);
}

static inline void releaseReceivedFrame(IOSurfaceRef surface) {
	IOSurfaceDecrementUseCount(surface);
	CFRelease(surface);
}

/* A receive right checked in under a bootstrap name, and the dispatch source
 * that watches it on the main queue. Main thread only. A watching source
 * holds a reference: a cancelled source may still be registered with the
 * kernel, so its cancel handler is where its claim, and possibly the right,
 * goes. */
typedef struct BtrcFramePort {
	mach_port_t port;
	dispatch_source_t source;
	bool paused;
	unsigned references;
} *BtrcFramePortRef;

typedef struct {
	BtrcFramePortRef port;
	void (*ready)(void *);
	void *context;
} BtrcFrameWatch;

static inline void btrcFramePortRetain(BtrcFramePortRef port) { port->references++; }

static inline void btrcFramePortRelease(BtrcFramePortRef port) {
	if (--port->references != 0u) { return; }
	mach_port_mod_refs(mach_task_self(), port->port, MACH_PORT_RIGHT_RECEIVE, -1);
	free(port);
}

/* A receive right under `name` whose queue holds FRAME_HELD_LIMIT messages, or NULL. */
static inline BtrcFramePortRef btrcFramePortOpen(const char *name) {
	mach_port_t port = MACH_PORT_NULL;
	if (bootstrap_check_in(bootstrap_port, name, &port) != KERN_SUCCESS) { return NULL; }
	mach_port_limits_t limits = { .mpl_qlimit = FRAME_HELD_LIMIT };
	BtrcFramePortRef result = NULL;
	if (mach_port_set_attributes(mach_task_self(), port, MACH_PORT_LIMITS_INFO,
		(mach_port_info_t)&limits, MACH_PORT_LIMITS_INFO_COUNT) == KERN_SUCCESS) {
		result = calloc(1, sizeof *result);
	}
	if (!result) {
		mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1);
		return NULL;
	}
	result->port = port;
	result->references = 1u;
	return result;
}

/* One message without waiting: a frame from the producer in a layout the view
 * shows, owning one reference and one use, or NULL. *received is false when
 * the queue was empty. */
static inline IOSurfaceRef btrcFramePortReceive(BtrcFramePortRef port, int producer, bool *received) {
	IOSurfaceRef surface = NULL;
	*received = receiveMessage(port->port, (pid_t)producer, &surface);
	if (surface && !btrcSharedFrameIOSurface(surface)) {
		releaseReceivedFrame(surface);
		surface = NULL;
	}
	return surface;
}

static inline void btrcFrameWatchReady(void *context) {
	BtrcFrameWatch *watch = context;
	watch->ready(watch->context);
}

static inline void btrcFrameWatchCancelled(void *context) {
	BtrcFrameWatch *watch = context;
	btrcFramePortRelease(watch->port);
	free(watch);
}

/* Calls ready(context) on the main queue whenever a message waits. 0, or -1
 * when the port is already watched or the source cannot be made. */
static inline int btrcFramePortWatch(BtrcFramePortRef port, void (*ready)(void *), void *context) {
	if (port->source) { return -1; }
	BtrcFrameWatch *watch = malloc(sizeof *watch);
	if (!watch) { return -1; }
	dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, port->port, 0, dispatch_get_main_queue());
	if (!source) {
		free(watch);
		return -1;
	}
	*watch = (BtrcFrameWatch){ port, ready, context };
	btrcFramePortRetain(port);
	dispatch_set_context(source, watch);
	dispatch_source_set_event_handler_f(source, btrcFrameWatchReady);
	dispatch_source_set_cancel_handler_f(source, btrcFrameWatchCancelled);
	port->source = source;
	port->paused = false;
	dispatch_resume(source);
	return 0;
}

/* Stops the watch; the port stays open while the caller holds it. */
static inline int btrcFramePortUnwatch(BtrcFramePortRef port, void (*ready)(void *), void *context) {
	(void)ready;
	(void)context;
	dispatch_source_t source = port->source;
	if (!source) { return 0; }
	port->source = NULL;
	if (port->paused) {
		port->paused = false;
		dispatch_resume(source);
	}
	dispatch_source_cancel(source);
	dispatch_release(source);
	return 0;
}

/* A full hold stops the watch, so the port's own queue fills and the
 * producer's send times out. */
static inline void btrcFramePortPause(BtrcFramePortRef port, bool paused) {
	if (!port->source || port->paused == paused) { return; }
	port->paused = paused;
	if (paused) { dispatch_suspend(port->source); }
	else { dispatch_resume(port->source); }
}
