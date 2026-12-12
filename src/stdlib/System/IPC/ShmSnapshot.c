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

typedef struct BtrcShmSnapshot BtrcShmSnapshot;

struct BtrcShmSnapshot {
	atomic_int references; /* first, so that nothing else moves */
	BtrcShmMapping mapping;
	BtrcSnapshotCellHeader *cell;
};

static _Thread_local int snapshotLastError;
static _Thread_local int snapshotSystemError;

static BtrcShmSnapshot *snapshotFail(int error, int systemError) {
	snapshotLastError = error;
	snapshotSystemError = systemError;
	return NULL;
}

int btrcShmSnapshotLastError(void) { return snapshotLastError; }
int btrcShmSnapshotSystemError(void) { return snapshotSystemError; }

static BtrcShmSnapshot *snapshotRelease(BtrcShmSnapshot *snapshot, int error, int systemError) {
	btrcShmPlatformUnmap(&snapshot->mapping);
	free(snapshot);
	return snapshotFail(error, systemError);
}

static BtrcShmSnapshot *snapshotAllocate(void) {
	BtrcShmSnapshot *snapshot = (BtrcShmSnapshot *)calloc(1, sizeof *snapshot);
	if (snapshot != NULL) {
		atomic_init(&snapshot->references, 1);
		snapshot->mapping.descriptor = -1;
	}
	return snapshot;
}

static BtrcShmSnapshot *snapshotFormat(BtrcShmSnapshot *snapshot, int recordBytes) {
	btrcSnapshotCellFormat(snapshot->mapping.base, (uint32_t)recordBytes);
	snapshot->cell = btrcSnapshotCellView(snapshot->mapping.base, snapshot->mapping.bytes);
	snapshotFail(BTRC_SHM_RING_ERROR_NONE, 0);
	return snapshot;
}

static BtrcShmSnapshot *snapshotAttach(BtrcShmSnapshot *snapshot) {
	snapshot->cell = btrcSnapshotCellView(snapshot->mapping.base, snapshot->mapping.bytes);
	if (snapshot->cell == NULL) {
		int absent = snapshot->mapping.bytes >= BTRC_SNAPSHOT_CELL_HEADER_BYTES && atomic_load(&((BtrcSnapshotCellHeader *)snapshot->mapping.base)->magic) == 0;
		return snapshotRelease(snapshot, absent ? BTRC_SHM_RING_ERROR_ABSENT : BTRC_SHM_RING_ERROR_FORMAT, 0);
	}
	snapshotFail(BTRC_SHM_RING_ERROR_NONE, 0);
	return snapshot;
}

BtrcShmSnapshotRef btrcShmSnapshotCreate(int recordBytes) {
	size_t bytes = recordBytes > 0 ? btrcSnapshotCellRegionBytes((uint32_t)recordBytes) : 0;
	if (bytes == 0) { return snapshotFail(BTRC_SHM_RING_ERROR_CAPACITY, 0); }
	BtrcShmSnapshot *snapshot = snapshotAllocate();
	if (snapshot == NULL) { return snapshotFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformCreateShared(bytes, &snapshot->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return snapshotRelease(snapshot, error, systemError); }
	return snapshotFormat(snapshot, recordBytes);
}

BtrcShmSnapshotRef btrcShmSnapshotCreateNamed(const char *name, int recordBytes) {
	if (!btrcShmPlatformNameValid(name)) { return snapshotFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	size_t bytes = recordBytes > 0 ? btrcSnapshotCellRegionBytes((uint32_t)recordBytes) : 0;
	if (bytes == 0) { return snapshotFail(BTRC_SHM_RING_ERROR_CAPACITY, 0); }
	BtrcShmSnapshot *snapshot = snapshotAllocate();
	if (snapshot == NULL) { return snapshotFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformCreate(name, bytes, &snapshot->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return snapshotRelease(snapshot, error, systemError); }
	return snapshotFormat(snapshot, recordBytes);
}

BtrcShmSnapshotRef btrcShmSnapshotOpenNamed(const char *name) {
	if (!btrcShmPlatformNameValid(name)) { return snapshotFail(BTRC_SHM_RING_ERROR_NAME, 0); }
	BtrcShmSnapshot *snapshot = snapshotAllocate();
	if (snapshot == NULL) { return snapshotFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformOpen(name, &snapshot->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return snapshotRelease(snapshot, error, systemError); }
	return snapshotAttach(snapshot);
}

BtrcShmSnapshotRef btrcShmSnapshotOpenShared(int region) {
	BtrcShmSnapshot *snapshot = snapshotAllocate();
	if (snapshot == NULL) { return snapshotFail(BTRC_SHM_RING_ERROR_MEMORY, 0); }
	int systemError = 0;
	int error = btrcShmPlatformOpenShared(region, &snapshot->mapping, &systemError);
	if (error != BTRC_SHM_RING_ERROR_NONE) { return snapshotRelease(snapshot, error, systemError); }
	return snapshotAttach(snapshot);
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
