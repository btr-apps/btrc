/* ShmRecordRing's native side: the ring of RecordRing.h in a region from
 * ShmRingPlatform.h, the role this endpoint took, and its doorbell. The
 * operations themselves are RecordRing.h's; this file adds the region, the
 * process checks and the wait. */

#include "ShmRecordRing.h"
#include "RecordRing.h"
#include "ShmRing.h"
#include "ShmRingPlatform.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* How long a waiting read sleeps before it checks that a producer still
 * runs. The doorbell wakes it as soon as a record arrives. */
#define RECORD_RING_SLICE_MILLISECONDS 100

typedef struct BtrcShmRecordRing BtrcShmRecordRing;

struct BtrcShmRecordRing {
	atomic_int references; /* first, so that nothing else moves */
	BtrcShmMapping mapping;
	BtrcRecordRingView view;
	int consumerBell; /* consumer: the end it sleeps on; -1 */
	int producerBell; /* consumer: the end it hands out; producer: its own; -1 */
	unsigned char *scratch; /* producer: a whole record, for writes shorter than one */
};

static _Thread_local int recordLastError;
static _Thread_local int recordSystemError;

static BtrcShmRecordRing *recordFail(int error, int systemError) {
	recordLastError = error;
	recordSystemError = systemError;
	return NULL;
}

int btrcShmRecordRingLastError(void) { return recordLastError; }
int btrcShmRecordRingSystemError(void) { return recordSystemError; }

static uint64_t processToken(uint32_t processId) { return btrcShmPlatformProcessToken(processId); }

static BtrcShmRecordRing *recordRelease(BtrcShmRecordRing *ring, int error, int systemError) {
	btrcShmPlatformUnmap(&ring->mapping);
	btrcShmPlatformDoorbellClose(ring->consumerBell);
	btrcShmPlatformDoorbellClose(ring->producerBell);
	free(ring->scratch);
	free(ring);
	return recordFail(error, systemError);
}

static BtrcShmRecordRing *recordAllocate(void) {
	BtrcShmRecordRing *ring = (BtrcShmRecordRing *)calloc(1, sizeof *ring);
	if (ring == NULL) { return NULL; }
	atomic_init(&ring->references, 1);
	ring->mapping.descriptor = -1;
	ring->consumerBell = -1;
	ring->producerBell = -1;
	return ring;
}

/* Formats a fresh region and takes the consumer's role in it. */
static BtrcShmRecordRing *recordBecomeConsumer(BtrcShmRecordRing *ring, uint32_t recordBytes, uint32_t capacity, int multiProducer, int doorbell) {
	btrcRecordRingFormat(ring->mapping.base, recordBytes, capacity, multiProducer ? BTRC_RECORD_RING_MULTI : BTRC_RECORD_RING_SINGLE);
	btrcRecordRingView(ring->mapping.base, ring->mapping.bytes, &ring->view);
	uint32_t processId = btrcShmPlatformProcessId();
	if (!btrcRecordRingAttachConsumer(&ring->view, processId, btrcShmPlatformProcessToken(processId), processToken)) { return recordRelease(ring, BTRC_SHM_RING_ERROR_ROLE_TAKEN, 0); }
	if (doorbell) {
		int systemError = 0;
		int error = btrcShmPlatformDoorbellOpen(&ring->consumerBell, &ring->producerBell, &systemError);
		if (error != BTRC_SHM_RING_ERROR_NONE) {
			btrcRecordRingDetach(&ring->view);
			return recordRelease(ring, error, systemError);
		}
	}
	recordFail(BTRC_SHM_RING_ERROR_NONE, 0);
	return ring;
}

static int recordSize(int recordBytes, int capacity, size_t *bytes) {
	if (recordBytes <= 0 || capacity <= 0) { return 0; }
	*bytes = btrcRecordRingRegionBytes((uint32_t)recordBytes, (uint32_t)capacity);
	return *bytes != 0;
}

