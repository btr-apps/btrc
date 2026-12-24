"""The cycle collector in a program whose functions C holds and calls, on the program's thread and on others."""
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
static inline void ticks_end(void) { pthread_join(g_ticker, 0); }
static inline void sleep_ms(int32_t ms) { usleep((useconds_t)ms * 1000U); }
"""
BINDINGS = """
[[native.bindings]]
module = "Ticks.Raw"
conventions = "c"
header = ["ticks.h"]
symbols = ["ticks_end", "sleep_ms"]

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
void lose() {
	Loop one = Loop();
	Loop two = Loop();
	one.next = two;
	two.next = one;
}
"""


class CallbackCycles(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
