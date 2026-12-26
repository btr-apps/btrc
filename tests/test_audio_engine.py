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


class StreamTests(EngineProgram):
    def test_a_stream_opens_starts_shows_its_levels_stops_and_ends_without_a_wait_or_a_click(self):
        lines = self.run_lines("""
@ui AudioStreamControls opened(AudioEngine audio) {
	AudioStreamControls sound = audio.open(playing(), Steady(0.5));
	sound.start();
	return sound;
}

@ui void drop(Vector<AudioStreamControls> sounds) { sounds.clear(); }

@ui AudioEngine engineOf(VirtualAudioBackend devices) { return AudioEngine(connect = () => devices); }

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	Vector<AudioStreamControls> sounds = [opened(audio)];
	AudioStreamControls first = sounds[0];
	Console.print(f"{first.state} {first.isStarted}");
	until(devices, "a running stream", () => first.state == AudioStreamState.Running);
	AudioStreamStatus status = first.status;
	Console.print(f"{status.outputName} {status.sampleRate} {status.blockFrames} {status.gaps} '{status.failure}' '{status.conversions}'");
	until(devices, "a level", () => first.level == 0.5);
	first.stop();
	Console.print(first.isStarted);
	until(devices, "a stopped stream", () => first.state == AudioStreamState.Stopped);
	Console.print(first.level);
	first.start();
	first.stop();
	first.start();
	until(devices, "a running stream", () => first.state == AudioStreamState.Running);
	first = audio.open(playing(), Steady(0.25));
	first.start();
	until(devices, "a second stream", () => first.state == AudioStreamState.Running);
	drop(sounds);
	until(devices, "only the second sound", () => {
		Vector<f32> heard = devices.played("virtual", 0);
		return heard[heard.length - 1] == 0.25;
	});
	audio.close();
	Console.print(f"{first.state} {first.isStarted}");
	until(devices, "silence", () => {
		Vector<f32> heard = devices.played("virtual", 0);
		return heard.length > 0 && heard[heard.length - 1] == 0.0;
	});
	Console.print(largestStep(devices.played("virtual", 0)) < 0.01);
}
""")
        self.assertEqual(lines, ["AudioStreamState.Opening true", "Virtual virtual 48000 128 0 '' ''", "false", "0", "AudioStreamState.Closed false", "true"])

    def test_a_stream_follows_the_devices_and_the_list_of_them_does_too(self):
        lines = self.run_lines("""
string names(AudioEngine audio) {
	Vector<string> names = [];
	IItems<AudioDevice> devices = audio.outputs;
	for (i64 i = 0; i < devices.length; i += 1) { names.push(devices.get(i).id + (devices.get(i).outputs.isDefault ? "*" : "")); }
	return string.join(names, " ");
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = AudioEngine(connect = () => devices);
	AudioStreamControls sound = audio.open(playing(), Steady(0.5));
	AudioStreamControls missing = audio.open(playing("headphones"), Steady(0.25));
	sound.start();
	missing.start();
	until(devices, "a list", () => names(audio) == "virtual*");
	Handle<AudioDevice> key = audio.outputs.keyAt(0);
	until(devices, "a failure", () => missing.state == AudioStreamState.Failed);
	Console.print(f"{missing.failure}; {missing.isStarted}");
	devices.plugIn(VirtualAudioBackend.device("headphones", 48000.0, 128, 0, 2, true));
	until(devices, "both on the headphones", () => sound.status.outputId == "headphones" && missing.state == AudioStreamState.Running && names(audio) == "virtual headphones*");
	Console.print(f"{names(audio)} {audio.outputs.placeOf(key)} '{missing.failure}'");
	sound.move(output = AudioEndpoint("virtual"));
	until(devices, "the way back", () => sound.status.outputId == "virtual" && sound.state == AudioStreamState.Running);
	devices.unplug("virtual");
	until(devices, "a lost device", () => sound.state == AudioStreamState.Failed && names(audio) == "headphones*");
	Console.print(sound.failure);
	devices.plugIn(VirtualAudioBackend.device("virtual", 48000.0, 128, 2, 2));
	until(devices, "the device again", () => sound.state == AudioStreamState.Running);
	Console.print(largestStep(devices.played("headphones", 0)) < 0.01);
}
""")
        self.assertEqual(lines, [
            "there is no audio device 'headphones'; true", "virtual headphones* 0 ''", "its device is gone", "true"])

    def test_a_stream_with_the_least_delay_has_short_blocks_until_gaps_keep_coming(self):
        lines = self.run_lines("""
void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 512);
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioStreamControls guitar = audio.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint(channels = [1]), leastDelay = true), Steady(0.0));
	devices.setSound("virtual", (channel, seconds) => f32(0.25 * f64(channel)));
	guitar.start();
	until(devices, "a running stream", () => guitar.state == AudioStreamState.Running);
	Console.print(guitar.status.blockFrames);
	until(devices, "the guitar", () => guitar.level == 0.25 && guitar.inputLevel == 0.25);
	devices.addGap("virtual");
	until(devices, "a gap", () => guitar.status.gaps == 1);
	Console.print(guitar.status.blockFrames);
	until(devices, "longer blocks", () => {
		devices.addGap("virtual");
		return guitar.status.blockFrames == 128;
	});
	Console.print(f"{guitar.state} {guitar.status.conversions}");
}
""")
        self.assertEqual(lines, ["64", "64", "AudioStreamState.Running the device takes 128 frames at a time, which the callback gets in blocks of 64 at most"])


