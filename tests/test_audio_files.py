"""Sound files read part by part (`IAudioReader`), and played from the disk (`AudioPlayer`).

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_files.py
"""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests.test_audio_engine import EngineProgram  # noqa: E402
from tests.test_audio_graph import FLAC_LPC_16, FLAC_STEREO_32  # noqa: E402


def base64_of(text: str) -> str:
    """A file of `test_audio_graph`, which has them in base 85, for a program."""
    return base64.b64encode(base64.b85decode(text)).decode()


READING = """
import Library.Audio.{AudioReader, FLACCodec, FLACReader, SampleFormat, WAVCodec, WAVReader};
import Library.Core.Bytes.{Base64, Bytes};

/// Counts what is read of a file.
class Counted implements IAudioBytes {
	const MemoryRange<u8> bytes;
	i64 count = 0;
	Counted(const MemoryRange<u8> bytes) { self.bytes = bytes; }
	public i64 length { get => self.bytes.length; }
	public i64 readAt(i64 offset, MemoryRange<u8> buffer) {
		i64 there = Math.clamp(self.bytes.length - offset, 0, buffer.length);
		buffer.copyRange(0, self.bytes, offset, there);
		self.count += there;
		return there;
	}
}

/// All that a reader gives, in parts of a length that nothing else has.
Vector<MemoryRange<f32>> readAll(IAudioReader reader) {
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < reader.channels; c += 1) { all.push(MemoryRange.allocate<f32>(reader.frameCount)); }
	i64 at = 0;
	while (at < reader.frameCount) {
		i64 count = reader.read(all, at, Math.min(137, reader.frameCount - at));
		if (count == 0) { throw StateError("the reader ends too early"); }
		at += count;
	}
	if (reader.read(all, 0, 100) != 0) { throw StateError("there is more than the reader said"); }
	return all;
}

/// Noise that is never the same twice in a row, so each sample says where it is.
MemoryRange<i32> noise(i64 frames, i64 seed) {
	MemoryRange<i32> out = MemoryRange.allocate<i32>(frames);
	u64 state = u64(seed);
	for (i64 i = 0; i < frames; i += 1) {
		state = state * 6364136223846793005 + 1442695040888963407;
		out[i] = i32(i64(state >> 48) - 32768);
	}
	return out;
}

string refusal(Function<void()> work) {
	try {
		work();
	} catch (IError refused) { return refused.message(); }
	return "nothing";
}
"""


