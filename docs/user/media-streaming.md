# Audio streaming, input and pitch

Status: this page is the API contract for work in progress on the
`m2/media-stream` branch. Names and signatures are fixed here first so apps
can code against them; until the branch merges, none of it is in the stdlib.
Sections say what exists today where a piece replaces or extends it.

The four pieces share one rule: the audio callback and the UI thread never
wait. The callback touches only preallocated memory and atomics. Disk reads,
decoding, device enumeration and analysis run on their own threads and
publish results the other threads read without locks.

## Streaming audio from disk

`Library.Media.Transport` plays audio from disk through one block cache that
every stream in the process shares. Memory is set by one byte budget, however
many clips, takes and tracks there are. Play starts as soon as the blocks
under the playhead are in, and no clip is ever decoded whole into memory.

The design is BTRDAW's `DiskStream`, which already streams 1,024 tracks,
made general: any decoder, any number of groups, and a C ABI for engines.

There are four kinds of object:

- **Source:** one decoder or PCM file region. Blocks belong to sources, so
  every clip, split, copy and take of the same audio shares them.
- **Cache:** the shared block pool, its byte budget and its decode workers.
- **Group:** the clips that play against one song playhead (a song's stems,
  or a DAW arrangement), described as spans.
- **Reader:** a handle the audio thread reads one source through. It is
  plain data with a C ABI.

### Sources

The app supplies a decoder, for example an incremental vgmstream or FLAC
reader. The cache calls it only from its decode workers, one call at a time
per source, never on an audio thread and never on the UI thread.

```btrc
interface IAudioBlockDecoder {
    /// The audio's sample rate and channel count.
    RealtimeAudioFormat format();
    /// The length in frames.
    long long frameCount();
    /// Decodes `frames` frames starting at `firstFrame` into `left` and
    /// `right` (mono writes the same samples to both). Returns the frames
    /// written: fewer only at the end, -1 on an error.
    int decode(long long firstFrame, int frames, float* left, float* right);
    /// A plain PCM region of a file, when the audio is one, so the cache can
    /// read it straight; null for compressed audio.
    PcmFileRegion? pcmRegion();
}
```

```btrc
StreamingCache cache = StreamingCache.shared();                     // or StreamingCache.open(options)
StreamingSource vocals = cache.source("song-42/vocals", decoder);   // keyed by the first argument
StreamingSource take = cache.pcmSource(PcmFileRegion(path, dataOffset, PCM_INT24, 2, 48000, frames));
```

A source is keyed by identity: `source(key, decoder)` returns the existing
source for a key it has seen, and `pcmSource` keys by path, offset, format,
file size, modification time and (where the system has one) file id.
Registering the same audio twice therefore costs nothing and shares every
resident block, and a file rewritten in place, such as a punch-in
re-recorded over the same WAV, gets a new key and is never served from stale
blocks. When the audio behind a decoder key changes, `source.invalidate()`
drops its resident blocks: readers miss until decoding catches up. A source
stays registered until `close()` on every handle that `source` returned for
it.

PCM regions (8, 16, 24 and 32-bit integer, 32 and 64-bit float, any channel
count) are read with `pread` (`ReadFile` with an offset on Windows) and
converted in place; no decoder call happens per block. Sources with more than
two channels play their first two through the reader; `channelPair(a, b)`
picks others.

### The cache

```btrc
StreamingCacheOptions options = StreamingCacheOptions();
options.budgetBytes = 512LL * 1024LL * 1024LL;
StreamingCacheOpenResult opened = StreamingCache.open(options);
```

| Field | Default | Meaning |
|---|---|---|
| `budgetBytes` | 512 MiB | All resident audio, every group together. Allocated and touched once, at open. |
| `blockFrames` | 8192 | Frames per block. A block holds two channels of float, 64 KiB by default. |
| `seekStartShare` | 0.25 | The largest share of the budget that seek-start blocks may hold. |
| `decodeWorkers` | 2 | Decode and read threads. |

The budget can change while audio plays: `cache.setBudget(bytes)` shrinks
it by evicting (pinned blocks last) and grows it by allocating more blocks on
the calling thread, which must not be an audio thread. Block memory comes in
fixed chunks behind a table sized at open, so growing never moves a block a
reader may be copying. `setBudget` also caps growth at `maximumBudgetBytes`
(default 4 GiB).

`StreamingCache.shared()` opens a process-wide cache with these defaults the
first time it is called. Two btrc libraries loaded in one process each get
their own.

Blocks outside every group's window are evicted least recently needed first.
Pinned blocks (seek-start and loop regions) are evicted only when the spans
that pinned them are gone.

### Groups and spans

A group is one timeline. The app registers spans, which say where each
source's audio sits on that timeline, and publishes one playhead per audio
callback.

