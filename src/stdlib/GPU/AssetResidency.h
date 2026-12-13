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

static inline uint64_t btrcAssetResidencyPack_(uint64_t ticket, uint32_t state) {
	return (ticket << 8) | ((uint64_t)state & UINT64_C(0xFF));
}

static inline uint32_t btrcAssetResidencyUnpackState_(uint64_t word) {
	return (uint32_t)(word & UINT64_C(0xFF));
}

static inline uint64_t btrcAssetResidencyUnpackTicket_(uint64_t word) {
	return word >> 8;
}

static inline bool btrcAssetResidencyValidSlot_(const BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	return queue != NULL && queue->slots != NULL && slotIndex >= 0 && (uint32_t)slotIndex < queue->capacity;
}

/* Initializes `queue` over caller-provided `slots[0..capacity)`. Zeroes all
 * slots and starts at generation 1. Returns false on invalid arguments. */
static inline bool btrcAssetResidencyInit(BtrcAssetResidencyQueue *queue, BtrcAssetResidencySlot *slots, uint32_t capacity) {
	if (queue == NULL || slots == NULL || capacity == 0u || capacity > BTRC_ASSET_RESIDENCY_MAX_SLOTS) { return false; }
	memset(queue, 0, sizeof *queue);
	memset(slots, 0, (size_t)capacity * sizeof *slots);
	queue->slots = slots;
	queue->capacity = capacity;
	queue->frame = 0u;
	atomic_init(&queue->generation, 1u);
	atomic_init(&queue->nextTicket, 1u);
	atomic_init(&queue->nextSequence, 1u);
	atomic_init(&queue->parkedWorkers, 0u);
	for (uint32_t lane = 0u; lane < BTRC_ASSET_RESIDENCY_MAX_LANES; lane++) {
		atomic_init(&queue->lanePending[lane], 0u);
	}
	for (uint32_t index = 0u; index < capacity; index++) {
		atomic_init(&slots[index].stateWord, btrcAssetResidencyPack_(0u, BTRC_ASSET_SLOT_FREE));
		atomic_init(&slots[index].generation, 0u);
		atomic_init(&slots[index].sequence, 0u);
		atomic_init(&slots[index].lane, 0u);
		atomic_init(&slots[index].priority, 0);
		atomic_init(&slots[index].cancelRequested, 0u);
	}
	return true;
}

/* Current active generation (one acquire load). */
static inline uint64_t btrcAssetResidencyGeneration(const BtrcAssetResidencyQueue *queue) {
	if (queue == NULL) { return 0u; }
	return atomic_load_explicit(&queue->generation, memory_order_acquire);
}

/* Advances the active generation. Any queued or running request whose
 * generation is older will be dropped or aborted by workers unless refreshed by
 * btrcAssetResidencyFindKey. Returns the new generation. */
static inline uint64_t btrcAssetResidencyAdvanceGeneration(BtrcAssetResidencyQueue *queue) {
	if (queue == NULL) { return 0u; }
	return atomic_fetch_add_explicit(&queue->generation, 1u, memory_order_acq_rel) + 1u;
}

/* Advances the render-thread frame counter for LRU residency tracking. */
static inline uint64_t btrcAssetResidencyBeginFrame(BtrcAssetResidencyQueue *queue) {
	if (queue == NULL) { return 0u; }
	return ++queue->frame;
}

/* Current state of `slotIndex` (one acquire load), or FREE when out of range. */
static inline uint32_t btrcAssetResidencyState(const BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return BTRC_ASSET_SLOT_FREE; }
	return btrcAssetResidencyUnpackState_(atomic_load_explicit(&queue->slots[slotIndex].stateWord, memory_order_acquire));
}

/* Current monotonic submission ticket of `slotIndex`, or 0 when out of range. */
static inline uint64_t btrcAssetResidencyTicket(const BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return 0u; }
	return btrcAssetResidencyUnpackTicket_(atomic_load_explicit(&queue->slots[slotIndex].stateWord, memory_order_acquire));
}

/* Number of QUEUED + RUNNING jobs in `lane`. */
static inline uint32_t btrcAssetResidencyLanePending(const BtrcAssetResidencyQueue *queue, uint32_t lane) {
	if (queue == NULL || lane >= BTRC_ASSET_RESIDENCY_MAX_LANES) { return 0u; }
	return atomic_load_explicit(&queue->lanePending[lane], memory_order_acquire);
}

