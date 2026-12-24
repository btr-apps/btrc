"""Objects that end while C holds and calls functions of the program, on the program's thread and on others."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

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
"""
BINDINGS = """
[[native.bindings]]
module = "Ticks.Raw"
conventions = "c"
header = ["ticks.h"]
symbols = ["ticks_end", "tick_again", "sleep_ms"]

[[native.bindings.callbacks]]
name = "Tick"
c-result = "void"
result = "void"
params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "n", c-type = "int32_t", type = "i32" }]
calls = [
    { symbol = "tick_here", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" },
    { symbol = "tick_there", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" },
]
"""
LOOP = """
import Ticks.Raw;
class Ends { public static i64 count = 0; }
class Loop { public Loop? next = null; public i64 n = 0; }
class Loud extends Loop { ~Loud() { Ends.count += 1; } }
void lose() { Loud lost = Loud(); lost.next = Loud(); }
Loop ring(i64 count) {
	Loop first = Loop();
	Loop last = first;
	for (i64 n = 1; n < count; n += 1) { Loop made = Loop(); made.n = n; last.next = made; last = made; }
	last.next = first;
	return first;
}
i64 lengthOf(Loop first) {
	i64 count = 1;
	Loop? at = first.next;
	while (at != null && at.n != 0) { count += 1; at = at.next; }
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
            Tick tick = Tick((i32 n) => { step.set(1); while (step.get() == 1) { sleep_ms(1); } });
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
        self.prints(["7 7 2000", "2002"], """
        void main() {
            {
                Loud one = Loud();
                Loud two = Loud();
                one.next = two;
                one.n = 7;
                two.n = 7;
                Tick tick = Tick((i32 n) => { Loop? seen = one.next; Loop made = Loop(); made.next = seen; });
                try {
                    tick_there(tick, 20000);
                    for (i64 k = 0; k < 2000; k += 1) {
                        Loop? seen = one.next;
                        Loud loud = Loud();
                        loud.next = seen;
                    }
                    ticks_end();
                } finally { tick.close(); }
                Console.print(f"{one.n} {two.n} {Ends.count}");
            }
            Console.print(Ends.count);
        }
        """)

    def test_the_first_call_of_a_thread_reads_what_main_made_before(self):
        self.prints(["20 2000000 100000"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Loop first = ring(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Atomic<i64> seen = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => { seen.add(lengthOf(first)); calls.add(1); });
            try {
                for (i64 round = 1; round <= 20; round += 1) {
                    tick_there(tick, 1);
                    while (calls.get() < round) { i64 same = lengthOf(first); }
                    ticks_end();
                }
            } finally { tick.close(); }
            Console.print(f"{calls.get()} {seen.get()} {lengthOf(first)}");
            first.next = null;
        }
        """)

    def test_a_call_can_start_a_thread_that_calls_back(self):
        self.prints(["20 20 100000"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Loop first = ring(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Atomic<i64> inner = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => {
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
            first.next = null;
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
            Tick tick = Tick((i32 n) => { calls.add(1); });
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
        class Gone { public static bool forThread = false; public static bool forField = false; }
        class Item {
            @weak public Item? seen = null;
            public Function<void()>? ask = null;
            ~Item() {
                Function<void()>? ask = self.ask;
                try { if (ask != null) { ask(); } } catch (IError e) {}
                Item? same = self.seen;
                Gone.forField = same == null;
            }
        }
        Item prepare() {
            Item item = Item();
            item.seen = item;
            item.ask = () => tick_again();
            return item;
        }
        Tick watch(Item item) { return Tick((i32 n) => { Item? one = @weak(item); Gone.forThread = one == null; }); }
        void main() {
            Item? item = prepare();
            Tick tick = watch(item);
            try {
                tick_there(tick, 0);
                ticks_end();
                item = null;
                Console.print(f"thread {Gone.forThread}, field {Gone.forField}");
            } finally { tick.close(); }
        }
        """)


if __name__ == "__main__":
    unittest.main()
