#ifndef BTRC_SYSTEM_IPC_SNAPSHOT_CELL_H
#define BTRC_SYSTEM_IPC_SNAPSHOT_CELL_H

/* The snapshot cell's raw boundary: a seqlock that publishes one record of
 * plain data to any number of readers, in threads of one process or in
 * processes that map the same region. Library.System.IPC's ShmSnapshot is
 * built on these functions; C without the btrc runtime includes this header
 * and calls them on the region it mapped.
 *
 * One writer publishes at a time. A reader never blocks the writer and the
 * writer never waits for a reader: a reader copies the record and checks that
 * no publish overlapped the copy, and copies again if one did. The record is
 * moved as 64-bit relaxed atomic words between the sequence's acquire and
 * release, Hans Boehm's C11 formulation, so that the copy is free of data
 * races for the language and for ThreadSanitizer.
 *
 * Costs: a publish is two atomic stores, a fence and a copy. A read is two
 * loads, a fence and a copy, repeated only when a publish overlapped it;
 * `btrcSnapshotCellVersion` alone is one load. Nothing allocates, locks or
 * calls the system.
 *
 * Layout: magic "BTSNAPC1", version, header bytes, record bytes (64 bytes in
 * all); at 64 the sequence word, odd while a publish is under way; at 128 the
 * record, rounded up to whole 64-bit words. */

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define BTRC_SNAPSHOT_CELL_MAGIC UINT64_C(0x314350414E535442) /* "BTSNAPC1" */
#define BTRC_SNAPSHOT_CELL_VERSION 1u
#define BTRC_SNAPSHOT_CELL_HEADER_BYTES 128u
#define BTRC_SNAPSHOT_CELL_MAXIMUM_RECORD (UINT32_C(1) << 20)

typedef struct BtrcSnapshotCellHeader {
	_Atomic uint64_t magic;
	uint32_t version;
	uint32_t headerBytes;
	uint32_t recordBytes;
	uint8_t pad0[44];
	_Atomic uint64_t sequence; /* 64 */
	uint8_t pad1[56];
} BtrcSnapshotCellHeader;

_Static_assert(offsetof(BtrcSnapshotCellHeader, sequence) == 64, "snapshot cell layout");
_Static_assert(sizeof(BtrcSnapshotCellHeader) == BTRC_SNAPSHOT_CELL_HEADER_BYTES, "snapshot cell layout");

static inline uint32_t btrcSnapshotCellWords(uint32_t recordBytes) { return (recordBytes + 7u) / 8u; }

/* The region size a cell of `recordBytes` needs, or 0 when it is out of range. */
static inline size_t btrcSnapshotCellRegionBytes(uint32_t recordBytes) {
	if (recordBytes == 0u || recordBytes > BTRC_SNAPSHOT_CELL_MAXIMUM_RECORD) { return 0; }
	return (size_t)BTRC_SNAPSHOT_CELL_HEADER_BYTES + (size_t)btrcSnapshotCellWords(recordBytes) * 8u;
}

/* Lays a cell out in a zero-filled region; nothing is published yet
 * (version 0, a record of zeros). Returns 1, or 0 for a size out of range. */
static inline int btrcSnapshotCellFormat(void *region, uint32_t recordBytes) {
	if (btrcSnapshotCellRegionBytes(recordBytes) == 0) { return 0; }
	BtrcSnapshotCellHeader *header = (BtrcSnapshotCellHeader *)region;
	header->version = BTRC_SNAPSHOT_CELL_VERSION;
	header->headerBytes = BTRC_SNAPSHOT_CELL_HEADER_BYTES;
	header->recordBytes = recordBytes;
	atomic_store(&header->magic, BTRC_SNAPSHOT_CELL_MAGIC);
	return 1;
}

/* The cell in a mapped region of `bytes`, or NULL when it holds none of this
 * version or is too small. */