/* Counts slots currently in `state` matching `laneMask` (0 = all lanes). */
static inline uint32_t btrcAssetResidencyCountState(const BtrcAssetResidencyQueue *queue, uint32_t state, uint32_t laneMask) {
	if (queue == NULL || queue->slots == NULL) { return 0u; }
	uint32_t count = 0u;
	for (uint32_t index = 0u; index < queue->capacity; index++) {
		uint64_t sw = atomic_load_explicit(&queue->slots[index].stateWord, memory_order_acquire);
		if (btrcAssetResidencyUnpackState_(sw) != state) { continue; }
		if (laneMask != 0u) {
			uint32_t lane = atomic_load_explicit(&queue->slots[index].lane, memory_order_relaxed);
			if (lane >= BTRC_ASSET_RESIDENCY_MAX_LANES || (laneMask & (1u << lane)) == 0u) { continue; }
		}
		count++;
	}
	return count;
}

/* Number of current-generation slots still QUEUED, RUNNING, READY, or UPLOADING. */
static inline uint32_t btrcAssetResidencyPendingCount(const BtrcAssetResidencyQueue *queue) {
	if (queue == NULL || queue->slots == NULL) { return 0u; }
	uint64_t current = atomic_load_explicit(&queue->generation, memory_order_acquire);
	uint32_t count = 0u;
	for (uint32_t index = 0u; index < queue->capacity; index++) {
		uint32_t state = btrcAssetResidencyUnpackState_(atomic_load_explicit(&queue->slots[index].stateWord, memory_order_acquire));
		if (state != BTRC_ASSET_SLOT_QUEUED && state != BTRC_ASSET_SLOT_RUNNING
			&& state != BTRC_ASSET_SLOT_READY && state != BTRC_ASSET_SLOT_UPLOADING) {
			continue;
		}
		if (atomic_load_explicit(&queue->slots[index].generation, memory_order_acquire) >= current) { count++; }
	}
	return count;
}

/* Render thread: locates a live (non-FREE, non-FAILED, non-CANCELLED) slot for
 * `(key, kind)`, touches its LRU stamp, and optionally refreshes its generation
 * to the current generation so it survives advanceGeneration. Returns the slot
 * index, or BTRC_ASSET_RESIDENCY_INVALID_SLOT when absent. */
static inline int32_t btrcAssetResidencyFindKey(BtrcAssetResidencyQueue *queue, uint64_t key, uint32_t kind, bool refreshGeneration) {
	if (queue == NULL || queue->slots == NULL) { return BTRC_ASSET_RESIDENCY_INVALID_SLOT; }
	uint64_t current = atomic_load_explicit(&queue->generation, memory_order_acquire);
	for (uint32_t index = 0u; index < queue->capacity; index++) {
		BtrcAssetResidencySlot *slot = &queue->slots[index];
		uint32_t state = btrcAssetResidencyUnpackState_(atomic_load_explicit(&slot->stateWord, memory_order_acquire));
		if (state == BTRC_ASSET_SLOT_FREE || state == BTRC_ASSET_SLOT_FAILED || state == BTRC_ASSET_SLOT_CANCELLED) { continue; }
		if (slot->request.key == key && slot->request.kind == kind) {
			slot->lastFrame = queue->frame;
			if (refreshGeneration) {
				atomic_store_explicit(&slot->generation, current, memory_order_release);
			}
			return (int32_t)index;
		}
	}
	return BTRC_ASSET_RESIDENCY_INVALID_SLOT;
}

/* Render thread: finds the least-recently-used RESIDENT slot that was not
 * touched on the current frame (strictly lastFrame < queue->frame when
 * queue->frame > 0). Pass useKindFilter=true to restrict to one kind. Returns
 * the victim slot index, or BTRC_ASSET_RESIDENCY_INVALID_SLOT when none. */
