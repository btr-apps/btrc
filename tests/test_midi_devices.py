"""`MIDIEngine`: keyboards that come and go, notes at their exact place in a block of sound, and devices that the app plays, all in memory.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_midi_devices.py
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc.build import build
from tests import native_sdks
from manifests import manifest
from shared_tools import thread_sanitizer

PROGRAM = """import Library.Audio.Devices.{AudioBlock, AudioDevice, AudioEngine, AudioStream, AudioStreamControls, AudioStreamStatus, VirtualAudioBackend};
import Library.Audio.{MIDI, MIDIMessage, MIDITables};
import Library.Audio.MIDIDevices.{MIDIBackend, MIDIDevice, MIDIEngine, MIDIInput, MIDIOutbox, MIDIReader, VirtualMIDIBackend};
import Library.Core.Concurrency.{Atomic, MainQueue, Mutex, Task};
import Library.Core.Reactive.{State, StateList};
import Library.Core.Time.Clock;

/// Writes the number of a key into the sample at which it goes down, and that number below zero where it comes up.
class Marks implements IAudioCallback {
	const MIDIReader keys;
	public Marks(@exclusive MIDIReader keys) { self.keys = keys; }
	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		for message in self.keys.read(block) {
			f32 mark = message.kind == MIDIKind.NoteOn ? f32(message.note) : message.kind == MIDIKind.NoteOff ? -f32(message.note) : 0.0;
			if (mark != 0.0 && outputs.length > 0) { outputs[0].tryFillRange(mark, i64(message.frame), 1); }
		}
	}
}

/// Passes on all that it gets, for the test's thread.
class Notes implements IAudioCallback {
	const MIDIReader keys;
	const MPSCRing<MIDIMessage> heard;
	public Notes(@exclusive MIDIReader keys, MPSCRing<MIDIMessage> heard) { self.keys = keys; self.heard = heard; }
	@dsp public void process(AudioBlock block) {
		for message in self.keys.read(block) { self.heard.tryPush(message); }
	}
}

string textOf(MIDIMessage message) {
	switch (message.kind) {
		case MIDIKind.NoteOn:
			return f"on {message.note}";
		case MIDIKind.NoteOff:
			return f"off {message.note}";
		case MIDIKind.Control:
			return f"control {message.control} {message.value}";
		case MIDIKind.PitchBend:
			return f"bend {message.bend}";
		default:
			return f"{message.kind}";
	}
}

/// Lets the main thread take what the jobs say, until `isSo`.
void until(string what, Function<bool()> isSo) {
	i64 end = Clock.monotonicNanos() + 20000000000;
	while (!isSo()) {
		if (Clock.monotonicNanos() > end) { throw StateError(f"it never came: {what}"); }
		MainThread.waitForValues(2000000);
	}
}

MIDIDevice keyboard(string id) { return MIDIDevice(id, f"The {id}", true); }
MIDIDevice synth(string id) { return MIDIDevice(id, f"The {id}", false); }

/// The nanoseconds of the virtual audio devices at a number of seconds.
i64 at(f64 seconds) { return i64((seconds + 1.0) * 1000000000.0); }
"""

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)

# Two keyboards that play from threads of their own.
TWO_KEYBOARDS = """
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(keyboard("piano"));
	devices.plugIn(keyboard("organ"));
	MIDIEngine midi = MIDIEngine(() => devices);
	i64 wrong = 0;
	Vector<i64> next = [0, 0];
	MIDIInput keys = midi.openInput(heard = (message) => {
		i64 device = i64(message.channel);
		wrong += i64(message.note) * 128 + i64(message.coarse) == next[device] ? 0 : 1;
		next[device] = next[device] + 1;
	});
	until("two keyboards", () => keys.deviceName == "The piano, The organ");
	Vector<VoidTask> players = [];
	Vector<string> names = ["piano", "organ"];
	for id in names {
		i32 channel = id == "piano" ? 0 : 1;
		players.push(spawn(() => {
			for (i64 i = 0; i < 1500; i += 1) {
				devices.play(id, MIDIMessage(0x40A00000 | u32(channel) << 16 | u32(i / 128) << 8, u32(i % 128) << 25));
			}
		}));
	}
	for player in players { player.join(); }
	until("all of it", () => next[0] == 1500 && next[1] == 1500);
	Console.print(wrong);
}
"""

# A callback that plays a device together with its sound.
SEQUENCE = """
/// Plays a note every 0.05 seconds, 100 frames after the first one of a block.
class Sequence implements IAudioCallback {
	const MIDIWriter synth;
	public Sequence(MIDIWriter synth) { self.synth = synth; }
	@dsp public void process(AudioBlock block) {
		if (block.firstFrame % 2400 == 0) { self.synth.sendWith(MIDIMessage.noteOn(60), block, 100); }
	}
}

