"""Builds a release program and prints how long one thread takes for a block of a mixer with many tracks, for each kind of effect on
them, and how much of the block's own time that is.

From the repository root, with nothing else running. The sizes are inputs, never constants here:
    nix develop -c python3 tests/benchmark_mixer.py --tracks 32 --frames 128 --rate 48000 --blocks 20000
    nix develop -c python3 tests/benchmark_mixer.py --tracks 32 --frames 128 --rate 48000 --blocks 20000 --against ../other-worktree

Each track gets noise, as a voice that never rests, and its own effects before it goes to the master. "strip" is what a track of a song
usually has: four filters, a compressor and a meter. "graph" is a `SignalGraph` with a sine and a filter for each track. The median says
what a block costs. Its slowest one in a thousand says whether the sound stops, and it needs an idle machine.
"""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

import benchmark_runtime

PROGRAM = """import Library.Audio.DSP.{AudioBusMixer, AudioProcessor, BiquadFilter, Effects, IStereoSource, SignalGraph};
import Library.Core.Collections.Handle;
import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;

/// The effects of one track.
Vector<IAudioProcessor> effectsOf(string name) {
	switch (name) {
		case "filter":
			return [BiquadProcessor(BiquadType.Peak, 1000.0, 1.0, 3.0)];
		case "compressor":
			return [DynamicsProcessor(-18.0, 4.0)];
		case "delay":
			return [DelayProcessor()];
		case "reverb":
			return [ReverbProcessor()];
		case "waveshaper":
			return [WaveshaperProcessor(WaveshaperCurve.SoftTanh, 4.0)];
		case "meter":
			return [LevelMeterProcessor()];
		case "strip":
			return [BiquadProcessor(BiquadType.HighPass, 80.0), BiquadProcessor(BiquadType.Peak, 400.0, 1.0, -3.0), BiquadProcessor(BiquadType.Peak, 3000.0, 1.0, 2.0), BiquadProcessor(BiquadType.HighShelf, 9000.0, 0.7, 2.0), DynamicsProcessor(-18.0, 4.0), LevelMeterProcessor()];
		default:
			return [];
	}
}

/// Prints how long the blocks took, in nanoseconds: the median, and the one that only one in a thousand exceeds.
void say(Vector<i64> times, f32 last) {
	times.sort();
	Console.print(f"{times[times.length / 2]} {times[times.length - 1 - times.length / 1000]} {last}");
}

void playGraph(i64 tracks, i64 frames, i64 blocks, f64 rate) {
	SignalGraph graph = SignalGraph(rate);
	Handle<SignalNode> sum = graph.addMixer(1.0 / f32(tracks));
	graph.connect(sum, graph.addOutput());
	for (i64 i = 0; i < tracks; i += 1) {
		Handle<SignalNode> filter = graph.addProcessor(BiquadProcessor(BiquadType.LowPass, 2000.0));
		graph.connect(graph.addSineOsc(100.0 + f64(i) * 20.0), filter);
		graph.connect(filter, sum);
	}
	graph.prepare(frames);
	SignalGraphPlayer player = graph.takePlayer();
	MemoryRange<f32> left = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(frames);
	Vector<i64> times = [];
	times.resize(blocks, 0);
	for (i64 block = 0; block < blocks; block += 1) {
		i64 begin = Clock.monotonicNanos();
		player.processBlock(left, right, frames);
		times[block] = Clock.monotonicNanos() - begin;
	}
	say(times, left[0]);
}

void playMixer(string name, i64 tracks, i64 frames, i64 blocks, f64 rate) {
	AudioBusMixer mixer = AudioBusMixer(rate, frames);
	Handle<AudioBus> master = mixer.createBus("Master");
	Vector<Handle<AudioBus>> buses = [];
	for (i64 i = 0; i < tracks; i += 1) {
		Handle<AudioBus> bus = mixer.createBus(f"Track {i}", master, -30.0);
		for effect in effectsOf(name) { mixer.addBusProcessor(bus, effect); }
		buses.push(bus);
	}
	AudioBusMixerPlayer player = mixer.takePlayer();
	MemoryRange<f32> left = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(frames);
	MemoryRange<f32> noise = MemoryRange.allocate<f32>(frames);
	u32 random = 1;
	Vector<i64> times = [];
	times.resize(blocks, 0);
	for (i64 block = 0; block < blocks; block += 1) {
		for (i64 i = 0; i < frames; i += 1) {
			random = random * 1664525 + 1013904223;
			noise[i] = f32(random) / 4294967296.0 - 0.5;
		}
		i64 begin = Clock.monotonicNanos();
		player.clearBusInputs();
		for bus in buses { player.mixVoiceStereo(bus, noise, noise, frames); }
		player.processBlock(left, right, frames);
		times[block] = Clock.monotonicNanos() - begin;
	}
	say(times, left[0]);
}

void main() {
	Vector<string> args = Runtime.args();
	i64 tracks = args[2].parseI64() || 1;
	i64 frames = args[3].parseI64() || 1;
	i64 blocks = args[4].parseI64() || 1;
	f64 rate = args[5].parseF64() || 48000.0;
	if (args[1] == "graph") {
		playGraph(tracks, frames, blocks, rate);
	} else {
		playMixer(args[1], tracks, frames, blocks, rate);
	}
}
"""
CASES = ("bus", "filter", "compressor", "delay", "reverb", "waveshaper", "meter", "strip", "graph")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tracks", type=int, required=True)
    parser.add_argument("--frames", type=int, required=True, help="frames of one block")
    parser.add_argument("--rate", type=float, required=True, help="frames in a second")
    parser.add_argument("--blocks", type=int, required=True, help="blocks of each run")
    parser.add_argument("--repeat", type=int, default=3, help="runs of each case, of which the fastest counts")
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--cases", nargs="+", default=CASES, choices=CASES)
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    benchmark_runtime.PROGRAM, benchmark_runtime.PACKAGES = PROGRAM, ("Library.Core", "Library.Audio")
    trees = [each.resolve() for each in (options.against, benchmark_runtime.ROOT) if each]
    period = options.frames / options.rate * 1e9
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        programs = [benchmark_runtime.executable(tree, Path(directory) / str(n), options.jobs) for n, tree in enumerate(trees)]
        print(f"{options.tracks} tracks, {options.frames} frames at {options.rate:g} Hz are {period / 1000:.0f} us, {options.blocks} blocks, "
              f"fastest of {options.repeat}, load {os.getloadavg()[0]:.1f}")
        print(f"{'':<12}" + "".join(f"{tree.name:>18} median, us  share   1 in 1000, us" for tree in trees))
        for case in options.cases:
            line = f"{case:<12}"
            for program in programs:
                runs = [list(map(float, subprocess.run([program, case, *map(str, (options.tracks, options.frames, options.blocks, options.rate))],
                                                       check=True, capture_output=True, text=True).stdout.split()[:2])) for _ in range(options.repeat)]
                median, slowest = (min(each) for each in zip(*runs))
                line += f"{median / 1000:29.1f} {median / period * 100:5.1f}% {slowest / 1000:15.1f}"
            print(line)


if __name__ == "__main__":
    main()
