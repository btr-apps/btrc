#ifndef BTRC_SYSTEM_IPC_RECORD_RING_H
#define BTRC_SYSTEM_IPC_RECORD_RING_H

/* The record ring's raw boundary: its layout in shared memory and every
 * operation on it, as static inline C11 that needs no btrc runtime and no
 * allocation. Library.System.IPC's ShmRecordRing is built on these same
 * functions; C that runs without the runtime (an emulator core, a QEMU
 * display or input backend, code injected into another process) includes
 * this header, maps the region it was given and calls them directly.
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

enum { BTRC_RECORD_RING_SINGLE = 1, BTRC_RECORD_RING_MULTI = 2 };

/* What a write returns. */
enum {
	BTRC_RECORD_RING_FULL = 0,
	BTRC_RECORD_RING_WRITTEN = 1,
	BTRC_RECORD_RING_WRITTEN_WAKE = 2, /* written; the consumer is parked: ring its doorbell */
	BTRC_RECORD_RING_NOT_PRODUCER = -1
};

/* Slot kinds, in the high half of a slot's state. */
enum {
	BTRC_RECORD_SLOT_FREE = 0,
	BTRC_RECORD_SLOT_ATTACHED = 1,
	BTRC_RECORD_SLOT_CLOSED = 2,
	BTRC_RECORD_SLOT_GONE = 3,
	BTRC_RECORD_SLOT_ATTACHING = 4
};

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

/* One process's view of a mapped ring: where it is, the role taken and the
 * index it is at. Fill it with btrcRecordRingView, then attach a role. */
typedef struct BtrcRecordRingView {
	BtrcRecordRingHeader *header;
	unsigned char *cells;
	uint64_t mask;
	uint32_t recordBytes;
	uint32_t cellBytes;
	uint32_t mode;
	uint32_t processId;
	BtrcRecordRingSlot *slot; /* NULL until a role is attached */
	int consumer;
	uint64_t index;           /* single producer: the next index to write; consumer: the next to read */
	long long doorbell;       /* producer: what btrcRecordRingRingDoorbell rings, or BTRC_RECORD_RING_NO_DOORBELL */
} BtrcRecordRingView;

/* Returns 0 when no such process runs, 1 when it runs and its start is
 * unknown, otherwise a token for its start that tells it from a later
 * process given the same id. NULL stands for "every recorded process runs". */
typedef uint64_t (*BtrcRecordRingProcessToken)(uint32_t processId);

static inline uint64_t btrcRecordRingSlotState(uint32_t kind, uint32_t processId) { return ((uint64_t)kind << 32) | processId; }

static inline uint32_t btrcRecordRingCellBytes(uint32_t recordBytes) { return 8u + ((recordBytes + 7u) & ~7u); }

/* The region size a ring of `capacity` records of `recordBytes` needs, or 0
 * when either is out of range (capacity must be a power of two from 2). */
static inline size_t btrcRecordRingRegionBytes(uint32_t recordBytes, uint32_t capacity) {
	if (recordBytes == 0u || recordBytes > BTRC_RECORD_RING_MAXIMUM_RECORD) { return 0; }
	if (capacity < 2u || capacity > BTRC_RECORD_RING_MAXIMUM_CAPACITY || (capacity & (capacity - 1u)) != 0u) { return 0; }
	return (size_t)BTRC_RECORD_RING_HEADER_BYTES + (size_t)btrcRecordRingCellBytes(recordBytes) * capacity;
}

/* Lays a new ring out in a zero-filled region of btrcRecordRingRegionBytes
 * bytes. Returns 1, or 0 for a size out of range. */
static inline int btrcRecordRingFormat(void *region, uint32_t recordBytes, uint32_t capacity, uint32_t mode) {
	if (btrcRecordRingRegionBytes(recordBytes, capacity) == 0 || (mode != BTRC_RECORD_RING_SINGLE && mode != BTRC_RECORD_RING_MULTI)) { return 0; }
	BtrcRecordRingHeader *header = (BtrcRecordRingHeader *)region;
	uint32_t cellBytes = btrcRecordRingCellBytes(recordBytes);
	unsigned char *cells = (unsigned char *)region + BTRC_RECORD_RING_HEADER_BYTES;
	for (uint32_t i = 0; i < capacity; i++) { atomic_init((_Atomic uint64_t *)(void *)(cells + (size_t)i * cellBytes), (uint64_t)i); }
	for (uint32_t i = 0; i < BTRC_RECORD_RING_PRODUCER_SLOTS; i++) { atomic_init(&header->producers[i].claim, BTRC_RECORD_RING_NO_CLAIM); }
	atomic_init(&header->consumer.claim, BTRC_RECORD_RING_NO_CLAIM);
	header->version = BTRC_RECORD_RING_VERSION;
	header->headerBytes = BTRC_RECORD_RING_HEADER_BYTES;
	header->recordBytes = recordBytes;
	header->cellBytes = cellBytes;
	header->capacity = capacity;
	header->mode = mode;
	header->producerSlots = BTRC_RECORD_RING_PRODUCER_SLOTS;
	atomic_store(&header->magic, BTRC_RECORD_RING_MAGIC);
	return 1;
}

