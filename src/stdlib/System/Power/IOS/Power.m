/* Library.System.Power on iOS and iPadOS: the application's idle timer for a
 * display WakeLock, and UIDevice's battery notifications for the monitor.
 *
 * An app cannot keep the device awake with the display off, and iOS does not
 * tell it about sleep, wake, the display or a lid, so there is no system lock
 * and none of those events.
 *
 * UIApplication and UIDevice belong to the main thread. A call from another
 * thread hands its work to the main queue and waits up to five seconds for
 * it: a process whose main thread runs no queue (one that never entered
 * UIApplicationMain) gets a refusal instead of a hang. Everything below that
 * is marked "main thread" runs only there, so it needs no lock.
 *
 * This file is compiled without ARC, like the stdlib's other Objective-C
 * sources. */
#include "../PowerNative.h"
#include "../PowerQueue.h"

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

/* --- The main thread --- */

enum { POWER_MAIN_WAIT_SECONDS = 5 };

typedef struct {
	atomic_int state; /* 0 waiting, 1 running or done, 2 given up on */
	dispatch_semaphore_t done;
} PowerMainCall;

/* Runs `work` on the main thread and waits for it. Returns 0, with `work`
 * never to run, when the main thread did not take it in time. */
static int powerOnMain(void (^work)(void)) {
	if (pthread_main_np() != 0) {
		@autoreleasepool {
			work();
		}
		return 1;
	}
	PowerMainCall *call = (PowerMainCall *)calloc(1u, sizeof(*call));
	if (call == NULL) return 0;
	call->done = dispatch_semaphore_create(0);
	if (call->done == NULL) {
		free(call);
		return 0;
	}
	atomic_init(&call->state, 0);
	dispatch_async(dispatch_get_main_queue(), ^{
		int waiting = 0;
		if (atomic_compare_exchange_strong(&call->state, &waiting, 1)) {
			work();
			dispatch_semaphore_signal(call->done);
		} else {
			/* The caller gave up, and left the call for this block to free. */
			dispatch_release(call->done);
			free(call);
		}
	});
	if (dispatch_semaphore_wait(call->done, dispatch_time(DISPATCH_TIME_NOW, (int64_t)POWER_MAIN_WAIT_SECONDS * (int64_t)NSEC_PER_SEC)) != 0) {
		int waiting = 0;
		if (atomic_compare_exchange_strong(&call->state, &waiting, 2)) return 0;
		/* The work began as the wait ran out: it is running, so it will finish. */
		(void)dispatch_semaphore_wait(call->done, DISPATCH_TIME_FOREVER);
	}
	dispatch_release(call->done);
	free(call);
	return 1;
}

/* Runs `work` on the main thread, now when this is the main thread and
 * otherwise whenever the main queue next runs. For giving things back, which
 * has nothing to report. */
static void powerOnMainLater(void (^work)(void)) {
	if (pthread_main_np() != 0) {
		@autoreleasepool {
			work();
		}
		return;
	}
	dispatch_async(dispatch_get_main_queue(), work);
}

struct BtrcWakeLock {
	int kind;
};

struct BtrcPowerMonitor {
	BtrcPowerQueue queue;
	id levelObserver; /* main thread, like the rest */
	id stateObserver;
	BtrcPowerReading reading;
};

#define BTRC_POWER_PRIVATE_QUEUE
#include "../PowerBackend.h"

/* --- WakeLock --- */

/* Main thread: how many display locks are held, and the idle timer's setting before the first. */
static BtrcPowerHolders powerDisplay;

int btrcWakeLockSupported(int kind) {
	if (kind != BTRC_WAKE_LOCK_DISPLAY) return 0;
	__block int running = 0;
	(void)powerOnMain(^{
		running = UIApplication.sharedApplication != nil ? 1 : 0;
	});
	return running;
}

static const char *powerLockError(int kind) {
	return kind == BTRC_WAKE_LOCK_DISPLAY ? NULL : "iOS has no such kind of wake lock";
}

