/* The control thread reduces all groups to one set of source-block leases.
 * TaskScheduler owns the queue, deadlines, cancellation and worker threads. */
#include "StreamState.h"

#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static int grow(void **items, int *capacity, int count, size_t size) {
    if (count < *capacity) { return 1; }
    if (*capacity > INT_MAX / 2) { return 0; }
    int next = *capacity ? *capacity * 2 : 16;
    if ((size_t)next > SIZE_MAX / size) { return 0; }
    void *larger = realloc(*items, (size_t)next * size);
    if (!larger) { return 0; }
    *items = larger;
    *capacity = next;
    return 1;
}

int btrcStreamWindow(BtrcStreamGroupRef group, double ahead, double behind) {
    if (!group || group->closed || !isfinite(ahead) || !isfinite(behind) || ahead < 0 || behind < 0) { return 0; }
    group->ahead = ahead;
    group->behind = behind;
    return 1;
}

static StreamSpan *allocateBank(int capacity) {
    size_t bytes = (size_t)capacity * sizeof(StreamSpan);
    StreamSpan *bank = malloc(bytes);
    if (bank) {
        /* Fault in both banks on the control thread, before the first edit. */
        for (size_t i = 0; i <= (bytes - 1) / 4096; i++) { ((volatile unsigned char *)bank)[i * 4096] = 0; }
    }
    return bank;
}

int btrcStreamPrepareSpans(BtrcStreamGroupRef group, int capacity) {
    if (!group || group->closed || capacity <= 0 || (size_t)capacity > SIZE_MAX / sizeof(StreamSpan)) { return 0; }
    if (!group->prepared && (group->spans || group->pending)) { return 0; }
    if (!btrcStreamAdoptSpans(group)) { return 0; }
    int idle = SPANS_IDLE;
    if (!atomic_compare_exchange_strong_explicit(&group->edit, &idle, SPANS_RESIZING,
            memory_order_acquire, memory_order_relaxed)) { return 0; }
    if (capacity <= group->capacity) {
        atomic_store_explicit(&group->edit, SPANS_IDLE, memory_order_release);
        return 1;
    }
    StreamSpan *active = allocateBank(capacity);
    StreamSpan *pending = allocateBank(capacity);
    if (!active || !pending) {
        free(active);
        free(pending);
        atomic_store_explicit(&group->edit, SPANS_IDLE, memory_order_release);
        return 0;
    }
    if (group->count) { memcpy(active, group->spans, (size_t)group->count * sizeof *active); }
    free(group->spans);
    free(group->pending);
    group->spans = active;
    group->pending = pending;
    group->pendingCapacity = group->capacity = capacity;
    if (!group->prepared) { group->prepared = 1; }
    atomic_store_explicit(&group->edit, SPANS_IDLE, memory_order_release);
    return 1;
}

int btrcStreamBeginSpans(BtrcStreamGroupRef group) {
    if (!group || group->closed) { return 0; }
    int idle = SPANS_IDLE;
    if (group->prepared && !atomic_compare_exchange_strong_explicit(&group->edit, &idle, SPANS_WRITING,
            memory_order_acquire, memory_order_relaxed)) { return 0; }
    group->pendingCount = 0;
    group->failed = 0;
    return 1;
}

void btrcStreamCancelSpans(BtrcStreamGroupRef group) {
    if (!group) { return; }
    if (!group->prepared) { group->failed = 1; return; }
    if (atomic_load_explicit(&group->edit, memory_order_relaxed) == SPANS_WRITING) {
        atomic_store_explicit(&group->edit, SPANS_CANCELLED, memory_order_release);
    }
}

