/* The raw boundaries without the btrc runtime, as an emulator core or a QEMU
 * backend would use them: RecordRing.h and SnapshotCell.h on a region this
 * program maps itself.
 *
 *   threads  one producer thread, then four, against a consumer thread that
 *            sleeps on an eventfd or pipe doorbell; a writer thread and three
 *            readers on a snapshot cell (run under ThreadSanitizer)
 *   claims   a producer process that dies holding a claim: the consumer
 *            steps over it and reads on */

#if !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif

#include "../../../src/stdlib/System/IPC/RecordRing.h"
#include "../../../src/stdlib/System/IPC/SnapshotCell.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

#define RECORDS 400000u
#define PRODUCERS 4u

typedef struct Event {
	uint32_t producer;
	uint32_t sequence;
	uint64_t check;
} Event;

static void *region;
static size_t regionBytes;
static int bell[2]; /* read end, write end */
static int failed;

static void fail(const char *what) {
	fprintf(stderr, "FAIL: %s\n", what);
	failed = 1;
}

static uint64_t everyoneRuns(uint32_t processId) {
	(void)processId;
	return 1;
}

static uint64_t processToken(uint32_t processId) { return kill((pid_t)processId, 0) == 0 || errno != ESRCH ? 1 : 0; }

static void *mapRegion(size_t bytes) {
	void *memory = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
	return memory == MAP_FAILED ? NULL : memory;
}

typedef struct Producer {
	uint32_t index;
	uint32_t count;
} Producer;

static void *produce(void *argument) {
	Producer *producer = (Producer *)argument;
	BtrcRecordRingView view;
	if (!btrcRecordRingView(region, regionBytes, &view) || !btrcRecordRingAttachProducer(&view, 100u + producer->index, 1, bell[1], everyoneRuns)) {
		fail("attach producer");
		return NULL;
	}
	for (uint32_t sequence = 0; sequence < producer->count; sequence++) {
		Event event = {producer->index, sequence, (uint64_t)sequence * 2654435761u + producer->index};
		int written;
		while ((written = btrcRecordRingTryWrite(&view, &event)) == BTRC_RECORD_RING_FULL) { sched_yield(); }
		if (written == BTRC_RECORD_RING_WRITTEN_WAKE) { btrcRecordRingRingDoorbell(view.doorbell); }
	}
	btrcRecordRingDetach(&view);
	return NULL;
}

/* One ring, `producers` threads, a consumer that parks on the doorbell
 * whenever the ring is empty. */
static void ringThreads(uint32_t mode, uint32_t producers) {
	regionBytes = btrcRecordRingRegionBytes(sizeof(Event), 256);
	region = mapRegion(regionBytes);
	if (region == NULL || !btrcRecordRingFormat(region, sizeof(Event), 256, mode) || pipe(bell) != 0) {
		fail("set up");
		return;
	}
	fcntl(bell[0], F_SETFL, O_NONBLOCK);
	fcntl(bell[1], F_SETFL, O_NONBLOCK);
	BtrcRecordRingView view;
	btrcRecordRingView(region, regionBytes, &view);
	if (!btrcRecordRingAttachConsumer(&view, 99u, 1, everyoneRuns)) { fail("attach consumer"); }
	pthread_t threads[PRODUCERS];
	Producer arguments[PRODUCERS];
	for (uint32_t i = 0; i < producers; i++) {
		arguments[i].index = i;
		arguments[i].count = RECORDS / producers;
		pthread_create(&threads[i], NULL, produce, &arguments[i]);
	}
	uint32_t next[PRODUCERS] = {0};
	uint32_t sleeps = 0;
	for (uint32_t received = 0; received < RECORDS && !failed;) {
		Event event;
		if (btrcRecordRingTryRead(&view, &event, everyoneRuns) == 1) {
			if (event.producer >= producers || event.sequence != next[event.producer] || event.check != (uint64_t)event.sequence * 2654435761u + event.producer) { fail("record out of order or changed"); }
			next[event.producer]++;
			received++;
			continue;
		}
		if (btrcRecordRingPark(&view)) {
			struct pollfd entry = {bell[0], POLLIN, 0};
			if (poll(&entry, 1, 10000) != 1) { fail("the doorbell did not ring"); }
			uint64_t drained[8];
			while (read(bell[0], drained, sizeof drained) > 0) {}
			sleeps++;
		}
		btrcRecordRingUnpark(&view);
	}
	for (uint32_t i = 0; i < producers; i++) { pthread_join(threads[i], NULL); }
	Event extra;
	if (btrcRecordRingTryRead(&view, &extra, everyoneRuns) != 0) { fail("a record too many"); }
	close(bell[0]);
	close(bell[1]);
	munmap(region, regionBytes);
	if (!failed) { printf("PASS: %u records from %u producer thread%s in order (%s), consumer slept on the doorbell\n", RECORDS, producers, producers == 1 ? "" : "s", mode == BTRC_RECORD_RING_SINGLE ? "single" : "multi"); }
	(void)sleeps;
}

static BtrcSnapshotCellHeader *cell;
static _Atomic int writing;

