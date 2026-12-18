/* btrc-native-justification: abi — a runtime-free C11 queue for injected and --no-stdlib hosts that cannot link the btrc runtime. */
#ifndef BTRC_GPU_ASSET_RESIDENCY_H
#define BTRC_GPU_ASSET_RESIDENCY_H

/* Runtime-free C11 asset residency queue and upload slicer: the raw boundary
 * companion to Library.GPU.GPUAssetPool, alongside System/IPC/RecordRing.h and
 * System/IPC/SnapshotCell.h.
 *
 * Injected or --no-stdlib libraries (preload renderers, Vulkan layers, foreign
 * host engines) include this header without pulling in the BTRC runtime, ARC,
 * or OS threading headers. The caller supplies a fixed array of slots and its
 * own worker threads and wakeup primitive (condvar, futex, event, or pipe).
 *
 * Concurrency contract (C11 memory model, single render thread + N workers):
 *   - Every slot carries a packed 64-bit atomic stateWord: (ticket << 8) | state.
 *     A 56-bit monotonic ticket prevents ABA on slot reuse across cancels and
 *     re-submissions.
 *   - The render thread is the sole writer of slot->request (only while FREE)
 *     and the sole owner of FREE -> QUEUED, READY -> UPLOADING -> RESIDENT,
 *     and non-RUNNING -> FREE transitions.
 *   - Workers read only atomic fields while scanning QUEUED slots, and touch
 *     slot->request / slot->result only after winning CAS(QUEUED -> RUNNING).
 *   - Advancing the generation never frees a slot out from under the render
 *     thread: workers auto-cancel stale QUEUED slots to CANCELLED (zero decode
 *     cost) and check btrcAssetResidencyShouldAbort during decode so stale work
 *     bails out early while the render thread reclaims slot handles safely.
 *
 * Costs on the render thread: zero heap allocations, zero locks, zero syscalls.
 * Polling a slot is one acquire load; advancing generation is one fetch_add. */

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define BTRC_ASSET_RESIDENCY_VERSION 1u
#define BTRC_ASSET_RESIDENCY_MAX_SLOTS 256u
#define BTRC_ASSET_RESIDENCY_MAX_LANES 8u
#define BTRC_ASSET_RESIDENCY_INVALID_SLOT (-1)

/* Slot lifecycle states, stored in the low 8 bits of slot->stateWord. */
enum BtrcAssetSlotState {
	BTRC_ASSET_SLOT_FREE = 0,
	BTRC_ASSET_SLOT_QUEUED = 1,
	BTRC_ASSET_SLOT_RUNNING = 2,
	BTRC_ASSET_SLOT_READY = 3,
	BTRC_ASSET_SLOT_UPLOADING = 4,
	BTRC_ASSET_SLOT_RESIDENT = 5,
	BTRC_ASSET_SLOT_FAILED = 6,
	BTRC_ASSET_SLOT_CANCELLED = 7
};

/* Return status of btrcAssetResidencySubmit. */
enum BtrcAssetSubmitStatus {
	BTRC_ASSET_SUBMIT_INVALID = -1,
	BTRC_ASSET_SUBMIT_FULL = 0,
	BTRC_ASSET_SUBMIT_QUEUED = 1,
	BTRC_ASSET_SUBMIT_QUEUED_WAKE = 2 /* queued; at least one worker is parked: wake it */
};

typedef struct BtrcAssetRequest {
	uint64_t key;
	uint32_t kind;
	uint32_t lane;
	int32_t priority; /* lower runs first */
	uint64_t userArg;
	const void *userData; /* caller-owned; kept alive until slot is released */
} BtrcAssetRequest;

