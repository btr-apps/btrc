"""Edits of an `AudioBusMixer`, an `EffectChain` and a `SignalGraph`, with a destructor that edits the same one in between.

The cycle collector starts where the program makes an object and runs the destructors of what it finds. So an edit that makes
objects can find its own mixer changed after that. Each test runs an edit again and again, and the collector starts at the
first object that the edit makes, then at the second, until it makes no more. After each run, everything that is still there is
heard once, and nothing else is: each part of the sound is another power of two.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_audio_destructors
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

PLACES = """
/// It could be in a cycle, so the collector looks at it after each release.
class Old { public Old? other = null; }
/// What a change does, and at which of the objects that a call makes.
class Places {
	public static i64 left = 0;
	public static i64 changed = 0;
	public static i64 wrong = 0;
	public i64 heard = 0;
}
/// Refers to itself, so that only the collector ends it. Its destructor makes the next change, or leaves another one
/// that the collector finds where the next object is made.
class Lost {
	Lost? me = null;
	Function<void()> change;
	Vector<Old> old;
	public Lost(Function<void()> change, Vector<Old> old) {
		self.change = change;
		self.old = old;
	}
	public void lose() { self.me = self; }
	~Lost() {
		try {
			if (Places.left == 0) { return; }
			Places.left -= 1;
			if (Places.left == 0) {
				Places.changed += 1;
				Function<void()> call = self.change;
				call();
			} else {
				makeDue(self.change, self.old);
			}
		} catch (IError error) {}
	}
}
/// Loses an object, and lets go of enough others that the next object which is made starts the collector.
void makeDue(Function<void()> change, Vector<Old> old) {
	Lost(change, old).lose();
	for (i64 index = 0; index < old.length; index += 1) { Old one = old[index]; }
}
/// Runs `call` with `change` inside it at each place in turn. `make` returns both and a check for one run.
i64 atEachPlace(string name, Function<(Function<void()>, Function<void()>, Function<bool()>)()> make) {
	Vector<Old> old = [];
	for (i64 index = 0; index < 300; index += 1) { old.push(Old()); }
	i64 places = 0;
	while (places < 500) {
		var (call, change, isRight) = make();
		// A collection that finds something sets the number of candidates that starts the next one back to its smallest.
		Lost(change, old).lose();
		Runtime.collectCycles();
		Places.changed = 0;
		Places.left = places + 1;
		makeDue(change, old);
		string error = "";
		try {
			call();
		} catch (IError thrown) {
			error = thrown.message();
		}
		Places.left = 0;
		if (Places.changed == 0) { break; }
		places += 1;
		if (!isRight()) {
			Places.wrong += 1;
			Console.print(f"{name}, object {places}: wrong {error}");
		}
	}
	Runtime.collectCycles();
	return places;
}
void tell(i64 places) { Console.print(f"wrong {Places.wrong} inside {places > 0}"); }
"""

IMPORTS = """import Library.Audio.DSP.BusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Audio.DSP.StereoSource;
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Collections.Handle;
import Library.Core.Math.ParameterRange;
"""

SOUND = """
/// A block of one value.
MemoryRange<f32> level(f64 value) {
	MemoryRange<f32> samples = MemoryRange.allocate<f32>(64);
	samples.fill(f32(value));
	return samples;
}
/// What the 20th block of `source` sounds like, when every fade is over. Refills the buses' voices before each block.
i64 heard(IStereoSource source, Function<void()> refill) {
	MemoryRange<f32> left = level(0.0);
	MemoryRange<f32> right = level(0.0);
	for (i64 block = 0; block < 20; block += 1) {
		refill();
		source.processBlock(left, right, 64);
	}
	return i64(Math.round(f64(left[63])));
}
"""


class DestructorsInside(unittest.TestCase):
    def none_wrong(self, code: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Inside"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Inside", "Library.Core", "Library.Audio"))
            (program / "Main.btrc").write_text(f"{IMPORTS}{PLACES}{SOUND}{code}")
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (["wrong 0 inside true"], "", 0))

    def test_an_edit_of_a_bus_mixer(self):
        self.none_wrong("""
