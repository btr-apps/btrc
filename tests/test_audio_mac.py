"""How Library.Audio.Devices handles an audio unit of macOS: what it gives a slice, and that no slice uses a unit after its end.

No test here opens an input, because that is a recording."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from shared_tools import thread_sanitizer
from tests.test_audio_graph import DEVICE_IMPORTS, ROOT, _run
from manifests import tables

BUFFER_LISTS = """#include <CoreAudioTypes/CoreAudioBaseTypes.h>
#include <AudioToolbox/AUComponent.h>
static float samples_of_channel[2][3] = { { 9, 9, 9 }, { 9, 9, 9 } };
static float samples_of_both[6] = { 9, 9, 9, 9, 9, 9 };
static inline AudioBufferList *two_buffers(void) {
    static struct { UInt32 count; AudioBuffer buffers[2]; } list = { 2, {
        { 1, sizeof samples_of_channel[0], samples_of_channel[0] }, { 1, sizeof samples_of_channel[1], samples_of_channel[1] } } };
    return (AudioBufferList *)&list;
}
static inline AudioBufferList *one_buffer(void) {
    static AudioBufferList list = { 1, { { 2, sizeof samples_of_both, samples_of_both } } };
    return &list;
}
static inline AudioUnitRenderActionFlags *no_flags(void) { return 0; }
static inline const AudioTimeStamp *no_time(void) { return 0; }
static inline double sample_of(int channel, int frame) { return samples_of_channel[channel][frame]; }
static inline double sample_of_both(int index) { return samples_of_both[index]; }
"""

IMPORTS = """import Library.Audio.Devices.Apple.RawAudioUnit;
import Library.Audio.Devices.CoreAudioBackend;
import Library.Audio.Devices.CoreAudioConstants;
import Library.Audio.Devices.CoreAudioEndpoint;
import Library.Audio.Devices.DeviceBackend;
import Library.Audio.Devices.StreamProgress;
import Library.Core.Concurrency.{Atomic, AtomicSlot};
import Library.Core.Time.Clock;

/// Plays 0.25 on the left and 0.5 on the right.
class Halves extends DeviceCallback {
	private const Atomic<i64> calls;

	Halves(Atomic<i64> calls, StreamProgress progress, i64 inputs = 0) {
		super(MemoryRange.allocate<f32>(inputs * 4), MemoryRange.allocate<f32>(8), progress);
		self.calls = calls;
	}

	@dsp public override void process(i64 frames, i64 now, i64 inputTime, i64 outputTime) {
		self.calls.add(1);
		MemoryRange<f32> packed = self.output;
		for (i64 i = 0; i < packed.length; i += 1) {
			packed[i] = i < frames * 2 ? (i % 2 == 0 ? 0.25 : 0.5) : 7.0;
		}
	}
}

