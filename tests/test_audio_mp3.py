"""MP3 files: what LAME and `Library.Audio` write, read by ffmpeg, mpg123 and `Library.Audio`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_mp3.py
"""

from __future__ import annotations

import glob
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests.test_audio_engine import EngineProgram
from tests.test_audio_formats import ffmpeg


def mpg123() -> str | None:
    return shutil.which("mpg123") or next(iter(sorted(glob.glob("/nix/store/*-mpg123-*/bin/mpg123"), reverse=True)), None)


MUSIC = """
import Library.Audio.{AudioReader, AudioWriter};
import Library.Audio.Devices.AudioFileBytes;
import Library.Core.Bytes.{Bytes, ByteWriter};
import Library.System.{Directory, File, Process};

/// How much of a period has passed at `t`.
f64 since(f64 t, f64 period) { return t - period * Math.floor(t / period); }

/// A chord that is struck again and again, a tone that sweeps, and a drum. Both channels have some of it alike.
Vector<MemoryRange<f32>> musicOf(i64 frames, i64 channels, i64 rate) {
	Vector<MemoryRange<f32>> all = [];
	u64 state = 7;
	for (i64 c = 0; c < channels; c += 1) {
		MemoryRange<f32> one = MemoryRange.allocate<f32>(frames);
		for (i64 i = 0; i < frames; i += 1) {
			f64 t = f64(i) / f64(rate);
			f64 struck = Math.exp(-4.0 * since(t, 0.5));
			state = state * 6364136223846793005 + 1442695040888963407;
			f64 drum = f64(state >> 32) / 4294967296.0 - 0.5;
			one[i] = f32(0.25 * struck * (Math.sin(t * 1382.0) + 0.5 * Math.sin(t * 2073.0 * f64(c + 1)))
				+ 0.1 * Math.sin(t * t * 3000.0) + 0.5 * drum * Math.exp(-40.0 * since(t, 0.37)));
		}
		all.push(one);
	}
	return all;
}

MemoryRange<u8> flatOf(Vector<MemoryRange<f32>> sound) {
	ByteWriter out = ByteWriter(sound[0].length * sound.length * 4);
	for (i64 i = 0; i < sound[0].length; i += 1) {
		for (i64 c = 0; c < sound.length; c += 1) { out.writeF32LE(sound[c][i]); }
	}
	return out.toMemoryRange();
}

Vector<MemoryRange<f32>> soundOf(const MemoryRange<u8> flat, i64 channels) {
	Vector<MemoryRange<f32>> sound = [];
	for (i64 c = 0; c < channels; c += 1) {
		MemoryRange<f32> one = MemoryRange.allocate<f32>(flat.length / 4 / channels);
		for (i64 i = 0; i < one.length; i += 1) { one[i] = Bytes.readF32LE(flat, (i * channels + c) * 4); }
		sound.push(one);
	}
	return sound;
}

Vector<MemoryRange<f32>> readAll(IAudioReader reader) {
	Vector<MemoryRange<f32>> all = [];
	for (i64 c = 0; c < reader.channels; c += 1) { all.push(MemoryRange.allocate<f32>(reader.frameCount)); }
	i64 at = 0;
	while (at < reader.frameCount) {
		i64 count = reader.read(all, at, Math.min(1009, reader.frameCount - at));
		if (count == 0) { throw StateError(f"the reader ends at {at} of {reader.frameCount}"); }
		at += count;
	}
	return all;
}

/// By how many dB the sound is louder than what `other` has different, or -1000 if it isn't as long.
f64 clearness(Vector<MemoryRange<f32>> sound, Vector<MemoryRange<f32>> other) {
	if (sound.length != other.length || sound[0].length != other[0].length) { return -1000.0; }
	f64 power = 0.0;
	f64 noise = 0.0;
	for (i64 c = 0; c < sound.length; c += 1) {
		for (i64 i = 0; i < sound[c].length; i += 1) {
			f64 difference = f64(sound[c][i]) - f64(other[c][i]);
			power += f64(sound[c][i]) * f64(sound[c][i]);
			noise += difference * difference;
		}
	}
	return 10.0 * Math.log10(power / Math.max(noise, 0.0000000000000001));
}

MemoryRange<u8> written(Vector<MemoryRange<f32>> sound, i64 rate, i64 bitrate) {
	AudioStoreInMemory store = AudioStoreInMemory();
	IAudioWriter writer = createAudio(store, AudioFileKind.MP3, f64(rate), sound.length, bitrate = bitrate);
	i64 done = 0;
	for (i64 part = 1000; done < sound[0].length; part = part * 3 % 7919 + 1) {
		i64 count = Math.min(part, sound[0].length - done);
		writer.write(sound, done, count);
		done += count;
	}
	writer.finish();
	return store.bytes;
}

void run(string program, Vector<string> args) {
	ProcessOutput done = Process.run(program, args);
	if (!done.isSuccess || done.stderr != "") { throw StateError(f"{args}: {done.stderr}"); }
}
"""


