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
		i64 frames = block.frames;
		for (i64 c = 0; c < outputs.length && c < inputs.length; c += 1) {
			outputs[c].tryCopyRange(0, inputs[c], 0, frames);
		}
		self.notes.addBlock(frames);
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
            shutil.copytree(ROOT / "stdlib" / "Audio", pkg.parent, ignore=shutil.ignore_patterns("build"))
            (pkg / "Main.btrc").write_text("import Library.Audio.Devices.StreamProgress;\n\nvoid main() {\n	GapFinder gaps = GapFinder();\n"
                                           "	i64 begin = 0;\n	i64 count = 0;\n" + "\n".join(calls) + "\n}\n")
            res = build(pkg, Path(raw) / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            shown = subprocess.run([res.executable], capture_output=True, text=True, timeout=60, check=True).stdout
        self.assertEqual(shown.splitlines(), ["left out: 1", "run late: 1", "each slow: 3", "woken late: 1", "two apart: 2"])


if __name__ == "__main__":
    unittest.main()