/* Fills `view` for a mapped region of `bytes`. Returns 1, or 0 when the
 * region holds no ring of this version or is too small for the one it
 * describes. */
static inline int btrcRecordRingView(void *region, size_t bytes, BtrcRecordRingView *view) {
	if (region == NULL || bytes < BTRC_RECORD_RING_HEADER_BYTES) { return 0; }
	BtrcRecordRingHeader *header = (BtrcRecordRingHeader *)region;
	if (atomic_load(&header->magic) != BTRC_RECORD_RING_MAGIC || header->version != BTRC_RECORD_RING_VERSION || header->headerBytes != BTRC_RECORD_RING_HEADER_BYTES) { return 0; }
	size_t needed = btrcRecordRingRegionBytes(header->recordBytes, header->capacity);
	if (needed == 0 || needed > bytes || header->cellBytes != btrcRecordRingCellBytes(header->recordBytes) || header->producerSlots != BTRC_RECORD_RING_PRODUCER_SLOTS) { return 0; }
	if (header->mode != BTRC_RECORD_RING_SINGLE && header->mode != BTRC_RECORD_RING_MULTI) { return 0; }
	memset(view, 0, sizeof *view);
	view->header = header;
	view->cells = (unsigned char *)region + BTRC_RECORD_RING_HEADER_BYTES;
	view->mask = (uint64_t)header->capacity - 1u;
	view->recordBytes = header->recordBytes;
	view->cellBytes = header->cellBytes;
	view->mode = header->mode;
	view->doorbell = BTRC_RECORD_RING_NO_DOORBELL;
	return 1;
}

static inline _Atomic uint64_t *btrcRecordRingCell(const BtrcRecordRingView *view, uint64_t index) {
	return (_Atomic uint64_t *)(void *)(view->cells + (size_t)(index & view->mask) * view->cellBytes);
}

/* Whether the endpoint in a slot is attached and its process runs; a slot
 * whose process ended is marked gone on the way. */
static inline int btrcRecordRingSlotLive(BtrcRecordRingSlot *slot, BtrcRecordRingProcessToken tokenOf) {
	uint64_t state = atomic_load(&slot->state);
	uint32_t kind = (uint32_t)(state >> 32);
	if (kind != BTRC_RECORD_SLOT_ATTACHED && kind != BTRC_RECORD_SLOT_ATTACHING) { return 0; }
	if (tokenOf == NULL) { return 1; }
	uint64_t token = tokenOf((uint32_t)state);
	if (token != 0) {
		if (kind == BTRC_RECORD_SLOT_ATTACHING) { return 1; }
		uint64_t recorded = atomic_load(&slot->token);
		if (token == 1 || recorded == 1 || token == recorded) { return 1; }
	}
	if (kind == BTRC_RECORD_SLOT_ATTACHED) { atomic_compare_exchange_strong(&slot->state, &state, btrcRecordRingSlotState(BTRC_RECORD_SLOT_GONE, (uint32_t)state)); }
	return 0;
}

static inline int btrcRecordRingSlotTake(BtrcRecordRingSlot *slot, uint32_t processId, uint64_t token, BtrcRecordRingProcessToken tokenOf) {
	for (int attempt = 0; attempt < 4; attempt++) {
		if (btrcRecordRingSlotLive(slot, tokenOf)) { return 0; }
		uint64_t state = atomic_load(&slot->state);
		uint32_t kind = (uint32_t)(state >> 32);
		if (kind == BTRC_RECORD_SLOT_ATTACHED) { continue; }
		if (kind == BTRC_RECORD_SLOT_ATTACHING && (tokenOf == NULL || tokenOf((uint32_t)state) != 0)) { return 0; }
		if (!atomic_compare_exchange_strong(&slot->state, &state, btrcRecordRingSlotState(BTRC_RECORD_SLOT_ATTACHING, processId))) { continue; }
		atomic_store(&slot->token, token);
		atomic_store(&slot->claim, BTRC_RECORD_RING_NO_CLAIM);
		atomic_store(&slot->state, btrcRecordRingSlotState(BTRC_RECORD_SLOT_ATTACHED, processId));
		return 1;
	}
	return 0;
}