void main() {
	VirtualAudioBackend speakers = VirtualAudioBackend.simple(48000.0, 480);
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(synth("moog"));
	AudioEngine audio = AudioEngine(connect = () => speakers);
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIOutput output = midi.openOutput("moog");
	until("a synthesizer", () => output.state == MIDIState.Connected);
	AudioStreamControls sound = audio.open(AudioStreamConfig(output = AudioEndpoint()), Sequence(output.writer));
	sound.start();
	until("a speaker", () => sound.state == AudioStreamState.Running);
	speakers.run(0.2);
	until("four notes", () => devices.received("moog").length >= 4);
	for message in devices.received("moog") { Console.print(message.time); }
}
"""


class MIDIProgram(unittest.TestCase):
    def run_lines(self, body: str) -> list[str]:
        """Builds and runs a program, and returns the lines it prints. A leak or an error on its standard error fails."""
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(
                os.environ, {**native_sdks.host_audio(self, Path(raw)), "BTRC_REPORT": "fail"}):
            package = Path(raw) / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest(
                "App", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.Audio.MIDIDevices", "Library.System"))
            (package / "Main.btrc").write_text(PROGRAM.replace("Atomic, MainQueue,", "Atomic, MainQueue, MPSCRing,") + body)
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable], capture_output=True, text=True, timeout=120, env={**os.environ, "TMPDIR": raw})
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            return done.stdout.splitlines()


class InputTests(MIDIProgram):
    def test_a_key_is_heard_the_same_time_after_it_was_pressed_wherever_it_falls_in_a_block(self):
        # A block has 480 frames, 10 ms. The device plays a block 10 ms after it asked for it, and a key waits for the block after the one
        # in which it was pressed: 960 frames in all.
        lines = self.run_lines("""
