"""Functions that the target supplies: a package that says `@native` declares one with no code,
and the target's file has the code that a call of it becomes.

The Core package of tests/corpus stands in for the runtime package. Its `Vector<T>` keeps its
values in memory that C supplies, through the functions of its `Memory` module. The Gallery
package depends on it.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import re
import unittest

from manifests import here, manifest
from test_build import Workspace
from test_language import Case

CORE = manifest("Library.Core", prelude=True, native=True)
CLOCK = ("public @native i64 ticks();\n\npublic @native i64 sum(i64 a, i64 b);\n\n"
         "public class Clock {\n\tpublic @native static i64 now();\n}\n")
SUM = '\n@emit("{a} + {b}")\nnative Library.Core.Clock.sum;\n'
NOTE = ("class Note {\n\tpublic i64 pitch;\n\n\tpublic Note(i64 pitch) {\n\t\tself.pitch = pitch;\n\t}\n\n"
        "\t~Note() {\n\t\tConsole.print(0 - self.pitch);\n\t}\n}\n\n")
NO_CODE = f"error E0124: {here().partition('-')[0]} has no code for '{{}}', which only the target can supply"


class Native(Case):
    def gallery(self, *lines: str, before: str = "", target: str = "", **core: str) -> Workspace:
        """A Gallery program whose runtime package has these modules too, and whose own copy of
        the C target has `target` added."""
        workspace = self.workspace("Gallery")
        if target:
            with (workspace.own_language() / "targets" / "c.btrd").open("a") as file:
                file.write(target)
        workspace.add("Core", CORE, **core)
        workspace.main(*lines, before=before)
        return workspace

    def test_a_target_with_no_code_for_a_function_refuses_the_program_that_calls_it(self):
        later = "i64 later<T>(T n) {\n\treturn ticks();\n}\n\n"
        for expected, before, lines in (
                ("2:16: " + NO_CODE.format("ticks"), "", ["Console.print(ticks());"]),
                ("2:22: " + NO_CODE.format("Clock.now"), "", ["Console.print(Clock.now());"]),
                # In a generic function it is reported once, however many types the function is used with.
                ("2:9: " + NO_CODE.format("ticks"), later, ["i32 a = 1;", "i64 b = 2;", "Console.print(later(a) + later(b));"])):
            result = self.gallery(*lines, before=before, Clock=CLOCK).build()
            self.assertIsNone(result.executable)
            self.assertEqual(result.diagnostics, [f"Program.btrc:{expected}"])
        # A function that nothing calls needs no code.
        workspace = self.gallery("Console.print(sum(2, 3) * 2);", target=SUM, Clock=CLOCK)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["10"])
        self.assertIn('(int64_t)((uint64_t)(2 + 3) * (uint64_t)2)', workspace.c("Gallery.Program"))

    def test_a_template_names_the_functions_parameters(self):
        added = len((self.workspace().language / "targets" / "c.btrd").read_text().splitlines()) + 2
        for target, expected in (
                (SUM.replace("{b}", "{c}"), "'Library.Core.Clock.sum' has no parameter or type parameter 'c'"),
                (SUM.replace("@emit", "@when(T, integer) @emit"),
                 "@when names a type parameter of 'Library.Core.Clock.sum', then types and categories")):
            result = self.gallery("Console.print(sum(2, 3));", target=target, Clock=CLOCK).build()
            self.assertEqual(result.diagnostics, [f"error E0900: check Gallery.Program.main: targets/c.btrd:{added}: {expected}"])
        result = self.gallery("Console.print(sum(2, 3));", target=SUM + SUM, Clock=CLOCK).build()
        self.assertEqual(result.diagnostics, [f"error E0003: targets/c.btrd:{added + 3}: c already has a template for "
                                              f"'Library.Core.Clock.sum'"])

    def test_a_cell_is_used_where_it_is(self):
        gate = """import Library.Core.Concurrency.Atomic;
import Library.Core.Memory.Memory;
import Library.Core.Memory.Storage;

public class Gate {
	private AtomicCell<i32> state = @cell(i32(0));
	private Storage<AtomicCell<i32>> many = Storage.zeroed<AtomicCell<i32>>(4);
	private AtomicCell<i32>[2] pair = [@cell(i32(200)), @cell(i32(300))];
	private i64 asked = 0;

	private i64 next() {
		self.asked += 1;
		return self.asked - 1;
	}

