"""`Library.Audio.Devices` above the systems' audio libraries: streams on devices in memory, and on this machine's own.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_devices.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from tests import native_sdks  # noqa: E402
from manifests import manifest  # noqa: E402

IMPORTS = """import Library.Audio.DSP.Resampler;
import Library.Audio.DSP.IStereoSource;
import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.{AudioRing, StereoOutput};
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioDeviceHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.DeviceBackend;
import Library.Audio.Devices.VirtualAudioBackend;
import Library.Core.Concurrency.Atomic;
import Library.Core.Time.Clock;
"""

# Passes each input channel on to the output channel of the same index, and notes what the blocks say.
THROUGH = """
/// What main reads of the blocks that `Through` got.
class Notes {
	private const Atomic<f64> least = Atomic<f64>(1000.0);
	private const Atomic<f64> most = Atomic<f64>(0.0);
	private const Atomic<i64> longestBlock = Atomic<i64>(0);
	private const Atomic<i64> count = Atomic<i64>(0);
	private const f64 settled;

	/// The delay counts for sound that is heard `settledAt` seconds after the clock began, or later.
	public Notes(f64 settledAt = 0.0) { self.settled = settledAt; }

	@dsp @send public f64 leastDelay { get => self.least.get(); }
	@dsp @send public f64 mostDelay { get => self.most.get(); }
	@dsp @send public f64 settledAt { get => self.settled; }
	@dsp @send public i64 longest { get => self.longestBlock.get(); }
	@dsp @send public i64 blocks { get => self.count.get(); }

	@dsp @send void addBlock(i64 frames) {
		self.count.add(1);
		if (frames > self.longest) { self.longestBlock.set(frames); }
	}

	@dsp @send void addDelay(f64 millis) {
		if (millis < self.leastDelay) { self.least.set(millis); }
		if (millis > self.mostDelay) { self.most.set(millis); }
	}
}

class Through implements IAudioCallback {
	private const Notes notes;