static inline int32_t btrcAssetResidencyEvictCandidate(const BtrcAssetResidencyQueue *queue, uint32_t kindFilter, bool useKindFilter) {
	if (queue == NULL || queue->slots == NULL) { return BTRC_ASSET_RESIDENCY_INVALID_SLOT; }
	int32_t victim = BTRC_ASSET_RESIDENCY_INVALID_SLOT;
	uint64_t oldestFrame = UINT64_MAX;
	for (uint32_t index = 0u; index < queue->capacity; index++) {
		const BtrcAssetResidencySlot *slot = &queue->slots[index];
		uint32_t state = btrcAssetResidencyUnpackState_(atomic_load_explicit(&slot->stateWord, memory_order_acquire));
		if (state != BTRC_ASSET_SLOT_RESIDENT) { continue; }
		if (useKindFilter && slot->request.kind != kindFilter) { continue; }
		if (queue->frame > 0u && slot->lastFrame >= queue->frame) { continue; }
		if (victim == BTRC_ASSET_RESIDENCY_INVALID_SLOT || slot->lastFrame < oldestFrame) {
			victim = (int32_t)index;
			oldestFrame = slot->lastFrame;
		}
	}
	return victim;
}

/* Render thread: claims a FREE slot and queues `request` at the current
 * generation. Zero allocations and zero locks. Returns the claimed slot index
 * (or BTRC_ASSET_RESIDENCY_INVALID_SLOT when full/invalid) and writes the
 * submit status and monotonic ticket when the out pointers are non-NULL. */
static inline int32_t btrcAssetResidencySubmit(BtrcAssetResidencyQueue *queue, const BtrcAssetRequest *request, uint64_t *outTicket, int *outStatus) {
	if (queue == NULL || queue->slots == NULL || request == NULL || request->lane >= BTRC_ASSET_RESIDENCY_MAX_LANES) {
		if (outTicket != NULL) { *outTicket = 0u; }
		if (outStatus != NULL) { *outStatus = BTRC_ASSET_SUBMIT_INVALID; }
		return BTRC_ASSET_RESIDENCY_INVALID_SLOT;
	}
	for (uint32_t index = 0u; index < queue->capacity; index++) {
		BtrcAssetResidencySlot *slot = &queue->slots[index];
		uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
		if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_FREE) { continue; }
		uint64_t ticket = atomic_fetch_add_explicit(&queue->nextTicket, 1u, memory_order_relaxed);
		uint64_t sequence = atomic_fetch_add_explicit(&queue->nextSequence, 1u, memory_order_relaxed);
		uint64_t generation = atomic_load_explicit(&queue->generation, memory_order_acquire);
		slot->request = *request;
		memset(&slot->result, 0, sizeof slot->result);
		slot->lastFrame = queue->frame;
		slot->uploadedRows = 0u;
		atomic_store_explicit(&slot->generation, generation, memory_order_relaxed);
		atomic_store_explicit(&slot->sequence, sequence, memory_order_relaxed);
		atomic_store_explicit(&slot->lane, request->lane, memory_order_relaxed);
		atomic_store_explicit(&slot->priority, request->priority, memory_order_relaxed);
		atomic_store_explicit(&slot->cancelRequested, 0u, memory_order_relaxed);
		atomic_fetch_add_explicit(&queue->lanePending[request->lane], 1u, memory_order_acq_rel);
		/* seq_cst pairs with btrcAssetResidencyWorkerPark (Dekker ordering) so
		 * either submit sees the parked worker or the worker sees the queued slot. */
		atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(ticket, BTRC_ASSET_SLOT_QUEUED), memory_order_seq_cst);
		bool wake = atomic_load_explicit(&queue->parkedWorkers, memory_order_seq_cst) > 0u;
		if (outTicket != NULL) { *outTicket = ticket; }
		if (outStatus != NULL) { *outStatus = wake ? BTRC_ASSET_SUBMIT_QUEUED_WAKE : BTRC_ASSET_SUBMIT_QUEUED; }
		return (int32_t)index;
	}
	if (outTicket != NULL) { *outTicket = 0u; }
	if (outStatus != NULL) { *outStatus = BTRC_ASSET_SUBMIT_FULL; }
	return BTRC_ASSET_RESIDENCY_INVALID_SLOT;
}

/* Render thread: non-blocking poll of `slotIndex` (one acquire load). Returns
 * true when a worker has finished (READY, FAILED, or CANCELLED), false while
 * still active or already free/uploading/resident. Copies state, staleness,
 * and result when the corresponding out pointers are non-NULL. */
