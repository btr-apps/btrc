#include "StreamingCache.h"

#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); exit(1); } } while (0)

enum { FRAMES = 16, BYTES = FRAMES * 2 * sizeof(float) };

static void complete(BtrcStreamCacheRef cache, int slot) {
    int frames = btrcStreamJobFrames(cache, slot);
    int decoder = btrcStreamJobDecoder(cache, slot);
    long long start = btrcStreamJobStart(cache, slot);
    float *left = btrcStreamJobChannel(cache, slot, 0);
    float *right = btrcStreamJobChannel(cache, slot, 1);
    for (int i = 0; i < frames; i++) {
        left[i] = (float)(100 * decoder + start + i);
        right[i] = -left[i];
    }
    btrcStreamComplete(cache, slot, frames);
}

static int fill(BtrcStreamCacheRef cache) {
    int count = btrcStreamPlan(cache, 8192);
    for (int i = 0; i < count; i++) { complete(cache, btrcStreamSlot(cache, i)); }
    return count;
}

static void spans(BtrcStreamGroupRef group, BtrcStreamSourceRef source, long long offset, long long frames) {
    btrcStreamBeginSpans(group);
    CHECK(btrcStreamAddSpan(group, source, 0, offset, frames, 1.0));
    CHECK(btrcStreamCommitSpans(group));
}

static void pcm(void) {
    /* One little-endian frame per format after a header. */
    unsigned char bytes[] = {
        0x42, 0x54, 0x52, 0x43,
        0, 128, 192,
        0, 64, 0, 192,
        0, 0, 64, 0, 0, 192,
        0, 0, 0, 64, 0, 0, 0, 192,
        0, 0, 0, 63, 0, 0, 0, 191,
        0, 0, 0, 0, 0, 0, 224, 63, 0, 0, 0, 0, 0, 0, 224, 191
    };
    const char *path = "stream-pcm.bin";
    FILE *file = fopen(path, "wb");
    CHECK(file && fwrite(bytes, 1, sizeof bytes, file) == sizeof bytes);
    CHECK(!fclose(file));
    float left[2], right[2];
    CHECK(btrcStreamReadPcm(path, 4, 8, 3, 2, 0, 0, 1, left, right) == 1);
    CHECK(left[0] == 0.5f && right[0] == -1.0f);
    CHECK(btrcStreamReadPcm(path, 4, 8, 1, 0, 0, 1, 2, left, right) == 2);
    CHECK(left[0] == 0 && left[1] == right[1] && right[1] == 0.5f);
    int formats[] = {16, 24, 32, 33, 64};
    long long offset = 7;
    for (int i = 0; i < 5; i++) {
        CHECK(btrcStreamReadPcm(path, offset, formats[i], 2, 0, 1, 0, 1, left, right) == 1);
        CHECK(left[0] == 0.5f && right[0] == -0.5f);
        offset += 2 * (formats[i] / 8);
    }
    CHECK(btrcStreamReadPcm(path, offset, 16, 2, 0, 1, 0, 1, left, right) == -1);
    CHECK(btrcStreamReadPcm(path, offset, 16, 2, 0, 1, LLONG_MAX, 1, left, right) == -1);
    CHECK(!remove(path));
}

static void firstDecode(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(BYTES, 2 * BYTES, FRAMES, 0);
    BtrcStreamGroupRef group = btrcStreamGroupOpen(cache, FRAMES);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "partial", FRAMES + 1, 1);
    BtrcStreamReaderRef reader = btrcStreamReaderOpen(group, source);
    CHECK(reader && btrcStreamWindow(group, 0, 0));
    spans(group, source, 0, FRAMES + 1);
    CHECK(btrcStreamPlan(cache, 1) == 1);
    int slot = btrcStreamSlot(cache, 0);
    float left[2] = {1, 1}, right[2] = {1, 1};
    /* An indexed but untouched slot must not expose either plane. */
    CHECK(!btrcStreamRead(reader, 0, left, right, 2));
    CHECK(left[0] == 0 && right[1] == 0);
    btrcStreamJobChannel(cache, slot, 0)[0] = 42;
    btrcStreamJobChannel(cache, slot, 1)[0] = -42;
    btrcStreamComplete(cache, slot, 1);
    CHECK(btrcStreamReadRange(reader, 0, left, right, 2) == 2 && left[0] == 0 && right[0] == 0);
    CHECK(fill(cache) == 1);
    /* Reuse a full slot for a one-frame tail. Its old suffix stays hidden. */
    btrcStreamSetPlayhead(group, FRAMES, 1.0);
    CHECK(btrcStreamPlan(cache, 1) == 1 && btrcStreamSlot(cache, 0) == slot);
    CHECK(btrcStreamJobFrames(cache, slot) == 1);
    CHECK(!btrcStreamRead(reader, FRAMES, left, right, 2) && left[0] == 0 && right[0] == 0);
    complete(cache, slot);
    CHECK(btrcStreamRead(reader, FRAMES, left, right, 2) == 1);
    CHECK(left[0] == 100 + FRAMES && right[0] == -left[0] && left[1] == 0 && right[1] == 0);
    btrcStreamClose(cache);
}

