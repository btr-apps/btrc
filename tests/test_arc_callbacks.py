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
#include <unistd.h>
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
static inline void sleep_ms(int32_t ms) { usleep((useconds_t)ms * 1000U); }
typedef struct listener_obj *listener_t;
"""
BINDINGS = """
[[native.bindings]]
module = "Ticks.Raw"
conventions = "c"
header = ["ticks.h"]
symbols = ["ticks_end", "tick_again", "sleep_ms"]

[[native.bindings.callbacks]]
name = "Tick"
thread = "caller"
c-result = "void"
result = "void"
params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "n", c-type = "int32_t", type = "i32" }]
calls = [{ symbol = "tick_here", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" }]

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
class Ends { public static i64 count = 0; }
class Loop { public Loop? next = null; public i64 n = 0; }
class Loud extends Loop { ~Loud() { Ends.count += 1; } }
void lose() { Loud lost = Loud(); lost.next = Loud(); }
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

    def test_objects_end_while_c_holds_a_function(self):
        self.prints(["held 2", "called 4", "closed 6"], """
        void main() {
            Tick tick = Tick((i32 n) => { lose(); });
            try {
                lose();
                Console.print(f"held {Ends.count}");
                tick_here(tick);
                Console.print(f"called {Ends.count}");
            } finally { tick.close(); }
            lose();
            Console.print(f"closed {Ends.count}");
        }
        """)

    def test_objects_end_while_another_thread_runs_a_function(self):
        self.prints(["inside 2", "after 2"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Atomic<i64> step = Atomic<i64>(0);
            WorkerTick tick = WorkerTick((i32 n) => { step.set(1); while (step.get() == 1) { sleep_ms(1); } });
            try {
                tick_there(tick, 1);
                while (step.get() == 0) { sleep_ms(1); }
                lose();
                Console.print(f"inside {Ends.count}");
                step.set(2);
                ticks_end();
                Console.print(f"after {Ends.count}");
            } finally { tick.close(); }
        }
        """)

    def test_two_threads_that_count_the_same_object_lose_no_reference(self):
        self.prints(["0", "1"], """
        import Library.Core.Concurrency.Atomic;
        class Counted {
            const Atomic<i64> ended;
            Counted(Atomic<i64> ended) { self.ended = ended; }
            ~Counted() { self.ended.add(1); }
        }
        class Keeper { public const Counted one; public Keeper(Counted one) { self.one = one; } }
        void main() {
            Atomic<i64> ended = Atomic<i64>(0);
            {
                Counted one = Counted(ended);
                WorkerTick tick = WorkerTick((i32 n) => { Keeper made = Keeper(one); });
                try {
                    tick_there(tick, 20000);
                    for (i64 k = 0; k < 20000; k += 1) { Keeper made = Keeper(one); }
                    ticks_end();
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

    def leaves(self, wanted: list[str], printed: list[str], program: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            package = _make_pkg(Path(directory), "Ticks", {"ticks.h": HEADER, "btrc.toml": BINDINGS, "Main.btrc": program})
            result = build(package, Path(directory) / "store", profile="debug",
                           target="macos" if sys.platform == "darwin" else "linux")
            self.assertEqual(result.diagnostics, [])
            ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=30,
                                 env={**os.environ, "BTRC_REPORT": "fail"})
            said = [line.strip() for line in ran.stderr.splitlines()]
            self.assertEqual((ran.stdout.splitlines(), said[1:], ran.returncode), (printed, wanted, 1 if wanted else 0))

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


if __name__ == "__main__":
    unittest.main()
