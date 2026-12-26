"""The bridge between an input and an output that are two devices, when one of them isn't on time.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_bridge.py
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_audio_devices import THROUGH, Program
from tests.test_audio_graph import _thread_sanitizer

# Two devices, "in" and "out", whose audio threads call back in exactly the order and with exactly the times that the test
# lays down. Blocks that are due at the same time run side by side. Nothing but a count of finished blocks goes between the
# two threads, and without any order for the memory around it, so that ThreadSanitizer sees each access that the bridge
# itself doesn't put in order.
BY_HAND = """
import Library.Core.Concurrency.{AtomicSlot, Task};

const f64 RATE = 48000.0;
const i64 STEP_VALUES = 6;

class ByHandStream extends DeviceStream {
	private const AtomicSlot<DeviceCallback> slot;

	ByHandStream(AtomicSlot<DeviceCallback> slot, DeviceFormat format) {
		super(format);
		self.slot = slot;
	}

	public override void start(@exclusive DeviceCallback callback) {
		self.slot.tryPut(callback);
	}

	@exclusive @noThrow @send public override DeviceCallback? stop() {
		return self.slot.tryTake();
	}

	@closes @noThrow @send public override void close() {}
}

/// The steps of one thread among those of both. Each brings or takes a block, and begins when all that are due before it have
/// ended. Its numbers are its frames, when it begins, when its first frame passes the microphone or the speaker, that frame's
/// number, whether it's the input's, and how many steps are due before it. Only the output thread gets `played`.
void runSteps(AtomicSlot<DeviceCallback> slot, const MemoryRange<i64> values, i64 count, MemoryRange<f32>? played, Atomic<i64> ended) {
	DeviceCallback? callback = slot.tryTake();
	if (callback == null) {
		throw StateError("the device has no callback");
	}
	bool isInput = played == null;
	for (i64 i = 0; i < count; i += 1) {
		i64 at = i * STEP_VALUES;
		if ((values[at + 4] == 1) != isInput) {
			continue;
		}
		while (ended.get(MemoryOrder.Relaxed) < values[at + 5]) {}
		i64 frames = values[at];
		i64 now = values[at + 1];
		i64 time = values[at + 2];
		if (played == null) {
			callback.input.fill(0.25);
			callback.process(frames, now, time, 0);
		} else {
			callback.process(frames, now, 0, time);
			i64 number = values[at + 3];
			for (i64 frame = 0; frame < frames; frame += 1) {
				played[number + frame] = callback.output[frame];
			}
		}
		ended.add(1, MemoryOrder.Relaxed);
	}
	slot.tryPut(callback);
}

class ByHandBackend implements IAudioDeviceBackend {
	/// The callbacks of the two devices, while they run.
	const AtomicSlot<DeviceCallback> plays = AtomicSlot<DeviceCallback>();
	const AtomicSlot<DeviceCallback> records = AtomicSlot<DeviceCallback>();
	/// What the output played, from its first frame on.
	MemoryRange<f32> played = MemoryRange.allocate<f32>(48000 * 10);
	i64 block;
	i64 longestBlock;
	/// The next frame of each device.
	i64 inputFrame = 0;
	i64 outputFrame = 0;

	ByHandBackend(i64 block, i64 longestBlock) {
		self.block = block;
		self.longestBlock = longestBlock;
	}

	@inline @realtime public AudioBackendKind kind { get => AudioBackendKind.Virtual; }
	public string name { get => "By hand"; }

	public Vector<AudioDevice> devices() {
		return [VirtualAudioBackend.device("in", RATE, self.block, 1, 0, true), VirtualAudioBackend.device("out", RATE, self.block, 0, 1, true)];
	}

	public i64 deviceVersion() {
		return 1;
	}

	public bool runsTogether(DeviceRequest request) {
		return false;
	}

	public DeviceStream open(DeviceRequest request) {
		bool isInput = request.input != null;
		i64 block = self.block;
		return isInput ? ByHandStream(self.records, DeviceFormat(RATE, RATE, 1, 0, block, self.longestBlock, block, 0))
			: ByHandStream(self.plays, DeviceFormat(RATE, RATE, 0, 1, block, self.longestBlock, 0, block));
	}

	static i64 nanoseconds(i64 frame) {
		// It starts at one second, because zero means that a device doesn't know the time.
		return 1000000000 + i64(f64(frame) * 1000000000.0 / RATE);
	}

