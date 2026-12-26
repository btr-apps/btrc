"""Three small apps with sound, as an app would write them: a play button for a file, a synth with a knob and a list of
devices, and a guitar amplifier that records. Each runs in a window without a screen and plays into devices that only the test has.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_apps
"""

import unittest

from tests.test_audio_engine import EngineProgram

APP = """import Library.Audio.{AudioReader, SampleFormat, WAVCodec};
import Library.Audio.Devices.{AudioFileBytes, AudioPlayer, AudioPurpose, AudioRecorder, AudioValue, SoundTape};
import Library.Commands.{Command, Commands, CommandArguments, Field, Parameter};
import Library.Core.Data.JSON;
import Library.Core.Math.ParameterRange;
import Library.System.{Directory, File};
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.{ControlHost, Session};
import Library.UI.View.{UI, View, Window};
"""

# What a test does with a window: it presses commands, as a click, a key and an agent do, and lets the frames come.
WINDOW = """
/// Lets the devices run and draws frames until `isSo`.
void frames(UISession session, VirtualAudioBackend devices, string what, Function<bool()> isSo) {
	until(devices, what, () => {
		session.sync();
		return isSo();
	});
}

/// Opens `view` in a window without a screen, and closes it at the end.
void inWindow(@ui Function<View(Commands)> view, Function<void(UISession)> use) {
	UISession session = UISession.headless(400, 400, 120.0);
	try {
		UI.window("App", 400, 400).body(view(session.commands)).mount(session.host);
		use(session);
	} finally {
		session.close();
	}
}

/// All text that the window shows, a line for each label.
string texts(UISession session) {
	session.sync();
	Vector<string> all = [];
	for node in session.inspectTree() {
		if (node.kind == ControlKind.Label && node.text != "") { all.push(node.text); }
	}
	return string.join(all, "|");
}

/// The first switch behind the label `text`, in a row of a list.
void turnOn(UISession session, string text) {
	Handle<View> last = Handle<View>();
	for node in session.inspectTree() {
		last = node.kind == ControlKind.Switch ? node.handle : last;
		if (node.text == text) { session.host.dispatchToggle(last); return; }
	}
}
"""

PLAYER = """
/// A window that plays a file.
View playerView(Commands commands, AudioPlayer player) {
	Command play = commands.action("play", "Play", () => player.toggle(), "space");
	Parameter place = commands.number("place", "Place", 0.0, read = () => player.share.value, write = (share) => { player.share.value = share; });
	return UI.column([
		UI.row([UI.button(play), UI.slider(place)]),
		UI.label(f"{i64(player.seconds.value)} of {i64(player.duration)} s"),
		UI.label(player.failure),
	]);
}
"""

SYNTH = """
/// A sine wave.
class Tone implements IAudioCallback {
	const Atomic<f64> pitch;
	f64 phase = 0.0;

	Tone(Atomic<f64> pitch) { self.pitch = pitch; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		for (i64 i = 0; i < block.frames; i += 1) {
			self.phase += self.pitch.get() / block.sampleRate;
			self.phase -= Math.floor(self.phase);
			for (i64 c = 0; c < outputs.length; c += 1) {
				MemoryRange<f32> samples = outputs[c];
				if (i < samples.length) { samples[i] = f32(0.25 * Math.sin(Math.tau() * self.phase)); }
			}
		}
	}
}

/// The switch of one device in a list: it's on for the one that plays.
class DeviceSwitch implements IValue<bool> {
	const Field<string> output;
	const Item<AudioDevice> device;

	DeviceSwitch(Field<string> output, Item<AudioDevice> device) {
		self.output = output;
		self.device = device;
	}

	public bool value {
		get => self.output.value == self.device.value.id;
		set { self.output.set(self.device.value.id); }
	}

	public bool peek() { return self.output.peek() == self.device.value.id; }
}

/// A window with a knob and a list of the devices that play.
View synthView(Commands commands, AudioEngine audio) {
	AudioValue pitch = AudioValue(440.0, commands);
	AudioStreamConfig instrument = AudioStreamConfig(AudioEndpoint(), purpose = AudioPurpose.Instrument);
	AudioStreamControls sound = audio.open(instrument, Tone(pitch.heard));
	sound.start();
	Parameter knob = commands.number("pitch", "Pitch", 440.0, 55.0, 1760.0, Unit.Hertz, Taper.Logarithmic, read = () => pitch.value, write = (hertz) => { pitch.value = hertz; });
	Text output = commands.text("output", "Output Device", read = () => sound.status.outputId, write = (id) => { sound.move(AudioEndpoint(id)); });
	return UI.column([
		UI.slider(knob),
		UI.label(knob.text),
		UI.items<AudioDevice>(audio.outputs, (device) => UI.row([UI.toggle(DeviceSwitch(output, device)), UI.label(device.value.name)]), ItemLayout.Rows(28.0)),
		UI.progress(sound.level),
		UI.label(sound.failure),
	]);
}
"""

