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
            "FLAC frame footer CRC-16 mismatch", "WAV RIFF chunkSize out of bounds", "this isn't a WAV, a FLAC or an MP3 file",
            "this isn't a WAV, a FLAC or an MP3 file", "100 0.5"])

WRITING = READING.replace("AudioReader,", "AudioReader, AudioWriter,", 1) + """
/// A sound that a FLAC file can make shorter: a tone with a little noise, much of it alike in all channels.
Vector<MemoryRange<f32>> tones(i64 channels, i64 frames) {
	MemoryRange<i32> hiss = noise(frames, 5);
	Vector<MemoryRange<f32>> out = [];
	for (i64 c = 0; c < channels; c += 1) {
		MemoryRange<f32> channel = MemoryRange.allocate<f32>(frames);
		for (i64 i = 0; i < frames; i += 1) { channel[i] = f32(0.6 * Math.sin(f64(i) * 0.031) + 0.2 * Math.sin(f64(i * (c + 1)) * 0.0021) + f64(hiss[i]) / 3000000.0); }
		out.push(channel);
	}
	return out;
}

/// The largest difference between a file and the first samples of `sound`.
f64 difference(const MemoryRange<u8> file, Vector<MemoryRange<f32>> sound) {
	IAudioReader reader = openAudio(AudioBytesInMemory(file));
	Vector<MemoryRange<f32>> all = readAll(reader);
	f64 most = reader.channels == sound.length ? 0.0 : 9.0;
	for (i64 c = 0; c < reader.channels; c += 1) {
		for (i64 i = 0; i < reader.frameCount; i += 1) { most = Math.max(most, Math.abs(f64(all[c][i]) - f64(sound[c][i]))); }
	}
	return most;
}
"""


