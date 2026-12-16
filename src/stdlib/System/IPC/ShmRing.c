/* The mapped C11 layout, atomic operations and public ABI for ShmRingPolicy. */

#include "ShmRing.h"
#include "ShmRingPlatform.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define RING_MAGIC UINT64_C(0x3147524D48535442) /* "BTSHMRG1" */

static inline uint64_t shmLoad(void *address) { return atomic_load((_Atomic uint64_t *)address); }
static inline void shmStore(void *address, uint64_t value) { atomic_store((_Atomic uint64_t *)address, value); }
static inline void shmClear(void *address) { atomic_store_explicit((_Atomic uint64_t *)address, 0, memory_order_relaxed); }
static inline int shmReplace(void *address, uint64_t *expected, uint64_t value) {
	return atomic_compare_exchange_strong((_Atomic uint64_t *)address, expected, value);
}
static inline uint32_t shmSequence(void *address) { return atomic_load((_Atomic uint32_t *)address); }
static inline uint32_t shmAdd(void *address, uint32_t delta) { return atomic_fetch_add((_Atomic uint32_t *)address, delta); }
static inline void *shmSlot(void *header, int index);
static inline void *shmState(void *slot);
static inline void *shmToken(void *slot);
static inline void *shmClaim(void *slot);

#include "ShmRingPolicy.generated.h"

/* The protocol is compiled without the platform's public header. */
#define SHM_CHECK(name) _Static_assert((int)SHM_##name == (int)BTRC_SHM_RING_##name, "ring ABI: " #name)
SHM_CHECK(OK);
SHM_CHECK(TIMEOUT);
SHM_CHECK(PEER_CLOSED);
SHM_CHECK(PEER_GONE);
SHM_CHECK(NEEDS_ROOM);
SHM_CHECK(FAULT_CORRUPT);
SHM_CHECK(FAULT_CANNOT_BLOCK);
SHM_CHECK(FAULT_MEMORY);
SHM_CHECK(FAULT_ABANDONED);
SHM_CHECK(FAULT_TOO_LARGE);
SHM_CHECK(FAULT_ROLE);
SHM_CHECK(CAN_BLOCK);
#undef SHM_CHECK
_Static_assert((int)SHM_PEER_NEVER_ATTACHED == (int)BTRC_SHM_PEER_NEVER_ATTACHED &&
               (int)SHM_PEER_ALIVE == (int)BTRC_SHM_PEER_ALIVE &&
               (int)SHM_PEER_CLOSED == (int)BTRC_SHM_PEER_CLOSED &&
               (int)SHM_PEER_GONE == (int)BTRC_SHM_PEER_GONE, "peer ABI");
_Static_assert((int)SHM_WAIT_DATA == (int)BTRC_SHM_WAIT_DATA &&
               (int)SHM_WAIT_SPACE == (int)BTRC_SHM_WAIT_SPACE, "wait ABI");

/* One endpoint's place in the header. `state` is a SLOT_* value in the high
 * half and the process id in the low half. `token` tells that process from a
 * later one with the same id. `claim` is the position a producer is claiming,
 * or UINT64_MAX. */
typedef struct ShmRingSlot {
	_Atomic uint64_t state;
	_Atomic uint64_t token;
	_Atomic uint64_t claim;
	uint64_t reserved;
} ShmRingSlot;

typedef struct ShmRingHeader {
	_Atomic uint64_t magic; /* stored last by the creator: the region is ready */
	ShmRingFormat format;
	uint8_t pad0[32];
	_Atomic uint64_t writePosition; /* 64: where the next claim starts */
	uint8_t pad1[56];
	_Atomic uint64_t readPosition; /* 128: where the consumer reads next */
	uint8_t pad2[56];
	_Atomic uint32_t dataSequence; /* 192: bumped on every commit; consumers wait on it */
	_Atomic uint32_t dataWaiters;
	_Atomic uint32_t spaceSequence; /* 200: bumped when space is freed; producers wait on it */
	_Atomic uint32_t spaceWaiters;
	uint8_t pad3[48];
	ShmRingSlot consumer; /* 256 */
	uint8_t pad4[32];
	ShmRingSlot producers[RING_PRODUCER_SLOTS]; /* 320 */
} ShmRingHeader;