GUITAR = """
/// Makes the guitar louder until it's distorted.
class Amplifier implements IAudioCallback {
	const Atomic<f64> gain;

	Amplifier(Atomic<f64> gain) { self.gain = gain; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> inputs = block.inputs;
		Vector<MemoryRange<f32>> outputs = block.outputs;
		if (inputs.length == 0) { return; }
		MemoryRange<f32> guitar = inputs[0];
		f32 gain = f32(self.gain.get());
		for (i64 c = 0; c < outputs.length; c += 1) {
			MemoryRange<f32> samples = outputs[c];
			for (i64 i = 0; i < block.frames && i < samples.length && i < guitar.length; i += 1) {
				f32 loud = guitar[i] * gain;
				samples[i] = loud / (1.0 + Math.abs(loud));
			}
		}
	}
}

/// What the window says about the microphone and the delay.
string stateOf(AudioEngine audio, AudioStreamControls sound) {
	AudioStreamStatus now = sound.status;
	switch (now.state) {
		case AudioStreamState.Asking:
			return "Allow this app to record, so that it hears your guitar.";
		case AudioStreamState.Failed:
			return audio.microphone == MicrophoneAccess.Refused ? "This app may not record. Allow it in the settings of your system." : now.failure;
		case AudioStreamState.Running:
			return f"{now.inputName} to {now.outputName}, {Math.round(now.delay * 10000.0) / 10.0} ms";
		default:
			return "";
	}
}

/// What the window says about the last take.
string takeText(AudioRecorder? take) {
	if (take == null) { return "No take yet"; }
	if (take.failure != "") { return take.failure; }
	return take.isSaved ? f"Saved {i64(take.seconds)} s" : f"Recording {i64(take.seconds)} s";
}

/// A window that plays the guitar through an amplifier with the least delay, and records what it plays.
View guitarView(Commands commands, AudioEngine audio, string folder) {
	AudioValue gain = AudioValue(4.0, commands);
	AudioStreamConfig both = AudioStreamConfig(AudioEndpoint(), AudioEndpoint(), purpose = AudioPurpose.Instrument, leastDelay = true);
	AudioStreamControls sound = audio.open(both, Amplifier(gain.heard));
	State<AudioRecorder?> take = State(null);
	State<i64> count = State(0);
	Command record = commands.action("record", "Record", () => {
		AudioRecorder? last = take.value;
		if (last != null && last.isRecording) {
			last.stop();
		} else {
			count.value += 1;
			take.value = sound.record(f"{folder}/Take {count.value}.wav", RecordedSound.Output);
		}
	}, "r");
	Parameter knob = commands.number("gain", "Gain", 4.0, 1.0, 100.0, taper = Taper.Logarithmic, read = () => gain.value, write = (next) => { gain.value = next; });
	return UI.column([
		UI.row([UI.button(commands.action("play", "Play Through", () => sound.toggle(), "space")), UI.button(record)]),
		UI.label(takeText(take.value)),
		UI.slider(knob),
		UI.progress(sound.inputLevel),
		UI.label(stateOf(audio, sound)),
	]);
}
"""