class WriterTests(EngineProgram):
    def test_a_file_is_whole_after_each_part(self):
        lines = self.run_lines(WRITING + """
/// Writes `sound` in parts, and says how far off a sample is at most in all the files that a crash could have left.
string written(AudioFileKind kind, SampleFormat format, f64 sampleRate, Vector<MemoryRange<f32>> sound) {
	AudioStoreInMemory file = AudioStoreInMemory();
	IAudioWriter writer = createAudio(file, kind, sampleRate, sound.length, format);
	i64 frames = sound[0].length;
	f64 most = 0.0;
	bool isBehind = openAudio(AudioBytesInMemory(file.bytes)).frameCount != 0;
	i64 at = 0;
	for (i64 part = 1; at < frames; part += 1) {
		i64 count = Math.min(frames - at, part * 977 % 6000);
		writer.write(sound, at, count);
		at += count;
		i64 there = openAudio(AudioBytesInMemory(file.bytes)).frameCount;
		isBehind = isBehind || writer.frameCount != at || there != (kind == AudioFileKind.WAV ? at : at - at % 4096);
		most = Math.max(most, difference(file.bytes, sound));
	}
	writer.finish();
	most = Math.max(most, difference(file.bytes, sound));
	isBehind = isBehind || openAudio(AudioBytesInMemory(file.bytes)).frameCount != frames;
	f64 step = sampleFormatIsFloat(format) ? 0.0 : 0.5 / f64(1 << (sampleFormatBitDepth(format) - 1));
	return f"{!isBehind} {most <= step} {file.bytes.length * 10 / (frames * sound.length * sampleFormatBytes(format))}";
}

void main() {
	Vector<i64> counts = [1, 2, 3, 6];
	for channels in counts {
		Vector<MemoryRange<f32>> sound = tones(channels, 20011);
		for format in [SampleFormat.U8, SampleFormat.I16, SampleFormat.I24, SampleFormat.I32, SampleFormat.F32, SampleFormat.F64] {
			Console.print(f"{written(AudioFileKind.WAV, format, 44100.0, sound)}");
		}
	}
	counts = [1, 2, 8];
	for channels in counts {
		Vector<MemoryRange<f32>> sound = tones(channels, 20011);
		for format in [SampleFormat.I16, SampleFormat.I24, SampleFormat.I32] { Console.print(written(AudioFileKind.FLAC, format, 96000.0, sound)); }
	}
}
""")
        self.assertEqual(lines[:24], ["true true 10"] * 24)
        for line in lines[24:]:
            whole, exact, tenths = line.split()
            self.assertEqual([whole, exact], ["true", "true"])
            self.assertLess(int(tenths), 9, "a FLAC file of tones is shorter than its samples")
        self.assertEqual(len(lines), 33)

    def test_sounds_that_are_silent_loud_or_noise_come_back_as_they_were(self):
        lines = self.run_lines(WRITING + """
void main() {
	i64 frames = 12289; // Three frames and one sample.
	MemoryRange<f32> silence = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> square = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> hiss = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> steady = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> coarse = MemoryRange.allocate<f32>(frames);
	MemoryRange<i32> numbers = noise(frames, 9);
	for (i64 i = 0; i < frames; i += 1) {
		square[i] = i / 3 % 2 == 0 ? f32(-1.0) : f32(1.0 - 1.0 / 32768.0);
		hiss[i] = f32(numbers[i]) / 32768.0;
		steady[i] = -0.25;
		coarse[i] = f32(numbers[i] / 4096) / 8.0; // Only the four upper bits are used.
	}
	for sound in [[silence], [square], [hiss], [steady], [coarse], [square, hiss], [hiss, hiss], [silence, square], [coarse, coarse, silence]] {
		AudioStoreInMemory file = AudioStoreInMemory();
		IAudioWriter writer = createAudio(file, AudioFileKind.FLAC, 48000.0, sound.length, SampleFormat.I16);
		writer.write(sound, 0, frames);
		writer.finish();
		// The decoder of whole files also compares the sum of all samples.
		FLACAudio whole = FLACCodec.decode(file.bytes);
		Console.print(f"{difference(file.bytes, sound)} {whole.frameCount} {file.bytes.length * 100 / (frames * 2 * sound.length)}");
	}
	AudioStoreInMemory file = AudioStoreInMemory();
	IAudioWriter loud = createAudio(file, AudioFileKind.WAV, 48000.0, 1, SampleFormat.I16);
	MemoryRange<f32> outside = MemoryRange.allocate<f32>(4);
	outside[0] = 3.0;
	outside[1] = -3.0;
	outside[2] = f32(Math.sqrt(-1.0)); // Not a number.
	outside[3] = 1.0;
	loud.write([outside], 0, 4);
	MemoryRange<f32> back = readAll(openAudio(AudioBytesInMemory(file.bytes)))[0];
	Console.print(f"{back[0]} {back[1]} {back[2]} {back[3]}");
	loud.finish();
	loud.finish();
	Console.print(refusal(() => { loud.write([silence], 0, 1); }));
	IAudioWriter pair = createAudio(AudioStoreInMemory(), AudioFileKind.FLAC, 48000.0, 2);
	Console.print(refusal(() => { pair.write([silence], 0, 1); }));
	Console.print(refusal(() => { pair.write([silence, silence], frames - 5, 6); }));
	Console.print(refusal(() => { createAudio(AudioStoreInMemory(), AudioFileKind.FLAC, 48000.0, 9); }));
	Console.print(refusal(() => { createAudio(AudioStoreInMemory(), AudioFileKind.FLAC, 48000.0, 1, SampleFormat.F32); }));
	Console.print(refusal(() => { createAudio(AudioStoreInMemory(), AudioFileKind.WAV, 0.0, 1); }));
}
""")
        # The samples, how many there are, and the percent of the 16 bits that they take: only noise needs all of it.
        self.assertEqual(lines[:9], [
            "0 12289 0", "0 12289 100", "0 12289 100", "0 12289 0", "0 12289 25", "0 12289 100", "0 12289 50", "0 12289 50", "0 12289 16"])
        self.assertEqual(lines[9:], [
            "0.9999695 -1 0 0.9999695", "the sound file is finished", "a part needs 1 samples from 0 on for each of 2 channels",
            "a part needs 6 samples from 12284 on for each of 2 channels", "a FLAC file can have 1 to 8 channels, and not 9",
            "a FLAC file has whole numbers for samples, and this asks for floating point",
            "a WAV file can have 1 to 3072000 samples a second, and not 0"])


