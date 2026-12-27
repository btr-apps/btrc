"""A value that only one thread uses, and the work with it that other threads give to that thread."""

import subprocess
import unittest

from shared_tools import thread_sanitizer
from test_soundness import Programs

# A thread that does what it's given until nobody gives it anything more.
WORKER = """
import Library.Core.Concurrency.{Atomic, Mutex, Task, Thread, ThreadBound};
class Worker implements IWorkThread {
    private Mutex<Vector<IThreadWork>> waiting = Mutex<Vector<IThreadWork>>([]);
    private CondVar added = CondVar();
    private Atomic<bool> isOver = Atomic<bool>(false);
    public Worker() {}
    @send public bool give(IThreadWork work) {
        if (self.isOver.get()) { return false; }
        self.waiting.lock().value.push(work);
        self.added.wakeOne();
        return true;
    }
    @send public void run() {
        while (true) {
            Vector<IThreadWork> now = [];
            {
                MutexGuard<Vector<IThreadWork>> guard = self.waiting.lock();
                while (guard.value.isEmpty && !self.isOver.get()) { self.added.wait(guard, 1000000); }
                if (guard.value.isEmpty) { return; }
                for each in guard.value { now.push(each); }
                guard.value.clear();
            }
            for each in now { each.run(); }
        }
    }
    @send public void end() { self.isOver.set(true); }
}
class Here implements IWorkThread {
    public Here() {}
    @send public bool give(IThreadWork work) { work.run(); return true; }
}
class Numbers {
    public Vector<i64> all = [];
    private Atomic<bool> hasEnded;
    public Numbers(Atomic<bool> hasEnded) { self.hasEnded = hasEnded; }
    ~Numbers() { self.hasEnded.set(true); }
}
"""

MANY = """
Worker worker = Worker();
VoidTask thread = spawn(() => { worker.run(); });
Atomic<bool> hasEnded = Atomic<bool>(false);
{
    ThreadBound<Numbers> numbers = ThreadBound<Numbers>(worker, () => Numbers(hasEnded));
    Vector<VoidTask> all = [];
    for (i64 t = 0; t < 4; t += 1) {
        all.push(spawn(() => {
            for (i64 i = 1; i <= 500; i += 1) {
                i64 number = i;
                numbers.tell((guard) => { guard.value.all.push(number); });
                if (i % 100 == 0) { numbers.ask<i64>((guard) => guard.value.all.length); }
            }
        }));
    }
    for one in all { one.join(); }
    Console.print(numbers.ask<i64>((guard) => { i64 sum = 0; for each in guard.value.all { sum += each; } return sum; }));
}
worker.end();
thread.join();
Console.print(hasEnded.get());
"""


class ThreadBoundTests(Programs):
    def test_many_threads_give_work_and_the_value_ends_on_its_thread(self):
        self.prints(["501000", "true"], MANY, before=WORKER)

    def test_an_error_goes_to_the_one_that_asked(self):
        self.prints(["no numbers", "no value", "work with a value can't wait for other work with the same value", "the thread takes no more work"], """
            Worker worker = Worker();
            VoidTask thread = spawn(() => { worker.run(); });
            Atomic<bool> hasEnded = Atomic<bool>(false);
            ThreadBound<Numbers> numbers = ThreadBound<Numbers>(worker, () => Numbers(hasEnded));
            Function<void(Function<i64()>)> show = (ask) => {
                try { Console.print(ask()); } catch (IError error) { Console.print(error.message()); }
            };
            show(() => numbers.ask<i64>((guard) => { if (guard.value.all.isEmpty) { throw StateError("no numbers"); } return 1; }));
            ThreadBound<Numbers> none = ThreadBound<Numbers>(worker, () => { if (!hasEnded.get()) { throw StateError("no value"); } return Numbers(hasEnded); });
            show(() => none.ask<i64>((guard) => guard.value.all.length));
            ThreadBound<Numbers> here = ThreadBound<Numbers>(Here(), () => Numbers(hasEnded));
            show(() => here.ask<i64>((guard) => here.ask<i64>((inside) => inside.value.all.length)));
            worker.end();
            thread.join();
            show(() => numbers.ask<i64>((guard) => guard.value.all.length));""", before=WORKER)

    def test_a_callback_finds_the_value_in_its_place_and_only_on_its_thread(self):
        self.prints(["false", "true", "false", "false 3", "false"], """
            BoundPlace<Listener> place = BoundPlace<Listener>();
            @send Function<bool()> callback = callbackFor(place, 1);
            Console.print(callback());
            {
                ThreadBound<Listener> listener = ThreadBound<Listener>(Here(), () => Listener(place), place);
                Console.print(callback());
                Console.print(spawn(() => callback()).join());
                Console.print(listener.ask<string>((guard) => { bool inside = callback(); guard.value.hear(3); return f"{inside} {guard.value.heard.length}"; }));
            }
            Console.print(callback());""", before=WORKER + """
/// A value that makes callbacks itself, and has heard something before it's in its place.
class Listener {
    private const BoundPlace<Listener> place;
    public Vector<i64> heard = [];
    public Listener(BoundPlace<Listener> place) { self.place = place; self.hear(0); }
    public void hear(i64 number) { self.heard.push(number); }
}
@send Function<bool()> callbackFor(BoundPlace<Listener> place, i64 number) {
    return () => {
        MutexGuard<Listener>? guard = place.tryLock();
        if (guard == null) { return false; }
        guard.value.hear(number);
        return true;
    };
}
""")

    def test_realtime_code_can_not_reach_the_value(self):
        """The thread that fills the buffers of an audio device must never take the lock, or wait for somebody who has it."""
        for name, line in {"tryLock": "MutexGuard<Numbers>? guard = self.place.tryLock();", "ask": "i64 count = self.numbers.ask<i64>((guard) => 1);",
                           "tell": "self.numbers.tell((guard) => {});"}.items():
            with self.subTest(name):
                block = f"""
class Block {{
    public const BoundPlace<Numbers> place;
    public const ThreadBound<Numbers> numbers;
    public Block(BoundPlace<Numbers> place, ThreadBound<Numbers> numbers) {{ self.place = place; self.numbers = numbers; }}
    @realtime public void fill() {{ {line} }}
}}
"""
                text = self.reports_code("E0136", """
                    BoundPlace<Numbers> place = BoundPlace<Numbers>();
                    ThreadBound<Numbers> numbers = ThreadBound<Numbers>(Here(), () => Numbers(Atomic<bool>(false)), place);
                    Block(place, numbers).fill();""", before=WORKER + block)
                self.assertIn(name, text)

    def test_the_thread_sanitizer_finds_nothing(self):
        workspace = self.workspace("Gallery")
        with thread_sanitizer(self, workspace.root):
            workspace.store = workspace.root / "store"
            workspace.main(MANY, before=WORKER)
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual((ran.stdout, ran.stderr[:3000]), ("501000\ntrue\n", ""))


if __name__ == "__main__":
    unittest.main()