	/// Lets both devices run until frame `end` in blocks of `block`. Each input block comes `late` frames after its last
	/// frame was heard.
	void run(i64 end, i64 block, i64 late = 0) {
		AtomicSlot<DeviceCallback> plays = self.plays;
		AtomicSlot<DeviceCallback> records = self.records;
		if (plays.isEmpty || records.isEmpty) {
			throw StateError("the stream doesn't run");
		}
		i64 span = Math.max(end - Math.min(self.inputFrame, self.outputFrame), 0);
		i64 blocks = (span + block - 1) / block;
		MemoryRange<i64> steps = MemoryRange.allocate<i64>(2 * blocks * STEP_VALUES);
		i64 count = 0;
		while (true) {
			i64 recorded = self.inputFrame + block + late;
			i64 due = self.outputFrame;
			bool isInput = recorded <= due;
			if (Math.min(recorded, due) >= end) {
				break;
			}
			i64 at = count * STEP_VALUES;
			i64 first = isInput ? self.inputFrame : due;
			steps[at] = block;
			steps[at + 1] = ByHandBackend.nanoseconds(isInput ? recorded : due);
			// The output's buffer is one block long.
			steps[at + 2] = ByHandBackend.nanoseconds(isInput ? first : due + block);
			steps[at + 3] = first;
			steps[at + 4] = isInput ? 1 : 0;
			// A block that is due together with the one before it doesn't wait for that one.
			bool isTogether = count > 0 && steps[at + 1] == steps[at + 1 - STEP_VALUES];
			steps[at + 5] = isTogether ? steps[at + 5 - STEP_VALUES] : count;
			count += 1;
			if (isInput) {
				self.inputFrame += block;
			} else {
				self.outputFrame += block;
			}
		}
		MemoryRange<f32> played = self.played;
		Atomic<i64> ended = Atomic<i64>(0);
		i64 all = count;
		// On failure, let the other device finish any steps that were waiting for this one.
		VoidTask input = spawn(() => {
			try {
				runSteps(records, steps, all, null, ended);
			} catch (IError error) {
				ended.set(all, MemoryOrder.Relaxed);
				throw error;
			}
		});
		try {
			VoidTask output = spawn(() => {
				runSteps(plays, steps, all, played, ended);
			});
			output.join();
		} catch (IError error) {
			ended.set(all, MemoryOrder.Relaxed);
			throw error;
		} finally {
			input.join();
		}
	}

	/// The output's thread stands still for `frames` frames, and its device goes on without it.
	void holdUpOutput(i64 frames) {
		self.outputFrame += frames;
	}

	/// How much of the last frames had the input's sound: 1 for all of it.
	f64 heard(i64 frames = 24000) {
		i64 right = 0;
		for (i64 i = self.outputFrame - frames; i < self.outputFrame; i += 1) {
			right += Math.abs(self.played[i] - 0.25) < 0.001 ? 1 : 0;
		}
		return f64(right) / f64(frames);
	}
}
"""


class BridgeTests(Program):
    def run_checked(self, body: str) -> list[str]:
        """`run_lines` with ThreadSanitizer, which ends the program with an error when it finds a race."""
        with tempfile.TemporaryDirectory() as raw:
            compiler = _thread_sanitizer(Path(raw))
            if compiler is None:
                self.skipTest("no compiler here links a program with ThreadSanitizer that runs")
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                try:
                    return self.run_lines(THROUGH + BY_HAND + body)
                except subprocess.CalledProcessError as failed:
                    raise AssertionError(f"exit {failed.returncode}\n{failed.stdout}\n{failed.stderr[:4000]}") from None

    def test_the_input_goes_on_after_the_output_was_held_up(self):
        lines = self.run_checked("""
void main() {
	ByHandBackend backend = ByHandBackend(128, 128);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), input = AudioEndpoint()), Through(Notes()));
	try {
		stream.start();
		backend.run(48000, 128);
		Console.print(f"{backend.heard()} {stream.xrunCount}");
		backend.holdUpOutput(4800);
		backend.run(48000 * 3, 128);
		Console.print(f"{backend.heard()} {stream.xrunCount}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["1 0", "1 1"])

    def test_an_input_that_is_late_at_first_is_not_read_before_it_is_written(self):
        lines = self.run_checked("""
void main() {
	for (i64 round = 0; round < 40; round += 1) {
		ByHandBackend backend = ByHandBackend(128, 128);
		AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
		AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), input = AudioEndpoint()), Through(Notes()));
		try {
			stream.start();
			backend.run(1280, 128);
			backend.run(3840, 128, round % 5 * 128);
			backend.run(9600, 128);
			Console.print(f"{backend.heard(4800)} {stream.xrunCount}");
		} finally {
			stream.close();
		}
	}
}
""")
        self.assertEqual(lines, ["1 0"] * 40)

    def test_the_input_goes_on_when_the_cycle_of_the_devices_grows(self):
        lines = self.run_checked("""
void main() {
	ByHandBackend backend = ByHandBackend(64, 4096);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), input = AudioEndpoint()), Through(Notes()));
	try {
		stream.start();
		backend.run(48000, 64);
		Console.print(f"{backend.heard()} {stream.xrunCount} {host.update()}");
		i64 latency = stream.outputLatency;
		backend.run(48000 * 4, 1024);
		Console.print(f"{backend.heard()} {stream.xrunCount} {host.update()} {host.update()}");
		Console.print(f"{latency} {stream.outputLatency}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["1 0 false", "1 1 true false", "64 1024"])