	public Through(Notes notes) { self.notes = notes; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		Vector<MemoryRange<f32>> inputs = block.inputs;
		for (i64 c = 0; c < outputs.length && c < inputs.length; c += 1) {
			outputs[c].tryCopyRange(0, inputs[c], 0, block.frames);
		}
		self.notes.addBlock(block.frames);
		if (block.inputTime != 0 && block.outputTime > i64(self.notes.settledAt * 1000000000.0)) {
			self.notes.addDelay(f64(block.outputTime - block.inputTime) / 1000000.0);
		}
	}
}
"""

# How loud everything in a sound is that isn't one tone, in decibels against the tone.
NOISE = """
f64 noise(Vector<f32> samples, i64 from, i64 to, f64 step) {
	f64 cosines = 0.0;
	f64 sines = 0.0;
	f64 weight = 0.0;
	f64 span = f64(to - from);
	for (i64 i = from; i < to; i += 1) {
		f64 w = 0.5 - 0.5 * Math.cos(Math.tau() * f64(i - from) / span);
		cosines += w * f64(samples[i]) * Math.cos(step * f64(i));
		sines += w * f64(samples[i]) * Math.sin(step * f64(i));
		weight += w;
	}
	cosines *= 2.0 / weight;
	sines *= 2.0 / weight;
	f64 rest = 0.0;
	for (i64 i = from; i < to; i += 1) {
		f64 w = 0.5 - 0.5 * Math.cos(Math.tau() * f64(i - from) / span);
		f64 left = f64(samples[i]) - cosines * Math.cos(step * f64(i)) - sines * Math.sin(step * f64(i));
		rest += w * left * left;
	}
	return 10.0 * Math.log10(rest / weight / ((cosines * cosines + sines * sines) / 2.0));
}
"""


class Program(unittest.TestCase):
    def run_lines(self, body: str, *packages: str) -> list[str]:
        """Builds and runs a program with the devices' modules and `packages`, and returns the lines it prints."""
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, native_sdks.host_audio(self, Path(raw))):
            pkg = Path(raw) / "App"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(
                manifest("App", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.System", *packages))
            (pkg / "Main.btrc").write_text(IMPORTS + body)
            res = build(pkg, Path(raw) / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            return subprocess.run([res.executable], capture_output=True, text=True, timeout=120, check=True).stdout.splitlines()


class OneDeviceTests(Program):
    def test_eight_channels_in_and_out_in_one_callback_reach_it_unchanged(self):
        lines = self.run_lines(THROUGH + """
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128, 8, 8);
	backend.setSound("virtual", (channel, seconds) => f32(channel * 10000 + i64(Math.round(seconds * 48000.0)) % 10000));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Notes through = Notes();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), input = AudioEndpoint()), Through(through));
	try {
		stream.start();
		backend.run(0.5);
		Console.print(f"{stream.sampleRate} {stream.bufferFrames} {stream.inputLatency} {stream.outputLatency} {stream.xrunCount} {stream.conversions.length} {through.longest}");
		// What the microphone hears at frame 9600 comes out of the speaker two blocks later.
		string samples = "";
		for (i64 c = 0; c < 8; c += 1) {
			samples = samples + f" {backend.played("virtual", c)[9600 + 256]}";
		}
		Console.print(samples);
		Console.print(f"{through.leastDelay} {through.mostDelay}");
	} finally {
		stream.close();
	}
}
""")
        # No resampler and no ring: the samples are the ones that went in, as late as the latencies say.
        self.assertEqual(lines[0], "48000 128 128 128 0 0 128")
        self.assertEqual(lines[1].split(), [f"{c * 10000 + 9600}" for c in range(8)])
        self.assertAlmostEqual(float(lines[2].split()[0]), 2 * 128 / 48, places=3)
        self.assertAlmostEqual(float(lines[2].split()[1]), 2 * 128 / 48, places=3)

    def test_a_stream_uses_the_channels_it_chose_in_their_order(self):
        lines = self.run_lines(THROUGH + """
void refuse(AudioDeviceHost host, AudioEndpoint? output, AudioEndpoint? input) {
	try {
		host.open(AudioStreamConfig(output, input), Through(Notes())).close();
	} catch (IError e) {
		Console.print(e.message());
	}
}

void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 64, 4, 4);
	backend.plugIn(VirtualAudioBackend.device("speakers", 48000.0, 64, 0, 2));
	backend.setSound("virtual", (channel, seconds) => f32(channel + 1));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStreamConfig chosen = AudioStreamConfig(AudioEndpoint("virtual", [1, 0, 3]), AudioEndpoint("virtual", [3, 0, 1]));
	AudioStream stream = host.open(chosen, Through(Notes()));
	try {
		stream.start();
		backend.run(0.1);
		string samples = "";
		for (i64 c = 0; c < 4; c += 1) {
			samples = samples + f" {backend.played("virtual", c)[4000]}";
		}
		Console.print(samples);
	} finally {
		stream.close();
	}
	refuse(host, AudioEndpoint("speakers", [0, 2]), null);
	refuse(host, null, AudioEndpoint("speakers"));
	refuse(host, AudioEndpoint("headphones"), null);
	backend.unplug("virtual");
	refuse(host, AudioEndpoint(), null);
	try { AudioEndpoint("speakers", [1, 1]); } catch (IError e) { Console.print(e.message()); }
	try { AudioStreamConfig(); } catch (IError e) { Console.print(e.message()); }
}
""")
        self.assertEqual(lines[0].split(), ["1", "4", "0", "2"])
        self.assertEqual(lines[1:], [
            "the audio device 'Virtual speakers' has 2 output channels, and channel 2 was asked for (the first is 0)",
            "the audio device 'Virtual speakers' has no inputs",
            "there is no audio device 'headphones'",
            "there is no default audio output",
            "AudioEndpoint: channel 1 is chosen twice",
            "AudioStreamConfig: a stream needs an output, an input or both"])

    def test_what_a_device_does_not_give_is_converted_and_said(self):
        lines = self.run_lines(THROUGH + NOISE + """
class Hears implements IAudioCallback {
	private const AudioRingWriter into;
	public Hears(AudioRingWriter into) {
		self.into = into;
	}
	@dsp public void process(AudioBlock block) {
		self.into.put(block.inputs, block.frames);
	}
}

void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 480, 1, 2);
	backend.setSound("virtual", (channel, seconds) => f32(0.5 * Math.sin(Math.tau() * 1000.0 * seconds)));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream output = host.open(AudioStreamConfig(output = AudioEndpoint(), sampleRate = 44100.0), Through(Notes()));
	try {
		Console.print(f"{output.sampleRate} {output.bufferFrames}");
		for note in output.conversions { Console.print(note); }
	} finally {
		output.close();
	}

	AudioRing ring = AudioRing(1, 131072);
	AudioRingReader heard = ring.takeReader();
	Hears hears = Hears(ring.takeWriter());
	AudioStream input = host.open(AudioStreamConfig(input = AudioEndpoint(), sampleRate = 44100.0), hears);
	try {
		Console.print(f"{input.sampleRate} {input.bufferFrames}");
		for note in input.conversions { Console.print(note); }
		input.start();
		backend.run(2.0);
		Vector<MemoryRange<f32>> all = [MemoryRange.allocate<f32>(131072)];
		i64 count = heard.take(all, 131072);
		Vector<f32> samples = [];
		for (i64 i = 0; i < count; i += 1) { samples.push(all[0][i]); }
		Console.print(f"{count} {noise(samples, 1000, 80000, Math.tau() * 1000.0 / 44100.0)} {input.xrunCount}");
	} finally {
		input.close();
	}
}
""")
        self.assertEqual(lines[:6], [
            "44100 441", "the output runs at 48000 Hz and is converted from 44100 Hz",
            "44100 441", "the input runs at 48000 Hz and is converted to 44100 Hz",
            *lines[4:6]])
        count, noise, xruns = lines[4].split()
        self.assertEqual(xruns, "0")
        # Two seconds, less the block that is still being heard.
        self.assertAlmostEqual(int(count), 88200, delta=500)
        self.assertLess(float(noise), -95.0)

    def test_a_mono_output_gets_the_mean_of_a_stereo_source(self):
        lines = self.run_lines("""
class Sides implements IStereoSource {
	@dsp public void processBlock(MemoryRange<f32> outL, MemoryRange<f32> outR, i64 frames) {
		outL.tryFillRange(0.5, 0, frames);
		outR.tryFillRange(-0.25, 0, frames);
	}
}

void main() {
	Vector<i64> counts = [1, 2, 4];
	for channels in counts {
		VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 600, 0, channels);
		AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
		AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), StereoOutput(Sides()));
		try {
			stream.start();
			backend.run(0.1);
			string samples = "";
			for (i64 c = 0; c < channels; c += 1) {
				samples = samples + f" {backend.played("virtual", c)[4100]}";
			}
			Console.print(samples);
		} finally {
			stream.close();
		}
	}
}
""")
        self.assertEqual([line.split() for line in lines], [["0.125"], ["0.5", "-0.25"], ["0.5", "-0.25", "0", "0"]])


class TwoDeviceTests(Program):
    def test_an_input_on_another_clock_follows_the_output(self):
        lines = self.run_lines(THROUGH + NOISE + """
void run(f64 outRate, i64 outFrames, f64 outSpeed, f64 inRate, i64 inFrames, f64 inSpeed) {
	VirtualAudioBackend backend = VirtualAudioBackend();
	backend.plugIn(VirtualAudioBackend.device("out", outRate, outFrames, 0, 2, true), outSpeed);
	backend.plugIn(VirtualAudioBackend.device("in", inRate, inFrames, 2, 0, true), inSpeed);
	backend.setSound("in", (channel, seconds) => f32(0.5 * Math.sin(Math.tau() * 1000.0 * seconds)));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Notes through = Notes(15.0);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), input = AudioEndpoint()), Through(through));
	try {
		stream.start();
		backend.run(30.0);
		Vector<f32> heard = backend.played("out", 0);
		i64 second = i64(outRate);
		f64 total = f64(stream.inputLatency + stream.outputLatency) * 1000.0 / stream.sampleRate;
		Console.print(f"{stream.xrunCount} {through.mostDelay - through.leastDelay} {through.mostDelay} {total} {noise(heard, 25 * second, 29 * second, Math.tau() * 1000.0 / (outRate * outSpeed))}");
		Console.print(stream.conversions[0]);
	} finally {
		stream.close();
	}
}

void main() {
	run(48000.0, 128, 1.0001, 44100.0, 256, 0.9999);
	run(44100.0, 512, 0.9998, 48000.0, 64, 1.0001);
	run(48000.0, 64, 1.0, 48000.0, 64, 1.00005);
}
""")
        notes = lines[1::2]
        self.assertEqual(notes, ["the input runs at 44100 Hz and is resampled to 48000 Hz and to the output's clock",
                                 "the input runs at 48000 Hz and is resampled to 44100 Hz and to the output's clock",
                                 "the input has a clock of its own and is resampled to the output's"])
        for line in lines[::2]:
            xruns, wander, delay, announced, noise = (float(part) for part in line.split())
            # Without a correction, clocks that differ by 200 millionths drift by three milliseconds in 15 seconds.
            self.assertEqual(xruns, 0)
            self.assertLess(wander, 0.01)
            self.assertLess(delay, announced + 6.0)
            # What is left is the delay's wander of some nanoseconds.
            self.assertLess(noise, -70.0)

    def test_an_input_that_goes_is_an_xrun_and_silence_not_a_stop(self):
        lines = self.run_lines(THROUGH + """
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend();
	backend.plugIn(VirtualAudioBackend.device("out", 48000.0, 128, 0, 1, true));
	backend.plugIn(VirtualAudioBackend.device("in", 44100.0, 128, 1, 0, true), 1.0001);
	backend.setSound("in", (channel, seconds) => 0.5);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Notes through = Notes();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint("out"), input = AudioEndpoint("in")), Through(through));
	try {
		stream.start();
		backend.run(1.0);
		f32 before = backend.played("out", 0)[47000];
		backend.unplug("in");
		i64 blocks = through.blocks;
		backend.run(1.0);
		Vector<f32> heard = backend.played("out", 0);
		Console.print(f"{Math.round(f64(before) * 1000.0)} {heard[heard.length - 1]} {stream.xrunCount} {through.blocks > blocks + 300} {stream.state == AudioStreamState.Failed}");
		host.update();
		Console.print(stream.state == AudioStreamState.Failed);
		backend.plugIn(VirtualAudioBackend.device("in", 44100.0, 128, 1, 0, true), 1.0001);
		host.update();
		backend.run(1.0);
		heard = backend.played("out", 0);
		Console.print(f"{stream.state == AudioStreamState.Running} {Math.round(f64(heard[heard.length - 1]) * 1000.0)} {stream.xrunCount}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["500 0 1 true true", "true", "true 500 1"])


class ChangeTests(Program):
    def test_a_stream_on_the_default_device_moves_with_it_and_fades(self):
        lines = self.run_lines("""
/// What main reads of the blocks that `Ones` got.
class Seen {
	private const Atomic<i64> count = Atomic<i64>(0);
	private const Atomic<f64> rate = Atomic<f64>(0.0);
	private const Atomic<i64> most = Atomic<i64>(0);
	public Seen() {}
	@dsp @send public i64 blocks { get => self.count.get(); }
	@dsp @send public f64 lastRate { get => self.rate.get(); }
	@dsp @send public i64 longest { get => self.most.get(); }
	@dsp @send void add(f64 rate, i64 maxFrames) {
		self.rate.set(rate);
		self.most.set(maxFrames);
		self.count.add(1);
	}
}

class Ones implements IAudioCallback {
	private const Seen seen;
	public Ones(Seen seen) { self.seen = seen; }
	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		for (i64 c = 0; c < outputs.length; c += 1) {
			outputs[c].tryFillRange(1.0, 0, block.frames);
		}
		self.seen.add(block.sampleRate, block.maxFrames);
	}
}

/// The largest step between two samples that a device played, and what it played last.
string steps(Vector<f32> samples) {
	f32 largest = 0.0;
	f32 before = 0.0;
	for sample in samples {
		largest = Math.max(largest, f32(Math.absFloat(f64(sample - before))));
		before = sample;
	}
	return f"{largest <= 0.0051} {before}";
}

void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128, 0, 2);
	backend.plugIn(VirtualAudioBackend.device("headphones", 44100.0, 256, 0, 2));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Seen follows = Seen();
	AudioStream following = host.open(AudioStreamConfig(output = AudioEndpoint(channels = [0])), Ones(follows));
	AudioStream? staying = null;
	try {
		staying = host.open(AudioStreamConfig(output = AudioEndpoint("virtual", [1])), Ones(Seen()));
		following.start();
		staying.start();
		backend.run(0.2);
		Console.print(f"{host.update()} {follows.lastRate} {follows.longest} {backend.played("virtual", 0)[9000]}");
		backend.setDefault("headphones", false);
		Console.print(f"{host.update()} {host.update()}");
		i64 blocks = follows.blocks;
		i64 stayed = backend.played("virtual", 1).length;
		backend.run(0.2);
		AudioDevice? now = following.output;
		Console.print(f"{follows.blocks > blocks} {follows.lastRate} {follows.longest} {following.xrunCount} {now == null ? "none" : now.id}");
		Console.print(steps(backend.played("virtual", 0)));
		Console.print(f"{backend.played("headphones", 0)[17000]} {backend.played("virtual", 1).length > stayed}");
		following.stop();
		Console.print(steps(backend.played("headphones", 0)));
	} finally {
		following.close();
		staying?.close();
	}
}
""")
        self.assertEqual(lines[0], "false 48000 128 1")
        self.assertEqual(lines[1], "true false")
        self.assertEqual(lines[2], "true 48000 128 0 headphones")
        # The old device's sound ends in silence, without a step.
        self.assertEqual(lines[3], "true 0")
        self.assertEqual(lines[4], "1 true")
        self.assertEqual(lines[5], "true 0")

    def test_a_stream_without_updates_fails_when_its_device_goes(self):
        lines = self.run_lines(THROUGH + """
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), Through(Notes()));
	try {
		Console.print(f"{stream.state == AudioStreamState.Stopped} {stream.time.nanoseconds}");
		stream.start();
		backend.run(0.02);
		Console.print(f"{stream.blockCount} {stream.time.frame} {stream.time.nanoseconds}");
		backend.unplug("virtual");
		Console.print(stream.state == AudioStreamState.Failed);
		stream.stop();
		try { stream.start(); } catch (StateError e) { Console.print(e.message()); }
		Console.print(f"{host.update()} {stream.state == AudioStreamState.Failed} {host.defaultOutput() == null}");
	} finally {
		stream.close();
	}

	AudioDeviceHost none = AudioDeviceHost.withBackend(UnsupportedAudioBackend(AudioBackendKind.WebAudio, "no audio here"));
	try {
		none.open(AudioStreamConfig(output = AudioEndpoint()), Through(Notes())).close();
	} catch (AudioUnsupportedError e) {
		Console.print(e.message());
	}
}
""")
        # Block 7 is due after 7 * 128 frames and is heard one block later; the virtual clock starts at one second.
        self.assertEqual(lines, ["true 0", f"7 768 {1000000000 + 8 * 128 * 1000000000 // 48000}", "true", "the audio stream has no device, and AudioDeviceHost.update looks for one: its device is gone",
                                 "true true true", "no audio here"])


# A backend that counts how often it lists its devices, and can fail to.
COUNTING = """
class Counting implements IAudioDeviceBackend {
	public VirtualAudioBackend devicesOf = VirtualAudioBackend.simple(48000.0, 128, 0, 2);
	public i64 listings = 0;
	public i64 failures = 0;

