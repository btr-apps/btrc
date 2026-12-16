#ifndef BTRC_SYSTEM_POWER_BACKEND_H
#define BTRC_SYSTEM_POWER_BACKEND_H

/* Included after the backend's monitor and wake-lock records. Apple
 * callbacks belong to one monitor. Windows, Android and the web lock the
 * live list and its rings together so callbacks cannot race retirement. */
#include "PowerQueue.h"

static const char *powerLockError(int kind);
static bool powerHoldLock(BtrcWakeLock *lock, int kind, const char *reason, char **error);
static void powerDropLock(BtrcWakeLock *lock);
static bool powerWatch(BtrcPowerMonitor *monitor, char **error);
static bool powerUnwatch(BtrcPowerMonitor *monitor);

#if defined(BTRC_POWER_PRIVATE_QUEUE)
static BtrcPowerListener **powerListeners(void) { return NULL; }
static BtrcPowerListener *powerListener(BtrcPowerMonitor *monitor) { (void)monitor; return NULL; }
static void powerPrepare(BtrcPowerMonitor *monitor) { btrcPowerQueueInit(&monitor->queue); }
static void powerFinish(BtrcPowerMonitor *monitor) { btrcPowerQueueDestroy(&monitor->queue); }
static BtrcPowerRing *powerEnterQueue(BtrcPowerMonitor *monitor) {
	btrcPowerQueueLockTake(&monitor->queue.lock);
	return &monitor->queue.ring;
}
static void powerLeaveQueue(BtrcPowerMonitor *monitor) { btrcPowerQueueLockGive(&monitor->queue.lock); }
#else
#if defined(_WIN32)
static BtrcPowerQueueLock powerLiveLock = SRWLOCK_INIT;
#else
static BtrcPowerQueueLock powerLiveLock = PTHREAD_MUTEX_INITIALIZER;
#endif
static BtrcPowerListener *powerLive;
static BtrcPowerListener **powerListeners(void) { return &powerLive; }
static BtrcPowerListener *powerListener(BtrcPowerMonitor *monitor) { return &monitor->listener; }
static void powerPrepare(BtrcPowerMonitor *monitor) { (void)monitor; }
static void powerFinish(BtrcPowerMonitor *monitor) { (void)monitor; }
static BtrcPowerRing *powerEnterQueue(BtrcPowerMonitor *monitor) {
	btrcPowerQueueLockTake(&powerLiveLock);
	return &monitor->ring;
}
static void powerLeaveQueue(BtrcPowerMonitor *monitor) {
	(void)monitor;
	btrcPowerQueueLockGive(&powerLiveLock);
}
#endif

#include "Native/PowerLifecyclePolicy.generated.h"

BtrcWakeLock *btrcWakeLockAcquire(int kind, const char *reason, char **error) {
	return powerAcquire(sizeof(BtrcWakeLock), kind, reason, error);
}

void btrcWakeLockRelease(BtrcWakeLock *lock) { powerRelease(lock); }

BtrcPowerMonitor *btrcPowerMonitorStart(char **error) {
	return powerSubscribe(powerListeners(), sizeof(BtrcPowerMonitor), error);
}

int btrcPowerMonitorNext(BtrcPowerMonitor *monitor, int *kind, int *percent) {
	return powerNext(monitor, kind, percent);
}

void btrcPowerMonitorStop(BtrcPowerMonitor *monitor) {
	powerUnsubscribe(powerListeners(), monitor);
}

#endif