class CostTests(EngineProgram):
    def test_the_system_is_asked_only_for_what_somebody_needs(self):
        lines = self.run_lines("""
/// Counts the questions that take a system long: which devices there are, and what the user has decided about the microphone.
class Counted implements IAudioDeviceBackend, IMicrophoneAccess {
	const VirtualAudioBackend all;
	const Atomic<i64> lists;
	const Atomic<i64> accesses;
	public const AudioBackendKind kind = AudioBackendKind.Virtual;

	@send Counted(VirtualAudioBackend devices, Atomic<i64> lists, Atomic<i64> accesses) {
		self.all = devices;
		self.lists = lists;
		self.accesses = accesses;
	}

	public string name { get => "Counted"; }
	public Vector<AudioDevice> devices() { self.lists.add(1); return self.all.devices(); }
	public i64 deviceVersion() { return self.all.deviceVersion(); }
	public bool runsTogether(DeviceRequest request) { return self.all.runsTogether(request); }
	public DeviceStream open(DeviceRequest request) { return self.all.open(request); }
	public MicrophoneAccess microphoneAccess { get { self.accesses.add(1); return self.all.microphoneAccess; } }
	public void askForMicrophone(@realtime @send Function<void(MicrophoneAccess)> answered) { self.all.askForMicrophone(answered); }
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	Atomic<i64> lists = Atomic<i64>(0);
	Atomic<i64> accesses = Atomic<i64>(0);
	AudioEngine audio = AudioEngine(connect = () => Counted(devices, lists, accesses));
	Vector<AudioStreamControls> sounds = [];
	for (i64 i = 0; i < 10; i += 1) {
		sounds.push(audio.open(playing(), Steady(0.01)));
		sounds[i].start();
	}
	until(devices, "ten streams", () => sounds.filter((each) => each.state == AudioStreamState.Running).length == 10);
	sounds[3].stop();
	until(devices, "a stop", () => sounds[3].state == AudioStreamState.Stopped);
	// The engine looks at its devices several times in this second.
	i64 end = Clock.monotonicNanos() + 1000000000;
	Function<void()> rest = () => {
		while (Clock.monotonicNanos() < end) { devices.run(0.005); MainThread.waitForValues(5000000); }
	};
	rest();
	Console.print(f"ten that play: {lists.get()} list, {accesses.get()} questions");
	i64 _length = audio.outputs.length;
	until(devices, "the list", () => audio.outputs.length == 1);
	until(devices, "the microphone", () => audio.microphone == MicrophoneAccess.Allowed);
	Console.print(f"a window that shows both: {lists.get()} list, {accesses.get()} question");
	devices.plugIn(VirtualAudioBackend.device("other", 48000.0, 128, 0, 2, false));
	until(devices, "another device", () => audio.outputs.length == 2);
	end = Clock.monotonicNanos() + 500000000;
	rest();
	Console.print(f"after another device: {accesses.get()} question");
}
""", imports="import Library.Audio.Devices.DeviceBackend;\n")
        self.assertEqual(lines, ["ten that play: 1 list, 0 questions", "a window that shows both: 1 list, 1 question", "after another device: 1 question"])


