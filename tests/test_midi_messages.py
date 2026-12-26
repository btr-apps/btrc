"""MIDI messages: one form for what the bytes of a MIDI 1.0 cable and the packets of MIDI 2.0 say, and the way back.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_midi_messages.py
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc.build import build
from manifests import manifest

IMPORTS = """import Library.Audio.{MIDI, MIDIMessage, MIDITables, MIDITranslator};

/// All messages that a cable says with these bytes.
Vector<MIDIMessage> readAll(Vector<i64> bytes) {
	MIDITranslator cable = MIDITranslator();
	Vector<MIDIMessage> messages = [];
	for byte in bytes {
		MIDIMessage? message = cable.read(u8(byte));
		if (message != null) { messages.push(message); }
	}
	return messages;
}

/// The bytes of a message, as numbers with spaces in between.
string bytesOf(MIDIMessage message) {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(MAX_MIDI_BYTES);
	Vector<string> texts = [];
	for (i64 i = 0; i < writeMIDIBytes(message, bytes); i += 1) { texts.push(f"{bytes[i]}"); }
	return string.join(texts, " ");
}
"""

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)


class MessageTests(unittest.TestCase):
    def run_lines(self, body: str) -> list[str]:
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, {"BTRC_REPORT": "fail"}):
            package = Path(raw) / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("App", "Library.Core", "Library.Audio"))
            (package / "Main.btrc").write_text(IMPORTS + body)
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable], capture_output=True, text=True, timeout=120)
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            return done.stdout.splitlines()

    def test_a_cable_says_notes_controls_and_clocks(self):
        self.assertEqual(self.run_lines("""
void main() {
	// Data bytes without a status, as when the cable is plugged in, then notes that share one status, with a clock inside the second.
	for message in readAll([12, 13, 0x93, 60, 127, 64, 0xF8, 1, 60, 0, 0x83, 64, 64]) {
		Console.print(f"{message.kind} {message.channel} {message.note} {message.velocity}");
	}
	for message in readAll([0xB0, 1, 0, 1, 64, 1, 127, 64, 63, 64, 64]) { Console.print(f"{message.control} {message.value} {message.isOn} {message.isAtRest}"); }
	for message in readAll([0xE1, 0, 0, 0, 64, 127, 127, 0xD2, 127, 0xA3, 60, 64]) { Console.print(f"{message.kind} {message.channel} {message.bend} {message.value} {message.isAtRest}"); }
	for message in readAll([0xF2, 1, 2, 0xFA, 0xFB, 0xFC, 0xF6, 0xF3, 5]) { Console.print(f"{message.kind} {message.position}"); }
}
"""), ["MIDIKind.NoteOn 3 60 1", "MIDIKind.Clock 0 0 0", "MIDIKind.NoteOn 3 64 " + self.fraction(1), "MIDIKind.NoteOff 3 60 0",
       "MIDIKind.NoteOff 3 64 " + self.fraction(64),
       "1 0 false true", "1 0.5 true false", "1 1 true false", f"64 {self.short(self.wide(63) / 2**32)} false false", "64 0.5 true false",
       "MIDIKind.PitchBend 1 -1 0 false", "MIDIKind.PitchBend 1 0 0.5 true", "MIDIKind.PitchBend 1 1 1 false",
       "MIDIKind.Pressure 2 1 1 false", "MIDIKind.NotePressure 3 0 0.5 false",
       "MIDIKind.Position 257", "MIDIKind.Start 0", "MIDIKind.Continue 0", "MIDIKind.Stop 0", "MIDIKind.Other 0", "MIDIKind.Other 5"])

    @staticmethod
    def wide(value: int, bits: int = 7) -> int:
        """A value with 32 bits, as the MIDI 2.0 specification describes it: up to the middle a shift, and above it the bits
        below the first one again and again."""
        shifted = value << (32 - bits)
        if value <= 1 << (bits - 1):
            return shifted
        rest = f"{value & ((1 << (bits - 1)) - 1):0{bits - 1}b}"
        return shifted | int((rest * 32)[:32 - bits], 2)

    @staticmethod
    def short(value: float) -> str:
        return repr(value).removesuffix(".0")

    def fraction(self, velocity: int) -> str:
        return self.short((self.wide(velocity) >> 16) / 65535)

    def test_every_value_has_the_bits_that_the_specification_gives_it(self):
        lines = self.run_lines("""
void main() {
	for (i64 value = 0; value < 128; value += 1) {
		MIDIMessage control = readAll([0xB0, 1, value])[0];
		MIDIMessage note = readAll([0x80, 1, value])[0];
		MIDIMessage bend = readAll([0xE0, value, 127 - value])[0];
		Console.print(f"{control.second} {note.second} {bend.second}");
	}
}
""")
        self.assertEqual(lines, [f"{self.wide(v)} {self.wide(v) & 0xFFFF0000} {self.wide((127 - v) << 7 | v, 14)}" for v in range(128)])

    def test_every_channel_message_comes_back_as_it_was(self):
        self.assertEqual(self.run_lines("""
