"""Writes three pieces of sound as MP3 files and says how far their noise is above what the sound hides, beside LAME's files if there is
an ffmpeg with it: something like a voice, single sharp sounds out of silence, and drums, bass, chords and a melody together.

The ear model is another one than the writer's: Fourier transforms of 1,024 values with a Hann window, a third of a Bark for each band,
Schroeder's spreading, and a distance of 14.5 dB and more for tones and 5.5 dB for noises (Johnston, 1988). A file has three numbers: the
mean of noise over threshold in dB, the share of the bands where it's above 0 dB, and what one band in a hundred is above.

From the repository root; the options are the pieces, the bitrates in kbit/s and the seconds of each piece:
    nix develop -c python3 tests/benchmark_mp3.py --pieces speech attack mix --bitrates 128 192 --seconds 10
"""

from __future__ import annotations

import argparse
import cmath
import math
import os
import random
import subprocess
import sys
import tempfile
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "engine" / "python")]

from btrc.build import build
from manifests import manifest

from tests.test_audio_formats import ffmpeg

RATE = 44100
FRAMES = 10 * RATE
TAU = math.tau
dice = random.Random(7)

PROGRAM = """import Library.Audio.{AudioReader, AudioWriter};
import Library.Audio.Devices.AudioFileBytes;
import Library.Core.Bytes.{Bytes, ByteWriter};
import Library.Core.Time.Clock;
import Library.System.File;

/// Writes a file of raw values as an MP3 file, and that as raw values again.
void main(Vector<string> args) {
	MemoryRange<u8> flat = File.readBytes(args[1]);
	Vector<MemoryRange<f32>> sound = [];
	for (i64 c = 0; c < 2; c += 1) {
		MemoryRange<f32> one = MemoryRange.allocate<f32>(flat.length / 8);
		for (i64 i = 0; i < one.length; i += 1) { one[i] = Bytes.readF32LE(flat, (i * 2 + c) * 4); }
		sound.push(one);
	}
	i64 start = Clock.monotonicNanos();
	AudioStoreInMemory store = AudioStoreInMemory();
	IAudioWriter writer = createAudio(store, AudioFileKind.MP3, RATE, 2, bitrate = args[2].parseI64() || 0);
	writer.write(sound, 0, sound[0].length);
	writer.finish();
	i64 written = Clock.monotonicNanos();
	IAudioReader reader = openAudio(AudioBytesInMemory(store.bytes));
	i64 done = 0;
	while (done < sound[0].length) { done += reader.read(sound, done, sound[0].length - done); }
	i64 read = Clock.monotonicNanos();
	ByteWriter out = ByteWriter(flat.length);
	for (i64 i = 0; i < sound[0].length; i += 1) {
		for (i64 c = 0; c < 2; c += 1) { out.writeF32LE(sound[c][i]); }
	}
	File.writeBytes(args[3], out.toMemoryRange());
	Console.print(f"{store.bytes.length} {f64(written - start) / 1000000.0} {f64(read - written) / 1000000.0}");
}
""".replace("RATE", f"{RATE}.0")


class Resonator:
    def __init__(self):
        self.a = self.b = 0.0

    def run(self, x, hertz, width):
        r = math.exp(-math.pi * width / RATE)
        c1, c2 = 2 * r * math.cos(TAU * hertz / RATE), -r * r
        y = (1 - c1 - c2) * x + c1 * self.a + c2 * self.b
        self.b, self.a = self.a, y
        return y


