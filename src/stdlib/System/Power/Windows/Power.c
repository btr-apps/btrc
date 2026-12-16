/* Library.System.Power on Windows: power requests for WakeLock (they show in
 * `powercfg /requests` with the reason), and suspend/resume and power-setting
 * notifications delivered to a callback, with no window, for the monitor.
 *
 * The notification functions live in powrprof.dll. It is loaded at run time,
 * so nothing links it, and a system whose powrprof.dll lacks a function
 * reports the events that function would bring as not delivered.
 *
 * The system calls back on threads of its own. A callback finds its monitor in
 * the list of live monitors under a lock, so one that arrives while a monitor
 * stops, or after, touches nothing that was freed. */
#include "../PowerNative.h"
#include "../PowerQueue.h"

#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct BtrcWakeLock {
	HANDLE request;
	int kind;
};

struct BtrcPowerMonitor {
	BtrcPowerRing ring;
	BtrcPowerListener listener;
	PVOID suspendResume;
	PVOID settings[POWER_SETTING_COUNT];
	BtrcPowerDesktop state;
};

#include "../PowerBackend.h"

static void powerFailCode(char **error, const char *what, unsigned long code) {
	char text[128];
	snprintf(text, sizeof(text), "%s failed with error %lu", what, code);
	powerFail(error, text);
}

/* --- powrprof.dll --- */

/* DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS and its callback, which the MinGW
 * headers do not declare. */
typedef ULONG CALLBACK PowerNotifyRoutine(PVOID context, ULONG type, PVOID setting);

typedef struct {
	PowerNotifyRoutine *callback;
	PVOID context;
} PowerNotifySubscription;

enum { POWER_NOTIFY_CALLBACK = 2 }; /* DEVICE_NOTIFY_CALLBACK */

typedef DWORD WINAPI PowerRegisterSuspendResume(DWORD flags, HANDLE recipient, PVOID *registration);
typedef DWORD WINAPI PowerUnregisterSuspendResume(PVOID registration);
typedef DWORD WINAPI PowerRegisterSetting(const GUID *setting, DWORD flags, HANDLE recipient, PVOID *registration);
typedef DWORD WINAPI PowerUnregisterSetting(PVOID registration);
typedef BOOLEAN WINAPI PowerGetCapabilities(SYSTEM_POWER_CAPABILITIES *capabilities);

typedef struct {
	PowerRegisterSuspendResume *registerSuspendResume;
	PowerUnregisterSuspendResume *unregisterSuspendResume;
	PowerRegisterSetting *registerSetting;
	PowerUnregisterSetting *unregisterSetting;
	PowerGetCapabilities *capabilities;
} PowerProfile;

static INIT_ONCE powerProfileOnce = INIT_ONCE_STATIC_INIT;
static PowerProfile powerProfileFunctions;

/* ISO C has no conversion between FARPROC and another function type but
 * through a function pointer cast, which is what this is. */
static void (*powerSymbol(HMODULE library, const char *name))(void) {
	return (void (*)(void))GetProcAddress(library, name);
}

