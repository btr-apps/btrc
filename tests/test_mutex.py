"""Values that threads share through `Mutex`, `MutexGuard` and `CondVar`, and waits that have a limit."""

import subprocess
import sys
import unittest

from test_soundness import Programs

import real_headers
from manifests import manifest
from shared_tools import thread_sanitizer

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

    def test_the_thread_sanitizer_finds_nothing(self):
        workspace = self.workspace("Gallery")
        with thread_sanitizer(self, workspace.root):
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
        """Runs it in a page with one thread."""
        workspace = self.program((lines,), before, "Gallery", {})
        with real_headers.system("web", self) as web:
            made = workspace.build(jobs=2, target="web")
            self.assertEqual(made.diagnostics, [])
            program = web.link(made.outputs, workspace.package, "case.wasm")
            return real_headers.run_wasi(program, timeout=20)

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
            Console.print(changed.wait(guard, 0));
            Console.print(changed.wait(guard, 1000));
            VoidTask waking = spawn(() => { Clock.sleepMillis(1); changed.wakeAll(); });
            Console.print(changed.wait(guard) == I64_MAX);
            Mutex<i64> other = Mutex<i64>(0);
            MutexGuard<i64> held = other.lock();
            try { changed.wait(guard, 1000); } catch (PlatformError e) { Console.print(e.message()); }
            try { changed.wait(guard); } catch (PlatformError e) { Console.print(e.message()); }
            Console.print(n.tryLock() == null);
            n.lock();""", "import Library.Core.Time.Clock;\n")
        self.assertEqual(ran.stdout.splitlines(), [
            "5", "false", "0", "0", "true", *["CondVar.wait: this page has one thread, and it can't wait here: see Runtime.canWait"] * 2, "true"])
        self.assertNotEqual(ran.returncode, 0)
        self.assertIn("hasOtherThreads", ran.stderr)


if __name__ == "__main__":
    unittest.main()