int btrcStreamAddSpan(BtrcStreamGroupRef group, BtrcStreamSourceRef source, long long songStart,
                      long long offset, long long frames, double ratio) {
    if (!group || group->closed ||
        (group->prepared && atomic_load_explicit(&group->edit, memory_order_relaxed) != SPANS_WRITING) ||
        group->failed) { return 0; }
    void *pending = group->pending;
    if (!source || source->cache != group->cache || !source->identity || songStart < 0 || frames <= 0 ||
        frames > LLONG_MAX - songStart || offset < 0 || offset >= source->frames || !isfinite(ratio) || ratio <= 0 ||
        (group->prepared ? group->pendingCount == group->pendingCapacity :
         !grow(&pending, &group->pendingCapacity, group->pendingCount, sizeof(StreamSpan)))) {
        group->failed = 1;
        return 0;
    }
    /* The registration stays alive through Add. From here on, even closing
     * the last registration cannot reclaim a source in the pending bank. */
    if (group->prepared) { atomic_fetch_add_explicit(&source->staged, 1, memory_order_relaxed); }
    group->pending = pending;
    group->pending[group->pendingCount++] = (StreamSpan){source, songStart, songStart + frames, 0, offset, ratio};
    return 1;
}

static int byStart(const void *left, const void *right) {
    const StreamSpan *a = left;
    const StreamSpan *b = right;
    if (a->start != b->start) { return a->start < b->start ? -1 : 1; }
    return (a->end > b->end) - (a->end < b->end);
}

static void installSpans(BtrcStreamGroupRef group) {
    if (group->pendingCount > 1) { qsort(group->pending, (size_t)group->pendingCount, sizeof(StreamSpan), byStart); }
    long long furthest = 0;
    for (int i = 0; i < group->pendingCount; i++) {
        StreamSpan *span = &group->pending[i];
        if (span->end > furthest) { furthest = span->end; }
        span->furthestEnd = furthest;
    }
    StreamSpan *old = group->spans;
    int capacity = group->capacity;
    group->spans = group->pending;
    group->count = group->pendingCount;
    group->capacity = group->pendingCapacity;
    group->pending = old;
    group->pendingCapacity = capacity;
    group->pendingCount = 0;
}

int btrcStreamCommitSpans(BtrcStreamGroupRef group) {
    if (!group) { return 0; }
    if (group->prepared) {
        if (atomic_load_explicit(&group->edit, memory_order_relaxed) != SPANS_WRITING) { return 0; }
        int valid = !group->failed && !group->closed;
        atomic_store_explicit(&group->edit, valid ? SPANS_READY : SPANS_CANCELLED, memory_order_release);
        return valid;
    }
    if (group->closed || group->failed) { return 0; }
    installSpans(group);
    return 1;
}

/* Only the coordinator sorts, indexes and releases staged leases. A stale
 * source rejects the entire edit, including any otherwise valid spans. */
int btrcStreamAdoptSpans(BtrcStreamGroupRef group) {
    if (!group->prepared) { return 1; }
    int state = atomic_load_explicit(&group->edit, memory_order_acquire);
    if (state == SPANS_WRITING || state == SPANS_RESIZING) { return 0; }
    if (state == SPANS_IDLE) { return 1; }
    int valid = state == SPANS_READY && !group->closed;
    for (int i = 0; i < group->pendingCount; i++) {
        BtrcStreamSourceRef source = group->pending[i].source;
        if (!source->references) { valid = 0; }
        atomic_fetch_sub_explicit(&source->staged, 1, memory_order_relaxed);
    }
    if (valid) { installSpans(group); }
    group->pendingCount = 0;
    atomic_store_explicit(&group->edit, SPANS_IDLE, memory_order_release);
    return 1;
}

int btrcStreamPin(BtrcStreamGroupRef group, long long from, long long to) {
    if (!group || atomic_load_explicit(&group->closed, memory_order_acquire) || from < 0 || to < from) { return 0; }
    atomic_fetch_add_explicit(&group->loopPublication, 1, memory_order_relaxed);
    atomic_store_explicit(&group->loopStart, from, memory_order_release);
    atomic_store_explicit(&group->loopEnd, to, memory_order_release);
    atomic_fetch_add_explicit(&group->loopPublication, 1, memory_order_release);
    return 1;
}

int btrcStreamCue(BtrcStreamGroupRef group, long long songFrame) {
    if (!group || group->closed || songFrame < 0 || songFrame == LLONG_MAX) { return 0; }
    void *cues = group->cues;
    if (!grow(&cues, &group->cueCapacity, group->cueCount, sizeof(long long))) { return 0; }
    group->cues = cues;
    group->cues[group->cueCount++] = songFrame;
    return 1;
}

