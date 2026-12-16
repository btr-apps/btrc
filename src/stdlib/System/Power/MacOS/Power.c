/* Library.System.Power on macOS: IOKit power assertions for WakeLock, and one
 * run-loop thread that hears the root power domain (sleep, wake, lid), the
 * display wrangler (display off and on) and the power sources (battery and
 * external power). */
#include "../PowerNative.h"
#include "../PowerQueue.h"

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/IOMessage.h>
#include <IOKit/ps/IOPSKeys.h>
#include <IOKit/ps/IOPowerSources.h>
#include <IOKit/pwr_mgt/IOPM.h>
#include <IOKit/pwr_mgt/IOPMLib.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct BtrcWakeLock {
	IOPMAssertionID assertion;
};

struct BtrcPowerMonitor {
	BtrcPowerQueue queue;
	pthread_t thread;
	pthread_mutex_t startLock;
	pthread_cond_t startSignal;
	int started; /* 0 starting, 1 running, -1 failed */
	CFRunLoopRef loop;
	CFRunLoopSourceRef stopSource;
	io_connect_t rootPort;
	BtrcPowerDesktop state;
};

#define BTRC_POWER_PRIVATE_QUEUE
#include "../PowerBackend.h"

/* --- WakeLock --- */

int btrcWakeLockSupported(int kind) {
	return powerLockKind(kind);
}

static const char *powerLockError(int kind) {
	return powerLockKind(kind) ? NULL : "no such kind of wake lock";
}

static bool powerHoldLock(BtrcWakeLock *lock, int kind, const char *reason, char **error) {
	CFStringRef name = CFStringCreateWithCString(kCFAllocatorDefault, reason, kCFStringEncodingUTF8);
	if (name == NULL) {
		powerFail(error, "out of memory");
		return false;
	}
	CFStringRef type = kind == BTRC_WAKE_LOCK_DISPLAY ? kIOPMAssertionTypePreventUserIdleDisplaySleep : kIOPMAssertionTypePreventUserIdleSystemSleep;
	IOReturn status = IOPMAssertionCreateWithName(type, kIOPMAssertionLevelOn, name, &lock->assertion);
	CFRelease(name);
	if (status != kIOReturnSuccess) {
		char text[96];
		snprintf(text, sizeof(text), "IOPMAssertionCreateWithName failed with 0x%08x", (unsigned)status);
		powerFail(error, text);
		return false;
	}
	return true;
}

static void powerDropLock(BtrcWakeLock *lock) {
	(void)IOPMAssertionRelease(lock->assertion);
}

/* --- Power source --- */

static BtrcPowerReading powerRead(void) {
	CFTypeRef info = IOPSCopyPowerSourcesInfo();
	if (info == NULL) return powerUnknown();
	CFStringRef providing = IOPSGetProvidingPowerSourceType(info);
	bool external = providing != NULL && CFEqual(providing, CFSTR(kIOPMACPowerKey));
	BtrcPowerReading reading = powerReading(providing != NULL && !external, external, -1);
	CFArrayRef list = IOPSCopyPowerSourcesList(info);
	if (list != NULL) {
		CFIndex count = CFArrayGetCount(list);
		for (CFIndex index = 0; index < count && reading.percent < 0; index++) {
			CFDictionaryRef description = IOPSGetPowerSourceDescription(info, CFArrayGetValueAtIndex(list, index));
			if (description == NULL) continue;
			CFTypeRef type = CFDictionaryGetValue(description, CFSTR(kIOPSTypeKey));
			if (type == NULL || !CFEqual(type, CFSTR(kIOPSInternalBatteryType))) continue;
			CFTypeRef current = CFDictionaryGetValue(description, CFSTR(kIOPSCurrentCapacityKey));
			CFTypeRef full = CFDictionaryGetValue(description, CFSTR(kIOPSMaxCapacityKey));
			int currentValue = 0;
			int fullValue = 0;
			if (current == NULL || full == NULL || CFGetTypeID(current) != CFNumberGetTypeID() || CFGetTypeID(full) != CFNumberGetTypeID()) continue;
			if (!CFNumberGetValue((CFNumberRef)current, kCFNumberIntType, &currentValue) || !CFNumberGetValue((CFNumberRef)full, kCFNumberIntType, &fullValue)) continue;
			reading.percent = powerCapacityPercent(currentValue, fullValue);
		}
		CFRelease(list);
	}
	CFRelease(info);
	return reading;
}

int btrcPowerSourceNow(void) { return powerRead().source; }

int btrcPowerBatteryPercentNow(void) { return powerRead().percent; }