void main() {
	VirtualAudioBackend speakers = VirtualAudioBackend.simple(48000.0, 480);
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(keyboard("piano"));
	AudioEngine audio = AudioEngine(connect = () => speakers);
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIInput keys = midi.openInput();
	AudioStreamControls sound = audio.open(AudioStreamConfig(output = AudioEndpoint()), Marks(keys.takeReader()));
	sound.start();
	until("a keyboard and a speaker", () => keys.state == MIDIState.Connected && sound.state == AudioStreamState.Running);
	speakers.run(0.1);
	f64 now = 0.1;
	i64 key = 1;
	Vector<f64> presses = [0.1, 0.1001, 0.1049, 0.10999, 0.115, 0.1311, 0.1312];
	for pressed in presses {
		while (now + 0.01 <= pressed) {
			speakers.run(0.01);
			now += 0.01;
		}
		devices.play("piano", MIDIMessage.noteOn(i32(key)), at(pressed));
		key += 1;
	}
	speakers.run(0.1);
	Vector<f32> played = speakers.played("virtual", 0);
	for (i64 i = 0; i < played.length; i += 1) {
		if (played[i] != 0.0) { Console.print(f"{played[i]} {i}"); }
	}
}
""")
        pressed = [0.1, 0.1001, 0.1049, 0.10999, 0.115, 0.1311, 0.1312]
        self.assertEqual([line.split()[0] for line in lines], [str(key + 1) for key in range(len(pressed))])
        for line, seconds in zip(lines, pressed):
            self.assertLessEqual(abs(int(line.split()[1]) - seconds * 48000 - 960), 1, lines)

    def test_a_keyboard_that_is_plugged_in_later_plays_at_once_and_one_that_is_pulled_out_leaves_nothing_behind(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	MIDIEngine midi = MIDIEngine(() => devices);
	Vector<string> heard = [];
	MIDIInput keys = midi.openInput(heard = (message) => { heard.push(textOf(message)); });
	IItems<MIDIDevice> list = midi.inputs;
	Console.print(f"{keys.state} '{keys.deviceName}' {list.length}");
	devices.plugIn(keyboard("piano"));
	until("a keyboard", () => keys.state == MIDIState.Connected && list.length == 1);
	Console.print(f"{keys.deviceName} {list.get(0).id} {devices.openCount("piano", true)}");
	Vector<MIDIMessage> played = [MIDIMessage.noteOn(60), MIDIMessage.noteOn(64), MIDIMessage.noteOff(60), MIDIMessage.controlChange(MIDIController.Sustain, 1.0),
			MIDIMessage.controlChange(MIDIController.ModWheel, 0.5), MIDIMessage.controlChange(MIDIController.Volume, 0.5), MIDIMessage.pitchBend(1.0), MIDIMessage.controlChange(MIDIController.ModWheel, 0.0)];
	for message in played {
		devices.play("piano", message);
	}
	until("eight messages", () => heard.length == 8);
	devices.unplug("piano");
	until("no keyboard", () => keys.state == MIDIState.Waiting && list.length == 0 && heard.length == 11);
	Console.print(string.join(heard, ", "));
	Console.print(devices.openCount("piano", true));
	heard.clear();
	devices.plugIn(keyboard("piano"));
	until("the same keyboard", () => keys.state == MIDIState.Connected);
	devices.play("piano", MIDIMessage.noteOn(65));
	until("a note", () => heard.length == 1);
	keys.close();
	Console.print(f"{heard[0]} {keys.state}");
	until("a keyboard that nobody has", () => devices.openCount("piano", true) == 0);
	until("the end of the note", () => heard.length == 2);
	Console.print(heard[1]);
}
"""), ["MIDIState.Waiting '' 0", "The piano piano 1",
       "on 60, on 64, off 60, control 64 1, control 1 0.5, control 7 0.5, bend 1, control 1 0, off 64, bend 0, control 64 0", "0",
       "on 65 MIDIState.Closed", "off 65"])

    def test_an_input_goes_to_another_keyboard_and_an_undo_brings_it_back(self):
        self.assertEqual(self.run_lines("""
/// Notes one step at a time, as an app's `Commands` do.
class OneStep implements IUndoLog {
	@ui Function<void()>? undo = null;
	i64 count = 0;
	public OneStep() {}
	public bool isRunning { get => true; }
	public i64 runNumber { get => self.count; }
	public void record(@ui Function<void()> undo, @ui Function<void()> redo) { self.undo = undo; self.count += 1; }
	public void back() { @ui Function<void()>? undo = self.undo; if (undo != null) { undo(); } }
}

void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(keyboard("piano"));
	devices.plugIn(keyboard("organ"));
	devices.plugIn(MIDIDevice("through", "Midi Through", true, MIDIDeviceKind.Loop));
	OneStep log = OneStep();
	MIDIEngine midi = MIDIEngine(() => devices, log);
	Vector<string> heard = [];
	MIDIInput keys = midi.openInput(heard = (message) => { heard.push(textOf(message)); });
	until("two keyboards", () => keys.state == MIDIState.Connected);
	Console.print(f"{keys.deviceName} {devices.openCount("through", true)}");
	devices.play("piano", MIDIMessage.noteOn(1));
	devices.play("organ", MIDIMessage.noteOn(2));
	until("two notes", () => heard.length == 2);
	keys.choose("organ");
	until("the end of the piano's note", () => heard.length == 3 && keys.deviceName == "The organ" && devices.openCount("piano", true) == 0);
	devices.play("piano", MIDIMessage.noteOn(3));
	devices.play("organ", MIDIMessage.noteOn(4));
	until("one more", () => heard.length == 4);
	Console.print(string.join(heard, ", "));
	keys.choose("drums");
	until("a keyboard that isn't there", () => keys.state == MIDIState.Waiting && heard.length == 6);
	Console.print(f"'{keys.deviceName}' '{keys.device}' {heard[4]} {heard[5]}");
	devices.plugIn(keyboard("drums"));
	until("the drums", () => keys.state == MIDIState.Connected);
	log.back();
	until("the organ", () => keys.deviceName == "The organ");
	keys.choose("through");
	until("the port of the system", () => keys.deviceName == "Midi Through");
	devices.play("through", MIDIMessage.noteOn(5));
	until("its note", () => heard.length == 7);
	Console.print(f"{heard[6]} {keys.device}");
}
"""), ["The piano, The organ 0", "on 1, on 2, off 1, on 4", "'' 'drums' off 2 off 4", "on 5 through"])

    def test_the_screen_plays_into_the_same_input_and_a_note_after_a_pause_is_not_played_late(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualAudioBackend speakers = VirtualAudioBackend.simple(48000.0, 480);
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(keyboard("piano"));
	AudioEngine audio = AudioEngine(connect = () => speakers);
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIInput keys = midi.openInput();
	MPSCRing<MIDIMessage> ring = MPSCRing<MIDIMessage>(65536);
	MPSCReader<MIDIMessage> heard = ring.takeReader();
	AudioStreamControls sound = audio.open(AudioStreamConfig(output = AudioEndpoint()), Notes(keys.takeReader(), ring));
	sound.start();
	until("a keyboard and a speaker", () => keys.state == MIDIState.Connected && sound.state == AudioStreamState.Running);
	speakers.run(2.0);
	keys.play(MIDIMessage.noteOn(1).at(at(2.0)));
	devices.play("piano", MIDIMessage.noteOn(2), at(1.0)); // A second ago: the stream stood still.
	devices.play("piano", MIDIMessage.controlChange(MIDIController.Volume, 0.5), at(1.0));
	devices.play("piano", MIDIMessage.noteOff(2), at(1.1));
	speakers.run(0.1);
	for (MIDIMessage? next = heard.tryPop(); next != null; next = heard.tryPop()) { Console.print(textOf(next)); }
	try { keys.takeReader(); } catch (StateError twice) { Console.print(twice.message()); }
	keys.close();
	speakers.run(0.1);
	for (MIDIMessage? next = heard.tryPop(); next != null; next = heard.tryPop()) { Console.print(textOf(next)); }
	try { keys.choose("piano"); } catch (StateError closed) { Console.print(closed.message()); }
}
"""), ["control 7 0.5", "off 2", "on 1", "the MIDI input's reader was taken already", "off 1", "the MIDI input is closed"])

    def test_two_keyboards_play_from_their_own_threads_and_nothing_is_lost_or_out_of_order(self):
        self.assertEqual(self.run_lines(TWO_KEYBOARDS), ["0"])

    def test_no_thread_reads_what_another_one_writes(self):
        with tempfile.TemporaryDirectory() as raw, thread_sanitizer(self, Path(raw)):
            for name, program in (("two keyboards", TWO_KEYBOARDS), ("a callback", SEQUENCE)):
                with self.subTest(name):
                    self.run_lines(program)

    def test_more_than_there_is_room_for_ends_the_notes(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(keyboard("piano"));
	MIDIEngine midi = MIDIEngine(() => devices);
	Vector<string> heard = [];
	i64 count = 0;
	MIDIInput keys = midi.openInput(heard = (message) => {
		count += 1;
		if (message.kind != MIDIKind.Clock) { heard.push(textOf(message)); }
	});
	until("a keyboard", () => keys.state == MIDIState.Connected);
	devices.play("piano", MIDIMessage.noteOn(60));
	until("a note", () => heard.length == 1);
	// The main thread is busy, and the end of the note is lost.
	devices.play("piano", MIDIMessage.noteOff(60));
	for (i64 i = 0; i < 10000; i += 1) { devices.play("piano", MIDIMessage(0x10F80000)); }
	until("the end of the note", () => heard.length == 2);
	Console.print(string.join(heard, ", "));
	Console.print(count < 10000);
}
"""), ["on 60, off 60", "true"])


