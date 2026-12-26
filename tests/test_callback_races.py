"""That no thread uses what a callback can change which C has: C can call it whenever its own thread runs code of C."""

from __future__ import annotations

import unittest
from unittest import mock

import test_callback_effects as effects

# Functions that give `page` to a callback, or to a function that makes one.
PAGES = """
class Page {
	i64 number = 0;

	Page() {}

	@noThrow void change() {
		self.number += 1;
	}
}

class Window {
	const Page page;
	PlainCall? call = null;

	Window(Page page) {
		self.page = page;
	}

	void open() {
		var page = self.page;
		self.call = PlainCall(() => page.change());
	}
}

@noThrow void changeThere(Page page) {
	page.change();
}

@noThrow i64 numberOf(Page page) {
	return page.number;
}

class Last {
	private const Page page;

	@noThrow Last(Page page) {
		self.page = page;
	}

	~Last() {
		self.page.change();
	}
}

PlainCall changing(Page page) {
	return PlainCall(() => page.change());
}

void stop(Window window) {
	window.call?.close();
}

void stopThere(Window window) {
	var t = spawn(() => stop(window));
	t.join();
}

void keep(Page page, Window window) {
	PlainCall call = PlainCall(() => page.change());
	window.call = call;
}

class Tone {
	const i64 number = 0;

	Tone() {}

	i64 next() {
		return self.number + 1;
	}
}

class Bell {
	private const Tone tone;

	Bell(Tone tone) {
		self.tone = tone;
	}

	~Bell() {
		Console.print(self.tone.number);
	}

	@send void ring() {}
}

void listen(PlainCall come, Tone tone) {}

Tone same(Tone tone) {
	return tone;
}

// Nothing leads from a bell to `come`, and nothing changes the tone that both may have.
@exclusive Bell bellOf(PlainCall come) {
	Tone tone = Tone();
	listen(come, tone);
	return Bell(same(tone));
}

void changeNow(Page page) {
	PlainCall call = PlainCall(() => page.change());
	try {
		run_now(call);
	} finally {
		call.close();
	}
}
"""
RACES = """import Calls.{Raw, Shared};
import Library.Core.Concurrency.{Atomic, Mutex, Task};

void main() {}
"""
SINK = """
[[native.bindings.com-sinks]]
name = "PlainSink"
thread = "caller"
iids = ["24918ACC-64B3-37C1-8CA9-74A66E9957A8"]
handle-pattern = '^sink_t$'
handle-c-type = "sink_t"
methods = [{ name = "heard", c-result = "void", result = "void", params = [] }]
"""
READ = "\tvar t = spawn(() => page.number);\n\tt.join();\n"


