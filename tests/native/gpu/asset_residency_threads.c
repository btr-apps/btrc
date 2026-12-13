/* Standalone C11 verification of src/stdlib/GPU/AssetResidency.h without the
 * btrc runtime:
 *
 *   unit     deterministic contract checks (ASan + UBSan)
 *   threads  4 worker threads + 1 render thread hammering submits, generation
 *            advances, cancels, backpressure, band slicing, and LRU eviction
 *            (ThreadSanitizer) */

#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "../../../src/stdlib/GPU/AssetResidency.h"

#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void fail(const char *fmt, ...) {
	va_list args;
	va_start(args, fmt);
	fprintf(stderr, "FAIL: ");
	vfprintf(stderr, fmt, args);
	fprintf(stderr, "\n");
	va_end(args);
	exit(1);
}

#define CHECK(cond, ...) do { if (!(cond)) { fail(__VA_ARGS__); } } while (0)

static void runUnit(void) {
	BtrcAssetResidencyQueue queue;
	BtrcAssetResidencySlot slots[8];
	CHECK(!btrcAssetResidencyInit(NULL, slots, 8u), "NULL queue must fail init");
	CHECK(!btrcAssetResidencyInit(&queue, NULL, 8u), "NULL slots must fail init");
	CHECK(!btrcAssetResidencyInit(&queue, slots, 0u), "0 capacity must fail init");
	CHECK(!btrcAssetResidencyInit(&queue, slots, BTRC_ASSET_RESIDENCY_MAX_SLOTS + 1u), "oversize capacity must fail init");
	CHECK(btrcAssetResidencyInit(&queue, slots, 4u), "init capacity 4");
	CHECK(btrcAssetResidencyGeneration(&queue) == 1u, "initial generation is 1");

	/* Invalid submit */
	int status = 0;
	uint64_t ticket = 0u;
	BtrcAssetRequest bad = {.key = 1u, .kind = 0u, .lane = BTRC_ASSET_RESIDENCY_MAX_LANES};
	CHECK(btrcAssetResidencySubmit(&queue, &bad, &ticket, &status) == BTRC_ASSET_RESIDENCY_INVALID_SLOT, "bad lane rejected");
	CHECK(status == BTRC_ASSET_SUBMIT_INVALID, "invalid status expected");

	/* Priority ordering + FIFO tie-break + park/wake */
	btrcAssetResidencyWorkerPark(&queue);
	BtrcAssetRequest rLow = {.key = 10u, .kind = 1u, .lane = 0u, .priority = 5};
	BtrcAssetRequest rHighA = {.key = 20u, .kind = 1u, .lane = 0u, .priority = 0};
	BtrcAssetRequest rHighB = {.key = 30u, .kind = 1u, .lane = 0u, .priority = 0};
	BtrcAssetRequest rLane1 = {.key = 40u, .kind = 2u, .lane = 1u, .priority = 0};
	int32_t sLow = btrcAssetResidencySubmit(&queue, &rLow, &ticket, &status);
	CHECK(sLow >= 0 && status == BTRC_ASSET_SUBMIT_QUEUED_WAKE && ticket == 1u, "parked worker requests wake");
	btrcAssetResidencyWorkerUnpark(&queue);
	int32_t sHighA = btrcAssetResidencySubmit(&queue, &rHighA, &ticket, &status);
	CHECK(sHighA >= 0 && status == BTRC_ASSET_SUBMIT_QUEUED && ticket == 2u, "unparked worker skips wake");
	int32_t sHighB = btrcAssetResidencySubmit(&queue, &rHighB, NULL, &status);
	int32_t sLane1 = btrcAssetResidencySubmit(&queue, &rLane1, NULL, &status);
	CHECK(sHighB >= 0 && sLane1 >= 0, "all 4 slots filled");
	CHECK(btrcAssetResidencyLanePending(&queue, 0u) == 3u && btrcAssetResidencyLanePending(&queue, 1u) == 1u, "lane pending counts");

	/* Queue is now full */
	CHECK(btrcAssetResidencySubmit(&queue, &rLow, NULL, &status) == BTRC_ASSET_RESIDENCY_INVALID_SLOT && status == BTRC_ASSET_SUBMIT_FULL, "full queue refused");

	/* Claim lane 0: must pick rHighA before rHighB before rLow */
	BtrcAssetRequest claimed = {0};
	uint64_t claimedGen = 0u;
	int32_t c0 = btrcAssetResidencyClaim(&queue, 1u << 0u, 0u, &claimed, &claimedGen);
	CHECK(c0 == sHighA && claimed.key == 20u && claimedGen == 1u, "priority 0 FIFO first");
	CHECK(!btrcAssetResidencyShouldAbort(&queue, c0), "fresh job should not abort");

	/* Complete c0 with a 5x5 RGBA8 image; test backpressure maxReadyWaiting=1 */
	uint8_t img[5 * 5 * 4];
	memset(img, 0xAB, sizeof img);
	BtrcAssetResult res = {.pixels = img, .width = 5u, .height = 5u, .bytesPerPixel = 4u, .mipLevels = 3u, .elapsedMs = 1.25};
	btrcAssetResidencyComplete(&queue, c0, &res);
	CHECK(btrcAssetResidencyLanePending(&queue, 0u) == 2u, "lane 0 pending decremented on complete");
	CHECK(btrcAssetResidencyClaim(&queue, 1u << 0u, 1u, &claimed, NULL) == BTRC_ASSET_RESIDENCY_INVALID_SLOT, "backpressure blocks claim when 1 READY waits");

	/* Poll c0, slice-upload with tiny budget (smaller than 1 row -> 1 row/step) */
	uint32_t st = 0u;
	bool stale = true;
	BtrcAssetResult polled = {0};
	CHECK(btrcAssetResidencyPoll(&queue, c0, &st, &stale, &polled), "READY slot reports finished");
	CHECK(st == BTRC_ASSET_SLOT_READY && !stale && polled.stride == 20u && polled.pixels == img, "polled metadata");
	CHECK(btrcAssetResidencyBeginUpload(&queue, c0), "beginUpload READY -> UPLOADING");
	uint32_t totalRows = 0u;
	uint32_t steps = 0u;
	BtrcAssetBand band;
	while (btrcAssetResidencyNextBand(&queue, c0, 8u, &band)) {
		CHECK(band.y == totalRows && band.rows == 1u && band.stride == 20u && band.byteOffset == (size_t)totalRows * 20u && band.byteCount == 20u, "1-row fallback band");
		totalRows += band.rows;
		steps++;
		CHECK(band.isLast == (totalRows == 5u), "isLast flag");
	}
	CHECK(totalRows == 5u && steps == 5u, "uploaded all 5 rows in 5 steps");
	CHECK(btrcAssetResidencyMarkResident(&queue, c0, 777u), "markResident");
	CHECK(btrcAssetResidencyState(&queue, c0) == BTRC_ASSET_SLOT_RESIDENT, "resident state");

	/* Frame 1: touch c0 via findKey; evictCandidate skips current-frame resident */
	btrcAssetResidencyBeginFrame(&queue);
	CHECK(btrcAssetResidencyFindKey(&queue, 20u, 1u, true) == c0, "findKey hits resident");
	CHECK(btrcAssetResidencyEvictCandidate(&queue, 0u, false) == BTRC_ASSET_RESIDENCY_INVALID_SLOT, "current-frame resident not evicted");
	btrcAssetResidencyBeginFrame(&queue);
	CHECK(btrcAssetResidencyEvictCandidate(&queue, 0u, false) == c0, "older-frame resident is LRU candidate");

	/* Advance generation: refresh sHighB so it survives, leave sLow stale */
	CHECK(btrcAssetResidencyAdvanceGeneration(&queue) == 2u, "generation advanced to 2");
	CHECK(btrcAssetResidencyFindKey(&queue, 30u, 1u, true) == sHighB, "findKey refreshes queued slot generation");
	int32_t c1 = btrcAssetResidencyClaim(&queue, 1u << 0u, 0u, &claimed, &claimedGen);
	CHECK(c1 == sHighB && claimed.key == 30u && claimedGen == 2u, "refreshed job claimed");
	/* Scan also auto-dropped stale sLow -> CANCELLED (or drops it on next scan) */
	CHECK(btrcAssetResidencyClaim(&queue, 1u << 0u, 0u, &claimed, NULL) == BTRC_ASSET_RESIDENCY_INVALID_SLOT, "no more lane 0 jobs");
	CHECK(btrcAssetResidencyState(&queue, sLow) == BTRC_ASSET_SLOT_CANCELLED, "stale queued job auto-cancelled");
	CHECK(btrcAssetResidencyLanePending(&queue, 0u) == 1u, "only c1 remains pending in lane 0");

	/* Explicit cancel on RUNNING c1 -> shouldAbort becomes true -> worker aborts -> render thread releases */
	CHECK(!btrcAssetResidencyCancel(&queue, c1), "cancel on RUNNING returns false");
	CHECK(btrcAssetResidencyShouldAbort(&queue, c1), "RUNNING slot sees cancelRequested");
	CHECK(!btrcAssetResidencyRelease(&queue, c1), "release on RUNNING returns false until worker finishes");
	btrcAssetResidencyAbort(&queue, c1);
	CHECK(btrcAssetResidencyState(&queue, c1) == BTRC_ASSET_SLOT_CANCELLED, "aborted slot is CANCELLED");
	CHECK(btrcAssetResidencyRelease(&queue, c1), "release after abort succeeds");

	/* Explicit cancel on QUEUED sLane1 -> immediately FREE */
	CHECK(btrcAssetResidencyCancel(&queue, sLane1), "cancel on QUEUED returns true");
	CHECK(btrcAssetResidencyState(&queue, sLane1) == BTRC_ASSET_SLOT_FREE && btrcAssetResidencyLanePending(&queue, 1u) == 0u, "lane 1 cancelled cleanly");
	CHECK(btrcAssetResidencyRelease(&queue, sLow) && btrcAssetResidencyRelease(&queue, c0), "release remaining slots");
	CHECK(btrcAssetResidencyPendingCount(&queue) == 0u && btrcAssetResidencyLanePending(&queue, 0u) == 0u, "queue completely idle");

	/* Mip helpers and RGBA8 halving (even 4x4 and odd 3x3) */
	CHECK(btrcAssetResidencyMipLevels(8u, 4u) == 4u && btrcAssetResidencyMipLevels(1u, 1u) == 1u && btrcAssetResidencyMipLevels(0u, 4u) == 0u, "mipLevels");
	CHECK(btrcAssetResidencyMipChainBytes(4u, 4u, 4u) == (16u + 4u + 1u) * 4u, "mipChainBytes 4x4");
	uint8_t src4[4 * 4 * 4];
	for (uint32_t i = 0u; i < 16u; i++) {
		src4[i * 4u + 0u] = (i % 4u) < 2u ? 200u : 40u;
		src4[i * 4u + 1u] = 100u;
		src4[i * 4u + 2u] = 50u;
		src4[i * 4u + 3u] = 255u;
	}
	uint8_t dst2[2 * 2 * 4];
	uint8_t dst1[4];
	btrcAssetResidencyHalveRGBA8(src4, 4u, 4u, dst2, 2u, 2u);
	CHECK(dst2[0] == 200u && dst2[4] == 40u && dst2[1] == 100u && dst2[3] == 255u, "4x4 -> 2x2 halve");
	btrcAssetResidencyHalveRGBA8(dst2, 2u, 2u, dst1, 1u, 1u);
	CHECK(dst1[0] == 120u && dst1[1] == 100u && dst1[2] == 50u && dst1[3] == 255u, "2x2 -> 1x1 halve");
	uint8_t src3[3 * 3 * 4];
	memset(src3, 80, sizeof src3);
	uint8_t dstOdd[4] = {0};
	btrcAssetResidencyHalveRGBA8(src3, 3u, 3u, dstOdd, 1u, 1u);
	CHECK(dstOdd[0] == 80u && dstOdd[1] == 80u && dstOdd[2] == 80u && dstOdd[3] == 80u, "3x3 -> 1x1 odd halve");

	printf("PASS: unit\n");
}

