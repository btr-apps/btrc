"""The kinds of index proof that realtime code in stdlib relies on, one short function for each.

A function that can't throw may not have an index that needs a check, so an index that isn't proven any more is an
error in every package with realtime code. This finds it in one small program: `unguarded` must be refused, and
nothing else may be.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_realtime_proofs
"""

import re
import unittest

from test_language import Case

TYPES = """
import Library.Core.Concurrency.Atomic;
import Library.Core.Math.ParameterRange;

interface IStage { @realtime void reset(); }
class Stage implements IStage {
    f32 last = 0.0;
    public Stage() {}
    @realtime public void reset() { self.last = 0.0; }
}
class Signal {
    public MemoryRange<f32> samples = MemoryRange.allocate<f32>(8);
    public Atomic<f32> gain = Atomic<f32>(1.0);
    public f32 peak = 0.0;
    public Signal() {}
    @realtime public f32 level() { return self.gain.get() * self.peak; }
}
class Bus {
    public Signal signal = Signal();
    public IStage? stage = null;
    public i64 parent = 0;
    public Bus() {}
}
class Plan {
    public Vector<Bus> buses = [];
    public Vector<Atomic<f32>> values = [];
    public Vector<ParameterRange> limits = [];
    public MemoryRange<i64> places = MemoryRange.allocate<i64>(8);
    public i64 mask = 7;
    public Atomic<i64> written = Atomic<i64>(0);
    public Plan() {}
}
@realtime f32 clean(f32 sample) { return sample == sample ? sample : 0.0; }
@realtime void add(MemoryRange<f32> into, MemoryRange<f32> from, i64 count) {
    for (i64 i = 0; i < count && i < into.length && i < from.length; i += 1) { into[i] += from[i]; }
}
"""

# What each function shows is in its name. All of them are in one program, which is checked once.
KINDS = """
@realtime f32 aConditionBeforeACallWithADefaultValue(Plan p, i64 i) {
    Vector<Atomic<f32>> all = p.values;
    return i >= 0 && i < all.length ? all[i].get() : 0.0;
}
@realtime void aClampBetweenTheConditionAndTheIndex(Plan p, i64 i, f32 value) {
    Vector<ParameterRange> known = p.limits;
    Vector<Atomic<f32>> all = p.values;
    if (i >= 0 && i < known.length && i < all.length) {
        f32 inside = f32(known[i].clamp(f64(value)));
        all[i].set(inside);
    }
}
@realtime void aLoopThatSetsAnAtomicOfEachElement(Plan p) {
    Vector<Bus> list = p.buses;
    for (i64 i = 0; i < list.length; i += 1) { list[i].signal.gain.set(1.0); }
}
@realtime void aLoopThatCallsAMethodThatMayBeMissing(Plan p) {
    Vector<Bus> list = p.buses;
    for (i64 i = 0; i < list.length; i += 1) { list[i].stage?.reset(); }
}
@realtime void anIndexFromAnElementAfterCalls(Plan p, i64 frames) {
    Vector<Bus> list = p.buses;
    for (i64 i = list.length - 1; i >= 0; i -= 1) {
        if (i < list.length) {
            Bus at = list[i];
            f32 level = at.signal.level();
            i64 above = at.parent;
            if (level != 0.0 && above >= 0 && above < list.length) {
                Signal parent = list[above].signal;
                add(parent.samples, at.signal.samples, frames);
            }
        }
    }
}
@realtime i64 anIndexOutOfATable(Plan p, i64 slot) {
    MemoryRange<i64> table = p.places;
    if (slot < 0 || slot >= table.length) { return -1; }
    i64 place = table[slot];
    Vector<Bus> list = p.buses;
    return place >= 0 && place < list.length && list[place].parent == slot ? place : -1;
}
@realtime f32 aLoopWithTwoLimits(MemoryRange<f32> samples, i64 count) {
    f32 peak = 0.0;
    for (i64 i = 0; i < count && i < samples.length; i += 1) { peak = Math.max(peak, Math.abs(samples[i])); }
    return peak;
}
@realtime void twoRangesAcrossCalls(MemoryRange<f32> left, MemoryRange<f32> right, i64 count) {
    for (i64 i = 0; i < count; i += 1) {
        if (i < left.length && i < right.length) {
            left[i] = clean(clean(left[i]) * 0.5);
            right[i] = clean(clean(right[i]) * 0.5);
        }
    }
}
@realtime void aRingWithAMask(Plan p, Vector<MemoryRange<f32>> channels, MemoryRange<f32> ring, i64 count) {
    i64 start = p.written.get(MemoryOrder.Relaxed);
    for (i64 c = 0; c < channels.length; c += 1) {
        MemoryRange<f32> source = channels[c];
        for (i64 i = 0; i < count; i += 1) {
            i64 at = c * 8 + ((start + i) & p.mask);
            f32 sample = i < source.length ? source[i] : 0.0;
            if (at >= 0 && at < ring.length) { ring[at] = sample; }
        }
    }
    p.written.set(start + count, MemoryOrder.Release);
}
@realtime f32 aNamedPlaceBehindALength(MemoryRange<f32> samples) {
    return samples.length > THIRD ? samples[THIRD] : 0.0;
}
@realtime i64 anIndexInADivision(MemoryRange<i64> places, i64 i, i64 rate) {
    return i >= 0 && i < places.length && rate > 0 ? places[i] / rate : 0;
}
@realtime f32 unguarded(MemoryRange<f32> samples, i64 i) { return samples[i]; }
const i64 THIRD = 2;
"""


class RealtimeProofs(Case):
    def test_every_kind_is_proven(self):
        result = self.program(("Plan p = Plan();",), TYPES + KINDS, "Gallery", {}).build()
        refused = {found[1]: said for said in result.diagnostics if (found := re.search(r"E0136: '(\w+)'", said))}
        other = [said for said in result.diagnostics if said not in refused.values()]
        for name in re.findall(r"(?m)^@realtime \S+ (\w+)\(", KINDS):
            with self.subTest(name):
                self.assertEqual(name in refused, name == "unguarded", refused.get(name, other))
        self.assertEqual([], [said for said in other if "'unguarded'" not in said])


if __name__ == "__main__":
    unittest.main()