typedef struct BtrcAssetResult {
	void *pixels;        /* decoded RGBA/texel rows, or NULL if uploaded on worker */
	void *userPtr;       /* optional opaque payload (e.g. compiled pipeline/chain) */
	uint64_t gpuHandle;  /* optional GPU texture/object handle */
	uint32_t width;
	uint32_t height;
	uint32_t stride;        /* bytes per row; 0 defaults to width * bytesPerPixel */
	uint32_t bytesPerPixel; /* 0 defaults to 4 (RGBA8) */
	uint32_t mipLevels;     /* 0 defaults to 1 */
	int32_t errorCode;      /* 0 on success */
	double elapsedMs;       /* optional worker execution time */
} BtrcAssetResult;

typedef struct BtrcAssetBand {
	uint32_t mipLevel;
	uint32_t y;
	uint32_t rows;
	uint32_t width;
	uint32_t stride;
	size_t byteOffset;
	size_t byteCount;
	bool isLast;
} BtrcAssetBand;

typedef struct BtrcAssetResidencySlot {
	_Atomic uint64_t stateWord;       /* (ticket << 8) | BtrcAssetSlotState */
	_Atomic uint64_t generation;      /* current wanted generation; refreshed by findKey */
	_Atomic uint64_t sequence;        /* FIFO tie-breaker within priority */
	_Atomic uint32_t lane;            /* mirror of request.lane for lock-free scan */
	_Atomic int32_t priority;         /* mirror of request.priority for lock-free scan */
	_Atomic uint32_t cancelRequested; /* nonzero when render thread asked worker to abort */
	uint64_t lastFrame;               /* render-thread LRU frame stamp */
	uint32_t uploadedRows;            /* render-thread progress during UPLOADING */
	BtrcAssetRequest request;
	BtrcAssetResult result;
} BtrcAssetResidencySlot;

typedef struct BtrcAssetResidencyQueue {
	BtrcAssetResidencySlot *slots;
	uint32_t capacity;
	uint64_t frame; /* render-thread frame counter */
	_Atomic uint64_t generation;
	_Atomic uint64_t nextTicket;
	_Atomic uint64_t nextSequence;
	_Atomic uint32_t parkedWorkers;
	_Atomic uint32_t lanePending[BTRC_ASSET_RESIDENCY_MAX_LANES];
} BtrcAssetResidencyQueue;

/* Native C11 atomic operations. All slot transitions and scheduling live in
 * AssetResidencyPolicy.btrc. Pass the containing record so that an atomic
 * address never travels through a non-atomic pointer. */
static inline void btrcAssetInitQueue_(BtrcAssetResidencyQueue* queue) {
	atomic_init(&queue->generation, 1u);
	atomic_init(&queue->nextTicket, 1u);
	atomic_init(&queue->nextSequence, 1u);
	atomic_init(&queue->parkedWorkers, 0u);
}

static inline void btrcAssetInitLane_(BtrcAssetResidencyQueue* queue, uint32_t lane) {
	atomic_init(&queue->lanePending[lane], 0u);
}

static inline void btrcAssetInitSlot_(BtrcAssetResidencySlot* slot, uint64_t word) {
	atomic_init(&slot->stateWord, word);
	atomic_init(&slot->generation, 0u);
	atomic_init(&slot->sequence, 0u);
	atomic_init(&slot->lane, 0u);
	atomic_init(&slot->priority, 0);
	atomic_init(&slot->cancelRequested, 0u);
}

static inline uint64_t btrcAssetWord_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->stateWord, memory_order_acquire);
}

static inline uint64_t btrcAssetGeneration_(const BtrcAssetResidencyQueue* queue) {
	return atomic_load_explicit(&queue->generation, memory_order_acquire);
}

static inline uint64_t btrcAssetAdvance_(BtrcAssetResidencyQueue* queue) {
	return atomic_fetch_add_explicit(&queue->generation, 1u, memory_order_acq_rel);
}

static inline uint32_t btrcAssetPending_(const BtrcAssetResidencyQueue* queue, uint32_t lane) {
	return atomic_load_explicit(&queue->lanePending[lane], memory_order_acquire);
}

