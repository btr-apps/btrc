"""Objects that end while C holds and calls functions of the program, on the program's thread and on others."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from test_bind_callbacks import _make_pkg, _run_pkg

HEADER = """
#include <pthread.h>
#include <stdint.h>
typedef void (*tick_t)(void *ctx, int32_t n);
struct ticks { tick_t fn; void *ctx; int32_t times; };
static struct ticks g_ticks;
static pthread_t g_ticker;
static inline void *tick_all(void *given) {
    struct ticks *t = given;
    for (int32_t n = 0; n < t->times; n += 1) { t->fn(t->ctx, n); }
    return 0;
}
static inline void tick_here(tick_t fn, void *ctx) { fn(ctx, 0); }
static inline void tick_there(tick_t fn, void *ctx, int32_t times) {
    g_ticks = (struct ticks){ fn, ctx, times };
    pthread_create(&g_ticker, 0, tick_all, &g_ticks);
}
static inline void *tick_once(void *given) { struct ticks *t = given; t->fn(t->ctx, 1); return 0; }
static inline void tick_again(void) {
    pthread_t other;
    pthread_create(&other, 0, tick_once, &g_ticks);
    pthread_join(other, 0);
}
static inline void ticks_end(void) { pthread_join(g_ticker, 0); }
static inline void frame_here(tick_t fn, void *ctx, int32_t n) { fn(ctx, n); }
static _Thread_local int32_t g_first;
static inline int32_t first_thread(int32_t is) { g_first |= is; return g_first; }
typedef struct listener_obj *listener_t;
"""
BINDINGS = """
[[native.bindings]]
module = "Ticks.Raw"
conventions = "c"
header = ["ticks.h"]
symbols = ["ticks_end", "tick_again", "first_thread"]