/* ---- Multi-threaded TSan stress test ------------------------------- */

typedef struct StressContext {
	BtrcAssetResidencyQueue queue;
	BtrcAssetResidencySlot slots[32];
	_Atomic uint32_t stop;
	_Atomic uint64_t completed;
	_Atomic uint64_t failed;
	_Atomic uint64_t aborted;
	pthread_mutex_t wakeLock;
	pthread_cond_t wakeCond;
} StressContext;

typedef struct WorkerArg {
	StressContext *ctx;
	uint32_t lane;
	uint32_t maxReady;
} WorkerArg;

static void *workerThread(void *arg) {
	WorkerArg *w = (WorkerArg *)arg;
	StressContext *ctx = w->ctx;
	uint32_t laneMask = 1u << w->lane;
	while (!atomic_load_explicit(&ctx->stop, memory_order_acquire)) {
		BtrcAssetRequest req;
		uint64_t gen = 0u;
		int32_t slot = btrcAssetResidencyClaim(&ctx->queue, laneMask, w->maxReady, &req, &gen);
		if (slot == BTRC_ASSET_RESIDENCY_INVALID_SLOT) {
			btrcAssetResidencyWorkerPark(&ctx->queue);
			slot = btrcAssetResidencyClaim(&ctx->queue, laneMask, w->maxReady, &req, &gen);
			if (slot == BTRC_ASSET_RESIDENCY_INVALID_SLOT && !atomic_load_explicit(&ctx->stop, memory_order_acquire)) {
				struct timespec ts;
				clock_gettime(CLOCK_REALTIME, &ts);
				ts.tv_nsec += 2000000L;
				if (ts.tv_nsec >= 1000000000L) { ts.tv_sec += 1; ts.tv_nsec -= 1000000000L; }
				pthread_mutex_lock(&ctx->wakeLock);
				pthread_cond_timedwait(&ctx->wakeCond, &ctx->wakeLock, &ts);
				pthread_mutex_unlock(&ctx->wakeLock);
			}
			btrcAssetResidencyWorkerUnpark(&ctx->queue);
			if (slot == BTRC_ASSET_RESIDENCY_INVALID_SLOT) { continue; }
		}
		if (btrcAssetResidencyShouldAbort(&ctx->queue, slot)) {
			btrcAssetResidencyAbort(&ctx->queue, slot);
			atomic_fetch_add_explicit(&ctx->aborted, 1u, memory_order_relaxed);
			continue;
		}
		if ((req.key % 17u) == 0u) {
			btrcAssetResidencyFail(&ctx->queue, slot, -2, 0.1);
			atomic_fetch_add_explicit(&ctx->failed, 1u, memory_order_relaxed);
			continue;
		}
		uint32_t side = 8u;
		uint8_t *pixels = (uint8_t *)malloc((size_t)side * side * 4u);
		CHECK(pixels != NULL, "worker malloc");
		memset(pixels, (int)(req.key & 0xFFu), (size_t)side * side * 4u);
		if (btrcAssetResidencyShouldAbort(&ctx->queue, slot)) {
			free(pixels);
			btrcAssetResidencyAbort(&ctx->queue, slot);
			atomic_fetch_add_explicit(&ctx->aborted, 1u, memory_order_relaxed);
			continue;
		}
		BtrcAssetResult res = {.pixels = pixels, .gpuHandle = req.key + 1u, .width = side, .height = side, .bytesPerPixel = 4u, .mipLevels = 4u, .elapsedMs = 0.2};
		btrcAssetResidencyComplete(&ctx->queue, slot, &res);
		atomic_fetch_add_explicit(&ctx->completed, 1u, memory_order_relaxed);
	}
	return NULL;
}