void main() {
	i64 wrong = 0;
	i64 count = 0;
	for (i64 status = 0x80; status < 0xF0; status += 1) {
		for (i64 one = 0; one < 128; one += 1) {
			bool prepares = status >> 4 == 0xB && (one == 0 || one == 32 || one >= 98 && one <= 101);
			for (i64 two = 0; two < 128 && !prepares; two += 1) {
				bool isShort = status >> 4 == 0xC || status >> 4 == 0xD;
				string wanted = isShort ? f"{status} {one}" : status >> 4 == 9 && two == 0 ? f"{status - 16} {one} 0" : f"{status} {one} {two}";
				Vector<i64> bytes = isShort ? [status, one] : [status, one, two];
				wrong += bytesOf(readAll(bytes)[0]) == wanted ? 0 : 1;
				count += 1;
			}
		}
	}
	Console.print(f"{count} {wrong}");
}
"""), [f"{(7 * 128 * 128 - 6 * 128) * 16} 0"])

    def test_a_setting_and_a_sound_of_a_bank_are_one_message(self):
        self.assertEqual(self.run_lines("""
void main() {
	// How far a pitch bend goes: 12 semitones, first without and then with cents; then nothing is chosen, and the knob is an ordinary one.
	for message in readAll([0xB4, 101, 0, 100, 0, 6, 12, 38, 50, 101, 127, 100, 127, 6, 1]) {
		Console.print(f"{message.kind} {message.channel} {message.bank} {message.control} {message.coarse} {message.fine}: {bytesOf(message)}");
	}
	for message in readAll([0xB0, 99, 1, 98, 8, 6, 64]) { Console.print(f"{message.kind} {message.bank} {message.control} {message.value}: {bytesOf(message)}"); }
	for message in readAll([0xC0, 5, 0xB0, 0, 2, 32, 3, 0xC0, 6]) { Console.print(f"{message.kind} {message.program} {message.soundBank}: {bytesOf(message)}"); }
}
"""), ["MIDIKind.Setting 4 0 0 12 0: 180 101 0 180 100 0 180 6 12 180 38 0",
       "MIDIKind.Setting 4 0 0 12 50: 180 101 0 180 100 0 180 6 12 180 38 50",
       f"MIDIKind.Control 4 6 6 1 {self.wide(1) >> 18 & 127}: 180 6 1",
       "MIDIKind.OwnSetting 1 8 0.5: 176 99 1 176 98 8 176 6 64 176 38 0",
       "MIDIKind.Program 5 null: 192 5", "MIDIKind.Program 6 259: 176 0 2 176 32 3 192 6"])

    def test_a_system_exclusive_message_of_any_length_goes_there_and_back(self):
        self.assertEqual(self.run_lines("""
void main() {
	i64 wrong = 0;
	for (i64 length = 0; length < 40; length += 1) {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(length);
		Vector<string> sent = ["240"];
		for (i64 i = 0; i < length; i += 1) {
			bytes[i] = u8((i * 37 + length) & 127);
			sent.push(f"{bytes[i]}");
		}
		sent.push("247");
		SystemExclusiveReader reader = SystemExclusiveReader();
		Vector<string> parts = [];
		Vector<u8>? whole = null;
		for message in systemExclusive(bytes) {
			parts.push(bytesOf(message));
			whole = reader.read(message) || whole;
		}
		wrong += string.join(parts, " ") == string.join(sent, " ") ? 0 : 1;
		wrong += whole != null && whole.length == length ? 0 : 1;
		for (i64 i = 0; whole != null && i < whole.length; i += 1) { wrong += whole[i] == bytes[i] ? 0 : 1; }
	}
	Console.print(wrong);
	// One that another status byte cuts off ends there, and the note after it is heard.
	for message in readAll([0xF0, 1, 2, 0x90, 60, 100]) { Console.print(f"{message.kind}: {bytesOf(message)}"); }
}
"""), ["0", "MIDIKind.SystemExclusive: 240 1 2 247", "MIDIKind.NoteOn: 144 60 100"])

    def test_an_app_makes_messages_from_values_between_0_and_1(self):
        self.assertEqual(self.run_lines("""
void main() {
	Console.print(bytesOf(MIDIMessage.noteOn(60, 1.0, 2)));
	Console.print(bytesOf(MIDIMessage.noteOn(60, 0.0))); // The softest note is still one.
	Console.print(bytesOf(MIDIMessage.noteOff(60)));
	Console.print(bytesOf(MIDIMessage.controlChange(MIDIController.ModWheel, 0.5)));
	Console.print(bytesOf(MIDIMessage.pitchBend(0.0)));
	Console.print(bytesOf(MIDIMessage.pitchBend(1.0)));
	Console.print(bytesOf(MIDIMessage.pitchBend(-2.0)));
	Console.print(bytesOf(MIDIMessage.pressure(1.5)));
	Console.print(bytesOf(MIDIMessage.programChange(7, 129)));
	Console.print(f"[{bytesOf(MIDIMessage.notePitchBend(60, 0.5))}]"); // MIDI 1.0 can't bend one note.
	MIDIMessage? played = MIDIMessage.ofEvent(MIDIEvent.noteOn(480, 1, 69, 64));
	if (played != null) { Console.print(f"{played.kind} {played.channel} {played.pitch}"); }
	Console.print(MIDIMessage.ofEvent(MIDIEvent.setTempoBPM(0, 120.0)) == null);
}
"""), ["146 60 127", "144 60 1", "128 60 0", "176 1 64", "224 0 64", "224 127 127", "224 0 0", "208 127", "176 0 1 176 32 1 192 7", "[]",
       "MIDIKind.NoteOn 1 440", "true"])


if __name__ == "__main__":
    unittest.main()
