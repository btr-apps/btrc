"""Tests for Step 11 concurrency: `@when` constrained generic methods, `Atomic<T>`, `MemoryOrder`,
`Thread.cpuCount`, `Task<T>`, `VoidTask`, `spawn(...)`, `parallel for`, and `@send`/`sharedMut`.
"""

import unittest

from test_language import Case


class Concurrency(Case):
    """End-to-end compile, run, and negative safety tests for concurrency and atomics."""

    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code: str, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str) -> str:
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        return "\n".join(result.diagnostics)

    def test_spawn_value_and_void_tasks(self):
        before = """
        i64 fib(i64 n) {
            if (n <= 1) { return n; }
            return fib(n - 1) + fib(n - 2);
        }
        i64 compute42() { return 42; }
        class Job {
            public i64 base;
            public Job(i64 base) { self.base = base; }
            @send public i64 run() { return self.base * 3; }
        }
        class Boxed {
            public string tag;
            public Boxed(string tag) { self.tag = tag; }
        }
        """
        self.prints(
            ["55", "55", "1", "42", "21", "hello", "lit:99", "cpus:ok"],
            "var worker = spawn(() => fib(10));",
            "i64 answer = worker.join();",
            'Console.print(f"{answer}");',
            'Console.print(f"{worker.join()}");',
            "var done = Atomic<i64>(0);",
            "var bg = spawn(() => { done.add(1); });",
            "bg.join();",
            'Console.print(f"{done.get()}");',
            "var t1 = spawn(compute42);",
            'Console.print(f"{t1.join()}");',
            "var job = Job(7);",
            "var t2 = spawn(job.run);",
            'Console.print(f"{t2.join()}");',
            'var t3 = spawn(() => Boxed("hello"));',
            "Console.print(t3.join().tag);",
            "Task<i64> t4 = spawn(() => 99);",
            'Console.print(f"lit:{t4.join()}");',
            "var dropped = spawn(() => fib(12));",
            "var droppedVoid = spawn(() => { done.add(10); });",
            'Console.print(Thread.cpuCount() >= 1 ? "cpus:ok" : "cpus:bad");',
            before=before,
        )

    def test_task_and_parallel_error_propagation(self):
        before = """
        class WorkerError implements IError {
            public string detail;
            public WorkerError(string detail) { self.detail = detail; }
            @send public string message() { return self.detail; }
        }
        i64 failInt() {
            throw WorkerError("bad-worker");
        }
        void failVoid() {
            throw WorkerError("bad-void");
        }
        """
        self.prints(
            ["caught:bad-worker", "void:bad-void", "par:bad-item"],
            "var t = spawn(() => failInt());",
            "try {",
            "    i64 x = t.join();",
            '    Console.print(f"unexpected:{x}");',
            "} catch (WorkerError e) {",
            '    Console.print(f"caught:{e.message()}");',
            "}",
            "var v = spawn(() => { failVoid(); });",
            "try {",
            "    v.join();",
            "} catch (WorkerError e) {",
            '    Console.print(f"void:{e.message()}");',
            "}",
            "Vector<i64> xs = [1, 2, 3, 4, 5, 6, 7, 8];",
            "try {",
            "    parallel for x in xs {",
            '        if (x == 5) { throw WorkerError("bad-item"); }',
            "    }",
            "} catch (WorkerError e) {",
            '    Console.print(f"par:{e.message()}");',
            "}",
            before=before,
        )

    def test_atomic_operations_and_contention(self):
        before = """
        @realtime i64 rtBump(Atomic<i64> a) {
            i64 prev = a.add(2, MemoryOrder.Relaxed);
            a.sub(1);
            a.trySet(999, 1000, MemoryOrder.SequentiallyConsistent);
            return prev + a.get();
        }
        """
        self.prints(
            ["true", "false", "true", "7", "3.5", "4000", "2000", "rt:1"],
            "var wakeNeeded = Atomic<bool>(false);",
            'Console.print(f"{wakeNeeded.trySet(false, true)}");',
            'Console.print(f"{wakeNeeded.trySet(false, true)}");',
            'Console.print(f"{wakeNeeded.get()}");',
            "var wake = Atomic<u32>(4);",
            "u32 updated = wake.update((u32 current) => 3 | (current & 4));",
            'Console.print(f"{updated}");',
            "var gain = Atomic<f64>(1.5);",
            "gain.update((f64 g) => g + 2.0);",
            'Console.print(f"{gain.get()}");',
            "var total = Atomic<i64>(0);",
            "var w1 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.add(1); } });",
            "var w2 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.add(1); } });",
            "var w3 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.add(1); } });",
            "var w4 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.add(1); } });",
            "var s1 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.sub(1); } });",
            "var s2 = spawn(() => { for (i64 i = 0; i < 2000; i += 1) { total.sub(1); } });",
            "w1.join(); w2.join(); w3.join(); w4.join(); s1.join(); s2.join();",
            'Console.print(f"{total.get()}");',
            "var cas = Atomic<i64>(0);",
            "var c1 = spawn(() => { for (i64 i = 0; i < 500; i += 1) { cas.update((i64 v) => v + 1); } });",
            "var c2 = spawn(() => { for (i64 i = 0; i < 500; i += 1) { cas.update((i64 v) => v + 1); } });",
            "var c3 = spawn(() => { for (i64 i = 0; i < 500; i += 1) { cas.update((i64 v) => v + 1); } });",
            "var c4 = spawn(() => { for (i64 i = 0; i < 500; i += 1) { cas.update((i64 v) => v + 1); } });",
            "c1.join(); c2.join(); c3.join(); c4.join();",
            'Console.print(f"{cas.get()}");',
            "var rt = Atomic<i64>(0);",
            'Console.print(f"rt:{rtBump(rt)}");',
            before=before,
        )

    def test_an_atomic_array_has_an_atomic_at_each_place(self):
        self.prints(
            ["8 -1 -1", "1000 1000", "true false 7", "true", "1.5 0", "9 false", "0", "1001"],
            "var counts = AtomicArray<i64>(8, -1);",
            'Console.print(f"{counts.length} {counts.get(0)} {counts.get(7)}");',
            "Parallel.forRange(0, 8008, (i64 i) => { counts.add(i % 8, 1, MemoryOrder.Relaxed); });",
            'Console.print(f"{counts.get(0)} {counts.get(7)}");',
            'Console.print(f"{counts.trySet(3, 1000, 7)} {counts.trySet(3, 1000, 8)} {counts.get(3)}");',
            "bool isRefused = false;",
            "for at in [i64(-1), 8, I64_MAX, I64_MIN] { try { counts.set(at, 1); isRefused = false; break; } catch (IndexError wrong) { isRefused = true; } }",
            "Console.print(isRefused);",
            "var gains = AtomicArray<f64>(2, 0.0);",
            "gains.set(0, 1.5);",
            'Console.print(f"{gains.get(0)} {gains.get(1)}");',
            "var small = AtomicArray<u8>(300, 9);",
            "small.set(1, 0);",
            'Console.print(f"{small.get(299)} {AtomicArray<bool>(1, false).get(0)}");',
            "Console.print(AtomicArray<i32>(0, 5).length);",
            "addOne(counts);",
            "Console.print(counts.get(0));",
            before="""
            @realtime @noThrow void addOne(AtomicArray<i64> counts) {
                for (i64 i = 0; i < counts.length; i += 1) { counts.add(i, 1); }
            }
            """,
        )
        self.reports_code("E0103", "var gains = AtomicArray<f64>(1, 0.0);", "gains.add(0, 1.0);")

    def test_parallel_for_contextual_names_and_weak_rc_stress(self):
        before = """
        class Item {
            public i64 id;
            public Item(i64 id) { self.id = id; }
        }
        class Holder {
            @weak public Item? ref = null;
            public Holder(Item target) { self.ref = target; }
        }
        """
        self.prints(
            ["count:200", "sum:20100", "empty:0", "one:7", "names:15", "stress:ok"],
            "Vector<i64> nums = Vector<i64>(200);",
            "for (i64 i = 1; i <= 200; i += 1) { nums.push(i); }",
            "var done = Atomic<i64>(0);",
            "var sum = Atomic<i64>(0);",
            "parallel for x in nums { done.add(1); sum.add(x); }",
            'Console.print(f"count:{done.get()}");',
            'Console.print(f"sum:{sum.get()}");',
            "Vector<i64> empty = [];",
            "var eCount = Atomic<i64>(0);",
            "parallel for x in empty { eCount.add(1); }",
            'Console.print(f"empty:{eCount.get()}");',
            "Vector<i64> one = [7];",
            "var oSum = Atomic<i64>(0);",
            "parallel for x in one { oSum.add(x); }",
            'Console.print(f"one:{oSum.get()}");',
            "i64 parallel = 7;",
            "i64 spawn = 8;",
            'Console.print(f"names:{parallel + spawn}");',
            "Item? live = Item(42);",
            "var holder = Holder(live);",
            "var saw = Atomic<i64>(0);",
            "var t1 = spawn(() => {",
            "    for (i64 i = 0; i < 400; i += 1) {",
            "        Item? got = holder.ref;",
            "        if (got != null && got.id == 42) { saw.add(1); }",
            "    }",
            "});",
            "var t2 = spawn(() => {",
            "    for (i64 i = 0; i < 400; i += 1) {",
            "        Item? got = holder.ref;",
            "        if (got != null && got.id == 42) { saw.add(1); }",
            "    }",
            "});",
            "live = null;",
            "t1.join(); t2.join();",
            'Console.print(holder.ref == null && saw.get() >= 0 ? "stress:ok" : "stress:bad");',
            before=before,
        )

    def test_constrained_generic_methods_and_misuse(self):
        before = """
        class Holder<T> {
            public T value;
            public Holder(T value) { self.value = value; }
            @when(T : integer) public T doubled() { return self.value + self.value; }
        }
        """
        self.prints(
            ["14"],
            "var h = Holder<i64>(7);",
            'Console.print(f"{h.doubled()}");',
            before=before,
        )
        self.reports_code("E0103", "var a = Atomic<bool>(false);", "a.add(true);")
        self.reports_code("E0103", "var a = Atomic<f64>(1.0);", "a.sub(1.0);")
        self.reports_code("E0103", "var a = Atomic<bool>(false);", "var fn = a.add;")
        self.reports_code("E0103", 'var h = Holder<string>("hi");', "h.doubled();", before=before)
        self.reports_code("E0122", before="""
        class Bad<T> {
            @when(U : integer) public void f() {}
        }
        """)
        self.reports_code("E0122", before="""
        class Bad<T> {
            @when(T : integer) public i64 x = 0;
        }
        """)

    def test_concurrency_effects_and_send_safety(self):
        self.reports_code("E0136", before="@realtime void bad() { i64 x = 1; var w = spawn(() => x); w.join(); }")
        self.reports_code("E0136", before="@ui void bad() { i64 x = 1; var w = spawn(() => x); }")
        self.reports_code("E0136", before="@ui void bad(Task<i64> t) { i64 x = t.join(); }")
        self.reports_code("E0136", before="@realtime void bad(Vector<i64> xs) { parallel for x in xs { } }")
        self.reports_code("E0136", before="@ui void bad(Vector<i64> xs) { parallel for x in xs { } }")
        self.reports_code("E0136", "i64 sum = 0;", "var w = spawn(() => { sum += 1; return sum; });", "w.join();")
        self.reports_code("E0136", "i64 sum = 0;", "var w = spawn(() => sum);", "sum = 5;", "w.join();")
        self.reports_code("E0136", "i64 sum = 0;", "Vector<i64> xs = [1, 2];",
                          "parallel for x in xs { sum += x; }")
        self.reports_code("E0136", "i64 x = 0;", "Function<void()> bad = () => { x += 1; };",
                          "var w = spawn(() => { bad(); });", "w.join();")
        self.reports_code("E0106", "i64 x = 0;", "Function<i64()> f = () => { x += 1; return x; };",
                          "var w = spawn(f);")
        self.reports_code("E0117", "Vector<i64> xs = [1, 2];", "parallel for x in xs { break; }")
        self.reports_code("E0117", "Vector<i64> xs = [1, 2];", "parallel for x in xs { continue; }")
        self.reports_code("E0115", "Thread.start(() => {});")
        # Transitive @send / sharedMut cannot be bypassed via helper, virtual method, or bound method.
        bypass_before = """
        void run(Function<void()> cb) { cb(); }
        class Runner {
            public Function<void()> cb;
            public Runner(Function<void()> cb) { self.cb = cb; }
            public void go() { self.cb(); }
        }
        """
        self.reports_code("E0136", "i64 x = 0;", "Function<void()> bad = () => { x += 1; };",
                          "var w = spawn(() => { run(bad); });", "w.join();", before=bypass_before)
        self.reports_code("E0136", "i64 x = 0;", "Function<void()> bad = () => { x += 1; };",
                          "var r = Runner(bad);", "var w = spawn(() => { r.go(); });", "w.join();",
                          before=bypass_before)
        self.reports_code("E0106", "i64 x = 0;", "Function<void()> bad = () => { x += 1; };",
                          "var r = Runner(bad);", "var w = spawn(r.go);", "w.join();", before=bypass_before)
        # @dsp makes the same promise: its closure can neither write a captured local nor read one that changes.
        for effect in ("@send", "@dsp"):
            for body in ("() => { x += 1; return x; }", "() => x"):
                found = self.reports_code("E0136", "i64 x = 0;", f"{effect} Function<i64()> bad = {body};", "x = 5;")
                self.assertIn("another thread can't use 'x': it changes here", found)
        # @when(T : integer) @inline cannot satisfy an unconstrained interface method.
        self.reports_code("E0130", 'IAdder<string> a = BadHolder<string>("hi");', before="""
        interface IAdder<T> { T doubled(); }
        class BadHolder<T> implements IAdder<T> {
            public T value;
            public BadHolder(T value) { self.value = value; }
            @when(T : integer) @inline public T doubled() { return self.value + self.value; }
        }
        """)

    def test_spawn_calls_an_interface_method_that_is_only_dsp(self):
        before = """
        interface IVoice {
            EFFECT i64 next(i64 x);
        }
        class Doubler implements IVoice {
            i64 last = 0;
            EFFECT public i64 next(i64 x) { self.last = x; return x * 2; }
        }
        """
        call = ("IVoice voice = Doubler();", "var task = spawn(() => voice.next(21));", "Console.print(task.join());")
        self.prints(["42"], *call, before=before.replace("EFFECT", "@dsp"))
        self.reports_code("E0136", *call, before=before.replace("EFFECT", "@realtime"))

    def test_concurrent_task_join_and_lockfree_weak_load_in_realtime(self):
        before = """
        class Item {
            public i64 id;
            public Item(i64 id) { self.id = id; }
        }
        class Box {
            @weak public Item? ref = null;
            public Box(Item target) { self.ref = target; }
        }
        @realtime i64 peekRt(Box b) {
            Item? got = b.ref;
            return got != null ? got.id : -1;
        }
        i64 slowVal() {
            i64 s = 0;
            for (i64 i = 1; i <= 5000; i += 1) { s += i; }
            return s;
        }
        """
        self.prints(
            ["joins:50010000", "rt_weak:42", "rt_weak_dead:-1"],
            "var t = spawn(slowVal);",
            "var sum = Atomic<i64>(0);",
            "var j1 = spawn(() => { sum.add(t.join()); });",
            "var j2 = spawn(() => { sum.add(t.join()); });",
            "var j3 = spawn(() => { sum.add(t.join()); });",
            "var j4 = spawn(() => { sum.add(t.join()); });",
            "j1.join(); j2.join(); j3.join(); j4.join();",
            'Console.print(f"joins:{sum.get()}");',
            "Item? item = Item(42);",
            "var b = Box(item);",
            'Console.print(f"rt_weak:{peekRt(b)}");',
            "item = null;",
            'Console.print(f"rt_weak_dead:{peekRt(b)}");',
            before=before,
        )


if __name__ == "__main__":
    unittest.main()
