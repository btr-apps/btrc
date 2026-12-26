"""Mixers, chains, graphs and plans that one thread edits and another one plays, under ThreadSanitizer.

Main keeps the object and edits it. The audio thread has its player, which nothing else can have.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_threads.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from shared_tools import thread_sanitizer  # noqa: E402
from test_counts import COUNT, WRAPPER  # noqa: E402
from tests.test_audio_graph import _run  # noqa: E402

# A thread that calls PLAY with buffers of its own until main has done EDITS edits and it has played some blocks.
PLAYED = """
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<bool> fine = Atomic<bool>(true);
	VoidTask audio = spawn(() => {
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		while (!stop.get()) {
			left.fill(0.25);
			right.fill(0.25);
			PLAY
			if (!isSound(left) || !isSound(right)) { fine.set(false); }
			blocks.add(1);
		}
	});
	i64 edits = 0;
	while (edits < 60 || blocks.get() < 200) {
		EDIT
		edits += 1;
	}
	stop.set(true);
	audio.join();
"""
SOUND = """import Library.Core.Concurrency.Task;

@dsp bool isSound(MemoryRange<f32> samples) {
	bool fine = true;
	for (i64 i = 0; i < samples.length; i += 1) {
		fine = fine && Math.isFinite(f64(samples[i])) && Math.abs(samples[i]) < 16.0;
	}
	return fine;
}
"""


class AudioThreadsTest(unittest.TestCase):
    def runs(self, code: str) -> list[str]:
        """What a program prints that ThreadSanitizer has nothing to say about."""
        with tempfile.TemporaryDirectory() as raw, thread_sanitizer(self, Path(raw)):
            return _run(code, {"TSAN_OPTIONS": "exitcode=66 halt_on_error=1"})

    def edited(self, before: str, play: str, edit: str, after: str) -> list[str]:
        played = PLAYED.replace("PLAY", play).replace("EDIT", edit)
        return self.runs(f"{SOUND}\nvoid main() {{\n{before}\n{played}\n{after}\n}}\n")

    def test_a_chain_is_edited_and_asked_for_its_processors_while_a_thread_runs_it(self):
        lines = self.edited("""
	EffectChain chain = EffectChain();
	Handle<IAudioProcessor> first = chain.add(DelayProcessor(5.0));
	chain.prepare(48000.0, 64);
	EffectChainPlayer player = chain.takePlayer();
""", "player.processBlock(left, right, 64);", """
		IAudioProcessor added = ReverbProcessor();
		if (edits % 2 == 0) { added = BiquadProcessor(); }
		Handle<IAudioProcessor> stage = chain.add(added);
		AudioParameters? delay = chain[first].parameters;
		if (delay != null) { delay[DELAY_PARAM_TIME_L_MS] = f32(1 + edits % 20); }
		AudioParameters? other = chain[stage].parameters;
		if (other != null) { other[0] = f32(edits % 7); }
		chain.prepare(edits % 3 == 0 ? 44100.0 : 48000.0, 32 + edits % 64);
		if (edits % 5 == 0) { chain.reset(); }
		chain.remove(stage);
""", """
	Console.print(f"{fine.get()} {chain.length} {chain.contains(first)}");
""")
        self.assertEqual(lines, ["true 1 true"])

    def test_buses_come_and_go_while_a_thread_plays_the_mixer(self):
        lines = self.edited("""
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	Handle<AudioBus> master = mixer.createBus("Master");
	Handle<AudioBus> voice = mixer.createBus("Voice", master);
	mixer.addBusProcessor(voice, DelayProcessor(5.0));
	i64 nodes = mixer.signalGraph.nodeCount;
	i64 seen = 0;
	AudioBusMixerPlayer player = mixer.takePlayer();
""", """player.mixVoiceStereo(voice, left, right, 64);
			player.processBlock(left, right, 64);
			player.clearBusInputs();""", """
		Handle<AudioBus> bus = mixer.createBus("Extra", voice);
		mixer.addBusProcessor(bus, ReverbProcessor());
		mixer.addDuckingRule(voice, bus);
		seen += mixer.signalGraph.topologicalOrder().length - mixer.signalGraph.nodeCount;
		mixer.setBusParent(voice, edits % 2 == 0 ? null : master);
		mixer.removeBus(bus);
""", """
	Console.print(f"{fine.get()} {mixer.busCount} {mixer.signalGraph.nodeCount == nodes} {seen}");
""")
        self.assertEqual(lines, ["true 2 true 0"])

    def test_nodes_come_and_go_while_a_thread_plays_the_graph(self):
        lines = self.edited("""
	SignalGraph graph = SignalGraph(48000.0);
	Handle<SignalNode> sine = graph.addSineOsc(440.0, 0.5);
	Handle<SignalNode> echo = graph.addProcessor(DelayProcessor(5.0));
	Handle<SignalNode> out = graph.addOutput();
	graph.connect(sine, echo);
	graph.connect(echo, out);
	graph.prepare(64);
	i64 rendered = 0;
	SignalGraphPlayer player = graph.takePlayer();