/* --- Monitor --- */

static io_service_t powerRootDomain(void) {
	return IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOPMrootDomain"));
}

static io_service_t powerDisplayWrangler(void) {
	return IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IODisplayWrangler"));
}

/* A machine with a lid publishes AppleClamshellState on the root domain. */
static int powerHasLid(void) {
	io_service_t root = powerRootDomain();
	if (root == IO_OBJECT_NULL) return 0;
	CFTypeRef state = IORegistryEntryCreateCFProperty(root, CFSTR("AppleClamshellState"), kCFAllocatorDefault, 0);
	IOObjectRelease(root);
	if (state == NULL) return 0;
	CFRelease(state);
	return 1;
}

static int powerHasDisplayWrangler(void) {
	io_service_t wrangler = powerDisplayWrangler();
	if (wrangler == IO_OBJECT_NULL) return 0;
	IOObjectRelease(wrangler);
	return 1;
}

int btrcPowerMonitorReports(int kind) {
	if (powerDisplayEvent(kind)) return powerHasDisplayWrangler();
	if (powerLidEvent(kind)) return powerHasLid();
	return powerSleepEvent(kind) || powerBatteryEvent(kind);
}

static void powerSystemChanged(void *context, io_service_t service, natural_t message, void *argument) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	(void)service;
	if (message == kIOMessageCanSystemSleep) {
		(void)IOAllowPowerChange(monitor->rootPort, (long)(intptr_t)argument);
	} else if (message == kIOMessageSystemWillSleep) {
		btrcPowerQueuePush(&monitor->queue, BTRC_POWER_EVENT_SLEEP, monitor->state.reading.percent);
		(void)IOAllowPowerChange(monitor->rootPort, (long)(intptr_t)argument);
	} else if (message == kIOMessageSystemHasPoweredOn) {
		btrcPowerQueuePush(&monitor->queue, BTRC_POWER_EVENT_WAKE, monitor->state.reading.percent);
	}
}

static void powerLidChanged(void *context, io_service_t service, natural_t message, void *argument) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	(void)service;
	if (message != kIOPMMessageClamshellStateChange) return;
	int closed = ((uintptr_t)argument & (uintptr_t)kClamshellStateBit) != 0u ? 1 : 0;
	btrcPowerQueueLockTake(&monitor->queue.lock);
	powerSwitchChanged(&monitor->queue.ring, &monitor->state, true, closed, false);
	btrcPowerQueueLockGive(&monitor->queue.lock);
}

/* The wrangler steps down through dimmed states before it is off, and says
 * "will power off" at each step, so only the first one counts. */
static void powerDisplayChanged(void *context, io_service_t service, natural_t message, void *argument) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	(void)service;
	(void)argument;
	if (message != kIOMessageDeviceWillPowerOff && message != kIOMessageDeviceHasPoweredOn) return;
	btrcPowerQueueLockTake(&monitor->queue.lock);
	powerSwitchChanged(&monitor->queue.ring, &monitor->state, false, message == kIOMessageDeviceWillPowerOff, false);
	btrcPowerQueueLockGive(&monitor->queue.lock);
}

static void powerSourcesChanged(void *context) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	powerUpdateReading(&monitor->queue, &monitor->state.reading, powerRead());
}

static void powerStopRequested(void *context) {
	(void)context;
	CFRunLoopStop(CFRunLoopGetCurrent());
}

static void powerAnnounce(BtrcPowerMonitor *monitor, int state) {
	pthread_mutex_lock(&monitor->startLock);
	monitor->started = state;
	pthread_cond_signal(&monitor->startSignal);
	pthread_mutex_unlock(&monitor->startLock);
}

