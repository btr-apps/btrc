"""Mixers, chains, graphs and plans that one thread edits and another one plays, under ThreadSanitizer.

Main keeps the object and edits it. The audio thread has its player, which nothing else can have.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_threads.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests.test_audio_graph import _run, _thread_sanitizer  # noqa: E402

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
        with tempfile.TemporaryDirectory() as raw:
            compiler = _thread_sanitizer(Path(raw))
            if compiler is None:
                self.skipTest("no compiler here links a program with ThreadSanitizer that runs")
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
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
	VoidTask audio = spawn(() => {
		i64 last = -1;
		while (!stop.get()) {
			Pair? pair = reader.take();
			if (pair != null) {
				if (pair.triple != pair.number * 3 || pair.number < last) { broken.add(1); }
				last = pair.number;
				reader.put(pair);
			}
			blocks.add(1);
		}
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
	Console.print(f"{broken.get()} {elsewhere} {ends.count >= published - 3}");
}
""")
        self.assertEqual(lines, ["0 0 true"])


if __name__ == "__main__":
    unittest.main()
