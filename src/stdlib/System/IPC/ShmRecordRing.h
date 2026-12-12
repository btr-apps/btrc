#ifndef BTRC_SYSTEM_IPC_SHM_RECORD_RING_H
#define BTRC_SYSTEM_IPC_SHM_RECORD_RING_H

/* ShmRecordRing's native side: a record ring (RecordRing.h) in a region this
 * endpoint mapped, with its doorbell. This header includes nothing, so that
 * it reads the same for every target. Errors from create and open are the
 * BTRC_SHM_RING_ERROR_* values of ShmRing.h; statuses are its
 * BTRC_SHM_RING_* values. */

typedef struct BtrcShmRecordRing *BtrcShmRecordRingRef;

int btrcShmRecordRingLastError(void);
int btrcShmRecordRingSystemError(void);

/* The consumer end of a new ring without a name, which producers open with
 * btrcShmRecordRingOpenProducer once its region handle (and doorbell) reach
 * them. `doorbell` 0 makes none: the consumer then reads on its own clock
 * and cannot wait. */
BtrcShmRecordRingRef btrcShmRecordRingCreate(int recordBytes, int capacity, int multiProducer, int doorbell);
/* The consumer end of a new named ring. */
BtrcShmRecordRingRef btrcShmRecordRingCreateNamed(const char *name, int recordBytes, int capacity, int multiProducer, int doorbell);
/* A producer end of a named ring; `doorbell` is the consumer's producer
 * doorbell as this process received it, or -1. */
BtrcShmRecordRingRef btrcShmRecordRingOpenNamed(const char *name, int doorbell);
/* A producer end of the ring behind a region handle; both handles stay the
 * caller's. */
BtrcShmRecordRingRef btrcShmRecordRingOpenProducer(int region, int doorbell);
/* The handle is reference-counted: Retain adds a reference, Close drops
 * one, and the last Close detaches and unmaps. */
void btrcShmRecordRingRetain(BtrcShmRecordRingRef ring);
void btrcShmRecordRingClose(BtrcShmRecordRingRef ring);

int btrcShmRecordRingRegion(BtrcShmRecordRingRef ring);
int btrcShmRecordRingProducerDoorbell(BtrcShmRecordRingRef ring);
int btrcShmRecordRingConsumerDoorbell(BtrcShmRecordRingRef ring);
int btrcShmRecordRingRecordBytes(BtrcShmRecordRingRef ring);
int btrcShmRecordRingCapacity(BtrcShmRecordRingRef ring);
int btrcShmRecordRingIsConsumer(BtrcShmRecordRingRef ring);
int btrcShmRecordRingIsMultiProducer(BtrcShmRecordRingRef ring);
int btrcShmRecordRingPending(BtrcShmRecordRingRef ring);
int btrcShmRecordRingPeerState(BtrcShmRecordRingRef ring);
/* How many times a producer has attached; see btrcRecordRingEpoch. */
int btrcShmRecordRingEpoch(BtrcShmRecordRingRef ring);

/* 1 written, 0 full, or a negative fault. `length` may be short of the
 * record size; the rest of the record is zero. */
int btrcShmRecordRingTryWrite(BtrcShmRecordRingRef ring, const char *record, int length);
/* 1 read into `record` (record-size bytes), 0 none ready, negative fault. */
int btrcShmRecordRingTryRead(BtrcShmRecordRingRef ring, char *record);
/* A status; waits on the doorbell. */
int btrcShmRecordRingRead(BtrcShmRecordRingRef ring, char *record, int timeoutMilliseconds);
/* For a consumer that sleeps in its own run loop: 1 when the ring is empty
 * and a producer will ring the doorbell, 0 when a record is ready. */
int btrcShmRecordRingPrepareWait(BtrcShmRecordRingRef ring);
/* After the doorbell woke the run loop, or the loop woke for another reason. */
void btrcShmRecordRingAcknowledgeWake(BtrcShmRecordRingRef ring);

#endif