PLAYING = """
import Library.Audio.{FLACCodec, SampleFormat, WAVCodec};
import Library.Audio.Devices.AudioPlayer;
import Library.System.{Directory, File};

/// A sound in which each sample says where it is: the frame's number, within what 24 bits can hold exactly.
MemoryRange<i32> count(i64 frames, i64 sign) {
	MemoryRange<i32> out = MemoryRange.allocate<i32>(frames);
	for (i64 i = 0; i < frames; i += 1) { out[i] = i32(sign * (i + 1)); }
	return out;
}

/// Which frame of the file a sample is, or -1 for silence.
i64 frameOf(f32 sample) { return i64(Math.round(f64(Math.abs(sample)) * 8388608.0)) - 1; }

/// How often silence comes after sound that says where it is.
i64 silencesIn(Vector<f32> heard) {
	i64 all = 0;
	bool isSound = false;
	for sample in heard {
		i64 frame = frameOf(sample);
		all += isSound && frame < 0 ? 1 : 0;
		isSound = frame >= (isSound ? 0 : 1000);
	}
	return all;
}

/// What a window does: it can't wait, not even when it lets go of a player.
@ui AudioPlayer opened(AudioEngine audio, string path) {
	AudioPlayer player = audio.openFile(path);
	player.play();
	return player;
}

@ui void drop(Vector<AudioPlayer> players) { players.clear(); }

AudioEngine engineOf(VirtualAudioBackend devices) { return AudioEngine(connect = () => devices); }

f32 last(VirtualAudioBackend devices, i64 channel) {
	Vector<f32> heard = devices.played("virtual", channel);
	return heard.isEmpty ? 0.0 : heard[heard.length - 1];
}
"""