class AppTests(EngineProgram):
    packages = ("Library.Commands", "Library.UI")

    def test_a_play_button_for_a_file(self):
        lines = self.run_lines(PLAYER + WINDOW + """
void main() {
	string path = f"{Directory.makeTempDir()}/song.wav";
	MemoryRange<f32> song = MemoryRange.allocate<f32>(480000);
	song.fill(0.25);
	File.writeBytes(path, WAVCodec.encode(WAVAudio(48000, SampleFormat.I16, [song])));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = AudioEngine(connect = () => devices);
	AudioPlayer player = audio.openFile(path);
	inWindow((commands) => playerView(commands, player), (session) => {
		frames(session, devices, "the duration", () => texts(session).contains("0 of 10 s"));
		session.commands.press("play");
		frames(session, devices, "the first second", () => texts(session).contains("1 of 10 s"));
		session.commands.execute("place", {"value": JSONValue.Number(0.5)});
		Console.print(texts(session).contains("5 of 10 s"));
		frames(session, devices, "the next second", () => texts(session).contains("6 of 10 s"));
		session.commands.press("play");
		Console.print(player.isPlaying);
	});
}
""", imports=APP)
        self.assertEqual(lines, ["true", "false"])

    def test_a_synth_with_a_knob_and_a_list_of_devices(self):
        lines = self.run_lines(SYNTH + WINDOW + """
/// How often the sound goes up through zero in its last quarter of a second, four times that.
i64 pitchOf(VirtualAudioBackend devices, string id) {
	Vector<f32> samples = devices.played(id, 0);
	i64 count = 0;
	for (i64 i = Math.max(samples.length - 12000, 1); i < samples.length; i += 1) { count += samples[i - 1] < 0.0 && samples[i] >= 0.0 ? 1 : 0; }
	return count * 4;
}

void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	inWindow((commands) => synthView(commands, AudioEngine(connect = () => devices, log = commands)), (session) => {
		frames(session, devices, "440 Hz", () => Math.abs(pitchOf(devices, "virtual") - 440) <= 8);
		session.commands.execute("pitch", {"value": JSONValue.Number(880.0)});
		frames(session, devices, "880 Hz", () => Math.abs(pitchOf(devices, "virtual") - 880) <= 8);
		session.commands.undo();
		frames(session, devices, "440 Hz again", () => Math.abs(pitchOf(devices, "virtual") - 440) <= 8);
		devices.plugIn(VirtualAudioBackend.device("phones", 48000.0, 128, 0, 2));
		frames(session, devices, "the headphones", () => texts(session).contains("Virtual phones"));
		Console.print(texts(session));
		turnOn(session, "Virtual phones");
		frames(session, devices, "sound in the headphones", () => Math.abs(pitchOf(devices, "phones") - 440) <= 8);
		session.commands.execute("output", {"value": JSONValue.Text("nothing")});
		frames(session, devices, "a reason", () => texts(session).contains("nothing"));
		session.commands.undo();
		frames(session, devices, "the headphones again", () => pitchOf(devices, "phones") > 0 && !texts(session).contains("nothing"));
		Console.print(session.commands.undoLabel || "nothing");
		session.commands.undo();
		i64 before = devices.played("virtual", 0).length;
		frames(session, devices, "the first device again", () => devices.played("virtual", 0).length > before + 48000);
		Console.print(Math.abs(pitchOf(devices, "virtual") - 440) <= 8);
	});
}
""", imports=APP)
        self.assertEqual(lines, ["440 Hz|Virtual virtual|Virtual phones", "Output Device", "true"])

    def test_a_guitar_amplifier_asks_for_the_microphone_and_plays_with_the_least_delay(self):
        lines = self.run_lines(GUITAR + WINDOW + """
void main() {
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 512);
	devices.setMicrophoneAccess(MicrophoneAccess.Undecided);
	devices.setSound("virtual", (channel, seconds) => f32(0.1 * Math.sin(Math.tau() * 220.0 * seconds)));
	AudioEngine audio = AudioEngine(records = true, connect = () => devices);
	string folder = Directory.makeTempDir();
	inWindow((commands) => guitarView(commands, audio, folder), (session) => {
		session.commands.press("play");
		frames(session, devices, "the question", () => texts(session).contains("Allow this app"));
		devices.setMicrophoneAccess(MicrophoneAccess.Refused);
		frames(session, devices, "the no", () => texts(session).contains("may not record"));
		devices.setMicrophoneAccess(MicrophoneAccess.Allowed);
		frames(session, devices, "sound", () => texts(session).contains(" ms"));
		Console.print(texts(session));
		// The first block comes after silence for all the time in which the app could not record.
		i64 begin = devices.played("virtual", 0).length;
		frames(session, devices, "the first block", () => devices.played("virtual", 0).length > begin);
		begin = devices.played("virtual", 0).length;
		frames(session, devices, "a second of sound", () => devices.played("virtual", 0).length > begin + 48000);
		f32 loudest = 0.0;
		for sample in devices.played("virtual", 0) { loudest = Math.max(loudest, sample); }
		Console.print(Math.round(loudest * 100.0));
		Console.print(texts(session).contains("No take yet"));
		session.commands.press("record");
		// These devices play faster than the clock, so on a busy computer the window can go from 0 s to 2 s.
		frames(session, devices, "a second on the disk", () => texts(session).contains("Recording ") && !texts(session).contains("Recording 0 s"));
		session.commands.press("record");
		frames(session, devices, "the file", () => texts(session).contains("Saved "));
		IAudioReader reader = openAudio(AudioFileBytes(f"{folder}/Take 1.wav"));
		MemoryRange<f32> heard = MemoryRange.allocate<f32>(reader.frameCount);
		reader.read([heard], 0, reader.frameCount);
		loudest = 0.0;
		for sample in heard { loudest = Math.max(loudest, sample); }
		Console.print(f"{reader.channels} {Math.round(loudest * 100.0)} {texts(session).contains(f"Saved {reader.frameCount / 48000} s")} {reader.frameCount}");
		session.commands.press("play");
		frames(session, devices, "silence", () => !texts(session).contains(" ms"));
	});
}
""", imports=APP)
        self.assertRegex(lines[0], r"Virtual virtual to Virtual virtual, \d+\.\d ms$")
        self.assertEqual(lines[1:3], ["29", "true"])
        said, frames = lines[3].rsplit(" ", 1)
        self.assertEqual(said, "2 29 true")
        # The window says "1 s" from the 48,000th frame on, which is also the end of a part of the file and of a block.
        self.assertGreaterEqual(int(frames), 48000)


if __name__ == "__main__":
    unittest.main()
