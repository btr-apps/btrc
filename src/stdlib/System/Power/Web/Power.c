/* Library.System.Power in the browser: the Screen Wake Lock API for a display
 * WakeLock, and the Battery Status API for the monitor, the source and the
 * charge. A browser without one of them reports what it would bring as
 * unsupported. There is no system lock, and a page is not told about sleep,
 * wake, the display or a lid.
 *
 * Both APIs answer through promises, which settle only when the program has
 * returned to the browser's event loop, so nothing here can wait for them.
 *
 * What a held WakeLock means: the page asks the browser for a screen wake
 * lock now, and again each time the page is shown and each time another
 * WakeLock is taken, for as long as one is held. The browser gives its lock
 * up whenever the page is hidden, and it may refuse a request (the page is
 * not visible, a permissions policy forbids it, the device is saving power).
 * A refusal arrives after btrcWakeLockAcquire has returned, so it is not
 * reported: the lock stays held, has no effect, and is asked for again as
 * above.
 *
 * The battery: navigator.getBattery() is asked once, when the program loads.
 * Until the browser has answered, the source is unknown and the charge is -1.
 * A browser reports a machine without a battery as fully charged on external
 * power, and so does this.
 *
 * Battery events use the same bounded ring as native notifications. */
#include "../PowerQueue.h"

#include <emscripten.h>

struct BtrcWakeLock {
	int kind;
};

struct BtrcPowerMonitor {
	BtrcPowerListener listener;
	BtrcPowerRing ring;
};

#include "../PowerBackend.h"

static BtrcPowerReading powerCurrent = {BTRC_POWER_SOURCE_UNKNOWN, -1};

/* A resolved promise establishes the baseline. Only later changes are events. */
EMSCRIPTEN_KEEPALIVE void btrcPowerBrowserReading(int charging, double level, int changed) {
	pthread_mutex_lock(&powerLiveLock);
	powerBrowserReading(powerLive, &powerCurrent, charging, level, changed);
	pthread_mutex_unlock(&powerLiveLock);
}

/* The state every function below shares, made on first use. */
EM_JS(void, btrcJsPowerInit, (void), {
	if (globalThis.__btrcPower) return;
	var p = {
		holders: 0,       // WakeLocks held
		sentinel: null,   // the browser's lock while it is granted
		pending: false,   // a request is unanswered
		watching: false,  // the visibilitychange listener is installed
		battery: null,    // the BatteryManager once the browser has answered
		batteryAsked: false,
		batteryRefused: false
	};
	p.hasWakeLock = function () {
		if (typeof navigator === "undefined" || typeof document === "undefined") return false;
		if (!navigator.wakeLock || typeof navigator.wakeLock.request !== "function") return false;
		// Chromium tells ahead of time when a permissions policy forbids the lock.
		var policy = document.featurePolicy;
		if (policy && typeof policy.allowsFeature === "function" && !policy.allowsFeature("screen-wake-lock")) return false;
		return true;
	};
	p.want = function () {
		if (p.holders <= 0 || p.sentinel || p.pending || document.visibilityState !== "visible") return;
		p.pending = true;
		var asked;
		try {
			asked = navigator.wakeLock.request("screen");
		} catch (error) {
			p.pending = false;
			return;
		}
		asked.then(function (sentinel) {
			p.pending = false;
			if (p.holders <= 0) {
				sentinel.release();
				return;
			}
			p.sentinel = sentinel;
			// The browser releases it when the page is hidden.
			sentinel.addEventListener("release", function () {
				if (p.sentinel === sentinel) p.sentinel = null;
			});
		}, function () {
			p.pending = false;
		});
	};
	p.hasBattery = function () {
		return typeof navigator !== "undefined" && typeof navigator.getBattery === "function" && !p.batteryRefused;
	};
	p.read = function (changed) {
		var battery = p.battery;
		if (battery) Module._btrcPowerBrowserReading(battery.charging ? 1 : 0, Number(battery.level), changed);
	};
	p.changed = function () { p.read(1); };
	p.askBattery = function () {
		if (p.batteryAsked || !p.hasBattery()) return;
		p.batteryAsked = true;
		var asked;
		try {
			asked = navigator.getBattery();
		} catch (error) {
			p.batteryRefused = true;
			return;
		}
		asked.then(function (battery) {
			p.battery = battery;
			p.read(0);
			battery.addEventListener("chargingchange", p.changed);
			battery.addEventListener("levelchange", p.changed);
		}, function () {
			p.batteryRefused = true;
		});
	};
	globalThis.__btrcPower = p;
})

