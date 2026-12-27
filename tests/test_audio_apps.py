"""Three small apps with sound, as an app would write them: a play button for a file, a synth with a knob and a list of
devices, and a guitar amplifier that records. Each runs in a window without a screen and plays into devices that only the test has.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_apps
"""

import unittest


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


if __name__ == "__main__":
    unittest.main()
