# Audio streaming, input and pitch

This page covers the media APIs under development for Milestone 2. The
audio callback uses preallocated memory and atomics. Keep cache setup,
disk reads, decoding and device registration off the audio and UI threads.

## Streaming audio from disk

`Library.Media.Transport` streams audio from disk. Use
`StreamingCache.shared()` to share a block pool and decode workers across
tracks. Each cache has a single byte budget for resident audio.

Each **source** represents a decoder or PCM file region. Clips that use
the same source share its blocks. A **group** places clips on one timeline.
The audio thread uses a **reader** to copy samples from a source.

### Sources

The app supplies a decoder, for example an incremental vgmstream or FLAC
reader. The cache serializes decode calls for each source. They run on
workers during playback and may run on the caller during offline rendering.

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
StreamingCache cache = StreamingCache.shared();
StreamingSource vocals = cache.source("song-42/vocals", decoder);   // keyed by the first argument
StreamingSource take = cache.pcmSource(PcmFileRegion(path, dataOffset, PCM_INT24, 2, 48000, frames));
```

Repeated calls to `source(key, decoder)` share the first decoder registered
under that key. Close each handle once. For PCM, the key includes the path,
offset, format, channel pair, length, file size, modification time and file
ID where available. Register a new PCM region after editing a file. For
other decoders, call `source.invalidate()` when the audio changes. Readers
receive silence until the workers replace the old blocks.

PCM regions support 8, 16, 24 and 32-bit integers and 32 and 64-bit floats.
They use positioned reads on the I/O worker. `PcmFileRegion.dataOffset()`,
`frameCount()` and `snapshot()` expose the 64-bit byte offset, source
length and file revision without reading sample data. Sources with more than
two channels play their first two through the reader. `channelPair(a, b)`
picks others.

### The cache

```btrc
StreamingCacheOptions options = StreamingCacheOptions();
options.budgetBytes = 512LL * 1024LL * 1024LL;
StreamingCacheOpenResult opened = StreamingCache.open(options);
StreamingCache cache = opened.cache();
```

| Field | Default | Meaning |
|---|---|---|
| `budgetBytes` | 512 MiB | All resident audio, every group together. Allocated and touched once, at open. |
| `blockFrames` | 8192 | Frames per block. A block holds two channels of float, 64 KiB by default. |
| `seekStartShare` | 0.25 | The largest share of the budget that seek-start blocks may hold. |
| `decodeWorkers` | 2 | Workers on the cache scheduler's shared I/O lane. |
| `maximumBudgetBytes` | 4 GiB | Maximum live budget. |

On a control thread, call `cache.setBudget(bytes)` to change the budget
during playback. Reducing it evicts blocks, pinned blocks last. The cache
keeps the allocated memory until close so readers can finish copying it.
Growth allocates 32-block chunks up to `maximumBudgetBytes`. Metadata and
unused slots in the final chunk also take memory.

`StreamingCache.shared()` opens a process-wide cache with these defaults the
first time it is called. Two btrc libraries loaded in one process each get
their own.

A cache owns one `TaskScheduler` and one planning thread for all its groups.
The cache evicts blocks outside playback windows first, starting with the
least recently needed. If a window or loop exceeds the budget, only part of
that range can stay resident.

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
the planner requests only missing blocks.

Take the view on the control thread, then publish one playhead per callback.

```btrc
struct StreamingGroupView group = song.handle();
// In the callback
StreamingGroups.setPlayhead(group, songFrame, velocity);
```

`velocity` measures song frames per frame of playback. Use 1.0 for forward
playback, -1.0 for reverse, 0.5 for half speed and 0.0 when stopped. The
window covers `aheadSeconds × |velocity|` in the direction of play and
`behindSeconds` the other way. `song.setWindow(aheadSeconds, behindSeconds)`
changes it on the next planning pass.

### Scheduling

Each pass requests the block under every playhead first, followed by
prefetch ranges, loops, cues and clip starts. It then fills the nearest
quarter of each group's playback window before requesting the rest.
`TaskScheduler` assigns I/O workers by deadline, using each group's
position and speed to update or cancel pending jobs.

The planner sorts spans by start time and records the furthest end seen
at each step. A binary search skips earlier spans that cannot overlap
the requested window.

### Seek-start cache, cues and loops

The planner reserves up to `seekStartShare` of the budget for the first
block of each span. It visits spans nearest each playhead first. Spans that
start in the same source block share it.

```btrc
song.addCue(sectionStart);         // keep the block under this song frame resident too
song.pin(loopStart, loopEnd);      // keep a loop region resident: it repeats with no decoding
song.unpin();
```

### Reading on the audio thread

```btrc
StreamingReader reader = song.reader(take);   // control thread
struct StreamingReaderView view = reader.view();
// on an audio thread:
int resident = StreamingReaders.read(view, sourceFrame, left, right, frames);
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
pointers. Several realtime workers can share one reader. A reader claims a
slot once before copying its samples. If a writer holds the slot or the
source generation has changed, that read counts as a miss.

