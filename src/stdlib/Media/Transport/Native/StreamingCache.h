#ifndef BTRC_STREAMING_CACHE_H
#define BTRC_STREAMING_CACHE_H

/* Streaming audio on a fixed budget. One control thread registers sources,
 * publishes spans and feeds TaskScheduler. The scheduler may decode several
 * sources concurrently. Only Read, SetPlayhead and Metric run on audio
 * workers. Stop all workers before destroying the cache. */
typedef struct BtrcStreamCache *BtrcStreamCacheRef;
typedef struct BtrcStreamSource *BtrcStreamSourceRef;
typedef struct BtrcStreamGroup *BtrcStreamGroupRef;
typedef struct BtrcStreamReader *BtrcStreamReaderRef;
typedef struct BtrcStreamGroup BtrcStreamGroup;
typedef struct BtrcStreamReader BtrcStreamReader;

BtrcStreamCacheRef btrcStreamOpen(long long bytes, long long maximumBytes, int blockFrames, double seekStartShare);
void btrcStreamClose(BtrcStreamCacheRef cache);
int btrcStreamSetBudget(BtrcStreamCacheRef cache, long long bytes);

/* A decoder number belongs to the first registration of a key. Subsequent
 * registrations add a reference. Close each registration exactly once. */
BtrcStreamSourceRef btrcStreamSourceOpen(BtrcStreamCacheRef cache, const char *key, long long frames, int decoder);
int btrcStreamDecoder(BtrcStreamSourceRef source);
long long btrcStreamFrames(BtrcStreamSourceRef source);
void btrcStreamInvalidate(BtrcStreamSourceRef source);
void btrcStreamSourceClose(BtrcStreamSourceRef source);
int btrcStreamReadPcm(const char *path, long long offset, int format, int channels, int a, int b,
                      long long frame, int frames, float *left, float *right);

BtrcStreamGroupRef btrcStreamGroupOpen(BtrcStreamCacheRef cache, int rate);
void btrcStreamGroupClose(BtrcStreamGroupRef group);
int btrcStreamWindow(BtrcStreamGroupRef group, double ahead, double behind);
/* Prepare before editing. Grow under the planner gate between edits.
 * A single producer owns the pending bank from a successful Begin through
 * Commit or Cancel. Keep the group live through Begin and each source live
 * through Add. A successful Begin must always have a matching Commit or
 * Cancel before cache teardown, even if the group closed after Begin. */
int btrcStreamPrepareSpans(BtrcStreamGroupRef group, int capacity);
int btrcStreamBeginSpans(BtrcStreamGroupRef group);
void btrcStreamCancelSpans(BtrcStreamGroupRef group);
int btrcStreamAddSpan(BtrcStreamGroupRef group, BtrcStreamSourceRef source, long long songStart,
                      long long offset, long long frames, double ratio);
int btrcStreamCommitSpans(BtrcStreamGroupRef group);
int btrcStreamPin(BtrcStreamGroupRef group, long long from, long long to);
int btrcStreamCue(BtrcStreamGroupRef group, long long songFrame);
/* Publish a replaceable seek hint without taking the planner gate. Keep
 * the group live during publication. An empty range withdraws the hint. */
int btrcStreamRequestPrefetch(BtrcStreamGroupRef group, long long from, long long to);
int btrcStreamPrefetch(BtrcStreamGroupRef group, long long from, long long to);
BtrcStreamReaderRef btrcStreamReaderOpen(BtrcStreamGroupRef group, BtrcStreamSourceRef source);
void btrcStreamReaderClose(BtrcStreamReaderRef reader);

/* A callback publishes its playhead once before all reads. Complete all reads
 * before publishing the next playhead. A closed handle reads silence until
 * retirement, two playhead publications later. Read returns the length of
 * the resident prefix and clears the entire suffix after the first miss. */
long long btrcStreamScale(long long frame, int fromRate, int toRate, int roundUp, float *fraction);
void btrcStreamSetPlayhead(BtrcStreamGroupRef group, long long songFrame, double velocity);
int btrcStreamRead(BtrcStreamReaderRef reader, long long frame, float *dstL, float *dstR, int frames);
/* Sparse reads skip gaps and count only missing in-source frames. */
int btrcStreamReadRange(BtrcStreamReaderRef reader, long long frame, float *dstL, float *dstR, int frames);
unsigned long long btrcStreamReaderVersion(BtrcStreamReaderRef reader);
enum {
    BTRC_STREAM_READS, BTRC_STREAM_MISSES, BTRC_STREAM_RESIDENT, BTRC_STREAM_PINNED,
    BTRC_STREAM_LEAD, BTRC_STREAM_ERRORS, BTRC_STREAM_BUDGET, BTRC_STREAM_TOTAL,
    BTRC_STREAM_DECODED, BTRC_STREAM_SEEK_STARTS, BTRC_STREAM_CAN_EDIT, BTRC_STREAM_METRICS
};
long long btrcStreamMetric(BtrcStreamGroupRef group, int metric);

/* One pass acquires up to 'limit' new block leases. For each returned slot
 * submit a TASK_IO job, then call Complete once on poll, including cancelled
 * jobs. Rescore pending jobs on every pass. A negative deadline means drop.
 * Job views are stable until Complete. The assigned worker must fill both
 * channels for JobFrames frames before reporting success. Unwritten samples
 * may be uncommitted or contain a previous block. */
int btrcStreamPlan(BtrcStreamCacheRef cache, int limit);
int btrcStreamSlot(BtrcStreamCacheRef cache, int index);
long long btrcStreamDeadline(BtrcStreamCacheRef cache, int slot);
int btrcStreamJobDecoder(BtrcStreamCacheRef cache, int slot);
long long btrcStreamJobStart(BtrcStreamCacheRef cache, int slot);
int btrcStreamJobFrames(BtrcStreamCacheRef cache, int slot);
float *btrcStreamJobChannel(BtrcStreamCacheRef cache, int slot, int channel);
void btrcStreamComplete(BtrcStreamCacheRef cache, int slot, int written);

#endif
