"""Values that threads share through `Mutex`, `MutexGuard` and `CondVar`, and waits that have a limit."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_build import ROOT
from test_soundness import Programs

from btrc import build
from manifests import manifest

STATE = """
struct Point { public i64 x = 0; public i64 y = 0; }
struct Progress { public i64 done = 0; public bool isWhole = true; }
class Tracker {
    private Mutex<Progress> progress = Mutex<Progress>(Progress());
    private CondVar changed = CondVar();
    private Vector<i64> rows = Vector<i64>();  // only with a guard of `progress`
    public Tracker(i64 count) { for (i64 i = 0; i < count; i += 1) { self.rows.push(0); } }
    @send public void add(i64 row) {
        MutexGuard<Progress> guard = self.progress.lock();
        self.rows[row] = row;
        Progress now = guard.value;
        now.done += 1;
        guard.value = now;
        self.changed.wakeAll();
    }
    @send public i64 sumOf(i64 count) {
        MutexGuard<Progress> guard = self.progress.lock();
        while (guard.value.done < count) { self.changed.wait(guard); }
        i64 sum = 0;
        for row in self.rows { sum += row; }
        return sum;
    }
}
"""
# Four threads hand numbers to four others through one place. A lost wake-up would stop the program for ever.
HANDOFF = """
struct Place { public i64 item = 0; public bool isFull = false; }
class Handoff {
    private Mutex<Place> place = Mutex<Place>(Place());
    private CondVar filled = CondVar();
    private CondVar emptied = CondVar();
    @send public void put(i64 item) {
        MutexGuard<Place> guard = self.place.lock();
        while (guard.value.isFull) { self.emptied.wait(guard); }
        Place next = guard.value;
        next.item = item;
        next.isFull = true;
        guard.value = next;
        self.filled.wakeOne();
    }
    @send public i64 take() {
        MutexGuard<Place> guard = self.place.lock();
        while (!guard.value.isFull) { self.filled.wait(guard); }
        Place now = guard.value;
        now.isFull = false;
        guard.value = now;
        self.emptied.wakeOne();
        return now.item;
    }
}
"""
STRESS = ("""
Handoff hand = Handoff();
Mutex<i64> total = Mutex<i64>(0);
Vector<VoidTask> all = [];
for (i64 t = 0; t < 4; t += 1) {
    all.push(spawn(() => { for (i64 i = 1; i <= 2000; i += 1) { hand.put(i); } }));
    all.push(spawn(() => { for (i64 i = 1; i <= 2000; i += 1) {
        i64 item = hand.take();
        MutexGuard<i64> guard = total.lock();
        guard.value += item;
    } }));
}
for one in all { one.join(); }
Console.print(total.lock().value);
""",)


class Mutexes(Programs):
    def test_a_queue_can_keep_a_mutex_of_a_list(self):
        self.prints(["7"], """
            Shared shared = Shared();
            shared.jobs.add(7);
            while (shared.group.doneCount == 0) { runNextJob(); }
            shared.jobs.close();
            Console.print(shared.values.lock().value[0]);""", before="""