# How many bands have a loudness of each length at the lower rates (ISO/IEC 13818-3, 2.4.3.2): a row for each way to share the bits, with
# the counts for long, short and mixed blocks.
SLOW_COUNTS = (((6, 5, 5, 5), (9, 9, 9, 9), (6, 9, 9, 9)), ((6, 5, 7, 3), (9, 9, 12, 6), (6, 9, 12, 6)), ((11, 10, 0, 0), (18, 18, 0, 0), (15, 18, 0, 0)),
               ((7, 7, 7, 0), (12, 12, 12, 0), (6, 15, 12, 0)), ((6, 6, 6, 3), (12, 9, 9, 6), (6, 12, 9, 6)), ((8, 8, 5, 0), (15, 12, 9, 0), (6, 18, 9, 0)))
FULL_LENGTHS = ((0, 0), (0, 1), (0, 2), (0, 3), (3, 0), (1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3), (3, 1), (3, 2), (3, 3), (4, 2), (4, 3))
LONG, SHORT = 0, 2


def scale_groups(kind: int, is_full: bool, has_places: bool, shape: int) -> list[tuple[int, int]]:
    """How many bands have a loudness of how many bits, for a long, a short or a mixed block."""
    if is_full:
        low, high = FULL_LENGTHS[kind]
        return [(count, low if at < 2 else high) for at, count in enumerate(((6, 5, 5, 5), (9, 9, 9, 9), (8, 9, 9, 9))[shape])]
    if has_places:
        half = kind // 2
        row, sizes = ((3, (half // 36, half % 36 // 6, half % 6, 0)) if half < 180 else (4, ((half - 180) // 16, (half - 180) // 4 % 4, (half - 180) % 4, 0))
                      if half < 244 else (5, ((half - 244) // 3, (half - 244) % 3, 0, 0)))
    else:
        row, sizes = ((0, (kind // 80, kind // 16 % 5, kind // 4 % 4, kind % 4)) if kind < 400 else (1, ((kind - 400) // 20, (kind - 400) // 4 % 5, (kind - 400) % 4, 0))
                      if kind < 500 else (2, ((kind - 500) // 3, (kind - 500) % 3, 0, 0)))
    return list(zip(SLOW_COUNTS[row][shape], sizes, strict=True))


def next_block(chance: random.Random, blocks: tuple[int, ...], last: int) -> int:
    """Next legal block kind: a short block comes after a start or short block, and a stop block follows it (ISO/IEC 11172-3, 2.4.3.4.9)."""
    if SHORT not in blocks or blocks == (SHORT,):
        return chance.choice(blocks)
    if last == 1:
        return SHORT
    if last == SHORT:
        return chance.choice((SHORT, 3))
    return chance.choice((LONG, 1))


def random_frame(chance: random.Random, rate: int, blocks: tuple[int, ...], mixed: bool, extension: int, state: list[int]) -> bytes:
    """A frame that no encoder here writes: its values are only 0, 1 and -1, which have a code without a table, and all else is by chance."""
    rates = (44100, 48000, 32000, 22050, 24000, 16000, 11025, 12000, 8000)
    is_full, at = rate >= 32000, rates.index(rate)
    side, main, kinds = [], [], []

    def put(to: list[str], value: int, bits: int) -> None:
        if bits:
            to.append(f"{value:0{bits}b}")

    put(side, 0, 9 if is_full else 8)
    put(side, 0, 3 if is_full else 2)
    for _ in range(2 if is_full else 1):
        state[0] = next_block(chance, blocks, state[0])
        kinds.append(state[0])
    shared = [chance.getrandbits(4) if is_full and SHORT not in kinds else 0 for _ in range(2)]
    for each in shared if is_full else ():
        put(side, each, 4)
    for granule, block in enumerate(kinds):
        is_mixed = mixed and block != LONG
        shape = 0 if block != SHORT else 2 if is_mixed else 1
        for channel in range(2):
            own: list[str] = []
            has_places = channel == 1 and extension & 1 == 1
            if is_full:
                kind = chance.randrange(16)
            elif has_places:
                # At the lower rates, mpg123 treats 0-bit groups as "no place", while ffmpeg and btrc take 0.
                valid = [k for k in range(488) if all(bits > 0 for count, bits in scale_groups(k, False, True, shape) if count > 0)]
                kind = chance.choice(valid)
            else:
                kind = chance.randrange(512)
            for group, (count, bits) in enumerate(scale_groups(kind, is_full, has_places, shape)):
                if granule == 1 and shared[channel] >> (3 - group) & 1:
                    continue
                for _ in range(count):
                    # MPEG-1 places are 0..7 (8..15 is undefined and reads past mpg123's table); at the lower rates ffmpeg's table stops
                    # before 16 and the two programs disagree on 7 and on the highest number.
                    if has_places and is_full:
                        allowed = list(range(min(1 << bits, 8)))
                    elif has_places:
                        allowed = [each for each in range(min(1 << bits, 16)) if bits == 0 or each not in (7, (1 << bits) - 1)]
                    else:
                        allowed = list(range(1 << bits))
                    put(own, chance.choice(allowed), bits)
            # On MPEG-1 intensity stereo, mpg123 leaves band 0 out of intensity stereo even when ch1 is silent there; keep band 0 non-zero in
            # ch1 so both reference decoders agree with the standard on every remaining band.
            min_quads = 0 if not (is_full and has_places) else 3 if block == SHORT and not is_mixed else 1
            if channel == 0:
                quads = chance.randrange(100, 145)
            elif min_quads:
                quads = chance.randrange(min_quads, 94)
            else:
                quads = chance.choice((0, chance.randrange(94)))
            for quad in range(quads):
                values = [chance.choice((0, 0, 1, -1)) for _ in range(4)]
                if quad < min_quads and not any(values):
                    values[0] = 1
                put(own, sum(1 << 3 - i for i, value in enumerate(values) if value == 0), 4)
                own += ["1" if value < 0 else "0" for value in values if value]
            whole = "".join(own)
            main.append(whole)
            put(side, len(whole), 12)
            put(side, 0, 9)
            put(side, chance.randrange(140, 166), 8)
            put(side, kind, 4 if is_full else 9)
            put(side, int(block != LONG), 1)
            if block == LONG:
                put(side, 0, 15 + 7)
            else:
                put(side, block, 2)
                put(side, int(is_mixed), 1)
                put(side, 0, 10)
                put(side, chance.getrandbits(9), 9)
            if is_full:
                put(side, chance.getrandbits(1), 1)
            put(side, chance.getrandbits(1), 1)
            put(side, 1, 1)
    header = f"{0xFFF if rate >= 16000 else 0xFFE:012b}{int(is_full)}011{14:04b}{at % 3:02b}0001{extension:02b}0000"
    size = 144 * 320000 // rate if is_full else 72 * 160000 // rate
    bits = header + "".join(side) + "".join(main)
    if len(bits) > size * 8:
        raise ValueError(f"{len(bits)} bits don't fit into {size} bytes")
    return int(bits.ljust(size * 8, "0"), 2).to_bytes(size, "big")


class OtherProgramsTests(EngineProgram):
    @unittest.skipUnless(ffmpeg(), "needs ffmpeg")
    def test_the_reader_hears_the_same_as_ffmpeg_in_files_of_lame(self):
        kinds = [(44100, 2, "-b:a 128k"), (44100, 2, "-q:a 2"), (44100, 2, "-q:a 0 -joint_stereo 0"), (48000, 2, "-b:a 320k -reservoir 0"),
                 (48000, 1, "-b:a 64k"), (32000, 2, "-b:a 96k"), (24000, 2, "-b:a 64k"), (22050, 1, "-q:a 4"), (16000, 2, "-b:a 32k"),
                 (12000, 2, "-b:a 32k"), (11025, 1, "-q:a 5"), (8000, 1, "-b:a 16k"), (8000, 2, "-b:a 24k")]
        lines = self.run_lines(MUSIC + f"""
void compare(string folder, i64 rate, i64 channels, Vector<string> options) {{
	string flat = f"{{folder}}/flat";
	Vector<MemoryRange<f32>> sound = musicOf(rate * 3 + 77, channels, rate);
	File.writeBytes(flat, flatOf(sound));
	Vector<string> more = ["-v", "error", "-y", "-f", "f32le", "-ar", f"{{rate}}", "-ac", f"{{channels}}", "-i", flat, "-c:a", "libmp3lame"];
	for option in options {{ more.push(option); }}
	more.push(f"{{folder}}/lame.mp3");
	run("{ffmpeg()}", more);
	run("{ffmpeg()}", ["-v", "error", "-y", "-i", f"{{folder}}/lame.mp3", "-f", "f32le", flat]);
	Vector<MemoryRange<f32>> theirs = soundOf(File.readBytes(flat), channels);
	IAudioReader reader = openAudio(AudioFileBytes(f"{{folder}}/lame.mp3"));
	Vector<MemoryRange<f32>> ours = readAll(reader);
	Console.print(f"{{ours[0].length == sound[0].length}} {{clearness(theirs, ours) > 100.0}} {{clearness(theirs, ours)}} {{ours[0].length}} {{theirs[0].length}}");
}}

void main() {{
	string folder = Directory.makeTempDir("btrc-mp3-");
	{" ".join(f'compare(folder, {rate}, {channels}, {options.split()!r});'.replace("'", '"') for rate, channels, options in kinds)}
	Directory.removeAll(folder);
}}
""")
        self.assertEqual([line[:9] for line in lines], ["true true"] * len(kinds), lines)

    @unittest.skipUnless(ffmpeg() and mpg123(), "needs ffmpeg and mpg123")
    def test_ffmpeg_and_mpg123_hear_what_the_writer_got(self):
        kinds = [(44100, 2, 0), (44100, 2, 128000), (44100, 1, 0), (48000, 2, 0), (48000, 2, 320000), (32000, 2, 64000), (24000, 2, 0),
                 (22050, 1, 32000), (16000, 2, 0), (12000, 1, 0), (11025, 2, 64000), (8000, 1, 0), (8000, 2, 16000)]
        lines = self.run_lines(MUSIC + f"""
void compare(string folder, i64 rate, i64 channels, i64 bitrate) {{
	string flat = f"{{folder}}/flat";
	string file = f"{{folder}}/ours.mp3";
	Vector<MemoryRange<f32>> sound = musicOf(rate * 3 + 77, channels, rate);
	MemoryRange<u8> bytes = written(sound, rate, bitrate);
	File.writeBytes(file, bytes);
	run("{ffmpeg()}", ["-v", "error", "-xerror", "-y", "-i", file, "-f", "f32le", flat]);
	Vector<MemoryRange<f32>> first = soundOf(File.readBytes(flat), channels);
	run("{mpg123()}", ["-q", "-e", "f32", "-O", flat, file]);
	Vector<MemoryRange<f32>> second = soundOf(File.readBytes(flat), channels);
	Vector<MemoryRange<f32>> ours = readAll(openAudio(AudioBytesInMemory(bytes)));
	f64 rateOfAll = f64(bytes.length * 8) / (f64(sound[0].length) / f64(rate));
	Console.print(f"{{clearness(sound, first) > 12.0}} {{clearness(first, ours) > 100.0}} {{clearness(first, second) > 90.0}} {{clearness(sound, first)}} {{clearness(first, ours)}} {{clearness(first, second)}} {{rateOfAll}}");
}}

void main() {{
	string folder = Directory.makeTempDir("btrc-mp3-");
	{" ".join(f"compare(folder, {rate}, {channels}, {bitrate});" for rate, channels, bitrate in kinds)}
	Directory.removeAll(folder);
}}
""")
        self.assertEqual([line[:14] for line in lines], ["true true true"] * len(kinds), lines)

    @unittest.skipUnless(ffmpeg() and mpg123(), "needs ffmpeg and mpg123")
    def test_kinds_of_frames_that_few_encoders_write_sound_as_in_ffmpeg_and_mpg123(self):
        """Mixed blocks, and one sound with a place for both channels, in every block and beside a middle and a side."""
        kinds = {"long": ((0, 1, 3), False), "short": ((2,), False), "mixed": ((2,), True), "all": ((0, 1, 2, 3), False), "all, mixed": ((0, 1, 2, 3), True)}
        with tempfile.TemporaryDirectory() as raw:
            names = []
            for rate in (44100, 48000, 32000, 24000, 22050, 16000, 12000, 8000):
                for name, (blocks, mixed) in kinds.items():
                    if mixed and rate == 8000:
                        continue  # No two programs agree how wide the long part is there.
                    for extension in range(4):
                        chance = random.Random(f"{rate} {name} {extension}")
                        file = Path(raw) / f"{rate}, {name}, {extension}.mp3"
                        state = [SHORT if blocks == (SHORT,) else LONG]
                        file.write_bytes(b"".join(random_frame(chance, rate, blocks, mixed, extension, state) for _ in range(30)))
                        names.append(file.name)
            lines = self.run_lines(MUSIC + f"""
void main() {{
	string flat = "{raw}/flat";
	for file in {str(names).replace("'", '"')} {{
		run("{ffmpeg()}", ["-v", "error", "-y", "-i", f"{raw}/{{file}}", "-f", "f32le", flat]);
		Vector<MemoryRange<f32>> first = soundOf(File.readBytes(flat), 2);
		run("{mpg123()}", ["-q", "-e", "f32", "-O", flat, f"{raw}/{{file}}"]);
		Vector<MemoryRange<f32>> second = soundOf(File.readBytes(flat), 2);
		Vector<MemoryRange<f32>> ours = readAll(openAudio(AudioFileBytes(f"{raw}/{{file}}")));
		Console.print(f"{{file}}: {{i64(clearness(first, ours))}} {{i64(clearness(second, ours))}} {{i64(clearness(first, second))}} {{ours[0].length}} {{first[0].length}} {{second[0].length}}");
	}}
}}
""")
        self.assertEqual(len(lines), len(names))
        # On lower-rate mixed blocks with intensity stereo, mpg123 disagrees with ffmpeg and the standard; compare with ffmpeg there, and both elsewhere.
        def wrong(line: str) -> bool:
            name, _, rest = line.partition(": ")
            first, second = map(int, rest.split()[:2])
            parts = name.removesuffix(".mp3").split(", ")
            mpeg2_mixed_is = int(parts[0]) < 32000 and "mixed" in parts and int(parts[-1]) & 1 == 1
            return first < 90 if mpeg2_mixed_is else min(first, second) < 90

        self.assertEqual([line for line in sorted(lines) if wrong(line)], [])


class FileTests(EngineProgram):
    def test_a_file_has_the_sound_from_its_first_sample_to_its_last(self):
        lines = self.run_lines(MUSIC + """
void main() {
	for frames in [i64(0), 1, 575, 576, 1152, 5000, 47999] {
		Vector<MemoryRange<f32>> sound = musicOf(frames, 2, 48000);
		MemoryRange<u8> file = written(sound, 48000, 0);
		IAudioReader reader = openAudio(AudioBytesInMemory(file));
		Vector<MemoryRange<f32>> back = readAll(reader);
		Console.print(f"{reader.frameCount} {reader.channels} {reader.sampleRate} {frames < 5000 || clearness(sound, back) > 12.0}");
	}
	// One loud sample at each end has to be there, and what comes before the first one isn't.
	Vector<MemoryRange<f32>> ends = [MemoryRange.allocate<f32>(9000)];
	ends[0][0] = 0.9;
	ends[0][8999] = -0.9;
	Vector<MemoryRange<f32>> heard = readAll(openAudio(AudioBytesInMemory(written(ends, 44100, 320000))));
	i64 first = 0;
	i64 last = 0;
	for (i64 i = 0; i < 9000; i += 1) {
		first = heard[0][i] > heard[0][first] ? i : first;
		last = heard[0][i] < heard[0][last] ? i : last;
	}
	Console.print(f"{first} {last}");
}
""")
        self.assertEqual(lines, [*(f"{frames} 2 48000 true" for frames in (0, 1, 575, 576, 1152, 5000, 47999)), "0 8999"])

    def test_after_a_jump_the_samples_are_the_same_as_without(self):
        lines = self.run_lines(MUSIC + """
/// Reads parts from places all over the file, and says how many aren't what the whole file has there.
i64 wrongJumps(MemoryRange<u8> file) {
	Vector<MemoryRange<f32>> all = readAll(openAudio(AudioBytesInMemory(file)));
	IAudioReader reader = openAudio(AudioBytesInMemory(file));
	Vector<MemoryRange<f32>> part = [];
	for (i64 c = 0; c < all.length; c += 1) { part.push(MemoryRange.allocate<f32>(700)); }
	i64 wrong = 0;
	i64 place = 12345;
	for (i64 each = 0; each < 100; each += 1) {
		place = (place * 48271 + 11) % 2147483647;
		i64 to = place % all[0].length;
		reader.seek(to);
		i64 count = reader.read(part, 0, 700);
		bool isRight = count == Math.min(700, all[0].length - to);
		for (i64 c = 0; c < all.length; c += 1) {
			for (i64 i = 0; i < count; i += 1) { isRight = isRight && part[c][i] == all[c][to + i]; }
		}
		wrong += isRight ? 0 : 1;
	}
	return wrong;
}

void main() {
	Console.print(f"{wrongJumps(written(musicOf(400000, 2, 44100), 44100, 0))}");
	Console.print(f"{wrongJumps(written(musicOf(300000, 2, 48000), 48000, 32000))}");
	Console.print(f"{wrongJumps(written(musicOf(100000, 1, 8000), 8000, 8000))}");
}
""")
        self.assertEqual(lines, ["0", "0", "0"])

    def test_more_bits_never_sound_worse(self):
        lines = self.run_lines(MUSIC + """
void compare(MemoryRange<f32> one) {
	Vector<MemoryRange<f32>> sound = [one];
	f64 last = 0.0;
	string all = "";
	for bitrate in [i64(64000), 96000, 128000, 192000, 256000, 320000] {
		f64 now = clearness(sound, readAll(openAudio(AudioBytesInMemory(written(sound, 44100, bitrate)))));
		all += now >= last ? "." : f" {bitrate}: {now} after {last}";
		last = now;
	}
	Console.print(all);
}

void main() {
	// A loud tone beside a soft hiss: when the hiss gets steps that are too fine for the tone's numbers, the tone comes first.
	MemoryRange<f32> tone = MemoryRange.allocate<f32>(60000);
	// Single knocks that ring out.
	MemoryRange<f32> knocks = MemoryRange.allocate<f32>(60000);
	u64 state = 7;
	for (i64 i = 0; i < tone.length; i += 1) {
		state = state * 6364136223846793005 + 1442695040888963407;
		f64 noise = f64(state >> 32) / 4294967296.0 - 0.5;
		f64 after = f64(i % 15000);
		tone[i] = f32(0.8 * Math.sin(f64(i) * 0.31) + 0.00001 * noise);
		knocks[i] = f32(0.6 * Math.exp(-after / 2000.0) * Math.sin(f64(i) * 0.35) + 0.5 * noise * Math.exp(-after / 60.0));
	}
	compare(tone);
	compare(knocks);
}
""")
        self.assertEqual(lines, ["......"] * 2)

    def test_a_file_is_whole_after_each_part(self):
        lines = self.run_lines(MUSIC + """
void main() {
	Vector<MemoryRange<f32>> sound = musicOf(60000, 2, 44100);
	AudioStoreInMemory store = AudioStoreInMemory();
	IAudioWriter writer = createAudio(store, AudioFileKind.MP3, 44100.0, 2);
	i64 most = 0;
	bool isRight = true;
	for (i64 at = 0; at < 60000; at += 5000) {
		writer.write(sound, at, 5000);
		Vector<MemoryRange<f32>> now = readAll(openAudio(AudioBytesInMemory(store.bytes)));
		most = Math.max(most, at + 5000 - now[0].length);
		Vector<MemoryRange<f32>> until = [sound[0].sliceTo(now[0].length), sound[1].sliceTo(now[0].length)];
		isRight = isRight && clearness(until, now) > 12.0;
	}
	writer.finish();
	Console.print(f"{isRight} {most <= 3400} {openAudio(AudioBytesInMemory(store.bytes)).frameCount}");
	try { writer.write(sound, 0, 1); } catch (IError refused) { Console.print(refused.message()); }
}
""")
        self.assertEqual(lines, ["true true 60000", "the sound file is finished"])

    def test_tags_and_broken_bytes_dont_stop_a_file(self):
        lines = self.run_lines(MUSIC + """
MemoryRange<u8> joined(Vector<MemoryRange<u8>> parts) {
	ByteWriter out = ByteWriter();
	for part in parts { out.writeBytes(part); }
	return out.toMemoryRange();
}

string looked(MemoryRange<u8> bytes) {
	try {
		return f"{readAll(openAudio(AudioBytesInMemory(bytes)))[0].length}";
	} catch (IError refused) { return refused.message(); }
}

void main() {
	Vector<MemoryRange<f32>> sound = musicOf(50000, 2, 44100);
	MemoryRange<u8> file = written(sound, 44100, 128000);
	// A tag of 300 bytes in front, whose size has 7 bits in each byte, and one behind.
	MemoryRange<u8> front = MemoryRange.allocate<u8>(310);
	front.copyFrom("ID3".toBytes());
	front[3] = 4;
	front[8] = 2;
	front[9] = 44;
	MemoryRange<u8> behind = MemoryRange.allocate<u8>(128);
	behind.copyFrom("TAG".toBytes());
	Console.print(looked(joined([front, file, behind])));
	// Without its first frame, nobody knows how much of the sound an encoder has put in front of it.
	MemoryRange<u8> bare = file.sliceFrom(417);
	Console.print(f"{(looked(bare).parseI64() || 0) > 50000}");
	// A cut file ends with its last whole frame, and 100 wrong bytes in the middle cost no more than some frames.
	Console.print(f"{(looked(bare.sliceTo(9000)).parseI64() || 0) % 1152}");
	MemoryRange<u8> spoiled = file.clone();
	for (i64 i = 8000; i < 8100; i += 1) { spoiled[i] = u8(i * 37 & 0xFF); }
	Console.print(f"{(looked(spoiled).parseI64() || 0) >= 50000 - 1152}");
	Console.print(looked(joined([front, "no sound at all".toBytes()])));
	try { createAudio(AudioStoreInMemory(), AudioFileKind.MP3, 96000.0, 2); } catch (IError refused) { Console.print(refused.message()); }
	try { createAudio(AudioStoreInMemory(), AudioFileKind.MP3, 47000.0, 2); } catch (IError refused) { Console.print(refused.message()); }
	try { createAudio(AudioStoreInMemory(), AudioFileKind.MP3, 48000.0, 6); } catch (IError refused) { Console.print(refused.message()); }
	try { createAudio(AudioStoreInMemory(), AudioFileKind.MP3, 24000.0, 1, bitrate = 100000); } catch (IError refused) { Console.print(refused.message()); }
}
""")
        self.assertEqual(lines, [
            "50000", "true", "0", "true", "this file has no frames of MPEG Audio Layer III",
            "an MP3 file can have 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100 or 48000 samples a second, and not 96000",
            "an MP3 file can have 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100 or 48000 samples a second, and not 47000",
            "an MP3 file can have 1 to 2 channels, and not 6",
            ("an MP3 file with 24000 samples a second can have 8000, 16000, 24000, 32000, 40000, 48000, 56000, 64000, 80000, 96000, 112000, "
             "128000, 144000, 160000 bits a second, and not 100000")])


if __name__ == "__main__":
    unittest.main()