static int firstOverlap(BtrcStreamGroupRef group, long long from) {
    int lo = 0, hi = group->count;
    while (lo < hi) {
        int mid = lo + (hi - lo) / 2;
        if (group->spans[mid].furthestEnd <= from) { lo = mid + 1; }
        else { hi = mid; }
    }
    return lo;
}

static long long frameAt(const StreamSpan *span, long long frame) {
    long long local = frame - span->start;
    if (span->ratio == 1.0) {
        /* Keep the final frame of a block exact above 2^53. Rounding up
         * would schedule the following block or skip a source at EOF. */
        if (local >= span->source->frames - span->offset) { return span->source->frames; }
        return span->offset + local;
    }
    double offset = (double)local * span->ratio;
    if (offset >= (double)(span->source->frames - span->offset)) { return span->source->frames; }
    return span->offset + (long long)offset;
}

/* The mixer reads both linear interpolation taps, even when the fraction
 * is zero. At EOF both refer to the last sample. A unit-rate span is an
 * exact copy, including above the integer precision of double. */
static long long lastTap(const StreamSpan *span, long long first) {
    long long end = span->source->frames - 1;
    return first >= end ? end : first + (span->ratio != 1.0);
}

/* The caller already tested overlap. Use one inclusive block interval for
 * readiness, reservations and telemetry, including fractional trim spans. */
static int blockRange(const StreamSpan *span, long long from, long long to, int frames,
                      long long *lo, long long *hi) {
    long long first = frameAt(span, from > span->start ? from : span->start);
    if (first >= span->source->frames) { return 0; }
    long long last = frameAt(span, (to < span->end ? to : span->end) - 1);
    *lo = first / frames;
    *hi = lastTap(span, last) / frames;
    return 1;
}

/* A single attempt reserves the publication. The planner never waits
 * for a publisher, and the callback remains the sole playhead writer. */
int btrcStreamRequestPrefetch(BtrcStreamGroupRef group, long long from, long long to) {
    if (!group || group->closed || from < 0 || to < from) { return 0; }
    uint64_t generation = atomic_load_explicit(&group->requestGeneration, memory_order_relaxed);
    if ((generation & 1) || !atomic_compare_exchange_strong_explicit(&group->requestGeneration,
            &generation, generation + 1, memory_order_acquire, memory_order_relaxed)) { return 0; }
    long long position = atomic_load_explicit(&group->playhead, memory_order_acquire);
    atomic_store_explicit(&group->requestStart, from, memory_order_release);
    atomic_store_explicit(&group->requestEnd, to, memory_order_release);
    atomic_store_explicit(&group->requestPosition, position, memory_order_release);
    atomic_store_explicit(&group->requestGeneration, generation + 2, memory_order_release);
    return 1;
}

static int rangeReady(BtrcStreamGroupRef group, long long from, long long to) {
    if (to == from) { return 1; }
    for (int i = firstOverlap(group, from); i < group->count; i++) {
        StreamSpan *span = &group->spans[i];
        if (span->start >= to) { break; }
        if (span->end <= from) { continue; }
        long long lo, hi;
        if (!blockRange(span, from, to, group->cache->frames, &lo, &hi)) { continue; }
        for (long long index = lo; index <= hi; index++) {
            int slot = btrcStreamLookup(span->source, index);
            if (slot < 0 || group->cache->slots[slot].loading) { return 0; }
        }
    }
    return 1;
}

int btrcStreamPrefetch(BtrcStreamGroupRef group, long long from, long long to) {
    if (!group || group->closed || from < 0 || to < from) { return -1; }
    btrcStreamAdoptSpans(group);
    group->prefetchStart = from;
    group->prefetchEnd = to;
    return rangeReady(group, from, to);
}

/* Consume each generation once. Publishing a new hint cannot race a
 * planner-side clear, including when the two ranges are identical. */
static void adoptRequest(BtrcStreamGroupRef group) {
    uint64_t generation = atomic_load_explicit(&group->requestGeneration, memory_order_acquire);
    if (generation == group->observedRequest || (generation & 1)) { return; }
    long long from = atomic_load_explicit(&group->requestStart, memory_order_acquire);
    long long to = atomic_load_explicit(&group->requestEnd, memory_order_acquire);
    long long position = atomic_load_explicit(&group->requestPosition, memory_order_acquire);
    if (generation != atomic_load_explicit(&group->requestGeneration, memory_order_acquire)) { return; }
    group->observedRequest = generation;
    group->hintStart = from;
    group->hintEnd = to;
    group->hintPosition = position;
}

