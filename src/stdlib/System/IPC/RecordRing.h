#ifndef BTRC_SYSTEM_IPC_RECORD_RING_H
#define BTRC_SYSTEM_IPC_RECORD_RING_H

/* RecordRingPolicy.btrc generates the standalone C11 operations. Keep
 * RecordRingPolicy.generated.h beside this header when copying it. Both
 * Library.System.IPC and external callers map the same layout. A caller
 * can attach without the btrc runtime or any allocation.
 *
 * A ring holds `capacity` records of `recordBytes` each, a power of two of
 * them, in cells that carry a 64-bit sequence word before the record (the
 * scheme of Dmitry Vyukov's bounded queue). One consumer reads. Producers are
 * one (SINGLE) or up to 64 (MULTI); with several, each announces the index it
 * is claiming, so that the consumer can step over a claim whose producer died
 * before committing it.
 *
 * Costs: a write is one copy of the record and, with one producer, three
 * atomic stores and two loads; with several, one compare-and-swap more per
 * contending producer. A read of an empty ring is one atomic load. A read is
 * one copy and two atomic stores. Nothing allocates, locks or calls the
 * system, except that a write which finds the consumer parked on its doorbell
 * returns BTRC_RECORD_RING_WRITTEN_WAKE, and the caller rings the doorbell
 * once (btrcRecordRingRingDoorbell): one system call per batch, never one
 * per record.
 *
 * Layout, in the machine's byte order (both ends run on one machine):
 *
 *   0     magic "BTRECRG1" (stored last by the creator), then version,
 *         header bytes, record bytes, cell bytes, capacity, mode, producer
 *         slots and the epoch as 32-bit words
 *   64    tail: the next index a producer claims (64 bits)
 *   128   head: the next index the consumer reads (64 bits)
 *   192   parked: nonzero while the consumer waits on its doorbell
 *   256   the consumer's slot
 *   320   64 producer slots
 *   4096  the cells, `cellBytes` each: sequence word, then the record
 *
 * A slot is 32 bytes: state (kind << 32 | process id), the process's start
 * token, the index it is claiming, and a spare word. It has the same meaning
 * as a ShmRingBuffer slot. */

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define BTRC_RECORD_RING_MAGIC UINT64_C(0x3147524345525442) /* "BTRECRG1" */
#define BTRC_RECORD_RING_VERSION 1u
#define BTRC_RECORD_RING_HEADER_BYTES 4096u
#define BTRC_RECORD_RING_PRODUCER_SLOTS 64u
#define BTRC_RECORD_RING_MAXIMUM_RECORD 65536u
#define BTRC_RECORD_RING_MAXIMUM_CAPACITY (UINT32_C(1) << 24)
#define BTRC_RECORD_RING_NO_CLAIM UINT64_MAX
#define BTRC_RECORD_RING_NO_DOORBELL (-1LL)

typedef struct BtrcRecordRingSlot {
	_Atomic uint64_t state;
	_Atomic uint64_t token;
	_Atomic uint64_t claim;
	uint64_t spare;
} BtrcRecordRingSlot;

typedef struct BtrcRecordRingHeader {
	_Atomic uint64_t magic;
	uint32_t version;
	uint32_t headerBytes;
	uint32_t recordBytes;
	uint32_t cellBytes;
	uint32_t capacity;
	uint32_t mode;
	uint32_t producerSlots;
	_Atomic uint32_t epoch; /* 36: producer attaches so far */
	uint8_t pad0[24];
	_Atomic uint64_t tail; /* 64 */
	uint8_t pad1[56];
	_Atomic uint64_t head; /* 128 */
	uint8_t pad2[56];
	_Atomic uint32_t parked; /* 192 */
	uint8_t pad3[60];
	BtrcRecordRingSlot consumer; /* 256 */
	uint8_t pad4[32];
	BtrcRecordRingSlot producers[BTRC_RECORD_RING_PRODUCER_SLOTS]; /* 320 */
} BtrcRecordRingHeader;

_Static_assert(sizeof(BtrcRecordRingSlot) == 32, "record ring slot layout");
_Static_assert(offsetof(BtrcRecordRingHeader, epoch) == 36, "record ring header layout");
_Static_assert(offsetof(BtrcRecordRingHeader, tail) == 64, "record ring header layout");
_Static_assert(offsetof(BtrcRecordRingHeader, head) == 128, "record ring header layout");
_Static_assert(offsetof(BtrcRecordRingHeader, parked) == 192, "record ring header layout");
_Static_assert(offsetof(BtrcRecordRingHeader, consumer) == 256, "record ring header layout");
_Static_assert(offsetof(BtrcRecordRingHeader, producers) == 320, "record ring header layout");
_Static_assert(sizeof(BtrcRecordRingHeader) <= BTRC_RECORD_RING_HEADER_BYTES, "record ring header layout");

