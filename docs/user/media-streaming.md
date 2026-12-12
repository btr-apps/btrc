# Audio streaming, input and pitch

Status: this page is the API contract for work in progress on the
`m2/media-stream` branch. Names and signatures are fixed here first so apps
can code against them; until the branch merges, none of it is in the stdlib.
Sections say what exists today where a piece replaces or extends it.

The four pieces share one rule: the audio callback and the UI thread never
wait. The callback touches only preallocated memory and atomics. Disk reads,
decoding, device enumeration and analysis run on their own threads and
publish results the other threads read without locks.

## Streaming clips

`Library.Media.Transport.StreamingClip` plays a clip from disk through a
fixed pool of blocks. Memory stays constant however long the clip is, play
starts as soon as the first block is decoded, and the clip is never decoded
whole into memory.

Today `RealtimeClip` holds every sample in RAM, and `stage` copies it once
more. `StreamingClip` is staged the same way and plays through the same
transport, so tokens, `play`, `seek`, `setLoop`, `setSpeed` and events work
unchanged.

### The decoder

The app supplies the decoder, for example an incremental vgmstream or FLAC
reader. The stream calls it only from its decode job, never on the audio
callback and never on the UI thread, and never from two threads at once.

```btrc
interface IAudioBlockDecoder {
    /// The clip's sample rate and channel count.
    RealtimeAudioFormat format();
    /// The clip's length in frames, or -1 while it is unknown.
    long long frameCount();
    /// Moves the read position to `frame`. Returns false on an error.
    bool seek(long long frame);
    /// Decodes up to `frames` frames at the read position into one planar
    /// buffer per channel and advances. Returns the frames written: 0 at the
    /// end of the clip, -1 on an error.
    int decode(float** channels, int frames);
}
```

### Opening and staging

```btrc
StreamingClipOptions options = StreamingClipOptions();   // the defaults below
StreamingClipOpenResult opened = StreamingClip.open(decoder, options);
if (!opened.ok()) { return; }
StreamingClip clip = opened.clip();
RealtimeClipStageResult staged = transport.stageStreaming(clip);
```

`StreamingClipOptions` sizes everything once, at open:

| Field | Default | Meaning |
|---|---|---|
| `blockFrames` | 4096 | Frames per pool block. |
| `aheadSeconds` | 8.0 | How far past the playhead decoding keeps blocks resident. |
| `behindSeconds` | 2.0 | How far before the playhead blocks stay resident, for short seeks back. |
| `cueSeconds` | 1.0 | How much of each cue point stays decoded (the seek-start cache). |
| `maximumCues` | 16 | How many cue points the cache holds. |
| `pinSeconds` | 30.0 | The longest loop region that can be pinned. |

The pool holds `ceil((ahead + behind) / block) + ceil(pin / block) +
maximumCues * ceil(cue / block)` blocks per stem, allocated once. With the
defaults, 48 kHz and two channels, that is 662 blocks, about 22 MB per stem.

### Stems

A clip can have several decoders that play together, such as a song's
separated stems. They share one pool, one block table and one decode job,
and the callback mixes them with a gain per stem:

```btrc
StreamingClipOpenResult opened = StreamingClip.openStems([drums, bass, guitar, vocals], options);
clip.setStemGain(2, 0.0f);   // mute the guitar; takes effect at the next callback
```

Stems must share a sample rate and channel count. A stem whose rate differs
from the device's is resampled per block in the callback.

### What the callback does

Each block of the clip has one atomic table entry holding the pool slot that
has it and that slot's generation. The callback reads a sample by looking up
its block, checking the generation, and reading the slot. It never waits:

- When the block is resident, it plays it.
- When it is not (a seek far ahead outran the decoder), that block plays as
  silence, `telemetry().starvedFrames()` counts the frames, and the transport
  posts one `REALTIME_CLIP_STARVED` event per starvation.

The time-stretch path reads through the same lookup, so speed changes work
on a streaming clip.

### Decoding

Decode jobs run on one process-wide `BackgroundJobExecutor` with a worker
per two performance cores, so the thread count does not grow with the number
of clips. The transport publishes the playhead after every callback. Each
clip's job keeps `[playhead - behind, playhead + ahead]` resident, nearest blocks
first, and evicts blocks outside that window unless they are pinned or
cached. A seek moves the window: blocks already resident stay, a new
generation invalidates the rest, and decoding restarts at the target.

### Seek-start cache and loops

```btrc
clip.addCue(0LL);              // song start; open adds this one by itself
clip.addCue(loopStartFrame);   // keep the first cueSeconds decoded
clip.removeCue(loopStartFrame);
clip.pin(loopStart, loopEnd);  // keep a loop region resident, up to pinSeconds
clip.unpin();
```

A seek to a cue plays at once from the cache while the decoder catches up
behind it. A pinned loop never touches the decoder while it repeats, so loops
are gapless.

`clip.residency()` returns a `StreamingClipResidency` snapshot (resident
block ranges, decode lead in frames, starvations) for a waveform overview or
a buffering indicator. It never blocks.

### Without the transport

An engine with its own graph, such as a DAW's, reads a stream directly. The
reader is plain data for the audio thread:

```btrc
StreamingClipReader reader = clip.reader();
// on the audio thread:
int resident = StreamingClips.read(reader, frame, channels, frames);   // @realtime
StreamingClips.setPlayhead(reader, frame + frames);                   // @realtime, steers decoding
```

`read` fills `frames` frames per channel starting at `frame`, mixing stems at
their gains. It returns how many leading frames were resident; the rest are
zeros and count as starved. An engine with many clips opens one stream per
clip; each has its own pool, and all of them decode on the shared executor.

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