/* Takes the producer role (a free producer slot) for process `processId`,
 * whose start token is `token` (1 when unknown). `doorbell` is the
 * descriptor or handle the consumer handed out, or BTRC_RECORD_RING_NO_DOORBELL.
 * Returns 1, or 0 when every slot a producer may take is held by a running
 * process. */
static inline int btrcRecordRingAttachProducer(BtrcRecordRingView *view, uint32_t processId, uint64_t token, long long doorbell, BtrcRecordRingProcessToken tokenOf) {
	uint32_t slots = view->mode == BTRC_RECORD_RING_MULTI ? BTRC_RECORD_RING_PRODUCER_SLOTS : 1u;
	for (uint32_t i = 0; i < slots; i++) {
		if (btrcRecordRingSlotTake(&view->header->producers[i], processId, token, tokenOf)) {
			view->slot = &view->header->producers[i];
			view->consumer = 0;
			view->processId = processId;
			view->doorbell = doorbell;
			/* A single producer that died between committing a record and
			 * moving the tail left the tail one short: step past that cell
			 * whether or not it has been read since. */
			uint64_t index = atomic_load(&view->header->tail);
			uint64_t sequence = atomic_load(btrcRecordRingCell(view, index));
			if (view->mode == BTRC_RECORD_RING_SINGLE && (sequence == index + 1u || sequence == index + view->mask + 1u)) {
				index++;
				atomic_store(&view->header->tail, index);
			}
			view->index = index;
			atomic_fetch_add(&view->header->epoch, 1u);
			return 1;
		}
	}
	return 0;
}

/* The ring's epoch: how many times a producer has attached, 0 before the
 * first. A consumer that sees it move knows a writer started or restarted and
 * drops what it built from the old writer's records. Records the old writer
 * committed are still delivered, before the new writer's. */
static inline uint32_t btrcRecordRingEpoch(const BtrcRecordRingView *view) { return atomic_load_explicit(&view->header->epoch, memory_order_acquire); }

/* Takes the consumer role. Returns 1, or 0 when a running process holds it. */
static inline int btrcRecordRingAttachConsumer(BtrcRecordRingView *view, uint32_t processId, uint64_t token, BtrcRecordRingProcessToken tokenOf) {
	if (!btrcRecordRingSlotTake(&view->header->consumer, processId, token, tokenOf)) { return 0; }
	view->slot = &view->header->consumer;
	view->consumer = 1;
	view->processId = processId;
	/* A consumer that died between freeing a cell and moving the head left
	 * the head one short. */
	uint64_t index = atomic_load(&view->header->head);
	if (atomic_load(btrcRecordRingCell(view, index)) == index + view->mask + 1u) {
		index++;
		atomic_store(&view->header->head, index);
	}
	view->index = index;
	return 1;
}

/* Gives the role back: the slot is marked closed, which the other side
 * reports as a close rather than a death. */
static inline void btrcRecordRingDetach(BtrcRecordRingView *view) {
	if (view->slot == NULL) { return; }
	uint64_t mine = btrcRecordRingSlotState(BTRC_RECORD_SLOT_ATTACHED, view->processId);
	atomic_compare_exchange_strong(&view->slot->state, &mine, btrcRecordRingSlotState(BTRC_RECORD_SLOT_CLOSED, view->processId));
	view->slot = NULL;
}

/* After a commit: whether the consumer is parked and this write is the one
 * that must wake it. */
static inline int btrcRecordRingClaimWake(BtrcRecordRingHeader *header) {
	if (atomic_load(&header->parked) == 0u) { return BTRC_RECORD_RING_WRITTEN; }
	return atomic_exchange(&header->parked, 0u) != 0u ? BTRC_RECORD_RING_WRITTEN_WAKE : BTRC_RECORD_RING_WRITTEN;
}

/* Copies one record of `recordBytes` into the ring. Returns
 * BTRC_RECORD_RING_WRITTEN, BTRC_RECORD_RING_WRITTEN_WAKE (ring the doorbell),
 * BTRC_RECORD_RING_FULL, or BTRC_RECORD_RING_NOT_PRODUCER. Never waits. */