static void retireRequest(BtrcStreamGroupRef group) {
    long long from = group->hintStart, to = group->hintEnd;
    if (from == to) { return; }
    /* A backward seek can be requested while the callback is still beyond
     * the target. Only a crossing since publication retires a missing page. */
    long long previous = group->hintPosition;
    long long position = atomic_load_explicit(&group->playhead, memory_order_acquire);
    group->hintPosition = position;
    if ((previous < to && position >= to) || (previous >= from && position < from) ||
        rangeReady(group, from, to)) { group->hintEnd = from; }
}

static long long distanceTo(const StreamSpan *span, BtrcStreamGroupRef group, long long index) {
    long long first = index * group->cache->frames;
    /* Forward interpolation touches a block from the preceding sample. */
    if (first && group->speed >= 0 && span->ratio != 1.0) { first--; }
    double at = (double)(first - span->offset) / span->ratio;
    if (group->speed < 0) { at += (double)group->cache->frames / span->ratio; }
    long long length = span->end - span->start;
    long long offset = !(at > 0) ? 0 : (at >= (double)length ? length : (long long)at);
    long long distance = span->start + offset - group->position;
    return group->speed < 0 ? -distance : distance;
}

enum { STREAM_SEEK_HINT = 3 };

typedef struct StreamPass {
    int limit;
    int pins;
    int full;
    int mark;
} StreamPass;

/* Distance behind the playhead is less urgent than the read-ahead horizon.
 * Deadlines here are offsets in nanoseconds from the same planning pass. */
static long long deadline(BtrcStreamGroupRef group, long long distance) {
    if (distance <= 0) { return distance == 0 ? 0 : LLONG_MAX / 2; }
    if (group->speed == 0) { return LLONG_MAX / 2; }
    double ns = (double)distance * 1e9 / (fabs(group->speed) * group->rate);
    return ns < (double)(LLONG_MAX / 2) ? (long long)ns : LLONG_MAX / 2;
}

static int want(StreamPass *pass, BtrcStreamGroupRef group, BtrcStreamSourceRef source,
                long long index, long long due, int pin) {
    BtrcStreamCacheRef cache = group->cache;
    int slot = btrcStreamLookup(source, index);
    if (pass->mark) {
        if (slot >= 0) { cache->slots[slot].window = cache->pass; }
        if (pin == 1) { pass->pins--; }
        return 1;
    }
    if (slot < 0) {
        if (pass->full || cache->jobCount >= pass->limit) { return 0; }
        slot = btrcStreamReserve(group, source, index);
        if (slot < 0) { pass->full = 1; return 0; }
    }
    StreamBlock *block = &cache->slots[slot];
    if (block->wanted != cache->pass || due < block->deadline) { block->deadline = due; }
    if (block->wanted != cache->pass) { btrcStreamTouch(cache, slot); }
    block->wanted = cache->pass;
    if (pin && block->pinned != cache->pass) {
        block->pinned = cache->pass;
        if (pin == 1) { pass->pins--; }
    }
    if (pin == 1 && block->seek != cache->counted) {
        block->seek = cache->counted;
        if (!block->loading) { group->seekCount++; }
    }
    return 1;
}

/* A pass intersects the requested interval with each matching span. An
 * enormous file or a loop longer than the cache cannot grow the work list. */
static void visit(StreamPass *pass, BtrcStreamGroupRef group, long long from, long long to, int pin) {
    if (to <= from) { return; }
    int frames = group->cache->frames;
    for (int i = firstOverlap(group, from); i < group->count; i++) {
        const StreamSpan *span = &group->spans[i];
        if (span->start >= to) { break; }
        if (span->end <= from) { continue; }
        long long lo, hi;
        if (!blockRange(span, from, to, frames, &lo, &hi)) { continue; }
        int reverse = group->speed < 0;
        long long index = reverse ? hi : lo;
        int visited = 0;
        for (;;) {
            if (pass->mark && visited++ >= group->cache->budget) { break; }
            int immediate = pin == STREAM_SEEK_HINT || (from == group->position && to - from == 1);
            long long due = immediate ? 0 : deadline(group, distanceTo(span, group, index));
            if (!want(pass, group, span->source, index, due, pin)) { break; }
            if (index == (reverse ? lo : hi)) { break; }
            index += reverse ? -1 : 1;
        }
    }
}