static void *publish(void *argument) {
	(void)argument;
	uint64_t record[16];
	for (uint64_t version = 1; version <= 200000; version++) {
		for (int i = 0; i < 16; i++) { record[i] = version; }
		if (btrcSnapshotCellPublish(cell, record, sizeof record) != version) { fail("publish version"); }
	}
	atomic_store(&writing, 0);
	return NULL;
}

static void *readSnapshots(void *argument) {
	(void)argument;
	uint64_t record[16];
	uint64_t last = 0;
	while (atomic_load(&writing) || last < 200000) {
		uint64_t version = btrcSnapshotCellRead(cell, record, 64);
		if (version == UINT64_MAX) { continue; }
		if (version < last || record[0] != version) { fail("snapshot version"); }
		for (int i = 1; i < 16; i++) {
			if (record[i] != record[0]) { fail("torn snapshot"); }
		}
		last = version;
	}
	return NULL;
}

static void snapshotThreads(void) {
	size_t bytes = btrcSnapshotCellRegionBytes(128);
	void *memory = mapRegion(bytes);
	if (memory == NULL || !btrcSnapshotCellFormat(memory, 128) || (cell = btrcSnapshotCellView(memory, bytes)) == NULL) {
		fail("snapshot set up");
		return;
	}
	atomic_store(&writing, 1);
	pthread_t writer;
	pthread_t readers[3];
	for (int i = 0; i < 3; i++) { pthread_create(&readers[i], NULL, readSnapshots, NULL); }
	pthread_create(&writer, NULL, publish, NULL);
	pthread_join(writer, NULL);
	for (int i = 0; i < 3; i++) { pthread_join(readers[i], NULL); }
	munmap(memory, bytes);
	if (!failed) { printf("PASS: 200000 snapshots to 3 reader threads, every copy whole\n"); }
}

/* A producer process claims an index and dies before committing; another
 * keeps writing. The consumer waits while the claimant runs and steps over
 * the claim once it is gone. */
static void deadClaim(void) {
	regionBytes = btrcRecordRingRegionBytes(sizeof(Event), 64);
	region = mapRegion(regionBytes);
	if (region == NULL || !btrcRecordRingFormat(region, sizeof(Event), 64, BTRC_RECORD_RING_MULTI)) {
		fail("set up");
		return;
	}
	BtrcRecordRingView consumer;
	btrcRecordRingView(region, regionBytes, &consumer);
	btrcRecordRingAttachConsumer(&consumer, (uint32_t)getpid(), 1, processToken);
	int gate[2];
	if (pipe(gate) != 0) { fail("pipe"); }
	pid_t claimant = fork();
	if (claimant == 0) {
		BtrcRecordRingView view;
		btrcRecordRingView(region, regionBytes, &view);
		if (!btrcRecordRingAttachProducer(&view, (uint32_t)getpid(), 1, BTRC_RECORD_RING_NO_DOORBELL, processToken)) { _exit(2); }
		/* What a producer does up to its commit, and no further. */
		uint64_t index = atomic_load(&view.header->tail);
		atomic_store(&view.slot->claim, index);
		if (!atomic_compare_exchange_strong(&view.header->tail, &index, index + 1u)) { _exit(3); }
		char done = 1;
		if (write(gate[1], &done, 1) != 1) { _exit(4); }
		pause();
		_exit(0);
	}
	char done = 0;
	if (read(gate[0], &done, 1) != 1) { fail("claimant"); }
	BtrcRecordRingView producer;
	btrcRecordRingView(region, regionBytes, &producer);
	btrcRecordRingAttachProducer(&producer, (uint32_t)getpid(), 1, BTRC_RECORD_RING_NO_DOORBELL, processToken);
	Event event = {7, 1, 7};
	if (btrcRecordRingTryWrite(&producer, &event) < 1) { fail("write behind the claim"); }
	Event got;
	if (btrcRecordRingTryRead(&consumer, &got, processToken) != 0) { fail("read past a live claim"); }
	kill(claimant, SIGKILL);
	waitpid(claimant, NULL, 0);
	if (btrcRecordRingTryRead(&consumer, &got, processToken) != 1 || got.producer != 7 || got.sequence != 1) { fail("step over the dead claim"); }
	if (btrcRecordRingTryRead(&consumer, &got, processToken) != 0) { fail("nothing more"); }
	close(gate[0]);
	close(gate[1]);
	munmap(region, regionBytes);
	if (!failed) { printf("PASS: a claim held by a killed producer process is stepped over\n"); }
}

int main(int argc, char **argv) {
	const char *what = argc > 1 ? argv[1] : "threads";
	if (strcmp(what, "threads") == 0) {
		ringThreads(BTRC_RECORD_RING_SINGLE, 1);
		ringThreads(BTRC_RECORD_RING_MULTI, PRODUCERS);
		snapshotThreads();
	} else if (strcmp(what, "claims") == 0) {
		deadClaim();
	} else {
		fprintf(stderr, "usage: %s threads|claims\n", argv[0]);
		return 2;
	}
	return failed;
}