```btrc
StreamingGroupOptions options = StreamingGroupOptions(48000);   // song frames per second
options.aheadSeconds = 4.0;
options.behindSeconds = 1.0;
StreamingGroup song = cache.openGroup(options);

song.beginSpans();
// source, songStart, sourceOffset, frames, and the source frames per song frame
song.addSpan(take, 96000LL, 0LL, 480000LL, 1.0);
song.addSpan(vocals, 0LL, 0LL, vocals.frames(), 1.0);
song.commitSpans();   // swaps in the new set; resident blocks stay
```

After an edit (a split, a move, a new take), the app registers the spans
again. Blocks are keyed by source, so whatever is resident stays resident and
nothing is read again.

On the audio thread, once per callback:

```btrc
StreamingGroups.setPlayhead(song.handle(), songFrame, velocity);   // @realtime, O(1)
```

`velocity` is song frames per frame of playback: 1.0 plays forward, -1.0
plays in reverse, 0.5 at half speed, 0.0 when stopped. Read-ahead follows it:
the window is `aheadSeconds × |velocity|` of song time in the direction of
play and `behindSeconds` the other way. Nothing on the audio thread costs
O(clips). `song.setWindow(aheadSeconds, behindSeconds)` changes the window
of a live group; the next pass uses it.

### Scheduling

The decode workers serve every group earliest deadline first, by the time
until the playhead reaches a block at the group's velocity. Each pass fills
the first block under each playhead, then the next quarter of each window,
then the rest, so when the budget cannot hold every window, all groups keep
an even lead instead of one starving the others.

Each group keeps its spans in an interval index sorted by song time, so a
pass touches only spans that overlap `[playhead - behind, playhead + ahead]`.
An arrangement of 4,096 clips with 16 under the playhead costs a pass 16
spans of work, not 4,096.

### Seek-start cache, cues and loops

The first block of every span stays resident while the span is registered
(the seek-start reservation, one block per span). A seek to the start of any
clip therefore plays at once while decoding catches up behind it. Spans that
start in the same source block share it. The reservation is capped at
`seekStartShare` of the budget; past it, spans nearest the playhead keep
theirs.

```btrc
song.addCue(sectionStart);         // keep the block under this song frame resident too
song.pin(loopStart, loopEnd);      // keep a loop region resident: it repeats with no decoding
song.unpin();
```

### Reading on the audio thread

```btrc
StreamingReader reader = song.reader(take);   // control thread; the handle the audio thread uses
// on an audio thread:
int resident = StreamingReaders.read(reader, sourceFrame, left, right, frames);   // @realtime
```

The same call from C, for engines with their own native graph:

```c
#include "StreamingCache.h"

/* Copies source frames [frame, frame + frames) into dstL and dstR. Returns how
 * many leading frames were resident; the rest are zeros and count as misses.
 * Never blocks, allocates or locks. */
int btrcStreamRead(BtrcStreamReader *reader, long long frame, float *dstL, float *dstR, int frames);
void btrcStreamSetPlayhead(BtrcStreamGroup *group, long long songFrame, double velocity);
```

`StreamingReader.native()` and `StreamingGroup.native()` return those
pointers. Any number of realtime workers may read at once: different readers
in parallel, and the same reader from several threads. A block being
replaced is detected with its sequence number, and the read counts as a miss
instead of returning mixed audio.

Memory a reader can reach is never freed under it:

- Block memory lives as long as the cache. Evicting or invalidating a block
  only changes its sequence number and its table entry.
- `close()` on a reader, source or group marks it closed at once; from then
  on a read through it returns 0 and fills zeros. Its memory is reclaimed
  only after its group's playhead has been set twice more, which means every
  audio thread has finished the callback that might still hold it. A group
  that is no longer playing reclaims when the cache closes.
- `commitSpans` never invalidates readers; a reader belongs to a group and a
  source, not to a span.

The contract this relies on: every read for a callback happens between that
callback's `setPlayhead` and the next one, which is how a callback-driven
engine already works.

### Offline rendering

A bounce or freeze must not miss. Off the audio thread, either wait for the
cache or decode on the caller:

```btrc
bool ready = song.prefetch(songFrom, songTo, 2000);                  // waits up to 2 s for the range
int frames = reader.readBlocking(sourceFrame, left, right, count);   // decodes what is missing on this thread
```

Both may block, so neither is `@realtime`: the compiler refuses a call to
either from realtime code.

### Telemetry

```btrc
StreamingGroupTelemetry stats = song.telemetry();   // lock-free; any thread
```

It holds `reads` and `misses` (frames), `residentBlocks` (blocks under the
window), `pinnedBlocks`, `leadFrames` (how far ahead of the playhead
everything is resident), `decodeErrors`, and the cache's `budgetBlocks` and
`residentBlocks`. Every field is a relaxed atomic load.

### Streaming clips in the transport