static inline int btrcRecordRingTryWrite(BtrcRecordRingView *view, const void *record) {
	if (view->slot == NULL || view->consumer) { return BTRC_RECORD_RING_NOT_PRODUCER; }
	BtrcRecordRingHeader *header = view->header;
	if (view->mode == BTRC_RECORD_RING_SINGLE) {
		uint64_t index = view->index;
		_Atomic uint64_t *cell = btrcRecordRingCell(view, index);
		if (atomic_load_explicit(cell, memory_order_acquire) != index) { return BTRC_RECORD_RING_FULL; }
		memcpy((void *)(cell + 1), record, view->recordBytes);
		atomic_store(cell, index + 1u); /* sequentially consistent: ordered before the load of `parked` */
		view->index = index + 1u;
		atomic_store_explicit(&header->tail, index + 1u, memory_order_release);
		return btrcRecordRingClaimWake(header);
	}
	BtrcRecordRingSlot *slot = view->slot;
	for (;;) {
		uint64_t index = atomic_load(&header->tail);
		_Atomic uint64_t *cell;
		for (;;) {
			/* Announced before the tail moves, so that the consumer never
			 * sees a claim no running producer answers for. */
			atomic_store(&slot->claim, index);
			cell = btrcRecordRingCell(view, index);
			uint64_t sequence = atomic_load(cell);
			if (sequence == index) {
				if (atomic_compare_exchange_strong(&header->tail, &index, index + 1u)) { break; }
				continue; /* `index` now holds the tail another producer left */
			}
			if (sequence < index) {
				atomic_store(&slot->claim, BTRC_RECORD_RING_NO_CLAIM);
				return BTRC_RECORD_RING_FULL;
			}
			index = atomic_load(&header->tail);
		}
		memcpy((void *)(cell + 1), record, view->recordBytes);
		uint64_t expected = index;
		int committed = atomic_compare_exchange_strong(cell, &expected, index + 1u);
		atomic_store(&slot->claim, BTRC_RECORD_RING_NO_CLAIM);
		if (committed) { return btrcRecordRingClaimWake(header); }
		/* The consumer took this process for dead and stepped over the
		 * claim; claim again. */
	}
}

/* Whether a running producer answers for index `index`: it announced a claim
 * at or before it. */
static inline int btrcRecordRingClaimPending(BtrcRecordRingView *view, uint64_t index, BtrcRecordRingProcessToken tokenOf) {
	for (uint32_t i = 0; i < BTRC_RECORD_RING_PRODUCER_SLOTS; i++) {
		BtrcRecordRingSlot *slot = &view->header->producers[i];
		if (atomic_load(&slot->claim) <= index && btrcRecordRingSlotLive(slot, tokenOf)) { return 1; }
	}
	return 0;
}

/* Copies the next record into `record`. Returns 1, 0 when none is ready, or
 * -1 when this view is not the consumer. An empty ring costs one atomic load.
 * With several producers, a claim whose producer died before committing is
 * stepped over when `tokenOf` says it died; with NULL it is waited for. */
static inline int btrcRecordRingTryRead(BtrcRecordRingView *view, void *record, BtrcRecordRingProcessToken tokenOf) {
	if (view->slot == NULL || !view->consumer) { return -1; }
	for (;;) {
		uint64_t index = view->index;
		_Atomic uint64_t *cell = btrcRecordRingCell(view, index);
		uint64_t sequence = atomic_load_explicit(cell, memory_order_acquire);
		if (sequence == index + 1u) {
			memcpy(record, (const void *)(cell + 1), view->recordBytes);
			atomic_store_explicit(cell, index + view->mask + 1u, memory_order_release);
			view->index = index + 1u;
			atomic_store_explicit(&view->header->head, index + 1u, memory_order_release);
			return 1;
		}
		if (view->mode != BTRC_RECORD_RING_MULTI || tokenOf == NULL) { return 0; }
		if (atomic_load(&view->header->tail) <= index || btrcRecordRingClaimPending(view, index, tokenOf)) { return 0; }
		/* Claimed by a producer that is no longer running: free the cell for
		 * the next lap, unless it committed after all. */
		uint64_t expected = index;
		if (atomic_compare_exchange_strong(cell, &expected, index + view->mask + 1u)) {
			view->index = index + 1u;
			atomic_store_explicit(&view->header->head, index + 1u, memory_order_release);
		}
	}
}

/* The records written and not yet read. */
static inline uint64_t btrcRecordRingPending(const BtrcRecordRingView *view) {
	uint64_t head = atomic_load(&view->header->head);
	uint64_t tail = atomic_load(&view->header->tail);
	return tail > head ? tail - head : 0u;
}

/* The consumer's half of waiting: call it before sleeping on the doorbell.
 * Returns 1 when the ring is still empty and the consumer is now parked (a
 * writer will ring), 0 when a record arrived meanwhile and it is not. */
static inline int btrcRecordRingPark(BtrcRecordRingView *view) {
	atomic_store(&view->header->parked, 1u);
	_Atomic uint64_t *cell = btrcRecordRingCell(view, view->index);
	if (atomic_load(cell) == view->index) { return 1; }
	atomic_store(&view->header->parked, 0u);
	return 0;
}

/* The consumer's half of waking: call it after the wait, whatever ended it. */
static inline void btrcRecordRingUnpark(BtrcRecordRingView *view) { atomic_store(&view->header->parked, 0u); }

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