The cache keeps its sample buffers until shutdown.

- Eviction removes the table entry. A slot can be reused when the last
  active reader releases its claim.
- Close readers before their sources. Closing a group retires its readers.
  Closing the final source registration retires all readers of that source.
  A retired reader fills zeros until its group publishes two more playheads.
  After those publications its storage may be reused. A stopped group's
  storage stays alive until the cache closes.
- `commitSpans` keeps readers valid across edits.

Publish one playhead before dispatching a callback's reads. Finish every
read before publishing the next playhead. Stop callbacks and close the
transport before closing the cache on its control thread. Closing a cache
joins its planner and workers. Keep application decoder state and source
files valid through that join.

### Offline rendering

For a bounce or freeze, wait for the cache or decode on the caller. Check
the result before writing output.

```btrc
bool ready = song.prefetch(songFrom, songTo, 2000);                  // waits up to 2 s for the range
int frames = reader.readBlocking(sourceFrame, left, right, count);   // decodes what is missing on this thread
```

Both calls may block. Use them outside `@realtime` code.

### Telemetry

```btrc
struct StreamingGroupTelemetry stats = song.telemetry();
```

It holds `reads` and `misses` (frames), `residentBlocks` (blocks under the
window), `pinnedBlocks`, `leadFrames` (how far ahead of the playhead
everything is resident), `decodeErrors`, and the cache's `budgetBlocks` and
`cacheResidentBlocks`. Every field is a relaxed atomic load.

### Streaming clips in the transport

`StreamingClip` puts one group behind `RealtimeClipTransport`, for apps that
play songs. It is staged like `RealtimeClip`, so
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
through the same readers. A mono or stereo transport resamples each stem
at the device rate. Keep the cache open until the transport has released
the clip.

`StreamingClip.open` starts every stem together and uses the first source's
rate for the timeline. To align recordings with different start times, pass
`StreamingStem(source, start, offset)` entries to
`StreamingClip.openAligned(cache, stems, timelineRate)`. The start counts
timeline frames and the offset counts source frames. Both are signed 64-bit
integers. Cue and prefetch ranges use timeline frames. Transport seek and
loop commands use device frames.

## Waveform tiles

On an ingest worker, feed planar samples to `PeakPyramid.push`, then call
`finish()` to flush the last partial buckets. The sink receives one tile
at a time. Retain a copy if the sink needs the data after it returns.
Levels 0 through 6 use 16, 64, 256, 1024, 4096, 16384 and 65536 frames per
bucket. Each tile holds up to 1024 buckets of four signed 16-bit values
in left minimum, left maximum, right minimum, right maximum order.

`PeakPyramid.window(first, end, framesPerPixel)` gives half-open bucket
and tile ranges. For a GPU view, stage a packed tile with
`PeakTileUpload.stage` on a worker. Call `commit(lease)` on the slot
owner's thread. A stale lease discards the pending upload. Each bucket
occupies two RGBA8 texels in rows of 32 buckets, with the minimum and
maximum stored as little-endian pairs in each channel's texel.

## Block-batched practice input

Each callback queues the captured channel in an `AudioRing`. A loop wrap
starts a new block so each block covers one clock mapping. Allocate a
`PracticeInputBlocks` once, then reuse it on the control thread.

```btrc
struct PracticeInputBlockHeader {
    long long deviceFrame;        // device frame of the block's first sample
    long long transportFrame;     // transport frame of the block's first sample
    long long mappingGeneration;  // changes when a seek or device gap re-anchors the clock
    uint offset;                  // where the block's samples start in the buffer
    uint frames;                  // how many samples it holds
};

PracticeInputBlocks blocks = PracticeInputBlocks(64u, 65536u);   // headers, samples
int count = transport.readPracticeInput(blocks);
for (int i = 0; i < count; i++) {
    struct PracticeInputBlockHeader header = blocks.header(i);
    const float* samples = blocks.samples(header);
    detector.accept(samples, header.frames, header.transportFrame);
}
```

