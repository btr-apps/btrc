/* Host layout, reference count and callback adapters for the raw record ring. */
#include "ShmRecordRing.h"
#include "RecordRing.h"
#include "ShmRing.h"
#include "ShmRingPlatform.h"

#include <stdlib.h>

static int shmAttachRole(BtrcRecordRingView *view, int consumer, int doorbell) {
	uint32_t pid = btrcShmPlatformProcessId();
	uint64_t token = btrcShmPlatformProcessToken(pid);
	return consumer ? btrcRecordRingAttachConsumer(view, pid, token, btrcShmPlatformProcessToken)
	                : btrcRecordRingAttachProducer(view, pid, token, doorbell, btrcShmPlatformProcessToken);
}

static int shmRecordAbsent(void *base, size_t bytes) {
	return bytes >= BTRC_RECORD_RING_HEADER_BYTES && atomic_load(&((BtrcRecordRingHeader *)base)->magic) == 0;
}

static uint32_t shmRecordBytes(BtrcRecordRingView *view) { return view->recordBytes; }

static int shmReadRecord(BtrcRecordRingView *view, char *record) {
	return btrcRecordRingTryRead(view, record, btrcShmPlatformProcessToken);
}

static int shmSlotKind(BtrcRecordRingView *view, int index) {
	BtrcRecordRingSlot *slot = index < 0 ? &view->header->consumer : &view->header->producers[index];
	if (btrcRecordRingSlotLive(slot, btrcShmPlatformProcessToken)) { return BTRC_RECORD_SLOT_ATTACHED; }
	return (int)(atomic_load(&slot->state) >> 32);
}

static int shmClaimWake(BtrcRecordRingView *view) {
	return atomic_exchange(&view->header->parked, 0u) != 0u;
}

#include "ShmRecordRingPolicy.generated.h"

_Static_assert(RECORD_SLOT_COUNT == BTRC_RECORD_RING_PRODUCER_SLOTS, "producer slot count");
_Static_assert((int)RECORD_WAKE == (int)BTRC_RECORD_RING_WRITTEN_WAKE, "doorbell result");
_Static_assert((int)RECORD_ALIVE == (int)BTRC_RECORD_SLOT_ATTACHED &&
               (int)RECORD_ATTACHING == (int)BTRC_RECORD_SLOT_ATTACHING &&
               (int)RECORD_CLOSED == (int)BTRC_RECORD_SLOT_CLOSED &&
               (int)RECORD_FREE == (int)BTRC_RECORD_SLOT_FREE, "slot ABI");

struct BtrcShmRecordRing {
	atomic_int references;
	BtrcShmMapping mapping;
	BtrcRecordRingView view;
	ShmRecordEndpoint endpoint;
};

static _Thread_local int recordLastError;
static _Thread_local int recordSystemError;

int btrcShmRecordRingLastError(void) { return recordLastError; }
int btrcShmRecordRingSystemError(void) { return recordSystemError; }

static void *shmAllocate(void **mapping) {
	BtrcShmRecordRingRef ring = calloc(1, sizeof *ring);
	if (ring == NULL) { return NULL; }
	atomic_init(&ring->references, 1);
	ring->mapping.descriptor = -1;
	ring->endpoint.view = &ring->view;
	ring->endpoint.consumerBell = -1;
	ring->endpoint.producerBell = -1;
	*mapping = &ring->mapping;
	return ring;
}

static void recordRelease(BtrcShmRecordRingRef ring) {
	btrcShmPlatformUnmap(&ring->mapping);
	recordDispose(&ring->endpoint);
	free(ring);
}

static void *shmFinish(BtrcShmRecordRingRef ring, int error, int systemError) {
	recordLastError = error;
	recordSystemError = systemError;
	if (error == BTRC_SHM_RING_ERROR_NONE) { return ring; }
	if (ring != NULL) { recordRelease(ring); }
	return NULL;
}

#include "ShmRecordPolicy.generated.h"