`StreamingClip` puts one group behind `RealtimeClipTransport`, for apps that
play songs rather than arrangements. It is staged like `RealtimeClip`, so
tokens, `play`, `seek`, `setLoop`, `setSpeed` and events work unchanged.

```btrc
StreamingClipOpenResult opened = StreamingClip.open(cache, [drums, bass, guitar, vocals]);
StreamingClip clip = opened.clip();
RealtimeClipStageResult staged = transport.stageStreaming(clip);
clip.setStemGain(2, 0.0f);   // mute the guitar from the next callback
```

The transport publishes its playhead and speed to the clip's group each
callback, pins the loop region when a loop is set, and adds a cue for every
seek target it is given ahead of time with `clip.addCue`. A block that is not
resident plays as silence, counts in the clip's telemetry, and posts one
`REALTIME_CLIP_STARVED` event per starvation. The time-stretch path reads
through the same readers, so speed changes work on a streaming clip. Stems
must share a sample rate; a clip whose rate differs from the device's is
resampled in the callback.

## Block-batched practice input

Input reaches practice code in whole blocks through a ring, with one header
per block and no object per sample.

Today `pollPracticeInput` returns one sample per call and allocates a
`RealtimeClipPracticeInputSample` for each. It stays for compatibility,
reading from the new ring, but new code should read blocks.

```btrc
struct PracticeInputBlockHeader {
    long long deviceFrame;        // device frame of the block's first sample
    long long transportFrame;     // transport frame of the block's first sample
    long long mappingGeneration;  // changes when a seek or device gap re-anchors the clock
    uint offset;                  // where the block's samples start in the buffer
    uint frames;                  // how many samples it holds
};

PracticeInputBlocks blocks = PracticeInputBlocks(64u, 65536u);   // headers, samples
int count = transport.readPracticeInput(blocks);                  // @realtime, whole blocks only
for (int i = 0; i < count; i++) {
    PracticeInputBlockHeader header = blocks.header(i);
    const float* samples = blocks.samples(header);
    detector.accept(samples, header.frames, header.transportFrame);
}
```

The capture side writes each callback's monitored input period into an
`AudioRing` and pushes one header through an SPSC queue: one cursor update
per period on the audio thread. `readPracticeInput` copies whole blocks into
the caller's preallocated buffers and returns how many it copied; a block
that does not fit stays for the next call. Blocks dropped because the reader
fell behind are counted in `pollPracticeTelemetry`.

## Device inventory and hot-plug

### Audio

`AudioDeviceWatcher` lists devices on its own thread and again whenever the
system reports a change. Nothing in it blocks the caller.

Today `IAudioDeviceProvider.inventory()` asks the system synchronously (on
Linux that probes every PCM device), and nothing reports hot-plug.

```btrc
AudioDeviceWatcherOpenResult opened = AudioDevices.watch(provider);
AudioDeviceWatcher watcher = opened.watcher();

AudioDeviceInventory current = watcher.latest();   // newest snapshot; generation 0 until the first listing
int events = watcher.poll(listener);               // delivers queued changes, never blocks
watcher.close();
```

```btrc
interface IAudioDeviceListener {
    void onAudioInventoryReady(AudioDeviceInventory inventory);
    void onAudioDeviceAdded(AudioDeviceDescriptor device);
    void onAudioDeviceRemoved(AudioDeviceDescriptor device);
    void onAudioDefaultDeviceChanged(AudioDeviceDescriptor? input, AudioDeviceDescriptor? output);
}
```

Call `poll` from the UI frame, or let `watcher.deliverOnUi(listener)` post
events through `GUI.post`. Snapshots carry the existing inventory generation,
so a request built from a stale snapshot still fails with
`AUDIO_DEVICE_STALE_INVENTORY`.

Change sources: CoreAudio property listeners on the device list and the
default devices (macOS); `AVAudioSession` route changes (iOS);
`IMMNotificationClient` (Windows); the sound server's subscription plus
`/dev/snd` changes (Linux); `AudioDeviceCallback` (Android);
`devicechange` (Web).

### MIDI

`Midi.watchDevices()` keeps its API. Its re-listing moves to the watcher's
thread, so `poll` only compares published snapshots and never blocks, and it
gains `latest()` like the audio watcher.

## Pitch detection and time-stretch

`Library.Media.DSP` has three preallocated, `@realtime` kernels:
`RealFft`, `PitchDetector` and `TimeStretcher`. Each allocates at
construction and never again, and its hot methods take no lock and do no
I/O. Buffers are raw `float` pointers with counts, as on `AudioTap`.

A `@realtime` function cannot take a managed object, so each kernel also
hands out a plain-data view (`fft.view()`, `detector.view()`,
`stretch.view()`) that the callback passes to the matching static class:
`RealFfts`, `PitchDetectors` and `TimeStretchers`. The view borrows the
object, which must outlive it.