static void seekRequests(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(5 * BYTES, 5 * BYTES, FRAMES, 0);
    BtrcStreamGroupRef group = btrcStreamGroupOpen(cache, FRAMES);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "seek", 6 * FRAMES, 1);
    CHECK(group && source && btrcStreamWindow(group, 0, 0));
    spans(group, source, 0, 6 * FRAMES);
    CHECK(fill(cache) == 1);
    /* The overlapping replacement is the only hint the planner sees. */
    CHECK(btrcStreamRequestPrefetch(group, FRAMES, 3 * FRAMES));
    CHECK(btrcStreamRequestPrefetch(group, 2 * FRAMES, 3 * FRAMES));
    CHECK(!btrcStreamRequestPrefetch(group, -1, 0));
    CHECK(!btrcStreamRequestPrefetch(group, FRAMES, 0));
    CHECK(btrcStreamPlan(cache, 4) == 1);
    int old = btrcStreamSlot(cache, 0);
    CHECK(btrcStreamJobStart(cache, old) == 2 * FRAMES && btrcStreamDeadline(cache, old) == 0);
    /* A superseded job drops. An independent offline request survives. */
    CHECK(!btrcStreamPrefetch(group, FRAMES, 2 * FRAMES));
    CHECK(btrcStreamRequestPrefetch(group, 3 * FRAMES, 4 * FRAMES));
    CHECK(fill(cache) == 2 && btrcStreamDeadline(cache, old) < 0);
    btrcStreamComplete(cache, old, 0);
    CHECK(btrcStreamPrefetch(group, FRAMES, 2 * FRAMES) == 1);
    CHECK(fill(cache) == 0);
    btrcStreamInvalidate(source);
    CHECK(fill(cache) == 2); /* playhead and offline lease, ready hint retired */
    CHECK(btrcStreamPrefetch(group, 0, 0));
    CHECK(btrcStreamRequestPrefetch(group, 3 * FRAMES, 4 * FRAMES));
    CHECK(btrcStreamRequestPrefetch(group, 0, 0) && fill(cache) == 0);
    /* A skipped block retires even if the planner had no job capacity. */
    CHECK(btrcStreamRequestPrefetch(group, 2 * FRAMES, 3 * FRAMES));
    CHECK(btrcStreamPlan(cache, 0) == 0);
    btrcStreamSetPlayhead(group, 4 * FRAMES, 1.0);
    CHECK(fill(cache) == 1 && btrcStreamJobStart(cache, btrcStreamSlot(cache, 0)) == 4 * FRAMES);
    /* The old callback position must not cancel a newly requested backward seek. */
    CHECK(btrcStreamRequestPrefetch(group, 2 * FRAMES, 3 * FRAMES));
    CHECK(btrcStreamPlan(cache, 1) == 1);
    old = btrcStreamSlot(cache, 0);
    CHECK(btrcStreamJobStart(cache, old) == 2 * FRAMES);
    btrcStreamSetPlayhead(group, FRAMES, -1.0);
    CHECK(fill(cache) == 0 && btrcStreamDeadline(cache, old) < 0);
    btrcStreamComplete(cache, old, 0);
    btrcStreamGroupClose(group);
    CHECK(!btrcStreamRequestPrefetch(group, 0, FRAMES));
    btrcStreamClose(cache);
}