The callback publishes one header per block through an SPSC queue. If the
ring lacks space for a block, it drops that block and adds its length to
`droppedInputFrames()` in the next telemetry snapshot.

A block too large for the destination stays queued. A scalar
`pollPracticeInput()` consumes one sample and leaves the rest of that
block for the next read. Both methods share a single consumer cursor.

For a realtime reader, borrow `transport.renderer()` and `blocks.view()`
before starting the reader. Call `RealtimeClipTransport.readPracticeBlocks(renderer, view)`
to fill `view.headers` and `view.samples`. Keep both owners alive and stop
the reader before closing the transport.

## Device inventory and hot-plug

### Audio

`AudioDeviceWatcher` lists devices on a worker at startup and when the
system reports a change. Read `latest()` and call `poll()` without waiting
on that worker. Close on the control thread because `close()` joins the
worker after any outstanding listing. Web uses the browser event thread.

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

Call `poll` on the UI thread. If the UI sleeps between events, pass an
`IAudioDeviceWatcherWake` to `watcher.wakeWith(wake)`. Its `wake()` runs on
the watcher thread and must arrange for the UI thread to poll without
waiting for it. A stale snapshot still fails with `AUDIO_DEVICE_STALE_INVENTORY`.

| Platform | Change source |
| --- | --- |
| macOS | CoreAudio device list and default device listeners |
| iOS | `AVAudioSession` route changes |
| Windows | `IMMNotificationClient` |
| Linux | Sound server subscription and `/dev/snd` changes |
| Android | `AudioDeviceCallback` |
| Web | `devicechange` |

### MIDI

`Midi.watchDevices()` opens the native registration and gets the initial
list on the calling thread. Later updates run on a worker. Web MIDI uses
the browser's own list on its event thread.

On the opening thread, `latest()` returns the newest published list without
consuming listener events. Treat it as read-only. `poll(listener)` compares
that list with the previous poll and reports removals before additions.
If a service takes more than 250 ms to finish a scan, `close()` returns
`MIDI_BUSY`. Keep the watcher and retry on the same thread.

## Pitch detection and time-stretch

`Library.Media.DSP` gains three preallocated, `@realtime` kernels. Each
allocates at construction and never again.

### FFT

```btrc
RealFft fft = RealFft(2048);            // power of two; twiddle tables built here
fft.forward(input, spectrum);           // n reals -> n/2 + 1 complex bins, interleaved
fft.inverse(spectrum, output);
fft.powerSpectrum(input, power);        // n/2 + 1 squared magnitudes
```

Today the CPU FFT is magnitude-only, computes twiddles per butterfly and is
reachable only through `IDSP.fftMagnitudeSpectrum`.

### Pitch

```btrc
PitchDetectorOptions options = PitchDetectorOptions(48000, 2048);   // sample rate, window
options.minimumHz = 60.0f;
options.maximumHz = 1400.0f;
options.method = PITCH_MPM;             // or PITCH_YIN
PitchDetector detector = PitchDetector(options);

PitchEstimate estimate = detector.detect(samples, 2048);            // @realtime
if (estimate.voiced) { show(estimate.hz, estimate.midiNote, estimate.cents); }
```

`PitchEstimate` holds `hz`, `midiNote`, `cents` (from the nearest
equal-tempered note), `clarity` (0 to 1) and `level` (RMS), plus `voiced`.

Both methods are O(n log n): the autocorrelation comes from one forward and
one inverse FFT of the zero-padded window, YIN's difference function from
that and running sums of squares, and MPM's normalized square difference
the same way. The peak is refined by parabolic interpolation. Today
`computeYinCmndf` is the direct O(window × lag) sum and allocates per call.

### Time-stretch

```btrc
TimeStretcher stretch = TimeStretcher(TimeStretchOptions(48000, 2, 1024));   // rate, channels, largest block
int written = stretch.process(input, inputFrames, output, outputFrames, 0.75);   // @realtime
```

WSOLA with the same 42 ms window as the transport. The best-lag search is a
cross-correlation through the FFT, and its work is spread over the callbacks
of each hop, so no single callback carries the whole search. The transport's
time-stretch moves onto it.

### SIMD

The inner loops (butterflies, windowing, multiply-accumulate, the running
sums) are C kernels with NEON (ARM64), SSE2 and AVX2 (x86-64, chosen at run
time) and WebAssembly SIMD paths, and a scalar path that gives the same
results within float rounding. No third-party library is used.