class OutputTests(MIDIProgram):
    def test_a_callback_plays_a_device_together_with_its_sound(self):
        lines = self.run_lines(SEQUENCE)
        times = [int(line) for line in lines]
        # The first block is asked for after 10 ms and is heard 10 ms later.
        self.assertEqual([round((time - 1e9) / 1e9 * 48000) for time in times[:4]], [960 + 100 + 2400 * i for i in range(4)])

    def test_the_notes_end_when_the_output_is_closed_moved_or_dropped(self):
        self.assertEqual(self.run_lines("""
@ui void drop(Vector<MIDIOutput> outputs) { outputs.clear(); }

string textOfAll(VirtualMIDIBackend devices, string id) { return string.join(devices.received(id).map((message) => textOf(message)), ", "); }

void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(synth("moog"));
	devices.plugIn(synth("juno"));
	MIDIEngine midi = MIDIEngine(() => devices);
	Vector<MIDIOutput> outputs = [midi.openOutput("moog")];
	MIDIOutput output = outputs[0];
	until("a synthesizer", () => output.state == MIDIState.Connected);
	output.send(MIDIMessage.noteOn(60));
	output.send(MIDIMessage.noteOn(62));
	output.send(MIDIMessage.controlChange(MIDIController.Sustain, 1.0));
	output.send(MIDIMessage.noteOff(60));
	// This one ends in ten seconds, unless somebody closes the output.
	output.send(MIDIMessage.noteOn(64));
	output.send(MIDIMessage.noteOff(64).at(Clock.monotonicNanos() + 10000000000));
	until("five messages", () => devices.received("moog").length == 5);
	output.choose("juno");
	until("the other one", () => output.deviceName == "The juno");
	Console.print(textOfAll(devices, "moog"));
	output.send(MIDIMessage.noteOn(1));
	until("a note", () => devices.received("juno").length == 1);
	output = midi.openOutput("moog");
	drop(outputs);
	until("the end of it", () => devices.openCount("juno", false) == 0);
	Console.print(textOfAll(devices, "juno"));
	until("the first one again", () => output.state == MIDIState.Connected);
	output.send(MIDIMessage.noteOn(2));
	output.close();
	until("nobody", () => devices.openCount("moog", false) == 0);
	Vector<MIDIMessage> last = devices.received("moog");
	Console.print(f"{textOf(last[last.length - 1])} {output.state}");
	try { output.send(MIDIMessage.noteOn(3)); } catch (StateError closed) { Console.print(closed.message()); }
}
"""), ["on 60, on 62, control 64 1, off 60, on 64, off 62, off 64, control 64 0", "on 1, off 1", "off 2 MIDIState.Closed", "the MIDI output is closed"])

    def test_what_the_system_has_ahead_of_time_is_taken_back(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(synth("moog"));
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIOutput output = midi.openOutput("moog");
	until("a synthesizer", () => output.state == MIDIState.Connected);
	output.send(MIDIMessage.noteOn(60));
	output.send(MIDIMessage.noteOff(60).at(Clock.monotonicNanos() + 900000000));
	output.send(MIDIMessage.noteOn(61).at(Clock.monotonicNanos() + 5000000000));
	until("the end ahead of its time", () => devices.received("moog").length == 2);
	output.close();
	until("nobody", () => devices.openCount("moog", false) == 0);
	for message in devices.received("moog") { Console.print(textOf(message)); }
}
"""), ["on 60", "off 60"])

    def test_the_notes_end_when_the_program_does(self):
        self.assertEqual(self.run_lines("""
