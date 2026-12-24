"""The threads that run `parallel for`: the deque they steal from, who takes part, how a loop ends, and what it costs."""

import os
import subprocess
import unittest
from unittest import mock

from test_soundness import Programs
from manifests import manifest

# A module that a test puts into its own copy of Core, because the deque and the seats aren't public.
PROBE = """
import Library.Core.Concurrency.Atomic;
import Library.Core.Memory.Memory;
import Library.Core.Concurrency.LineCells;
import Library.Core.Concurrency.WorkDeque;
import Library.Core.Memory.Storage;
import Library.Core.String;
import Library.Core.Concurrency.Task;
import Library.Core.Vector;

public class Probe {
    /// The seat of the calling thread in the pool, or -1.
    @send public static i64 seat() { return Memory.read(Memory.own<i64>(OWN_SEAT), 0) - 1; }

    static string show(WorkPiece? piece) { return piece == null ? "none" : f"{piece.loop}:{piece.first}-{piece.end}"; }

    public static Vector<string> order() {
        Storage<AtomicCell<i64>> words = Storage.zeroed<AtomicCell<i64>>(WorkDeque.words(4));
        WorkDeque deque = WorkDeque(words.start, 4);
        Vector<string> seen = [Probe.show(deque.pop()), Probe.show(deque.steal())];
        for (i64 i = 0; i < 5; i += 1) { seen.push(f"{deque.push(WorkPiece(i / 2, i, i + 1))}"); }
        seen.push(Probe.show(deque.steal(1)));
        seen.push(Probe.show(deque.steal(0)));
        seen.push(Probe.show(deque.pop()));
        seen.push(f"{deque.push(WorkPiece(7, 8, 9))}");
        for (i64 i = 0; i < 4; i += 1) { seen.push(Probe.show(i % 2 == 0 ? deque.steal() : deque.pop())); }
        seen.push(f"{deque.isEmpty}");
        return seen;
    }

    /// One thread puts `count` pieces into a small deque and takes some out again, and others steal. Returns how many
    /// pieces didn't come out exactly once and whole, and how many were stolen.
    public static (i64, i64) race(i64 count, i64 thieves) {
        Storage<AtomicCell<i64>> words = Storage.zeroed<AtomicCell<i64>>(WorkDeque.words(8));
        Storage<AtomicCell<i64>> seen = Storage.zeroed<AtomicCell<i64>>(count);
        Atomic<i64> stolen = Atomic<i64>(0);
        Atomic<bool> isOver = Atomic<bool>(false);
        Vector<VoidTask> all = [];
        for (i64 t = 0; t < thieves; t += 1) {
            all.push(spawn(() => {
                while (true) {
                    bool wasOver = isOver.get();
                    WorkPiece? piece = WorkDeque(words.start, 8).steal();
                    if (piece != null) {
                        stolen.add(1);
                        Probe.mark(seen, piece);
                    } else if (wasOver) {
                        return;
                    }
                }
            }));
        }
        WorkDeque deque = WorkDeque(words.start, 8);
        for (i64 i = 0; i < count; i += 1) {
            while (!deque.push(WorkPiece(i, i * 2, i * 3))) { Probe.take(seen, deque); }
            if (i % 3 != 0) { Probe.take(seen, deque); }
        }
        isOver.set(true);
        while (!deque.isEmpty) { Probe.take(seen, deque); }
        for one in all { one.join(); }
        i64 wrong = 0;
        for (i64 i = 0; i < count; i += 1) {
            if (Memory.atomicLoad(Memory.read(seen.start, i), i32(MemoryOrder.Relaxed)) != 1) { wrong += 1; }
        }
        return (wrong, stolen.get());
    }

    static void take(Storage<AtomicCell<i64>> seen, WorkDeque deque) {
        WorkPiece? piece = deque.pop();
        if (piece != null) { Probe.mark(seen, piece); }
    }

    /// Two halves of different pieces would give other numbers than these.
    @send static void mark(Storage<AtomicCell<i64>> seen, WorkPiece piece) {
        bool isWhole = piece.first == piece.loop * 2 && piece.end == piece.loop * 3;
        Memory.atomicFetchAdd(Memory.read(seen.start, piece.loop), isWhole ? 1 : 1000, i32(MemoryOrder.Relaxed));
    }
}
"""

HELPERS = """
import Library.Core.Probe;

class Bad extends Error { public Bad(string text) { super(text); } }

Vector<i64> numbers(i64 count) {
    Vector<i64> all = Vector<i64>(count);
    for (i64 i = 0; i < count; i += 1) { all.push(i); }
    return all;
}

/// A place where threads wait until `count` of them have come.
class Meeting {
    private Mutex<i64> missing;
    private CondVar changed = CondVar();
    public Meeting(i64 count) { self.missing = Mutex<i64>(count); }
    @send public bool come() {
        MutexGuard<i64> guard = self.missing.lock();
        guard.value -= 1;
        if (guard.value == 0) { self.changed.wakeAll(); }
        i64 left = 60000000000;
        while (guard.value > 0 && left > 0) { left = self.changed.wait(guard, left); }
        return guard.value <= 0;
    }
}
"""

