"""What making, closing, dropping and handing over a callback counts as, for code that may not wait."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from shared_tools import thread_sanitizer  # noqa: E402
from test_bind_callbacks import _make_pkg, _run_pkg  # noqa: E402
from test_interop_safety import LATE, TICK, Interop  # noqa: E402

HEADER = """#include <stddef.h>
typedef void (*call_t)(void);
typedef void (*context_call_t)(void *context);
static inline call_t *kept_at(void) { static call_t kept = NULL; return &kept; }
static inline void run_now(call_t call) { call(); }
static inline void run_with(context_call_t call, void *context) { call(context); }
static inline void keep_call(call_t call) { *kept_at() = call; }
static inline void run_kept(void) { (*kept_at())(); }
"""


def callback(name: str, thread: str, calls: str, params: str = "") -> str:
    return (f'[[native.bindings.callbacks]]\nname = "{name}"\nthread = "{thread}"\nc-result = "void"\nresult = "void"\n'
            f"params = [{params}]\ncalls = [{calls}]\n{'' if params else 'contextless = true' + chr(10)}")


MANIFEST = ('[[native.bindings]]\nmodule = "Calls.Raw"\nconventions = "c"\nheader = ["calls.h"]\nsymbols = ["run_kept"]\n'
            + callback("PlainCall", "caller", '{ symbol = "run_now", fn = "call" }, { symbol = "keep_call", fn = "call" }, '
                       '{ symbol = "run_kept" }')
            + callback("WorkerCall", "worker", '{ symbol = "keep_call", fn = "call", name = "keepWorker" }')
            + callback("ContextCall", "caller", '{ symbol = "run_with", fn = "call", ctx = "context" }',
                       '{ name = "context", c-type = "void *", role = "context" }'))

# `wait` blocks, and `Slow` does when it ends. What `inHandler` gets may not.
SHARED = """import Library.Core.Concurrency.Atomic;
import Library.Core.Time.{Clock, Duration};

@noThrow void wait() {
	try {
		Clock.sleep(Duration.fromMillis(1));
	} catch (IError ignored) {}
}

class Slow {
	i64 count = 0;

	@noThrow Slow() {}

	~Slow() {
		wait();
	}
}

class Step {
	const Atomic<i64> at = Atomic<i64>(0);

	Step() {}
}

