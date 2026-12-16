/* ShmSnapshot's native side: the cell of SnapshotCell.h in a region from
 * ShmRingPlatform.h. */

#include "ShmSnapshot.h"
#include "ShmRing.h"
#include "ShmRingPlatform.h"
#include "SnapshotCell.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>

/* A reader that finds a publish in the way this many times in a row reports
 * it instead of spinning on: the writer stopped in the middle of one. */
#define SNAPSHOT_READ_ATTEMPTS 1024

struct BtrcShmSnapshot {
	atomic_int references; /* first, so that nothing else moves */
	BtrcShmMapping mapping;
	BtrcSnapshotCellHeader *cell;
};

static _Thread_local int snapshotLastError;
static _Thread_local int snapshotSystemError;

int btrcShmSnapshotLastError(void) { return snapshotLastError; }
int btrcShmSnapshotSystemError(void) { return snapshotSystemError; }

static void *shmAllocate(void **mapping) {
	BtrcShmSnapshotRef snapshot = calloc(1, sizeof *snapshot);
	if (snapshot == NULL) { return NULL; }
	atomic_init(&snapshot->references, 1);
	snapshot->mapping.descriptor = -1;
	*mapping = &snapshot->mapping;
	return snapshot;
}

static void *shmFinish(BtrcShmSnapshotRef snapshot, int error, int systemError) {
	snapshotLastError = error;
	snapshotSystemError = systemError;
	if (error == BTRC_SHM_RING_ERROR_NONE) { return snapshot; }
	btrcShmSnapshotClose(snapshot);
	return NULL;
}

#include "ShmRecordPolicy.generated.h"

static BtrcShmSnapshotRef snapshotAttach(BtrcShmSnapshotRef snapshot, int recordBytes) {
	if (snapshot == NULL) { return NULL; }
	void *base = snapshot->mapping.base;
	size_t bytes = snapshot->mapping.bytes;
	if (recordBytes != 0) { btrcSnapshotCellFormat(base, (uint32_t)recordBytes); }
	snapshot->cell = btrcSnapshotCellView(base, bytes);
	if (snapshot->cell != NULL) { return shmFinish(snapshot, BTRC_SHM_RING_ERROR_NONE, 0); }
	int absent = bytes >= BTRC_SNAPSHOT_CELL_HEADER_BYTES && atomic_load(&((BtrcSnapshotCellHeader *)base)->magic) == 0;
	return shmFinish(snapshot, absent ? BTRC_SHM_RING_ERROR_ABSENT : BTRC_SHM_RING_ERROR_FORMAT, 0);
}

BtrcShmSnapshotRef btrcShmSnapshotCreate(int recordBytes) {
	return snapshotAttach(recordMap(RECORD_CREATE_SHARED, NULL, -1, btrcSnapshotCellRegionBytes((uint32_t)recordBytes)), recordBytes);
}

BtrcShmSnapshotRef btrcShmSnapshotCreateNamed(const char *name, int recordBytes) {
	return snapshotAttach(recordMap(RECORD_CREATE_NAMED, name, -1, btrcSnapshotCellRegionBytes((uint32_t)recordBytes)), recordBytes);
}

BtrcShmSnapshotRef btrcShmSnapshotOpenNamed(const char *name) {
	return snapshotAttach(recordMap(RECORD_OPEN_NAMED, name, -1, 0), 0);
}

BtrcShmSnapshotRef btrcShmSnapshotOpenShared(int region) {
	return snapshotAttach(recordMap(RECORD_OPEN_SHARED, NULL, region, 0), 0);
}

void btrcShmSnapshotRetain(BtrcShmSnapshotRef snapshot) {
	if (snapshot != NULL) { atomic_fetch_add_explicit(&snapshot->references, 1, memory_order_relaxed); }
}

void btrcShmSnapshotClose(BtrcShmSnapshotRef snapshot) {
	if (snapshot == NULL || atomic_fetch_sub_explicit(&snapshot->references, 1, memory_order_acq_rel) != 1) { return; }
	btrcShmPlatformUnmap(&snapshot->mapping);
	free(snapshot);
}

int btrcShmSnapshotRegion(BtrcShmSnapshotRef snapshot) { return snapshot->mapping.descriptor; }
int btrcShmSnapshotRecordBytes(BtrcShmSnapshotRef snapshot) { return (int)snapshot->cell->recordBytes; }

long long btrcShmSnapshotPublish(BtrcShmSnapshotRef snapshot, const char *record, int length) {
	return (long long)btrcSnapshotCellPublish(snapshot->cell, record, length > 0 ? (uint32_t)length : 0u);
}

long long btrcShmSnapshotVersion(BtrcShmSnapshotRef snapshot) { return (long long)btrcSnapshotCellVersion(snapshot->cell); }

long long btrcShmSnapshotRead(BtrcShmSnapshotRef snapshot, char *record) {
	uint64_t version = btrcSnapshotCellRead(snapshot->cell, record, SNAPSHOT_READ_ATTEMPTS);
	return version == UINT64_MAX ? -1 : (long long)version;
}
