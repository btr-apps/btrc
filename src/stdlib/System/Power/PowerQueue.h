#ifndef BTRC_SYSTEM_POWER_QUEUE_H
#define BTRC_SYSTEM_POWER_QUEUE_H

/* The event queue a backend's monitor fills from the system's callback thread
 * and btrcPowerMonitorNext drains. It holds the newest BTRC_POWER_QUEUE_SIZE
 * events: when the program does not drain it, the oldest are dropped. */

#include "PowerNative.h"
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#include <windows.h>
typedef SRWLOCK BtrcPowerQueueLock;
static inline void btrcPowerQueueLockInit(BtrcPowerQueueLock *lock) { InitializeSRWLock(lock); }
static inline void btrcPowerQueueLockDestroy(BtrcPowerQueueLock *lock) { (void)lock; }
static inline void btrcPowerQueueLockTake(BtrcPowerQueueLock *lock) { AcquireSRWLockExclusive(lock); }
static inline void btrcPowerQueueLockGive(BtrcPowerQueueLock *lock) { ReleaseSRWLockExclusive(lock); }
#else
#include <pthread.h>
typedef pthread_mutex_t BtrcPowerQueueLock;
static inline void btrcPowerQueueLockInit(BtrcPowerQueueLock *lock) { (void)pthread_mutex_init(lock, NULL); }
static inline void btrcPowerQueueLockDestroy(BtrcPowerQueueLock *lock) { (void)pthread_mutex_destroy(lock); }
static inline void btrcPowerQueueLockTake(BtrcPowerQueueLock *lock) { (void)pthread_mutex_lock(lock); }
static inline void btrcPowerQueueLockGive(BtrcPowerQueueLock *lock) { (void)pthread_mutex_unlock(lock); }
#endif

typedef struct {
	BtrcPowerQueueLock lock;
	BtrcPowerRing ring;
} BtrcPowerQueue;

static inline void btrcPowerQueueInit(BtrcPowerQueue *queue) {
	memset(queue, 0, sizeof(*queue));
	btrcPowerQueueLockInit(&queue->lock);
}

static inline void btrcPowerQueueDestroy(BtrcPowerQueue *queue) { btrcPowerQueueLockDestroy(&queue->lock); }

static inline void btrcPowerQueuePush(BtrcPowerQueue *queue, int kind, int batteryPercent) {
	btrcPowerQueueLockTake(&queue->lock);
	powerPush(&queue->ring, kind, batteryPercent);
	btrcPowerQueueLockGive(&queue->lock);
}

static inline int btrcPowerQueuePop(BtrcPowerQueue *queue, int *kind, int *batteryPercent) {
	btrcPowerQueueLockTake(&queue->lock);
	int found = powerPop(&queue->ring, kind, batteryPercent);
	btrcPowerQueueLockGive(&queue->lock);
	return found;
}

static inline void powerUpdateReading(BtrcPowerQueue *queue, BtrcPowerReading *reading, BtrcPowerReading next) {
	btrcPowerQueueLockTake(&queue->lock);
	powerReadingChanged(&queue->ring, reading, next.source, next.percent);
	btrcPowerQueueLockGive(&queue->lock);
}

#endif
