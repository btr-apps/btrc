"""Sound that an app records into a file of any length (`AudioRecorder`), from devices in memory.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_recording.py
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
from manifests import manifest  # noqa: E402
from tests import native_sdks  # noqa: E402
from tests.test_audio_engine import PROGRAM, STORE, EngineProgram  # noqa: E402

RECORDING = """
import Library.Audio.{AudioReader, SampleFormat};
import Library.Audio.Devices.{AudioFileBytes, AudioRecorder, AudioSystemEvents, SoundTape};
import Library.Core.Concurrency.Thread;
import Library.Core.Text.ConsoleOutput;
import Library.System.{Directory, File};

/// What a device in memory hears: each sample says which frame it is, and the second channel is the negative.
f32 numbered(i64 channel, f64 seconds) {
	f64 frame = Math.round(seconds * 48000.0) + 1.0;
	return f32((channel == 0 ? frame : -frame) / 8388608.0);
}

VirtualAudioBackend numberedDevices(i64 inputs = 2) {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128, inputs);
	devices.setSound("virtual", (channel, seconds) => numbered(channel, seconds));
	return devices;
}

/// Which frame of the device a sample is, or 0 for silence.
i64 frameOf(f32 sample) { return i64(Math.round(f64(Math.abs(sample)) * 8388608.0)); }

/// Says what a file has: its rate and channels, how many frames are silent, and whether each other sample is the one
/// that belongs there, counted from the first.
string contentOf(string path) {
	IAudioReader reader = openAudio(AudioFileBytes(path));
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < reader.channels; c += 1) { all.push(MemoryRange.allocate<f32>(reader.frameCount)); }
	i64 got = reader.read(all, 0, reader.frameCount);
	i64 first = frameOf(all[0][0]);
	i64 silent = 0;
	i64 wrong = got - reader.frameCount;
	for (i64 i = 0; i < reader.frameCount; i += 1) {
		silent += all[0][i] == 0.0 ? 1 : 0;
		wrong += all[0][i] != 0.0 && frameOf(all[0][i]) != first + i ? 1 : 0;
		for (i64 c = 1; c < reader.channels; c += 1) { wrong += Math.abs(all[c][i]) != Math.abs(all[0][i]) ? 1 : 0; }
	}
	return f"{reader.sampleRate} {reader.channels} {silent} silent {wrong} wrong";
}

i64 framesOf(string path) { return openAudio(AudioFileBytes(path)).frameCount; }

/// Plays what the inputs hear.
class Through implements IAudioCallback {
	Through() {}
	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		Vector<MemoryRange<f32>> inputs = block.inputs;
		for (i64 c = 0; c < outputs.length && c < inputs.length; c += 1) {
			outputs[c].tryCopyRange(0, inputs[c], 0, block.frames);
		}
	}
}
"""


class RecorderTests(EngineProgram):
    def record(self, body: str) -> list[str]:
        return self.run_lines(RECORDING + body)

    def test_a_record_button_makes_a_file_with_every_sample(self):
        lines = self.record("""
@ui AudioRecorder pressed(AudioEngine audio, string path, State<i64> saved) {
	return audio.recordFile(path, whenSaved = () => { saved.value += 1; });
}