static inline BtrcSnapshotCellHeader *btrcSnapshotCellView(void *region, size_t bytes) {
	if (region == NULL || bytes < BTRC_SNAPSHOT_CELL_HEADER_BYTES) { return NULL; }
	BtrcSnapshotCellHeader *header = (BtrcSnapshotCellHeader *)region;
	if (atomic_load(&header->magic) != BTRC_SNAPSHOT_CELL_MAGIC || header->version != BTRC_SNAPSHOT_CELL_VERSION || header->headerBytes != BTRC_SNAPSHOT_CELL_HEADER_BYTES) { return NULL; }
	size_t needed = btrcSnapshotCellRegionBytes(header->recordBytes);
	return needed != 0 && needed <= bytes ? header : NULL;
}

static inline _Atomic uint64_t *btrcSnapshotCellWordsOf(BtrcSnapshotCellHeader *cell) {
	return (_Atomic uint64_t *)(void *)((unsigned char *)cell + BTRC_SNAPSHOT_CELL_HEADER_BYTES);
}

/* Publishes `length` bytes (at most the record size; the rest of the record
 * becomes zero) from one writer at a time. Returns the new version. */
static inline uint64_t btrcSnapshotCellPublish(BtrcSnapshotCellHeader *cell, const void *record, uint32_t length) {
	uint32_t words = btrcSnapshotCellWords(cell->recordBytes);
	if (length > cell->recordBytes) { length = cell->recordBytes; }
	_Atomic uint64_t *data = btrcSnapshotCellWordsOf(cell);
	uint64_t sequence = atomic_load_explicit(&cell->sequence, memory_order_relaxed);
	atomic_store_explicit(&cell->sequence, sequence + 1u, memory_order_relaxed);
	atomic_thread_fence(memory_order_release);
	const unsigned char *bytes = (const unsigned char *)record;
	for (uint32_t i = 0; i < words; i++) {
		uint64_t word = 0;
		uint32_t offset = i * 8u;
		if (offset < length) { memcpy(&word, bytes + offset, length - offset < 8u ? length - offset : 8u); }
		atomic_store_explicit(&data[i], word, memory_order_relaxed);
	}
	atomic_store_explicit(&cell->sequence, sequence + 2u, memory_order_release);
	return (sequence + 2u) / 2u;
}

/* How many publishes the cell has seen; one atomic load. */
static inline uint64_t btrcSnapshotCellVersion(BtrcSnapshotCellHeader *cell) { return atomic_load_explicit(&cell->sequence, memory_order_acquire) / 2u; }

/* Copies the record (recordBytes bytes) into `record`. Returns its version,
 * or UINT64_MAX when a publish overlapped each of `attempts` copies: the
 * writer publishes without pause, or stopped in the middle of a publish.
 * `record` then holds nothing usable. */
static inline uint64_t btrcSnapshotCellRead(BtrcSnapshotCellHeader *cell, void *record, int attempts) {
	uint32_t words = btrcSnapshotCellWords(cell->recordBytes);
	uint32_t length = cell->recordBytes;
	_Atomic uint64_t *data = btrcSnapshotCellWordsOf(cell);
	unsigned char *bytes = (unsigned char *)record;
	for (int attempt = 0; attempt < attempts; attempt++) {
		uint64_t before = atomic_load_explicit(&cell->sequence, memory_order_acquire);
		/* A publish under way ends within a copy's time; look again for a
		 * while before counting the attempt. */
		for (int spin = 0; (before & 1u) != 0u && spin < 4096; spin++) { before = atomic_load_explicit(&cell->sequence, memory_order_acquire); }
		if ((before & 1u) != 0u) { continue; }
		for (uint32_t i = 0; i < words; i++) {
			uint64_t word = atomic_load_explicit(&data[i], memory_order_relaxed);
			uint32_t offset = i * 8u;
			memcpy(bytes + offset, &word, length - offset < 8u ? length - offset : 8u);
		}
		atomic_thread_fence(memory_order_acquire);
		if (atomic_load_explicit(&cell->sequence, memory_order_relaxed) == before) { return before / 2u; }
	}
	return UINT64_MAX;
}

#endif