_Static_assert(sizeof(_Atomic uint64_t) == 8 && _Alignof(_Atomic uint64_t) == 8, "64-bit atomics must be plain words");
_Static_assert(sizeof(_Atomic uint32_t) == 4, "32-bit atomics must be plain words");
_Static_assert(ATOMIC_LLONG_LOCK_FREE == 2 && ATOMIC_INT_LOCK_FREE == 2, "the ring needs lock-free atomics");
_Static_assert(sizeof(ShmRingSlot) == 32, "slot layout");
_Static_assert(offsetof(ShmRingHeader, writePosition) == 64, "header layout");
_Static_assert(offsetof(ShmRingHeader, readPosition) == 128, "header layout");
_Static_assert(offsetof(ShmRingHeader, dataSequence) == 192, "header layout");
_Static_assert(offsetof(ShmRingHeader, consumer) == 256, "header layout");
_Static_assert(offsetof(ShmRingHeader, producers) == 320, "header layout");
_Static_assert(sizeof(ShmRingHeader) <= RING_HEADER_BYTES, "header layout");

static inline void *shmSlot(void *header, int index) {
	ShmRingHeader *layout = header;
	return index < 0 ? &layout->consumer : &layout->producers[index];
}
static inline void *shmState(void *slot) { return &((ShmRingSlot *)slot)->state; }
static inline void *shmToken(void *slot) { return &((ShmRingSlot *)slot)->token; }
static inline void *shmClaim(void *slot) { return &((ShmRingSlot *)slot)->claim; }

struct BtrcShmRing {
	BtrcShmMapping mapping;
	ShmRingEndpoint endpoint;
};

static _Thread_local int ringLastError;
static _Thread_local int ringLastSystemError;

static BtrcShmRing *ringFail(int error, int systemError) {
	ringLastError = error;
	ringLastSystemError = systemError;
	return NULL;
}

int btrcShmRingLastError(void) { return ringLastError; }
int btrcShmRingSystemError(void) { return ringLastSystemError; }
int btrcShmRingCapabilities(void) { return btrcShmPlatformCapabilities(); }

static int headerValid(const BtrcShmMapping *mapping) {
	if (mapping->bytes < RING_HEADER_BYTES) { return BTRC_SHM_RING_ERROR_ABSENT; }
	ShmRingHeader *header = (ShmRingHeader *)mapping->base;
	uint64_t magic = atomic_load(&header->magic);
	if (magic == 0) { return BTRC_SHM_RING_ERROR_ABSENT; } /* created, not yet initialised */
	if (magic != RING_MAGIC || !ringFormatValid(&header->format, mapping->bytes)) { return BTRC_SHM_RING_ERROR_FORMAT; }
	return BTRC_SHM_RING_ERROR_NONE;
}

/* Wraps a mapped, initialised region in an endpoint and takes its role. */
static BtrcShmRing *ringAttach(BtrcShmMapping *mapping, int consumer) {
	BtrcShmRing *ring = (BtrcShmRing *)calloc(1, sizeof *ring);
	if (ring == NULL) {
		btrcShmPlatformUnmap(mapping);
		return ringFail(BTRC_SHM_RING_ERROR_MEMORY, 0);
	}
	ShmRingHeader *header = (ShmRingHeader *)mapping->base;
	ring->mapping = *mapping;
	ShmRingEndpoint *endpoint = &ring->endpoint;
	endpoint->mapping = &ring->mapping;
	endpoint->header = header;
	endpoint->words = (char *)mapping->base + RING_HEADER_BYTES;
	endpoint->writePosition = &header->writePosition;
	endpoint->readPosition = &header->readPosition;
	endpoint->dataSequence = &header->dataSequence;
	endpoint->dataWaiters = &header->dataWaiters;
	endpoint->spaceSequence = &header->spaceSequence;
	endpoint->spaceWaiters = &header->spaceWaiters;
	if (!ringBind(endpoint, &header->format, consumer, btrcShmPlatformProcessId())) {
		btrcShmPlatformUnmap(&ring->mapping);
		free(ring);
		return ringFail(BTRC_SHM_RING_ERROR_ROLE_TAKEN, 0);
	}
	ringLastError = BTRC_SHM_RING_ERROR_NONE;
	ringLastSystemError = 0;
	return ring;
}

static void headerInitialise(BtrcShmMapping *mapping, uint32_t capacity, int multiProducer) {
	ShmRingHeader *header = (ShmRingHeader *)mapping->base;
	ringFormat(&header->format, capacity, multiProducer);
	atomic_store(&header->magic, RING_MAGIC);
}

static BtrcShmRing *ringCreate(const char *name, int capacityBytes, int multiProducer, int consumer) {
	uint32_t capacity = roundCapacity(capacityBytes);
	if (capacity == 0u) { return ringFail(BTRC_SHM_RING_ERROR_CAPACITY, 0); }
	BtrcShmMapping mapping = {NULL, 0, -1, NULL};
	int systemError = 0;
	size_t bytes = (size_t)RING_HEADER_BYTES + capacity;
	int error = name ? btrcShmPlatformCreate(name, bytes, &mapping, &systemError)
	                 : btrcShmPlatformCreateAnonymous(bytes, &mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return ringFail(error, systemError); }
	headerInitialise(&mapping, capacity, multiProducer);
	return ringAttach(&mapping, consumer);
}