class Buses {
	public AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	public Vector<Handle<AudioBus>> all = [];
	public Handle<AudioBus> add(string name, Handle<AudioBus>? parent) {
		Handle<AudioBus> bus = self.mixer.createBus(name, parent);
		self.all.push(bus);
		return bus;
	}
	/// Whether each bus that is there is heard once, and each one that isn't is unknown and silent.
	public bool isWhole(i64 count) {
		i64 expected = 0;
		i64 live = 0;
		for (i64 i = 0; i < self.all.length; i += 1) {
			if (self.mixer.hasBus(self.all[i])) {
				live += 1;
				expected += 1 << i;
				Handle<AudioBus>? parent = self.mixer.busParent(self.all[i]);
				if (parent != null && !self.mixer.hasBus(parent)) { return false; }
			}
		}
		if (live != count || self.mixer.busCount != count) { return false; }
		// Four nodes for each bus and the output.
		if (self.mixer.signalGraph.nodeCount != 1 + 4 * count || self.mixer.signalGraph.edgeCount != 4 * count) { return false; }
		return heard(self.mixer, () => {
			self.mixer.clearBusInputs();
			for (i64 i = 0; i < self.all.length; i += 1) {
				MemoryRange<f32> voice = level(f64(1 << i));
				self.mixer.mixVoiceStereo(self.all[i], voice, voice, 64);
			}
		}) == expected;
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	Buses buses = Buses();
	AudioBusMixer mixer = buses.mixer;
	Handle<AudioBus> master = buses.add("Master", null);
	Handle<AudioBus> music = buses.add("Music", master);
	Handle<AudioBus> drums = buses.add("Drums", music);
	Handle<AudioBus> voice = buses.add("Voice", master);
	mixer.addDuckingRule(voice, drums, -12.0, 1000000.0); // nothing is that loud
	i64 count = 4;
	Function<void()> call = () => { mixer.removeBus(music); };
	if (which == 1) { call = () => { buses.add("New", music); }; }
	if (which == 2) { call = () => { mixer.setBusParent(drums, voice); }; }
	Function<void()> change = () => { buses.add("Late", drums); };
	if (what == 1) { change = () => { buses.add("Late", mixer.hasBus(music) ? music : master); }; }
	if (what == 2) { change = () => { mixer.removeBus(voice); }; }
	if (what == 3) { change = () => { mixer.removeBus(drums); }; }
	if (what == 4) { change = () => { mixer.removeBus(master); }; }
	if (what == 5) { change = () => { mixer.removeBus(music); buses.add("Late", master); }; }
	Function<bool()> isRight = () => {
		i64 there = 0;
		for bus in buses.all { if (mixer.hasBus(bus)) { there += 1; } }
		if (which == 0 && mixer.hasBus(music) || what == 2 && mixer.hasBus(voice) || what == 3 && mixer.hasBus(drums)) { return false; }
		return buses.isWhole(there);
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 which = 0; which < 3; which += 1) {
		for (i64 what = 0; what < 6; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_an_edit_of_an_effect_chain(self):
        self.none_wrong("""
/// Adds a value to every sample, once it knows the rate.
class Adds extends AudioProcessorBase {
	f32 amount;
	public f64 lastRate = 0.0;
	public Adds(f32 amount) {
		super([AudioParameter("unused", "", ParameterRange(0.0, 1.0, 0.0))]);
		self.amount = amount;
	}
	public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		self.lastRate = sampleRate;
		return super.newState(sampleRate, maxBlockSize);
	}
	@dsp public override void reset() {}
	@dsp public override void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {
		for (i64 i = 0; i < frames; i += 1) {
			if (i < left.length) { left[i] = left[i] + self.amount; }
		}
	}
}
class Stages {
	public EffectChain chain = EffectChain();
	public Vector<Handle<IAudioProcessor>> all = [];
	public Vector<Adds> made = [];
	public Handle<IAudioProcessor> add() {
		Adds adds = Adds(f32(1 << self.made.length));
		self.made.push(adds);
		Handle<IAudioProcessor> stage = self.chain.add(adds);
		self.all.push(stage);
		return stage;
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	Stages stages = Stages();
	EffectChain chain = stages.chain;
	chain.prepare(48000.0, 64);
	Handle<IAudioProcessor> first = stages.add();
	Handle<IAudioProcessor> second = stages.add();
	Handle<IAudioProcessor> third = stages.add();
	Function<void()> call = () => { chain.remove(second); };
	if (which == 1) { call = () => { stages.add(); }; }
	if (which == 2) { call = () => { chain.prepare(96000.0, 64); }; }
	Function<void()> change = () => { stages.add(); };
	if (what == 1) { change = () => { chain.remove(first); }; }
	if (what == 2) { change = () => { chain.remove(third); stages.add(); }; }
	if (what == 3 && which != 2) { change = () => { chain.prepare(96000.0, 64); }; }
	f64 rate = which == 2 || what == 3 ? 96000.0 : 48000.0;
	Function<bool()> isRight = () => {
		i64 live = 0;
		i64 expected = 0;
		for (i64 i = 0; i < stages.all.length; i += 1) {
			if (!chain.contains(stages.all[i])) { continue; }
			Adds adds = stages.made[i];
			live += 1;
			expected += i64(adds.amount);
			if (adds.lastRate != rate) { return false; }
		}
		if (which == 0 && chain.contains(second) || what == 1 && chain.contains(first) || chain.length != live) { return false; }
		MemoryRange<f32> left = level(0.0);
		MemoryRange<f32> right = level(0.0);
		chain.processBlock(left, right, 64);
		return i64(left[63]) == expected;
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 which = 0; which < 3; which += 1) {
		for (i64 what = 0; what < 4; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_an_edit_of_a_signal_graph(self):
        self.none_wrong("""
class Nodes {
	public SignalGraph graph = SignalGraph(48000.0);
	public Vector<Handle<SignalNode>> all = [];
	public Handle<SignalNode> output = Handle<SignalNode>();
	public Nodes() {
		self.graph.prepare(64);
		self.output = self.graph.addOutput();
	}
	/// An input that is as loud as its number, and a mixer after it.
	public Handle<SignalNode> add() {
		// Its number is taken first, because another `add` can run in the middle of this one.
		i64 number = self.all.length;
		self.all.push(Handle());
		MemoryRange<f32> value = MemoryRange.allocate<f32>(1 << 16);
		value.fill(f32(1 << number));
		Handle<SignalNode> input = self.graph.addBufferInput(value, value);
		self.all[number] = input;
		Handle<SignalNode> mixer = self.graph.addMixer();
		self.graph.connect(input, mixer);
		self.graph.connect(mixer, self.output);
		return input;
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	Nodes nodes = Nodes();
	SignalGraph graph = nodes.graph;
	Handle<SignalNode> first = nodes.add();
	Handle<SignalNode> second = nodes.add();
	nodes.add();
	i64 rendered = -1;
	Function<void()> call = () => {
		graph.removeNode(first);
		graph.publish();
	};
	if (which == 1) { call = () => { graph.publish(); }; }
	if (which == 2) { call = () => { nodes.add(); graph.publish(); }; }
	if (which == 3) { call = () => { graph.renderOffline(64, 64); graph.topologicalOrder(); graph.digest(); }; }
	Function<void()> change = () => { nodes.add(); graph.publish(); };
	if (what == 1) { change = () => { graph.removeNode(second); graph.publish(); }; }
	if (what == 2) { change = () => { graph.removeNode(second); nodes.add(); graph.publish(); }; }
	if (what == 3) { change = () => { graph.disconnect(second, graph.topologicalOrder()[0]); graph.digest(); graph.publish(); }; }
	Function<bool()> isRight = () => {
		i64 expected = 0;
		i64 live = 0;
		for (i64 i = 0; i < nodes.all.length; i += 1) {
			if (graph.hasNode(nodes.all[i])) {
				live += 1;
				expected += 1 << i;
			}
		}
		if (which == 0 && graph.hasNode(first) || (what == 1 || what == 2) && graph.hasNode(second)) { return false; }
		if (graph.edgeCount != live + nodes.all.length || graph.nodeCount != 1 + live + nodes.all.length) { return false; }
		var (left, _) = graph.renderOffline(64, 64);
		return i64(left[63]) == expected && heard(graph, () => {}) == expected;
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 which = 0; which < 4; which += 1) {
		for (i64 what = 0; what < 4; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_a_plan_that_is_published_while_another_one_is(self):
        self.none_wrong("""
class Plan { public i64 number; public Plan(i64 number) { self.number = number; } }
i64 current(PlanSwitch<Plan> plans) {
	i64? pin = plans.enter();
	if (pin == null) { return -1; }
	i64 number = plans.plan(pin).number || -2;
	plans.leave(pin);
	return number;
}
(Function<void()>, Function<void()>, Function<bool()>) run() {
	PlanSwitch<Plan> plans = PlanSwitch<Plan>();
	plans.publish(Plan(1));
	Plan outer = Plan(2);
	Function<bool()> isRight = () => {
		i64 now = current(plans);
		plans.publish(Plan(4));
		return (now == 2 || now == 3) && current(plans) == 4;
	};
	return (() => { plans.publish(outer); }, () => { plans.publish(Plan(3)); }, isRight);
}
void main() { tell(atEachPlace("publish", () => run())); }
""")


if __name__ == "__main__":
    unittest.main()
