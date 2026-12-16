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

static _Atomic uint64_t *shmRecordMagic(void *base, size_t bytes) {
	return bytes >= BTRC_RECORD_RING_HEADER_BYTES ? &((BtrcRecordRingHeader *)base)->magic : NULL;
}

static uint32_t shmRecordBytes(BtrcRecordRingView *view) { return view->recordBytes; }

static int shmReadRecord(BtrcRecordRingView *view, char *record) {
	return btrcRecordRingTryRead(view, record, btrcShmPlatformProcessToken);
}

static _Atomic uint64_t *shmInactiveSlotState(BtrcRecordRingView *view, int index) {
	BtrcRecordRingSlot *slot = index < 0 ? &view->header->consumer : &view->header->producers[index];
	return btrcRecordRingSlotLive(slot, btrcShmPlatformProcessToken) ? NULL : &slot->state;
}

static _Atomic uint32_t *shmParked(BtrcRecordRingView *view) { return &view->header->parked; }

struct ShmRecordEndpoint;
static void *shmAllocate(void **mapping);
static void *shmFinish(BtrcShmRecordRingRef ring, int error, int systemError);
static void recordRelease(BtrcShmRecordRingRef ring);
static struct ShmRecordEndpoint *shmEndpoint(BtrcShmRecordRingRef ring);
static void *shmRecordBase(BtrcShmRecordRingRef ring, size_t *bytes);
static atomic_int *shmReferences(BtrcShmRecordRingRef ring);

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

static ShmRecordEndpoint *shmEndpoint(BtrcShmRecordRingRef ring) { return &ring->endpoint; }

static void *shmRecordBase(BtrcShmRecordRingRef ring, size_t *bytes) {
	*bytes = ring->mapping.bytes;
	return ring->mapping.base;
}

static atomic_int *shmReferences(BtrcShmRecordRingRef ring) { return &ring->references; }

int btrcShmRecordRingRegion(BtrcShmRecordRingRef ring) { return ring->mapping.descriptor; }
int btrcShmRecordRingRecordBytes(BtrcShmRecordRingRef ring) { return (int)ring->view.recordBytes; }
int btrcShmRecordRingCapacity(BtrcShmRecordRingRef ring) { return (int)(ring->view.mask + 1u); }
int btrcShmRecordRingIsConsumer(BtrcShmRecordRingRef ring) { return ring->view.consumer; }
int btrcShmRecordRingIsMultiProducer(BtrcShmRecordRingRef ring) { return ring->view.mode == BTRC_RECORD_RING_MULTI; }
int btrcShmRecordRingPending(BtrcShmRecordRingRef ring) { return recordPending(&ring->view, ring->view.mask + 1u); }
int btrcShmRecordRingEpoch(BtrcShmRecordRingRef ring) { return (int)btrcRecordRingEpoch(&ring->view); }
