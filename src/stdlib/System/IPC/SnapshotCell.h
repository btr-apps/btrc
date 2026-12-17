#ifndef BTRC_SYSTEM_IPC_SNAPSHOT_CELL_H
#define BTRC_SYSTEM_IPC_SNAPSHOT_CELL_H

/* The snapshot cell's raw boundary: a seqlock that publishes one record of
 * plain data to any number of readers, in threads of one process or in
 * processes that map the same region. Library.System.IPC's ShmSnapshot is
 * built on these functions. Keep SnapshotCellPolicy.generated.h alongside
 * this header when copying it for use without the btrc runtime.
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

/* The policy borrows the atomic words and controls fence placement. */
static inline uint64_t scSignature(void) { return BTRC_SNAPSHOT_CELL_MAGIC; }
static inline uint32_t scVersion(void) { return BTRC_SNAPSHOT_CELL_VERSION; }
static inline uint32_t scHeaderBytes(void) { return BTRC_SNAPSHOT_CELL_HEADER_BYTES; }
static inline uint32_t scMaximum(void) { return BTRC_SNAPSHOT_CELL_MAXIMUM_RECORD; }
static inline uint32_t scRecordBytes(BtrcSnapshotCellHeader *cell) { return cell->recordBytes; }
static inline _Atomic uint64_t *scMagic(BtrcSnapshotCellHeader *cell) { return &cell->magic; }
static inline _Atomic uint64_t *scSequence(BtrcSnapshotCellHeader *cell) { return &cell->sequence; }
static inline void scAcquireFence(void) { atomic_thread_fence(memory_order_acquire); }
static inline void scReleaseFence(void) { atomic_thread_fence(memory_order_release); }

struct SnapshotLayout;
static inline void scWriteLayout(BtrcSnapshotCellHeader *cell, struct SnapshotLayout layout);
static inline struct SnapshotLayout scReadLayout(BtrcSnapshotCellHeader *cell);

#include "SnapshotCellPolicy.generated.h"

static inline void scWriteLayout(BtrcSnapshotCellHeader *cell, SnapshotLayout layout) {
	cell->version = layout.version;
	cell->headerBytes = layout.headerBytes;
	cell->recordBytes = layout.recordBytes;
}

static inline SnapshotLayout scReadLayout(BtrcSnapshotCellHeader *cell) {
	return (SnapshotLayout){cell->version, cell->headerBytes, cell->recordBytes};
}

#endif
