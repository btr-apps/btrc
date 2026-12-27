"""`AudioEngine`: streams that an app with a window opens, starts, moves and drops without waiting, on devices in memory.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_engine.py
"""

from __future__ import annotations

import os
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

PROGRAM = """import Library.Audio.Devices.{AudioBlock, AudioDevice, AudioEngine, AudioStream, AudioStreamControls, AudioStreamStatus, VirtualAudioBackend};
import Library.Core.Concurrency.{Atomic, JobQueue, MainQueue, Task};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.Core.Time.Clock;
import Library.System.ProgramEnd;

/// Plays the same sample all the time, and adds what the input hears.
class Steady implements IAudioCallback {
	const f32 value;
	public Steady(f32 value) { self.value = value; }
	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		Vector<MemoryRange<f32>> inputs = block.inputs;
		for (i64 c = 0; c < outputs.length; c += 1) {
			if (c < inputs.length) { outputs[c].tryCopyRange(0, inputs[c], 0, block.frames); }
			else { outputs[c].tryFillRange(self.value, 0, block.frames); }
		}
	}
}

AudioStreamConfig playing(string id = "") { return AudioStreamConfig(output = AudioEndpoint(id)); }

/// Lets the devices run and the main thread take what the jobs say, until `isSo`.
void until(VirtualAudioBackend devices, string what, Function<bool()> isSo) {
	i64 end = Clock.monotonicNanos() + 20000000000;
	while (!isSo()) {
		if (Clock.monotonicNanos() > end) { throw StateError(f"it never came: {what}"); }
		devices.run(0.005);
		MainThread.waitForValues(2000000);
	}
}

/// The largest step between two samples, which a click makes.
f32 largestStep(Vector<f32> samples) {
	f32 largest = 0.0;
	f32 before = 0.0;
	for sample in samples {
		largest = Math.max(largest, Math.abs(sample - before));
		before = sample;
	}
	return largest;
}
"""


# The programs share what was built for the one before, since all but their main function is the same.
STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)


class EngineProgram(unittest.TestCase):
    # What a program imports beside the packages of sound.
    packages: tuple[str, ...] = ()

    def run_lines(self, body: str, open_files: int = 256, imports: str = "") -> list[str]:
        """Builds and runs a program, and returns the lines it prints. A leak or an error on its standard error fails.
        It can have `open_files` files open at once."""
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(
                os.environ, {**native_sdks.host_audio(self, Path(raw)), "BTRC_REPORT": "fail"}):
            package = Path(raw) / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(
                manifest("App", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.System", *self.packages))
            (package / "Main.btrc").write_text(imports + PROGRAM + body)
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            limited = ["sh", "-c", f'ulimit -n {open_files} && exec "$0"', built.executable]
            done = subprocess.run(limited, capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "TMPDIR": raw})
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            return done.stdout.splitlines()


if __name__ == "__main__":
    unittest.main()