void main() {
	string folder = Directory.makeTempDir();
	VirtualAudioBackend devices = numberedDevices();
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	State<i64> saved = State(0);
	for name in ["take.wav", "TAKE 2.FLAC"] {
		string path = f"{folder}/{name}";
		AudioRecorder take = pressed(audio, path, saved);
		Console.print(f"{take.isRecording} {take.isSaved} {take.seconds} {take.start == null}");
		until(devices, "three seconds", () => take.seconds > 3.0);
		until(devices, "a level", () => take.sound.inputLevel > 0.0);
		take.stop();
		Console.print(f"{take.isRecording} {take.isSaved}");
		until(devices, "the file", () => take.isSaved);
		i64 frames = framesOf(path);
		Console.print(contentOf(path));
		bool isAll = frames > 144000 && f64(frames) / 48000.0 == take.seconds;
		Console.print(f"{isAll} {take.gaps} '{take.failure}' {take.sound.state}");
		// The first frame in the file is the one that the recorder names, and it has a time.
		AudioStreamTime? start = take.start;
		if (start != null) { Console.print(f"{start.frame} {start.nanoseconds > 0}"); }
	}
	Console.print(saved.value);
}
""")
        each = ["true false 0 true", "false false", "48000 2 0 silent 0 wrong", "true 0 '' AudioStreamState.Closed",
                "0 true"]
        self.assertEqual(lines, [*each, *each, "2"])

    def test_a_stream_that_plays_records_what_it_hears_and_what_it_plays_and_goes_on(self):
        lines = self.record("""
void main() {
	string folder = Directory.makeTempDir();
	VirtualAudioBackend devices = numberedDevices();
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioStreamControls guitar = audio.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Through());
	// The recordings begin before the stream does, and wait for it.
	Vector<AudioRecorder> takes = [
		guitar.record(f"{folder}/dry.wav", channels = [1], format = SampleFormat.F32),
		guitar.record(f"{folder}/wet.flac", RecordedSound.Output),
	];
	guitar.start();
	until(devices, "a second", () => takes.filter((take) => take.seconds > 1.0).length == 2);
	// Many tracks at a time, which come and go while it plays.
	Vector<AudioRecorder> tracks = [];
	for (i64 i = 0; i < 40; i += 1) { tracks.push(guitar.record(f"{folder}/track {i}.wav", channels = [i % 2, 5])); }
	until(devices, "all tracks", () => tracks.filter((take) => take.seconds > 0.5).length == 40);
	for (i64 i = 0; i < 40; i += 2) { tracks[i].stop(); }
	until(devices, "half of them", () => tracks.filter((take) => take.isSaved).length == 20);
	f64 before = tracks[1].seconds;
	until(devices, "the others", () => tracks[1].seconds > before + 0.5);
	for (i64 i = 1; i < 40; i += 2) { tracks[i].stop(); }
	for take in takes { take.stop(); }
	until(devices, "all tracks", () => tracks.filter((take) => take.isSaved).length == 40);
	until(devices, "both takes", () => takes.filter((take) => take.isSaved).length == 2);
	Console.print(contentOf(f"{folder}/dry.wav"));
	Console.print(contentOf(f"{folder}/wet.flac"));
	i64 whole = 0;
	for (i64 i = 0; i < 40; i += 1) {
		// The stream has no sixth channel, so that one is silent.
		IAudioReader reader = openAudio(AudioFileBytes(f"{folder}/track {i}.wav"));
		MemoryRange<f32> heard = MemoryRange.allocate<f32>(reader.frameCount);
		MemoryRange<f32> silent = MemoryRange.allocate<f32>(reader.frameCount);
		reader.read([heard, silent], 0, reader.frameCount);
		bool isWhole = reader.frameCount > 0;
		for (i64 j = 0; j < reader.frameCount; j += 1) {
			bool isRight = heard[j] < 0.0 == (i % 2 == 1) && frameOf(heard[j]) == frameOf(heard[0]) + j;
			isWhole = isWhole && isRight && silent[j] == 0.0;
		}
		whole += isWhole ? 1 : 0;
	}
	Console.print(f"{whole} {guitar.state} {guitar.status.gaps}");
	AudioStreamControls speaker = audio.open(playing(), Steady(0.0));
	try { speaker.record(f"{folder}/none.wav"); } catch (IError none) { Console.print(none.message()); }
}
""")
        self.assertEqual(lines, [
            "48000 1 0 silent 0 wrong", "48000 2 0 silent 0 wrong", "40 AudioStreamState.Running 0",
            "the stream has no such sound to record"])

    def test_silence_takes_the_place_of_sound_that_the_disk_was_too_slow_for(self):
        lines = self.record("""
