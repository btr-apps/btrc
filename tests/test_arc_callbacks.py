"""The cycle collector in a program whose functions C holds and calls, on the program's thread and on others."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from test_bind_callbacks import _make_pkg, _run_pkg

HEADER = """
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <unistd.h>
typedef void (*tick_t)(void *ctx, int32_t n);
struct ticks { tick_t fn; void *ctx; int32_t times; bool in_reading; };
extern _Atomic bool btrc__gc_reads__;
static struct ticks g_ticks;
static pthread_t g_ticker;
static inline void *tick_all(void *given) {
    struct ticks *t = given;
    while (t->in_reading && !atomic_load(&btrc__gc_reads__)) {}
    for (int32_t n = 0; n < t->times; n += 1) { t->fn(t->ctx, n); }
    return 0;
}
static inline void tick_here(tick_t fn, void *ctx) { fn(ctx, 0); }
static inline void tick_there(tick_t fn, void *ctx, int32_t times) {
    g_ticks = (struct ticks){ fn, ctx, times, false };
    pthread_create(&g_ticker, 0, tick_all, &g_ticks);
}
static inline void tick_in_reading(tick_t fn, void *ctx) {
    g_ticks = (struct ticks){ fn, ctx, 1, true };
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
    { symbol = "tick_in_reading", fn = "fn", ctx = "ctx", fn-c-type = "tick_t" },
]
"""
LOOP = """
import Ticks.Raw;
class Ends { public static i64 count = 0; }
class Loop { public Loop? next = null; public i64 n = 0; }
class Loud extends Loop { ~Loud() { Ends.count += 1; } }
void lose() {
	Loop one = Loop();
	Loop two = Loop();
	one.next = two;
	two.next = one;
}
Loop ring(i64 count) {
	Loop first = Loop();
	Loop last = first;
	for (i64 n = 1; n < count; n += 1) { Loop made = Loop(); made.n = n; last.next = made; last = made; }
	last.next = first;
	return first;
}
void cut(Loop at) { Loop? was = at.next; at.next = null; at.next = was; }
i64 lengthOf(Loop first) {
	i64 count = 1;
	Loop? at = first.next;
	while (at != null && at.n != 0) { count += 1; at = at.next; }
	return count;
}
"""


class CallbackCycles(unittest.TestCase):
    """`_run_pkg` ends a program after 30 seconds, so a call and a collection that wait for each other fail a test."""

    def prints(self, wanted: list[str], program: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            files = {"ticks.h": HEADER, "btrc.toml": BINDINGS, "Main.btrc": LOOP + program}
            package = _make_pkg(Path(directory), "Ticks", files)
            result, out = _run_pkg(package, Path(directory) / "store",
                                   target="macos" if sys.platform == "darwin" else "linux")
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(out.splitlines(), wanted)

    def test_a_cycle_ends_while_c_holds_a_function(self):
        self.prints(["held 2", "called 2", "closed 2"], """
        import Library.Core.Concurrency.Atomic;
        import Library.Core.Memory.Runtime;
        void main() {
            Atomic<i64> called = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => { lose(); called.set(Runtime.collectCycles()); });
            try {
                lose();
                Console.print(f"held {Runtime.collectCycles()}");
                tick_here(tick);
                Console.print(f"called {called.get()}");
            } finally { tick.close(); }
            lose();
            Console.print(f"closed {Runtime.collectCycles()}");
        }
        """)

    def test_nothing_is_collected_while_another_thread_runs_a_function(self):
        self.prints(["inside 0", "after 2"], """
        import Library.Core.Concurrency.Atomic;
        void main() {
            Atomic<i64> step = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => { step.set(1); while (step.get() == 1) { sleep_ms(1); } });
            try {
                lose();
                tick_there(tick, 1);
                while (step.get() == 0) { sleep_ms(1); }
                Console.print(f"inside {Runtime.collectCycles()}");
                step.set(2);
                ticks_end();
                Console.print(f"after {Runtime.collectCycles()}");
            } finally { tick.close(); }
        }
        """)

    def test_counts_that_change_on_another_thread_mislead_no_collection(self):
        self.prints(["7 7 2000"], """
        import Library.Core.Memory.Runtime;
        void main() {
            Loop one = Loop();
            Loop two = Loop();
            one.next = two;
            two.next = one;
            one.n = 7;
            two.n = 7;
            Tick tick = Tick((i32 n) => { Loop? was = one.next; one.next = null; one.next = was; });
            try {
                tick_there(tick, 20000);
                for (i64 k = 0; k < 2000; k += 1) {
                    Loud loud = Loud();
                    loud.next = loud;
                    lose();
                    i64 some = Runtime.collectCycles();
                }
                ticks_end();
                i64 rest = Runtime.collectCycles();
            } finally { tick.close(); }
            Console.print(f"{one.n} {two.n} {Ends.count}");
        }
        """)

    def test_a_first_call_that_comes_while_counts_are_read_waits_for_that(self):
        self.prints(["20 100000"], """
        import Library.Core.Concurrency.Atomic;
        import Library.Core.Memory.Runtime;
        void main() {
            Loop first = ring(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => { cut(first); calls.add(1); });
            try {
                for (i64 round = 1; round <= 20; round += 1) {
                    tick_in_reading(tick);
                    while (calls.get() < round) { lose(); i64 some = Runtime.collectCycles(); }
                    ticks_end();
                    cut(first);
                }
            } finally { tick.close(); }
            Console.print(f"{calls.get()} {lengthOf(first)}");
        }
        """)

    def test_a_call_that_waited_can_start_a_thread_that_calls_back(self):
        self.prints(["20 20 100000"], """
        import Library.Core.Concurrency.Atomic;
        import Library.Core.Memory.Runtime;
        void main() {
            Loop first = ring(100000);
            Atomic<i64> calls = Atomic<i64>(0);
            Atomic<i64> inner = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => {
                if (n == 1) { inner.add(1); return; }
                tick_again();
                cut(first);
                calls.add(1);
            });
            try {
                for (i64 round = 1; round <= 20; round += 1) {
                    tick_in_reading(tick);
                    while (calls.get() < round) { lose(); i64 some = Runtime.collectCycles(); }
                    ticks_end();
                    cut(first);
                }
            } finally { tick.close(); }
            Console.print(f"{calls.get()} {inner.get()} {lengthOf(first)}");
        }
        """)

    def test_a_destructor_in_a_collection_can_wait_for_a_thread_that_calls_back(self):
        self.prints(["1 true"], """
        import Library.Core.Concurrency.Atomic;
        import Library.Core.Memory.Runtime;
        class Waiting {
            public Waiting? me = null;
            public Function<void()>? work = null;
            ~Waiting() { Function<void()>? work = self.work; try { if (work != null) { work(); } } catch (IError e) {} }
        }
        void loseWaiting(Function<void()> work) { Waiting made = Waiting(); made.work = work; made.me = made; }
        void main() {
            Atomic<i64> calls = Atomic<i64>(0);
            Tick tick = Tick((i32 n) => { calls.add(1); });
            try {
                tick_there(tick, 0);
                ticks_end();
                loseWaiting(() => tick_again());
                bool some = Runtime.collectCycles() > 0;
                Console.print(f"{calls.get()} {some}");
            } finally { tick.close(); }
        }
        """)

    def test_a_weak_reference_of_a_thread_is_empty_once_the_destructors_of_a_cycle_run(self):
        # The destructor waits for a call on another thread, which asks for the object. Without a cycle it is gone then.
        self.prints(["thread true, field true", "thread true, field true"], """
        import Library.Core.Memory.Runtime;
        class Gone { public static bool forThread = false; public static bool forField = false; }
        class Item {
            public Item? me = null;
            @weak public Item? seen = null;
            public Function<void()>? ask = null;
            ~Item() {
                Function<void()>? ask = self.ask;
                try { if (ask != null) { ask(); } } catch (IError e) {}
                Item? same = self.seen;
                Gone.forField = same == null;
            }
        }
        Item prepare(bool cycle) {
            Item item = Item();
            item.seen = item;
            item.ask = () => tick_again();
            if (cycle) { item.me = item; }
            return item;
        }
        Tick watch(Item item) { return Tick((i32 n) => { Item? one = @weak(item); Gone.forThread = one == null; }); }
        void main() {
            for (i64 round = 0; round < 2; round += 1) {
                Item? item = prepare(round == 1);
                Tick tick = watch(item);
                try {
                    tick_there(tick, 0);
                    ticks_end();
                    item = null;
                    i64 some = Runtime.collectCycles();
                    Console.print(f"thread {Gone.forThread}, field {Gone.forField}");
                } finally { tick.close(); }
            }
        }
        """)


if __name__ == "__main__":
    unittest.main()