BtrcShmRing *btrcShmRingCreate(const char *name, int capacityBytes, int multiProducer, int consumer) {
	if (!btrcShmPlatformNameValid(name)) { return ringFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	return ringCreate(name, capacityBytes, multiProducer, consumer);
}

BtrcShmRing *btrcShmRingCreateAnonymous(int capacityBytes, int multiProducer, int consumer) {
	return ringCreate(NULL, capacityBytes, multiProducer, consumer);
}

static BtrcShmRing *ringOpenMapped(BtrcShmMapping *mapping, int consumer) {
	int error = headerValid(mapping);
	if (error != BTRC_SHM_RING_ERROR_NONE) {
		btrcShmPlatformUnmap(mapping);
		return ringFail(error, 0);
	}
	return ringAttach(mapping, consumer);
}

BtrcShmRing *btrcShmRingOpen(const char *name, int consumer) {
	if (!btrcShmPlatformNameValid(name)) { return ringFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	BtrcShmMapping mapping = {NULL, 0, -1, NULL};
	int systemError = 0;
	int error = btrcShmPlatformOpen(name, &mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return ringFail(error, systemError); }
	return ringOpenMapped(&mapping, consumer);
}

BtrcShmRing *btrcShmRingOpenDescriptor(int descriptor, int consumer) {
	BtrcShmMapping mapping = {NULL, 0, -1, NULL};
	int systemError = 0;
	int error = btrcShmPlatformOpenDescriptor(descriptor, &mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return ringFail(error, systemError); }
	return ringOpenMapped(&mapping, consumer);
}

int btrcShmRingRemove(const char *name) {
	if (!btrcShmPlatformNameValid(name)) {
		ringFail(BTRC_SHM_RING_ERROR_NAME, 0);
		return 0;
	}
	int systemError = 0;
	int error = btrcShmPlatformRemove(name, &systemError);
	ringFail(error, systemError);
	return error == BTRC_SHM_RING_ERROR_NONE;
}

void btrcShmRingClose(BtrcShmRing *ring) {
	if (ring == NULL) { return; }
	ringDetach(&ring->endpoint);
	btrcShmPlatformUnmap(&ring->mapping);
	free(ring->endpoint.message);
	free(ring);
}

int btrcShmRingDescriptor(const BtrcShmRing *ring) { return ring->mapping.descriptor; }
int btrcShmRingCapacity(const BtrcShmRing *ring) { return (int)ring->endpoint.capacity; }
int btrcShmRingMaxMessage(const BtrcShmRing *ring) { return (int)ring->endpoint.maxMessage; }
int btrcShmRingIsMultiProducer(const BtrcShmRing *ring) { return ring->endpoint.multiProducer; }
int btrcShmRingIsConsumer(const BtrcShmRing *ring) { return ring->endpoint.consumer; }

int btrcShmRingPendingBytes(const BtrcShmRing *ring) { return ringPendingBytes(&ring->endpoint); }
int btrcShmRingPeerState(BtrcShmRing *ring) { return ringPeerState(&ring->endpoint); }
int btrcShmRingTryWrite(BtrcShmRing *ring, const char *data, int length) {
	return ringTryWrite(&ring->endpoint, data, length);
}
int btrcShmRingWrite(BtrcShmRing *ring, const char *data, int length, int timeoutMilliseconds) {
	return ringWrite(&ring->endpoint, data, length, timeoutMilliseconds);
}
int btrcShmRingAbandonClaim(BtrcShmRing *ring, int payloadBytes, int headerWritten) {
	return ringAbandonClaim(&ring->endpoint, payloadBytes, headerWritten);
}
int btrcShmRingTryRead(BtrcShmRing *ring) { return ringTryRead(&ring->endpoint); }
int btrcShmRingTryReadTo(BtrcShmRing *ring, char *destination, int room) {
	return ringTryReadTo(&ring->endpoint, destination, room);
}
int btrcShmRingRead(BtrcShmRing *ring, int timeoutMilliseconds) {
	return ringRead(&ring->endpoint, NULL, 0, 1, timeoutMilliseconds);
}
int btrcShmRingReadTo(BtrcShmRing *ring, char *destination, int room, int timeoutMilliseconds) {
	return ringRead(&ring->endpoint, destination, room > 0 ? (size_t)room : 0u, 0, timeoutMilliseconds);
}
const void *btrcShmRingMessage(BtrcShmRing *ring) { return ring->endpoint.message; }
int btrcShmRingMessageLength(BtrcShmRing *ring) { return ring->endpoint.messageLength; }
