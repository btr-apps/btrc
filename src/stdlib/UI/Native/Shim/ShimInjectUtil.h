/* btrc-native-justification: abi — C helpers the generated driver and telemetry policy headers include. */
#ifndef BTRC_SHIM_INJECT_UTIL_H
#define BTRC_SHIM_INJECT_UTIL_H
/* Platform scan-code namespace and the app driver callback ABI. */

#include "Shim.h"
#include "../DriverKeys.h"
#include <stdbool.h>
#include <stddef.h>
#include <string.h>

typedef bool (*BtrcShimInjectEmitFn)(void* ctx, const BtrcShimEvent* ev, const char* text);

/* The scan-code namespace this platform's real key events use, so an injected
 * key carries the same physical key a press would: AT set 1 from Win32, Linux
 * evdev codes from Android, HID usages from UIKit and XKB keycodes from
 * Wayland. */
#ifndef BTRC_SHIM_DRIVER_PHYSICAL_SET
#if defined(_WIN32)
#define BTRC_SHIM_DRIVER_PHYSICAL_SET BTRC_SHIM_PHYSICAL_AT_SET1
#elif defined(__ANDROID__)
#define BTRC_SHIM_DRIVER_PHYSICAL_SET BTRC_SHIM_PHYSICAL_EVDEV
#elif defined(__APPLE__)
#define BTRC_SHIM_DRIVER_PHYSICAL_SET BTRC_SHIM_PHYSICAL_USB_KEYBOARD
#else
#define BTRC_SHIM_DRIVER_PHYSICAL_SET BTRC_SHIM_PHYSICAL_XKB
#endif
#endif

static inline bool driverSinkReady(BtrcShimInjectEmitFn sink) { return sink != NULL; }

static inline bool driverDeliver(BtrcShimInjectEmitFn sink, void* context, const BtrcShimEvent* event, const char* text) {
	return sink(context, event, text);
}

static inline unsigned int driverPhysicalSet(void) { return BTRC_SHIM_DRIVER_PHYSICAL_SET; }

static inline void driverSetPhysicalCode(BtrcShimEvent* event, unsigned int code) {
	event->physicalSet = BTRC_SHIM_DRIVER_PHYSICAL_SET;
	event->physicalCode = code;
}

#include "ShimInjectPolicy.generated.h"
#endif /* BTRC_SHIM_INJECT_UTIL_H */