static void *powerThread(void *context) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	CFRunLoopRef loop = CFRunLoopGetCurrent();

	IONotificationPortRef systemPort = NULL;
	io_object_t systemNotifier = IO_OBJECT_NULL;
	monitor->rootPort = IORegisterForSystemPower(monitor, &systemPort, powerSystemChanged, &systemNotifier);
	CFRunLoopSourceContext stopContext;
	memset(&stopContext, 0, sizeof(stopContext));
	stopContext.info = monitor;
	stopContext.perform = powerStopRequested;
	CFRunLoopSourceRef stopSource = CFRunLoopSourceCreate(kCFAllocatorDefault, 0, &stopContext);
	if (monitor->rootPort == MACH_PORT_NULL || systemPort == NULL || stopSource == NULL) {
		if (stopSource != NULL) CFRelease(stopSource);
		if (systemNotifier != IO_OBJECT_NULL) (void)IODeregisterForSystemPower(&systemNotifier);
		if (monitor->rootPort != MACH_PORT_NULL) IOServiceClose(monitor->rootPort);
		if (systemPort != NULL) IONotificationPortDestroy(systemPort);
		powerAnnounce(monitor, -1);
		return NULL;
	}
	CFRunLoopAddSource(loop, stopSource, kCFRunLoopDefaultMode);
	CFRunLoopAddSource(loop, IONotificationPortGetRunLoopSource(systemPort), kCFRunLoopDefaultMode);

	/* The lid and the display are optional: a desktop Mac has no lid. */
	IONotificationPortRef interestPort = IONotificationPortCreate(kIOMainPortDefault);
	io_object_t lidNotifier = IO_OBJECT_NULL;
	io_object_t displayNotifier = IO_OBJECT_NULL;
	if (interestPort != NULL) {
		CFRunLoopAddSource(loop, IONotificationPortGetRunLoopSource(interestPort), kCFRunLoopDefaultMode);
		io_service_t root = powerRootDomain();
		if (root != IO_OBJECT_NULL) {
			CFTypeRef state = IORegistryEntryCreateCFProperty(root, CFSTR("AppleClamshellState"), kCFAllocatorDefault, 0);
			if (state != NULL) {
				monitor->state.lidClosed = CFGetTypeID(state) == CFBooleanGetTypeID() && CFBooleanGetValue((CFBooleanRef)state) ? 1 : 0;
				CFRelease(state);
				(void)IOServiceAddInterestNotification(interestPort, root, kIOGeneralInterest, powerLidChanged, monitor, &lidNotifier);
			}
			IOObjectRelease(root);
		}
		io_service_t wrangler = powerDisplayWrangler();
		if (wrangler != IO_OBJECT_NULL) {
			(void)IOServiceAddInterestNotification(interestPort, wrangler, kIOGeneralInterest, powerDisplayChanged, monitor, &displayNotifier);
			IOObjectRelease(wrangler);
		}
	}

	CFRunLoopSourceRef sources = IOPSNotificationCreateRunLoopSource(powerSourcesChanged, monitor);
	if (sources != NULL) CFRunLoopAddSource(loop, sources, kCFRunLoopDefaultMode);
	monitor->state.reading = powerRead();

	monitor->loop = loop;
	monitor->stopSource = stopSource;
	powerAnnounce(monitor, 1);
	CFRunLoopRun();

	if (sources != NULL) {
		CFRunLoopRemoveSource(loop, sources, kCFRunLoopDefaultMode);
		CFRelease(sources);
	}
	if (lidNotifier != IO_OBJECT_NULL) IOObjectRelease(lidNotifier);
	if (displayNotifier != IO_OBJECT_NULL) IOObjectRelease(displayNotifier);
	if (interestPort != NULL) IONotificationPortDestroy(interestPort);
	(void)IODeregisterForSystemPower(&systemNotifier);
	IOServiceClose(monitor->rootPort);
	IONotificationPortDestroy(systemPort);
	CFRunLoopRemoveSource(loop, stopSource, kCFRunLoopDefaultMode);
	CFRelease(stopSource);
	return NULL;
}

static bool powerWatch(BtrcPowerMonitor *monitor, char **error) {
	pthread_mutex_init(&monitor->startLock, NULL);
	pthread_cond_init(&monitor->startSignal, NULL);
	powerDesktopInit(&monitor->state, true, true);
	int created = pthread_create(&monitor->thread, NULL, powerThread, monitor);
	if (created == 0) {
		pthread_mutex_lock(&monitor->startLock);
		while (monitor->started == 0) pthread_cond_wait(&monitor->startSignal, &monitor->startLock);
		pthread_mutex_unlock(&monitor->startLock);
		if (monitor->started == 1) return true;
		(void)pthread_join(monitor->thread, NULL);
	}
	powerFail(error, created != 0 ? "cannot start the power monitor thread" : "cannot register for system power notifications");
	pthread_cond_destroy(&monitor->startSignal);
	pthread_mutex_destroy(&monitor->startLock);
	return false;
}

static bool powerUnwatch(BtrcPowerMonitor *monitor) {
	/* A signalled source stays pending, so the stop is not lost if the loop has not begun to run. */
	CFRunLoopSourceSignal(monitor->stopSource);
	CFRunLoopWakeUp(monitor->loop);
	(void)pthread_join(monitor->thread, NULL);
	pthread_cond_destroy(&monitor->startSignal);
	pthread_mutex_destroy(&monitor->startLock);
	return true;
}