static void sharing(void) {
    CHECK(!btrcStreamOpen(1, BYTES, FRAMES, 0));
    BtrcStreamCacheRef cache = btrcStreamOpen(2 * BYTES, 5 * BYTES, FRAMES, 0);
    CHECK(cache);
    BtrcStreamSourceRef a = btrcStreamSourceOpen(cache, "take", 53, 1);
    BtrcStreamSourceRef b = btrcStreamSourceOpen(cache, "take", 53, 2);
    CHECK(a == b && btrcStreamDecoder(b) == 1);
    CHECK(!btrcStreamSourceOpen(cache, "take", 54, 2));
    BtrcStreamGroup *g = btrcStreamGroupOpen(cache, 16);
    BtrcStreamGroup *h = btrcStreamGroupOpen(cache, 16);
    CHECK(g && h);
    CHECK(btrcStreamWindow(g, 1, 0) && btrcStreamWindow(h, 1, 0));
    spans(g, a, 0, 53);
    spans(h, b, 0, 53);
    BtrcStreamReader *r = btrcStreamReaderOpen(g, a);
    BtrcStreamReader *s = btrcStreamReaderOpen(h, b);
    float left[64], right[64];
    CHECK(btrcStreamRead(r, 0, left, right, 32) == 0);
    CHECK(!btrcStreamPrefetch(g, 0, 16));
    CHECK(fill(cache) == 1);
    CHECK(btrcStreamPrefetch(g, 0, 16) == 1 && btrcStreamPrefetch(g, 0, 0) == 1);
    CHECK(btrcStreamRead(s, 13, left, right, 8) == 3);
    CHECK(left[0] == 113 && right[2] == -115 && left[3] == 0 && right[7] == 0);
    CHECK(btrcStreamMetric(h, BTRC_STREAM_MISSES) == 5 && btrcStreamMetric(g, BTRC_STREAM_MISSES) == 32);
    /* A hole followed by a resident block must silence the entire suffix. */
    btrcStreamSetPlayhead(h, 32, 1.0);
    CHECK(fill(cache) == 1);
    CHECK(btrcStreamRead(r, 0, left, right, 48) == 16 && left[36] == 0);
    CHECK(btrcStreamReadRange(r, -1, left, right, 49) == 16);
    CHECK(left[0] == 0 && left[1] == 100 && right[17] == 0 && left[33] == 132);
    CHECK(btrcStreamReadRange(r, LLONG_MIN, left, right, 64) == 0 && left[33] == 0);
    CHECK(btrcStreamReadRange(r, LLONG_MAX, left, right, 64) == 0 && right[17] == 0);
    CHECK(!btrcStreamSetBudget(cache, 6 * BYTES));
    CHECK(btrcStreamSetBudget(cache, 5 * BYTES));
    CHECK(btrcStreamWindow(g, 4, 0) && fill(cache) == 2);
    CHECK(fill(cache) == 0 && btrcStreamMetric(g, BTRC_STREAM_TOTAL) == 4);
    CHECK(btrcStreamRead(s, 0, left, right, 64) == 53 && left[52] == 152 && right[53] == 0);
    CHECK(btrcStreamRead(r, LLONG_MAX, left, right, 2) == 0);
    CHECK(btrcStreamSetBudget(cache, BYTES));
    CHECK(btrcStreamMetric(g, BTRC_STREAM_TOTAL) == 1);
    btrcStreamSourceClose(b);
    unsigned long long generation = btrcStreamReaderVersion(r);
    btrcStreamInvalidate(a);
    CHECK(btrcStreamReaderVersion(r) != generation && btrcStreamReadRange(r, 0, left, right, 64) == 53);
    CHECK(btrcStreamMetric(g, BTRC_STREAM_TOTAL) == 0);
    CHECK(btrcStreamPlan(cache, 1) == 1);
    int slot = btrcStreamSlot(cache, 0);
    btrcStreamInvalidate(a);
    CHECK(btrcStreamDeadline(cache, slot) < 0);
    complete(cache, slot);
    CHECK(btrcStreamRead(s, 32, left, right, 1) == 0);
    btrcStreamReaderClose(r);
    CHECK(fill(cache) == 1);
    CHECK(btrcStreamRead(r, 0, left, right, 1) == 0);
    btrcStreamSetPlayhead(g, 1, 1.0);
    fill(cache);
    CHECK(btrcStreamRead(r, 0, left, right, 1) == 0);
    btrcStreamSourceClose(a);
    CHECK(btrcStreamRead(s, 32, left, right, 1) == 0);
    btrcStreamGroupClose(g);
    btrcStreamGroupClose(h);
    for (int i = 0; i < 2; i++) {
        btrcStreamSetPlayhead(g, i, 0);
        btrcStreamSetPlayhead(h, i, 0);
        CHECK(fill(cache) == 0);
    }
    btrcStreamClose(cache);
}