class SystemTests(EngineProgram):
    def test_a_call_and_pulled_headphones_stop_music_and_a_synth_goes_on(self):
        lines = self.run_lines("""
string states(AudioStreamControls music, AudioStreamControls synth) {
	return f"{music.state} {music.isStarted} '{music.failure}', {synth.state} {synth.isStarted} '{synth.failure}'";
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = AudioEngine(connect = () => devices);
	AudioStreamControls music = audio.open(playing(), Steady(0.25));
	AudioStreamControls synth = audio.open(AudioStreamConfig(AudioEndpoint(), purpose = AudioPurpose.Instrument), Steady(0.25));
	Function<bool()> bothRun = () => music.state == AudioStreamState.Running && synth.state == AudioStreamState.Running;
	music.start();
	synth.start();
	until(devices, "both", bothRun);
	devices.tell(AudioSystemEvent.Interrupted);
	until(devices, "a call", () => music.state == AudioStreamState.Interrupted && synth.state == AudioStreamState.Interrupted);
	Console.print(states(music, synth));
	devices.tell(AudioSystemEvent.Resumed(true));
	until(devices, "its end", bothRun);
	devices.tell(AudioSystemEvent.Interrupted);
	devices.tell(AudioSystemEvent.Resumed(false));
	until(devices, "the end of another call", () => music.state == AudioStreamState.Stopped && !music.isStarted && synth.state == AudioStreamState.Running);
	Console.print(states(music, synth));
	music.start();
	until(devices, "music again", bothRun);
	devices.tell(AudioSystemEvent.Unplugged);
	until(devices, "a quiet room", () => music.state == AudioStreamState.Stopped && !music.isStarted);
	Console.print(states(music, synth));
	devices.tell(AudioSystemEvent.Interrupted);
	until(devices, "a third call", () => synth.state == AudioStreamState.Interrupted);
	music.start(); // Whoever starts something in a call wants to hear whether it works.
	until(devices, "music in the call", () => music.state == AudioStreamState.Running);
	devices.tell(AudioSystemEvent.Returned);
	until(devices, "the synth", bothRun);
	devices.tell(AudioSystemEvent.PutAway);
	until(devices, "a quiet phone", () => music.state == AudioStreamState.Interrupted && synth.state == AudioStreamState.Interrupted);
	devices.tell(AudioSystemEvent.Interrupted); // A call that comes and ends meanwhile makes nothing play.
	devices.tell(AudioSystemEvent.Resumed(true));
	AudioStreamControls late = audio.open(playing(), Steady(0.25));
	late.start();
	until(devices, "a stream that waits too", () => late.state == AudioStreamState.Interrupted);
	Console.print(states(music, synth));
	late.close();
	devices.tell(AudioSystemEvent.Returned);
	until(devices, "the app back", bothRun);
	Console.print(largestStep(devices.played("virtual", 0)) < 0.01);
}
""", imports="import Library.Audio.Devices.{AudioPurpose, AudioSystemEvents};\n")
        self.assertEqual(lines, [
            "AudioStreamState.Interrupted true '', AudioStreamState.Interrupted true ''",
            "AudioStreamState.Stopped false '', AudioStreamState.Running true ''",
            "AudioStreamState.Stopped false '', AudioStreamState.Running true ''",
            "AudioStreamState.Interrupted true '', AudioStreamState.Interrupted true ''", "true"])

    def test_a_guitar_whose_interface_goes_waits_for_a_start_before_it_plays_through_a_speaker(self):
        lines = self.run_lines("""
void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	devices.plugIn(VirtualAudioBackend.device("interface", 48000.0, 128, 2, 2, true));
	devices.setSound("virtual", (channel, seconds) => 0.25);
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioStreamControls guitar = audio.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Steady(0.0));
	guitar.start();
	until(devices, "the guitar", () => guitar.state == AudioStreamState.Running && guitar.status.inputId == "interface");
	devices.unplug("interface");
	devices.setDefault("virtual", true);
	devices.setDefault("virtual", false);
	until(devices, "the other devices", () => guitar.state == AudioStreamState.Stopped && guitar.status.inputId == "virtual");
	Console.print(f"{guitar.isStarted} {guitar.failure}");
	Console.print(largestStep(devices.played("virtual", 0)));
	guitar.start();
	until(devices, "the microphone", () => guitar.state == AudioStreamState.Running && guitar.level == 0.25);
	Console.print(f"'{guitar.failure}'");
	guitar.stop();
	until(devices, "a stop", () => guitar.state == AudioStreamState.Stopped);
	Console.print(f"'{guitar.failure}'");
}
""")
        self.assertEqual(lines, [
            "false 'Virtual interface' is gone. A stream that plays what it records can howl on other devices, so it goes on with them only when it's started again",
            "0", "''", "''"])

    def test_nobody_looks_at_the_devices_while_nothing_plays(self):
        lines = self.run_lines("""
/// Counts how often somebody looks.
class Watched implements IAudioDeviceBackend, IAudioSystemEvents {
	const VirtualAudioBackend all;
	const Atomic<i64> looks;
	public const AudioBackendKind kind = AudioBackendKind.Virtual;

	@send Watched(VirtualAudioBackend devices, Atomic<i64> looks) {
		self.all = devices;
		self.looks = looks;
	}

	public string name { get => "Watched"; }
	public Vector<AudioDevice> devices() { return self.all.devices(); }
	public i64 deviceVersion() { self.looks.add(1); return self.all.deviceVersion(); }
	public bool runsTogether(DeviceRequest request) { return self.all.runsTogether(request); }
	public DeviceStream open(DeviceRequest request) { return self.all.open(request); }
	public void listen(@send Function<void(AudioSystemEvent)> told) { self.all.listen(told); }
	public bool isListening { get => true; }
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	Atomic<i64> looks = Atomic<i64>(0);
	AudioEngine audio = AudioEngine(connect = () => Watched(devices, looks));
	i64 _none = audio.outputs.length;
	AudioStreamControls sound = audio.open(playing(), Steady(0.25));
	AudioStreamControls missing = audio.open(playing("headphones"), Steady(0.25));
	missing.start();
	Function<void(i64)> rest = (nanoseconds) => {
		i64 end = Clock.monotonicNanos() + nanoseconds;
		while (Clock.monotonicNanos() < end) { devices.run(0.005); MainThread.waitForValues(5000000); }
	};
	sound.start();
	until(devices, "a stream", () => sound.state == AudioStreamState.Running && missing.state == AudioStreamState.Failed);
	sound.stop();
	until(devices, "a stop", () => sound.state == AudioStreamState.Stopped);
	rest(400000000); // The last look from the time when it ran.
	i64 before = looks.get();
	rest(1500000000);
	Console.print(f"{looks.get() - before} looks");
	devices.plugIn(VirtualAudioBackend.device("headphones", 48000.0, 128, 0, 2, false));
	until(devices, "the headphones", () => missing.state == AudioStreamState.Running && audio.outputs.length == 2);
}
""", imports="import Library.Audio.Devices.{AudioSystemEvents, DeviceBackend};\n")
        self.assertEqual(lines, ["0 looks"])


