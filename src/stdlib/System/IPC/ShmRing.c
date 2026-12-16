/* The mapped C11 layout and thread-local errors for ShmRingPolicy. */

#include "ShmRing.h"
#include "ShmRingPlatform.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static inline void *shmSlot(void *header, int index);
static inline _Atomic uint64_t *shmState(void *slot);
static inline _Atomic uint64_t *shmToken(void *slot);
static inline _Atomic uint64_t *shmClaim(void *slot);

struct ShmRingFormat;
struct ShmRingEndpoint;
static struct ShmRingFormat *shmFormat(void *header);
static void shmBindWords(struct ShmRingEndpoint *endpoint);
static void shmResult(int error, int systemError);

#include "ShmRingPolicy.generated.h"

/* The protocol is compiled without the platform's public header. */
#define SHM_CHECK(name) _Static_assert((int)SHM_##name == (int)BTRC_SHM_RING_##name, "ring ABI: " #name)
SHM_CHECK(ERROR_NONE);
SHM_CHECK(ERROR_NAME);
SHM_CHECK(ERROR_CAPACITY);
SHM_CHECK(ERROR_ABSENT);
SHM_CHECK(ERROR_FORMAT);
SHM_CHECK(ERROR_ROLE_TAKEN);
SHM_CHECK(ERROR_MEMORY);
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
static inline _Atomic uint64_t *shmState(void *slot) { return &((ShmRingSlot *)slot)->state; }
static inline _Atomic uint64_t *shmToken(void *slot) { return &((ShmRingSlot *)slot)->token; }
static inline _Atomic uint64_t *shmClaim(void *slot) { return &((ShmRingSlot *)slot)->claim; }

static ShmRingFormat *shmFormat(void *header) { return &((ShmRingHeader *)header)->format; }

static void shmBindWords(ShmRingEndpoint *endpoint) {
	ShmRingHeader *header = endpoint->header;
	endpoint->writePosition = &header->writePosition;
	endpoint->readPosition = &header->readPosition;
	endpoint->dataSequence = &header->dataSequence;
	endpoint->dataWaiters = &header->dataWaiters;
	endpoint->spaceSequence = &header->spaceSequence;
	endpoint->spaceWaiters = &header->spaceWaiters;
}

static _Thread_local int ringLastError;
static _Thread_local int ringLastSystemError;

static void shmResult(int error, int systemError) {
	ringLastError = error;
	ringLastSystemError = systemError;
}

int btrcShmRingLastError(void) { return ringLastError; }
int btrcShmRingSystemError(void) { return ringLastSystemError; }
int btrcShmRingCapabilities(void) { return btrcShmPlatformCapabilities(); }
