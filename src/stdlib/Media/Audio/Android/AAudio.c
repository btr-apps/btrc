/* btrc-native-justification: hardware — AAudio's data callback is a realtime
 * C entry point handed from the stream builder to the stream, which no btrc
 * projection can register yet (#420), and it drives the shared Native audio
 * core that iOS still uses. */
#define _POSIX_C_SOURCE 200809L
#include "AAudioPrivate.h"
#include <pthread.h>
#include <time.h>

/* AAudio is API 26 and the stdlib targets API 29, so libaaudio is linked
 * directly. */
static pthread_mutex_t probeLock = PTHREAD_MUTEX_INITIALIZER;
static void aaLock(void) { pthread_mutex_lock(&probeLock); }
static void aaUnlock(void) { pthread_mutex_unlock(&probeLock); }

static int aaCreateBuilder(void **result) {
    AAudioStreamBuilder *builder = NULL;
    int status = AAudio_createStreamBuilder(&builder);
    *result = builder;
    return status;
}
static void aaDirection(void *builder, int direction) { AAudioStreamBuilder_setDirection(builder, direction); }
static void aaDevice(void *builder, int id) { AAudioStreamBuilder_setDeviceId(builder, id); }
static void aaPerformance(void *builder, int mode) { AAudioStreamBuilder_setPerformanceMode(builder, mode); }
static void aaSharing(void *builder, int mode) { AAudioStreamBuilder_setSharingMode(builder, mode); }
static void aaRequestFormat(void *builder, int format) { AAudioStreamBuilder_setFormat(builder, format); }
static void aaRequestRate(void *builder, int rate) { AAudioStreamBuilder_setSampleRate(builder, rate); }
static void aaRequestChannels(void *builder, int count) { AAudioStreamBuilder_setChannelCount(builder, count); }
static void aaRequestPeriod(void *builder, int period) { AAudioStreamBuilder_setFramesPerDataCallback(builder, period); }
static void aaCallbacks(void *builder, void *owner, bool input);
static void aaDeleteBuilder(void *builder) { AAudioStreamBuilder_delete(builder); }
static int aaOpenStream(void *builder, void **device) {
    AAudioStream *stream = NULL;
    int status = AAudioStreamBuilder_openStream(builder, &stream);
    *device = stream;
    return status;
}
static int aaId(void *device) { return AAudioStream_getDeviceId(device); }
static int aaRate(void *device) { return AAudioStream_getSampleRate(device); }
static int aaChannels(void *device) { return AAudioStream_getChannelCount(device); }
static int aaBurst(void *device) { return AAudioStream_getFramesPerBurst(device); }
static int aaBuffer(void *device) { return AAudioStream_getBufferSizeInFrames(device); }
static int aaFormat(void *device) { return AAudioStream_getFormat(device); }
static int aaSharingMode(void *device) { return AAudioStream_getSharingMode(device); }
static void aaLatency(BtrcAudioSession owner, bool input, int frames) {
    if (input) owner->inputLatencyFrames = frames;
    else owner->outputLatencyFrames = frames;
}
static int aaFault(BtrcAudioSession owner) { return atomic_load_explicit(&owner->fault, memory_order_acquire); }
static int aaXRuns(void *device) { return AAudioStream_getXRunCount(device); }
static uint64_t aaClock(void) {
    struct timespec clock;
    clock_gettime(CLOCK_MONOTONIC, &clock);
    return (uint64_t)clock.tv_sec * 1000000000 + (uint64_t)clock.tv_nsec;
}
static void aaRender(BtrcAudioSession owner, const float *input, float *output, int frames, unsigned gaps,
                     unsigned long long inFrame, unsigned long long outFrame, unsigned long long host) {
    BtrcAudioPeriod period = {input, output, frames, owner->inputs, owner->outputs, gaps, inFrame, outFrame, host};
    btrcAudioRender(owner, &period);
}
static int aaStartDevice(void *device) { return AAudioStream_requestStart(device); }
static int aaRequestStop(void *device) { return AAudioStream_requestStop(device); }
static int aaState(void *device) { return AAudioStream_getState(device); }
static int aaWait(void *device, int state, uint64_t timeout) {
    aaudio_stream_state_t next = state;
    return AAudioStream_waitForStateChange(device, state, &next, (int64_t)timeout);
}
static int aaCloseDevice(void *device) { return AAudioStream_close(device); }