import Library.Core.Concurrency.{JobQueue, Mutex};
class Shared {
    public Mutex<Vector<i64>> values;
    public JobGroup group;
    public JobQueue<i64> jobs;
    public Shared() {
        Mutex<Vector<i64>> values = Mutex<Vector<i64>>([]);
        self.values = values;
        JobGroup group = JobGroup();
        self.group = group;
        self.jobs = JobQueue<i64>(group, 1, (i64 n, RunningJob job) => {
            values.lock().value.push(n);
        });
    }
}
""", corpus="Gallery")

    def test_a_guard_unlocks_at_the_end_of_its_block_however_that_ends(self):
        self.prints(["true", "false", "7", "true", "true", "8 9"], """
            Mutex<i64> n = Mutex<i64>(7);
            { MutexGuard<i64> guard = n.lock(); Console.print(n.tryLock() == null); }
            Console.print(n.tryLock() == null);
            try { MutexGuard<i64> guard = n.lock(); throw StateError("early"); } catch (StateError e) {}
            Console.print(n.lock().value);
            Console.print(early(n) == 7 && n.tryLock() != null);
            MutexGuard<i64> held = n.lock();
            held.value += 1;
            held.unlock();
            Console.print(n.tryLock() != null);
            Mutex<Point> p = Mutex<Point>(Point());
            { MutexGuard<Point> guard = p.lock(); Point now = guard.value; now.x = 8; now.y = 9; guard.value = now; }
            Point seen = p.lock().value;
            Console.print(f"{seen.x} {seen.y}");""",
                    before=STATE + "i64 early(Mutex<i64> n) { MutexGuard<i64> guard = n.lock(); return guard.value; }")

    def test_threads_take_turns(self):
        self.prints(["160000", "499500"], """
            Mutex<i64> total = Mutex<i64>(0);
            Vector<VoidTask> all = [];
            for (i64 t = 0; t < 8; t += 1) {
                all.push(spawn(() => { for (i64 i = 0; i < 20000; i += 1) {
                    MutexGuard<i64> guard = total.lock();
                    guard.value += 1;
                } }));
            }
            for one in all { one.join(); }
            Console.print(total.lock().value);
            Tracker tracker = Tracker(1000);
            Task<i64> sum = spawn(() => tracker.sumOf(1000));
            for (i64 t = 0; t < 4; t += 1) {
                i64 first = t;
                all.push(spawn(() => { for (i64 i = first; i < 1000; i += 4) { tracker.add(i); } }));
            }
            Console.print(sum.join());
            for one in all { one.join(); }""", before=STATE)

    def test_a_guard_gives_nothing_once_it_has_unlocked_or_on_another_thread(self):
        self.prints(["this guard has unlocked its mutex"] * 3 + ["this guard belongs to another thread"] * 2, """
            Mutex<i64> n = Mutex<i64>(7);
            CondVar changed = CondVar();
            MutexGuard<i64> guard = n.lock();
            MutexGuard<i64> copy = guard;
            guard.unlock();
            try { copy.value = 3; } catch (StateError e) { Console.print(e.message()); }
            try { copy.unlock(); } catch (StateError e) { Console.print(e.message()); }
            try { changed.wait(copy); } catch (StateError e) { Console.print(e.message()); }
            MutexGuard<i64> mine = n.lock();
            try { spawn(() => mine.value).join(); } catch (StateError e) { Console.print(e.message()); }
            try { spawn(() => { mine.unlock(); }).join(); } catch (StateError e) { Console.print(e.message()); }""")

    def test_a_lock_allocates_only_its_guard(self):
        self.prints(["1", "0"], """
            Mutex<i64> n = Mutex<i64>(0);
            i64 before = Runtime.allocationCount();
            { MutexGuard<i64> guard = n.lock(); guard.value += 1; }
            i64 made = Runtime.allocationCount() - before;
            Console.print(made);
            MutexGuard<i64> guard = n.lock();
            CondVar changed = CondVar();
            before = Runtime.allocationCount();
            changed.wait(guard, 1000);
            changed.wakeAll();
            n.tryLock();
            made = Runtime.allocationCount() - before;
            Console.print(made);""")

# How many of 90 waits end before their limit.
EARLY = """
i64 countEarly() {
    MutexGuard<bool> guard = Mutex<bool>(false).lock();
    CondVar never = CondVar();
    i64 early = 0;
    for (i64 limit = 100000; limit <= 10000000; limit *= 10) {
        for (i64 i = 0; i < 30; i += 1) {
            i64 start = Clock.monotonicNanos();
            i64 left = never.wait(guard, limit);
            if (left == 0 && Clock.monotonicNanos() - start < limit) { early += 1; }
        }
    }
    return early;
}
"""


class Waits(Programs):
    def program(self, lines, before, corpus, modules):
        workspace = super().program(lines, before, corpus, modules)
        if "Library.System" in before:  # it comes with the library's own Core
            for each in workspace.package.iterdir():
                if each.name != "Program.btrc":
                    each.unlink()
            package = manifest("Gallery", "Library.Core", "Library.System")
            (workspace.package / "btrc.toml").write_text(package)
        return workspace

    def test_a_wait_ends_at_its_limit_or_with_the_time_that_is_left(self):
        self.prints(["0", "true", "0", "0", "true", "false", "true", "5"], """
            Mutex<bool> isReady = Mutex<bool>(false);
            CondVar changed = CondVar();
            i64 start = Clock.monotonicNanos();
            {
                MutexGuard<bool> guard = isReady.lock();
                Console.print(changed.wait(guard, 30000000));
                i64 took = Clock.monotonicNanos() - start;
                Console.print(took >= 30000000);
                Console.print(changed.wait(guard, 0));
                Console.print(changed.wait(guard, -5));
            }
            VoidTask setting = spawn(() => { isReady.lock().value = true; changed.wakeOne(); });
            {
                MutexGuard<bool> guard = isReady.lock();
                i64 left = 60000000000;
                while (!guard.value && left > 0) { left = changed.wait(guard, left); }
                Console.print(guard.value && left > 0 && left <= 60000000000);
            }
            Task<i64> late = spawn(() => { Clock.sleepMillis(300); return 5; });
            Console.print(late.waitFor(1000000));
            Console.print(late.waitFor(60000000000));
            Console.print(late.join());""", before="import Library.Core.Time.Clock;\n")

    def test_the_time_that_is_left_is_what_is_left_once_the_mutex_is_locked_again(self):
        # Whoever wakes the thread holds the mutex until the limit has passed.
        self.prints(["0"], """
            Mutex<bool> isReady = Mutex<bool>(false);
            CondVar changed = CondVar();
            MutexGuard<bool> guard = isReady.lock();
            VoidTask holding = spawn(() => {
                Clock.sleepMillis(20);
                MutexGuard<bool> held = isReady.lock();
                changed.wakeOne();
                Clock.sleepMillis(300);
            });
            Console.print(changed.wait(guard, 200000000));""", before="import Library.Core.Time.Clock;\n")

    def test_no_wait_ends_before_its_limit(self):
        self.prints(["0"], "Console.print(countEarly());", before="import Library.Core.Time.Clock;\n" + EARLY)

    def test_no_wake_up_is_lost(self):
        self.prints(["8004000"], *STRESS, before=HANDOFF)

    @unittest.skipUnless(sys.platform == "darwin", "only Apple's systems have two kinds of waits")
    def test_an_apple_system_without_the_public_call_wakes_threads_at_once(self):
        clock = "import Library.Core.Time.Clock;\n"
        workspace = self.program((), clock, "Gallery", {})
        runtime = workspace.own_language() / "targets" / "c" / "runtime.btrd"
        text = runtime.read_text()
        self.assertEqual(2, text.count("macOS 14.4, iOS 17.4"))
        runtime.write_text(text.replace("macOS 14.4, iOS 17.4", "macOS 99.0, iOS 99.0"))
        workspace.main(*STRESS, """
            Mutex<bool> isReady = Mutex<bool>(false);
            CondVar changed = CondVar();
            MutexGuard<bool> guard = isReady.lock();
            Console.print(changed.wait(guard, 30000000));
            Console.print(countEarly());""", before=clock + HANDOFF + EARLY)
        result = workspace.build(jobs=4)
        self.assertEqual(["8004000", "0", "0"], workspace.output(result))

    def test_a_thread_that_waits_uses_no_processor(self):
        self.prints(["true"], """
            Mutex<bool> isReady = Mutex<bool>(false);
            CondVar changed = CondVar();
            Vector<VoidTask> all = [];
            MutexGuard<bool> guard = isReady.lock();
            for (i64 t = 0; t < 8; t += 1) { all.push(spawn(() => { isReady.lock().value; })); }
            for (i64 t = 0; t < 8; t += 1) { all.push(spawn(() => {
                MutexGuard<bool> own = Mutex<bool>(false).lock();
                changed.wait(own, 400000000);
            })); }
            Clock.sleepMillis(100);
            ProcessSnapshot before = ProcessMetrics.sample();
            Clock.sleepMillis(200);
            ProcessSnapshot after = ProcessMetrics.sample();
            guard.unlock();
            for one in all { one.join(); }
            Console.print(after.cpuNanos - before.cpuNanos < 50000000);""",
                    before="import Library.Core.Time.Clock;\nimport Library.System.ProcessMetrics;\n")

    def test_a_task_can_let_go_of_itself(self):
        self.prints(["true", "ended"], """
            Atomic<bool> isOver = Atomic<bool>(false);
            { Keeper keeper = Keeper(); keeper.keep(spawn(() => { keeper.drop(); isOver.set(true); })); }
            while (!isOver.get()) {}
            Console.print(isOver.get());
            Task<i64> none = spawn(() => 3);
            none.join();
            Console.print("ended");""", before="""
            class Keeper {
                private Mutex<bool> isKept = Mutex<bool>(false);
                private VoidTask? task = null;
                @send public void keep(VoidTask task) {
                    MutexGuard<bool> guard = self.isKept.lock();
                    self.task = task;
                    guard.value = true;
                }
                @send public void drop() { while (!self.isKept.lock().value) {} self.task = null; }
            }""")

    def test_the_thread_sanitizer_finds_nothing(self):
        workspace = self.workspace("Gallery")
        checked, trial = workspace.root / "checked-cc", workspace.root / "trial"
        checked.write_text('#!/bin/sh\nexec cc -fsanitize=thread "$@"\n')
        checked.chmod(0o755)
        tried = subprocess.run([str(checked), "-x", "c", "-", "-o", str(trial)], text=True, capture_output=True,
                               input="int main(void) { return 0; }\n")
        if tried.returncode or subprocess.run([str(trial)], capture_output=True).returncode:
            self.skipTest("a program with ThreadSanitizer does not build or run here")
        with mock.patch.dict(os.environ, BTRC_CC=str(checked)):
            workspace.store = workspace.root / "store"
            workspace.main(*STRESS, """
                for (i64 i = 0; i < 50; i += 1) {  // a guard on a thread that it doesn't belong to
                    Mutex<i64> one = Mutex<i64>(0);
                    MutexGuard<i64> mine = one.lock();
                    VoidTask other = spawn(() => { try { mine.value = 3; } catch (StateError e) {} });
                    mine.unlock();
                    other.join();
                }""", before=HANDOFF)
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=120)
        self.assertEqual((ran.stdout, ran.stderr[:3000]), ("8004000\n", ""))

    def web(self, lines, before=""):
        """Runs a program that was made for the web with the C compiler of this system, on one thread as there."""
        program = self.program((lines,), before, "Gallery", {})
        made = build.build(str(program.package), str(self.store), 2, target="web")
        self.assertEqual(made.diagnostics, [])
        exe = Path(program.package) / "web"
        subprocess.run(["cc", "-std=c11", "-pedantic-errors", "-w", *made.outputs, "-lm", "-o", str(exe)], check=True)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=20)

    def test_objects_end_in_a_task_that_runs_where_it_is_started(self):
        ran = self.web("""
            Atomic<i64> ended = Atomic<i64>(0);
            Task<i64> making = spawn(() => {
                for (i64 i = 0; i < 10; i += 1) { Part a = Part(ended); Part b = Part(ended); a.other = b; b.first = a; }
                return ended.get();
            });
            Console.print(making.join());""", """
            class Part {
                Atomic<i64> ended;
                public Part? other = null;
                @weak public Part? first = null;
                public Part(Atomic<i64> ended) { self.ended = ended; }
                ~Part() { self.ended.add(1); }
            }""")
        self.assertEqual((ran.stdout, ran.stderr), ("20\n", ""))

    def test_a_system_without_threads_says_so(self):
        ran = self.web("""
            Task<i64> four = spawn(() => 4);
            Mutex<i64> n = Mutex<i64>(four.join());
            { MutexGuard<i64> guard = n.lock(); guard.value += 1; }
            Console.print(n.lock().value);
            Console.print(Runtime.hasThreads());
            MutexGuard<i64> guard = n.lock();
            CondVar changed = CondVar();
            Console.print(changed.wait(guard, 1000));
            try { changed.wait(guard); } catch (StateError e) { Console.print(e.message()); }
            Console.print(n.tryLock() == null);
            n.lock();""")
        self.assertEqual(ran.stdout.splitlines(), [
            "5", "false", "0", "CondVar.wait is unsupported here: the system has no other thread that could end it",
            "true"])
        self.assertNotEqual(ran.returncode, 0)
        self.assertIn("hasOtherThreads", ran.stderr)


if __name__ == "__main__":
    unittest.main()