static BOOL CALLBACK powerProfileLoad(PINIT_ONCE once, PVOID parameter, PVOID *context) {
	(void)once;
	(void)parameter;
	(void)context;
	/* The library stays loaded for the life of the process. */
	HMODULE library = LoadLibraryExW(L"powrprof.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
	if (library == NULL) return TRUE;
	powerProfileFunctions.registerSuspendResume = (PowerRegisterSuspendResume *)powerSymbol(library, "PowerRegisterSuspendResumeNotification");
	powerProfileFunctions.unregisterSuspendResume = (PowerUnregisterSuspendResume *)powerSymbol(library, "PowerUnregisterSuspendResumeNotification");
	powerProfileFunctions.registerSetting = (PowerRegisterSetting *)powerSymbol(library, "PowerSettingRegisterNotification");
	powerProfileFunctions.unregisterSetting = (PowerUnregisterSetting *)powerSymbol(library, "PowerSettingUnregisterNotification");
	powerProfileFunctions.capabilities = (PowerGetCapabilities *)powerSymbol(library, "GetPwrCapabilities");
	return TRUE;
}

static const PowerProfile *powerProfile(void) {
	(void)InitOnceExecuteOnce(&powerProfileOnce, powerProfileLoad, NULL, NULL);
	return &powerProfileFunctions;
}

static int powerHasSuspendResume(void) {
	const PowerProfile *profile = powerProfile();
	return profile->registerSuspendResume != NULL && profile->unregisterSuspendResume != NULL;
}

static int powerHasSettings(void) {
	const PowerProfile *profile = powerProfile();
	return profile->registerSetting != NULL && profile->unregisterSetting != NULL;
}

/* A desktop has no lid switch, and the system says so. */
static int powerHasLid(void) {
	const PowerProfile *profile = powerProfile();
	if (profile->capabilities == NULL) return 0;
	SYSTEM_POWER_CAPABILITIES capabilities;
	memset(&capabilities, 0, sizeof(capabilities));
	if (!profile->capabilities(&capabilities)) return 0;
	return capabilities.LidPresent ? 1 : 0;
}

/* --- WakeLock --- */

int btrcWakeLockSupported(int kind) {
	return powerLockKind(kind);
}

static const char *powerLockError(int kind) {
	return powerLockKind(kind) ? NULL : "no such kind of wake lock";
}

static bool powerHoldLock(BtrcWakeLock *lock, int kind, const char *reason, char **error) {
	int units = MultiByteToWideChar(CP_UTF8, 0, reason, -1, NULL, 0);
	if (units <= 0) {
		powerFail(error, "the reason is not UTF-8");
		return false;
	}
	wchar_t *wide = (wchar_t *)calloc((size_t)units, sizeof(*wide));
	if (wide == NULL) {
		powerFail(error, "out of memory");
		return false;
	}
	(void)MultiByteToWideChar(CP_UTF8, 0, reason, -1, wide, units);
	REASON_CONTEXT context;
	memset(&context, 0, sizeof(context));
	context.Version = POWER_REQUEST_CONTEXT_VERSION;
	context.Flags = POWER_REQUEST_CONTEXT_SIMPLE_STRING;
	context.Reason.SimpleReasonString = wide;
	/* The system copies the reason. */
	lock->request = PowerCreateRequest(&context);
	unsigned long createError = GetLastError();
	free(wide);
	if (lock->request == NULL || lock->request == INVALID_HANDLE_VALUE) {
		powerFailCode(error, "PowerCreateRequest", createError);
		return false;
	}
	lock->kind = kind;
	/* A display request alone leaves the system free to sleep with the display on, so it takes both. */
	BOOL set = PowerSetRequest(lock->request, PowerRequestSystemRequired);
	if (set && kind == BTRC_WAKE_LOCK_DISPLAY) set = PowerSetRequest(lock->request, PowerRequestDisplayRequired);
	if (!set) {
		powerFailCode(error, "PowerSetRequest", GetLastError());
		(void)CloseHandle(lock->request);
		return false;
	}
	return true;
}

static void powerDropLock(BtrcWakeLock *lock) {
	if (lock->kind == BTRC_WAKE_LOCK_DISPLAY) (void)PowerClearRequest(lock->request, PowerRequestDisplayRequired);
	(void)PowerClearRequest(lock->request, PowerRequestSystemRequired);
	(void)CloseHandle(lock->request);
}

/* --- Power source --- */

static BtrcPowerReading powerRead(void) {
	SYSTEM_POWER_STATUS status;
	if (!GetSystemPowerStatus(&status)) return powerUnknown();
	return powerWindowsStatus(status.ACLineStatus, status.BatteryFlag, status.BatteryLifePercent);
}

int btrcPowerSourceNow(void) { return powerRead().source; }

int btrcPowerBatteryPercentNow(void) { return powerRead().percent; }

/* --- Monitor --- */

int btrcPowerMonitorReports(int kind) {
	bool settings = powerHasSettings();
	return powerWindowsReports(kind, powerHasSuspendResume(), settings, settings && powerLidEvent(kind) && powerHasLid());
}

/* The settings the monitor follows, with the values winnt.h gives them. They
 * are spelled out here so nothing links the toolchain's table of identifiers. */
static const GUID powerSettingLid = {0xba3e0f4d, 0xb817, 0x4094, {0xa2, 0xd1, 0xd5, 0x63, 0x79, 0xe6, 0xa0, 0xf3}};     /* GUID_LIDSWITCH_STATE_CHANGE */
static const GUID powerSettingSource = {0x5d3e9a59, 0xe9d5, 0x4b00, {0xa6, 0xbd, 0xff, 0x34, 0xff, 0x51, 0x65, 0x48}};  /* GUID_ACDC_POWER_SOURCE */
static const GUID powerSettingCharge = {0xa7ad8041, 0xb45a, 0x4cae, {0x87, 0xa3, 0xee, 0xcb, 0xb4, 0x68, 0xa9, 0xe1}};  /* GUID_BATTERY_PERCENTAGE_REMAINING */
static const GUID powerSettingDisplay = {0x6fe69556, 0x704a, 0x47a0, {0x8f, 0x24, 0xc2, 0x8d, 0x93, 0x6f, 0xda, 0x47}}; /* GUID_CONSOLE_DISPLAY_STATE */

static const GUID *const powerSettings[POWER_SETTING_COUNT] = {
	[POWER_SETTING_SOURCE] = &powerSettingSource, [POWER_SETTING_CHARGE] = &powerSettingCharge,
	[POWER_SETTING_LID] = &powerSettingLid, [POWER_SETTING_DISPLAY] = &powerSettingDisplay
};

static void powerSettingChanged(BtrcPowerMonitor *monitor, const POWERBROADCAST_SETTING *setting) {
	BtrcPowerSetting payload = powerSettingValue(setting->Data, setting->DataLength);
	if (!payload.valid) return;
	for (int index = 0; index < POWER_SETTING_COUNT; index++) {
		if (!IsEqualGUID(&setting->PowerSetting, powerSettings[index])) continue;
		bool present = index == POWER_SETTING_CHARGE && btrcPowerBatteryPercentNow() >= 0;
		powerWindowsSetting(&monitor->ring, &monitor->state, index, payload.value, present);
		return;
	}
}

static ULONG CALLBACK powerNotified(PVOID context, ULONG type, PVOID setting) {
	BtrcPowerMonitor *monitor = (BtrcPowerMonitor *)context;
	AcquireSRWLockExclusive(&powerLiveLock);
	if (powerListening(powerLive, monitor)) {
		if (type == PBT_APMSUSPEND) {
			powerPush(&monitor->ring, BTRC_POWER_EVENT_SLEEP, monitor->state.reading.percent);
		} else if (type == PBT_APMRESUMEAUTOMATIC) {
			/* Every wake sends this; PBT_APMRESUMESUSPEND follows it only when a person caused the wake. */
			powerPush(&monitor->ring, BTRC_POWER_EVENT_WAKE, monitor->state.reading.percent);
		} else if (type == PBT_POWERSETTINGCHANGE && setting != NULL) {
			powerSettingChanged(monitor, (const POWERBROADCAST_SETTING *)setting);
		}
	}
	ReleaseSRWLockExclusive(&powerLiveLock);
	return ERROR_SUCCESS;
}

static bool powerUnwatch(BtrcPowerMonitor *monitor) {
	const PowerProfile *profile = powerProfile();
	for (int index = 0; index < POWER_SETTING_COUNT; index++) {
		if (monitor->settings[index] != NULL) (void)profile->unregisterSetting(monitor->settings[index]);
		monitor->settings[index] = NULL;
	}
	if (monitor->suspendResume != NULL) (void)profile->unregisterSuspendResume(monitor->suspendResume);
	monitor->suspendResume = NULL;
	return true;
}

static bool powerWatch(BtrcPowerMonitor *monitor, char **error) {
	const PowerProfile *profile = powerProfile();
	powerDesktopInit(&monitor->state, btrcPowerMonitorReports(BTRC_POWER_EVENT_LID_CLOSED),
		btrcPowerMonitorReports(BTRC_POWER_EVENT_DISPLAY_OFF));
	monitor->state.reading = powerRead();
	/* The system copies the subscription while it registers. */
	PowerNotifySubscription subscription;
	subscription.callback = powerNotified;
	subscription.context = monitor;
	DWORD status = ERROR_SUCCESS;
	const char *failed = NULL;
	if (powerHasSuspendResume()) {
		status = profile->registerSuspendResume(POWER_NOTIFY_CALLBACK, (HANDLE)&subscription, &monitor->suspendResume);
		if (status != ERROR_SUCCESS) failed = "PowerRegisterSuspendResumeNotification";
	}
	if (failed == NULL && powerHasSettings()) {
		for (int index = 0; index < POWER_SETTING_COUNT; index++) {
			if (!powerWantsSetting(&monitor->state, index)) continue;
			status = profile->registerSetting(powerSettings[index], POWER_NOTIFY_CALLBACK, (HANDLE)&subscription, &monitor->settings[index]);
			if (status != ERROR_SUCCESS) {
				failed = "PowerSettingRegisterNotification";
				break;
			}
		}
	}
	if (failed == NULL) return true;
	powerFailCode(error, failed, (unsigned long)status);
	(void)powerUnwatch(monitor);
	return false;
}