static inline bool btrcAssetResidencyPoll(const BtrcAssetResidencyQueue *queue, int32_t slotIndex, uint32_t *outState, bool *outStale, BtrcAssetResult *outResult) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) {
		if (outState != NULL) { *outState = BTRC_ASSET_SLOT_FREE; }
		if (outStale != NULL) { *outStale = false; }
		return false;
	}
	const BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint32_t state = btrcAssetResidencyUnpackState_(atomic_load_explicit(&slot->stateWord, memory_order_acquire));
	uint64_t current = atomic_load_explicit(&queue->generation, memory_order_acquire);
	uint64_t gen = atomic_load_explicit(&slot->generation, memory_order_acquire);
	if (outState != NULL) { *outState = state; }
	if (outStale != NULL) { *outStale = (gen < current); }
	if (outResult != NULL && (state == BTRC_ASSET_SLOT_READY || state == BTRC_ASSET_SLOT_UPLOADING
			|| state == BTRC_ASSET_SLOT_RESIDENT || state == BTRC_ASSET_SLOT_FAILED)) {
		*outResult = slot->result;
	}
	return state == BTRC_ASSET_SLOT_READY || state == BTRC_ASSET_SLOT_FAILED || state == BTRC_ASSET_SLOT_CANCELLED;
}

/* Render thread: moves a READY slot into UPLOADING and resets the row cursor. */
static inline bool btrcAssetResidencyBeginUpload(BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return false; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_READY) { return false; }
	slot->uploadedRows = 0u;
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_UPLOADING), memory_order_release);
	return true;
}

/* Render thread: slices the next contiguous band of rows fitting within
 * `budgetBytes` (always at least 1 row so progress is guaranteed). Advances
 * slot->uploadedRows and returns false once every row has been emitted. */
static inline bool btrcAssetResidencyNextBand(BtrcAssetResidencyQueue *queue, int32_t slotIndex, size_t budgetBytes, BtrcAssetBand *outBand) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex) || outBand == NULL) { return false; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint32_t state = btrcAssetResidencyUnpackState_(atomic_load_explicit(&slot->stateWord, memory_order_acquire));
	if (state != BTRC_ASSET_SLOT_UPLOADING && state != BTRC_ASSET_SLOT_READY) { return false; }
	uint32_t height = slot->result.height;
	uint32_t width = slot->result.width;
	if (width == 0u || height == 0u || slot->uploadedRows >= height) { return false; }
	uint32_t bpp = slot->result.bytesPerPixel != 0u ? slot->result.bytesPerPixel : 4u;
	uint32_t stride = slot->result.stride;
	if (stride == 0u) {
		if (width > UINT32_MAX / bpp) { return false; }
		stride = width * bpp;
	}
	if (stride == 0u) { return false; }
	uint32_t remaining = height - slot->uploadedRows;
	uint32_t rows = (uint32_t)(budgetBytes / (size_t)stride);
	if (rows == 0u) { rows = 1u; }
	if (rows > remaining) { rows = remaining; }
	outBand->mipLevel = 0u;
	outBand->y = slot->uploadedRows;
	outBand->rows = rows;
	outBand->width = width;
	outBand->stride = stride;
	outBand->byteOffset = (size_t)slot->uploadedRows * (size_t)stride;
	outBand->byteCount = (size_t)rows * (size_t)stride;
	slot->uploadedRows += rows;
	outBand->isLast = (slot->uploadedRows >= height);
	return true;
}

/* Render thread: transitions READY or UPLOADING into RESIDENT after the GPU
 * asset is complete. Callers should free CPU pixels before calling this. */
static inline bool btrcAssetResidencyMarkResident(BtrcAssetResidencyQueue *queue, int32_t slotIndex, uint64_t gpuHandle) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return false; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	uint32_t state = btrcAssetResidencyUnpackState_(sw);
	if (state != BTRC_ASSET_SLOT_READY && state != BTRC_ASSET_SLOT_UPLOADING) { return false; }
	if (gpuHandle != 0u) { slot->result.gpuHandle = gpuHandle; }
	slot->result.pixels = NULL;
	slot->lastFrame = queue->frame;
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_RESIDENT), memory_order_release);
	return true;
}