class PlayerTests(EngineProgram):
    def test_a_player_that_ends_closes_its_file(self):
        lines = self.run_lines(PLAYING + """
import Library.Audio.Devices.AudioFileBytes;

i64 lengthOf(string path) { return AudioFileBytes(path).length; }

void main() {
	string path = f"{Directory.makeTempDir()}/count.wav";
	File.writeBytes(path, WAVCodec.encode(WAVAudio(8000, SampleFormat.I16, [MemoryRange.allocate<f32>(8000)])));
	i64 sum = 0;
	for (i64 i = 0; i < 1000; i += 1) { sum += lengthOf(path); }
	Console.print(sum);
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	for (i64 i = 0; i < 100; i += 1) {
		AudioPlayer player = audio.openFile(path);
		until(devices, "an open file", () => player.duration > 0.0 || player.failure != "");
		if (player.failure != "") { Console.print(player.failure); }
		player.close();
	}
	Console.print("closed");
}
""", open_files=64)
        self.assertEqual(lines, [str(1000 * 16044), "closed"])

    def test_a_file_plays_to_its_end_and_says_so_once(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string folder = Directory.makeTempDir();
	string path = f"{folder}/count.flac";
	File.writeBytes(path, FLACCodec.encode(FLACAudio(8000, 24, [count(40000, 1), count(40000, -1)]), 4096));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	i64 ends = 0;
	AudioPlayer player = audio.openFile(path, whenEnded = () => { ends += 1; });
	Console.print(f"{player.isPlaying} {player.duration}");
	player.toggle();
	until(devices, "an open file", () => player.duration > 0.0);
	Console.print(f"{player.isPlaying} {player.duration} {player.sampleRate}");
	until(devices, "the first second", () => player.seconds.value > 1.0);
	until(devices, "the end", () => player.isEnded);
	Console.print(f"{player.isPlaying} {player.seconds.value} {player.share.value} {ends} {player.gaps} '{player.failure}'");
	Vector<f32> left = devices.played("virtual", 0);
	Vector<f32> right = devices.played("virtual", 1);
	i64 begin = 0;
	while (frameOf(left[begin]) < 1000) { begin += 1; }
	i64 wrong = 0;
	for (i64 i = 0; i < 39000; i += 1) { wrong += frameOf(left[begin + i]) == 1000 + i && right[begin + i] == -left[begin + i] ? 0 : 1; }
	Console.print(f"{wrong} {frameOf(left[begin + 39000])}");
	// Playing on after the end begins again.
	player.play();
	until(devices, "the start again", () => player.seconds.value > 0.1 && player.seconds.value < 1.0);
	Console.print(f"{player.isEnded} {ends}");
}
""")
        self.assertEqual(lines, ["false 0", "true 5 8000", "false 5 1 1 0 ''", "0 -1", "false 1"])

    def test_a_jump_goes_to_the_exact_sample_and_leaves_no_silence(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string folder = Directory.makeTempDir();
	string path = f"{folder}/count.flac";
	File.writeBytes(path, FLACCodec.encode(FLACAudio(8000, 24, [count(800000, 1)]), 4096));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	AudioPlayer player = audio.openFile(path);
	// Before the file is open, and while it doesn't play.
	player.seconds.value = 50.0;
	player.play();
	until(devices, "the place", () => frameOf(last(devices, 0)) > 401000);
	Vector<f32> heard = devices.played("virtual", 0);
	i64 begin = 0;
	while (heard[begin] == 0.0) { begin += 1; }
	i64 quiet = 0;
	for (i64 i = begin; i < heard.length; i += 1) { quiet += heard[i] == 0.0 ? 1 : 0; }
	// The first sample of a fade is silent.
	i64 first = frameOf(heard[begin + 200]) - 200;
	Console.print(f"{quiet} {first == 400000 || first == 400001}");
	// Jumps while it plays: only the last one counts, and there is sound all the time.
	for (i64 i = 0; i < 20; i += 1) { player.seconds.value = f64(i); }
	player.share.value = 0.25;
	Console.print(player.seconds.value);
	i64 from = devices.played("virtual", 0).length;
	until(devices, "the next place", () => frameOf(last(devices, 0)) > 200900 && frameOf(last(devices, 0)) < 210000);
	heard = devices.played("virtual", 0);
	for (i64 i = from; i < heard.length; i += 1) { quiet += heard[i] == 0.0 ? 1 : 0; }
	i64 at = heard.length - 1;
	while (frameOf(heard[at]) - 1 == frameOf(heard[at - 1])) { at -= 1; }
	Console.print(f"{quiet} {frameOf(heard[at]) - 200000 >= 38 && frameOf(heard[at]) - 200000 <= 40}");
	player.pause();
	until(devices, "a pause", () => player.sound.state == AudioStreamState.Stopped);
	player.seconds.value = 10.0;
	Console.print(f"{player.seconds.value} {player.isPlaying}");
	i64 paused = devices.played("virtual", 0).length;
	player.play();
	until(devices, "the third place", () => frameOf(last(devices, 0)) > 80200 && frameOf(last(devices, 0)) < 90000);
	heard = devices.played("virtual", 0);
	// The sound before the pause isn't heard again.
	i64 old = 0;
	for (i64 i = paused; i < heard.length; i += 1) { old += frameOf(heard[i]) > 100000 ? 1 : 0; }
	Console.print(f"{old} {player.gaps}");
}
""")
        self.assertEqual(lines, ["0 true", "25", "0 true", "10 false", "0 0"])

    def test_who_reads_the_place_and_the_level_only_once_gets_what_is_heard_now(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string path = f"{Directory.makeTempDir()}/count.flac";
	File.writeBytes(path, FLACCodec.encode(FLACAudio(48000, 24, [count(480000, 1)]), 4096));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	AudioPlayer player = audio.openFile(path);
	player.play();
	until(devices, "sound", () => frameOf(last(devices, 0)) > 4800);
	Function<void(string)> compare = (what) => {
		i64 frame = frameOf(last(devices, 0));
		bool isPlace = Math.abs(player.seconds.value - f64(frame) / 48000.0) < 0.02;
		bool isLevel = Math.abs(player.sound.level - f64(last(devices, 0))) < 0.001;
		Console.print(f"{what}: {isPlace} {isLevel}");
	};
	for (i64 round = 1; round <= 3; round += 1) {
		// Nobody looks for a second and a half.
		for (i64 i = 0; i < 150; i += 1) { devices.run(0.01); Clock.sleepNanos(1000000); }
		compare(f"after {frameOf(last(devices, 0)) / 48000} s");
	}
	player.pause();
	until(devices, "a pause", () => player.sound.state == AudioStreamState.Stopped);
	f64 paused = player.seconds.value;
	Clock.sleepNanos(150000000);
	Console.print(f"{player.seconds.value == paused} {paused > 4.5} {player.sound.level}");
	player.seconds.value = 2.0;
	Console.print(player.seconds.value);
}
""")
        self.assertEqual(lines, ["after 1 s: true true", "after 3 s: true true", "after 4 s: true true", "true true 0", "2"])

    def test_jumps_and_pauses_never_click(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string path = f"{Directory.makeTempDir()}/steady.wav";
	MemoryRange<f32> steady = MemoryRange.allocate<f32>(48000 * 60);
	steady.fill(0.5);
	File.writeBytes(path, WAVCodec.encode(WAVAudio(48000, SampleFormat.I16, [steady])));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 32);
	AudioEngine audio = engineOf(devices);
	AudioPlayer player = audio.openFile(path);
	player.play();
	for (i64 i = 0; i < 120; i += 1) {
		until(devices, f"sound {i}", () => last(devices, 0) > 0.49);
		i64 kind = i % 4;
		if (kind == 0) { player.pause(); }
		// The stream may still fade out, or have stopped, or play on.
		for (i64 wait = 0; wait < i % 9; wait += 1) { devices.run(0.001); MainThread.waitForValues(200000); }
		player.seconds.value = f64(i % 50);
		for (i64 wait = 0; wait < i % 5; wait += 1) { devices.run(0.001); MainThread.waitForValues(200000); }
		if (kind == 1) { player.pause(); }
		if (kind == 2) { player.seconds.value = f64(i % 7); }
		for (i64 wait = 0; wait < i % 7; wait += 1) { devices.run(0.001); MainThread.waitForValues(200000); }
		player.play();
		devices.run(0.0007);
	}
	Console.print(f"{largestStep(devices.played("virtual", 0)) < 0.02} {player.gaps}");
}
""")
        self.assertEqual(lines, ["true 0"])

    def test_a_disk_that_is_too_slow_gives_silence_which_is_counted_and_then_the_next_sample(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string path = f"{Directory.makeTempDir()}/count.flac";
	File.writeBytes(path, FLACCodec.encode(FLACAudio(8000, 24, [count(800000, 1)]), 4096));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	AudioPlayer player = audio.openFile(path);
	player.play();
	until(devices, "sound", () => frameOf(last(devices, 0)) > 1000);
	// Every thread of the pool gets a job that takes until `free` is set, as if each waited for a disk.
	Atomic<bool> free = Atomic<bool>(false);
	JobQueue<i64> others = JobQueue<i64>(JobGroup(), 256, (i64 number, RunningJob job) => {
		while (!free.get()) { Clock.sleepNanos(1000000); }
	});
	for (i64 i = 0; i < 256; i += 1) { others.add(i, JobPriority.Critical); }
	devices.run(10.0);
	Console.print(last(devices, 0));
	i64 heard = 0;
	for sample in devices.played("virtual", 0) { heard = Math.max(heard, frameOf(sample)); }
	free.set(true);
	until(devices, "sound again", () => frameOf(last(devices, 0)) > heard + 1000);
	// On a busy machine the file can come too late once more. The player counts as many gaps as anyone hears.
	until(devices, "the count", () => player.gaps == silencesIn(devices.played("virtual", 0)));
	i64 expected = -1;
	i64 wrong = 0;
	for sample in devices.played("virtual", 0) {
		i64 frame = frameOf(sample);
		if (frame < 1000) { continue; }
		wrong += expected < 0 || frame == expected ? 0 : 1;
		expected = frame + 1;
	}
	Console.print(f"{wrong} {player.gaps > 0} '{player.failure}'");
}
""")
        self.assertEqual(lines, ["0", "0 true ''"])

    def test_a_jump_is_heard_after_the_device_went_away_in_the_middle_of_the_last_one(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string path = f"{Directory.makeTempDir()}/count.flac";
	File.writeBytes(path, FLACCodec.encode(FLACAudio(8000, 24, [count(800000, 1)]), 4096));
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 16);
	AudioEngine audio = engineOf(devices);
	AudioPlayer player = audio.openFile(path);
	player.seconds.value = 30.0;
	player.play();
	for (i64 i = 0; i < 10; i += 1) {
		i64 place = 1 + i % 2 * 50;
		until(devices, f"sound {i}", () => player.sound.state == AudioStreamState.Running && frameOf(last(devices, 0)) > 240000);
		player.seconds.value = f64(place);
		// Stops within the fade: the last sample is between two places then. The sound itself gets to frame 265,000 only after three
		// seconds, which is more than these blocks.
		bool isMixed = false;
		for (i64 block = 0; !isMixed && block < 8000; block += 1) {
			MainThread.waitForValues(300000);
			devices.run(0.0003);
			f64 frame = f64(last(devices, 0)) * 8388608.0;
			isMixed = frame > 20000.0 && frame < 230000.0 || frame > 265000.0 && frame < 395000.0;
		}
		if (!isMixed) { Console.print("missed the fade"); }
		devices.unplug("virtual");
		until(devices, f"a lost device {i}", () => player.sound.state != AudioStreamState.Running);
		player.seconds.value = 30.0;
		devices.plugIn(VirtualAudioBackend.device("virtual", 48000.0, 16, 0, 2, true));
		until(devices, f"the next place {i}", () => frameOf(last(devices, 0)) > 240000 && frameOf(last(devices, 0)) < 260000);
	}
	Console.print("each place came");
}
""")
        self.assertEqual(lines, ["each place came"])

    def test_a_file_that_is_missing_or_broken_says_why(self):
        lines = self.run_lines(PLAYING + """
void main() {
	string folder = Directory.makeTempDir();
	VirtualAudioBackend devices = VirtualAudioBackend.simple(48000.0, 128);
	AudioEngine audio = engineOf(devices);
	AudioPlayer missing = audio.openFile(f"{folder}/nothing.wav");
	missing.play();
	until(devices, "a reason", () => missing.failure != "");
	Console.print(f"{missing.failure.contains("nothing.wav")} {missing.isPlaying}");
	string text = f"{folder}/text.wav";
	File.writeText(text, "Hello");
	AudioPlayer wrong = audio.openFile(text);
	until(devices, "a reason", () => wrong.failure != "");
	Console.print(wrong.failure);
	string path = f"{folder}/broken.flac";
	MemoryRange<u8> file = FLACCodec.encode(FLACAudio(8000, 24, [count(80000, 1)]), 4096);
	file[file.length / 2] = file[file.length / 2] ^ u8(1);
	File.writeBytes(path, file);
	Vector<AudioPlayer> players = [opened(audio, path)];
	AudioPlayer broken = players[0];
	drop(players);
	until(devices, "the end", () => broken.isEnded);
	Console.print(f"{broken.failure} {frameOf(last(devices, 0))}");
	i64 most = 0;
	for sample in devices.played("virtual", 0) { most = Math.max(most, frameOf(sample)); }
	Console.print(most + 1);
}
""")
        self.assertEqual(lines, [
            "true false", "this isn't a WAV, a FLAC or an MP3 file", "FLAC frame footer CRC-16 mismatch -1", str(9 * 4096)])


if __name__ == "__main__":
    unittest.main()
