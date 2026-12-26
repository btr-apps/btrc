"""Edits of an `AudioBusMixer`, an `EffectChain` and a `SignalGraph` in which the program's own code edits the same one.

An edit asks processors for a state, and it lets go of processors and plans, whose destructors run then. All of that can be
code of the program, so an edit can find its own mixer changed after it. The destructor of a state can't do that: the audio
thread has the state, so the compiler refuses one that changes what threads share. The one of a plan may end on any thread too, and
publishes the next plan with what every thread may use. Each test runs an edit again and again, and the
change comes in the first call of the program's code that the edit makes, then in the second, until it makes no more. After each
run, everything that is still there is heard once, and nothing else is: each part of the sound is another power of two.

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
/// Which change comes, and in which call of the program's code.
class Place {
	public i64 left = 0;
	public i64 changed = 0;
	public i64 wrong = 0;
	public Function<void()>? change = null;
	public Place() {}
}
class Places {
	public static Place now = Place();
	/// What the program's code does each time that an edit calls it.
	public static void pass() {
		Place now = Places.now;
		if (now.left == 0) { return; }
		now.left -= 1;
		Function<void()>? change = now.change;
		if (now.left > 0 || change == null) { return; }
		now.changed += 1;
		try {
			change();
		} catch (IError error) {}
	}
}
/// A processor that leaves the sound as it is.
class Hook extends AudioProcessorBase {
	public Hook() { super([AudioParameter("unused", "", ParameterRange(0.0, 1.0, 0.0))]); }
	~Hook() { Places.pass(); }
	@exclusive public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		Places.pass();
		return HookState();
	}
}
class HookState implements IAudioProcessorState {
	public HookState() {}
	@dsp public void reset() {}
	@dsp public void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {}
}
/// Runs `call` with `change` inside it at each place in turn. `make` returns both and a check for one run.
i64 atEachPlace(string name, Function<(Function<void()>, Function<void()>, Function<bool()>)()> make) {
	i64 places = 0;
	while (places < 500) {
		var (call, change, isRight) = make();
		Places.now.changed = 0;
		Places.now.change = change;
		Places.now.left = places + 1;
		string error = "";
		try {
			call();
		} catch (IError thrown) {
			error = thrown.message();
		}
		Places.now.left = 0;
		Places.now.change = null;
		if (Places.now.changed == 0) { break; }
		places += 1;
		if (!isRight()) {
			Places.now.wrong += 1;
			Console.print(f"{name}, call {places} of the program: wrong {error}");
		}
	}
	return places;
}
void tell(i64 places) { Console.print(f"wrong {Places.now.wrong} inside {places > 0}"); }
"""

IMPORTS = """import Library.Audio.DSP.AudioBusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Audio.DSP.IStereoSource;
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.Atomic;
import Library.Core.Math.ParameterRange;
"""

SOUND = """
/// Samples of one value, a block of them unless it says how many.
MemoryRange<f32> level(f64 value, i64 count = 64) {
	MemoryRange<f32> samples = MemoryRange.allocate<f32>(count);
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

    def test_a_state_whose_destructor_edits_is_refused(self):
        silent = "	public HookState() {}\n"
        self.assertIn(silent, PLACES)
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Inside"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Inside", "Library.Core", "Library.Audio"))
            (program / "Main.btrc").write_text(IMPORTS + PLACES.replace(silent, f"{silent}	~HookState() {{ Places.pass(); }}\n") + """
void main() {
	EffectChain chain = EffectChain();
	chain.add(Hook());
	EffectChainPlayer player = chain.takePlayer();
}
""")
            result = build(program, Path(folder) / "store", jobs=2, check_only=True)
        self.assertTrue(any("E0136" in each and "'HookState'" in each for each in result.diagnostics), result.diagnostics)

    def test_an_edit_of_a_bus_mixer(self):
        self.none_wrong("""