static void publication(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(BYTES, BYTES, FRAMES, 0);
    BtrcStreamSourceRef a = btrcStreamSourceOpen(cache, "old", 32, 1);
    BtrcStreamSourceRef b = btrcStreamSourceOpen(cache, "replacement", 32, 2);
    BtrcStreamGroupRef group = btrcStreamGroupOpen(cache, FRAMES);
    CHECK(btrcStreamPrepareSpans(group, 1) && btrcStreamPrepareSpans(group, 1));
    CHECK(btrcStreamBeginSpans(group) && !btrcStreamBeginSpans(group));
    CHECK(!btrcStreamPrepareSpans(group, 2));
    CHECK(btrcStreamAddSpan(group, a, 0, 0, FRAMES, 1) && fill(cache) == 0);
    CHECK(btrcStreamCommitSpans(group) && !btrcStreamBeginSpans(group));
    CHECK(fill(cache) == 1 && btrcStreamMetric(group, BTRC_STREAM_DECODED) == 1);
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, b, 0, 0, FRAMES, 1));
    CHECK(!btrcStreamAddSpan(group, b, FRAMES, FRAMES, FRAMES, 1));
    CHECK(!btrcStreamCommitSpans(group) && fill(cache) == 0);
    /* The staged source can retire while the editor owns the pending bank. */
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, b, 0, 0, FRAMES, 1));
    btrcStreamSourceClose(b);
    CHECK(fill(cache) == 0 && btrcStreamCommitSpans(group));
    btrcStreamInvalidate(a);
    CHECK(fill(cache) == 1 && btrcStreamJobDecoder(cache, btrcStreamSlot(cache, 0)) == 1);
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, a, 0, FRAMES, FRAMES, 1));
    btrcStreamGroupClose(group);
    btrcStreamSourceClose(a);
    btrcStreamSetPlayhead(group, 0, 0);
    btrcStreamSetPlayhead(group, 0, 0);
    CHECK(fill(cache) == 0);
    btrcStreamCancelSpans(group);
    CHECK(fill(cache) == 0);
    btrcStreamClose(cache);
}

typedef struct EditLoop {
    BtrcStreamGroupRef group;
    BtrcStreamSourceRef source;
    _Atomic int done;
} EditLoop;

static void *editLoop(void *opaque) {
    EditLoop *edit = opaque;
    for (int i = 0; i < 1000; i++) {
        while (!btrcStreamBeginSpans(edit->group)) {}
        int offset = i % 2 ? 0 : 2 * FRAMES;
        CHECK(btrcStreamAddSpan(edit->group, edit->source, 0, offset, FRAMES, 1));
        if (i % 3 == 0) {
            btrcStreamCancelSpans(edit->group);
            continue;
        }
        CHECK(btrcStreamAddSpan(edit->group, edit->source, FRAMES, offset + FRAMES, FRAMES, 1));
        CHECK(btrcStreamCommitSpans(edit->group));
    }
    atomic_store(&edit->done, 1);
    return NULL;
}

static void publishWhilePlanning(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(2 * BYTES, 2 * BYTES, FRAMES, 0);
    EditLoop edit = {btrcStreamGroupOpen(cache, FRAMES), btrcStreamSourceOpen(cache, "edit", 4 * FRAMES, 1), 0};
    CHECK(btrcStreamPrepareSpans(edit.group, 2));
    pthread_t thread;
    CHECK(!pthread_create(&thread, NULL, editLoop, &edit));
    do {
        btrcStreamInvalidate(edit.source);
        int count = fill(cache);
        if (!count) { continue; }
        CHECK(count == 2);
        long long first = btrcStreamJobStart(cache, btrcStreamSlot(cache, 0));
        CHECK(first == 0 || first == 2 * FRAMES);
        CHECK(btrcStreamJobStart(cache, btrcStreamSlot(cache, 1)) == first + FRAMES);
    } while (!atomic_load(&edit.done));
    CHECK(!pthread_join(thread, NULL));
    btrcStreamClose(cache);
}