/* Returns 0 when no such process runs, 1 when it runs and its start is
 * unknown, otherwise a token for its start that tells it from a later
 * process given the same id. NULL stands for "every recorded process runs". */
typedef uint64_t (*BtrcRecordRingProcessToken)(uint32_t processId);

/* The policy borrows atomic fields by address and copies only the seven
 * immutable layout words. */
static inline uint64_t rrSignature(void) { return BTRC_RECORD_RING_MAGIC; }
static inline uint32_t rrVersion(void) { return BTRC_RECORD_RING_VERSION; }
static inline uint32_t rrHeaderBytes(void) { return BTRC_RECORD_RING_HEADER_BYTES; }
static inline uint32_t rrProducerSlots(void) { return BTRC_RECORD_RING_PRODUCER_SLOTS; }
static inline uint32_t rrMaxRecord(void) { return BTRC_RECORD_RING_MAXIMUM_RECORD; }
static inline uint32_t rrMaxCapacity(void) { return BTRC_RECORD_RING_MAXIMUM_CAPACITY; }

static inline BtrcRecordRingSlot *rrConsumer(BtrcRecordRingHeader *header) { return &header->consumer; }
static inline BtrcRecordRingSlot *rrProducer(BtrcRecordRingHeader *header, uint32_t index) { return &header->producers[index]; }
static inline _Atomic uint64_t *rrMagic(BtrcRecordRingHeader *header) { return &header->magic; }
static inline _Atomic uint64_t *rrHead(BtrcRecordRingHeader *header) { return &header->head; }
static inline _Atomic uint64_t *rrTail(BtrcRecordRingHeader *header) { return &header->tail; }
static inline _Atomic uint32_t *rrParked(BtrcRecordRingHeader *header) { return &header->parked; }
static inline _Atomic uint32_t *rrEpoch(BtrcRecordRingHeader *header) { return &header->epoch; }
static inline _Atomic uint64_t *rrState(BtrcRecordRingSlot *slot) { return &slot->state; }
static inline _Atomic uint64_t *rrToken(BtrcRecordRingSlot *slot) { return &slot->token; }
static inline _Atomic uint64_t *rrClaim(BtrcRecordRingSlot *slot) { return &slot->claim; }

struct RecordRingLayout;
static inline void rrWriteLayout(BtrcRecordRingHeader *header, struct RecordRingLayout layout);
static inline struct RecordRingLayout rrReadLayout(BtrcRecordRingHeader *header);

#include "RecordRingPolicy.generated.h"

/* The seven contiguous layout words exclude the magic and epoch atomics. */
_Static_assert(offsetof(BtrcRecordRingHeader, version) == sizeof(uint64_t), "record ring layout offset");
_Static_assert(sizeof(RecordRingLayout) == offsetof(BtrcRecordRingHeader, epoch) - offsetof(BtrcRecordRingHeader, version),
               "record ring layout size");

static inline void rrWriteLayout(BtrcRecordRingHeader *header, RecordRingLayout layout) {
	memcpy((unsigned char *)header + offsetof(BtrcRecordRingHeader, version), &layout, sizeof layout);
}

static inline RecordRingLayout rrReadLayout(BtrcRecordRingHeader *header) {
	RecordRingLayout layout;
	memcpy(&layout, (unsigned char *)header + offsetof(BtrcRecordRingHeader, version), sizeof layout);
	return layout;
}

#if !defined(BTRC_RECORD_RING_NO_DOORBELL_SYSCALL)
#if defined(_WIN32)
__declspec(dllimport) int __stdcall SetEvent(void *event);
/* Rings a doorbell: a Windows event handle. */
static inline void btrcRecordRingRingDoorbell(long long doorbell) {
	if (doorbell != BTRC_RECORD_RING_NO_DOORBELL) { SetEvent((void *)(intptr_t)doorbell); }
}
#elif defined(__unix__) || defined(__APPLE__)
#include <unistd.h>
/* Rings a doorbell: an eventfd on Linux and Android, a pipe's write end
 * elsewhere. Eight bytes suit both; a full pipe already rings. */
static inline void btrcRecordRingRingDoorbell(long long doorbell) {
	if (doorbell == BTRC_RECORD_RING_NO_DOORBELL) { return; }
	uint64_t one = 1;
	ssize_t written = write((int)doorbell, &one, sizeof one);
	(void)written;
}
#endif
#endif

#endif