class Buses {
	public const AudioBusMixer mixer;
	public const AudioBusMixerPlayer player;
	public Vector<Handle<AudioBus>> all = [];
	/// The buses with a processor, each once for each that it has.
	public Vector<Handle<AudioBus>> hooked = [];
	public Buses() {
		AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
		self.mixer = mixer;
		self.player = mixer.takePlayer();
	}
	/// Plays 20 blocks and gives the last sample.
	public i64 play() {
		return heard(self.player, () => {
			self.player.clearBusInputs();
			for (i64 i = 0; i < self.all.length; i += 1) {
				MemoryRange<f32> voice = level(f64(1 << i));
				self.player.mixVoiceStereo(self.all[i], voice, voice, 64);
			}
		});
	}
	public Handle<AudioBus> add(string name, Handle<AudioBus>? parent) {
		Handle<AudioBus> bus = self.mixer.createBus(name, parent);
		self.all.push(bus);
		return bus;
	}
	/// Puts a processor on `bus`.
	public void hook(Handle<AudioBus> bus) {
		self.mixer.addBusProcessor(bus, Hook());
		self.hooked.push(bus);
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
		i64 hooks = 0;
		for bus in self.hooked { if (self.mixer.hasBus(bus)) { hooks += 1; } }
		// Four nodes for each bus, one for each processor, and the output.
		if (self.mixer.signalGraph.nodeCount != 1 + 4 * count + hooks || self.mixer.signalGraph.edgeCount != 4 * count + hooks) { return false; }
		return self.play() == expected;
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
	buses.hook(music);
	buses.hook(drums);
	// The player has a plan with all of it, which the edit replaces.
	buses.play();
	Function<void()> call = () => { mixer.removeBus(music); };
	if (which == 1) { call = () => { buses.add("New", music); }; }
	if (which == 2) { call = () => { mixer.setBusParent(drums, voice); }; }
	if (which == 3) { call = () => { buses.hook(drums); }; }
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
	for (i64 which = 0; which < 4; which += 1) {
		for (i64 what = 0; what < 6; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_an_edit_of_an_effect_chain(self):
        self.none_wrong("""
/// Adds a value to every sample, once it knows the rate.
class Adds extends AudioProcessorBase {
	public const f32 amount;
	public f64 lastRate = 0.0;
	public Adds(f32 amount) {
		super([AudioParameter("unused", "", ParameterRange(0.0, 1.0, 0.0))]);
		self.amount = amount;
	}
	@exclusive public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		self.lastRate = sampleRate;
		Places.pass();
		return AddsState(self.amount);
	}
}
class AddsState implements IAudioProcessorState {
	private const f32 amount;
	public AddsState(f32 amount) { self.amount = amount; }
	@dsp public void reset() {}
	@dsp public void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {
		for (i64 i = 0; i < frames && i < left.length; i += 1) { left[i] = left[i] + self.amount; }
	}
}
class Stages {
	public const EffectChain chain;
	public const EffectChainPlayer player;
	public Vector<Handle<IAudioProcessor>> all = [];
	public Vector<Adds> made = [];
	public Stages() {
		EffectChain chain = EffectChain();
		self.chain = chain;
		self.player = chain.takePlayer();
	}
	/// What the player makes of a silent block.
	public i64 play() {
		MemoryRange<f32> left = level(0.0);
		MemoryRange<f32> right = level(0.0);
		self.player.processBlock(left, right, 64);
		return i64(left[63]);
	}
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
	Handle<IAudioProcessor> hook = chain.add(Hook());
	stages.play();
	Function<void()> call = () => { chain.remove(second); };
	if (which == 1) { call = () => { stages.add(); }; }
	if (which == 2) { call = () => { chain.prepare(96000.0, 64); }; }
	if (which == 3) { call = () => { chain.remove(hook); }; }
	Function<void()> change = () => { stages.add(); };
	if (what == 1) { change = () => { chain.remove(first); }; }
	if (what == 2) { change = () => { chain.remove(third); stages.add(); }; }
	if (what == 3 && which != 2) { change = () => { chain.prepare(96000.0, 64); }; }
	f64 rate = which == 2 || what == 3 ? 96000.0 : 48000.0;
	Function<bool()> isRight = () => {
		i64 live = chain.contains(hook) ? 1 : 0;
		i64 expected = 0;
		for (i64 i = 0; i < stages.all.length; i += 1) {
			if (!chain.contains(stages.all[i])) { continue; }
			Adds adds = stages.made[i];
			live += 1;
			expected += i64(adds.amount);
			if (adds.lastRate != rate) { return false; }
		}
		if (which == 0 && chain.contains(second) || which == 3 && chain.contains(hook)) { return false; }
		if (what == 1 && chain.contains(first) || chain.length != live) { return false; }
		return stages.play() == expected;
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

    def test_an_edit_of_a_signal_graph(self):
        self.none_wrong("""
class Nodes {
	public const SignalGraph graph;
	public const SignalGraphPlayer player;
	public Vector<Handle<SignalNode>> all = [];
	public Vector<Handle<SignalNode>> hooks = [];
	public Handle<SignalNode> output = Handle<SignalNode>();
	public Nodes() {
		SignalGraph graph = SignalGraph(48000.0);
		graph.prepare(64);
		self.graph = graph;
		self.player = graph.takePlayer();
		self.output = graph.addOutput();
	}
	/// An input that is as loud as its number, and a mixer after it.
	public Handle<SignalNode> add() {
		// Its number is taken first, because another `add` can run in the middle of this one.
		i64 number = self.all.length;
		self.all.push(Handle());
		f64 value = f64(1 << number);
		Handle<SignalNode> input = self.graph.addBufferInput(level(value, 1 << 16), level(value, 1 << 16));
		self.all[number] = input;
		Handle<SignalNode> mixer = self.graph.addMixer();
		self.graph.connect(input, mixer);
		self.graph.connect(mixer, self.output);
		return input;
	}
	/// A processor that nothing feeds.
	public void hook() {
		Handle<SignalNode> node = self.graph.addProcessor(Hook());
		self.hooks.push(node);
		self.graph.connect(node, self.output);
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	Nodes nodes = Nodes();
	SignalGraph graph = nodes.graph;
	Handle<SignalNode> first = nodes.add();
	Handle<SignalNode> second = nodes.add();
	nodes.add();
	nodes.hook();
	nodes.hook();
	Handle<SignalNode> hook = nodes.hooks[0];
	graph.publish();
	heard(nodes.player, () => {});
	Function<void()> call = () => {
		graph.removeNode(first);
		graph.removeNode(hook);
		graph.publish();
	};
	if (which == 1) { call = () => { graph.prepare(128); }; }
	if (which == 2) { call = () => { nodes.hook(); nodes.add(); graph.publish(); }; }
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
		i64 others = nodes.all.length;
		for node in nodes.hooks { if (graph.hasNode(node)) { others += 1; } }
		if (graph.edgeCount != live + others || graph.nodeCount != 1 + live + others) { return false; }
		var (left, _) = graph.renderOffline(64, 64);
		return i64(left[63]) == expected && heard(nodes.player, () => {}) == expected;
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
/// Publishes a plan in the call of the program's code that `left` counts down to. A plan can end on any thread, so every thread may
/// use all of this.
class Again {
	private const PlanSwitch<Plan> plans;
	public const Atomic<i64> left = Atomic<i64>(0);
	public const Atomic<bool> isPublished = Atomic<bool>(false);
	public Again(PlanSwitch<Plan> plans) { self.plans = plans; }
	@send public void pass() {
		if (self.left.get() > 0 && self.left.add(-1) == 1) {
			self.isPublished.set(true);
			self.plans.publish(Plan(3));
		}
	}
}
class Plan {
	public const i64 number;
	private const Again? again;
	public Plan(i64 number, Again? again = null) {
		self.number = number;
		self.again = again;
	}
	~Plan() { self.again?.pass(); }
}
/// The number of the plan that the next block plays, or -1.
i64 current(PlanReader<Plan> reader) {
	Plan? plan = reader.take();
	if (plan == null) { return -1; }
	i64 number = plan.number;
	reader.put(plan);
	return number;
}
/// How many places an edit has where the program's code can publish.
i64 placesIn(bool isPlaying) {
	for (i64 places = 0; places < 500; places += 1) {
		PlanSwitch<Plan> plans = PlanSwitch<Plan>();
		PlanReader<Plan> reader = plans.takeReader();
		Again again = Again(plans);
		plans.publish(Plan(0, again));
		// The first plan is either on its way back when the next edit comes, or it was never heard.
		if (isPlaying) {
			current(reader);
			plans.publish(Plan(1, again));
			current(reader);
		}
		again.left.set(places + 1);
		plans.publish(Plan(2, again));
		again.left.set(0);
		i64 now = current(reader);
		plans.publish(Plan(4));
		i64 last = current(reader);
		plans.freeReplaced(); // A plan has the switch, so none may stay in it.
		if (!again.isPublished.get()) { return places; }
		if (now != 2 && now != 3 || last != 4) {
			Places.now.wrong += 1;
			Console.print(f"call {places + 1} of the program while it plays {isPlaying}: {now} and then {last}");
		}
	}
	return 500;
}
void main() { tell(Math.min(placesIn(true), placesIn(false))); }
""")


if __name__ == "__main__":
    unittest.main()