static void interpolation(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(2 * BYTES, 2 * BYTES, FRAMES, 0);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "half-rate", 2 * FRAMES, 1);
    BtrcStreamGroupRef group = btrcStreamGroupOpen(cache, 48000);
    CHECK(btrcStreamWindow(group, 0, 0) && btrcStreamPrepareSpans(group, 1));
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, source, 0, FRAMES / 2, FRAMES, 0.5));
    CHECK(btrcStreamCommitSpans(group) && fill(cache) == 1);
    /* The right tap at the end of the prefetch is still absent. */
    CHECK(!btrcStreamPrefetch(group, 0, FRAMES));
    CHECK(fill(cache) == 1 && btrcStreamPrefetch(group, 0, FRAMES));
    CHECK(btrcStreamPrefetch(group, 0, 0));
    for (int direction = -1; direction <= 1; direction += 2) {
        btrcStreamInvalidate(source);
        btrcStreamSetPlayhead(group, FRAMES - 1, direction);
        CHECK(btrcStreamPlan(cache, 1) == 1);
        complete(cache, btrcStreamSlot(cache, 0));
        CHECK(btrcStreamPlan(cache, 1) == 1);
        CHECK(btrcStreamMetric(group, BTRC_STREAM_LEAD) == 0);
        CHECK(btrcStreamDeadline(cache, btrcStreamSlot(cache, 0)) == 0);
        complete(cache, btrcStreamSlot(cache, 0));
        CHECK(fill(cache) == 0 && btrcStreamMetric(group, BTRC_STREAM_RESIDENT) == 2);
    }
    /* At EOF the second tap collapses onto the final valid sample. */
    btrcStreamInvalidate(source);
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, source, 0, 2 * FRAMES - 1, 2, 0.5));
    CHECK(btrcStreamCommitSpans(group));
    btrcStreamSetPlayhead(group, 1, 1.0);
    CHECK(fill(cache) == 1 && btrcStreamPrefetch(group, 0, 2));
    btrcStreamClose(cache);

    cache = btrcStreamOpen(2 * BYTES, 2 * BYTES, FRAMES, 1);
    source = btrcStreamSourceOpen(cache, "seek-taps", 2 * FRAMES, 1);
    group = btrcStreamGroupOpen(cache, 48000);
    CHECK(btrcStreamWindow(group, 0, 0));
    CHECK(btrcStreamBeginSpans(group) && btrcStreamAddSpan(group, source, 1000, FRAMES - 1, 2, 0.5));
    CHECK(btrcStreamCommitSpans(group) && fill(cache) == 2);
    CHECK(fill(cache) == 0 && btrcStreamMetric(group, BTRC_STREAM_SEEK_STARTS) == 2);
    btrcStreamClose(cache);
}

static void longTimeline(void) {
    const long long end = 9007199254741008LL;
    float fraction = 1.0f;
    CHECK(btrcStreamScale(end - 1, 48000, 48000, 0, &fraction) == end - 1 && fraction == 0.0f);
    CHECK(btrcStreamScale(end - 1, 48000, 24000, 0, &fraction) == end / 2 - 1 && fraction == 0.5f);
    CHECK(btrcStreamScale(end - 1, 48000, 24000, 1, NULL) == end / 2);
    CHECK(btrcStreamScale(LLONG_MAX, 1, INT_MAX, 0, NULL) == LLONG_MAX);
    CHECK(btrcStreamScale(42, 0, 1, 0, &fraction) == 0 && fraction == 0.0f);
    BtrcStreamCacheRef cache = btrcStreamOpen(BYTES, BYTES, FRAMES, 0);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "long", end + FRAMES, 0);
    BtrcStreamGroup *group = btrcStreamGroupOpen(cache, FRAMES);
    BtrcStreamReader *reader = btrcStreamReaderOpen(group, source);
    CHECK(reader && btrcStreamWindow(group, 0, 0));
    spans(group, source, 0, end);
    btrcStreamSetPlayhead(group, end - 1, 0.0);
    CHECK(fill(cache) == 1);
    float left, right;
    CHECK(btrcStreamRead(reader, end - 1, &left, &right, 1) == 1);
    CHECK(btrcStreamRead(reader, end, &left, &right, 1) == 0);
    CHECK(btrcStreamPrefetch(group, end - 1, end) == 1);
    btrcStreamClose(cache);
}