static BtrcShmRecordRingRef recordAttach(BtrcShmRecordRingRef ring, int recordBytes, int capacity, int multiProducer, int doorbell) {
	if (ring == NULL) { return NULL; }
	int systemError = 0;
	int error = recordBind(&ring->endpoint, ring->mapping.base, ring->mapping.bytes, (uint32_t)recordBytes,
	                       (uint32_t)capacity, multiProducer, doorbell, &systemError);
	return shmFinish(ring, error, systemError);
}

static BtrcShmRecordRingRef recordCreate(int operation, const char *name, int recordBytes, int capacity, int multiProducer, int doorbell) {
	size_t bytes = btrcRecordRingRegionBytes((uint32_t)recordBytes, (uint32_t)capacity);
	return recordAttach(recordMap(operation, name, -1, bytes), recordBytes, capacity, multiProducer, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingCreate(int recordBytes, int capacity, int multiProducer, int doorbell) {
	return recordCreate(RECORD_CREATE_SHARED, NULL, recordBytes, capacity, multiProducer, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingCreateNamed(const char *name, int recordBytes, int capacity, int multiProducer, int doorbell) {
	return recordCreate(RECORD_CREATE_NAMED, name, recordBytes, capacity, multiProducer, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingOpenNamed(const char *name, int doorbell) {
	return recordAttach(recordMap(RECORD_OPEN_NAMED, name, -1, 0), 0, 0, 0, doorbell);
}

BtrcShmRecordRingRef btrcShmRecordRingOpenProducer(int region, int doorbell) {
	return recordAttach(recordMap(RECORD_OPEN_SHARED, NULL, region, 0), 0, 0, 0, doorbell);
}

void btrcShmRecordRingRetain(BtrcShmRecordRingRef ring) {
	if (ring != NULL) { atomic_fetch_add_explicit(&ring->references, 1, memory_order_relaxed); }
}

void btrcShmRecordRingClose(BtrcShmRecordRingRef ring) {
	if (ring == NULL || atomic_fetch_sub_explicit(&ring->references, 1, memory_order_acq_rel) != 1) { return; }
	recordDetach(&ring->endpoint);
	recordRelease(ring);
}

int btrcShmRecordRingRegion(BtrcShmRecordRingRef ring) { return ring->mapping.descriptor; }
int btrcShmRecordRingProducerDoorbell(BtrcShmRecordRingRef ring) { return ring->endpoint.producerBell; }
int btrcShmRecordRingConsumerDoorbell(BtrcShmRecordRingRef ring) { return ring->endpoint.consumerBell; }
int btrcShmRecordRingRecordBytes(BtrcShmRecordRingRef ring) { return (int)ring->view.recordBytes; }
int btrcShmRecordRingCapacity(BtrcShmRecordRingRef ring) { return (int)(ring->view.mask + 1u); }
int btrcShmRecordRingIsConsumer(BtrcShmRecordRingRef ring) { return ring->view.consumer; }
int btrcShmRecordRingIsMultiProducer(BtrcShmRecordRingRef ring) { return ring->view.mode == BTRC_RECORD_RING_MULTI; }
int btrcShmRecordRingPending(BtrcShmRecordRingRef ring) { return recordPending(&ring->view, ring->view.mask + 1u); }
int btrcShmRecordRingEpoch(BtrcShmRecordRingRef ring) { return (int)btrcRecordRingEpoch(&ring->view); }
int btrcShmRecordRingPeerState(BtrcShmRecordRingRef ring) { return recordPeer(&ring->endpoint); }

int btrcShmRecordRingTryWrite(BtrcShmRecordRingRef ring, const char *record, int length) {
	return recordWrite(&ring->endpoint, record, length);
}
int btrcShmRecordRingTryRead(BtrcShmRecordRingRef ring, char *record) {
	return recordTryRead(&ring->endpoint, record);
}
int btrcShmRecordRingPrepareWait(BtrcShmRecordRingRef ring) { return recordPrepareWait(&ring->endpoint); }
void btrcShmRecordRingAcknowledgeWake(BtrcShmRecordRingRef ring) { recordAcknowledge(&ring->endpoint); }
int btrcShmRecordRingRead(BtrcShmRecordRingRef ring, char *record, int timeoutMilliseconds) {
	return recordRead(&ring->endpoint, record, timeoutMilliseconds);
}
