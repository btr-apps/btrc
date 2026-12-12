#ifndef BTRC_SYSTEM_CONCURRENCY_NATIVE_WORKER_JOINS_H
#define BTRC_SYSTEM_CONCURRENCY_NATIVE_WORKER_JOINS_H

/* Included after the host's BtrcSyncThread declarations. Store only native
 * handles and results. The owner keeps the workers, their contexts and all
 * managed objects alive until collection. */
#include <stdint.h>
#if !defined(_WIN32)
#include <stdatomic.h>
#endif

typedef struct BtrcSyncJoins BtrcSyncJoins;
struct BtrcJoinEntry {
	BtrcSyncThread thread;
	int status;
};

struct BtrcJoinStorage {
#if !defined(_WIN32)
	pthread_t helper;
	atomic_int finished;
#endif
	int count;
	struct BtrcJoinEntry entries[];
};

static inline BtrcSyncJoins *btrcSyncJoinsAlloc(int count) {
	if (count <= 0 || (size_t)count > (SIZE_MAX - sizeof(struct BtrcJoinStorage)) / sizeof(struct BtrcJoinEntry)) { return NULL; }
	struct BtrcJoinStorage *batch = calloc(1, sizeof(*batch) + (size_t)count * sizeof(struct BtrcJoinEntry));
	if (batch) { batch->count = count; }
	return (BtrcSyncJoins *)(void *)batch;
}

static inline void btrcSyncJoinsAdd(BtrcSyncJoins *joins, int index, BtrcSyncThread thread) {
	struct BtrcJoinStorage *batch = (struct BtrcJoinStorage *)(void *)joins;
	batch->entries[index].thread = thread;
}

#if !defined(_WIN32)
/* POSIX has no portable nonblocking join. One helper joins the whole pool,
 * including thread-local destructors. Its final operation publishes every
 * result. Only this native helper can then be detached, never a worker. */
static inline void *btrcSyncJoinsRun(void *raw) {
	struct BtrcJoinStorage *batch = (struct BtrcJoinStorage *)raw;
	for (int i = 0; i < batch->count; i++) {
		struct BtrcJoinEntry *entry = &batch->entries[i];
		if (!entry->thread) { continue; }
		void *result = NULL;
		int status = btrcSyncThreadJoin(entry->thread, &result);
		entry->status = status != 0 ? -1 : result != NULL ? 1 : 0;
	}
	atomic_store_explicit(&batch->finished, 1, memory_order_release);
	return NULL;
}
#endif

static inline int btrcSyncJoinsStart(BtrcSyncJoins *joins) {
#if defined(_WIN32)
	(void)joins;
	return 0;
#else
	struct BtrcJoinStorage *batch = (struct BtrcJoinStorage *)(void *)joins;
	atomic_init(&batch->finished, 0);
	return btrcSyncThreadStart(&batch->helper, btrcSyncJoinsRun, batch);
#endif
}

/* 1 pending, 0 ready to collect, -1 retry without freeing the batch. */
static inline int btrcSyncJoinsFinish(BtrcSyncJoins *joins, int wait) {
	struct BtrcJoinStorage *batch = (struct BtrcJoinStorage *)(void *)joins;
#if defined(_WIN32)
	for (int i = 0; i < batch->count; i++) {
		struct BtrcJoinEntry *entry = &batch->entries[i];
		if (!entry->thread) { continue; }
		DWORD status = WaitForSingleObject(entry->thread->handle, wait ? INFINITE : 0);
		if (status == WAIT_TIMEOUT) { return 1; }
		if (status != WAIT_OBJECT_0) { return -1; }
		entry->status = entry->thread->result ? 1 : 0;
		CloseHandle(entry->thread->handle);
		free(entry->thread);
		entry->thread = NULL;
	}
	return 0;
#else
	if (wait) { return pthread_join(batch->helper, NULL) == 0 ? 0 : -1; }
	if (!atomic_load_explicit(&batch->finished, memory_order_acquire)) { return 1; }
	return pthread_detach(batch->helper) == 0 ? 0 : -1;
#endif
}

/* 0 completed, 1 worker failure, -1 join failure. */
static inline int btrcSyncJoinsResult(BtrcSyncJoins *joins, int index) {
	struct BtrcJoinStorage *batch = (struct BtrcJoinStorage *)(void *)joins;
	return batch->entries[index].status;
}

static inline void btrcSyncJoinsFree(BtrcSyncJoins *joins) { free((void *)joins); }

#endif