BtrcShmRecordRingRef btrcShmRecordRingCreate(int recordBytes, int capacity, int multiProducer, int doorbell) {
	size_t bytes = 0;
	if (!recordSize(recordBytes, capacity, &bytes)) { return recordFail(BTRC_SHM_RING_ERROR_CAPACITY, 0); }
	BtrcShmRecordRing *ring = recordAllocate();
	if (ring == NULL) { return recordFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformCreateShared(bytes, &ring->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return recordRelease(ring, error, systemError); }
	return recordBecomeConsumer(ring, (uint32_t)recordBytes, (uint32_t)capacity, multiProducer, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingCreateNamed(const char *name, int recordBytes, int capacity, int multiProducer, int doorbell) {
	if (!btrcShmPlatformNameValid(name)) { return recordFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	size_t bytes = 0;
	if (!recordSize(recordBytes, capacity, &bytes)) { return recordFail(BTRC_SHM_RING_ERROR_CAPACITY, 0); }
	BtrcShmRecordRing *ring = recordAllocate();
	if (ring == NULL) { return recordFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformCreate(name, bytes, &ring->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return recordRelease(ring, error, systemError); }
	return recordBecomeConsumer(ring, (uint32_t)recordBytes, (uint32_t)capacity, multiProducer, doorbell);
}

/* Takes a producer's role in a mapped region. */
static BtrcShmRecordRing *recordBecomeProducer(BtrcShmRecordRing *ring, int doorbell) {
	if (!btrcRecordRingView(ring->mapping.base, ring->mapping.bytes, &ring->view)) {
		int absent = atomic_load(&((BtrcRecordRingHeader *)ring->mapping.base)->magic) == 0;
		return recordRelease(ring, absent ? BTRC_SHM_RING_ERROR_ABSENT : BTRC_SHM_RING_ERROR_FORMAT, 0);
	}
	ring->scratch = (unsigned char *)calloc(1, ring->view.recordBytes);
	if (ring->scratch == NULL) { return recordRelease(ring, BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	if (doorbell != -1) {
		ring->producerBell = btrcShmPlatformDoorbellAdopt(doorbell, &systemError);
		if (ring->producerBell == -1) { return recordRelease(ring, BTRC_SHM_RING_ERROR_SYSTEM, systemError); }
	}
	uint32_t processId = btrcShmPlatformProcessId();
	if (!btrcRecordRingAttachProducer(&ring->view, processId, btrcShmPlatformProcessToken(processId), (long long)ring->producerBell, processToken)) {
		return recordRelease(ring, BTRC_SHM_RING_ERROR_ROLE_TAKEN, 0);
	}
	recordFail(BTRC_SHM_RING_ERROR_NONE, 0);
	return ring;
}

BtrcShmRecordRingRef btrcShmRecordRingOpenNamed(const char *name, int doorbell) {
	if (!btrcShmPlatformNameValid(name)) { return recordFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	BtrcShmRecordRing *ring = recordAllocate();
	if (ring == NULL) { return recordFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformOpen(name, &ring->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return recordRelease(ring, error, systemError); }
	if (ring->mapping.bytes < BTRC_RECORD_RING_HEADER_BYTES) { return recordRelease(ring, BTRC_SHM_RING_ERROR_FORMAT, 0); }
	return recordBecomeProducer(ring, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingOpenProducer(int region, int doorbell) {
	BtrcShmRecordRing *ring = recordAllocate();
	if (ring == NULL) { return recordFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformOpenShared(region, &ring->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return recordRelease(ring, error, systemError); }
	if (ring->mapping.bytes < BTRC_RECORD_RING_HEADER_BYTES) { return recordRelease(ring, BTRC_SHM_RING_ERROR_FORMAT, 0); }
	return recordBecomeProducer(ring, doorbell);
}

void btrcShmRecordRingRetain(BtrcShmRecordRingRef ring) {
	if (ring != NULL) { atomic_fetch_add_explicit(&ring->references, 1, memory_order_relaxed); }
}

void btrcShmRecordRingClose(BtrcShmRecordRingRef ring) {
	if (ring == NULL || atomic_fetch_sub_explicit(&ring->references, 1, memory_order_acq_rel) != 1) { return; }
	int producer = !ring->view.consumer;
	btrcRecordRingDetach(&ring->view);
	/* A consumer parked on its doorbell hears of the close at once. */
	if (producer && atomic_exchange(&ring->view.header->parked, 0u) != 0u) { btrcRecordRingRingDoorbell(ring->view.doorbell); }
	recordRelease(ring, recordLastError, recordSystemError);
}

int btrcShmRecordRingRegion(BtrcShmRecordRingRef ring) { return ring->mapping.descriptor; }
int btrcShmRecordRingProducerDoorbell(BtrcShmRecordRingRef ring) { return ring->producerBell; }
int btrcShmRecordRingConsumerDoorbell(BtrcShmRecordRingRef ring) { return ring->consumerBell; }
int btrcShmRecordRingRecordBytes(BtrcShmRecordRingRef ring) { return (int)ring->view.recordBytes; }
int btrcShmRecordRingCapacity(BtrcShmRecordRingRef ring) { return (int)(ring->view.mask + 1u); }
int btrcShmRecordRingIsConsumer(BtrcShmRecordRingRef ring) { return ring->view.consumer; }
int btrcShmRecordRingIsMultiProducer(BtrcShmRecordRingRef ring) { return ring->view.mode == BTRC_RECORD_RING_MULTI; }

int btrcShmRecordRingPending(BtrcShmRecordRingRef ring) {
	uint64_t pending = btrcRecordRingPending(&ring->view);
	return pending > ring->view.mask + 1u ? (int)(ring->view.mask + 1u) : (int)pending;
}

static int slotPeerState(BtrcRecordRingSlot *slot) {
	if (btrcRecordRingSlotLive(slot, processToken)) { return BTRC_SHM_PEER_ALIVE; }
	switch ((uint32_t)(atomic_load(&slot->state) >> 32)) {
	case BTRC_RECORD_SLOT_FREE: return BTRC_SHM_PEER_NEVER_ATTACHED;
	case BTRC_RECORD_SLOT_CLOSED: return BTRC_SHM_PEER_CLOSED;
	case BTRC_RECORD_SLOT_ATTACHED:
	case BTRC_RECORD_SLOT_ATTACHING: return BTRC_SHM_PEER_ALIVE;
	default: return BTRC_SHM_PEER_GONE;
	}
}

int btrcShmRecordRingEpoch(BtrcShmRecordRingRef ring) { return (int)btrcRecordRingEpoch(&ring->view); }

int btrcShmRecordRingPeerState(BtrcShmRecordRingRef ring) {
	BtrcRecordRingHeader *header = ring->view.header;
	if (!ring->view.consumer) { return slotPeerState(&header->consumer); }
	int closed = 0;
	int gone = 0;
	for (uint32_t i = 0; i < BTRC_RECORD_RING_PRODUCER_SLOTS; i++) {
		int state = slotPeerState(&header->producers[i]);
		if (state == BTRC_SHM_PEER_ALIVE) { return BTRC_SHM_PEER_ALIVE; }
		closed |= state == BTRC_SHM_PEER_CLOSED;
		gone |= state == BTRC_SHM_PEER_GONE;
	}
	if (gone) { return BTRC_SHM_PEER_GONE; }
	return closed ? BTRC_SHM_PEER_CLOSED : BTRC_SHM_PEER_NEVER_ATTACHED;
}

int btrcShmRecordRingTryWrite(BtrcShmRecordRingRef ring, const char *record, int length) {
	if (ring->view.consumer) { return BTRC_SHM_RING_FAULT_ROLE; }
	if (length < 0 || (uint32_t)length > ring->view.recordBytes) { return BTRC_SHM_RING_FAULT_TOO_LARGE; }
	const void *whole = record;
	if ((uint32_t)length != ring->view.recordBytes) {
		if (length != 0) { memcpy(ring->scratch, record, (size_t)length); }
		memset(ring->scratch + length, 0, ring->view.recordBytes - (uint32_t)length);
		whole = ring->scratch;
	}
	int written = btrcRecordRingTryWrite(&ring->view, whole);
	if (written == BTRC_RECORD_RING_WRITTEN_WAKE) { btrcRecordRingRingDoorbell(ring->view.doorbell); }
	return written > 0 ? 1 : written;
}

int btrcShmRecordRingTryRead(BtrcShmRecordRingRef ring, char *record) {
	if (!ring->view.consumer) { return BTRC_SHM_RING_FAULT_ROLE; }
	return btrcRecordRingTryRead(&ring->view, record, processToken);
}

int btrcShmRecordRingPrepareWait(BtrcShmRecordRingRef ring) { return ring->view.consumer && ring->consumerBell != -1 ? btrcRecordRingPark(&ring->view) : 0; }

void btrcShmRecordRingAcknowledgeWake(BtrcShmRecordRingRef ring) {
	if (!ring->view.consumer || ring->consumerBell == -1) { return; }
	btrcShmPlatformDoorbellDrain(ring->consumerBell);
	btrcRecordRingUnpark(&ring->view);
}

int btrcShmRecordRingRead(BtrcShmRecordRingRef ring, char *record, int timeoutMilliseconds) {
	if (!ring->view.consumer) { return BTRC_SHM_RING_FAULT_ROLE; }
	uint64_t deadline = btrcShmPlatformNowMilliseconds() + (timeoutMilliseconds > 0 ? (uint64_t)timeoutMilliseconds : 0u);
	for (;;) {
		if (btrcRecordRingTryRead(&ring->view, record, processToken) == 1) { return BTRC_SHM_RING_OK; }
		int peer = btrcShmRecordRingPeerState(ring);
		if (peer == BTRC_SHM_PEER_CLOSED || peer == BTRC_SHM_PEER_GONE) {
			/* What the producers wrote before they left is still delivered. */
			if (btrcRecordRingTryRead(&ring->view, record, processToken) == 1) { return BTRC_SHM_RING_OK; }
			return peer == BTRC_SHM_PEER_CLOSED ? BTRC_SHM_RING_PEER_CLOSED : BTRC_SHM_RING_PEER_GONE;
		}
		if (timeoutMilliseconds == 0) { return BTRC_SHM_RING_TIMEOUT; }
		if (ring->consumerBell == -1) { return BTRC_SHM_RING_FAULT_CANNOT_BLOCK; }
		int slice = RECORD_RING_SLICE_MILLISECONDS;
		if (timeoutMilliseconds > 0) {
			uint64_t now = btrcShmPlatformNowMilliseconds();
			if (now >= deadline) { return BTRC_SHM_RING_TIMEOUT; }
			if (deadline - now < (uint64_t)slice) { slice = (int)(deadline - now); }
		}
		if (btrcRecordRingPark(&ring->view) && btrcShmPlatformDoorbellWait(ring->consumerBell, slice)) { btrcShmPlatformDoorbellDrain(ring->consumerBell); }
		btrcRecordRingUnpark(&ring->view);
	}
}