[[native.bindings.callbacks]]
name = "Tick"
thread = "caller"
c-result = "void"
result = "void"
params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "n", c-type = "int32_t", type = "i32" }]
calls = [{ symbol = "tick_here", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" }]

[[native.bindings.callbacks]]
name = "Frame"
thread = "ui"
c-result = "void"
result = "void"
params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "n", c-type = "int32_t", type = "i32" }]
calls = [{ symbol = "frame_here", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" }]

[[native.bindings.callbacks]]
name = "WorkerTick"
thread = "worker"
c-result = "void"
result = "void"
params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "n", c-type = "int32_t", type = "i32" }]
calls = [{ symbol = "tick_there", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" }]

[[native.bindings.com-sinks]]
name = "Listener"
thread = "caller"
iids = ["24918ACC-64B3-37C1-8CA9-74A66E9957A8"]
handle-pattern = '^listener_t$'
handle-c-type = "listener_t"
methods = [
    { name = "heard", c-result = "void", result = "void", params = [{ name = "n", c-type = "int32_t", type = "i32" }] },
    { name = "ended", c-result = "void", result = "void", params = [] },
]
"""
LOOP = """
import Ticks.Raw;
/// Only its constructor assigns the fields, so two threads can have the same one.
class Link {
	public const Link? next;
	public const i64 n;
	public Link(Link? next, i64 n) { self.next = next; self.n = n; }
}
Link chain(i64 count) {
	Link first = Link(null, 0);
	for (i64 n = 1; n < count; n += 1) { first = Link(first, n); }
	return first;
}
i64 lengthOf(Link first) {
	i64 count = 1;
	Link? at = first.next;
	while (at != null) { count += 1; at = at.next; }
	return count;
}
"""


class CallbackCounts(unittest.TestCase):
    """`_run_pkg` ends a program after 30 seconds, so two threads that wait for each other fail a test."""

    def prints(self, wanted: list[str], program: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            files = {"ticks.h": HEADER, "btrc.toml": BINDINGS, "Main.btrc": LOOP + program}
            package = _make_pkg(Path(directory), "Ticks", files)
            result, out = _run_pkg(package, Path(directory) / "store",
                                   target="macos" if sys.platform == "darwin" else "linux")
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(out.splitlines(), wanted)

    def test_two_threads_that_count_the_same_object_lose_no_reference(self):
        # C keeps one object alive. Pairs unrelated to it end even during a callback on another thread.
        self.prints(["held 2", "called 4", "closed 6", "inside 8", "after 8", "0", "1"], """
        import Library.Core.Concurrency.Atomic;
        class Counted {
            const Atomic<i64> ended;
            const Counted? child;
            Counted(Atomic<i64> ended, Counted? child = null) { self.ended = ended; self.child = child; }
            ~Counted() { self.ended.add(1); }
        }
        void losePair(Atomic<i64> ended) { Counted pair = Counted(ended, Counted(ended)); }
        class Keeper { public const Counted one; public Keeper(Counted one) { self.one = one; } }
        void main() {
            Atomic<i64> others = Atomic<i64>(0);
            Tick here = Tick((i32 n) => { losePair(others); });
            try {
                losePair(others);
                Console.print(f"held {others.get()}");
                tick_here(here);
                Console.print(f"called {others.get()}");
            } finally { here.close(); }
            losePair(others);
            Console.print(f"closed {others.get()}");
            Atomic<i64> ended = Atomic<i64>(0);
            Atomic<i64> step = Atomic<i64>(0);
            {
                Counted one = Counted(ended);
                WorkerTick tick = WorkerTick((i32 n) => {
                    if (n == 0) { step.set(1); while (step.get() == 1) {} }
                    Keeper made = Keeper(one);
                });
                try {
                    tick_there(tick, 20000);
                    try {
                        while (step.get() == 0) {}
                        losePair(others);
                        Console.print(f"inside {others.get()}");
                        step.set(2);
                        for (i64 k = 0; k < 20000; k += 1) { Keeper made = Keeper(one); }
                    } finally {
                        step.set(2);
                        ticks_end();
                    }
                    Console.print(f"after {others.get()}");
                } finally { tick.close(); }
                Console.print(ended.get());
            }
            Console.print(ended.get());
        }
        """)

    def test_the_first_call_of_a_thread_reads_what_main_made_before(self):
        self.prints(["20 2000000 100000"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Link first = chain(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Atomic<i64> seen = Atomic<i64>(0);
            WorkerTick tick = WorkerTick((i32 n) => { seen.add(lengthOf(first)); calls.add(1); });
            try {
                for (i64 round = 1; round <= 20; round += 1) {
                    tick_there(tick, 1);
                    while (calls.get() < round) { i64 same = lengthOf(first); }
                    ticks_end();
                }
            } finally { tick.close(); }
            Console.print(f"{calls.get()} {seen.get()} {lengthOf(first)}");
        }
        """)

    def test_a_call_can_start_a_thread_that_calls_back(self):
        self.prints(["20 20 100000"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Link first = chain(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Atomic<i64> inner = Atomic<i64>(0);
            WorkerTick tick = WorkerTick((i32 n) => {
                if (n == 1) { inner.add(1); return; }
                tick_again();
                i64 same = lengthOf(first);
                calls.add(1);
            });
            try {
                for (i64 round = 1; round <= 20; round += 1) {
                    tick_there(tick, 1);
                    while (calls.get() < round) { i64 same = lengthOf(first); }
                    ticks_end();
                }
            } finally { tick.close(); }
            Console.print(f"{calls.get()} {inner.get()} {lengthOf(first)}");
        }
        """)

    def test_a_destructor_can_wait_for_a_thread_that_calls_back(self):
        self.prints(["1"], """
        import Library.Core.Concurrency.Atomic;
        class Waiting {
            public Function<void()>? work = null;
            ~Waiting() { Function<void()>? work = self.work; try { if (work != null) { work(); } } catch (IError e) {} }
        }
        void loseWaiting(Function<void()> work) { Waiting made = Waiting(); made.work = work; }
        void main() {
            Atomic<i64> calls = Atomic<i64>(0);
            WorkerTick tick = WorkerTick((i32 n) => { calls.add(1); });
            try {
                tick_there(tick, 0);
                ticks_end();
                loseWaiting(() => tick_again());
                Console.print(calls.get());
            } finally { tick.close(); }
        }
        """)

    TREE = """
        import Library.Core.Concurrency.{Atomic, Task};
        import Library.Core.Memory.Runtime;
        import Library.Core.Text.TextBuffer;
        class Row { public string text = ""; public const TextBuffer buffer = TextBuffer(); public Row() {} }
        class Tree {
            public Vector<Row> rows = [Row(), Row(), Row()];
            public i64 made = 0;
            const Atomic<i64> ended;
            public Tree(Atomic<i64> ended) { self.ended = ended; }
            ~Tree() { self.ended.add(first_thread(0) == 1 ? 1 : 1000000); }
            public void frame(i32 n) {
                i64 before = Runtime.allocationCount();
                try {
                    for each in self.rows { each.text = each.buffer.write(f"the text of frame {n}"); }
                } catch (IError e) {}
                self.made = Runtime.allocationCount() - before;
            }
        }
        class Held { public Frame? frame = null; public Held() {} }
        Held show(Atomic<i64> ended) {
            Tree tree = Tree(ended);
            Held held = Held();
            held.frame = Frame((i32 n) => { tree.frame(n); });
            return held;
        }
    """

    def test_a_callback_of_the_main_thread_shares_nothing(self):
        # A new text takes the memory of an old one only if no other thread can have that. A callback of any other kind
        # shares what it leads to, so each of its rows takes new memory in each frame.
        self.prints(["0 for 3 rows", "3 for 3 rows", "2"], self.TREE + """
        void main() {
            Atomic<i64> ended = Atomic<i64>(0);
            i32 first = first_thread(1);
            {
                Tree own = Tree(ended);
                Frame frame = Frame((i32 n) => { own.frame(n); });
                try { for (i32 n = 0; n < 9; n += 1) { frame_here(frame, n); } } finally { frame.close(); }
                Console.print(f"{own.made} for {own.rows.length} rows");
                Tree any = Tree(ended);
                Tick tick = Tick((i32 n) => { any.frame(n); });
                try { for (i32 n = 0; n < 9; n += 1) { tick_here(tick); } } finally { tick.close(); }
                Console.print(f"{any.made} for {any.rows.length} rows");
            }
            Console.print(ended.get());
        }
        """)

    def test_the_main_thread_ends_what_another_thread_closes_or_has_last(self):
        self.prints(["400"], self.TREE + """
        @realtime void stop(Held held) { held.frame?.close(); }
        void main() {
            Atomic<i64> ended = Atomic<i64>(0);
            i32 first = first_thread(1);
            Frame other = Frame((i32 n) => {});
            try {
                for (i32 round = 0; round < 200; round += 1) {
                    Held held = show(ended);
                    Frame? frame = held.frame;
                    if (frame != null) { frame_here(frame, round); }
                    var closes = spawn(() => stop(held));
                    Atomic<i64> alone = Atomic<i64>(0);
                    Task<i64>? ends = null;
                    {
                        Held last = show(ended);
                        ends = spawn(() => { while (alone.get() == 0) {} return last.frame == null ? 0 : 1; });
                    }
                    alone.set(1);
                    closes.join();
                    ends?.join();
                    frame_here(other, round);
                }
            } finally { other.close(); }
            Console.print(ended.get());
        }
        """)

    def test_a_weak_reference_of_a_thread_is_empty_once_the_destructor_runs(self):
        # The destructor waits for a call on another thread, which asks for the object.
        self.prints(["thread true, field true"], """
        import Library.Core.Concurrency.Atomic;
        class Gone { public static bool forField = false; }
        class Item {
            ~Item() { try { tick_again(); } catch (IError e) {} }
        }
        class Own {
            @weak public Own? seen = null;
            ~Own() { Own? same = self.seen; Gone.forField = same == null; }
        }
        WorkerTick watch(Item item, Atomic<i64> gone) {
            return WorkerTick((i32 n) => { Item? one = @weak(item); gone.set(one == null ? 1 : 0); });
        }
        void loseOwn() { Own own = Own(); own.seen = own; }
        void main() {
            Item? item = Item();
            Atomic<i64> gone = Atomic<i64>(0);
            WorkerTick tick = watch(item, gone);
            try {
                tick_there(tick, 0);
                ticks_end();
                item = null;
                loseOwn();
                Console.print(f"thread {gone.get() == 1}, field {Gone.forField}");
            } finally { tick.close(); }
        }
        """)


class CallbackReport(unittest.TestCase):
    """An object that has a callback whose function has the object never ends, unless something closes the callback. The
    callback itself has only a number that C gives back, so the report goes from it to the function."""

    def leaves(self, wanted: list[str], printed: list[str], program: str, header: str = "",
               why: str = "these objects are never freed, because they keep each other", code: int = 1) -> None:
        with tempfile.TemporaryDirectory() as directory:
            files = {"ticks.h": HEADER + header, "Main.btrc": program, "btrc.toml": BINDINGS.replace(
                '"tick_again"', '"tick_again", "tick_keep"') if header else BINDINGS}
            package = _make_pkg(Path(directory), "Ticks", files)
            result = build(package, Path(directory) / "store", profile="debug",
                           target="macos" if sys.platform == "darwin" else "linux")
            self.assertEqual(result.diagnostics, [])
            ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=30,
                                 env={**os.environ, "BTRC_REPORT": "fail"})
            said = [line.strip() for line in ran.stderr.splitlines()]
            headline = [f"btrc: {why}:"] if wanted else []
            self.assertEqual((ran.stdout.splitlines(), said, ran.returncode), (printed, headline + wanted, code if wanted else 0))

    PLAYER = """import Ticks.Raw;
class Player {
	public Tick? tick = null;
	public Listener? listener = null;
	public i64 n = 0;
	~Player() { Console.print("ends"); }
	public void count() { self.n += 1; }
	public void start() { self.tick = Tick((i32 n) => { self.count(); }); }
	public void listen() {
		self.listener = Listener(
			(i32 n) => { self.count(); },
			() => { Console.print("closed"); });
	}
	public void startWeak() { self.tick = Tick((i32 n) => { @weak(self)?.count(); }); }
	public void tickOnce() { Tick? tick = self.tick; if (tick != null) { tick_here(tick); } }
}
"""

    def test_an_object_that_its_own_callback_keeps(self):
        self.leaves(["1 x Player.tick -> Tick -> the function at Main.btrc:8 -> Player",
                     "made at Main.btrc:18; '@weak' in the function at Main.btrc:8 ends this",
                     "1 x Player.listener -> Listener -> the function at Main.btrc:11 -> Player",
                     "made at Main.btrc:19; '@weak' in the function at Main.btrc:11 ends this"], ["1"],
                    self.PLAYER + """void main() {
	{ Player one = Player(); one.start(); one.tickOnce(); Console.print(one.n); }
	{ Player two = Player(); two.listen(); }
}
""")

    def test_a_weak_reference_and_closing_the_callback_both_end_it(self):
        self.leaves([], ["1", "ends", "1", "ends"], self.PLAYER + """void main() {
	{ Player one = Player(); one.startWeak(); one.tickOnce(); Console.print(one.n); }
	{ Player two = Player(); two.start(); two.tickOnce(); two.tick?.close(); Console.print(two.n); }
}
""")

    KEEP = """/* Has one more reference to the object in the first field of `All.held` from then on. */
static inline void tick_keep(void) {
    extern int64_t **Ticks__Main__All__held__value__;
    *(int64_t *)(intptr_t)Ticks__Main__All__held__value__[2] += INT64_C(1) << 32;
}
"""

    def test_what_a_static_field_has_is_no_leak_and_what_c_has_beside_it_is_one(self):
        program = """import Ticks.Raw;
class Node { public Node? next = null; public Vector<Node> more = []; ~Node() { Console.print("ends"); } }
struct Pair { public Node? one = null; public i64 n = 0; }
class Kept { ~Kept() { Console.print("no"); } }
class Held { public Kept? kept = null; public Node? node = null; public Pair pair = Pair(); public Tick? tick = null; }
class All {
	public static Vector<i64> numbers = [1];
	public static Map<string, Node> nodes = {"a": Node()};
	public static Held held = Held();
}
void main() {
	All.numbers.push(2);
	Node ring = Node(); ring.next = ring; ring.more.push(Node()); All.nodes["ring"] = ring;
	All.held.pair.one = Node();
	All.held.node = Node(); All.held.node = null;
	All.held.tick = Tick((i32 n) => { Console.print(n); });
	Console.print("end");
}
"""
        self.leaves([], ["ends", "end"], program)
        keeps = "\tAll.held.kept = Kept(); tick_keep(); All.held.kept = null;\n\tAll.held.kept = Kept(); tick_keep();\n"
        self.leaves(["1 x Kept, made at Main.btrc:18", "1 x Kept, made at Main.btrc:19"], ["ends", "end"],
                    program.removesuffix("}\n") + keeps + "}\n", self.KEEP,
                    "these objects are never freed, because C still has them")

    WORKING = """import Library.Core.Concurrency.{Atomic, MainQueue};
import Library.Core.Reactive.Background;
import Library.Core.Time.Clock;
class Node {
	Node? next = null;
	i64 number = 4;
	Node() {}
	@send i64 twice() { return self.number * 2; }
}
/// Returns while a job works that still needs `millis`.
void leaveWorking(i64 millis) {
	Atomic<i64> begun = Atomic<i64>(0);
	Background<i64> work = Background(0);
	Node node = Node();
	work.run(() => { begun.add(1); Clock.sleepMillis(millis); return node.twice(); });
	while (begun.get() == 0) { MainThread.waitForValues(1000000); }
}
/// Lets a job do its work to the end.
void finish(@send Function<i64()> job) {
	Background<i64> work = Background(0);
	work.run(job);
	while (work.isRunning) { MainThread.waitForValues(1000000); }
}
@send i64 leaveARing() {
	Node one = Node();
	Node two = Node();
	one.next = two;
	two.next = one;
	return 1;
}
"""
    RING = ["1 x Node.next -> Node.next -> Node", "made at Main.btrc:25; '@weak' on Node.next ends this"]

    def test_the_report_waits_for_a_job_that_goes_on_after_main(self):
        self.leaves([], ["end"], self.WORKING + 'void main() { leaveWorking(300); Console.print("end"); }')

    def test_what_a_job_that_has_ended_leaves_is_reported(self):
        self.leaves(self.RING, ["end"], self.WORKING + 'void main() { finish(leaveARing); Console.print("end"); }')

    def test_what_a_job_uses_that_goes_on_for_long_is_no_error(self):
        self.leaves(["1 x the function at Main.btrc:15"], ["end"], self.WORKING + 'void main() { leaveWorking(600000); Console.print("end"); }',
                    why="these objects are still in use by a job that runs, or by C", code=0)


if __name__ == "__main__":
    unittest.main()