/// Records while the disk is too slow, and prints whether the file is as long as the take says, and what it has.
void recordLate(bool stopsMeanwhile) {
	string path = f"{Directory.makeTempDir()}/late.wav";
	VirtualAudioBackend devices = numberedDevices();
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioRecorder take = audio.recordFile(path);
	until(devices, "a second", () => take.seconds > 1.0);
	// Every thread of the pool gets a job that takes until `free` is set, as if each waited for a disk. The recorder's jobs are done
	// before that: as long as one still runs, it could write some of the sound.
	Atomic<bool> free = Atomic<bool>(false);
	Atomic<i64> held = Atomic<i64>(0);
	JobQueue<i64> others = JobQueue<i64>(JobGroup(), 256, (i64 number, RunningJob job) => {
		held.add(1);
		while (!free.get()) { Clock.sleepNanos(1000000); }
	});
	for (i64 i = 0; i < 256; i += 1) { others.add(i, JobPriority.Critical); }
	while (held.get() < Math.max(1, Thread.cpuCount() - 1)) { Clock.sleepNanos(1000000); }
	devices.run(10.0);
	if (stopsMeanwhile) { take.stop(); }
	free.set(true);
	if (!stopsMeanwhile) {
		until(devices, "what comes after it", () => take.seconds > 12.0);
		take.stop();
	}
	until(devices, "the file", () => take.isSaved);
	Console.print(f"{take.gaps} {f64(framesOf(path)) / 48000.0 == take.seconds} {take.seconds > 11.0}");
	Console.print(contentOf(path));
}

void main() {
	recordLate(false);
	recordLate(true);
}
""")
        self.assertEqual(lines[::2], ["1 true true", "1 true true"])
        for said in lines[1::2]:
            self.assertRegex(said, r"^48000 2 [1-9][0-9]* silent 0 wrong$")

    def test_a_recording_that_cant_be_or_ends_with_something_else_says_so(self):
        lines = self.record("""
