#ifndef BTRC_STREAM_STATE_H
#define BTRC_STREAM_STATE_H

#include "StreamingCache.h"

#include <stdatomic.h>
#include <stdint.h>

#define STREAM_CHUNK 32
#define STREAM_WRITER (1u << 31)
#define STREAM_MAX_TASKS 8192

enum { SPANS_IDLE, SPANS_WRITING, SPANS_READY, SPANS_CANCELLED, SPANS_RESIZING };

/* The hash index contains only budgeted slots. A multi-hour source has no
 * per-frame or per-block table of its own. Readers never chase more than
 * STREAM_PROBES links, even during a concurrent unlink and reuse. */
#define STREAM_PROBES 16
typedef struct StreamBlock {
    _Atomic int next;
    _Atomic uint64_t identity;
    _Atomic long long index;
    _Atomic unsigned claims;
    float *left;
    float *right;
    /* The rest belongs to the control thread. */
    int older;
    int newer;
    int loading;
    int decoder;
    int frames;
    long long start;
    long long deadline;
    uint64_t window;
    uint64_t wanted;
    uint64_t pinned;
    uint64_t seek;
    uint64_t counted;
    BtrcStreamSourceRef source;
    BtrcStreamGroupRef owner;
} StreamBlock;

typedef struct StreamSpan {
    BtrcStreamSourceRef source;
    long long start;
    long long end;
    long long furthestEnd;
    long long offset;
    double ratio;
} StreamSpan;

struct BtrcStreamCache {
    int frames;
    int maximum;
    long long maximumBytes;
    int allocated;
    double share;
    _Atomic int budget;
    _Atomic int resident;
    _Atomic int current;
    int stale;
    int sweep;
    int loading;
    int freeHead;
    int oldest;
    int newest;
    int buckets;
    _Atomic int *heads;
    StreamBlock *slots;
    int *jobs;
    int jobCount;
    int retiring;
    uint64_t serial;
    uint64_t pass;
    uint64_t counted;
    BtrcStreamSourceRef sources;
    BtrcStreamGroupRef groups;
};

struct BtrcStreamSource {
    BtrcStreamCacheRef cache;
    BtrcStreamSourceRef next;
    char *key;
    long long frames;
    int decoder;
    int references;
    int readers;
    int loading;
    int resident;
    int stale;
    _Atomic unsigned staged;
    _Atomic uint64_t identity;
};

struct BtrcStreamReader {
    BtrcStreamReaderRef next;
    BtrcStreamGroupRef group;
    BtrcStreamSourceRef source;
    _Atomic int closed;
    uint64_t retired;
};

struct BtrcStreamGroup {
    BtrcStreamGroupRef next;
    BtrcStreamCacheRef cache;
    BtrcStreamReaderRef readers;
    int rate;
    double ahead;
    double behind;
    StreamSpan *spans;
    StreamSpan *pending;
    int count;
    int pendingCount;
    int capacity;
    int pendingCapacity;
    int failed;
    int prepared;
    int seekCount;
    _Atomic int edit;
    _Atomic unsigned loopPublication;
    _Atomic long long loopStart;
    _Atomic long long loopEnd;
    /* Only the planner changes the active hint. A publisher can replace
     * the request while the previous one is being scheduled or retired. */
    _Atomic uint64_t requestGeneration;
    _Atomic long long requestStart;
    _Atomic long long requestEnd;
    _Atomic long long requestPosition;
    uint64_t observedRequest;
    long long hintStart;
    long long hintEnd;
    long long hintPosition;
    long long prefetchStart;
    long long prefetchEnd;
    long long *cues;
    int cueCount;
    int cueCapacity;
    _Atomic int closed;
    _Atomic uint64_t epoch;
    _Atomic unsigned publication;
    uint64_t retired;
    _Atomic long long playhead;
    _Atomic double velocity;
    _Atomic long long metrics[BTRC_STREAM_METRICS];
    /* Snapshot for the current pass. */
    long long position;
    double speed;
    long long start;
    long long end;
    long long pinnedStart;
    long long pinnedEnd;
    int loading;
};

void btrcStreamCollect(BtrcStreamCacheRef cache);
int btrcStreamAdoptSpans(BtrcStreamGroupRef group);
int btrcStreamLookup(BtrcStreamSourceRef source, long long index);
int btrcStreamReserve(BtrcStreamGroupRef group, BtrcStreamSourceRef source, long long index);
void btrcStreamTouch(BtrcStreamCacheRef cache, int slot);

#endif