class PermissionTests(EngineProgram):
    def test_a_stream_that_records_waits_for_the_user_and_hears_of_a_no(self):
        lines = self.run_lines("""
void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	devices.setMicrophoneAccess(MicrophoneAccess.Undecided);
	devices.setSound("virtual", (channel, seconds) => 0.25);
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	AudioStreamControls player = audio.open(playing(), Steady(0.5));
	player.start();
	until(devices, "a player", () => player.state == AudioStreamState.Running);
	Console.print(f"{audio.microphone} {devices.questions}");
	AudioStreamControls recorder = audio.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Steady(0.0));
	recorder.start();
	until(devices, "the question", () => recorder.state == AudioStreamState.Asking);
	Console.print(f"{audio.microphone} {devices.questions} {player.state}");
	devices.setMicrophoneAccess(MicrophoneAccess.Refused);
	until(devices, "the no", () => recorder.state == AudioStreamState.Failed);
	Console.print(f"{audio.microphone} {recorder.failure}");
	devices.setMicrophoneAccess(MicrophoneAccess.Allowed);
	until(devices, "a change of mind", () => recorder.state == AudioStreamState.Running);
	until(devices, "the input", () => recorder.inputLevel == 0.25);
	Console.print(f"{audio.microphone} {devices.questions}");
}
""")
        self.assertEqual(lines, [
            "MicrophoneAccess.Undecided 0", "MicrophoneAccess.Asking 1 AudioStreamState.Running",
            "MicrophoneAccess.Refused this program may not record: the user can allow it in the settings of the system, under privacy, microphone",
            "MicrophoneAccess.Allowed 0"])


    def test_a_record_button_asks_from_its_handler_and_hears_the_answer_on_the_main_thread(self):
        lines = self.run_lines("""
/// A system whose app doesn't say why it records.
class Silent implements IAudioDeviceBackend, IMicrophoneAccess {
	const VirtualAudioBackend all = VirtualAudioBackend.simple(48000.0, 128);
	public const AudioBackendKind kind = AudioBackendKind.Virtual;

	@send Silent() {}
	public string name { get => "Silent"; }
	public Vector<AudioDevice> devices() { return self.all.devices(); }
	public i64 deviceVersion() { return self.all.deviceVersion(); }
	public bool runsTogether(DeviceRequest request) { return self.all.runsTogether(request); }
	public DeviceStream open(DeviceRequest request) { return self.all.open(request); }
	public MicrophoneAccess microphoneAccess { get => MicrophoneAccess.Undecided; }
	public void askForMicrophone(@realtime @send Function<void(MicrophoneAccess)> answered) { throw StateError("the app doesn't say why"); }
}

/// What a button does.
class RecordButton {
	const AudioEngine audio;
	Vector<MicrophoneAccess> answers = [];
	RecordButton(AudioEngine audio) { self.audio = audio; }
	@ui void press() { self.audio.askForMicrophone((access) => { self.answers.push(access); }); }
}

void press(VirtualAudioBackend devices, RecordButton button, string what) {
	button.press();
	until(devices, what, () => button.answers.length > 0);
	Console.print(f"{what}: {button.answers}, {button.audio.microphone} '{button.audio.microphoneFailure}'");
	button.answers.clear();
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	devices.setMicrophoneAccess(MicrophoneAccess.Undecided);
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	RecordButton button = RecordButton(audio);
	button.press();
	button.press();
	Console.print(button.answers.length);
	until(devices, "the question", () => audio.microphone == MicrophoneAccess.Asking);
	Console.print(devices.questions);
	devices.setMicrophoneAccess(MicrophoneAccess.Refused);
	until(devices, "the no", () => button.answers.length == 2);
	Console.print(f"{button.answers} '{audio.microphoneFailure}'");
	button.answers.clear();
	button.press();
	until(devices, "a second question", () => devices.questions == 1);
	devices.setMicrophoneAccess(MicrophoneAccess.Allowed);
	until(devices, "a yes", () => button.answers.length == 1);
	button.answers.clear();
	press(devices, button, "again");
	press(devices, RecordButton(AudioEngine(records = true, connect = () => Silent())), "no reason");
	audio.close();
	try {
		button.press();
	} catch (IError closed) { Console.print(closed.message()); }
}
""", imports="import Library.Audio.Devices.DeviceBackend;\n")
        no = "this program may not record: the user can allow it in the settings of the system, under privacy, microphone"
        self.assertEqual(lines, [
            "0", "1", f"[MicrophoneAccess.Refused, MicrophoneAccess.Refused] '{no}'",
            "again: [MicrophoneAccess.Allowed], MicrophoneAccess.Allowed ''",
            "no reason: [MicrophoneAccess.Undecided], MicrophoneAccess.Undecided 'the app doesn't say why'", "the audio engine is closed"])


class ProgramEndTests(EngineProgram):
    def test_a_program_that_ends_while_it_plays_fades_out(self):
        lines = self.run_lines("""
/// Runs last, since it was given first.
class Check implements IProgramEndWork {
	const @send Function<Vector<f32>()> played;
	Check(@send Function<Vector<f32>()> played) { self.played = played; }
	@send public void run() {
		Vector<f32> heard = self.played();
		Console.print(f"{heard.length > 0 && heard[heard.length - 1] == 0.0} {largestStep(heard) < 0.01}");
	}
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	ProgramEnd.call(Check(() => devices.played("virtual", 0)));
	spawn(() => {
		while (true) {
			devices.run(0.001);
			Clock.sleepMillis(1);
		}
	}).detach();
	AudioEngine audio = AudioEngine(connect = () => devices);
	AudioStreamControls sound = audio.open(playing(), Steady(0.5));
	sound.start();
	until(devices, "the whole sound", () => {
		Vector<f32> heard = devices.played("virtual", 0);
		return heard.length > 0 && heard[heard.length - 1] == 0.5;
	});
	Console.print("playing");
}
""")
        self.assertEqual(lines, ["playing", "true true"])


if __name__ == "__main__":
    unittest.main()
