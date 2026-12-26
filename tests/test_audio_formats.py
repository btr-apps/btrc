"""Sound files that `Library.Audio` writes, read by ffmpeg, and files that ffmpeg writes, read by `Library.Audio`. And a WAV file that
grows past 4 GB, where its sizes no longer fit into 32 bits.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_formats.py
"""

from __future__ import annotations

import glob
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests.test_audio_engine import EngineProgram  # noqa: E402


def ffmpeg() -> str | None:
    return shutil.which("ffmpeg") or next(iter(sorted(glob.glob("/nix/store/*-ffmpeg-*-bin/bin/ffmpeg"), reverse=True)), None)


FILES = """
import Library.Audio.{AudioReader, AudioWriter, SampleFormat};
import Library.Audio.Devices.AudioFileBytes;
import Library.Core.Bytes.Bytes;
import Library.System.{Directory, File, Process};

/// A sample that a file with `bits` bits has exactly: a tone, noise, the loudest square wave, or silence before a quiet tone.
f32 sampleOf(i64 kind, i64 i, i64 c, i64 bits) {
	f64 scale = f64(1 << (bits - 1));
	f64 value = 0.0;
	switch (kind) {
		case 0: value = 0.7 * Math.sin(f64(i) * 0.05 * f64(c + 1));
		case 1: value = f64((i * 2654435761 + c * 40503) % 2000003) / 1000001.5 - 1.0;
		case 2: value = i % 7 < 3 ? 1.0 : -1.0;
		default: value = i % 9000 < 6000 ? 0.0 : 0.01 * Math.sin(f64(i) * 0.3);
	}
	return f32(Math.clamp(Math.round(value * scale), -scale, scale - 1.0) / scale);
}

void run(string program, Vector<string> args) {
	ProcessOutput done = Process.run(program, args);
	if (!done.isSuccess) { throw StateError(f"{args}: {done.stderr}"); }
}

/// How many of the samples that a program wrote one after the other aren't those of `sound`.
i64 wrongIn(const MemoryRange<u8> flat, Vector<MemoryRange<f32>> sound) {
	i64 frames = sound[0].length;
	if (flat.length != frames * sound.length * 4) { return -1; }
	i64 wrong = 0;
	for (i64 c = 0; c < sound.length; c += 1) {
		for (i64 i = 0; i < frames; i += 1) { wrong += Bytes.readF32LE(flat, (i * sound.length + c) * 4) != sound[c][i] ? 1 : 0; }
	}
	return wrong;
}

i64 wrongOf(IAudioReader reader, Vector<MemoryRange<f32>> sound) {
	i64 frames = sound[0].length;
	if (reader.frameCount != frames || reader.channels != sound.length) { return -1; }
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < reader.channels; c += 1) { all.push(MemoryRange.allocate<f32>(frames)); }
	i64 wrong = frames - reader.read(all, 0, frames);
	for (i64 c = 0; c < sound.length; c += 1) {
		for (i64 i = 0; i < frames; i += 1) { wrong += all[c][i] != sound[c][i] ? 1 : 0; }
	}
	return wrong;
}

/// Writes a file for ffmpeg and has it write one, and says how many samples each of the two reads wrong.
string compared(string ffmpeg, string folder, AudioFileKind kind, SampleFormat format, i64 rate, i64 channels, i64 sound) {
	i64 frames = 20011;
	i64 bits = format == SampleFormat.I16 ? 16 : 24;
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < channels; c += 1) {
		MemoryRange<f32> one = MemoryRange.allocate<f32>(frames);
		for (i64 i = 0; i < frames; i += 1) { one[i] = sampleOf(sound, i, c, bits); }
		all.push(one);
	}
	string end = kind == AudioFileKind.WAV ? "wav" : "flac";
	string ours = f"{folder}/ours.{end}";
	string theirs = f"{folder}/theirs.{end}";
	string flat = f"{folder}/flat";
	IAudioWriter writer = createAudio(AudioFileStore(ours), kind, f64(rate), channels, format);
	i64 done = 0;
	for (i64 part = 1000; done < frames; part = part * 3 % 7919 + 1) {
		i64 count = Math.min(part, frames - done);
		writer.write(all, done, count);
		done += count;
	}
	writer.finish();
	run(ffmpeg, ["-v", "error", "-xerror", "-y", "-i", ours, "-c:a", "pcm_f32le", "-f", "f32le", flat]);
	i64 wrong = wrongIn(File.readBytes(flat), all);
	bool isFLAC = kind == AudioFileKind.FLAC;
	string codec = isFLAC ? "flac" : format == SampleFormat.F32 ? "pcm_f32le" : format == SampleFormat.I16 ? "pcm_s16le" : "pcm_s24le";
	string samples = format == SampleFormat.F32 ? "flt" : format == SampleFormat.I16 ? "s16" : "s32";
	run(ffmpeg, ["-v", "error", "-y", "-i", ours, "-c:a", codec, "-sample_fmt", samples, theirs]);
	i64 wrongBack = wrongOf(openAudio(AudioFileBytes(theirs)), all);
	File.remove(ours);
	File.remove(theirs);
	return f"{wrong} {wrongBack}";
}
"""