AudioUnitHandle unitWithoutDevice() {
	AudioComponentDescription wanted =
		AudioComponentDescription(kAudioUnitType_Output(), 0x67656E72, kAudioUnitManufacturer_Apple());
	AudioComp? component = AudioComponentFindNext(null, wanted);
	AudioUnitHandle? unit = component == null ? null : AudioComponentInstanceNew(component);
	if (unit == null) {
		throw StateError("this Mac has no unit without a device");
	}
	return unit;
}
"""


@unittest.skipUnless(sys.platform == "darwin", "needs CoreAudio")
class AudioUnitTests(unittest.TestCase):
    def run_inside(self, code: str) -> list[str]:
        """Runs a program that is a copy of the package with a `main`, because the package keeps its audio units to itself."""
        with tempfile.TemporaryDirectory() as raw:
            pkg = Path(raw) / "Audio" / "Devices"
            shutil.copytree(ROOT / "stdlib" / "Audio", pkg.parent, ignore=shutil.ignore_patterns("build"))
            uses = (pkg / "btrc.toml").read_text()
            self.assertEqual(uses.count(', "Library.Audio.Devices.Apple"'), 1)
            (pkg / "btrc.toml").write_text(uses.replace(', "Library.Audio.Devices.Apple"', "")
                                           + '\n[dependencies]\n"Library.Audio.Devices.Apple" = { path = "Apple" }\n')
            bindings = pkg / "Apple"
            (bindings / "buffer_lists.h").write_text(BUFFER_LISTS)
            manifest = (bindings / "btrc.toml").read_text()
            bound, first = 'symbols = [\n\t"AudioComponentFindNext", ', "[native.bindings.overrides.AudioComponentInstanceNew]"
            self.assertEqual((manifest.count(bound), manifest.count(first)), (1, 1))
            names = ("two_buffers", "one_buffer", "no_time", "no_flags", "sample_of", "sample_of_both")
            tables(bindings, manifest.replace(
                bound, 'header = ["buffer_lists.h"]\nsymbols = [\n\t' + "".join(f'"{name}", ' for name in names)
                + '"AudioComponentFindNext", ').replace(
                first, f'[native.bindings.overrides.no_flags]\nresult = "view:ForeignWriteView"\n\n{first}'))
            own = [line for line in code.splitlines() if line.startswith("import ")]
            rest = "\n".join(line for line in code.splitlines() if not line.startswith("import "))
            (pkg / "Main.btrc").write_text("\n".join([*own, IMPORTS]) + rest)
            res = build(pkg, Path(raw) / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            ran = subprocess.run([res.executable], capture_output=True, text=True, timeout=120)
            self.assertEqual(ran.returncode, 0, f"{ran.stdout}\n{ran.stderr[:4000]}")
        return ran.stdout.splitlines()

    def thread_sanitizer(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return thread_sanitizer(self, Path(folder.name))

    def test_an_app_cannot_name_the_audio_unit(self):
        # The bindings are a package of their own, which `Library.Audio.Devices` uses and its apps don't.
        for module, name, error in (
                ("Library.Audio.Devices.Apple.RawAudioUnit", "AudioUnitHandle",
                 "error E0112: there's no module 'Library.Audio.Devices.Apple.RawAudioUnit'"),
                ("Library.Audio.Devices.CoreAudioBackend", "CoreAudioStream", "error E0102: unknown type 'CoreAudioStream'")):
            with self.assertRaises(AssertionError) as refused:
                _run(f"import {module};\nvoid main() {{\n\t{name}? found = null;\n\tConsole.print(found == null);\n}}\n")
            self.assertIn(error, str(refused.exception))

    def test_macos_says_when_a_device_comes_and_goes_and_two_engines_share_it(self):
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "Devices"
            shutil.copytree(ROOT / "tests" / "audio_mac_devices", package, ignore=shutil.ignore_patterns("build"))
            built = build(package, Path(raw) / "store", jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            ran = subprocess.run([built.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual((ran.returncode, ran.stdout.splitlines()), (0, [
                "the devices", "another device", "the device's own blocks", "short blocks", "128", "a film of another engine",
                "the guitar beside it", "128", "a stream that can't be", "the guitar after that", "128",
                "the end of the film", "the guitar alone", "128", "the end of the guitar", "the device's own blocks again",
                "true", "it's gone"]), ran.stderr)

    def test_a_slice_fills_the_buffer_of_each_channel(self):
        shown = self.run_inside("""
void main() {
	DeviceFormat format = DeviceFormat(48000.0, 48000.0, 0, 2, 4, 4, 0, 0);
	Atomic<i64> calls = Atomic<i64>(0);
	StreamProgress progress = StreamProgress();
	AtomicSlot<CoreAudioRun> slot = AtomicSlot<CoreAudioRun>();
	slot.tryPut(CoreAudioRun(unitWithoutDevice(), format, 0, 0, Halves(calls, progress)));
	runSlice(slot, no_flags(), no_time(), 2, two_buffers());
	Console.print(f"{sample_of(0, 0)} {sample_of(0, 1)} {sample_of(0, 2)} {sample_of(1, 0)} {sample_of(1, 1)} {sample_of(1, 2)}");
	runSlice(slot, no_flags(), no_time(), 2, one_buffer());
	Console.print(f"{sample_of_both(0)} {sample_of_both(1)} {sample_of_both(2)} {sample_of_both(3)} {sample_of_both(4)} {sample_of_both(5)}");
	// More frames than announced don't fit: the slice is silent, and it counts as a gap.
	runSlice(slot, no_flags(), no_time(), 5, one_buffer());
	Console.print(f"{calls.get()} {progress.missCount} {sample_of_both(0)} {sample_of_both(1)}");
	// A slice that comes when the stream doesn't run is silent as well, and counts as nothing.
	slot.tryTake();
	runSlice(slot, no_flags(), no_time(), 2, two_buffers());
	Console.print(f"{calls.get()} {progress.missCount} {sample_of(0, 0)} {sample_of(1, 1)}");
}
""")
        # Each buffer has room for three frames and gets two; the third is silent.
        self.assertEqual(shown, ["0.25 0.25 0 0.5 0.5 0", "0.25 0.5 0.25 0.5 0 0", "2 1 0 0", "2 1 0 0"])

    def test_a_slice_with_input_that_comes_late_uses_no_unit_after_the_stop(self):
        # A thread of the test stands for the system's, and never stops asking for slices. The unit leads to no device and
        # has no input, so it refuses each one: what counts is when the slice still uses it.
        with self.thread_sanitizer():
            shown = self.run_inside("""
