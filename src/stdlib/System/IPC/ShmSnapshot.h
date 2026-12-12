#ifndef BTRC_SYSTEM_IPC_SHM_SNAPSHOT_H
#define BTRC_SYSTEM_IPC_SHM_SNAPSHOT_H

/* ShmSnapshot's native side: a snapshot cell (SnapshotCell.h) in a region
 * this endpoint mapped. This header includes nothing, so that it reads the
 * same for every target. Errors from create and open are the
 * BTRC_SHM_RING_ERROR_* values of ShmRing.h. */

typedef struct BtrcShmSnapshot *BtrcShmSnapshotRef;

int btrcShmSnapshotLastError(void);
int btrcShmSnapshotSystemError(void);

/* A new cell without a name; other processes open it by its handle. */
BtrcShmSnapshotRef btrcShmSnapshotCreate(int recordBytes);
BtrcShmSnapshotRef btrcShmSnapshotCreateNamed(const char *name, int recordBytes);
BtrcShmSnapshotRef btrcShmSnapshotOpenNamed(const char *name);
/* The cell behind a region handle, which stays the caller's. */
BtrcShmSnapshotRef btrcShmSnapshotOpenShared(int region);
/* The handle is reference-counted: Retain adds a reference, Close drops
 * one, and the last Close detaches and unmaps. */
void btrcShmSnapshotRetain(BtrcShmSnapshotRef snapshot);
void btrcShmSnapshotClose(BtrcShmSnapshotRef snapshot);

int btrcShmSnapshotRegion(BtrcShmSnapshotRef snapshot);
int btrcShmSnapshotRecordBytes(BtrcShmSnapshotRef snapshot);
/* The new version. `length` may be short of the record size; the rest of
 * the record is zero. */
long long btrcShmSnapshotPublish(BtrcShmSnapshotRef snapshot, const char *record, int length);
long long btrcShmSnapshotVersion(BtrcShmSnapshotRef snapshot);
/* The version copied into `record` (record-size bytes), or -1 when a publish
 * overlapped every attempt. */
long long btrcShmSnapshotRead(BtrcShmSnapshotRef snapshot, char *record);

#endif