```btrc
@realtime void onBlock(struct PitchDetectorView detector, const float* samples, int count) {
	PitchEstimate estimate = PitchDetectors.detect(detector, samples, count);
	publish(estimate);
}
```

### FFT

```btrc
RealFft fft = RealFft(2048);            // power of two from 2 to 2^24; twiddle tables built here
fft.forward(input, spectrum);           // n reals -> n/2 + 1 complex bins, interleaved (n + 2 floats)
fft.inverse(spectrum, output);          // scaled by 1/n, so inverse(forward(x)) is x
fft.powerSpectrum(input, power);        // n/2 + 1 squared magnitudes
```

It is a complex FFT of half the size with an untangling pass: a radix-4
first pass, then radix-2 passes over precomputed twiddles. `bins()` is
n/2 + 1. A size that is not a power of two throws.

The CPU FFT before this, `IDSP.fftMagnitudeSpectrum`, is magnitude-only and
computes twiddles per butterfly; it is unchanged.

### Pitch

```btrc
PitchDetectorOptions options = PitchDetectorOptions(48000, 2048);   // sample rate, window
options.minimumHz = 60.0f;              // the defaults
options.maximumHz = 1400.0f;
options.method = PITCH_MPM;             // or PITCH_YIN
PitchDetector detector = PitchDetector(options);

PitchEstimate estimate = detector.detect(samples, 2048);            // @realtime
if (estimate.voiced) { show(estimate.hz, estimate.midiNote, estimate.cents); }
```

`PitchEstimate` is a plain struct: `hz`, `midiNote`, `cents` (from the
nearest equal-tempered note, -50 to 50), `clarity` (0 for noise to 1 for a
pure tone), `level` (RMS) and `voiced`. When `voiced` is false, `hz` still
names the best candidate; silence and windows too short for one give 0.

The other options: `yinThreshold` (0.15) is YIN's dip threshold,
`mpmCutoff` (0.93) is how close to the highest NSDF peak MPM's chosen peak
must be, and a window is voiced only with `clarity` of at least
`minimumClarity` (0.5) and `level` of at least `minimumLevel` (0.001). The
window must hold two periods of `minimumHz`; `PitchDetector.minimumWindow`
gives the least, and the constructor throws below it. `detect` reads at
most `window` samples.

Both methods are O(n log n). MPM's normalized square difference is the
autocorrelation from one forward and one inverse FFT of the zero-padded
window, over running sums of squares. YIN uses a fixed integration span:
the cross-correlation of the window's first part with the whole comes from
two forward FFTs and one inverse, and the difference function from that and
running energies, summed in double. The chosen lag is refined by parabolic
interpolation. `CPUDSP.computeYinCmndf`, the direct O(window × lag) sum that
allocates per call, is unchanged.

### Time-stretch

```btrc
TimeStretcher stretch = TimeStretcher(TimeStretchOptions(48000, 2, 1024));   // rate, channels, largest block
int needed = stretch.inputFramesNeeded(outputFrames, 0.75);                  // @realtime
readSource(input, needed);
int written = stretch.process(input, needed, output, outputFrames, 0.75);    // @realtime
```

The caller pushes source frames and pulls output, both interleaved: ask
`inputFramesNeeded` how many source frames the next block needs, read that
many, and pass them to `process`. Most calls need none. `position()` is the
source frame the next output frame plays, `reset()` forgets everything for
a seek, and the speed may change on every call. `maximumSpeed` (4, at most
8) sizes the input buffer; speeds are clamped to 0.05 through it.

It is WSOLA with the transport's 42 ms Hann window (rounded down to a
multiple of 8 frames), half-window hops and a quarter-window search. Grain
placement follows the transport's metric, including its small penalty for
large offsets. The best-lag search is one cross-correlation through the FFT,
done in four steps (the reference grain's FFT, the search region's FFT with
its energies, the product and inverse, the scan), and each callback runs
only the steps due so far in the hop before the grain. A 128-frame callback
runs at most one step. Speed 1 plays the input unchanged. Telemetry:
`grains()`, `lateSearchSteps()` (steps forced at a hop's start because
callbacks were too large to spread them), `mostSearchStepsPerCall()` and
`droppedInputFrames()`.

The transport's own time-stretch moves onto it; that move is separate work.

### SIMD

The inner loops (butterflies, the untangling pass, complex products and
dot products) are C kernels with NEON (ARM64), SSE2 and AVX2 with FMA
(x86-64, chosen at run time by CPUID) and WebAssembly SIMD paths, and a
scalar path that agrees within float rounding. Running sums stay scalar, in
double. The web build compiles the WebAssembly SIMD path in, so it needs a
browser with SIMD (every current one); it is not chosen at run time.
`instructionSet()` on each kernel says which path it uses. No third-party
library is used.