def speech() -> tuple[list[float], list[float]]:
    """A voice: pulses through five resonances that move from vowel to vowel, with hisses and stops between them."""
    vowels = {"a": (730, 1090, 2440), "e": (530, 1840, 2480), "i": (270, 2290, 3010), "o": (570, 840, 2410), "u": (300, 870, 2240)}
    sounds = []  # (kind, value, seconds, pitch)
    lines = ["s a l o", "t i m a", "n o s e", "k a r u", "sh i t a", "m e l o d i", "p u", "s o n a t a"]
    for number, line in enumerate(lines):
        parts = line.split()
        for at, part in enumerate(parts):
            pitch = 135 - 30 * at / len(parts) + (15 if number % 2 else 0)
            if part in vowels:
                sounds.append(("vowel", vowels[part], 0.15 + 0.05 * dice.random() + (0.1 if at == len(parts) - 1 else 0), pitch))
            elif part in ("s", "sh"):
                sounds.append(("hiss", 6500 if part == "s" else 3000, 0.12, 0))
            elif part in ("t", "k", "p", "d"):
                sounds.append(("stop", {"t": 4000, "k": 1800, "p": 800, "d": 3000}[part], 0.075, 0))
            else:
                sounds.append(("hum", (250, 1200, 2300), 0.08, pitch))
        sounds.append(("rest", None, 0.18, 0))
    voice, resonators, hiss = [], [Resonator() for _ in range(5)], Resonator()
    now, phase, last = [500.0, 1500.0, 2500.0], 0.0, 0.0
    f0, gain, noise = 120.0, 0.0, 0.0
    while len(voice) < FRAMES:
        for kind, value, seconds, pitch in sounds:
            count = int(seconds * RATE)
            for i in range(count):
                if len(voice) == FRAMES:
                    break
                wanted, wantedNoise = 0.0, 0.0
                if kind in ("vowel", "hum"):
                    wanted = 1.0 if kind == "vowel" else 0.35
                    for k in range(3):
                        now[k] += (value[k] - now[k]) * 0.0012
                    f0 += (pitch - f0) * 0.0006
                elif kind == "hiss":
                    wantedNoise = 0.35 * math.sin(math.pi * i / count)
                elif kind == "stop" and i > count * 0.6:
                    wantedNoise = 0.8 * math.exp(-(i - count * 0.6) / 300)
                gain += (wanted - gain) * 0.004
                noise += (wantedNoise - noise) * (0.2 if kind == "stop" else 0.01)
                phase += f0 * (1 + 0.012 * math.sin(TAU * 5.2 * len(voice) / RATE)) / RATE
                if phase >= 1:
                    phase -= 1
                open_ = phase / 0.6
                flow = open_ * open_ * (3 - 2 * open_) * (1 - open_) if open_ < 1 else 0.0
                source = (flow - last) * 12 + 0.01 * gain * (dice.random() - 0.5)
                last = flow
                y = 0.0
                for k, (hertz, width, loud) in enumerate(((now[0], 70, 1.0), (now[1], 90, 0.6), (now[2], 130, 0.35), (3500, 200, 0.15), (4500, 250, 0.08))):
                    y += loud * resonators[k].run(source * gain, hertz, width)
                if noise > 1e-5:
                    y += 0.4 * noise * hiss.run(dice.random() - 0.5, value if kind in ("hiss", "stop") else 4000, 1500)
                voice.append(y)
    # A small room: a few reflections, other ones on each side.
    left, right = voice[:], voice[:]
    for delay, loud in ((613, 0.18), (1489, 0.10), (2753, 0.06)):
        for i in range(delay, FRAMES):
            left[i] += loud * voice[i - delay]
            right[i] += loud * voice[max(i - delay - 211, 0)]
    return left, right


def add(left, right, at, sound, pan=0.0, loud=1.0):
    l, r = loud * math.cos((pan + 1) * math.pi / 4), loud * math.sin((pan + 1) * math.pi / 4)
    for i, x in enumerate(sound):
        if at + i >= FRAMES:
            return
        left[at + i] += l * x
        right[at + i] += r * x


def castanet(hertz):
    a, b = Resonator(), Resonator()
    sound = []
    for i in range(3500):
        x = (dice.random() - 0.5) * math.exp(-i / 40) * 8
        sound.append(a.run(x, hertz, 120) + 0.7 * b.run(x, hertz * 1.63, 200))
    return sound


def bell(hertz, seconds=1.6):
    return [math.exp(-i / RATE * 3.2) * math.sin(TAU * hertz * i / RATE) * 0.5
            + math.exp(-i / RATE * 7) * math.sin(TAU * hertz * 2.76 * i / RATE) * 0.3
            + math.exp(-i / RATE * 14) * math.sin(TAU * hertz * 5.4 * i / RATE) * 0.2 for i in range(int(seconds * RATE))]