# Loops one after the other, inside each other, and from more tasks than there are seats, with objects in every item.
LOOPS = """
class Link { public Link? next = null; public i64 at; public Link(i64 at) { self.at = at; } }
@send i64 ring(i64 at) {
    Link one = Link(at);
    Link two = Link(at);
    one.next = two;
    two.next = one;
    return two.at;
}
class Leaf { public i64 at; public Leaf(i64 at) { self.at = at; } }
@send i64 leaf(i64 at) {
    Leaf one = Leaf(at);
    Leaf two = one;
    return two.at;
}
i64 loops(i64 rounds) {
    Atomic<i64> sum = Atomic<i64>(0);
    for (i64 round = 0; round < rounds; round += 1) {
        parallel for x in numbers(round * 7) { sum.add(ring(1)); }
        // The pool's threads are on their way to sleep while this thread makes cycles and collects them.
        for (i64 i = 0; i < 50; i += 1) { ring(i); }
        Runtime.collectCycles();
    }
    parallel for x in numbers(40) {
        parallel for y in numbers(30) { parallel for z in numbers(5) { sum.add(ring(1)); } }
    }
    Vector<VoidTask> all = [];
    for (i64 t = 0; t < Runtime.cpuCount() * 2 + 3; t += 1) {
        all.push(spawn(() => { for (i64 i = 0; i < 5; i += 1) { parallel for x in numbers(100) { sum.add(ring(1)); } } }));
    }
    for one in all { one.join(); }
    return sum.get() - all.length * 500 - 6000 - 7 * rounds * (rounds - 1) / 2;
}
"""


