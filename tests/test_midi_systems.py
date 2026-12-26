"""The MIDI of each system: what the Linux kernel's events say, and messages that go through the kernel and CoreMIDI and come back.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_midi_systems.py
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

from btrc.build import build
from tests import native_sdks, real_headers
from tests.test_audio_graph import ROOT, manifest

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)

UNTIL = """
/// Lets the main thread take what the jobs say, until `isSo`.
void until(string what, Function<bool()> isSo) {
	i64 end = Clock.monotonicNanos() + 30000000000;
	while (!isSo()) {
		if (Clock.monotonicNanos() > end) { throw StateError(f"it never came: {what}"); }
		MainThread.waitForValues(2000000);
	}
}
"""


class InsideTests(unittest.TestCase):
    def run_inside(self, code: str, apple: dict[str, str] | None = None) -> list[str]:
        """Runs a program that is a copy of the package with a `main`, because the package keeps its backends to itself. `apple` are
        replacements in the manifest of CoreMIDI's bindings."""
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "Audio" / "MIDIDevices"
            shutil.copytree(ROOT / "stdlib" / "Audio", package.parent, ignore=shutil.ignore_patterns("build"))
            if apple:
                own, bound = package / "btrc.toml", package / "Apple" / "btrc.toml"
                for file, pairs in ((own, {', "Library.Audio.MIDIDevices.Apple"': ""}), (bound, apple)):
                    text = file.read_text()
                    for old, new in pairs.items():
                        self.assertEqual(text.count(old), 1, old)
                        text = text.replace(old, new)
                    file.write_text(text)
                own.write_text(own.read_text() + '\n[dependencies]\n"Library.Audio.MIDIDevices.Apple" = { path = "Apple" }\n')
            (package / "Main.btrc").write_text(code)
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable], capture_output=True, text=True, timeout=120, env={**os.environ, "TMPDIR": raw})
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            return done.stdout.splitlines()

    def test_the_kernels_events_say_what_a_message_says(self):
        # Every kind of message as events and back, then events with the numbers of the kernel's own header (sound/asequencer.h).
        self.assertEqual(self.run_inside("""import Library.Audio.{MIDIMessage, MIDITranslator};
import Library.Audio.MIDIDevices.{MIDIBackend, MIDIBus, SequencerEvents};
import Library.Core.Concurrency.BroadcastRing;

/// Reads the events in a range, one after the other, as they come from the kernel.
void readAll(EventReader reader, MemoryRange<u8> events, i64 length) {
	i64 at = 0;
	while (at + EVENT_BYTES <= length) {
		KernelEvent event = KernelEvent(events, at);
		reader.read(event, 42);
		at += event.hasPacket ? PACKET_EVENT_BYTES : EVENT_BYTES;
		for (i64 end = at + event.more; at < end; at += 1) { reader.readByte(events[at], 42); }
	}
}

/// An event with this kind and these data bytes.
MemoryRange<u8> eventOf(u8 kind, Vector<i64> data) {
	MemoryRange<u8> event = MemoryRange.allocate<u8>(EVENT_BYTES);
	event.fill(0);
	event[0] = kind;
	for (i64 i = 0; i < data.length; i += 1) { event[EVENT_DATA + i] = u8(data[i]); }
	return event;
}

void main() {
	MIDIBus bus = MIDIBus(() => true);
	BroadcastReader heard = bus.newReader();
	EventReader reader = EventReader(MIDISource(bus, 7));
	MemoryRange<u8> header = MemoryRange.allocate<u8>(EVENT_DATA);
	header.fill(0);
	MemoryRange<u8> events = MemoryRange.allocate<u8>(MOST_EVENT_BYTES);
	for hasPackets in [false, true] {
		i64 same = 0;
		i64 other = 0;
		Vector<u32> statuses = [0xF1, 0xF2, 0xF3, 0xF6, 0xF8, 0xFA, 0xFB, 0xFC, 0xFE, 0xFF];
		for (u32 status = 0x80; status < 0xF0; status += 1) { statuses.push(status); }
		for status in statuses {
			MIDIMessage? sent = MIDITranslator().message(status, 5, 100);
			if (sent == null) { throw StateError(f"no message for {status}"); }
			readAll(reader, events, writeEvents(sent, hasPackets, header, events));
			Vec4<i64>? item = heard.tryPop();
			MIDIMessage got = item == null ? MIDIMessage(0) : messageOf(item);
			if (got.first == sent.first && got.second == sent.second && got.time == 42 && got.port == 7 && heard.tryPop() == null) {
				same += 1;
			} else {
				other += 1;
			}
		}
		Console.print(f"{same} {other}");
	}
	readAll(reader, eventOf(6, [2, 60, 127]), EVENT_BYTES);
	readAll(reader, eventOf(7, [2, 60, 0]), EVENT_BYTES);
	readAll(reader, eventOf(10, [1, 0, 0, 0, 64, 0, 0, 0, 127]), EVENT_BYTES);
	readAll(reader, eventOf(11, [9, 0, 0, 0, 0, 0, 0, 0, 12]), EVENT_BYTES);
	readAll(reader, eventOf(13, [0, 0, 0, 0, 0, 0, 0, 0, 0x00, 0xE0, 0xFF, 0xFF]), EVENT_BYTES); // -8192, the lowest.
	readAll(reader, eventOf(13, [0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0x1F, 0, 0]), EVENT_BYTES); // 8191, the highest.
	readAll(reader, eventOf(60, [20, 0]), EVENT_BYTES); // A program came, which is no message.
	Vec4<i64>? item = heard.tryPop();
	while (item != null) {
		MIDIMessage message = messageOf(item);
		switch (message.kind) {
			case MIDIKind.NoteOn, MIDIKind.NoteOff:
				Console.print(f"{message.kind} {message.channel} {message.note} {message.velocity}");
			case MIDIKind.Control:
				Console.print(f"{message.kind} {message.channel} {message.control} {message.value}");
			case MIDIKind.Program:
				Console.print(f"{message.kind} {message.channel} {message.program}");
			default:
				Console.print(f"{message.kind} {message.channel} {message.bend}");
		}
		item = heard.tryPop();
	}
}
"""), ["122 0", "122 0", "MIDIKind.NoteOn 2 60 1", "MIDIKind.NoteOff 2 60 0", "MIDIKind.Control 1 64 1", "MIDIKind.Program 9 12",
            "MIDIKind.PitchBend 0 -1", "MIDIKind.PitchBend 0 1"])

    @unittest.skipUnless(sys.platform == "darwin", "needs CoreMIDI")
    def test_messages_go_through_coremidi_and_back(self):
        # The two ports are private, so no other program sees them. Between their creation and that setting it could, so this doesn't run
        # while somebody makes music here.
        if subprocess.run(["pgrep", "-x", "Logic Pro"], capture_output=True).returncode == 0:
            self.skipTest("Logic Pro is open")
        self.assertEqual(self.run_inside("""import Library.Audio.MIDIMessage;
import Library.Audio.Devices.AppleAudioClock;
import Library.Audio.MIDIDevices.{CoreMIDIBackend, MIDIBackend, MIDIBus, MIDIDevice, MIDIEngine, MIDIInput};
import Library.Audio.MIDIDevices.Apple.RawCoreMIDI;
import Library.Core.Concurrency.{BroadcastRing, MainQueue};
import Library.Core.Time.Clock;
""" + UNTIL + """
u32 hide(u32 endpoint) {
	MIDIObjectSetIntegerProperty(endpoint, kMIDIPropertyPrivate(), 1);
	return endpoint;
}

string idOf(u32 endpoint) { return f"{numberOf(endpoint, kMIDIPropertyUniqueID())}"; }

void play(u32 source, MIDIMessage message) {
	MIDIEventList list = MIDIEventList();
	list.protocol = kMIDIProtocol_2_0();
	list.numPackets = 1;
	u32[64] words = [0; 64];
	words[0] = message.first;
	words[1] = message.second;
	list.packet.timeStamp = AppleAudioClock().hostTime(Clock.monotonicNanos());
	list.packet.wordCount = u32(message.wordCount);
	list.packet.words = words;
	MIDIReceivedEventList(source, list);
}

void main() {
	// A synthesizer that another program plays.
	MIDIBus arrived = MIDIBus(() => true);
	MIDISource into = MIDISource(arrived, 1);
	AppleAudioClock clock = AppleAudioClock();
	MIDIPlayedBlock block = MIDIPlayedBlock((list, context) => { playAll(list, into, clock); });
	try {
		playBoth(block, arrived.newReader());
	} finally {
		block.close();
	}
}

void playBoth(MIDIPlayedBlock block, BroadcastReader arrivals) {
	HiddenEndpoints hidden = HiddenEndpoints();
	MIDIEngine midi = MIDIEngine(() => CoreMIDIBackend(hidden));
	u32 synth = hide(MIDIDestinationCreateWithProtocol(MIDIClient.get(), appleText("btrc test synth"), kMIDIProtocol_2_0(), block));
	hidden.add(synth, false);
	MIDIOutput output = midi.openOutput(idOf(synth));
	until("the synthesizer", () => output.state == MIDIState.Connected);
	Console.print(output.deviceName);
	i64 later = Clock.monotonicNanos() + 100000000;
	output.send(MIDIMessage.noteOn(62).at(later));
	output.send(MIDIMessage.noteOn(60));
	i64 count = 0;
	until("two notes", () => {
		Vec4<i64>? item = arrivals.tryPop();
		if (item != null) {
			MIDIMessage message = messageOf(item);
			// CoreMIDI gives a message to another program at once, with the time at which it has to sound.
			Console.print(f"{message.kind} {message.note} {message.note == 60 || Math.abs(message.time - later) < 1000000}");
			count += 1;
		}
		return count == 2;
	});
	// A keyboard that is plugged in while the app runs, and pulled out with a key down.
	u32 keyboard = hide(MIDISourceCreateWithProtocol(MIDIClient.get(), appleText("btrc test keys"), kMIDIProtocol_2_0()));
	Vector<string> heard = [];
	string id = idOf(keyboard);
	MIDIInput keys = midi.openInput(id, (message) => { heard.push(f"{message.kind} {message.note}"); });
	until("nothing", () => keys.state == MIDIState.Waiting);
	hidden.add(keyboard, true);
	until("the keyboard", () => keys.state == MIDIState.Connected);
	play(keyboard, MIDIMessage.noteOn(64));
	until("a key", () => heard.length == 1);
	hidden.remove(keyboard, true);
	MIDIEndpointDispose(keyboard);
	until("its end", () => heard.length == 2 && keys.state != MIDIState.Connected);
	Console.print(string.join(heard, ", "));
	output.close();
	keys.close();
	midi.close();
	MIDIEndpointDispose(synth);
}
""", {
            'symbols = [\n\t"MIDIClientCreateWithBlock"': 'symbols = [\n\t"MIDISourceCreateWithProtocol", "MIDIDestinationCreateWithProtocol", '
            '"MIDIEndpointDispose", "MIDIObjectSetIntegerProperty", "kMIDIPropertyPrivate", "MIDIReceivedEventList", "MIDIClientCreateWithBlock"',
            "[native.bindings.overrides]\n": '[native.bindings.overrides]\nMIDISourceCreateWithProtocol = { parameters = { outSrc = "out" } }\n'
            'MIDIDestinationCreateWithProtocol = { parameters = { outDest = "out", readBlock = "callback_fn:MIDIPlayedBlock" } }\n',
        }), ["btrc test synth", "MIDIKind.NoteOn 60 true", "MIDIKind.NoteOn 62 true", "MIDIKind.NoteOn 64, MIDIKind.NoteOff 64"])

    @unittest.skipUnless(sys.platform == "linux" and os.access("/dev/snd/seq", os.R_OK | os.W_OK), "needs the kernel's sequencer")
    def test_messages_go_through_the_kernel_and_back(self):
        # "Midi Through" is a port of the kernel's own, which gives back what is sent to it.
        self.assertEqual(self.run_inside("""import Library.Audio.{MIDIMessage, MIDITables};
import Library.Audio.MIDIDevices.{MIDIBackend, MIDIDevice, MIDIEngine, MIDIInput, SequencerBackend};
import Library.Core.Concurrency.MainQueue;
import Library.Core.Time.Clock;
""" + UNTIL + """
void main() {
	MIDIDevice? through = null;
	for each in SequencerBackend().devices() {
		if (each.kind == MIDIDeviceKind.Loop && each.isInput) { through = each; }
	}
	if (through == null) {
		Console.print("no loop");
		return;
	}
	MIDIEngine midi = MIDIEngine();
	Vector<MIDIMessage> heard = [];
	MIDIInput keys = midi.openInput(through.id, (message) => { heard.push(message); });
	MIDIOutput output = midi.openOutput(through.id);
	until("the loop", () => keys.state == MIDIState.Connected && output.state == MIDIState.Connected);
	i64 later = Clock.monotonicNanos() + 200000000;
	output.send(MIDIMessage.noteOn(62).at(later));
	output.send(MIDIMessage.noteOn(60));
	output.send(MIDIMessage.controlChange(MIDIController.ModWheel, 0.5));
	until("three messages", () => heard.length == 3);
	// The kernel's queue and the monotonic clock are compared for each message, which takes some microseconds.
	Console.print(f"{heard[0].kind} {heard[0].note}, {heard[1].kind} {heard[1].control}, {heard[2].kind} {heard[2].note} {heard[2].time > later - 1000000} {heard[2].time < later + 1000000000}");
	// What the kernel has ahead of time is taken back, and the notes end.
	output.send(MIDIMessage.noteOn(70).at(Clock.monotonicNanos() + 900000000));
	output.close();
	until("the ends", () => heard.length >= 5);
	i64 end = Clock.monotonicNanos() + 1200000000;
	until("the time of the last note", () => Clock.monotonicNanos() > end);
	bool isTakenBack = true;
	for each in heard { isTakenBack = isTakenBack && !(each.kind == MIDIKind.NoteOn && each.note == 70); }
	Console.print(f"{isTakenBack}");
	keys.close();
	midi.close();
}
"""), ["MIDIKind.NoteOn 60, MIDIKind.Control 1, MIDIKind.NoteOn 62 true true", "true"])


