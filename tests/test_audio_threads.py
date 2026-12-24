"""Mixers, chains, graphs, processors and bank switches that several threads use at once, under ThreadSanitizer.

Main edits what two threads play. One of them is the audio thread; the other one shouldn't play the same object, and must not break
anything when it does.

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

# Two threads that call PLAY with buffers of their own until main has done EDITS edits and each has played some blocks.
PLAYED = """
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<i64> others = Atomic<i64>(0);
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
	VoidTask other = spawn(() => {
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		while (!stop.get()) {
			left.fill(0.25);
			right.fill(0.25);
			PLAY
			if (!isSound(left) || !isSound(right)) { fine.set(false); }
			others.add(1);
		}
	});
	i64 edits = 0;
	while (edits < 60 || blocks.get() < 200 || others.get() < 200) {
		EDIT
		edits += 1;
	}
	stop.set(true);
	audio.join();
	other.join();
"""
SOUND = """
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
        return self.runs(f"{SOUND}\nvoid main() {{\n{before}\n{PLAYED.replace('PLAY', play).replace('EDIT', edit)}\n{after}\n}}\n")

    def test_a_chain_is_edited_and_asked_for_its_processors_while_two_threads_run_it(self):
        lines = self.edited("""
	EffectChain chain = EffectChain();
	Handle<IAudioProcessor> first = chain.add(DelayProcessor(5.0));
	chain.prepare(48000.0, 64);
""", "chain.processBlock(left, right, 64);", """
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

    def test_buses_come_and_go_while_two_threads_play_the_mixer(self):
        lines = self.edited("""
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	Handle<AudioBus> master = mixer.createBus("Master");
	Handle<AudioBus> voice = mixer.createBus("Voice", master);
	mixer.addBusProcessor(voice, DelayProcessor(5.0));
	i64 nodes = mixer.signalGraph.nodeCount;
	i64 seen = 0;
""", """mixer.mixVoiceStereo(voice, left, right, 64);
			mixer.processBlock(left, right, 64);
			mixer.clearBusInputs();""", """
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

    def test_nodes_come_and_go_while_two_threads_play_the_graph(self):
        lines = self.edited("""
	SignalGraph graph = SignalGraph(48000.0);
	Handle<SignalNode> sine = graph.addSineOsc(440.0, 0.5);
	Handle<SignalNode> echo = graph.addProcessor(DelayProcessor(5.0));
	Handle<SignalNode> out = graph.addOutput();
	graph.connect(sine, echo);
	graph.connect(echo, out);
	graph.prepare(64);
	i64 rendered = 0;
""", """graph.processBlock(left, right, 64);
			graph.rewindBufferInputs();""", """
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

    def test_a_delay_is_prepared_again_while_two_threads_run_it(self):
        lines = self.edited("""
	DelayProcessor delay = DelayProcessor(5.0);
	delay.prepare(48000.0, 64);
""", """delay.processBlock(left, right, 64);
			if (blocks.get() % 16 == 0) { delay.reset(); }""", """
		delay.prepare(f64(8000 + edits % 9 * 20000), 64);
		delay.parameters[DELAY_PARAM_TIME_L_MS] = f32(1 + edits % 20);
""", """
	Console.print(f"{fine.get()} {delay.parameters[DELAY_PARAM_TIME_L_MS] >= 1.0}");
""")
        self.assertEqual(lines, ["true true"])

    def test_any_thread_may_call_any_method_of_a_bank_switch(self):
        # Two writers, two readers with pins, and one that looks at every bank without a pin and gives up pins that it never had.
        lines = self.runs("""
import Library.Core.Concurrency.{Atomic, Task};
import Library.Core.Concurrency.BankSwitch;

class Pair {
	i64 number;
	i64 triple;

	@send Pair(i64 number) {
		self.number = number;
		self.triple = number * 3;
	}

	@send bool isWhole() {
		return self.triple == self.number * 3;
	}
}

@send void write(BankSwitch<Pair> banks, i64 first, Atomic<i64> written) {
	for (i64 i = 0; i < 3000; i += 1) {
		i64? spare = banks.tryStage();
		if (spare != null && banks.setStagingBank(spare, Pair(first + i)) && banks.publish(spare)) {
			written.add(1);
		}
	}
}

@send void read(BankSwitch<Pair> banks, Atomic<bool> stop, Atomic<i64> broken) {
	while (!stop.get()) {
		i64? pin = banks.enter();
		if (pin != null) {
			if (banks.bank(pin)?.isWhole() == false) { broken.add(1); }
			banks.leave(pin);
		}
	}
}

void main() {
	BankSwitch<Pair> banks = BankSwitch<Pair>([Pair(0), Pair(0), Pair(0)]);
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> broken = Atomic<i64>(0);
	Atomic<i64> written = Atomic<i64>(0);
	VoidTask reader = spawn(() => read(banks, stop, broken));
	VoidTask secondReader = spawn(() => read(banks, stop, broken));
	VoidTask stranger = spawn(() => {
		while (!stop.get()) {
			for (i64 i = -1; i < 4; i += 1) {
				if (banks.bank(i)?.isWhole() == false) { broken.add(1); }
				banks.leave(i);
			}
		}
	});
	VoidTask writer = spawn(() => write(banks, 1, written));
	write(banks, 100000, written);
	writer.join();
	stop.set(true);
	reader.join();
	secondReader.join();
	stranger.join();
	i64 idle = 0;
	i64 readers = 0;
	for (i64 i = 0; i < banks.bankCount; i += 1) {
		idle += banks.isIdle(i) ? 1 : 0;
		readers += banks.activeReaders(i);
	}
	Console.print(f"{broken.get()} {written.get() > 0} {idle} {readers} {banks.publishedBank != null}");
}
""")
        self.assertEqual(lines, ["0 true 2 0 true"])

    def test_the_graph_of_a_mixer_can_only_be_looked_at(self):
        with self.assertRaisesRegex(AssertionError, "removeNode"):
            _run("""
void main() {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	mixer.signalGraph.removeNode(1);
}
""")


if __name__ == "__main__":
    unittest.main()