class CallbackRaces(unittest.TestCase):
    """C can call a callback of the program's own thread whenever that thread runs code of C. So no other thread can
    use what the closure changes while C has it."""

    def errors(self, functions: dict[str, str]) -> dict[str, list[str]]:
        """The errors of some functions, each with its parameters and code, in one program."""
        lines, main = [], RACES
        for name, code in functions.items():
            main += f"\nvoid {name}{'' if code[0] == '(' else '() {' + chr(10)}{code}}}\n"
            lines += [name] * (main.count("\n") - len(lines))
        shared = effects.SHARED.replace("import", "import Calls.Raw;\nimport", 1) + PAGES
        with mock.patch.multiple(effects, SHARED=shared, MAIN=main, OTHER="import Calls.Raw;\n",
                                 HEADER=effects.HEADER + "typedef struct sink *sink_t;\n",
                                 MANIFEST=effects.MANIFEST + SINK):
            found, _ = effects.CallbackEffects().build("", "")
        said: dict[str, list[str]] = {name: [] for name in functions}
        for each in found:
            file, line, _, text = each.split(":", 3)
            self.assertEqual(file, "Main.btrc", each)
            said[lines[int(line) - 1]].append(text.strip())
        return said

    def test_a_thread_uses_nothing_that_an_open_callback_can_change(self):
        page, close = "\tPage page = Page();\n", "\t} finally {\n\t\tcall.close();\n\t}\n"
        body = "\t\tvar t = spawn(() => page.number);\n\t\tt.join();\n"
        refused = {
            # C calls the closure here while the thread reads the page.
            "runs": f"{page}\tPlainCall call = PlainCall(() => page.change());\n\ttry {{\n\t\tkeep_call(call);\n"
                    f"\t\tvar t = spawn(() => page.number);\n\t\trun_kept();\n\t\tt.join();\n{close}",
            # Nothing shows here that C calls it meanwhile, nor that C doesn't: any C function could.
            "before": f"{page}\tPlainCall call = PlainCall(() => page.change());\n\ttry {{\n{body}{close}",
            "method": f"{page}\tPlainCall call = PlainCall(page.change);\n\ttry {{\n{body}{close}",
            "context": f"{page}\tContextCall call = ContextCall(() => page.change());\n\ttry {{\n{body}{close}",
            "inner": f"{page}\t@noThrow Function<void()> change = () => page.change();\n"
                     f"\tPlainCall call = PlainCall(() => change());\n\ttry {{\n{body}{close}",
            "deep": f"{page}\tPlainCall call = PlainCall(() => changeThere(page));\n\ttry {{\n{body}{close}",
            "assigns": f"{page}\tPlainCall call = PlainCall(() => {{\n\t\tpage.number = 2;\n\t}});\n"
                       f"\ttry {{\n{body}{close}",
            "ends": f"{page}\tPlainCall call = PlainCall(() => {{\n\t\tLast last = Last(page);\n\t}});\n"
                    f"\ttry {{\n{body}{close}",
            "sink": f"{page}\tPlainSink call = PlainSink(() => page.change());\n\ttry {{\n{body}{close}",
            "result": f"{page}\tPlainCall call = changing(page);\n\ttry {{\n{body}{close}",
            "field": f"{page}\tWindow window = Window(page);\n\twindow.open();\n{READ}",
            "kept": f"{page}\tWindow window = Window(Page());\n\tkeep(page, window);\n{READ}",
            "meanwhile": f"{page}\tvar t = spawn(() => page.number);\n"
                         "\tPlainCall call = PlainCall(() => page.change());\n"
                         f"\ttry {{\n\t\tt.join();\n{close}",
            "dropped": f"{page}\tPlainCall call = changing(page);\n\ttry {{\n"
                       f"\t\tspawn(() => page.number);\n{close}",
            "given": f"{page}\tWindow window = Window(page);\n\twindow.open();\n\tvar both = Mutex<Page>(page);\n",
            "guarded": "\tvar both = Mutex<Window>(Window(Page()));\n\tvar own = both.lock();\n\town.value.open();\n",
        }
        refused |= {
            # Refused though harmless: the thread only closes the callback, which changes nothing of the window's, and
            # reads a field that the callback doesn't change. The rule sees that both lead to the same object.
            "closes": f"{page}\tWindow window = Window(page);\n\twindow.open();\n"
                      "\tvar t = spawn(() => stop(window));\n\tt.join();\n",
            "last": "\tAtomic<i64> alone = Atomic<i64>(0);\n\tTask<i64>? ends = null;\n\t{\n"
                    "\t\tWindow last = Window(Page());\n\t\tlast.open();\n\t\tends = spawn(() => {\n"
                    "\t\t\twhile (alone.get() == 0) {}\n\t\t\treturn last.call == null ? 0 : 1;\n\t\t});\n\t}\n"
                    "\talone.set(1);\n\tends?.join();\n",
        }
        accepted = {
            "passed": f"{page}\tWindow window = Window(page);\n\twindow.open();\n\tstopThere(window);\n",
            "other": f"{page}\tPlainCall call = changing(Page());\n\ttry {{\n{body}{close}",
            "after": f"{page}{READ}\tPlainCall call = changing(page);\n\tcall.close();\n",
            "closed": f"{page}\tchangeNow(page);\n{READ}",
            "reads": f"{page}\tPlainCall call = PlainCall(() => {{\n\t\ti64 number = page.number;\n"
                     f"\t\twait();\n\t}});\n\ttry {{\n{body}{close}",
            "readsThere": f"{page}\tPlainCall call = PlainCall(() => {{\n\t\ti64 number = numberOf(page);\n\t}});\n"
                          f"\ttry {{\n{body}{close}",
            "atomic": "\tStep step = Step();\n\tPlainCall call = PlainCall(() => step.at.set(2));\n\ttry {\n"
                      f"\t\tvar t = spawn(() => step.at.get());\n\t\tt.join();\n{close}",
            "copy": f"{page}\tPlainCall call = changing(page);\n\ttry {{\n\t\ti64 number = page.number;\n"
                    f"\t\tvar t = spawn(() => number);\n\t\tt.join();\n{close}",
            "locked": "\tconst Mutex<Page> page = Mutex<Page>(Page());\n\tPlainCall call = PlainCall(() => {\n"
                      "\t\ttry {\n\t\t\tvar own = page.lock();\n\t\t\town.value.change();\n"
                      "\t\t} catch (IError ignored) {}\n\t});\n"
                      "\ttry {\n\t\tvar t = spawn(() => {\n\t\t\tvar own = page.lock();\n"
                      "\t\t\treturn own.value.number;\n"
                      f"\t\t}});\n\t\tt.join();\n{close}",
        }
        said = self.errors(refused | accepted)
        for name in refused:
            with self.subTest(name):
                self.assertEqual(1, len(said[name]), said[name])
                when = {"given": "after this hands it over: hand over a copy, or let the callback lock",
                        "guarded": "without this lock: let the callback lock the Mutex itself"}.get(
                            name, "while another thread uses it: pass it to a function that starts and joins the thread, ")
                self.assertRegex(said[name][0], f"error E0148: C can call a callback that changes '(page|own|window|last).*' "
                                                f"{when}")
        self.assertEqual({name: [] for name in accepted}, {name: said[name] for name in accepted})

    def test_c_calls_no_kept_callback_while_a_thread_uses_what_the_caller_gave(self):
        """The caller can have given C a callback that changes `page`."""
        body = "\ttry {{\n\t\t{};\n\t}} finally {{\n\t\tt.join();\n\t}}\n"
        thread = "(Page page) {\n\tvar t = spawn(() => page.number);\n"
        said = self.errors({
            "waits": thread + body.format("run_kept()"), "deep": thread + body.format("before(Page())"),
            "before": f"(Page page) {{\n\trun_kept();\n{READ}\trun_kept();\n"})
        for name in ("waits", "deep"):
            with self.subTest(name):
                self.assertEqual(1, len(said[name]), said[name])
                self.assertIn("error E0148: another thread uses 'page' until 't' is joined, and a callback that C "
                              "calls here can change that: join it first, or give it a copy", said[name][0])
        self.assertEqual([], said["before"])


if __name__ == "__main__":
    unittest.main()