	@realtime public AudioBackendKind kind { get => AudioBackendKind.Virtual; }
	public string name { get => "Counting"; }

	public Vector<AudioDevice> devices() {
		self.listings += 1;
		if (self.failures > 0) {
			self.failures -= 1;
			throw StateError("a device went away while it was listed");
		}
		return self.devicesOf.devices();
	}

	public i64 deviceVersion() {
		return self.devicesOf.deviceVersion();
	}

	public bool runsTogether(DeviceRequest request) {
		return self.devicesOf.runsTogether(request);
	}

	public DeviceStream open(DeviceRequest request) {
		return self.devicesOf.open(request);
	}
}
"""


class UpdateTests(Program):
    def test_a_stream_keeps_its_rate_and_its_longest_block_when_it_moves(self):
        lines = self.run_lines("""import Library.Audio.DSP.SignalGraph;

void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128, 0, 2);
	backend.plugIn(VirtualAudioBackend.device("headphones", 44100.0, 1024, 0, 2));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	SignalGraph graph = SignalGraph(48000.0);
	graph.connect(graph.addSineOsc(1000.0, 0.5), graph.addOutput());
	graph.prepare(128);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), StereoOutput(graph.takePlayer()));
	try {
		stream.start();
		backend.run(0.1);
		Console.print(f"{stream.sampleRate} {stream.bufferFrames} {stream.conversions.length}");
		backend.setDefault("headphones", false);
		bool changed = host.update();
		i64 before = backend.played("headphones", 0).length;
		backend.run(1.1);
		Vector<f32> heard = backend.played("headphones", 0);
		i64 waves = 0;
		// The virtual device plays at the rate of its stream, as if the system converted it.
		for (i64 i = heard.length - 48000; i < heard.length; i += 1) {
			waves += heard[i - 1] < 0.0 && heard[i] >= 0.0 ? 1 : 0;
		}
		Console.print(f"{changed} {stream.sampleRate} {stream.bufferFrames} {waves}");
		for note in stream.conversions { Console.print(note); }
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["48000 128 0", "true 48000 128 1000", "the output runs at 44100 Hz and is converted from 48000 Hz",
                                 "the device takes 1115 frames at a time, which the callback gets in blocks of 128 at most"])

    def test_a_change_is_not_lost_when_the_devices_cannot_be_listed(self):
        lines = self.run_lines(THROUGH + COUNTING + """
void main() {
	Counting backend = Counting();
	backend.devicesOf.plugIn(VirtualAudioBackend.device("headphones", 48000.0, 128, 0, 2));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), Through(Notes()));
	try {
		backend.devicesOf.setDefault("headphones", false);
		backend.failures = 1;
		try { host.update(); } catch (StateError e) { Console.print(e.message()); }
		bool changed = host.update();
		AudioDevice? now = stream.output;
		Console.print(f"{changed} {now == null ? "none" : now.id} {host.update()}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["a device went away while it was listed", "true headphones false"])

    def test_a_failed_stream_does_not_list_the_devices_at_each_update(self):
        lines = self.run_lines(THROUGH + COUNTING + """
void main() {
	Counting backend = Counting();
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint("virtual")), Through(Notes()));
	try {
		AudioDevice device = backend.devices()[0];
		backend.devicesOf.unplug("virtual");
		host.update();
		backend.listings = 0;
		i64 start = Clock.monotonicMillis();
		for (i64 i = 0; i < 1000; i += 1) { host.update(); }
		Clock.sleepMillis(1200);
		host.update();
		i64 tries = backend.listings;
		// A new pause starts after 250 ms, 500 ms, 1 s and so on.
		i64 most = 2 + (Clock.monotonicMillis() - start) / 250;
		Console.print(f"{tries > 0} {tries <= most}");
		backend.devicesOf.plugIn(device);
		Console.print(f"{host.update()} {backend.listings - tries} {stream.state == AudioStreamState.Stopped}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["true true", "true 1 true"])


# Plays 1 on every channel, and measures how smooth a device's sound is.
ONES = """
class Ones implements IAudioCallback {
	/// The last sample that came in.
	private const Atomic<f32> heard;

	public Ones(Atomic<f32> heard) { self.heard = heard; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		for (i64 c = 0; c < outputs.length; c += 1) {
			outputs[c].tryFillRange(1.0, 0, block.frames);
		}
		Vector<MemoryRange<f32>> inputs = block.inputs;
		for (i64 c = 0; c < inputs.length; c += 1) {
			MemoryRange<f32> samples = inputs[c];
			i64 last = block.frames - 1;
			if (last >= 0 && last < samples.length) {
				self.heard.set(samples[last]);
			}
		}
	}
}

/// The largest step between two samples that a device played.
f32 largestStep(Vector<f32> samples) {
	f32 largest = 0.0;
	f32 before = 0.0;
	for sample in samples {
		largest = Math.max(largest, f32(Math.absFloat(f64(sample - before))));
		before = sample;
	}
	return largest;
}

/// Speakers and a microphone on clocks of their own.
VirtualAudioBackend twoClocks() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128, 0, 2);
	backend.plugIn(VirtualAudioBackend.device("mic", 48000.0, 128, 1, 0, true), 1.0001);
	backend.setSound("mic", (channel, seconds) => f32(0.25));
	return backend;
}
"""


class ReviewTests(Program):
    def test_a_pause_of_a_stream_on_two_clocks_is_no_gap(self):
        lines = self.run_lines(ONES + """
void main() {
	VirtualAudioBackend backend = twoClocks();
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Atomic<f32> last = Atomic<f32>(0.0);
	AudioStream stream = host.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Ones(last));
	try {
		i64 heard = 0;
		for (i64 i = 0; i < 10; i += 1) {
			stream.start();
			backend.run(0.2);
			heard += Math.absFloat(f64(last.get()) - 0.25) < 0.001 ? 1 : 0;
			stream.stop();
			backend.run(0.5);
		}
		Console.print(f"{heard} {stream.xrunCount}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["10 0"])

    def test_the_output_fades_when_only_the_input_goes(self):
        lines = self.run_lines(ONES + """
void main() {
	VirtualAudioBackend backend = twoClocks();
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	Atomic<f32> last = Atomic<f32>(0.0);
	AudioStream stream = host.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Ones(last));
	try {
		stream.start();
		backend.run(0.2);
		backend.unplug("mic");
		backend.plugIn(VirtualAudioBackend.device("other mic", 48000.0, 128, 1, 0, true));
		bool changed = host.update();
		backend.run(0.2);
		AudioDevice? input = stream.input;
		Console.print(f"{changed} {input == null ? "none" : input.id} {stream.state == AudioStreamState.Running} {largestStep(backend.played("virtual", 0)) <= 0.0051}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["true other mic true true"])

    def test_a_stream_says_why_it_cannot_move(self):
        lines = self.run_lines(ONES + """
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 128, 0, 8);
	backend.plugIn(VirtualAudioBackend.device("headphones", 48000.0, 128, 0, 2));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(AudioEndpoint(channels = [6, 7])), Ones(Atomic<f32>(0.0)));
	try {
		Console.print(f"[{stream.failure}]");
		backend.setDefault("headphones", false);
		Console.print(f"{host.update()} {stream.state == AudioStreamState.Failed} {stream.failure}");
		try { stream.start(); } catch (StateError e) { Console.print(e.message()); }
		backend.setDefault("virtual", false);
		Console.print(f"{host.update()} {stream.state == AudioStreamState.Stopped} [{stream.failure}]");
	} finally {
		stream.close();
	}
}
""")
        why = "the audio device 'Virtual headphones' has 2 output channels, and channel 6 was asked for (the first is 0)"
        self.assertEqual(lines, ["[]", f"true true {why}",
                                 f"the audio stream has no device, and AudioDeviceHost.update looks for one: {why}", "true true []"])

    def test_channels_say_where_they_play_and_stereo_goes_to_the_front(self):
        lines = self.run_lines("""
class Sides implements IStereoSource {
	@dsp public void processBlock(MemoryRange<f32> outL, MemoryRange<f32> outR, i64 frames) {
		outL.tryFillRange(0.5, 0, frames);
		outR.tryFillRange(-0.25, 0, frames);
	}
}
class Places implements IAudioCallback {
	private const Atomic<bool> found;
	public Places(Atomic<bool> found) { self.found = found; }
	@dsp public void process(AudioBlock block) {
		Vector<AudioChannelPosition> places = block.outputPositions;
		bool areRight = places.length == 2;
		for (i64 i = 0; i < places.length; i += 1) {
			areRight = areRight && places[i] == (i == 0 ? AudioChannelPosition.FrontRight : AudioChannelPosition.BackLeft);
		}
		self.found.set(areRight);
	}
}
string heard(VirtualAudioBackend backend) {
	string samples = "";
	for (i64 c = 0; c < 4; c += 1) { samples = samples + f" {backend.played("square", c)[4100]}"; }
	return samples;
}
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend();
	AudioDeviceChannels square = AudioDeviceChannels(AudioDeviceChannels.numbered(4), [48000.0], 48000.0, 128, isDefault = true, positions = [
		AudioChannelPosition.BackLeft, AudioChannelPosition.BackRight, AudioChannelPosition.FrontRight, AudioChannelPosition.FrontLeft]);
	backend.plugIn(AudioDevice("square", "Square", AudioDeviceChannels.none(), square));
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stereo = host.open(AudioStreamConfig(AudioEndpoint()), StereoOutput(Sides()));
	try {
		stereo.start();
		backend.run(0.1);
	} finally {
		stereo.close();
	}
	Console.print(heard(backend));
	Atomic<bool> areRight = Atomic<bool>(false);
	AudioStream two = host.open(AudioStreamConfig(AudioEndpoint(channels = [2, 0])), Places(areRight));
	try {
		two.start();
		backend.run(0.1);
	} finally {
		two.close();
	}
	Console.print(areRight.get());
	AudioDeviceChannels unknown = AudioDeviceChannels(AudioDeviceChannels.numbered(3), [48000.0], 48000.0, 128);
	Console.print(f"{unknown.positions.filter((p) => p == AudioChannelPosition.Unknown).length} {unknown.stereoLeft} {unknown.stereoRight}");
}
""")
        self.assertEqual([lines[0].split(), *lines[1:]], [["0", "0", "-0.25", "0.5"], "true", "3 0 1"])


class ResamplerTests(Program):
    def test_the_resampler_is_as_quiet_and_as_quick_as_it_says(self):
        lines = self.run_lines(NOISE + """
void main() {
	Vector<f64> rates = [44100.0, 48000.0];
	Vector<f64> tones = [1000.0, 15000.0, 20000.0];
	for from in rates {
		f64 to = from == 44100.0 ? 48000.0 : 44100.0;
		for hertz in tones {
			ResamplerQuality quality = hertz < 20000.0 ? ResamplerQuality.Live : ResamplerQuality.Mix;
			MemoryRange<f32> tone = MemoryRange.allocate<f32>(i64(from));
			for (i64 i = 0; i < tone.length; i += 1) {
				tone[i] = f32(0.5 * Math.sin(Math.tau() * hertz * f64(i) / from));
			}
			MemoryRange<f32> converted = Resampler.convert(tone, from, to, quality);
			Vector<f32> samples = [];
			f32 loudest = 0.0;
			for (i64 i = 0; i < converted.length; i += 1) {
				samples.push(converted[i]);
				loudest = i > 2000 && i < converted.length - 2000 ? Math.max(loudest, converted[i]) : loudest;
			}
			Console.print(f"{converted.length} {noise(samples, 2000, samples.length - 2000, Math.tau() * hertz / to)} {loudest}");
		}
	}
	for quality in [ResamplerQuality.Live, ResamplerQuality.Mix] {
		Console.print(f"{Resampler(44100.0, 48000.0, 1, quality).latencyFrames} {Resampler(48000.0, 44100.0, 1, quality).latencyFrames}");
	}
}
""")
        # Images and aliases of the tone are part of the noise.
        for line, length, limit in zip(lines, (48000, 48000, 48000, 44100, 44100, 44100), (-95.0, -95.0, -100.0) * 2, strict=False):
            count, noise, loudest = line.split()
            self.assertEqual(int(count), length)
            self.assertLess(float(noise), limit)
            self.assertAlmostEqual(float(loudest), 0.5, delta=0.01)
        self.assertEqual(lines[6:], ["16 18", "48 54"])


class GapTests(unittest.TestCase):
    def test_blocks_that_a_late_one_delays_belong_to_its_gap(self):
        # When each cycle of 5333 us was due, when its callback began and ended, and how many cycles the clock left out:
        # as measured with PipeWire, whose driver either leaves out what it missed or runs it late.
        cycles = {
            "left out": [(37, 61, 0), (45, 20889, 0), (4914, 4935, 2), (24, 42, 0)],
            "run late": [(77, 104, 0), (839, 21536, 0), (16268, 16289, 0), (10978, 10992, 0), (5679, 5694, 0), (380, 395, 0)],
            "each slow": [(37, 61, 0), (41, 7020, 0), (1690, 8700, 0), (3370, 10300, 0), (4970, 4990, 0)],
            "woken late": [(37, 61, 0), (9100, 9120, 0), (3800, 3820, 0), (30, 50, 0)],
            "two apart": [(45, 20889, 0), (4914, 4935, 2), (24, 42, 0), (40, 20534, 0), (4806, 4826, 2)],
        }
        calls = []
        for name, times in cycles.items():
            calls.append(f'	begin = 0;\n	count = 0;\n	gaps = GapFinder();')
            for woke, ended, skipped in times:
                calls.append(f"	begin += {5333 * (skipped + 1)};\n	count += gaps.startsGap(begin * 1000, 5333000, (begin + {woke}) * 1000, "
                             f"(begin + {ended}) * 1000, {str(skipped > 0).lower()}) ? 1 : 0;")
            calls.append(f'	Console.print(f"{name}: {{count}}");')
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, native_sdks.host_audio(self, Path(raw))):
            # The class belongs to the package, so the program is a copy of it with a `main`.
            pkg = Path(raw) / "Audio" / "Devices"
            shutil.copytree(ROOT / "stdlib" / "Audio", pkg.parent)
            (pkg / "Main.btrc").write_text("import Library.Audio.Devices.StreamProgress;\n\nvoid main() {\n	GapFinder gaps = GapFinder();\n"
                                           "	i64 begin = 0;\n	i64 count = 0;\n" + "\n".join(calls) + "\n}\n")
            res = build(pkg, Path(raw) / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            shown = subprocess.run([res.executable], capture_output=True, text=True, timeout=60, check=True).stdout
        self.assertEqual(shown.splitlines(), ["left out: 1", "run late: 1", "each slow: 3", "woken late: 1", "two apart: 2"])


if __name__ == "__main__":
    unittest.main()