""", """player.processBlock(left, right, 64);
			player.rewindBufferInputs();""", """
		Handle<SignalNode> mix = graph.addMixer(0.5);
		graph.connect(sine, mix);
		graph.connect(mix, out);
		graph.publish();
		graph.setMixerGain(mix, 0.25);
		var (whole, right) = graph.renderOffline(96, 32);
		rendered += Math.min(whole.length, right.length);
		graph.removeNode(mix);
		if (edits % 2 == 0) { graph.reset(); }
		graph.prepare(32 + edits);
""", """
	Console.print(f"{fine.get()} {graph.nodeCount} {graph.edgeCount} {rendered == edits * 96}");
""")
        self.assertEqual(lines, ["true 3 2 true"])

    def test_a_state_of_a_delay_plays_while_its_settings_change_and_other_states_are_made(self):
        lines = self.edited("""
	DelayProcessor delay = DelayProcessor(5.0);
	IAudioProcessorState state = delay.newState(48000.0, 64);
	i64 made = 0;
""", """state.processBlock(left, right, 64);
			if (blocks.get() % 16 == 0) { state.reset(); }""", """
		IAudioProcessorState other = delay.newState(f64(8000 + edits % 9 * 20000), 64);
		other.reset();
		made += 1;
		delay.parameters[DELAY_PARAM_TIME_L_MS] = f32(1 + edits % 20);
""", """
	Console.print(f"{fine.get()} {delay.parameters[DELAY_PARAM_TIME_L_MS] >= 1.0} {made == edits}");
""")
        self.assertEqual(lines, ["true true true"])

    def test_every_plan_is_whole_and_ends_on_the_thread_that_publishes(self):
        # Main lets go of plans only while it publishes, so one that ends at another time was ended by the audio thread.
        lines = self.runs("""
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Concurrency.{Atomic, Task};

class Ends {
	private const Atomic<i64> all = Atomic<i64>(0);
	private const Atomic<i64> elsewhere = Atomic<i64>(0);
	private const Atomic<bool> publishing = Atomic<bool>(false);

	Ends() {}

	@send void add() {
		self.all.add(1);
		if (!self.publishing.get()) { self.elsewhere.add(1); }
	}

	@send void setPublishing(bool value) { self.publishing.set(value); }

	@send i64 count { get => self.all.get(); }
	@send i64 onOtherThreads { get => self.elsewhere.get(); }
}

class Pair {
	private const Ends ends;
	const i64 number;
	const i64 triple;

	Pair(i64 number, Ends ends) {
		self.number = number;
		self.triple = number * 3;
		self.ends = ends;
	}

	~Pair() { self.ends.add(); }
}

void main() {
	Ends ends = Ends();
	PlanSwitch<Pair> plans = PlanSwitch<Pair>();
	PlanReader<Pair> reader = plans.takeReader();
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<i64> broken = Atomic<i64>(0);
	Atomic<i64> newest = Atomic<i64>(-1);
	VoidTask audio = spawn(() => {
		i64 last = -1;
		bool isLast = false;
		while (!isLast) {
			isLast = stop.get();
			Pair? pair = reader.take();
			if (pair != null) {
				if (pair.triple != pair.number * 3 || pair.number < last) { broken.add(1); }
				last = pair.number;
				reader.put(pair);
			}
			blocks.add(1);
		}
		newest.set(last);
	});
	i64 published = 0;
	while (published < 20000 || blocks.get() < 20000) {
		ends.setPublishing(true);
		plans.publish(Pair(published, ends));
		ends.setPublishing(false);
		published += 1;
		// Time for the audio thread to take the plan and to let go of the one before.
		i64 seen = blocks.get();
		while (published % 16 == 0 && blocks.get() < seen + 2) {}
	}
	stop.set(true);
	audio.join();
	i64 elsewhere = ends.onOtherThreads;
	// The reader can still have the last plan and the one before it, and one more is on its way back.
	Console.print(f"{broken.get()} {elsewhere} {ends.count >= published - 3} {newest.get() == published - 1}");
}
""")
        self.assertEqual(lines, ["0 0 true true"])

    def test_readers_of_a_tap_see_the_newest_frames_whole_and_in_a_row(self):
        lines = self.runs("""
import Library.Audio.Realtime.AudioTap;
import Library.Core.Concurrency.{Atomic, Task};

/// Writes blocks of five frames from the frame `first` on. A sample says its frame and its channel, and every second frame is negative.
@send void write(AudioTapWriter writer, i64 first, i64 blocks) {
	Vector<MemoryRange<f32>> block = [MemoryRange.allocate<f32>(5), MemoryRange.allocate<f32>(5), MemoryRange.allocate<f32>(5)];
	for (i64 frame = first; frame < first + blocks * 5; frame += 5) {
		for (i64 at = 0; at < 5; at += 1) {
			for (i64 c = 0; c < 3; c += 1) { block[c][at] = f32(((frame + at) * 4 + c) * ((frame + at) % 2 == 0 ? 1 : -1)); }
		}
		writer.write(block, 5);
	}
}