/* Render thread: attempts to cancel an active slot. Returns true if the slot
 * was still QUEUED and was reclaimed to FREE immediately. If RUNNING, sets
 * cancelRequested so the worker can abort early and returns false. */
static inline bool btrcAssetResidencyCancel(BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return false; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	uint32_t state = btrcAssetResidencyUnpackState_(sw);
	if (state == BTRC_ASSET_SLOT_QUEUED) {
		uint64_t ticket = btrcAssetResidencyUnpackTicket_(sw);
		uint32_t lane = slot->request.lane;
		if (atomic_compare_exchange_strong_explicit(&slot->stateWord, &sw, btrcAssetResidencyPack_(ticket, BTRC_ASSET_SLOT_FREE), memory_order_acq_rel, memory_order_acquire)) {
			atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
			return true;
		}
		state = btrcAssetResidencyUnpackState_(sw);
	}
	if (state == BTRC_ASSET_SLOT_RUNNING) {
		atomic_store_explicit(&slot->cancelRequested, 1u, memory_order_release);
	}
	return false;
}

/* Render thread: releases `slotIndex` back to FREE after the caller has freed
 * or adopted any worker payload (pixels, userPtr, gpuHandle). Returns true
 * when the slot is now FREE, or false if a worker is still RUNNING it (sets
 * cancelRequested so the caller can retry once it finishes). */
static inline bool btrcAssetResidencyRelease(BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return true; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	uint32_t state = btrcAssetResidencyUnpackState_(sw);
	if (state == BTRC_ASSET_SLOT_FREE) { return true; }
	if (state == BTRC_ASSET_SLOT_QUEUED) {
		uint64_t ticket = btrcAssetResidencyUnpackTicket_(sw);
		uint32_t lane = slot->request.lane;
		if (atomic_compare_exchange_strong_explicit(&slot->stateWord, &sw, btrcAssetResidencyPack_(ticket, BTRC_ASSET_SLOT_FREE), memory_order_acq_rel, memory_order_acquire)) {
			atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
			return true;
		}
		state = btrcAssetResidencyUnpackState_(sw);
	}
	if (state == BTRC_ASSET_SLOT_RUNNING) {
		atomic_store_explicit(&slot->cancelRequested, 1u, memory_order_release);
		return false;
	}
	memset(&slot->result, 0, sizeof slot->result);
	slot->uploadedRows = 0u;
	atomic_store_explicit(&slot->cancelRequested, 0u, memory_order_relaxed);
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_FREE), memory_order_release);
	return true;
}

/* Worker thread: marks this worker parked/unparked around a sleep primitive so
 * submit returns BTRC_ASSET_SUBMIT_QUEUED_WAKE only when a wakeup is needed. */
static inline void btrcAssetResidencyWorkerPark(BtrcAssetResidencyQueue *queue) {
	if (queue == NULL) { return; }
	atomic_fetch_add_explicit(&queue->parkedWorkers, 1u, memory_order_seq_cst);
}

static inline void btrcAssetResidencyWorkerUnpark(BtrcAssetResidencyQueue *queue) {
	if (queue == NULL) { return; }
	atomic_fetch_sub_explicit(&queue->parkedWorkers, 1u, memory_order_seq_cst);
}

/* Worker thread: claims the highest-priority (lowest priority number, FIFO
 * tie-break) live QUEUED slot whose lane is in `laneMask` (0 = any lane).
 * Stale QUEUED slots (generation < current or cancelRequested) are auto-dropped
 * to CANCELLED without running the decoder. When `maxReadyWaiting > 0` and at
 * least that many READY slots already wait in `laneMask`, returns INVALID_SLOT
 * for memory backpressure. */