static void seekStarts(StreamPass *pass, BtrcStreamGroupRef group) {
    int lo = 0, hi = group->count;
    while (lo < hi) {
        int mid = lo + (hi - lo) / 2;
        if (group->spans[mid].start < group->position) { lo = mid + 1; }
        else { hi = mid; }
    }
    int before = lo - 1, after = lo;
    while (pass->pins > 0 && (before >= 0 || after < group->count)) {
        int left = after == group->count || (before >= 0 &&
            group->position - group->spans[before].start <= group->spans[after].start - group->position);
        StreamSpan *span = &group->spans[left ? before-- : after++];
        long long first = span->offset / group->cache->frames;
        if (!want(pass, group, span->source, first, LLONG_MAX / 3, 1)) { break; }
        long long last = lastTap(span, span->offset) / group->cache->frames;
        if (last != first && pass->pins > 0 && !want(pass, group, span->source, last, LLONG_MAX / 3, 1)) { break; }
    }
}

static long long extent(double frames) {
    if (!(frames > 0)) { return 0; }
    return frames >= (double)LLONG_MAX ? LLONG_MAX : (long long)frames;
}

static void snapshot(BtrcStreamGroupRef group) {
    unsigned loopPublication = atomic_load_explicit(&group->loopPublication, memory_order_acquire);
    if (!(loopPublication & 1u)) {
        long long pinnedStart = atomic_load_explicit(&group->loopStart, memory_order_acquire);
        long long pinnedEnd = atomic_load_explicit(&group->loopEnd, memory_order_acquire);
        if (loopPublication == atomic_load_explicit(&group->loopPublication, memory_order_acquire)) {
            group->pinnedStart = pinnedStart;
            group->pinnedEnd = pinnedEnd;
        }
    }
    unsigned publication = atomic_load_explicit(&group->publication, memory_order_acquire);
    if (publication & 1u) { return; }
    long long position = atomic_load_explicit(&group->playhead, memory_order_acquire);
    double speed = atomic_load_explicit(&group->velocity, memory_order_acquire);
    if (publication != atomic_load_explicit(&group->publication, memory_order_acquire)) { return; }
    if (position == LLONG_MAX) { position--; }
    group->position = position;
    group->speed = speed;
    long long ahead = extent(group->ahead * group->rate * fabs(speed));
    long long behind = extent(group->behind * group->rate);
    long long before = speed < 0 ? ahead : behind;
    long long after = speed < 0 ? behind : ahead;
    if (!after) { after = 1; }
    group->start = before > position ? 0 : position - before;
    group->end = after > LLONG_MAX - position ? LLONG_MAX : position + after;
}

static void measure(BtrcStreamGroupRef group) {
    BtrcStreamCacheRef cache = group->cache;
    uint64_t tag = ++cache->counted;
    int resident = 0, pinned = 0;
    long long lead = group->speed < 0 ? group->position - group->start : group->end - group->position;
    for (int i = firstOverlap(group, group->start); i < group->count; i++) {
        StreamSpan *span = &group->spans[i];
        if (span->start >= group->end) { break; }
        if (span->end <= group->start) { continue; }
        long long lo, hi;
        if (!blockRange(span, group->start, group->end, cache->frames, &lo, &hi)) { continue; }
        int active = group->position >= span->start && group->position < span->end;
        long long sample = active ? frameAt(span, group->position) : -1;
        if (sample >= span->source->frames) { active = 0; }
        long long at = active ? sample / cache->frames : -1;
        long long right = active ? lastTap(span, sample) / cache->frames : -1;
        int reverse = group->speed < 0;
        long long index = reverse ? hi : lo;
        for (;;) {
            int slot = btrcStreamLookup(span->source, index);
            if (slot >= 0 && !cache->slots[slot].loading) {
                StreamBlock *block = &cache->slots[slot];
                if (block->counted != tag) {
                    block->counted = tag;
                    resident++;
                    if (block->pinned == cache->pass) { pinned++; }
                }
            } else {
                long long distance = index == at || index == right ? 0 : distanceTo(span, group, index);
                if (distance >= 0 && distance < lead) { lead = distance; }
                if (distance >= 0) { break; }
                /* Skip an arbitrarily long, missing tail behind the playhead. */
                if (!active) { break; }
                if (!reverse && index < at) { index = at; continue; }
                if (reverse && index > right) { index = right; continue; }
                break;
            }
            if (index == (reverse ? lo : hi)) { break; }
            index += reverse ? -1 : 1;
        }
    }
    atomic_store_explicit(&group->metrics[BTRC_STREAM_RESIDENT], resident, memory_order_relaxed);
    atomic_store_explicit(&group->metrics[BTRC_STREAM_PINNED], pinned, memory_order_relaxed);
    atomic_store_explicit(&group->metrics[BTRC_STREAM_LEAD], lead, memory_order_relaxed);
}

