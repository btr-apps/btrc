/* A worker can have returned from user code while a pthread key destructor
 * still uses its context. A shutdown that signals at user return is early. */
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>

static atomic_int reject_next_join;

static int checked_join(pthread_t thread, void **result) {
	if (atomic_exchange(&reject_next_join, 0)) { return EBUSY; }
	return pthread_join(thread, result);
}

#define pthread_join checked_join
#include "NativeThreads.h"
#undef pthread_join

typedef struct {
	atomic_int in_destructor;
	atomic_int released;
	atomic_int disposed;
} WorkerContext;

static pthread_key_t key;

static void dispose(void *raw) {
	WorkerContext *context = raw;
	atomic_store(&context->in_destructor, 1);
	while (!atomic_load(&context->released)) { sched_yield(); }
	atomic_store(&context->disposed, 1);
}

static void *worker(void *raw) {
	assert(pthread_setspecific(key, raw) == 0);
	return raw;
}

static BtrcSyncJoins *start_joins(BtrcSyncThread thread) {
	BtrcSyncJoins *joins = btrcSyncJoinsAlloc(2);
	assert(joins);
	/* Leave the second entry empty, as on a partial join retry. */
	btrcSyncJoinsAdd(joins, 0, thread);
	assert(btrcSyncJoinsStart(joins) == 0);
	return joins;
}

static void check_shutdown(int wait) {
	WorkerContext context = {0};
	BtrcSyncThread thread;
	assert(btrcSyncThreadStart(&thread, worker, &context) == 0);
	while (!atomic_load(&context.in_destructor)) { sched_yield(); }
	atomic_store(&reject_next_join, 1);
	BtrcSyncJoins *joins = start_joins(thread);
	int status;
	do { status = btrcSyncJoinsFinish(joins, 0); } while (status == 1);
	assert(status == 0 && btrcSyncJoinsResult(joins, 0) == -1);
	btrcSyncJoinsFree(joins);
	joins = start_joins(thread);
	assert(btrcSyncJoinsFinish(joins, 0) == 1);
	assert(!atomic_load(&context.disposed));
	atomic_store(&context.released, 1);
	do { status = btrcSyncJoinsFinish(joins, wait); } while (status == 1);
	assert(status == 0 && atomic_load(&context.disposed));
	assert(btrcSyncJoinsResult(joins, 0) == 1);
	btrcSyncJoinsFree(joins);
}

int main(void) {
	assert(pthread_key_create(&key, dispose) == 0);
	check_shutdown(0);
	check_shutdown(1);
	assert(pthread_key_delete(key) == 0);
	puts("PASS: worker lifetime through TLS cleanup");
	return 0;
}