static inline int32_t btrcAssetResidencyClaim(BtrcAssetResidencyQueue *queue, uint32_t laneMask, uint32_t maxReadyWaiting, BtrcAssetRequest *outRequest, uint64_t *outGeneration) {
	if (queue == NULL || queue->slots == NULL) { return BTRC_ASSET_RESIDENCY_INVALID_SLOT; }
	if (maxReadyWaiting > 0u && btrcAssetResidencyCountState(queue, BTRC_ASSET_SLOT_READY, laneMask) >= maxReadyWaiting) {
		return BTRC_ASSET_RESIDENCY_INVALID_SLOT;
	}
	for (;;) {
		uint64_t current = atomic_load_explicit(&queue->generation, memory_order_acquire);
		int32_t best = BTRC_ASSET_RESIDENCY_INVALID_SLOT;
		uint64_t bestWord = 0u;
		int32_t bestPriority = 0;
		uint64_t bestSequence = UINT64_MAX;
		for (uint32_t index = 0u; index < queue->capacity; index++) {
			BtrcAssetResidencySlot *slot = &queue->slots[index];
			uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
			if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_QUEUED) { continue; }
			uint32_t lane = atomic_load_explicit(&slot->lane, memory_order_relaxed);
			if (lane >= BTRC_ASSET_RESIDENCY_MAX_LANES) { continue; }
			if (laneMask != 0u && (laneMask & (1u << lane)) == 0u) { continue; }
			uint64_t gen = atomic_load_explicit(&slot->generation, memory_order_acquire);
			uint32_t cancel = atomic_load_explicit(&slot->cancelRequested, memory_order_acquire);
			if (gen < current || cancel != 0u) {
				uint64_t ticket = btrcAssetResidencyUnpackTicket_(sw);
				if (atomic_compare_exchange_strong_explicit(&slot->stateWord, &sw, btrcAssetResidencyPack_(ticket, BTRC_ASSET_SLOT_CANCELLED), memory_order_acq_rel, memory_order_acquire)) {
					atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
				}
				continue;
			}
			int32_t priority = atomic_load_explicit(&slot->priority, memory_order_relaxed);
			uint64_t sequence = atomic_load_explicit(&slot->sequence, memory_order_relaxed);
			if (best == BTRC_ASSET_RESIDENCY_INVALID_SLOT || priority < bestPriority || (priority == bestPriority && sequence < bestSequence)) {
				best = (int32_t)index;
				bestWord = sw;
				bestPriority = priority;
				bestSequence = sequence;
			}
		}
		if (best == BTRC_ASSET_RESIDENCY_INVALID_SLOT) { return BTRC_ASSET_RESIDENCY_INVALID_SLOT; }
		BtrcAssetResidencySlot *slot = &queue->slots[best];
		uint64_t ticket = btrcAssetResidencyUnpackTicket_(bestWord);
		if (atomic_compare_exchange_strong_explicit(&slot->stateWord, &bestWord, btrcAssetResidencyPack_(ticket, BTRC_ASSET_SLOT_RUNNING), memory_order_acq_rel, memory_order_acquire)) {
			if (outRequest != NULL) { *outRequest = slot->request; }
			if (outGeneration != NULL) { *outGeneration = atomic_load_explicit(&slot->generation, memory_order_acquire); }
			return best;
		}
	}
}

/* Worker thread: true when the active RUNNING job was superseded by a newer
 * generation or explicitly cancelled, so the worker can skip remaining work
 * and finish with btrcAssetResidencyAbort. */
static inline bool btrcAssetResidencyShouldAbort(const BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return true; }
	const BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	if (atomic_load_explicit(&slot->cancelRequested, memory_order_acquire) != 0u) { return true; }
	return atomic_load_explicit(&slot->generation, memory_order_acquire) < atomic_load_explicit(&queue->generation, memory_order_acquire);
}

/* Worker thread: publishes `result` for a RUNNING slot and marks it READY. */
static inline void btrcAssetResidencyComplete(BtrcAssetResidencyQueue *queue, int32_t slotIndex, const BtrcAssetResult *result) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_RUNNING) { return; }
	if (result != NULL) {
		slot->result = *result;
	} else {
		memset(&slot->result, 0, sizeof slot->result);
	}
	if (slot->result.bytesPerPixel == 0u) { slot->result.bytesPerPixel = 4u; }
	if (slot->result.stride == 0u && slot->result.width > 0u) { slot->result.stride = slot->result.width * slot->result.bytesPerPixel; }
	if (slot->result.mipLevels == 0u) { slot->result.mipLevels = 1u; }
	uint32_t lane = slot->request.lane;
	atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_READY), memory_order_release);
}

