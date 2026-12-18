/* btrc-native-justification: abi — the runtime's UI destructor dispatcher and
 * the shared telemetry engine hand over a C function and a context word,
 * and the main dispatch queue is reachable only through the
 * dispatch_get_main_queue macro. */
#ifndef BTRC_MACOS_APPKIT_MAIN_QUEUE_H
#define BTRC_MACOS_APPKIT_MAIN_QUEUE_H
#include <dispatch/dispatch.h>
#include <stdbool.h>
#include <stddef.h>
#include "../Shim/ShimTelemetry.h"

/* Runs a @ui class destructor on the main queue. */
typedef void (*BtrcMacOSUiDestroyFn)(void*);
static inline void btrcMacOSUiDestroyDispatch(BtrcMacOSUiDestroyFn destroy, void* object) {
	if (destroy != NULL) { dispatch_async_f(dispatch_get_main_queue(), object, destroy); }
}

static inline void btrcMacOSDrainPosted(void* unused) {
	(void)unused;
	(void)btrcShimDrainPosted(256);
}

static inline bool btrcMacOSWakeMain(void) {
	dispatch_async_f(dispatch_get_main_queue(), NULL, btrcMacOSDrainPosted);
	return true;
}

/* Watchdog pings and driver wakes posted by the shared telemetry engine run
 * on the main queue, with or without an application turn. */
static inline void btrcMacOSTelemetryAttach(void) { btrcShimTelemetrySetWakeFn(btrcMacOSWakeMain); }

#endif