static bool powerHoldLock(BtrcWakeLock *lock, int kind, const char *reason, char **error) {
	(void)reason;
	lock->kind = kind;
	__block int held = 0;
	int ran = powerOnMain(^{
		UIApplication *application = UIApplication.sharedApplication;
		if (application == nil) return;
		(void)powerHold(&powerDisplay, application.idleTimerDisabled);
		application.idleTimerDisabled = YES;
		held = 1;
	});
	if (!held) {
		powerFail(error, ran ? "the process has no UIApplication" : "the main thread did not answer");
		return false;
	}
	return true;
}

static void powerDropLock(BtrcWakeLock *lock) {
	(void)lock;
	powerOnMainLater(^{
		if (powerDrop(&powerDisplay)) UIApplication.sharedApplication.idleTimerDisabled = powerDisplay.original;
	});
}

/* --- Battery --- */

/* Main thread: how many readers need battery monitoring on, and its setting before the first. */
static BtrcPowerHolders powerBattery;

static void powerBatteryBegin(void) {
	UIDevice *device = UIDevice.currentDevice;
	if (powerHold(&powerBattery, device.batteryMonitoringEnabled)) {
		device.batteryMonitoringEnabled = YES;
	}
}

static void powerBatteryEnd(void) {
	if (powerDrop(&powerBattery)) UIDevice.currentDevice.batteryMonitoringEnabled = powerBattery.original;
}

/* Main thread, with battery monitoring on. */
static BtrcPowerReading powerRead(void) {
	UIDevice *device = UIDevice.currentDevice;
	UIDeviceBatteryState state = device.batteryState;
	return powerReading(state == UIDeviceBatteryStateUnplugged,
		state == UIDeviceBatteryStateCharging || state == UIDeviceBatteryStateFull,
		powerDevicePercent(device.batteryLevel));
}

static BtrcPowerReading powerReadNow(void) {
	__block BtrcPowerReading reading = powerUnknown();
	(void)powerOnMain(^{
		powerBatteryBegin();
		reading = powerRead();
		powerBatteryEnd();
	});
	return reading;
}

int btrcPowerSourceNow(void) { return powerReadNow().source; }

int btrcPowerBatteryPercentNow(void) { return powerReadNow().percent; }

/* --- Monitor --- */

/* A device that tells its battery state delivers the battery events. The
 * Simulator tells nothing: its state is "unknown" and it posts no
 * notification. */
int btrcPowerMonitorReports(int kind) {
	if (!powerBatteryEvent(kind)) return 0;
	return btrcPowerSourceNow() != BTRC_POWER_SOURCE_UNKNOWN;
}

/* Main thread: UIKit posts both battery notifications there. */
static void powerBatteryChanged(BtrcPowerMonitor *monitor) {
	powerUpdateReading(&monitor->queue, &monitor->reading, powerRead());
}

static bool powerWatch(BtrcPowerMonitor *monitor, char **error) {
	int ran = powerOnMain(^{
		powerBatteryBegin();
		monitor->reading = powerRead();
		NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
		UIDevice *device = UIDevice.currentDevice;
		/* With no queue named, a block runs on the thread that posts, which is the main thread. */
		monitor->levelObserver = [[center addObserverForName:UIDeviceBatteryLevelDidChangeNotification object:device queue:nil usingBlock:^(NSNotification *note) {
			(void)note;
			powerBatteryChanged(monitor);
		}] retain];
		monitor->stateObserver = [[center addObserverForName:UIDeviceBatteryStateDidChangeNotification object:device queue:nil usingBlock:^(NSNotification *note) {
			(void)note;
			powerBatteryChanged(monitor);
		}] retain];
	});
	if (!ran) powerFail(error, "the main thread did not answer");
	return ran != 0;
}

/* The observers are removed where their blocks run, so none is running when the monitor is freed. */
static bool powerUnwatch(BtrcPowerMonitor *monitor) {
	powerOnMainLater(^{
		NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
		[center removeObserver:monitor->levelObserver];
		[center removeObserver:monitor->stateObserver];
		[monitor->levelObserver release];
		[monitor->stateObserver release];
		powerBatteryEnd();
		powerRetire(NULL, monitor);
	});
	return false;
}