void main() {
	string folder = Directory.makeTempDir();
	VirtualAudioBackend devices = numberedDevices();
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	Function<void(string, AudioRecorder)> show = (what, take) => {
		until(devices, what, () => !take.isRecording && (take.isSaved || take.failure != ""));
		Console.print(f"{what}: {take.isSaved} {take.failure.replace(folder, "")}");
	};
	File.writeText(f"{folder}/old.wav", "an old take");
	show("a name that is taken", audio.recordFile(f"{folder}/old.wav"));
	Console.print(File.readText(f"{folder}/old.wav"));
	show("another kind", audio.recordFile(f"{folder}/song.ogg"));
	show("no folder", audio.recordFile(f"{folder}/none/song.wav"));
	show("numbers with a point", audio.recordFile(f"{folder}/song.flac", format = SampleFormat.F32));
	AudioRecorder never = audio.recordFile(f"{folder}/never.wav", AudioEndpoint("missing"));
	until(devices, "a missing device", () => never.failure != "");
	Console.print(f"{never.isRecording} {never.failure}");
	never.stop();
	show("a stop before the first sound", never);
	AudioStreamControls guitar = audio.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Through());
	guitar.start();
	AudioRecorder take = guitar.record(f"{folder}/take.wav");
	until(devices, "sound", () => take.seconds > 0.5);
	guitar.stop();
	until(devices, "a stream that is stopped", () => guitar.state == AudioStreamState.Stopped);
	i64 before = framesOf(f"{folder}/take.wav");
	guitar.start();
	until(devices, "more sound", () => framesOf(f"{folder}/take.wav") > before + 20000);
	guitar.stop();
	until(devices, "another stop", () => guitar.state == AudioStreamState.Stopped);
	take.stop(); // No audio thread runs now that could take note of it.
	show("a stop while the stream is stopped", take);
	guitar.start();
	AudioRecorder last = guitar.record(f"{folder}/last.wav");
	until(devices, "sound", () => last.seconds > 0.5);
	guitar.close();
	show("the end of its stream", last);
	Console.print(contentOf(f"{folder}/last.wav"));
	devices.setMicrophoneAccess(MicrophoneAccess.Refused);
	AudioEngine other = AudioEngine(records = true, connect = () => devices);
	AudioRecorder refused = other.recordFile(f"{folder}/refused.wav");
	until(devices, "a no", () => refused.failure != "");
	Console.print(refused.failure);
	refused.stop();
	show("a stop after a no", refused);
	Vector<string> names = Directory.list(folder).map((each) => each.name);
	names.sort();
	for name in names { Console.print(name); }
}
""")
        nothing = "false nothing was recorded, so there is no file"
        self.assertEqual(lines, [
            "a name that is taken: false there is a file '/old.wav' already, and a recording doesn't replace it",
            "an old take",
            "another kind: false the name of a recording ends in .wav, .flac or .mp3, and this one is '/song.ogg'",
            lines[3],
            "numbers with a point: false a FLAC file has whole numbers for samples, and this asks for floating point",
            lines[5], f"a stop before the first sound: {nothing}", "a stop while the stream is stopped: true ",
            "the end of its stream: true ", "48000 2 0 silent 0 wrong",
            "this program may not record: the user can allow it in the settings of the system, under privacy, "
            "microphone",
            f"a stop after a no: {nothing}", "last.wav", "old.wav", "take.wav"])
        self.assertIn("none/song.wav", lines[3])
        self.assertTrue(lines[5].startswith("true "), lines[5])


class LastWriteTests(EngineProgram):
    """The program ends or is killed while it records, and another one reads the file."""

    def run_and_read(self, name: str, ending: str, kills: bool) -> tuple[int, list[str]]:
        body = RECORDING + """
void main(Vector<string> args) {
	if (args[1] == "read") {
		Console.print(f"{framesOf(args[2])} {contentOf(args[2])}");
		return;
	}
	VirtualAudioBackend devices = numberedDevices();
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioRecorder take = audio.recordFile(args[2]);
	until(devices, "two seconds", () => take.seconds > 2.0);
	Console.print(i64(take.seconds * 48000.0));
	ConsoleOutput.flush();
	""" + ending + """
}
"""
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, native_sdks.host_audio(self, Path(raw))):
            package = Path(raw) / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(
                manifest("App", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.System"))
            (package / "Main.btrc").write_text(PROGRAM + body)
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            first = subprocess.Popen([built.executable, "record", f"{raw}/{name}"], stdout=subprocess.PIPE, text=True)
            said = int(first.stdout.readline())
            if kills:
                first.kill()
            status = first.wait(120)
            first.stdout.close()
            second = subprocess.run([built.executable, "read", f"{raw}/{name}"],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual((second.returncode, second.stderr), (0, ""), second.stdout)
            self.assertEqual(status, -9 if kills else 0)
            return said, second.stdout.split()

    def test_a_file_is_whole_up_to_the_last_part_after_a_crash(self):
        for name, lost in ("crash.wav", 0), ("crash.flac", 4096):
            with self.subTest(name=name):
                said, second = self.run_and_read(name, 'until(devices, "the end", () => false);', True)
                self.assertGreaterEqual(int(second[0]), said - 6000 - lost)
                self.assertEqual(second[1:], ["48000", "2", "0", "silent", "0", "wrong"])

    def test_the_end_of_the_program_writes_the_last_sample(self):
        for name in "end.wav", "end.flac":
            with self.subTest(name=name):
                said, second = self.run_and_read(name, "", False)
                self.assertGreaterEqual(int(second[0]), said)
                self.assertEqual(second[1:], ["48000", "2", "0", "silent", "0", "wrong"])