EM_JS(void, btrcJsPowerAskBattery, (void), {
	globalThis.__btrcPower.askBattery();
})

EM_JS(int, btrcJsPowerHasWakeLock, (void), {
	return globalThis.__btrcPower.hasWakeLock() ? 1 : 0;
})

EM_JS(void, btrcJsPowerHold, (void), {
	var p = globalThis.__btrcPower;
	p.holders++;
	if (!p.watching) {
		p.watching = true;
		document.addEventListener("visibilitychange", p.want);
	}
	p.want();
})

EM_JS(void, btrcJsPowerDrop, (void), {
	var p = globalThis.__btrcPower;
	if (p.holders <= 0) return;
	p.holders--;
	if (p.holders > 0) return;
	var sentinel = p.sentinel;
	p.sentinel = null;
	if (sentinel) sentinel.release();
})

EM_JS(int, btrcJsPowerHasBattery, (void), {
	return globalThis.__btrcPower.hasBattery() ? 1 : 0;
})

EM_JS(void, btrcJsPowerRead, (void), {
	globalThis.__btrcPower.read(0);
})

/* The battery is asked for as the program loads, so the answer is there by
 * the time a program that has been through the event loop wants it. */
__attribute__((constructor)) static void powerBegin(void) {
	btrcJsPowerInit();
	btrcJsPowerAskBattery();
}

/* --- WakeLock --- */

int btrcWakeLockSupported(int kind) {
	btrcJsPowerInit();
	return kind == BTRC_WAKE_LOCK_DISPLAY && btrcJsPowerHasWakeLock() != 0;
}

static const char *powerLockError(int kind) {
	if (kind != BTRC_WAKE_LOCK_DISPLAY) return "a browser has no such kind of wake lock";
	return btrcWakeLockSupported(kind) ? NULL : "the browser has no Screen Wake Lock API for this page";
}

static bool powerHoldLock(BtrcWakeLock *lock, int kind, const char *reason, char **error) {
	(void)reason;
	(void)error;
	lock->kind = kind;
	btrcJsPowerHold();
	return true;
}

static void powerDropLock(BtrcWakeLock *lock) {
	(void)lock;
	btrcJsPowerDrop();
}

/* --- Power source --- */

static BtrcPowerReading powerRead(void) {
	btrcJsPowerInit();
	btrcJsPowerAskBattery();
	btrcJsPowerRead();
	pthread_mutex_lock(&powerLiveLock);
	BtrcPowerReading reading = powerCurrent;
	pthread_mutex_unlock(&powerLiveLock);
	return reading;
}

int btrcPowerSourceNow(void) { return powerRead().source; }

int btrcPowerBatteryPercentNow(void) { return powerRead().percent; }

/* --- Monitor --- */

int btrcPowerMonitorReports(int kind) {
	if (!powerBatteryEvent(kind)) return 0;
	btrcJsPowerInit();
	return btrcJsPowerHasBattery();
}

static bool powerWatch(BtrcPowerMonitor *monitor, char **error) {
	(void)monitor;
	(void)error;
	btrcJsPowerInit();
	btrcJsPowerAskBattery();
	return true;
}

static bool powerUnwatch(BtrcPowerMonitor *monitor) {
	(void)monitor;
	return true;
}