def snare():
    low = Resonator()
    return [0.6 * math.exp(-i / 2200) * (dice.random() - 0.5) + 0.8 * math.exp(-i / 1800) * math.sin(TAU * 190 * i / RATE) for i in range(9000)]


def kick():
    sound, phase = [], 0.0
    for i in range(14000):
        phase += (48 + 110 * math.exp(-i / 700)) / RATE
        sound.append(math.exp(-i / 4500) * math.sin(TAU * phase))
    return sound


def hat(length):
    last, sound = 0.0, []
    for i in range(length):
        x = dice.random() - 0.5
        sound.append((x - last) * math.exp(-i / (length / 5)))
        last = x
    return sound


def attack() -> tuple[list[float], list[float]]:
    """Castanets out of silence, then bells, then single beats of a drum: what comes before a hit is heard best here."""
    left, right = [0.0] * FRAMES, [0.0] * FRAMES
    for bar in range(4):
        for beat, pan in ((0, -0.5), (0.25, -0.4), (0.375, 0.4), (0.5, 0.5), (0.75, -0.5), (0.8125, 0), (0.875, 0.5)):
            add(left, right, int((0.3 + bar * 0.95 + beat * 0.9) * RATE), castanet(2300 if pan < 0 else 2650), pan, 1.0)
    for i, hertz in enumerate((1568, 2093, 2637, 3136, 2637, 2093)):
        add(left, right, int((4.4 + i * 0.42) * RATE), bell(hertz), 0.6 * math.sin(i), 0.55)
    for i in range(5):
        add(left, right, int((7.4 + i * 0.5) * RATE), snare() if i % 2 else kick(), 0.0, 0.8)
    return left, right


def mix() -> tuple[list[float], list[float]]:
    """Drums, bass, chords and a melody at 112 beats a minute, in a room."""
    left, right = [0.0] * FRAMES, [0.0] * FRAMES
    wetLeft, wetRight = [0.0] * FRAMES, [0.0] * FRAMES
    beat = 60 / 112
    note = lambda n: 440 * 2 ** ((n - 69) / 12)
    chords = [(57, 60, 64, 67), (53, 57, 60, 64), (48, 55, 60, 64), (55, 59, 62, 65)]
    melody = [76, 0, 79, 76, 81, 79, 76, 74, 72, 0, 76, 72, 77, 76, 72, 71, 72, 74, 76, 79, 76, 0, 74, 72, 74, 0, 71, 74, 79, 77, 74, 71]
    hits, low, closed = [snare() for _ in range(3)], kick(), [hat(2500) for _ in range(6)]
    for step in range(int(10 / beat * 2) + 1):
        at = int(step * beat / 2 * RATE)
        if at >= FRAMES:
            break
        bar = step // 8 % 4
        if step % 8 in (0, 3, 4):
            add(left, right, at, low, 0, 0.9)
        if step % 4 == 2:
            add(left, right, at, hits[step % 3], 0.05, 0.75)
            add(wetLeft, wetRight, at, hits[step % 3], 0, 0.3)
        add(left, right, at, closed[step % 6], 0.35, 0.16 if step % 2 else 0.26)
        root = note(chords[bar][0] - 24 if chords[bar][0] > 52 else chords[bar][0] - 12)
        length, state, bass = int(beat / 2 * RATE * 0.95), 0.0, []
        for i in range(length):
            saw = 2 * ((root * i / RATE) % 1) - 1
            state += (saw - state) * (0.03 + 0.12 * math.exp(-i / 5000))
            bass.append(state * min(1, i / 60, (length - i) / 300))
        add(left, right, at, bass, 0, 0.6)
        lead = melody[step % 32]
        if lead:
            length = int(beat / 2 * RATE * 1.4)
            tune = [min(1, i / 200) * math.exp(-i / RATE * 3) * (math.sin(TAU * note(lead) * i / RATE + 1.8 * math.exp(-i / 6000) * math.sin(TAU * note(lead) * 2 * i / RATE))) for i in range(length)]
            add(left, right, at, tune, -0.15, 0.3)
            add(wetLeft, wetRight, at, tune, 0.2, 0.3)
        if step % 8 == 0:
            length = int(beat * 4 * RATE)
            for k, n in enumerate(chords[bar]):
                pad = [0.0] * length
                for detune in (0.997, 1.003):
                    hertz = note(n) * detune
                    for harmonic in range(1, 8):
                        if hertz * harmonic < 9000:
                            phase, loud, step_ = dice.random() * TAU, 0.5 / harmonic ** 1.4, TAU * hertz * harmonic / RATE
                            for i in range(length):
                                pad[i] += loud * math.sin(phase + step_ * i)
                pad = [x * min(1, i / 2500, (length - i) / 2500) for i, x in enumerate(pad)]
                add(left, right, at, pad, -0.7 + 0.45 * k, 0.12)
                add(wetLeft, wetRight, at, pad, 0.7 - 0.45 * k, 0.06)
    for wet, dry, delays in ((wetLeft, left, (1557, 1617, 1491, 1422)), (wetRight, right, (1580, 1640, 1514, 1445))):
        room = [0.0] * FRAMES
        for delay in delays:
            comb = [0.0] * FRAMES
            smooth = 0.0
            for i in range(FRAMES):
                back = comb[i - delay] if i >= delay else 0.0
                smooth += (back - smooth) * 0.6
                comb[i] = wet[i] + 0.8 * smooth
                room[i] += comb[i] * 0.25
        for i in range(FRAMES):
            dry[i] += room[i]
    return left, right