struct AndroidStream;
static struct AndroidStream *aaAllocate(BtrcAudioSession owner);
static unsigned aaRead(BtrcAudioSession owner, bool peer);
static unsigned aaWrite(BtrcAudioSession owner, bool peer);
static void aaPublishRead(BtrcAudioSession owner, unsigned cursor);
static void aaPublishWrite(BtrcAudioSession owner, unsigned cursor);
#include "AAudioPolicy.generated.h"

_Static_assert(AAUDIO_UNSPECIFIED == 0 && (int)AA_OK == AudioOK && (int)AA_INVALID == AudioInvalid &&
               (int)AA_STALE == AudioStale &&
               (int)AA_MISSING == AudioMissing && (int)AA_FORMAT == AudioFormat && (int)AA_DENIED == AudioDenied &&
               (int)AA_UNAVAILABLE == AudioUnavailable && (int)AA_BUSY == AudioBusy && (int)AA_FAILED == AudioFailed &&
               (int)AA_INDETERMINATE == AudioIndeterminate && (int)AA_INPUT_GAP == AudioInputGap &&
               (int)AA_OUTPUT_GAP == AudioOutputGap, "AAudio status ABI");

static AndroidCache cache;
struct BtrcAAudioRoute btrcAAudioProbe(int direction, int id) {
    AndroidRoute route = aaProbe(&cache, direction == AAUDIO_DIRECTION_INPUT, id);
    return (struct BtrcAAudioRoute){route.id, route.channels, route.rate, route.burst};
}
int btrcAAudioInventory(void *rows, int count, BtrcAudioInventory devices, bool record) {
    return aaInventory(&cache, rows, count, devices, record);
}

struct BtrcPlatformAudio {
    AndroidStream stream;
    atomic_uint read, write;
};
static AndroidStream *aaAllocate(BtrcAudioSession owner) {
    struct BtrcPlatformAudio *p = owner->platform = calloc(1, sizeof(*p));
    if (!p) return NULL;
    atomic_init(&p->read, 0);
    atomic_init(&p->write, 0);
    return &p->stream;
}
static unsigned aaRead(BtrcAudioSession owner, bool peer) {
    return atomic_load_explicit(&owner->platform->read, peer ? memory_order_acquire : memory_order_relaxed);
}
static unsigned aaWrite(BtrcAudioSession owner, bool peer) {
    return atomic_load_explicit(&owner->platform->write, peer ? memory_order_acquire : memory_order_relaxed);
}
static void aaPublishRead(BtrcAudioSession owner, unsigned cursor) {
    atomic_store_explicit(&owner->platform->read, cursor, memory_order_release);
}
static void aaPublishWrite(BtrcAudioSession owner, unsigned cursor) {
    atomic_store_explicit(&owner->platform->write, cursor, memory_order_release);
}
static void disconnected(AAudioStream *source, void *context, aaudio_result_t error) {
    (void)source;
    BtrcAudioSession stream = context;
    atomic_store_explicit(&stream->fault, audioStatus(error), memory_order_release);
}
static aaudio_data_callback_result_t receive(AAudioStream *source, void *context, void *audio, int32_t frames) {
    (void)source;
    AndroidStream *stream = &((BtrcAudioSession)context)->platform->stream;
    return aaReceive(stream, audio, frames) ? AAUDIO_CALLBACK_RESULT_CONTINUE : AAUDIO_CALLBACK_RESULT_STOP;
}
static aaudio_data_callback_result_t render(AAudioStream *source, void *context, void *audio, int32_t frames) {
    (void)source;
    AndroidStream *stream = &((BtrcAudioSession)context)->platform->stream;
    return aaPlayback(stream, audio, frames) ? AAUDIO_CALLBACK_RESULT_CONTINUE : AAUDIO_CALLBACK_RESULT_STOP;
}
static void aaCallbacks(void *builder, void *owner, bool input) {
    AAudioStreamBuilder_setDataCallback(builder, input ? receive : render, owner);
    AAudioStreamBuilder_setErrorCallback(builder, disconnected, owner);
}

int btrcPlatformAudioOpen(BtrcAudioSession stream, const char *inputId, const char *outputId, int exclusive) {
    return aaOpen(&cache, stream, inputId, outputId, stream->inputs, stream->outputs, stream->rate,
                  stream->frames, exclusive != 0);
}
int btrcPlatformAudioStart(BtrcAudioSession stream) { return aaStart(&stream->platform->stream); }
int btrcPlatformAudioStop(BtrcAudioSession stream) {
    return aaStop(stream->platform ? &stream->platform->stream : NULL);
}
int btrcPlatformAudioClose(BtrcAudioSession stream) {
    return aaClose(&cache, stream->platform ? &stream->platform->stream : NULL);
}
