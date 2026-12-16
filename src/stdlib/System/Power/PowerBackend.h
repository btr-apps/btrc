#ifndef BTRC_SYSTEM_POWER_BACKEND_H
#define BTRC_SYSTEM_POWER_BACKEND_H

/* Included after the backend's monitor and wake-lock records. Apple
 * callbacks belong to one monitor. Windows, Android and the web lock the
 * live list and its rings together so callbacks cannot race retirement. */
#include "PowerQueue.h"

static const BtrcPowerCapabilities powerProbes;
static const BtrcPowerCapabilities *powerCapabilities(void) { return &powerProbes; }
static size_t powerLockBytes(void) { return sizeof(BtrcWakeLock); }
static size_t powerMonitorBytes(void) { return sizeof(BtrcPowerMonitor); }

#if defined(BTRC_POWER_SEPARATE_FIELDS)
static int powerMeasure(bool percent);
#else
static BtrcPowerReading powerReadNow(void);
static int powerMeasure(bool percent) {
	BtrcPowerReading reading = powerReadNow();
	return percent ? reading.percent : reading.source;
}
#endif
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

#endif