/* Worker thread: marks a RUNNING slot FAILED with `errorCode`. */
static inline void btrcAssetResidencyFail(BtrcAssetResidencyQueue *queue, int32_t slotIndex, int32_t errorCode, double elapsedMs) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_RUNNING) { return; }
	memset(&slot->result, 0, sizeof slot->result);
	slot->result.errorCode = errorCode != 0 ? errorCode : -1;
	slot->result.elapsedMs = elapsedMs;
	uint32_t lane = slot->request.lane;
	atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_FAILED), memory_order_release);
}

/* Worker thread: finishes a RUNNING slot that bailed out due to staleness or
 * cancellation without producing a payload. */
static inline void btrcAssetResidencyAbort(BtrcAssetResidencyQueue *queue, int32_t slotIndex) {
	if (!btrcAssetResidencyValidSlot_(queue, slotIndex)) { return; }
	BtrcAssetResidencySlot *slot = &queue->slots[slotIndex];
	uint64_t sw = atomic_load_explicit(&slot->stateWord, memory_order_acquire);
	if (btrcAssetResidencyUnpackState_(sw) != BTRC_ASSET_SLOT_RUNNING) { return; }
	memset(&slot->result, 0, sizeof slot->result);
	uint32_t lane = slot->request.lane;
	atomic_fetch_sub_explicit(&queue->lanePending[lane], 1u, memory_order_acq_rel);
	atomic_store_explicit(&slot->stateWord, btrcAssetResidencyPack_(btrcAssetResidencyUnpackTicket_(sw), BTRC_ASSET_SLOT_CANCELLED), memory_order_release);
}

/* ---- Pure C11 mipmap sizing and RGBA8 box-filter halving ----------- */

static inline uint32_t btrcAssetResidencyMipLevels(uint32_t width, uint32_t height) {
	if (width == 0u || height == 0u) { return 0u; }
	uint32_t levels = 1u;
	uint32_t edge = width > height ? width : height;
	while (edge > 1u) {
		edge >>= 1u;
		levels++;
	}
	return levels;
}

static inline size_t btrcAssetResidencyMipChainBytes(uint32_t width, uint32_t height, uint32_t bytesPerPixel) {
	if (width == 0u || height == 0u || bytesPerPixel == 0u) { return 0u; }
	size_t total = 0u;
	for (;;) {
		size_t pixels = (size_t)width * (size_t)height;
		if (pixels > SIZE_MAX / (size_t)bytesPerPixel) { return 0u; }
		size_t levelBytes = pixels * (size_t)bytesPerPixel;
		if (levelBytes > SIZE_MAX - total) { return 0u; }
		total += levelBytes;
		if (width == 1u && height == 1u) { break; }
		width = width > 1u ? width >> 1u : 1u;
		height = height > 1u ? height >> 1u : 1u;
	}
	return total;
}

/* Downsamples one RGBA8 level to the next with a 2x2 box filter (clamping the
 * last row/column for odd extents). */
static inline void btrcAssetResidencyHalveRGBA8(const uint8_t *above, uint32_t width, uint32_t height, uint8_t *below, uint32_t belowWidth, uint32_t belowHeight) {
	if (above == NULL || below == NULL || width == 0u || height == 0u || belowWidth == 0u || belowHeight == 0u) { return; }
	for (uint32_t row = 0u; row < belowHeight; row++) {
		uint32_t top = row * 2u;
		uint32_t bottom = top + 1u < height ? top + 1u : top;
		for (uint32_t col = 0u; col < belowWidth; col++) {
			uint32_t left = col * 2u;
			uint32_t right = left + 1u < width ? left + 1u : left;
			const uint8_t *a = above + ((size_t)top * width + left) * 4u;
			const uint8_t *b = above + ((size_t)top * width + right) * 4u;
			const uint8_t *c = above + ((size_t)bottom * width + left) * 4u;
			const uint8_t *d = above + ((size_t)bottom * width + right) * 4u;
			uint8_t *out = below + ((size_t)row * belowWidth + col) * 4u;
			for (uint32_t ch = 0u; ch < 4u; ch++) {
				out[ch] = (uint8_t)(((uint32_t)a[ch] + (uint32_t)b[ch] + (uint32_t)c[ch] + (uint32_t)d[ch] + 2u) >> 2u);
			}
		}
	}
}

#endif