	public i32 sum() {
		AtomicCell<i32> own = @cell(i32(100));
		self.state = @cell(i32(10));
		Memory.atomicStore(Memory.read(self.many.start, self.next()), i32(1), i32(MemoryOrder.Release));
		Memory.atomicStore(Memory.read(self.many.start, self.next()), i32(self.next()), i32(MemoryOrder.Release));
		i32 first = Memory.atomicLoad(Memory.read(self.many.start, 0), i32(MemoryOrder.Acquire));
		i32 second = Memory.atomicLoad(Memory.read(self.many.start, 1), i32(MemoryOrder.Acquire));
		Memory.atomicStore(self.pair[self.next() - 2], i32(2000), 0);
		first += Memory.atomicLoad(self.pair[0], 0) + Memory.atomicLoad(self.pair[1], 0);
		return first + second + Memory.atomicLoad(self.state, i32(MemoryOrder.Acquire)) + Memory.atomicLoad(own, 0);
	}
"""
        workspace = self.gallery("Console.print(Gate().sum());", before="import Library.Core.Gate;\n\n", Gate=gate + "}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["2313"])
        line, copied = gate.count("\n") + 1, "'AtomicCell<i32>' can't be copied, because the copy would be another cell"
        for method in ("AtomicCell<i32> given() { return self.state; }",
                       "AtomicCell<i32> given() { return Memory.read(self.many.start, 0); }",
                       "void given() { AtomicCell<i32> other = self.state; }",
                       "AtomicCell<i32> given() { return self.pair[0]; }",
                       "void given(Gate other) { self.pair = other.pair; }",
                       "void given(Gate other) { self.state = other.state; }",
                       "static void take(AtomicCell<i32> cell) { }\n\tvoid given() { Gate.take(self.state); }"):
            result = self.gallery("Console.print(true);", Gate=f"{gate}\t{method}\n}}\n").build()
            self.assertEqual(len(result.diagnostics), 1, (method, result.diagnostics))
            self.assertRegex(result.diagnostics[0], (
                rf"Gate.btrc:({line}|{line + 1}):\d+: error E0108: 'AtomicCell<i32>(\[2\])?'{copied[17:]}"))
        # A generic function that copies its `T` can't have one either, and the error is where it gets it.
        two = f"{gate}\tstatic void same<T>(Storage<T> all) {{ T first = Memory.read(all.start, 0); }}\n\tMETHOD\n}}\n"
        for method, errors in (("void given(Storage<i32> all) { Gate.same(all); }", []),
                               ("void given() { Gate.same(self.many); }", [
                                   f"E0108: 'Gate.same' can't be used with 'AtomicCell<i32>': {copied}: use it where it is"])):
            result = self.gallery("Console.print(true);", Gate=two.replace("METHOD", method)).build()
            self.assertEqual([re.sub(r".*?error (.*?)( \(.*)?$", r"\1", each) for each in result.diagnostics], errors)

    def test_a_function_that_the_target_supplies_has_no_body(self):
        workspace = self.gallery("Console.print(1 < 2);", Clock="public @native i64 ticks() {\n\treturn 1;\n}\n")
        self.assertEqual(workspace.build().diagnostics, ["../Core/Clock.btrc:1:28: error E0001: expected ';', found '{'"])
        workspace = self.gallery("Console.print(1 < 2);", Clock="public i64 ticks();\n")
        self.assertEqual(workspace.build().diagnostics, ["../Core/Clock.btrc:1:19: error E0001: expected '{', found ';'"])

    def test_an_object_from_a_field_passed_to_a_native_function_is_kept_in_a_temporary(self):
        holder = NOTE + "class Holder {\n\tpublic Note item;\n\tpublic Holder(Note item) { self.item = item; }\n}\n\n"
        peek = "public @native i64 peek<T>(T value);\n"
        target = '\n@emit("((void)({value}), (int64_t)7)")\nnative Library.Core.Peek.peek;\n'
        workspace = self.gallery("Holder h = Holder(Note(5));", "Note local = Note(6);",
                                 "Console.print(peek(h.item));", "Console.print(peek(local));",
                                 "Console.print(peek(Note(8)));",
                                 before=holder, target=target, Peek=peek)
        result = workspace.build()
        self.assertEqual((result.diagnostics, workspace.output(result)), ([], ["7", "7", "7", "-8", "-6", "-5"]))
        c = workspace.c("Gallery.Program")
        self.assertIn("Gallery__Program__Note__store__(&temporary__4, Gallery__Program__Note__retain__(h->item))", c)
        self.assertIn("Gallery__Program__Note__store__(&temporary__4, NULL)", c)
        self.assertIn("((void)(local), (int64_t)7)", c)
        self.assertIn("Gallery__Program__Note * call__5 = Gallery__Program__Note__Note(8);", c)
        self.assertIn("Gallery__Program__Note__release__(call__5);", c)
        self.assertNotIn("Gallery__Program__Note__retain__(call__5)", c)


if __name__ == "__main__":
    unittest.main()