class FormatTests(EngineProgram):
    @unittest.skipUnless(ffmpeg(), "needs ffmpeg")
    def test_ffmpeg_reads_the_same_samples_and_the_other_way_round(self):
        lines = self.run_lines(FILES + f"""
void main() {{
	string folder = Directory.makeTempDir("btrc-formats-");
	i64 number = 0;
	for format in [SampleFormat.I16, SampleFormat.I24, SampleFormat.F32] {{
		Vector<i64> counts = [1, 2, 6, 8];
		for channels in counts {{
			i64 rate = channels == 2 ? 44100 : channels == 6 ? 192000 : 48000;
			for kind in [AudioFileKind.WAV, AudioFileKind.FLAC] {{
				if (kind == AudioFileKind.FLAC && format == SampleFormat.F32) {{ continue; }}
				for sound in [number % 4, (number + 1) % 4] {{ Console.print(compared("{ffmpeg()}", folder, kind, format, rate, channels, sound)); }}
				number += 1;
			}}
		}}
	}}
	Directory.removeAll(folder);
}}
""")
        self.assertEqual(lines, ["0 0"] * 40)

    def test_a_wav_file_goes_on_past_4_gb(self):
        """The file keeps only its beginning and its last parts. All else reads as silence."""
        lines = self.run_lines("""
import Library.Audio.{AudioReader, AudioWriter, SampleFormat};
import Library.Core.Text.UTF8;

class LongFile implements IAudioStore, IAudioBytes {
	private MemoryRange<u8> front = MemoryRange.allocate<u8>(512);
	private MemoryRange<u8> last = MemoryRange.allocate<u8>(1 << 20);
	private i64 size = 0;
	LongFile() {}
	public i64 length { get => self.size; }

	public void writeAt(i64 offset, const MemoryRange<u8> bytes) {
		if (offset > self.size) { throw StateError("a part is missing"); }
		self.size = Math.max(self.size, offset + bytes.length);
		for (i64 i = offset; i < Math.min(offset + bytes.length, self.front.length); i += 1) { self.front[i] = bytes[i - offset]; }
		// A ring of the last bytes, which the header in front isn't one of.
		for (i64 i = Math.max(Math.max(bytes.length - self.last.length, self.front.length - offset), 0); i < bytes.length; i += 1) {
			self.last[(offset + i) % self.last.length] = bytes[i];
		}
	}

	public i64 readAt(i64 offset, MemoryRange<u8> buffer) {
		i64 count = Math.clamp(self.size - offset, 0, buffer.length);
		for (i64 i = 0; i < count; i += 1) {
			i64 at = offset + i;
			buffer[i] = at < self.front.length ? self.front[at] : at >= self.size - self.last.length ? self.last[at % self.last.length] : u8(0);
		}
		return count;
	}
}

/// The name that the file begins with, how many frames it has, and whether the last of them are the ones that were written last.
string found(LongFile file, i64 frames, i64 channels) {
	MemoryRange<u8> name = MemoryRange.allocate<u8>(4);
	file.readAt(0, name);
	IAudioReader reader = openAudio(file);
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < channels; c += 1) { all.push(MemoryRange.allocate<f32>(8)); }
	reader.seek(frames - 8);
	bool isRight = reader.frameCount == frames && reader.read(all, 0, 8) == 8;
	for (i64 c = 0; c < channels; c += 1) {
		for (i64 i = 0; i < 8; i += 1) { isRight = isRight && all[c][i] == f32(frames - 8 + i - c); }
	}
	return f"{UTF8.decodeLossy(name)} {isRight}";
}

void main() {
	LongFile file = LongFile();
	i64 channels = 64;
	i64 frameBytes = channels * 8;
	IAudioWriter writer = createAudio(file, AudioFileKind.WAV, 48000.0, channels, SampleFormat.F64);
	i64 border = 4294967296 / frameBytes;
	Vector<MemoryRange<f32>> part = [];
	for (i64 c = 0; c < channels; c += 1) { part.push(MemoryRange.allocate<f32>(8192)); }
	Vector<string> seen = [];
	while (writer.frameCount < border + 20) {
		// Long parts up to the border, and single frames across it.
		i64 count = border - 20 - writer.frameCount;
		count = count > 0 ? Math.min(count, 8192) : 1;
		if (count == 1 || writer.frameCount + 8192 >= border - 20) {
			for (i64 c = 0; c < channels; c += 1) {
				for (i64 i = 0; i < count; i += 1) { part[c][i] = f32(writer.frameCount + i - c); }
			}
		}
		writer.write(part, 0, count);
		if (count < 8192) {
			string now = found(file, writer.frameCount, channels);
			if (seen.isEmpty || seen[seen.length - 1] != now) {
				seen.push(now);
				Console.print(f"{now} {writer.frameCount * frameBytes < 4294967296}");
			}
		}
	}
	writer.finish();
	Console.print(found(file, writer.frameCount, channels));
}
""")
        # The name, whether the frames are right, and whether the samples are still shorter than 4 GB.
        self.assertEqual(lines, ["RIFF true true", "RF64 true false", "RF64 true"])


if __name__ == "__main__":
    unittest.main()