class ReaderTests(EngineProgram):
    def test_parts_of_a_file_are_what_the_whole_file_has(self):
        lines = self.run_lines(READING + f"""
void main() {{
	Vector<MemoryRange<f32>> sound = [MemoryRange.allocate<f32>(3000), MemoryRange.allocate<f32>(3000)];
	for (i64 i = 0; i < 3000; i += 1) {{ sound[0][i] = f32(Math.sin(f64(i) * 0.01)); sound[1][i] = f32(i) / 3000.0; }}
	for format in [SampleFormat.U8, SampleFormat.I16, SampleFormat.I24, SampleFormat.I32, SampleFormat.F32, SampleFormat.F64] {{
		MemoryRange<u8> file = WAVCodec.encode(WAVAudio(44100, format, sound));
		IAudioReader reader = openAudio(AudioBytesInMemory(file));
		Vector<MemoryRange<f32>> whole = WAVCodec.decode(file).channelData;
		Vector<MemoryRange<f32>> parts = readAll(reader);
		Console.print(f"{{reader.sampleRate}} {{reader.channels}} {{reader.speakers}} {{parts[0] == whole[0] && parts[1] == whole[1]}}");
	}}
	for text in ["{base64_of(FLAC_LPC_16)}", "{base64_of(FLAC_STEREO_32)}"] {{
		MemoryRange<u8> file = Base64.decode(text);
		IAudioReader reader = openAudio(AudioBytesInMemory(file));
		FLACAudio whole = FLACCodec.decode(file);
		Vector<MemoryRange<f32>> parts = readAll(reader);
		i64 same = 0;
		f64 scale = f64(1 << (whole.bitsPerSample - 1));
		for (i64 c = 0; c < whole.channels; c += 1) {{
			for (i64 i = 0; i < whole.frameCount; i += 1) {{ same += parts[c][i] == f32(f64(whole.channelPCM[c][i]) / scale) ? 1 : 0; }}
		}}
		Console.print(f"{{reader.frameCount == whole.frameCount}} {{same == whole.channels * whole.frameCount}}");
	}}
}}
""")
        self.assertEqual(lines, ["44100 2 3 true"] * 6 + ["true true"] * 2)

    def test_any_sample_of_a_long_file_is_found_without_reading_the_file(self):
        lines = self.run_lines(READING + """
i64 wrong(IAudioReader reader, MemoryRange<i32> left, MemoryRange<i32> right) {
	i64 wrong = 0;
	Vector<MemoryRange<f32>> part = [MemoryRange.allocate<f32>(1500), MemoryRange.allocate<f32>(1500)];
	for (i64 i = 0; i < 200; i += 1) {
		i64 at = i == 0 ? reader.frameCount - 1 : (i * 7919 * 101) % reader.frameCount;
		reader.seek(at);
		i64 count = reader.read(part, 0, 1500);
		if (reader.position != at + count || count != Math.min(1500, left.length - at)) { wrong += 1; }
		for (i64 j = 0; j < count; j += 1) {
			if (part[0][j] != f32(left[at + j]) / 32768.0 || part[1][j] != f32(right[at + j]) / 32768.0) { wrong += 1; }
		}
	}
	return wrong;
}

void main() {
	i64 frames = 1000003;
	MemoryRange<i32> left = noise(frames, 1);
	MemoryRange<i32> right = noise(frames, 2);
	MemoryRange<u8> file = FLACCodec.encode(FLACAudio(48000, 16, [left, right]), 4096);
	Counted bytes = Counted(file);
	FLACReader reader = FLACReader(bytes);
	bytes.count = 0;
	Console.print(f"{wrong(reader, left, right)} {bytes.count / 200 < file.length / 4}");
	// The same from an encoder that wrote into a pipe and never knew the length.
	file[21] = file[21] & u8(0xF0);
	for (i64 i = 22; i < 26; i += 1) { file[i] = u8(0); }
	FLACReader piped = FLACReader(AudioBytesInMemory(file));
	Console.print(f"{piped.frameCount == frames} {wrong(piped, left, right)}");
	piped.seek(-5);
	Console.print(piped.position);
	piped.seek(frames + 5);
	Vector<MemoryRange<f32>> part = [MemoryRange.allocate<f32>(1), MemoryRange.allocate<f32>(1)];
	Console.print(f"{piped.position == frames} {piped.read(part, 0, 1)}");
}
""")
        self.assertEqual(lines, ["0 true", "true 0", "0", "true 0"])

    def test_a_file_that_is_cut_or_no_sound_says_so(self):
        lines = self.run_lines(READING + """
void main() {
	MemoryRange<u8> flac = FLACCodec.encode(FLACAudio(48000, 16, [noise(100000, 1)]), 4096);
	FLACReader cut = FLACReader(AudioBytesInMemory(flac.sliceTo(flac.length / 2)));
	Console.print(refusal(() => { readAll(cut); }));
	Console.print(refusal(() => { cut.seek(99999); }));
	cut.seek(10);
	Console.print(cut.position);
	flac[flac.length / 2] = flac[flac.length / 2] ^ u8(1);
	Console.print(refusal(() => { readAll(FLACReader(AudioBytesInMemory(flac))); }));
	MemoryRange<f32> ramp = MemoryRange.allocate<f32>(100);
	for (i64 i = 0; i < 100; i += 1) { ramp[i] = f32(i) / 128.0; }
	MemoryRange<u8> wav = WAVCodec.encode(WAVAudio(8000, SampleFormat.I16, [ramp]));
	Console.print(refusal(() => { openAudio(AudioBytesInMemory(wav.sliceTo(100))); }));
	Console.print(refusal(() => { openAudio(AudioBytesInMemory("{}".toBytes())); }));
	Console.print(refusal(() => { openAudio(AudioBytesInMemory(MemoryRange.allocate<u8>(0))); }));
	// A file with 64 bits for its sizes: RF64, its ds64 chunk, and then what a WAV file has, with the largest number as sizes.
	MemoryRange<u8> large = MemoryRange.allocate<u8>(wav.length + 36 + 10);
	large.copyRange(0, wav, 0, 12);
	large.copyRange(48, wav, 12, wav.length - 12);
	Bytes.writeU32LE(large, 0, 0x34364652);
	Bytes.writeU32LE(large, 4, 0xFFFFFFFF);
	Bytes.writeU32LE(large, 12, 0x34367364);
	Bytes.writeU32LE(large, 16, 28);
	Bytes.writeU64LE(large, 28, 200);
	Bytes.writeU32LE(large, 48 + 24 + 4, 0xFFFFFFFF);
	// Another chunk after the samples, which are not to reach into it.
	Bytes.writeU32LE(large, wav.length + 36, 0x5453494C);
	Bytes.writeU32LE(large, wav.length + 40, 2);
	IAudioReader long = openAudio(AudioBytesInMemory(large));
	Console.print(f"{long.frameCount} {readAll(long)[0][64]}");
}
""")
        self.assertEqual(lines, [
            "FLAC file ends inside a frame", "FLAC file ends inside a frame", "10",
            "FLAC frame footer CRC-16 mismatch", "WAV RIFF chunkSize out of bounds", "this isn't a WAV or a FLAC file",
            "this isn't a WAV or a FLAC file", "100 0.5"])


if __name__ == "__main__":
    unittest.main()
