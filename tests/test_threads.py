"""What a closure on another thread may do: use what it makes, and change nothing that another thread can change."""

import signal
import unittest
from unittest import mock

from test_soundness import Programs

from btrc import effect_graph
from manifests import manifest

COUNTER = """
interface ICounts { void add(); }
class Counter implements ICounts {
    i64 n = 0;
    public void add() { self.n += 1; }
    public i64 value { get => self.n; }
}
class Slot<T> {
    private T held;
    public Slot(T held) { self.held = held; }
    @send public T get() { return self.held; }
    @send public void set(T held) { self.held = held; }
}
class Holder { public Counter counter; public Holder(Counter counter) { self.counter = counter; } }
"""


class Threads(Programs):
    def test_an_override_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Task<f64> area = spawn(() => { Base mine = Loud(); return mine.size(); });",
                                  "Console.print(area.join() + draw(Loud()));"), """
        import Bases.Base;
        import Bases.User;
        import Library.Core.Time.Clock;
        class Loud extends Base {
            static i64 calls = 0;
            public Loud() { super(); }
            public override f64 size() { Loud.calls += 1; Clock.waitMillis(1); return 2.0; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      Base="public class Base { public Base() {} public f64 size() { return 1.0; } }",
                      User="import Bases.Base;\n@ui public f64 draw(Base base) { return base.size(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(2, len(found), found)
        self.assertTrue(any(
            "Program.btrc:" in each and
            "Bases.User runs this: 'draw' forbids 'blocks', reached 'blocks:threadWait' via Loud.size" in each
            for each in found), found)
        self.assertTrue(any("closure in 'main' forbids 'sharedMut'" in each for each in found), found)

    def test_an_override_checks_nothing_again_but_the_restrictions(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        user = "import Gallery.Base;\n@ui public i64 draw(Base base) { return base.size(); }"
        workspace = self.prints(["1"], "Base base = Base();", "Console.print(draw(base));",
                                before="import Gallery.Base;\nimport Gallery.User;\nimport Gallery.Other;\n",
                                Base=base, User=user,
                                Other="import Library.Core.Time.Clock;\npublic class Other { public Other() {} }")

        def rebuilt(text: str, errors: int = 0) -> list[str]:
            workspace.write("Other.btrc", text)
            result = workspace.build()
            self.assertEqual(errors, len(result.diagnostics), result.diagnostics)
            return [each for each in result.ran() if each.startswith("check") and " Gallery.Other" not in each]

        other = ("import Gallery.Base;\nimport Library.Core.Time.Clock;\n"
                 "public class Other extends Base {{ public Other() {{ super(); }} {} }}")
        self.assertEqual([], rebuilt(other.format("")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 2; }")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))
        self.assertEqual([], rebuilt(other.format('public override i64 size() { Console.print("size"); return 3; }')))
        self.assertEqual([], rebuilt(other.format(
            'public override i64 size() { Clock.waitMillis(1); return 3; }'), errors=1))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))

    def test_the_restrictions_are_searched_again_only_when_what_code_does_changes(self):
        workspace = self.prints(["3"], "Console.print(draw(1));",
                                before="i64 less(i64 n) { return n - 1; }\ni64 more(i64 n) { return n + 2; }\n"
                                       "@ui i64 draw(i64 n) { return more(n); }\n")
        for old, new, searches in (("n + 2", "n + 5", 0), ("return n + 5", "return less(n + 5)", 1),
                                   ("n - 1", "n - 2", 0)):
            workspace.edit("Program.btrc", old, new)
            with mock.patch.object(effect_graph, "verify", wraps=effect_graph.verify) as search:
                self.assertEqual([], workspace.build().diagnostics)
            self.assertEqual(searches, search.call_count, new)

    def test_the_search_for_a_broken_restriction_ends_where_releases_go_in_a_circle(self):
        def late(*_):
            raise TimeoutError("the search took a minute of CPU time")
        before = signal.signal(signal.SIGVTALRM, late)
        signal.setitimer(signal.ITIMER_VIRTUAL, 60)
        try:
            found = self.reports_code("E0136", "spawn(() => {}).join();", "throw Late();", before="""
            class Owner {
                public Owner? other = null;
                public Function<i64()>? clock = null;
                private i64 look() { Function<i64()>? clock = self.clock; return clock == null ? 0 : clock(); }
                private void finish() { self.other = null; i64 now = self.look(); }
                ~Owner() { try { self.finish(); } catch (IError ignored) {} }
            }
            class Late implements IError { Owner owner = Owner(); @send public string message() { return "late"; } }
            """)
        finally:
            signal.setitimer(signal.ITIMER_VIRTUAL, 0)
            signal.signal(signal.SIGVTALRM, before)
        self.assertIn("Owner.finish", found)

    def test_what_a_task_captures_is_checked_again_when_its_type_changes(self):
        workspace = self.prints(["3"], "Fixed three = Fixed();", "Console.print(spawn(() => three.size()).join());",
                                before="import Gallery.Fixed;\n",
                                Fixed="public class Fixed { public i64 n = 0; @send public i64 size() { return 3; } }")
        workspace.write("Fixed.btrc", "public class Fixed { public i64 n = 0; public i64 size() { self.n += 1; return 3; } }")
        self.assertIn("another thread can use 'three' too", str(workspace.build().diagnostics))

    def test_a_callback_on_another_thread_changes_nothing_that_it_was_given(self):
        for thread in ('thread = "worker"', "realtime = true"):
            with self.subTest(thread):
                workspace = self.workspace("Gallery")
                workspace.write("ping.h", """#include <stdint.h>
                typedef void (*ping_t)(void *ctx, int32_t x);
                static inline void ping_later(ping_t fn, void *ctx) { fn(ctx, 3); }
                """)
                workspace.write("btrc.toml", manifest("Gallery", "Library.Core", native=True) + f"""
                [[native.bindings]]
                module = "Gallery.Raw"
                conventions = "c"
                header = ["ping.h"]
                symbols = []

                [[native.bindings.callbacks]]
                name = "Ping"
                sig-type = "ping_t"
                {thread}
                calls = [{{ name = "pingLater", symbol = "ping_later", fn = "fn", ctx = "ctx", fn-c-type = "ping_t" }}]
                """)
                for made, given in (("Counter", "counter.n += x;"), ("Atomic<i64>", "i64 old = counter.add(x);")):
                    workspace.write("Program.btrc", "import Gallery.Raw;\nimport Library.Core.Concurrency.Atomic;\n" + COUNTER + f"""
                    void main() {{
                        {made} counter = {made}({"0" if "<" in made else ""});
                        Ping ping = Ping((i32 x) => {{ {given} }});
                        try {{ pingLater(ping); }} finally {{ ping.close(); }}
                        Console.print("called");
                    }}
                    """)
                    result = workspace.build()
                    if "<" in made:
                        self.assertEqual([], result.diagnostics)
                        self.assertEqual(["called"], workspace.output(result))
                    else:
                        self.assertIn("E0136", " ".join(result.diagnostics))


    # What a thread uses, until its task is joined


if __name__ == "__main__":
    unittest.main()