import Library.Core.Concurrency.Task;
CoreAudioStream open(AtomicSlot<CoreAudioRun> slot, CoreAudioEndpoint endpoint) {
	AuRenderCallback unused = AuRenderCallback(
		(ForeignWriteView flags, AudioTimeStampView? time, u32 bus, u32 frames, AudioBufferListView? data) => i32(0));
	AudioUnitHandle? unit = null;
	try {
		unit = unitWithoutDevice();
	} catch (IError e) {
		unused.close();
		throw e;
	}
	return CoreAudioStream(unit, unused, slot, endpoint);
}

/// Waits until `count` has grown by twenty.
void awaitMore(Atomic<i64> count) {
	i64 before = count.get();
	while (count.get() < before + 20) {
		Clock.sleepNanos(1000);
	}
}

/// How many blocks were called after a stop or the end.
i64 lateBlocks(@closes CoreAudioStream stream, @exclusive DeviceCallback halves, Atomic<i64> calls, Atomic<i64> slices) {
	i64 late = 0;
	try {
		stream.start(halves);
		for (i64 stops = 0; stops < 3; stops += 1) {
			awaitMore(calls);
			DeviceCallback? back = stream.stop();
			i64 after = calls.get();
			awaitMore(slices);
			late += calls.get() - after;
			if (back == null) {
				throw StateError("the stream gave no callback back");
			}
			stream.start(back);
		}
	} finally {
		stream.close();
	}
	i64 last = calls.get();
	awaitMore(slices);
	return late + calls.get() - last;
}

void main() {
	i64 late = 0;
	i64 silentRounds = 0;
	for (i64 round = 0; round < 50; round += 1) {
		// Number 1 is the system itself, which tells of late blocks to whoever listens.
		CoreAudioEndpoint endpoint = CoreAudioEndpoint(0, 1, DeviceFormat(48000.0, 48000.0, 1, 2, 4, 4, 0, 0), 0, 0);
		AtomicSlot<CoreAudioRun> slot = AtomicSlot<CoreAudioRun>();
		Atomic<i64> calls = Atomic<i64>(0);
		StreamProgress progress = StreamProgress();
		Atomic<bool> ended = Atomic<bool>(false);
		Atomic<i64> slices = Atomic<i64>(0);
		ForeignWriteView flags = no_flags();
		AudioTimeStampView? time = no_time();
		AudioBufferListView? list = two_buffers();
		VoidTask system = spawn(() => {
			while (!ended.get(MemoryOrder.Acquire)) {
				runSlice(slot, flags, time, 4, list);
				slices.add(1);
			}
		});
		try {
			late += lateBlocks(open(slot, endpoint), Halves(calls, progress, 1), calls, slices);
		} finally {
			ended.set(true, MemoryOrder.Release);
			system.join();
		}
		silentRounds += progress.missCount == calls.get() ? 1 : 0;
	}
	Console.print(f"{late} {silentRounds}");
}
""")
        self.assertEqual(shown, ["0 50"])

    def test_a_refused_microphone_is_an_error_of_its_own_type(self):
        # This only reads the decision. The system asks the user when a program opens an input, which no test does.
        shown = self.run_inside("""
import Library.Audio.Devices.AppleMicrophone;
import Library.Audio.Devices.AudioDevice;

void main() {
	bool isRefused = false;
	try {
		AppleMicrophone.require();
	} catch (AudioPermissionError refused) {
		isRefused = true;
	}
	Console.print(f"{isRefused == AppleMicrophone.isRefused()} {isRefused && AppleMicrophone.isUndecided()}");
}
""")
        self.assertEqual(shown, ["true false"])

    def test_this_mac_calls_no_block_after_a_stop_or_an_end(self):
        with self.thread_sanitizer():
            lines = _run(DEVICE_IMPORTS + """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	if (host.defaultOutput() == null) {
		Console.print("no output");
		return;
	}
	i64 late = 0;
	i64 played = 0;
	for (i64 round = 0; round < 10; round += 1) {
		Counts silence = Counts();
		AudioStreamConfig config = AudioStreamConfig(output = AudioEndpoint(), bufferFrames = 128);
		AudioStream stream = host.open(config, Silence(silence));
		try {
			for (i64 start = 0; start < 3; start += 1) {
				i64 before = silence.frames;
				stream.start();
				Clock.sleepMillis(30);
				stream.stop();
				i64 after = silence.frames;
				Clock.sleepMillis(20);
				late += silence.frames - after;
				played += after > before ? 1 : 0;
			}
			stream.start();
			Clock.sleepMillis(20);
		} finally {
			stream.close();
		}
		i64 last = silence.frames;
		Clock.sleepMillis(20);
		late += silence.frames - last;
	}
	Console.print(f"{late} {played}");
}
""")
        if lines == ["no output"]:
            self.skipTest("this Mac has no audio output")
        self.assertEqual(lines, ["0 30"])


if __name__ == "__main__":
    unittest.main()