/// The number of the newest frame that a reader sees, or -1 if one of the frames before it isn't the right one.
i64 newestOf(AudioTapReader reader) {
	i64 newest = i64(Math.abs(f64(reader.samples(0)[reader.frames - 1]))) / 4;
	for (i64 c = 0; c < 3; c += 1) {
		const MemoryRange<f32> samples = reader.samples(c);
		for (i64 i = 0; i < samples.length; i += 1) {
			i64 frame = newest - (samples.length - 1 - i);
			if (i64(samples[i]) != (frame < 1 ? 0 : (frame * 4 + c) * (frame % 2 == 0 ? 1 : -1))) { return -1; }
		}
	}
	return newest;
}

void main() {
	AudioTap small = AudioTap(3, 64);
	AudioTapReader early = small.newReader(16);
	AudioTapWriter numbers = small.takeWriter();
	write(numbers, 1, 2);
	Console.print(f"{early.read()} {newestOf(early)} {early.read()}");
	write(numbers, 11, 200);
	AudioTapReader late = small.newReader(16);
	Console.print(f"{early.read() >= 1000} {newestOf(early) >= 1008}");
	write(numbers, 1011, 8);
	late.read();
	Console.print(f"{newestOf(late) >= 1048}");
	try { small.takeWriter(); } catch (StateError error) { Console.print(error.message()); }

	AudioTap tap = AudioTap(3, 4800);
	AudioTapReader scope = tap.newReader(480);
	AudioTapReader tuner = tap.newReader(4800);
	AudioTapWriter writer = tap.takeWriter();
	Atomic<bool> isOver = Atomic<bool>(false);
	VoidTask audio = spawn(() => {
		write(writer, 1, 20000);
		isOver.set(true);
	});
	i64 wrong = 0;
	i64 last = 0;
	while (last < 99990) {
		scope.read();
		tuner.read();
		i64 newest = newestOf(scope);
		wrong += newest < last || newestOf(tuner) < newest ? 1 : 0;
		last = newest;
	}
	audio.join();
	Console.print(f"{wrong} {isOver.get()}");
}
""")
        self.assertEqual(lines, ["8 8 0", "true true", "true", "the tap's writer was taken already", "0 true"])

    def test_the_reader_gives_a_plan_back_with_its_only_reference(self):
        # With a second one, the audio thread could be the last to let go of a plan. The test above sees that only when the threads
        # meet in the few instructions between giving a plan back and letting go of it. The counts show it each time.
        code = """
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Memory.Runtime;

class Plan {
	private const i64 number;

	Plan(i64 number) { self.number = number; }

	i64 value { get => self.number; }
}

void main() {
	Vector<string> args = Runtime.args();
	bool publishes = args[1] != "the same plan";
	bool takes = args[1] != "only published";
	i64 rounds = args[2] == "20" ? 20 : 10;
	PlanSwitch<Plan> plans = PlanSwitch<Plan>();
	PlanReader<Plan> reader = plans.takeReader();
	plans.publish(Plan(1));
	i64 sum = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		if (publishes) { plans.publish(Plan(round)); }
		if (takes) {
			Plan? plan = reader.take();
			if (plan != null) {
				sum += plan.value;
				reader.put(plan);
			}
		}
	}
	Console.print(sum);
}
"""
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "Plans"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Plans", "Library.Core", "Library.Audio"))
            (package / "Main.btrc").write_text(code)
            compiler = Path(raw) / "counting-cc"
            compiler.write_text(WRAPPER)
            compiler.with_name("counting-cc.h").write_text(COUNT)
            compiler.chmod(0o755)
            with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
                result = build(package, Path(raw) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])

            def retained_and_released(what: str) -> list[int]:
                """For ten rounds."""
                counts = [subprocess.run([result.executable, what, rounds], capture_output=True, text=True, check=True, timeout=60).stderr.split()
                          for rounds in ("10", "20")]
                return [int(more) - int(less) for less, more in zip(*counts)]

            # Taking a plan out of a slot counts it once more for a moment, while no other thread can reach it. A round with the
            # same plan takes it once, out of the reader's own slot. One with a new plan takes that one too, and the control
            # thread takes the old one back. A reference that the reader kept beyond that would be one more pair.
            once = retained_and_released("the same plan")
            published = retained_and_released("only published")
            self.assertEqual(retained_and_released("each plan"), [count + 2 * more for count, more in zip(published, once)])
            self.assertEqual(published[1] - published[0], 10)  # Each plan that was replaced ended.


if __name__ == "__main__":
    unittest.main()