void inHandler(@ui Function<void()> work) {
	work();
}
"""
OTHER = "import Calls.{Raw, Shared};\n\nPlainCall second() {\n\treturn PlainCall(() => {\n\t\tDOES;\n\t});\n}\n"
MAIN = "import Calls.{Other, Raw, Shared};\n\nvoid main() {\n"
FOUR_STEPS = """\tinHandler(() => {
		PlainCall first = PlainCall(() => {});
		try {
			keep_call(first);
		} finally {
			first.close();
		}
	});
	PlainCall next = second();
	try {
		run_kept();
	} finally {
		next.close();
	}
}
"""


class CallbackEffects(unittest.TestCase):
    def build(self, main: str, second: str = 'Console.print("second")') -> tuple[list[str], str]:
        with tempfile.TemporaryDirectory(prefix="btrc-calls-") as folder:
            package = _make_pkg(Path(folder), "Calls", {
                "calls.h": HEADER, "btrc.toml": MANIFEST, "Shared.btrc": SHARED, "Main.btrc": MAIN + main,
                "Other.btrc": OTHER.replace("DOES", second)})
            result, printed = _run_pkg(package, Path(folder) / "store")
            return result.diagnostics, printed.strip()

    def refused(self, file: str, line: int, text: str, main: str, *second: str) -> None:
        """Only this line has an error, or the error says that it's in the bindings of the module."""
        found, _ = self.build(main, *second)
        self.assertTrue(found and all(each.startswith(f"{file}:{line}:") for each in found), found)
        self.assertTrue(all("error E0136: " in each and text in each for each in found), found)

    def test_making_closing_and_dropping_a_callback_does_not_call_its_closure(self):
        self.assertEqual(([], "made"), self.build("""\tinHandler(() => {
		PlainCall closed = PlainCall(() => wait());
		closed.close();
		ContextCall other = ContextCall(() => wait());
		other.close();
	});
	Console.print("made");
}
"""))

    def test_making_a_callback_for_another_thread_is_no_call_and_closing_it_can_wait_for_one(self):
        made = """\tWorkerCall worker = workerIn(() => WorkerCall(() => wait()));
	END(worker);
}

WorkerCall workerIn(@ui Function<WorkerCall()> make) {
	return make();
}

void end(@closes WorkerCall worker) {
	worker.close();
}

@ui void endAtOnce(@closes WorkerCall worker) {
	worker.close();
}
"""
        self.refused("Main.btrc", 17, "'WorkerCall.close' has effect 'blocks:threadWait'", made.replace("END", "end"))
        self.assertEqual(([], ""), self.build(made.replace("END", "end").partition("\n@ui")[0]))

    def test_a_closure_that_c_calls_at_once_counts_where_c_gets_it(self):
        for type, symbol in (("PlainCall", "run_now"), ("ContextCall", "run_with")):
            with self.subTest(type):
                why = (f"reached unguaranteed call via main > {symbol} > {type}: C can call the closure of '{type}' then. If "
                       'C calls it on the main thread, say thread = "ui" for that callback in btrc.toml')
                self.refused("Main.btrc", 7, why, f"""\tinHandler(() => {{
		{type} call = {type}(() => wait());
		try {{
			{symbol}(call);
		}} finally {{
			call.close();
		}}
	}});
}}
""")

    def test_c_can_keep_the_function_of_a_callback_and_get_the_closure_of_a_later_one(self):
        steps = FOUR_STEPS.replace("inHandler(() => {", "atOnce(() => {")
        steps += "\nvoid atOnce(Function<void()> work) {\n\twork();\n}\n"
        self.assertEqual(([], "second"), self.build(steps))
        # So giving C the first one counts as calling any closure of the class, here one that another file makes.
        self.refused("Main.btrc", 7, "reached unguaranteed call via", FOUR_STEPS, "wait()")
        self.refused("Main.btrc", 7, "reached unguaranteed call via", FOUR_STEPS.replace("second()", "third()") + (
            "\nPlainCall third() {\n\treturn PlainCall(() => wait());\n}\n"))

    def test_a_function_that_calls_what_c_has_kept_counts_as_a_call_of_the_closure(self):
        self.refused("Main.btrc", 8, "reached unguaranteed call via", """\tPlainCall call = PlainCall(() => wait());
	try {
		keep_call(call);
		inHandler(() => {
			run_kept();
		});
	} finally {
		call.close();
	}
}
""")
        with mock.patch.dict(globals(), MANIFEST=MANIFEST.replace('{ symbol = "run_kept" }', '{ symbol = "run_later" }')):
            found, _ = self.build("}\n")
        self.assertTrue(found and "E0144" in found[0] and "'run_later' names no 'fn'" in found[0], found)

    def test_closing_a_callback_that_another_thread_is_in_does_not_wait_for_it(self):
        # The closure leaves only when it's closed, so a close that waits would never return.
        for type, run in (("PlainCall", "run_now"), ("ContextCall", "run_with")):
            with self.subTest(type):
                self.assertEqual(([], "closed, then left"), self.build(f"""\tStep step = Step();
	Held held = Held();
	held.made = {type}(() => {{
		step.at.set(1);
		while (step.at.get() == 1) {{
			wait();
		}}
	}});
	var other = spawn(() => {{
		while (step.at.get() == 0) {{
			wait();
		}}
		stop(held);
		Console.print("closed, then left");
		step.at.set(2);
	}});
	{type}? call = held.made;
	if (call != null) {{
		{run}(call);
	}}
	other.join();
}}

@realtime void stop(Held held) {{
	held.made?.close();
}}

class Held {{
	{type}? made = null;

	Held() {{}}
}}
"""))

    def test_a_program_can_take_a_callback_that_it_never_makes(self):
        self.assertEqual(([], "none"), self.build("""\tuse(null);
	Console.print("none");
}

void use(PlainCall? call) {
	if (call != null) {
		run_now(call);
	}
}
"""))

    def test_a_closure_that_throws_is_refused_where_it_is_made(self):
        self.refused("Other.btrc", 5, "'throws'", "\tPlainCall next = second();\n\tnext.close();\n}\n",
                     'throw StateError("no")')

    def test_dropping_a_callback_counts_what_its_closure_holds(self):
        for type in ("PlainCall", "ContextCall"):
            for end in ("held.made?.close();", "held.made = null;"):
                with self.subTest(type, end=end):
                    self.refused("Main.btrc", 9, "Slow.~", f"""\tHeld held = Held();
	Slow slow = Slow();
	held.made = {type}(() => {{
		slow.count += 1;
	}});
	inHandler(() => {{ {end} }});
}}

class Held {{
	{type}? made = null;

	Held() {{}}
}}
""")


CALL = 'calls = [{ symbol = "keep", fn = "fn", ctx = "ctx" }]\n'


class SeveralThreads(Interop):
    def test_two_threads_close_the_same_callback(self):
        # Each closure has an object of its own that says when it ends, so a second release would count too.
        header = LATE + (
            "#include <stdatomic.h>\nstatic atomic_int ended;\n"
            "static inline void note(void) { atomic_fetch_add(&ended, 1); }\n"
            "static inline int32_t noted(void) { return atomic_load(&ended); }\n"
            "static inline void keep_worker(tick_fn fn, void *ctx) { (void)fn; (void)ctx; }\n")
        manifest = ('symbols = ["note", "noted"]\n' + TICK + 'thread = "caller"\n' + CALL
                    + TICK.replace("Tick", "Work") + 'thread = "worker"\n' + CALL.replace("keep", "keep_worker"))
        with thread_sanitizer(self, self.folder):
            self.prints(
                ["600"], manifest, header,
                "import Library.Core.Concurrency.Task;\n\nclass Noisy {\n\tpublic i32 own = 5;\n\n\t~Noisy() {\n\t\tnote();\n\t}\n}\n\n"
                "class Both {\n\tpublic Tick? plain = null;\n\tpublic Work? worker = null;\n}\n\n"
                "Both made() {\n\tNoisy first = Noisy();\n\tNoisy second = Noisy();\n\tBoth both = Both();\n"
                "\tboth.plain = Tick((i32 n) => n + first.own);\n\tboth.worker = Work((i32 n) => n + second.own);\n"
                "\treturn both;\n}\n\n"
                "void one() {\n\tBoth both = made();\n"
                "\tVoidTask other = spawn(() => {\n\t\tboth.plain?.close();\n\t\tboth.worker?.close();\n\t});\n"
                "\tboth.plain?.close();\n\tboth.worker?.close();\n\tother.join();\n}\n\n"
                "void main() {\n\tfor (i32 i = 0; i < 300; i += 1) {\n\t\tone();\n\t}\n"
                "\tConsole.print(noted());\n}\n")


if __name__ == "__main__":
    unittest.main()