PIECES = {"speech": speech, "attack": attack, "mix": mix}


def flat_of(left: list[float], right: list[float]) -> array:
    """Both channels in turns, with 0.7 as the loudest value."""
    scale = 0.7 / max(max(map(abs, left)), max(map(abs, right)))
    both = array("f", bytes(8 * FRAMES))
    both[0::2], both[1::2] = array("f", (scale * each for each in left)), array("f", (scale * each for each in right))
    return both


SIZE = 1024
TWIDDLE = [cmath.exp(-2j * math.pi * i / SIZE) for i in range(SIZE // 2)]
ORDER = [int(format(i, "010b")[::-1], 2) for i in range(SIZE)]
WINDOW = [0.5 - 0.5 * math.cos(2 * math.pi * (i + 0.5) / SIZE) for i in range(SIZE)]


def power(values):
    a = [complex(values[i] * WINDOW[i]) for i in ORDER]
    half = 1
    while half < SIZE:
        stride = SIZE // (2 * half)
        for start in range(0, SIZE, 2 * half):
            for i in range(half):
                x, y = a[start + i], a[start + i + half] * TWIDDLE[i * stride]
                a[start + i], a[start + i + half] = x + y, x - y
        half *= 2
    return [abs(each) ** 2 for each in a[:SIZE // 2]]


def bark(hertz):
    return 13 * math.atan(0.00076 * hertz) + 3.5 * math.atan((hertz / 7500) ** 2)


def load(path: Path) -> array:
    values = array("f")
    values.frombytes(path.read_bytes())
    return values


class Ear:
    """What the bands of an ear hide at 44,100 values a second."""

    def __init__(self) -> None:
        self.bands = [int(bark(i * RATE / SIZE) * 3) for i in range(SIZE // 2)]
        count = max(self.bands) + 1
        self.widths = [self.bands.count(i) for i in range(count)]
        self.spread = []
        for i in range(count):
            row = [10 ** ((15.81 + 7.5 * ((i - j) / 3 + 0.474) - 17.5 * math.sqrt(1 + ((i - j) / 3 + 0.474) ** 2)) / 10) for j in range(count)]
            self.spread.append([each / sum(row) for each in row])
        self.quiet = [1e30] * count
        for i in range(1, SIZE // 2):
            k = i * RATE / SIZE / 1000
            decibels = 3.64 * k ** -0.8 - 6.5 * math.exp(-0.6 * (k - 3.3) ** 2) + 0.001 * k ** 4 - 90
            self.quiet[self.bands[i]] = min(self.quiet[self.bands[i]], 10 ** (min(decibels, 60) / 10) * (SIZE / 4) ** 2)

    def energies(self, powers: list[float]) -> list[float]:
        sums = [0.0] * len(self.widths)
        for band, each in zip(self.bands, powers, strict=True):
            sums[band] += each
        return sums

    def limits(self, powers: list[float]) -> list[float]:
        energies = self.energies(powers)
        flat = sum(math.log10(each + 1e-20) for each in powers) / len(powers) - math.log10(sum(powers) / len(powers) + 1e-20)
        tone = min(max(-flat / 6, 0), 1)
        return [max(sum(part * each for part, each in zip(self.spread[i], energies, strict=True))
                    * 10 ** (-(tone * (14.5 + i / 3) + (1 - tone) * 5.5) / 10), self.quiet[i] * max(self.widths[i], 1))
                for i in range(len(energies))]

    def compare(self, sound: array, others: list[array]) -> list[str]:
        """The three numbers of each of `others`."""
        found: list[list[float]] = [[] for _ in others]
        for start in range(0, len(sound) // 2 - SIZE, 3 * SIZE // 2):
            for channel in range(2):
                part = slice(2 * start + channel, 2 * (start + SIZE) + channel, 2)
                here = sound[part]
                limits = self.limits(power(here))
                for other, values in zip(others, found, strict=True):
                    noise = self.energies(power([a - b for a, b in zip(other[part], here, strict=True)]))
                    values += [10 * math.log10(n / limit + 1e-6) for n, limit, width in zip(noise, limits, self.widths, strict=True) if width]
        return [f"{sum(each) / len(each):6.1f} dB {100 * sum(n > 0 for n in each) / len(each):5.1f}% {sorted(each)[int(len(each) * 0.99)]:6.1f} dB"
                for each in found]


def main() -> None:
    global FRAMES
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--pieces", nargs="+", default=list(PIECES), choices=PIECES)
    options.add_argument("--bitrates", nargs="+", type=int, default=[128, 192])
    options.add_argument("--seconds", type=int, default=10)
    given = options.parse_args()
    FRAMES = given.seconds * RATE
    ear, lame = Ear(), ffmpeg()
    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw)
        (folder / "App").mkdir()
        (folder / "App" / "btrc.toml").write_text(manifest("App", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.System"))
        (folder / "App" / "Main.btrc").write_text(PROGRAM)
        built = build(folder / "App", folder / "store", profile="release")
        if built.diagnostics:
            sys.exit("\n".join(map(str, built.diagnostics)))
        print(f"load {os.getloadavg()[0]:.0f}; noise over threshold: mean, share of bands above 0 dB, the worst hundredth")
        for name in given.pieces:
            sound = flat_of(*PIECES[name]())
            (folder / "sound").write_bytes(sound.tobytes())
            for bitrate in given.bitrates:
                done = subprocess.run([built.executable, folder / "sound", f"{bitrate * 1000}", folder / "ours"], check=True, capture_output=True, text=True)
                size, write, read = map(float, done.stdout.split())
                files, names = [load(folder / "ours")], ["btrc"]
                if lame:
                    raw_sound = ["-f", "f32le", "-ar", f"{RATE}", "-ac", "2"]
                    subprocess.run([lame, "-v", "error", "-y", *raw_sound, "-i", folder / "sound", "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", folder / "lame.mp3"], check=True)
                    subprocess.run([lame, "-v", "error", "-y", "-i", folder / "lame.mp3", "-f", "f32le", folder / "theirs"], check=True)
                    files.append(load(folder / "theirs"))
                    names.append("LAME")
                for who, numbers in zip(names, ear.compare(sound, files), strict=True):
                    print(f"{name:7} {bitrate:4} kbit/s {who}: {numbers}")
                print(f"        {size:.0f} bytes, written in {write:.0f} ms and read in {read:.0f} ms, {given.seconds} s of sound")


if __name__ == "__main__":
    main()
