"""The players that a `SignalGraph`, an `AudioBusMixer` and an `EffectChain` give an audio thread, and the errors for a
wrong use of them.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_audio_players
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from tests.test_audio_graph import _run  # noqa: E402

IMPORTS = """import Library.Audio.DSP.{AudioBusMixer, EffectChain, SignalGraph};
import Library.Audio.Devices.{AudioBlock, StereoOutput};
import Library.Core.Concurrency.{SPSCRing, Task};
"""


def errors(code: str) -> list[str]:
    """What the compiler says about a program that isn't built."""
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "Wrong"
        program.mkdir()
        (program / "btrc.toml").write_text(manifest("Wrong", "Library.Core", "Library.Audio", "Library.Audio.Devices"))
        (program / "Main.btrc").write_text(IMPORTS + code)
        return list(build(program, Path(folder) / "store", jobs=2, check_only=True).diagnostics)


class PlayerTest(unittest.TestCase):
    def assert_error(self, code: str, *parts: str) -> None:
        found = errors(code)
        self.assertTrue(any(all(part in each for part in parts) for each in found), found)

    def test_an_edit_while_a_block_plays_makes_neither_side_wait(self):
        # One thread stands for both and stops in the middle of a block, so a side that waited for the other would never go on.
        lines = _run("""
import Library.Audio.Realtime.PlanSwitch;

class Plan {
	private const Atomic<i64> ended;
	const i64 number;
	Plan(i64 number, Atomic<i64> ended) { self.number = number; self.ended = ended; }
	~Plan() { self.ended.add(1); }
}

i64 nextBlock(PlanReader<Plan> reader) {
	Plan? plan = reader.take();
	if (plan == null) { return -1; }
	i64 number = plan.number;
	reader.put(plan);
	return number;
}

/// Publishes 100 plans while the reader has plan 0, which it then gives back.
void inTheMiddle(PlanSwitch<Plan> plans, PlanReader<Plan> reader, Atomic<i64> ended) {
	Plan? held = reader.take();
	for (i64 i = 1; i <= 100; i += 1) { plans.publish(Plan(i, ended)); }
	Console.print(f"{held == null ? -1 : held.number} {ended.get()}");
	if (held != null) { reader.put(held); }
}

/// A second edit arrives while the reader is switching to the first one.
void betweenBlocks(PlanSwitch<Plan> plans, PlanReader<Plan> reader, Atomic<i64> ended, i64 last) {
	plans.publish(Plan(last + 1, ended));
	Plan? next = reader.tryTakeNext();
	Plan? before = reader.takeKept();
	plans.publish(Plan(last + 2, ended));
	if (before != null) { reader.leave(before); }
	if (next != null) { reader.put(next); }
}

void main() {
	Atomic<i64> ended = Atomic<i64>(0);
	PlanSwitch<Plan> plans = PlanSwitch<Plan>();
	PlanReader<Plan> reader = plans.takeReader();
	Console.print(nextBlock(reader));
	plans.publish(Plan(0, ended));
	inTheMiddle(plans, reader, ended);
	Console.print(f"{nextBlock(reader)} {ended.get()}");
	plans.freeReplaced();
	Console.print(f"{nextBlock(reader)} {ended.get()}");
	i64 last = ended.get();
	betweenBlocks(plans, reader, ended, last);
	Console.print(f"{nextBlock(reader) == last + 2} {ended.get() == last}");
	plans.freeReplaced();
	Console.print(ended.get() == last + 2);
}
""")
        # The 99 plans that were never played end where they are replaced, and plan 0 only when main takes it back.
        # Both replaced plans end on the control thread without another block from the reader.
        self.assertEqual(lines, ["-1", "0 99", "100 99", "100 100", "true true", "true"])

    def test_an_object_that_was_handed_over_ends_with_its_new_owner(self):
        lines = _run("""
import Library.Core.Concurrency.AtomicSlot;

class Item {
	Item() {}
	~Item() { Console.print("ended"); }
}

void empty(AtomicSlot<Item> slot) { Item? taken = slot.tryTake(); }

void give() {
	AtomicSlot<Item> slot = AtomicSlot<Item>();
	Item item = Item();
	slot.tryPut(item);
	empty(slot);
	Console.print("emptied");
}

void main() { give(); }
""")
        self.assertEqual(lines, ["ended", "emptied"])

    def test_an_object_comes_back_through_a_base_class(self):
        # As a device gives its callback back: the abstract method can't throw, and its result is for the caller alone.
        lines = _run("""
import Library.Core.Concurrency.Slot;

abstract class Device {
	Device() {}
	abstract void start(@exclusive Vector<i64> numbers);
	@exclusive @noThrow abstract Vector<i64>? stop();
}

class Speaker extends Device {
	private const Slot<Vector<i64>> slot = Slot<Vector<i64>>();
	Speaker() { super(); }
	override void start(@exclusive Vector<i64> numbers) { self.slot.put(numbers); }
	@exclusive @noThrow override Vector<i64>? stop() { return self.slot.take(); }
}

i64 lengthAfter(Device device) {
	Vector<i64>? numbers = device.stop();
	if (numbers == null) { return -1; }
	numbers.push(3);
	i64 length = numbers.length;
	device.start(numbers);
	return length;
}

void main() {
	Device device = Speaker();
	Console.print(lengthAfter(device));
	device.start([1, 2]);
	Console.print(f"{lengthAfter(device)} {lengthAfter(device)}");
}
""")
        self.assertEqual(lines, ["-1", "3 4"])

    def test_a_second_player_waits_for_the_end_of_the_first_and_goes_on_from_there(self):
        lines = _run("""
import Library.Core.Concurrency.{AtomicSlot, Task};

f32 play(@exclusive SignalGraphPlayer player, MemoryRange<f32> left) {
	player.processBlock(left, MemoryRange.allocate<f32>(64), 64);
	return left[0];
}

void main() {
	SignalGraph graph = SignalGraph(48000.0);
	graph.connect(graph.addSineOsc(750.0, 0.5), graph.addOutput()); // one turn in 64 samples
	graph.prepare(48);
	SignalGraphPlayer first = graph.takePlayer();
	try { graph.takePlayer(); } catch (StateError e) { Console.print(e.message()); }
	MemoryRange<f32> left = MemoryRange.allocate<f32>(48);
	play(first, left);
	// A new player goes on where the first one stopped, after 48 samples: the lowest point of the wave.
	Console.print(Math.abs(f64(play(graph.takePlayer(), left)) + 0.5) < 1e-6);

	EffectChain chain = EffectChain();
	EffectChainPlayer stages = chain.takePlayer();
	try { chain.takePlayer(); } catch (StateError e) { Console.print("a chain too"); }
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	AudioBusMixerPlayer buses = mixer.takePlayer();
	try { mixer.takePlayer(); } catch (StateError e) { Console.print("a mixer too"); }
	stages.reset();
	AtomicSlot<AudioBusMixerPlayer> slot = AtomicSlot<AudioBusMixerPlayer>();
	slot.tryPut(buses);
	spawn(() => {
		AudioBusMixerPlayer? player = slot.tryTake();
		if (player == null) { throw StateError("missing player"); }
		player.clearBusInputs();
	}).join();
	mixer.takePlayer().clearBusInputs();
}
""")
        self.assertEqual(lines, ["one thread at a time plays this, and it has the reader already", "true", "a chain too",
                                 "a mixer too"])

    def test_the_error_for_a_graph_in_place_of_its_player_names_the_method_that_gives_one(self):
        for made in ("SignalGraph(48000.0)", "AudioBusMixer(48000.0, 64)"):
            with self.subTest(made):
                self.assert_error(f"void main() {{\n\tStereoOutput output = StereoOutput({made});\n}}\n",
                                  "Main.btrc:5:", "E0103", "expected IStereoSource", "its 'takePlayer()' gives one")
        # The same for each type that hands over what's expected, and for no other method.
        self.assert_error("void read(SPSCReader<i64> values) {}\nvoid main() { read(SPSCRing<i64>(8)); }\n", "E0103",
                          "its 'takeReader()' gives one")
        found = errors("void read(SPSCReader<i64> values) {}\nvoid main() { read(5); }\n")
        self.assertTrue(any("E0103" in each for each in found), found)
        self.assertFalse(any("gives one" in each for each in found), found)

    def test_two_threads_cannot_have_one_player(self):
        for kind, made, call in (("SignalGraph", "SignalGraph(48000.0)", "processBlock(left, right, 64)"),
                                 ("AudioBusMixer", "AudioBusMixer(48000.0, 64)", "clearBusInputs()"),
                                 ("EffectChain", "EffectChain()", "processBlock(left, right, 64)")):
            with self.subTest(kind):
                self.assert_error(f"""void main() {{
	{kind}Player player = {made}.takePlayer();
	VoidTask one = spawn(() => {{
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		player.{call};
	}});
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	player.{call};
	one.join();
}}
""", "E0136", "'player'")

    def test_an_audio_thread_cannot_edit_a_graph(self):
        self.assert_error("""void main() {
	SignalGraph graph = SignalGraph(48000.0);
	VoidTask audio = spawn(() => { graph.prepare(64); });
	audio.join();
}
""", "E0136")


if __name__ == "__main__":
    unittest.main()
