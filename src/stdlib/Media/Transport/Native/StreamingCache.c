/* One producer manages the block index and LRU. A slot's high claim bit
 * excludes readers while its samples change. Unlike a seqlock over ordinary
 * floats, no C11 data race is possible when eviction overlaps a memcpy.
 * A reader makes a single claim and never retries or waits for a writer. */
#include "StreamState.h"

#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static int bucket(BtrcStreamCacheRef cache, uint64_t identity, long long index) {
    uint64_t key = identity * UINT64_C(0x9e3779b97f4a7c15) + (uint64_t)index;
    key = (key ^ (key >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    key = (key ^ (key >> 27)) * UINT64_C(0x94d049bb133111eb);
    return (int)((key ^ (key >> 31)) & (uint64_t)(cache->buckets - 1));
}

static int lookup(BtrcStreamCacheRef cache, uint64_t identity, long long index) {
    int slot = atomic_load_explicit(&cache->heads[bucket(cache, identity, index)], memory_order_acquire);
    for (int probe = 0; slot >= 0 && probe < STREAM_PROBES; probe++) {
        StreamBlock *block = &cache->slots[slot];
        if (atomic_load_explicit(&block->identity, memory_order_relaxed) == identity &&
            atomic_load_explicit(&block->index, memory_order_relaxed) == index) { return slot; }
        slot = atomic_load_explicit(&block->next, memory_order_acquire);
    }
    return -1;
}

int btrcStreamLookup(BtrcStreamSourceRef source, long long index) {
    return lookup(source->cache, atomic_load_explicit(&source->identity, memory_order_relaxed), index);
}

static void removeFromLru(BtrcStreamCacheRef cache, StreamBlock *block) {
    if (block->older < 0) { cache->oldest = block->newer; }
    else { cache->slots[block->older].newer = block->newer; }
    if (block->newer < 0) { cache->newest = block->older; }
    else { cache->slots[block->newer].older = block->older; }
}

static void appendToLru(BtrcStreamCacheRef cache, int slot) {
    StreamBlock *block = &cache->slots[slot];
    block->older = cache->newest;
    block->newer = -1;
    if (cache->newest < 0) { cache->oldest = slot; }
    else { cache->slots[cache->newest].newer = slot; }
    cache->newest = slot;
}

void btrcStreamTouch(BtrcStreamCacheRef cache, int slot) {
    if (cache->newest == slot || cache->slots[slot].loading) { return; }
    removeFromLru(cache, &cache->slots[slot]);
    appendToLru(cache, slot);
}

/* An unlinked slot may still have readers. Allocation skips it until the
 * last reader releases its claim. Its chunk stays put until cache close. */
static void unmap(BtrcStreamCacheRef cache, int slot) {
    StreamBlock *block = &cache->slots[slot];
    _Atomic int *link = &cache->heads[bucket(cache, block->identity, block->index)];
    while (*link != slot) { link = &cache->slots[*link].next; }
    atomic_store_explicit(link, block->next, memory_order_release);
    uint64_t identity = atomic_exchange_explicit(&block->identity, 0, memory_order_release);
    if (block->loading) {
        block->loading = 0;
        atomic_fetch_and_explicit(&block->claims, ~STREAM_WRITER, memory_order_release);
    } else {
        if (block->source->identity == identity) {
            block->source->resident--;
            atomic_fetch_sub_explicit(&cache->current, 1, memory_order_relaxed);
        } else {
            block->source->stale--;
            cache->stale--;
        }
        removeFromLru(cache, block);
        atomic_fetch_sub_explicit(&cache->resident, 1, memory_order_relaxed);
    }
    block->older = cache->freeHead;
    cache->freeHead = slot;
}

static int evict(BtrcStreamCacheRef cache, int shrink) {
    int pinned = -1;
    int distant = -1;
    for (int s = cache->oldest; s >= 0; s = cache->slots[s].newer) {
        StreamBlock *block = &cache->slots[s];
        if (block->pinned == cache->pass) {
            if (pinned < 0) { pinned = s; }
        } else if (shrink || block->wanted != cache->pass) {
            if (!shrink && block->window == cache->pass) {
                if (distant < 0) { distant = s; }
                continue;
            }
            unmap(cache, s);
            return 1;
        }
    }
    int victim = shrink ? pinned : distant;
    if (victim < 0) { return 0; }
    unmap(cache, victim);
    return 1;
}

int btrcStreamSetBudget(BtrcStreamCacheRef cache, long long bytes) {
    if (!cache || bytes <= 0 || bytes > cache->maximumBytes) { return 0; }
    long long count = bytes / (2LL * (long long)sizeof(float) * cache->frames);
    if (count < 1 || count > cache->maximum) { return 0; }
    while (cache->allocated < count) {
        int n = cache->maximum - cache->allocated;
        if (n > STREAM_CHUNK) { n = STREAM_CHUNK; }
        size_t samples = (size_t)cache->frames * 2u * (size_t)n;
        if (samples > SIZE_MAX / sizeof(float)) { return 0; }
        float *chunk = malloc(samples * sizeof(float));
        if (!chunk) { return 0; }
        /* Reserve stable addresses here. The I/O worker first touches the
         * samples when decoding. Complete publishes only full decodes, and
         * readers never copy beyond the source extent. */
        for (int i = 0; i < n; i++) {
            StreamBlock *block = &cache->slots[cache->allocated];
            atomic_init(&block->identity, 0);
            atomic_init(&block->index, 0);
            atomic_init(&block->claims, 0);
            atomic_init(&block->next, -1);
            block->left = chunk + (size_t)i * (size_t)cache->frames * 2u;
            block->right = block->left + cache->frames;
            block->older = cache->freeHead;
            cache->freeHead = cache->allocated++;
        }
    }
    while (cache->resident > count) { evict(cache, 1); }
    atomic_store_explicit(&cache->budget, (int)count, memory_order_release);
    return 1;
}

BtrcStreamCacheRef btrcStreamOpen(long long bytes, long long maximumBytes, int blockFrames, double seekStartShare) {
    if (blockFrames <= 0 || blockFrames > 1048576 || maximumBytes < bytes || bytes <= 0 ||
        !(seekStartShare >= 0.0 && seekStartShare <= 1.0)) { return NULL; }
    long long maximum = maximumBytes / (2LL * (long long)sizeof(float) * blockFrames);
    if (maximum < 1 || maximum > (1 << 22)) { return NULL; }
    BtrcStreamCacheRef cache = calloc(1, sizeof *cache);
    if (!cache) { return NULL; }
    cache->frames = blockFrames;
    cache->maximum = (int)maximum;
    cache->maximumBytes = maximumBytes;
    cache->share = seekStartShare;
    cache->pass = 1;
    cache->oldest = cache->newest = cache->freeHead = -1;
    cache->buckets = 2;
    while (cache->buckets < 2 * cache->maximum) { cache->buckets *= 2; }
    atomic_init(&cache->budget, 0);
    atomic_init(&cache->resident, 0);
    atomic_init(&cache->current, 0);
    cache->heads = malloc((size_t)cache->buckets * sizeof *cache->heads);
    cache->slots = calloc((size_t)cache->maximum, sizeof *cache->slots);
    cache->jobs = malloc(STREAM_MAX_TASKS * sizeof *cache->jobs);
    if (!cache->heads || !cache->slots || !cache->jobs || !btrcStreamSetBudget(cache, bytes)) {
        btrcStreamClose(cache);
        return NULL;
    }
    for (int i = 0; i < cache->buckets; i++) { atomic_init(&cache->heads[i], -1); }
    return cache;
}

int btrcStreamReserve(BtrcStreamGroupRef group, BtrcStreamSourceRef source, long long index) {
    BtrcStreamCacheRef cache = group->cache;
    int bucketIndex = bucket(cache, source->identity, index);
    int probes = 0;
    for (int s = cache->heads[bucketIndex]; s >= 0; s = cache->slots[s].next) {
        if (++probes == STREAM_PROBES) { return -1; }
    }
    if (cache->loading >= cache->budget) { return -1; }
    if (cache->resident + cache->loading >= cache->budget && !evict(cache, 0)) { return -1; }
    if (cache->resident + cache->loading >= cache->budget) { return -1; }
    int *link = &cache->freeHead;
    while (*link >= 0) {
        int slot = *link;
        StreamBlock *block = &cache->slots[slot];
        unsigned idle = 0;
        if (!atomic_compare_exchange_strong_explicit(&block->claims, &idle, STREAM_WRITER,
                                                     memory_order_acquire, memory_order_relaxed)) {
            link = &block->older;
            continue;
        }
        *link = block->older;
        block->source = source;
        block->owner = group;
        block->decoder = source->decoder;
        block->start = index * cache->frames;
        long long remaining = source->frames - block->start;
        block->frames = remaining < cache->frames ? (int)remaining : cache->frames;
        block->loading = 1;
        block->window = block->wanted = block->pinned = block->counted = block->seek = 0;
        block->index = index;
        block->identity = source->identity;
        block->next = cache->heads[bucketIndex];
        atomic_store_explicit(&cache->heads[bucketIndex], slot, memory_order_release);
        source->loading++;
        group->loading++;
        cache->loading++;
        cache->jobs[cache->jobCount++] = slot;
        return slot;
    }
    return -1;
}

void btrcStreamComplete(BtrcStreamCacheRef cache, int slot, int written) {
    if (!cache || slot < 0 || slot >= cache->allocated) { return; }
    StreamBlock *block = &cache->slots[slot];
    if (!block->loading) { return; }
    cache->loading--;
    block->source->loading--;
    block->owner->loading--;
    if (written != block->frames || block->identity != block->source->identity ||
        block->wanted != cache->pass || cache->resident >= cache->budget) {
        if (written != 0 && written != block->frames) { block->owner->metrics[BTRC_STREAM_ERRORS]++; }
        unmap(cache, slot);
        return;
    }
    block->loading = 0;
    appendToLru(cache, slot);
    block->source->resident++;
    atomic_fetch_add_explicit(&block->owner->metrics[BTRC_STREAM_DECODED], 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&cache->current, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&cache->resident, 1, memory_order_relaxed);
    atomic_fetch_and_explicit(&block->claims, ~STREAM_WRITER, memory_order_release);
}

int btrcStreamSlot(BtrcStreamCacheRef cache, int index) {
    return cache && index >= 0 && index < cache->jobCount ? cache->jobs[index] : -1;
}

long long btrcStreamDeadline(BtrcStreamCacheRef cache, int slot) {
    if (!cache || slot < 0 || slot >= cache->allocated) { return -1; }
    StreamBlock *block = &cache->slots[slot];
    if (!block->loading || block->wanted != cache->pass || block->identity != block->source->identity) { return -1; }
    return block->deadline;
}

/* The task owns this slot from dispatch until the control thread polls it. */
int btrcStreamJobDecoder(BtrcStreamCacheRef cache, int slot) { return cache->slots[slot].decoder; }
long long btrcStreamJobStart(BtrcStreamCacheRef cache, int slot) { return cache->slots[slot].start; }
int btrcStreamJobFrames(BtrcStreamCacheRef cache, int slot) { return cache->slots[slot].frames; }
float *btrcStreamJobChannel(BtrcStreamCacheRef cache, int slot, int channel) {
    return channel == 0 ? cache->slots[slot].left : cache->slots[slot].right;
}

/* Exact rate conversion. A remainder is smaller than a positive int, so
 * multiplying it by another positive int always fits in signed 64 bits. */
long long btrcStreamScale(long long frame, int fromRate, int toRate, int roundUp, float *fraction) {
    if (fraction) { *fraction = 0.0f; }
    if (frame <= 0 || fromRate <= 0 || toRate <= 0) { return 0; }
    if (fromRate == toRate) { return frame; }
    long long seconds = frame / fromRate;
    long long scaled = (frame % fromRate) * toRate;
    long long remainder = scaled % fromRate;
    long long partial = scaled / fromRate + (roundUp && remainder != 0);
    if (seconds > (LLONG_MAX - partial) / toRate) { return LLONG_MAX; }
    if (fraction) { *fraction = (float)remainder / (float)fromRate; }
    return seconds * toRate + partial;
}

void btrcStreamSetPlayhead(BtrcStreamGroup *group, long long songFrame, double velocity) {
    if (!group) { return; }
    atomic_fetch_add_explicit(&group->publication, 1, memory_order_relaxed);
    atomic_store_explicit(&group->playhead, songFrame < 0 ? 0 : songFrame, memory_order_release);
    atomic_store_explicit(&group->velocity, isfinite(velocity) ? velocity : 0.0, memory_order_release);
    atomic_fetch_add_explicit(&group->publication, 1, memory_order_release);
    atomic_fetch_add_explicit(&group->epoch, 1, memory_order_release);
}

static int copyRun(BtrcStreamSourceRef source, uint64_t identity, long long frame, float *left, float *right, int n) {
    BtrcStreamCacheRef cache = source->cache;
    long long index = frame / cache->frames;
    int slot = lookup(cache, identity, index);
    if (slot < 0) { return 0; }
    StreamBlock *block = &cache->slots[slot];
    unsigned claims = atomic_fetch_add_explicit(&block->claims, 1, memory_order_acquire);
    int copied = 0;
    if (!(claims & STREAM_WRITER) && atomic_load_explicit(&block->identity, memory_order_acquire) == identity &&
        atomic_load_explicit(&block->index, memory_order_relaxed) == index) {
        int within = (int)(frame % cache->frames);
        copied = cache->frames - within;
        if (copied > n) { copied = n; }
        size_t bytes = (size_t)copied * sizeof(float);
        memcpy(left, block->left + within, bytes);
        memcpy(right, block->right + within, bytes);
    }
    atomic_fetch_sub_explicit(&block->claims, 1, memory_order_release);
    return copied;
}

int btrcStreamRead(BtrcStreamReader *reader, long long frame, float *dstL, float *dstR, int frames) {
    if (!dstL || !dstR || frames <= 0 || (size_t)frames > SIZE_MAX / sizeof(float)) { return 0; }
    int copied = 0;
    if (reader && !atomic_load_explicit(&reader->closed, memory_order_acquire)) {
        BtrcStreamSourceRef source = reader->source;
        uint64_t identity = atomic_load_explicit(&source->identity, memory_order_acquire);
        if (identity && frame >= 0 && frame < source->frames) {
            long long remaining = source->frames - frame;
            int valid = remaining < frames ? (int)remaining : frames;
            while (copied < valid) {
                int run = copyRun(source, identity, frame + copied, dstL + copied, dstR + copied, valid - copied);
                if (!run) { break; }
                copied += run;
            }
            if (atomic_load_explicit(&source->identity, memory_order_acquire) != identity) { copied = 0; }
        }
        atomic_fetch_add_explicit(&reader->group->metrics[BTRC_STREAM_READS], frames, memory_order_relaxed);
        atomic_fetch_add_explicit(&reader->group->metrics[BTRC_STREAM_MISSES], frames - copied, memory_order_relaxed);
    }
    if (copied < frames) {
        size_t bytes = (size_t)(frames - copied) * sizeof(float);
        memset(dstL + copied, 0, bytes);
        memset(dstR + copied, 0, bytes);
    }
    return copied;
}

unsigned long long btrcStreamReaderVersion(BtrcStreamReaderRef reader) {
    if (!reader || atomic_load_explicit(&reader->closed, memory_order_acquire)) { return 0; }
    return atomic_load_explicit(&reader->source->identity, memory_order_acquire);
}

int btrcStreamReadRange(BtrcStreamReaderRef reader, long long frame, float *left, float *right, int frames) {
    if (!left || !right || frames < 0 || (size_t)frames > SIZE_MAX / sizeof(float)) { return -1; }
    if (!frames) { return 0; }
    if (!reader) {
        memset(left, 0, (size_t)frames * sizeof(float));
        memset(right, 0, (size_t)frames * sizeof(float));
        return -1;
    }
    BtrcStreamSourceRef source = reader->source;
    uint64_t identity = btrcStreamReaderVersion(reader);
    int start = frame >= 0 ? 0 : (frame <= -(long long)frames ? frames : (int)-frame);
    frame += start;
    int valid = frames - start;
    if (frame >= source->frames) { valid = 0; }
    else if (valid && source->frames - frame < valid) { valid = (int)(source->frames - frame); }
    int copied = 0;
    for (int at = 0; identity && at < valid;) {
        int run = source->cache->frames - (int)((frame + at) % source->cache->frames);
        if (run > valid - at) { run = valid - at; }
        if (copyRun(source, identity, frame + at, left + start + at, right + start + at, run)) {
            copied += run;
        } else {
            memset(left + start + at, 0, (size_t)run * sizeof(float));
            memset(right + start + at, 0, (size_t)run * sizeof(float));
        }
        at += run;
    }
    if (!identity || identity != btrcStreamReaderVersion(reader)) {
        memset(left, 0, (size_t)frames * sizeof(float));
        memset(right, 0, (size_t)frames * sizeof(float));
        copied = 0;
    } else {
        memset(left, 0, (size_t)start * sizeof(float));
        memset(right, 0, (size_t)start * sizeof(float));
        size_t tail = (size_t)(frames - start - valid) * sizeof(float);
        memset(left + start + valid, 0, tail);
        memset(right + start + valid, 0, tail);
    }
    atomic_fetch_add_explicit(&reader->group->metrics[BTRC_STREAM_READS], valid, memory_order_relaxed);
    atomic_fetch_add_explicit(&reader->group->metrics[BTRC_STREAM_MISSES], valid - copied, memory_order_relaxed);
    return valid - copied;
}

long long btrcStreamMetric(BtrcStreamGroupRef group, int metric) {
    if (!group) { return 0; }
    if (metric == BTRC_STREAM_BUDGET) { return atomic_load_explicit(&group->cache->budget, memory_order_relaxed); }
    if (metric == BTRC_STREAM_TOTAL) { return atomic_load_explicit(&group->cache->current, memory_order_relaxed); }
    if (metric == BTRC_STREAM_CAN_EDIT) {
        return group->prepared && !group->closed && atomic_load_explicit(&group->edit, memory_order_acquire) == SPANS_IDLE;
    }
    return metric >= 0 && metric < BTRC_STREAM_METRICS ? atomic_load_explicit(&group->metrics[metric], memory_order_relaxed) : 0;
}

BtrcStreamSourceRef btrcStreamSourceOpen(BtrcStreamCacheRef cache, const char *key, long long frames, int decoder) {
    if (!cache || !key || !*key || frames <= 0 || decoder < 0) { return NULL; }
    for (BtrcStreamSourceRef s = cache->sources; s; s = s->next) {
        if (!s->references || strcmp(key, s->key)) { continue; }
        if (s->frames != frames || s->references == INT_MAX) { return NULL; }
        s->references++;
        return s;
    }
    BtrcStreamSourceRef source = calloc(1, sizeof *source);
    if (!source) { return NULL; }
    source->key = malloc(strlen(key) + 1);
    if (!source->key) { free(source); return NULL; }
    strcpy(source->key, key);
    source->cache = cache;
    source->next = cache->sources;
    source->frames = frames;
    source->decoder = decoder;
    source->references = 1;
    atomic_init(&source->staged, 0);
    atomic_init(&source->identity, ++cache->serial);
    cache->sources = source;
    return source;
}

int btrcStreamDecoder(BtrcStreamSourceRef source) { return source ? source->decoder : -1; }
long long btrcStreamFrames(BtrcStreamSourceRef source) { return source ? source->frames : 0; }

void btrcStreamInvalidate(BtrcStreamSourceRef source) {
    if (!source || !source->references) { return; }
    BtrcStreamCacheRef cache = source->cache;
    atomic_store_explicit(&source->identity, ++cache->serial, memory_order_release);
    source->stale += source->resident;
    cache->stale += source->resident;
    atomic_fetch_sub_explicit(&cache->current, source->resident, memory_order_relaxed);
    source->resident = 0;
    /* In-flight slots retain the old identity. Complete discards them. */
}

BtrcStreamGroupRef btrcStreamGroupOpen(BtrcStreamCacheRef cache, int rate) {
    if (!cache || rate <= 0) { return NULL; }
    BtrcStreamGroupRef group = calloc(1, sizeof *group);
    if (!group) { return NULL; }
    group->cache = cache;
    group->rate = rate;
    group->ahead = 4.0;
    group->behind = 1.0;
    atomic_init(&group->closed, 0);
    atomic_init(&group->edit, 0);
    atomic_init(&group->loopPublication, 0);
    atomic_init(&group->loopStart, 0);
    atomic_init(&group->loopEnd, 0);
    atomic_init(&group->requestGeneration, 0);
    atomic_init(&group->requestStart, 0);
    atomic_init(&group->requestEnd, 0);
    atomic_init(&group->requestPosition, 0);
    atomic_init(&group->epoch, 0);
    atomic_init(&group->publication, 0);
    atomic_init(&group->playhead, 0);
    atomic_init(&group->velocity, 1.0);
    for (int i = 0; i < BTRC_STREAM_METRICS; i++) { atomic_init(&group->metrics[i], 0); }
    group->next = cache->groups;
    cache->groups = group;
    return group;
}

BtrcStreamReaderRef btrcStreamReaderOpen(BtrcStreamGroupRef group, BtrcStreamSourceRef source) {
    if (!group || group->closed || !source || !source->references || source->cache != group->cache) { return NULL; }
    BtrcStreamReaderRef reader = calloc(1, sizeof *reader);
    if (!reader) { return NULL; }
    atomic_init(&reader->closed, 0);
    reader->source = source;
    reader->group = group;
    reader->next = group->readers;
    group->readers = reader;
    source->readers++;
    return reader;
}

void btrcStreamReaderClose(BtrcStreamReaderRef reader) {
    if (!reader || reader->closed) { return; }
    atomic_store_explicit(&reader->closed, 1, memory_order_release);
    reader->retired = atomic_load_explicit(&reader->group->epoch, memory_order_acquire);
    reader->group->cache->retiring = 1;
}

void btrcStreamGroupClose(BtrcStreamGroupRef group) {
    if (!group || group->closed) { return; }
    group->closed = 1;
    /* The editor owns its pending bank through its final release store.
     * Closing a group cannot cancel an edit on the editor's behalf. */
    for (BtrcStreamReaderRef r = group->readers; r; r = r->next) { btrcStreamReaderClose(r); }
    group->retired = atomic_load_explicit(&group->epoch, memory_order_acquire);
    group->cache->retiring = 1;
}

static int forgetSource(StreamSpan *spans, int count, BtrcStreamSourceRef source) {
    int kept = 0;
    long long furthest = 0;
    for (int i = 0; i < count; i++) {
        if (spans[i].source == source) { continue; }
        if (spans[i].end > furthest) { furthest = spans[i].end; }
        spans[kept] = spans[i];
        spans[kept++].furthestEnd = furthest;
    }
    return kept;
}

void btrcStreamSourceClose(BtrcStreamSourceRef source) {
    if (!source || !source->references) { return; }
    if (source->references > 1) { source->references--; return; }
    btrcStreamInvalidate(source);
    source->references = 0;
    source->cache->retiring = 1;
    atomic_store_explicit(&source->identity, 0, memory_order_release);
    for (BtrcStreamGroupRef g = source->cache->groups; g; g = g->next) {
        g->count = forgetSource(g->spans, g->count, source);
        if (!g->prepared) { g->pendingCount = forgetSource(g->pending, g->pendingCount, source); }
        for (BtrcStreamReaderRef r = g->readers; r; r = r->next) {
            if (r->source == source) { btrcStreamReaderClose(r); }
        }
    }
}

static void freeGroup(BtrcStreamGroupRef group) {
    while (group->readers) {
        BtrcStreamReaderRef reader = group->readers;
        group->readers = reader->next;
        free(reader);
    }
    free(group->spans);
    free(group->pending);
    free(group->cues);
    free(group);
}

void btrcStreamCollect(BtrcStreamCacheRef cache) {
    /* Invalidation detaches an entire revision in constant time. Reclaim
     * at most one chunk per turn. Normal eviction can also reuse stale slots. */
    for (int i = 0; cache->stale && i < STREAM_CHUNK; i++) {
        int slot = cache->sweep;
        if (++cache->sweep == cache->allocated) { cache->sweep = 0; }
        StreamBlock *block = &cache->slots[slot];
        if (!block->loading && block->identity && block->identity != block->source->identity) {
            unmap(cache, slot);
        }
    }
    if (!cache->retiring) { return; }
    cache->retiring = 0;
    BtrcStreamGroupRef *groups = &cache->groups;
    while (*groups) {
        BtrcStreamGroupRef group = *groups;
        uint64_t epoch = atomic_load_explicit(&group->epoch, memory_order_acquire);
        BtrcStreamReaderRef *readers = &group->readers;
        while (*readers) {
            BtrcStreamReaderRef reader = *readers;
            if (reader->closed && epoch - reader->retired >= 2) {
                *readers = reader->next;
                reader->source->readers--;
                free(reader);
            } else {
                if (reader->closed) { cache->retiring = 1; }
                readers = &reader->next;
            }
        }
        if (group->closed && btrcStreamAdoptSpans(group) && !group->loading && !group->readers && epoch - group->retired >= 2) {
            *groups = group->next;
            freeGroup(group);
        } else {
            if (group->closed) { cache->retiring = 1; }
            groups = &group->next;
        }
    }
    BtrcStreamSourceRef *sources = &cache->sources;
    while (*sources) {
        BtrcStreamSourceRef source = *sources;
        if (!source->references && !source->readers && !source->loading && !source->stale &&
            !atomic_load_explicit(&source->staged, memory_order_relaxed)) {
            *sources = source->next;
            free(source->key);
            free(source);
        } else {
            if (!source->references) { cache->retiring = 1; }
            sources = &source->next;
        }
    }
}

void btrcStreamClose(BtrcStreamCacheRef cache) {
    if (!cache) { return; }
    while (cache->groups) {
        BtrcStreamGroupRef group = cache->groups;
        cache->groups = group->next;
        freeGroup(group);
    }
    while (cache->sources) {
        BtrcStreamSourceRef source = cache->sources;
        cache->sources = source->next;
        free(source->key);
        free(source);
    }
    for (int i = 0; i < cache->allocated; i += STREAM_CHUNK) { free(cache->slots[i].left); }
    free(cache->jobs);
    free(cache->slots);
    free(cache->heads);
    free(cache);
}