@unittest.skipUnless(os.environ.get("BTRC_WINDOWS_LIVE"), "needs Windows, which a `wine` first on PATH stands for")
class WindowsTests(unittest.TestCase):
    def test_the_synthesizer_of_windows_is_found_and_takes_notes_until_it_is_closed(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw).resolve()
            package = folder / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("App", "Library.Core", "Library.Audio", "Library.Audio.MIDIDevices"))
            (package / "Main.btrc").write_text("""import Library.Audio.MIDIMessage;
import Library.Audio.MIDIDevices.{MIDIDevice, MIDIEngine};
import Library.Core.Concurrency.MainQueue;
import Library.Core.Time.Clock;
""" + UNTIL + """
void main() {
	MIDIEngine midi = MIDIEngine();
	string synth = "";
	until("the synthesizer", () => {
		for each in midi.outputs {
			synth = each.name.contains("Synth") ? each.id : synth;
		}
		return synth != "";
	});
	for each in midi.outputs { Console.print(f"output {each.name}"); }
	for each in midi.inputs { Console.print(f"input {each.name}"); }
	MIDIOutput output = midi.openOutput(synth);
	until("the open synthesizer", () => output.state == MIDIState.Connected);
	output.send(MIDIMessage.numberedControl(7, 0.0)); // The volume, so that nobody hears it.
	i64 now = Clock.monotonicNanos();
	for (i64 i = 0; i < 40; i += 1) {
		MIDIMessage on = MIDIMessage.noteOn(i32(40 + i), 0.5);
		MIDIMessage off = MIDIMessage.noteOff(i32(40 + i));
		output.send(on.at(now + i * 10000000));
		output.send(off.at(now + i * 10000000 + 5000000));
	}
	output.send(MIDIMessage.noteOn(90, 0.5)); // It still sounds when the output is closed.
	i64 end = now + 600000000;
	until("the notes", () => Clock.monotonicNanos() > end);
	Console.print(f"{output.state} '{output.failure}'");
	output.close();
	MIDIOutput none = midi.openOutput("no such device");
	i64 later = Clock.monotonicNanos() + 1500000000;
	until("the next look", () => Clock.monotonicNanos() > later);
	Console.print(f"{none.state} '{none.failure}'");
}
""")
            with real_headers.system("windows", self) as windows:
                compiler = native_sdks._script(folder / "cc", windows.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler), "SDKROOT": str(windows.headers)}):
                    built = build(package, folder / "store", target="windows")
            self.assertEqual(built.diagnostics, [])
            done = subprocess.run([real_headers.wine(), built.executable], cwd=folder, capture_output=True, text=True, timeout=300)
        lines = done.stdout.splitlines()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertIn("output Microsoft GS Wavetable Synth", lines)
        self.assertEqual(lines[-2:], ["MIDIState.Connected ''", "MIDIState.Waiting ''"])


if __name__ == "__main__":
    unittest.main()