static inline uint32_t btrcAssetLane_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->lane, memory_order_relaxed);
}

static inline uint64_t btrcAssetWanted_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->generation, memory_order_acquire);
}

static inline void btrcAssetRefresh_(BtrcAssetResidencySlot* slot, uint64_t generation) {
	atomic_store_explicit(&slot->generation, generation, memory_order_release);
}

static inline uint64_t btrcAssetNextTicket_(BtrcAssetResidencyQueue* queue) {
	return atomic_fetch_add_explicit(&queue->nextTicket, 1u, memory_order_relaxed);
}

static inline uint64_t btrcAssetNextSequence_(BtrcAssetResidencyQueue* queue) {
	return atomic_fetch_add_explicit(&queue->nextSequence, 1u, memory_order_relaxed);
}

static inline void btrcAssetPrepare_(BtrcAssetResidencySlot* slot, uint64_t generation, uint64_t sequence, uint32_t lane, int32_t priority) {
	atomic_store_explicit(&slot->generation, generation, memory_order_relaxed);
	atomic_store_explicit(&slot->sequence, sequence, memory_order_relaxed);
	atomic_store_explicit(&slot->lane, lane, memory_order_relaxed);
	atomic_store_explicit(&slot->priority, priority, memory_order_relaxed);
	atomic_store_explicit(&slot->cancelRequested, 0u, memory_order_relaxed);
}

static inline void btrcAssetStarted_(BtrcAssetResidencyQueue* queue, uint32_t lane) {
	atomic_fetch_add_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
}

static inline void btrcAssetFinished_(BtrcAssetResidencyQueue* queue, uint32_t lane) {
	atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
}

static inline void btrcAssetEnqueue_(BtrcAssetResidencySlot* slot, uint64_t word) {
	atomic_store_explicit(&slot->stateWord, word, memory_order_seq_cst);
}

static inline uint32_t btrcAssetParked_(const BtrcAssetResidencyQueue* queue) {
	return atomic_load_explicit(&queue->parkedWorkers, memory_order_seq_cst);
}

static inline void btrcAssetPark_(BtrcAssetResidencyQueue* queue) {
	atomic_fetch_add_explicit(&queue->parkedWorkers, 1u, memory_order_seq_cst);
}

static inline void btrcAssetUnpark_(BtrcAssetResidencyQueue* queue) {
	atomic_fetch_sub_explicit(&queue->parkedWorkers, 1u, memory_order_seq_cst);
}

static inline void btrcAssetPublish_(BtrcAssetResidencySlot* slot, uint64_t word) {
	atomic_store_explicit(&slot->stateWord, word, memory_order_release);
}

static inline bool btrcAssetChange_(BtrcAssetResidencySlot* slot, uint64_t* expected, uint64_t next) {
	return atomic_compare_exchange_strong_explicit(&slot->stateWord, expected, next, memory_order_acq_rel, memory_order_acquire);
}

static inline void btrcAssetRequestCancel_(BtrcAssetResidencySlot* slot) {
	atomic_store_explicit(&slot->cancelRequested, 1u, memory_order_release);
}

static inline void btrcAssetClearCancel_(BtrcAssetResidencySlot* slot) {
	atomic_store_explicit(&slot->cancelRequested, 0u, memory_order_relaxed);
}

static inline uint32_t btrcAssetCancelled_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->cancelRequested, memory_order_acquire);
}

static inline int32_t btrcAssetPriority_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->priority, memory_order_relaxed);
}

static inline uint64_t btrcAssetSequence_(const BtrcAssetResidencySlot* slot) {
	return atomic_load_explicit(&slot->sequence, memory_order_relaxed);
}

/* Both callers establish a nonzero stride. Keep variable division
 * freestanding without a dependency on the hosted division helper. */
static inline size_t btrcAssetQuotient_(size_t bytes, size_t stride) { return bytes / stride; }

#include "AssetResidencyPolicy.generated.h"

#endif