class Pools(Programs):
    def program(self, lines, before, corpus, modules):
        if "Library.System" in before:  # it comes with the library's own Core
            workspace = super().program(lines, before + HELPERS.replace("import Library.Core.Probe;", ""), corpus, modules)
            for each in workspace.package.iterdir():
                if each.name != "Program.btrc":
                    each.unlink()
            package = manifest("Gallery", "Library.Core", "Library.System")
            (workspace.package / "btrc.toml").write_text(package)
            return workspace
        workspace = super().program(lines, HELPERS + before, corpus, modules)
        (workspace.root / "Core" / "Probe.btrc").write_text(PROBE)
        return workspace

    def test_the_owner_takes_the_newest_piece_and_a_thief_the_oldest(self):
        self.prints(["none none true true true true false none 0:0-1 1:3-4 true 0:1-2 7:8-9 1:2-3 none true"], """
            string all = "";
            for each in Probe.order() { all = all.isEmpty ? each : f"{all} {each}"; }
            Console.print(all);""")

    def test_every_piece_is_taken_once_and_whole(self):
        self.prints(["0", "true"], """
            var (wrong, stolen) = Probe.race(300000, 7);
            Console.print(wrong);
            Console.print(stolen > 0);""")

    def test_every_item_is_done_once(self):
        self.prints(["0", "0"], """
            i64 wrong = 0;
            for (i64 count = 0; count < 300; count += 1) {
                Vector<Atomic<i64>> seen = [];
                for (i64 i = 0; i < count; i += 1) { seen.push(Atomic<i64>(0)); }
                parallel for one in seen { one.add(1); }
                for one in seen { if (one.get() != 1) { wrong += 1; } }
            }
            Console.print(wrong);
            Console.print(loops(30));""", before=LOOPS)

    def test_every_processor_has_a_thread_that_takes_part(self):
        # Each item waits for all others, so each one needs a thread of its own at the same time.
        self.prints(["0", "0", "true"], """
            i64 count = Runtime.cpuCount();
            i64 late = 0;
            i64 wrong = 0;
            for (i64 round = 0; round < 200; round += 1) {
                Meeting all = Meeting(count);
                Vector<Atomic<i64>> done = [];
                for (i64 i = 0; i < count * 2; i += 1) { done.push(Atomic<i64>(0)); }
                Atomic<i64> missed = Atomic<i64>(0);
                parallel for x in numbers(count) {
                    if (!all.come()) { missed.add(1); }
                    done[Probe.seat()].add(1);
                }
                late += missed.get();
                for one in done { if (one.get() > 1) { wrong += 1; } }
                if (late > 0) { break; }
            }
            Console.print(late);
            Console.print(wrong);
            Console.print(Probe.seat() == -1);""")

    def test_an_item_may_hold_a_mutex_around_a_loop(self):
        self.prints(["1280000"], """
            Mutex<i64> total = Mutex<i64>(0);
            for (i64 round = 0; round < 200; round += 1) {
                parallel for x in numbers(64) {
                    MutexGuard<i64> guard = total.lock();
                    Atomic<i64> sum = Atomic<i64>(0);
                    parallel for y in numbers(100) { sum.add(1); }
                    guard.value += sum.get();
                }
            }
            Console.print(total.lock().value);""")

    def test_the_first_item_with_an_error_ends_the_loop_with_it(self):
        self.prints(["0", "0"], """
            i64 wrong = 0;
            i64 missing = 0;
            for (i64 round = 0; round < 300; round += 1) {
                Vector<Atomic<bool>> done = [];
                for (i64 i = 0; i < 1000; i += 1) { done.push(Atomic<bool>(false)); }
                string found = "";
                i64 last = round;
                try {
                    parallel for x in numbers(1000) {
                        if (x % 100 == 37 && x > last) { throw Bad(f"{x}"); }
                        done[x].set(true);
                    }
                } catch (Bad e) { found = e.message(); }
                i64 first = 37;
                while (first <= round) { first += 100; }
                if (found != f"{first}") { wrong += 1; }
                for (i64 i = 0; i < first; i += 1) { if (!done[i].get()) { missing += 1; } }
            }
            Console.print(wrong);
            Console.print(missing);""")

    def test_no_piece_allocates(self):
        # The first and the last loop give each thread one item, which reads how much that thread has allocated.
        self.prints(["0", "true"], """
            i64 count = Runtime.cpuCount();
            Vector<Atomic<i64>> made = [];
            for (i64 i = 0; i < count * 2; i += 1) { made.push(Atomic<i64>(0)); }
            Vector<i64> few = numbers(1000);
            Vector<i64> many = numbers(100000);
            Atomic<i64> sum = Atomic<i64>(0);
            parallel for x in few { sum.add(x); }
            Meeting before = Meeting(count);
            parallel for x in numbers(count) { before.come(); made[Probe.seat()].sub(Runtime.allocationCount()); }
            i64 start = Runtime.allocationCount();
            parallel for x in few { sum.add(x); }
            i64 forFew = Runtime.allocationCount() - start;
            start = Runtime.allocationCount();
            parallel for x in many { sum.add(x); }
            i64 forMany = Runtime.allocationCount() - start;
            Meeting after = Meeting(count);
            parallel for x in numbers(count) { made[Probe.seat()].add(Runtime.allocationCount()); after.come(); }
            i64 inHelpers = 0;
            for (i64 seat = 0; seat < count - 1; seat += 1) { inHelpers += made[seat].get(); }
            Console.print(inHelpers);
            Console.print(forFew == forMany && forFew <= 4);""")

    def test_threads_without_work_use_no_processor(self):
        self.prints(["true"], """
            Atomic<i64> sum = Atomic<i64>(0);
            parallel for x in numbers(100000) { sum.add(1); }
            Clock.sleepMillis(200);
            ProcessSnapshot before = ProcessMetrics.sample();
            Clock.sleepMillis(300);
            ProcessSnapshot after = ProcessMetrics.sample();
            Console.print(after.cpuNanos - before.cpuNanos < 20000000);""",
                    before="import Library.Core.Time.Clock;\nimport Library.System.ProcessMetrics;\n")

    def test_the_thread_sanitizer_finds_nothing(self):
        # The collector has one lock for all objects that can be in a cycle, and threads spin on it. With so many threads
        # the sanitizer keeps the one that has it from giving it back. So the loops make objects that can't be in a cycle.
        workspace = self.program(("""
            var (wrong, stolen) = Probe.race(30000, 7);
            Console.print(wrong);
            Console.print(loops(20));""",), LOOPS.replace("sum.add(ring(1))", "sum.add(leaf(1))"), "Gallery", {})
        checked, trial = workspace.root / "checked-cc", workspace.root / "trial"
        checked.write_text('#!/bin/sh\nexec "${CC_BELOW:-cc}" -fsanitize=thread "$@"\n')
        checked.chmod(0o755)
        tried = subprocess.run([str(checked), "-x", "c", "-", "-o", str(trial)], text=True, capture_output=True,
                               input="int main(void) { return 0; }\n")
        if tried.returncode or subprocess.run([str(trial)], capture_output=True).returncode:
            self.skipTest("a program with ThreadSanitizer does not build or run here")
        with mock.patch.dict(os.environ, BTRC_CC=str(checked)):
            workspace.store = workspace.root / "store"
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=300)
        self.assertEqual((ran.stdout, ran.stderr[:3000]), ("0\n0\n", ""))


if __name__ == "__main__":
    unittest.main()