static void runThreads(void) {
	enum { TOTAL_JOBS = 4000, SLOTS = 32 };
	StressContext ctx;
	memset(&ctx, 0, sizeof ctx);
	CHECK(btrcAssetResidencyInit(&ctx.queue, ctx.slots, SLOTS), "stress init");
	atomic_init(&ctx.stop, 0u);
	atomic_init(&ctx.completed, 0u);
	atomic_init(&ctx.failed, 0u);
	atomic_init(&ctx.aborted, 0u);
	pthread_mutex_init(&ctx.wakeLock, NULL);
	pthread_cond_init(&ctx.wakeCond, NULL);

	pthread_t threads[4];
	WorkerArg args[4] = {
		{&ctx, 0u, 2u},
		{&ctx, 0u, 2u},
		{&ctx, 1u, 0u},
		{&ctx, 1u, 0u},
	};
	for (int i = 0; i < 4; i++) {
		CHECK(pthread_create(&threads[i], NULL, workerThread, &args[i]) == 0, "pthread_create %d", i);
	}

	uint64_t submitted = 0u;
	uint64_t uploaded = 0u;
	uint64_t reclaimed = 0u;
	while (submitted < TOTAL_JOBS) {
		btrcAssetResidencyBeginFrame(&ctx.queue);
		/* Advance generation every 25 frames to stress stale auto-drop and aborts. */
		if ((ctx.queue.frame % 25u) == 0u) {
			btrcAssetResidencyAdvanceGeneration(&ctx.queue);
		}
		/* Poll, band-upload, cancel, and reclaim slots on the render thread. */
		for (int32_t s = 0; s < SLOTS; s++) {
			uint32_t st = BTRC_ASSET_SLOT_FREE;
			bool stale = false;
			BtrcAssetResult res = {0};
			if (btrcAssetResidencyPoll(&ctx.queue, s, &st, &stale, &res)) {
				if (st == BTRC_ASSET_SLOT_READY) {
					if (stale) {
						free(res.pixels);
						CHECK(btrcAssetResidencyRelease(&ctx.queue, s), "release stale ready");
						reclaimed++;
					} else {
						CHECK(btrcAssetResidencyBeginUpload(&ctx.queue, s), "beginUpload");
						BtrcAssetBand band;
						while (btrcAssetResidencyNextBand(&ctx.queue, s, 64u, &band)) {
							const uint8_t *ptr = (const uint8_t *)res.pixels + band.byteOffset;
							CHECK(band.byteCount > 0u && ptr[0] == (uint8_t)(ctx.slots[s].request.key & 0xFFu), "band pixel check");
						}
						free(res.pixels);
						CHECK(btrcAssetResidencyMarkResident(&ctx.queue, s, res.gpuHandle), "markResident");
						uploaded++;
					}
				} else {
					CHECK(btrcAssetResidencyRelease(&ctx.queue, s), "release failed/cancelled");
					reclaimed++;
				}
			} else if (st == BTRC_ASSET_SLOT_QUEUED && stale && ((submitted + (uint64_t)s) % 3u) == 0u) {
				if (btrcAssetResidencyCancel(&ctx.queue, s)) { reclaimed++; }
			}
		}
		/* Evict old resident slots so the pool keeps cycling cleanly. */
		for (;;) {
			int32_t victim = btrcAssetResidencyEvictCandidate(&ctx.queue, 0u, false);
			if (victim == BTRC_ASSET_RESIDENCY_INVALID_SLOT) { break; }
			CHECK(btrcAssetResidencyRelease(&ctx.queue, victim), "release evicted resident");
			reclaimed++;
		}
		/* Submit a batch of new jobs across both lanes and priorities. */
		for (int burst = 0; burst < 6 && submitted < TOTAL_JOBS; burst++) {
			uint64_t key = submitted + 1u;
			BtrcAssetRequest req = {
				.key = key,
				.kind = (uint32_t)(key & 1u),
				.lane = (uint32_t)(key & 1u),
				.priority = (int32_t)(key % 3u),
				.userArg = key,
			};
			int status = 0;
			int32_t slot = btrcAssetResidencySubmit(&ctx.queue, &req, NULL, &status);
			if (slot == BTRC_ASSET_RESIDENCY_INVALID_SLOT) { break; }
			if (status == BTRC_ASSET_SUBMIT_QUEUED_WAKE) {
				pthread_mutex_lock(&ctx.wakeLock);
				pthread_cond_broadcast(&ctx.wakeCond);
				pthread_mutex_unlock(&ctx.wakeLock);
			}
			submitted++;
		}
		sched_yield();
	}

	/* Drain every remaining active slot cleanly. */
	for (;;) {
		btrcAssetResidencyBeginFrame(&ctx.queue);
		uint32_t active = 0u;
		for (int32_t s = 0; s < SLOTS; s++) {
			uint32_t st = BTRC_ASSET_SLOT_FREE;
			BtrcAssetResult res = {0};
			if (btrcAssetResidencyPoll(&ctx.queue, s, &st, NULL, &res)) {
				if (st == BTRC_ASSET_SLOT_READY) { free(res.pixels); }
				CHECK(btrcAssetResidencyRelease(&ctx.queue, s), "drain release");
				reclaimed++;
			} else if (st == BTRC_ASSET_SLOT_RESIDENT) {
				CHECK(btrcAssetResidencyRelease(&ctx.queue, s), "drain resident");
				reclaimed++;
			} else if (st != BTRC_ASSET_SLOT_FREE) {
				active++;
			}
		}
		if (active == 0u) { break; }
		pthread_mutex_lock(&ctx.wakeLock);
		pthread_cond_broadcast(&ctx.wakeCond);
		pthread_mutex_unlock(&ctx.wakeLock);
		sched_yield();
	}

	atomic_store_explicit(&ctx.stop, 1u, memory_order_release);
	pthread_mutex_lock(&ctx.wakeLock);
	pthread_cond_broadcast(&ctx.wakeCond);
	pthread_mutex_unlock(&ctx.wakeLock);
	for (int i = 0; i < 4; i++) { pthread_join(threads[i], NULL); }
	pthread_cond_destroy(&ctx.wakeCond);
	pthread_mutex_destroy(&ctx.wakeLock);

	CHECK(btrcAssetResidencyLanePending(&ctx.queue, 0u) == 0u && btrcAssetResidencyLanePending(&ctx.queue, 1u) == 0u,
		"lane pending must return to 0 (got %u, %u)",
		btrcAssetResidencyLanePending(&ctx.queue, 0u),
		btrcAssetResidencyLanePending(&ctx.queue, 1u));
	CHECK(btrcAssetResidencyPendingCount(&ctx.queue) == 0u, "pendingCount must be 0");
	CHECK(uploaded > 0u && reclaimed > 0u, "expected real uploads and reclaims");
	printf("PASS: threads (submitted=%llu uploaded=%llu completed=%llu failed=%llu aborted=%llu)\n",
		(unsigned long long)submitted,
		(unsigned long long)uploaded,
		(unsigned long long)atomic_load(&ctx.completed),
		(unsigned long long)atomic_load(&ctx.failed),
		(unsigned long long)atomic_load(&ctx.aborted));
}

int main(int argc, char **argv) {
	if (argc < 2) {
		fprintf(stderr, "usage: %s <unit|threads>\n", argv[0]);
		return 2;
	}
	if (strcmp(argv[1], "unit") == 0) {
		runUnit();
	} else if (strcmp(argv[1], "threads") == 0) {
		runThreads();
	} else {
		fprintf(stderr, "unknown mode %s\n", argv[1]);
		return 2;
	}
	return 0;
}