static void seeking(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(4 * BYTES, 4 * BYTES, FRAMES, 0.25);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "long", LLONG_MAX, 1);
    BtrcStreamGroup *group = btrcStreamGroupOpen(cache, FRAMES);
    BtrcStreamReader *reader = btrcStreamReaderOpen(group, source);
    CHECK(cache && source && reader && btrcStreamWindow(group, 1, 0));
    btrcStreamBeginSpans(group);
    for (int i = 4095; i >= 0; i--) {
        CHECK(btrcStreamAddSpan(group, source, 128 * i, 128 * i, 128, 1.0));
    }
    CHECK(btrcStreamCommitSpans(group));
    btrcStreamSetPlayhead(group, 128 * 3276 + 47, -1.0);
    CHECK(btrcStreamPlan(cache, 2) == 2);
    int old = btrcStreamSlot(cache, 0);
    int oldPin = btrcStreamSlot(cache, 1);
    CHECK(btrcStreamJobStart(cache, old) == 128 * 3276 + 32);
    btrcStreamSetPlayhead(group, 47, -1.0);
    CHECK(btrcStreamPlan(cache, 2) == 2);
    CHECK(btrcStreamDeadline(cache, old) < 0 && btrcStreamDeadline(cache, oldPin) < 0);
    complete(cache, old);
    btrcStreamComplete(cache, oldPin, 0);
    complete(cache, btrcStreamSlot(cache, 0));
    complete(cache, btrcStreamSlot(cache, 1));
    CHECK(fill(cache) == 1);
    float left[48], right[48];
    CHECK(btrcStreamMetric(group, BTRC_STREAM_SEEK_STARTS) == 1);
    CHECK(btrcStreamRead(reader, 0, left, right, 48) == 48);
    CHECK(btrcStreamPin(group, 64, 80));
    CHECK(fill(cache) == 1);
    CHECK(btrcStreamRead(reader, 64, left, right, 1) == 1);
    CHECK(btrcStreamPin(group, 0, 0) && btrcStreamCue(group, 96));
    CHECK(fill(cache) == 1);
    CHECK(btrcStreamRead(reader, 96, left, right, 1) == 1 && left[0] == 196);
    /* Failed edits cannot replace the last published spans. */
    btrcStreamBeginSpans(group);
    CHECK(!btrcStreamAddSpan(group, source, LLONG_MAX, 0, 2, 1.0));
    CHECK(!btrcStreamCommitSpans(group));
    btrcStreamInvalidate(source);
    CHECK(btrcStreamPlan(cache, 1) == 1);
    btrcStreamComplete(cache, btrcStreamSlot(cache, 0), -1);
    CHECK(btrcStreamMetric(group, BTRC_STREAM_ERRORS) == 1);
    btrcStreamClose(cache);
}

typedef struct Parallel {
    BtrcStreamReader *reader;
    _Atomic int stop;
    _Atomic int ready;
} Parallel;

static void *readLoop(void *opaque) {
    Parallel *p = opaque;
    float left[FRAMES], right[FRAMES];
    do {
        int count = btrcStreamRead(p->reader, 0, left, right, FRAMES);
        CHECK(count == FRAMES || count == 0);
        for (int i = 0; i < FRAMES; i++) {
            CHECK(left[i] == (count ? 100 + i : 0) && right[i] == -left[i]);
        }
        atomic_store(&p->ready, 1);
    } while (!atomic_load(&p->stop));
    return NULL;
}

static void reuse(void) {
    BtrcStreamCacheRef cache = btrcStreamOpen(BYTES, BYTES, FRAMES, 0);
    BtrcStreamSourceRef source = btrcStreamSourceOpen(cache, "loop", 32, 1);
    BtrcStreamGroup *group = btrcStreamGroupOpen(cache, FRAMES);
    CHECK(group && btrcStreamWindow(group, 1, 0));
    spans(group, source, 0, 32);
    CHECK(fill(cache) == 1);
    Parallel p = {btrcStreamReaderOpen(group, source), 0, 0};
    pthread_t threads[4];
    for (int i = 0; i < 4; i++) { CHECK(!pthread_create(&threads[i], NULL, readLoop, &p)); }
    while (!atomic_load(&p.ready)) {}
    for (int i = 0; i < 10000; i++) {
        btrcStreamSetPlayhead(group, i % 2 * FRAMES, 1.0);
        fill(cache);
        if (i % 37 == 0) { btrcStreamInvalidate(source); }
    }
    atomic_store(&p.stop, 1);
    for (int i = 0; i < 4; i++) { CHECK(!pthread_join(threads[i], NULL)); }
    CHECK(btrcStreamMetric(group, BTRC_STREAM_READS) >= 4 * FRAMES);
    btrcStreamClose(cache);
}

int main(void) {
    pcm();
    firstDecode();
    sharing();
    seekRequests();
    publication();
    publishWhilePlanning();
    interpolation();
    longTimeline();
    seeking();
    reuse();
    puts("PASS");
    return 0;
}