/// Prints what it gets, since nothing else is left when the program ends.
class Printer extends MIDIConnection {
	public Printer() { super(); }
	@send public override void send(MIDIMessage message) { Console.print(textOf(message)); }
	@closes @noThrow @send public override void close() { try { Console.print("closed"); } catch (IError none) {} }
}

class Printers implements IMIDIBackend {
	public Printers() {}
	@send @exclusive public Vector<MIDIDevice> devices() { return [synth("printer")]; }
	@send public void listen(IMIDIChanges changes) {}
	@realtime @send public i64? lookPause { get => null; }
	@realtime @send public bool keepsTime { get => true; }
	@exclusive @send public MIDIConnection openInput(MIDIDevice device, MIDISource source) { throw StateError("no inputs"); }
	@exclusive @send public MIDIConnection openOutput(MIDIDevice device) { return Printer(); }
}

void main() {
	MIDIEngine midi = MIDIEngine(() => Printers());
	MIDIOutput output = midi.openOutput("printer");
	until("a synthesizer", () => output.state == MIDIState.Connected);
	output.send(MIDIMessage.noteOn(60));
	Clock.sleepMillis(200);
	// The output is dropped here, and nothing waits for the job that closes it but the program's end.
}
"""), ["on 60", "off 60", "closed"])

    def test_a_device_that_plays_at_once_gets_each_message_when_it_is_due(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend(false);
	devices.plugIn(synth("moog"));
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIOutput output = midi.openOutput("moog");
	until("a synthesizer", () => output.state == MIDIState.Connected);
	i64 now = Clock.monotonicNanos();
	output.send(MIDIMessage.noteOn(3).at(now + 200000000));
	output.send(MIDIMessage.noteOn(2).at(now + 100000000));
	output.send(MIDIMessage.noteOn(4).at(now + 60000000000));
	output.send(MIDIMessage.noteOn(1));
	Vector<string> order = [];
	bool isEarly = false;
	until("three notes", () => {
		Vector<MIDIMessage> received = devices.received("moog");
		i64 time = Clock.monotonicNanos();
		for (i64 i = order.length; i < received.length; i += 1) {
			order.push(textOf(received[i]));
			isEarly = isEarly || received[i].time > time;
		}
		return order.length == 3;
	});
	output.close();
	until("nobody", () => devices.openCount("moog", false) == 0);
	Console.print(f"{string.join(order, ", ")} {isEarly} {devices.received("moog").length}");
}
"""), ["on 1, on 2, on 3 false 6"])

    def test_a_device_that_refuses_says_why_and_is_tried_again(self):
        self.assertEqual(self.run_lines("""
void main() {
	VirtualMIDIBackend devices = VirtualMIDIBackend();
	devices.plugIn(synth("moog"));
	devices.plugIn(keyboard("piano"));
	devices.refuse("moog", false, "another program has the Moog");
	devices.refuse("piano", true, "another program has the piano");
	MIDIEngine midi = MIDIEngine(() => devices);
	MIDIOutput output = midi.openOutput("moog");
	MIDIInput input = midi.openInput();
	until("two refusals", () => output.state == MIDIState.Failed && input.state == MIDIState.Failed);
	Console.print(f"{output.deviceName}: {output.failure}, {input.deviceName}: {input.failure}");
	devices.refuse("moog", false, "");
	devices.refuse("piano", true, "");
	until("both", () => output.state == MIDIState.Connected && input.state == MIDIState.Connected);
	Console.print(f"{output.deviceName} '{output.failure}' {input.deviceName} '{input.failure}'");
	MIDIEngine none = MIDIEngine(() => { throw MIDIUnsupportedError("there is no MIDI here"); });
	MIDIInput nothing = none.openInput();
	until("no MIDI", () => nothing.state == MIDIState.Failed);
	Console.print(nothing.failure);
}
"""), ["The moog: another program has the Moog, : another program has the piano", "The moog '' The piano ''", "there is no MIDI here"])


if __name__ == "__main__":
    unittest.main()