int btrcStreamPlan(BtrcStreamCacheRef cache, int limit) {
    if (!cache || limit < 0) { return 0; }
    btrcStreamCollect(cache);
    cache->jobCount = 0;
    cache->pass++;
    int pins = (int)(cache->budget * cache->share);
    StreamPass mark = {0, pins, 0, 1};
    StreamPass pass = {limit < STREAM_MAX_TASKS ? limit : STREAM_MAX_TASKS, pins, 0, 0};
    /* Protect existing window blocks before reserving new ones. Otherwise
     * moving a single cue can evict a neighbor, then that neighbor's next
     * block, and so on through the entire ring. */
    for (BtrcStreamGroupRef g = cache->groups; g; g = g->next) {
        if (g->closed) { continue; }
        adoptRequest(g);
        btrcStreamAdoptSpans(g);
        snapshot(g);
        retireRequest(g);
        visit(&mark, g, g->hintStart, g->hintEnd, STREAM_SEEK_HINT);
        visit(&mark, g, g->start, g->end, 0);
        visit(&mark, g, g->prefetchStart, g->prefetchEnd, 2);
        visit(&mark, g, g->pinnedStart, g->pinnedEnd, 2);
        for (int i = 0; i < g->cueCount; i++) { visit(&mark, g, g->cues[i], g->cues[i] + 1, 2); }
        seekStarts(&mark, g);
    }
    for (BtrcStreamGroupRef g = cache->groups; g; g = g->next) {
        if (g->closed) { continue; }
        visit(&pass, g, g->position, g->position + 1, 0);
    }
    for (BtrcStreamGroupRef g = cache->groups; g; g = g->next) {
        if (g->closed) { continue; }
        visit(&pass, g, g->hintStart, g->hintEnd, STREAM_SEEK_HINT);
        visit(&pass, g, g->prefetchStart, g->prefetchEnd, 2);
        visit(&pass, g, g->pinnedStart, g->pinnedEnd, 2);
        for (int i = 0; i < g->cueCount; i++) { visit(&pass, g, g->cues[i], g->cues[i] + 1, 2); }
        cache->counted++;
        g->seekCount = 0;
        seekStarts(&pass, g);
        atomic_store_explicit(&g->metrics[BTRC_STREAM_SEEK_STARTS], g->seekCount, memory_order_relaxed);
    }
    for (int scale = 4; scale >= 1; scale /= 4) {
        for (BtrcStreamGroupRef g = cache->groups; g; g = g->next) {
            if (g->closed) { continue; }
            if (g->speed < 0) { visit(&pass, g, g->position - (g->position - g->start) / scale, g->position + 1, 0); }
            else { visit(&pass, g, g->position, g->position + (g->end - g->position) / scale, 0); }
        }
    }
    for (BtrcStreamGroupRef g = cache->groups; g; g = g->next) {
        if (g->closed) { continue; }
        if (g->speed < 0) { visit(&pass, g, g->position + 1, g->end, 0); }
        else { visit(&pass, g, g->start, g->position, 0); }
        measure(g);
    }
    return cache->jobCount;
}
