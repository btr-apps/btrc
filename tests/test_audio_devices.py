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
