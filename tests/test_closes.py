"""Tests for `@closes` linear resource obligation tracking (`E0141`, `E0122`)."""

from __future__ import annotations

import unittest

from test_language import Case
from test_stdlib_gpu import _build_gpu_prog, _run_gpu_prog


FENCE = """
class GPUFence {
    public i64 id;
    public GPUFence(i64 id) { self.id = id; }
    @noThrow public i64 tag() { return self.id; }
    @closes @noThrow public void wait(i64 ms) { i64 x = ms; }
    @closes @noThrow public void close() {}
    @closes @noThrow public void finish() { self.close(); }
}

@noThrow GPUFence openFence(i64 id) { return GPUFence(id); }
@noThrow GPUFence? maybeFence(bool ok, i64 id) { return ok ? GPUFence(id) : null; }
void mayFail(bool fail) { if (fail) { throw Error("boom"); } }
@noThrow void safeStep(GPUFence f) { i64 t = f.tag(); }
"""


class ClosesCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code, *lines, before="", contains="", corpus="Gallery", **modules):
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        if contains:
            self.assertTrue(any(contains in d for d in result.diagnostics),
                            f"expected {contains!r} in {result.diagnostics}")


class ClosesObligations(ClosesCase):
    def test_valid_close_wait_return_store_optional_and_try_finally(self):
        extra = """
class Holder {
    public GPUFence? saved = null;
    public Holder() {}
}

@noThrow void adopt(@closes GPUFence f) {
    f.close();
}

@noThrow GPUFence passThrough() {
    var f = openFence(5);
    safeStep(f);
    return f;
}
"""
        self.prints(
            ["1", "2", "3", "4", "5", "6", "7", "done"],
            # Direct close, alternate @closes method wait, @closes delegating to self.close()
            "var f1 = openFence(1);",
            "Console.print(f1.tag());",
            "f1.close();",
            "var f2 = openFence(2);",
            "Console.print(f2.tag());",
            "f2.wait(100);",
            "var f3 = openFence(3);",
            "Console.print(f3.tag());",
            "f3.finish();",
            # Reassign after closing
            "f1 = openFence(4);",
            "Console.print(f1.tag());",
            "adopt(f1);",
            # Returned resource
            "var f5 = passThrough();",
            "Console.print(f5.tag());",
            "f5.close();",
            # Stored in a field
            "var h = Holder();",
            "var f6 = openFence(6);",
            "h.saved = f6;",
            "Console.print(f6.tag());",
            # Optional @closes: null init, if != null, optional call ?.close()
            "GPUFence? opt = null;",
            "if (true) { opt = maybeFence(true, 7); }",
            "if (opt != null) { Console.print(opt.tag()); opt.close(); }",
            "var opt2 = maybeFence(false, 8);",
            "opt2?.close();",
            # Throwing call protected by try/finally
            "var f9 = openFence(9);",
            "try { mayFail(false); } finally { f9.close(); }",
            # Chained immediate close on temporary
            "openFence(10).close();",
            'Console.print("done");',
            before=FENCE + extra,
        )

    def test_interface_and_inheritance_closes_preservation(self):
        ok_code = """
interface ICloseable {
    @closes @noThrow void close();
}

class Pipe implements ICloseable {
    public i64 fd;
    public Pipe(i64 fd) { self.fd = fd; }
    @closes @noThrow public void close() {}
}

class SubPipe extends Pipe {
    public SubPipe(i64 fd) { super(fd); }
    @closes @noThrow public override void close() {}
}
"""
        self.prints(
            ["ok"],
            "ICloseable r = SubPipe(3);",
            "r.close();",
            'Console.print("ok");',
            before=ok_code,
        )
        # Missing @closes on interface impl -> E0141
        self.reports_code(
            "E0141", "Console.print(i64(1));",
            before="interface IC { @closes void close(); }\n"
                   "class Bad implements IC { public void close() {} }\n",
        )
        # Adding @closes on interface impl that didn't have it -> E0141
        self.reports_code(
            "E0141", "Console.print(i64(1));",
            before="interface IC { void ping(); }\n"
                   "class Bad implements IC { @closes public void ping() {} }\n",
        )
        # Missing @closes on subclass override -> E0141
        self.reports_code(
            "E0141", "Console.print(i64(1));",
            before="class Base { @closes public void close() {} }\n"
                   "class Sub extends Base { public override void close() {} }\n",
        )
        # Mismatched @closes parameter on override -> E0141
        self.reports_code(
            "E0141", "Console.print(i64(1));",
            before=FENCE + "class Base { public void take(@closes GPUFence f) { f.close(); } }\n"
                           "class Sub extends Base { public override void take(GPUFence f) {} }\n",
        )

    def test_rejects_leaks_on_all_paths_overwrites_throws_and_discards(self):
        # Forgotten at function end
        self.reports_code("E0141", "var f = openFence(1);", before=FENCE)
        # Forgotten at inner block exit
        self.reports_code("E0141", "{ var f = openFence(1); }", before=FENCE)
        # Forgotten on one branch of if/else
        self.reports_code("E0141", "var f = openFence(1);", "if (true) { f.close(); }", before=FENCE)
        # Forgotten on early return
        self.reports_code(
            "E0141", "var f = openFence(1);", "if (true) { return; }", "f.close();", before=FENCE,
        )
        # Forgotten on throwing call without try/finally
        self.reports_code(
            "E0141", "var f = openFence(1);", "mayFail(false);", "f.close();", before=FENCE,
            contains="if an error occurs",
        )
        # Overwritten while open
        self.reports_code(
            "E0141", "var f = openFence(1);", "f = openFence(2);", "f.close();", before=FENCE,
            contains="overwritten",
        )
        # Discarded temporary returning @closes type
        self.reports_code("E0141", "openFence(1);", before=FENCE)
        # Passed fresh temporary to non-@closes parameter
        variable = "or have the 'GPUFence' in a variable and close it"
        self.reports_code("E0141", "safeStep(openFence(1));", before=FENCE,
                          contains="'safeStep' doesn't close the 'GPUFence' that it gets here: mark its parameter 'f' "
                                   f"with '@closes' and close it there, {variable}")
        stage = "class Stage { %s GPUFence dev; Stage(%s GPUFence dev) { self.dev = dev; } %s }\n"
        self.reports_code("E0141", "Stage s = Stage(openFence(1));", before=FENCE + stage % ("private", "", ""),
                          contains="'Stage' doesn't close the 'GPUFence' that it gets here: mark its parameter 'dev' and "
                                   f"the field that keeps it with '@closes', {variable}")
        self.reports_code("E0141", "step(openFence(1));", before=FENCE + "void step(GPUFence? fence) {}\n",
                          contains="'step' doesn't close the 'GPUFence' that it gets here: mark its parameter 'fence' ")
        # The marks alone aren't enough: the class needs code that closes the field, and what has the object calls it.
        marked = FENCE + stage % ("@closes private", "@closes", "")
        self.reports_code("E0141", "Stage s = Stage(openFence(1));", before=marked,
                          contains="'Stage' has nothing that closes 'dev'")
        closing = stage % ("@closes private", "@closes", "@closes @noThrow void close() { self.dev.close(); }")
        self.prints([], "Stage s = Stage(openFence(1));", "s.close();", before=FENCE + closing)
        # Callee with @closes parameter forgets to close it
        self.reports_code(
            "E0141", "var f = openFence(1);", "badAdopt(f);",
            before=FENCE + "void badAdopt(@closes GPUFence f) {}\n",
        )
        # Unclosed resource inside loop iteration
        self.reports_code(
            "E0141",
            "for (i64 i = 0; i < 3; i += 1) { var f = openFence(i); if (i == 1) { continue; } f.close(); }",
            before=FENCE,
        )
        # Unclosed optional @closes
        self.reports_code("E0141", "var f = maybeFence(true, 1);", before=FENCE)

    def test_rejects_double_close_use_after_close_borrowed_close_and_misuse(self):
        # Double close
        self.reports_code("E0141", "var f = openFence(1);", "f.close();", "f.close();", before=FENCE)
        # Use after close
        self.reports_code("E0141", "var f = openFence(1);", "f.close();", "Console.print(f.tag());", before=FENCE)
        # Maybe-closed then closed again
        self.reports_code(
            "E0141", "var f = openFence(1);", "if (true) { f.close(); }", "f.close();", before=FENCE,
        )
        # Closing inside loop without breaking -> double close on 2nd iteration
        self.reports_code(
            "E0141", "var f = openFence(1);", "for (i64 i = 0; i < 2; i += 1) { f.close(); }", before=FENCE,
        )
        # Closing a borrowed non-@closes parameter
        self.reports_code(
            "E0141", "var f = openFence(1);", "badClose(f);", "f.close();",
            before=FENCE + "void badClose(GPUFence f) { f.close(); }\n",
        )
        # Capturing an open @closes local in a closure
        self.reports_code(
            "E0141", "var f = openFence(1);", "var cb = () => { Console.print(f.tag()); };", "f.close();",
            before=FENCE,
        )
        # @closes parameter on non-@closes type
        self.reports_code("E0141", "bad(i64(1));", before="void bad(@closes i64 x) {}\n")
        # A field marked @closes needs an owner that closes it.
        self.reports_code("E0141", "var c = C();", before="class C { @closes public i64 x = 0; }\n",
                          contains="'C' has nothing that closes 'x'")
        # A static method, constructor or destructor can't carry @closes, and a method can only have it once.
        self.reports_code("E0122", "var c = C();", before="class C { @closes public static void f() {} }\n")
        self.reports_code("E0122", "var c = C();", before="class C { @closes public C() {} }\n")
        self.reports_code("E0122", "var c = C();", before="class C { @closes ~C() {} }\n")
        self.reports_code("E0122", "var c = C();", before="class C { @closes @closes public void f() {} }\n")

    def test_a_lambda_can_use_an_open_object_where_nothing_keeps_the_lambda(self):
        asks = FENCE + """
        class Keep { public Function<i64()>? work = null; }
        i64 ask(Function<i64()> work) { return work(); }
        i64 twice(Function<i64()> work) { return ask(work) + ask(() => work() + 1); }
        i64 keep(Keep keep, Function<i64()> work) { keep.work = work; return 1; }
        i64 later(Keep to, Function<i64()> work) { return keep(to, () => work()); }
        interface IRun { i64 run(Function<i64()> work); }
        class Now implements IRun { public i64 run(Function<i64()> work) { return work(); } }
        class Late implements IRun {
            Keep keep = Keep();
            public i64 run(Function<i64()> work) { self.keep.work = work; return 1; }
        }
        """
        start, end = ("Keep to = Keep();", "var f = openFence(4);", "try {"), ("} finally { f.close(); }",)
        self.prints(["4", "9", "4", "4"], *start, "Console.print(ask(() => f.tag()));", "Console.print(twice(() => f.tag()));",
                    "Console.print(Now().run(() => f.tag()));", "Console.print(ask(() => ask(() => f.tag())));", *end,
                    before=asks)
        for line, text in (("keep(to, () => f.tag());", "'keep' can keep the closure that has it"),
                           ("later(to, () => f.tag());", "'later' can keep the closure that has it"),
                           ("IRun some = Now(); some.run(() => f.tag());", "'IRun.run' can keep the closure that has it"),
                           ("ask(() => { to.work = () => f.tag(); return 1; });", "'f' must be closed here, not captured"),
                           ("ask(() => { f.close(); return 1; });", "only the code that has to close this object can"),
                           ("ask(() => { f.finish(); return 1; });", "only the code that has to close this object can")):
            with self.subTest(line):
                self.reports_code("E0141", *start, line, *end, before=asks, contains=text)

    def test_a_list_can_not_drop_an_object_that_has_to_be_closed(self):
        # Only the check of `Vector.clear` for a type with @closes finds it, and the error is where the program calls it.
        empty = "void empty(Vector<GPUFence> all) {\n\tall.clear();\n}\n"
        self.reports_code("E0141", "Vector<GPUFence> all = [];", "empty(all);", before=FENCE + empty,
                          contains="error E0141: 'Vector.clear' can't be used with 'GPUFence': 'ended' must be closed")

    def test_a_type_parameter_can_say_that_the_object_is_taken(self):
        kept = """
class Room<T> {
    public const T door;
    public i64 number = 0;
    @noThrow public Room(@closes T door) { self.door = door; }
}

class Hall<T> {
    public const T door;
    public Hall(@closes T door) { check(1); self.door = door; }
}

class Shed<T> {
    public const T door;
    @noThrow public Shed(T door) { self.door = door; }
}

void check(i64 number) {
    if (number < 0) { throw StateError("no"); }
}

Room<T> room<T>(@closes T door) { return Room<T>(door); }

void shed<T>(Function<T()> make) {
    T door = make();
    var kept = Shed<T>(door);
    check(1);
}
"""
        # A type with nothing to close is as it was, and a second use of what a room has taken is an error.
        self.prints(["7 true"], "u32 plain = 7;", "Room<u32> number = room<u32>(plain);",
                    "Room<GPUFence> held = room<GPUFence>(openFence(5));",
                    'Console.print(f"{number.door} {held.number == 0}");', before=FENCE + kept)
        self.reports_code("E0141", "GPUFence f = openFence(5);", "Room<GPUFence> held = room<GPUFence>(f);", "f.finish();",
                          before=FENCE + kept, contains="'f' was already closed")
        # An error between taking and keeping would lose it.
        self.prints(["7"], "Console.print(Hall<u32>(7).door);", before=FENCE + kept)
        self.reports_code("E0141", "Hall<GPUFence> held = Hall<GPUFence>(openFence(5));", before=FENCE + kept,
                          contains="'door' may not be closed if an error occurs")
        # Without the word it's refused for a type that has something to close, and the error names the word.
        self.prints(["ok"], "shed<u32>(() => 7);", 'Console.print("ok");', before=FENCE + kept)
        self.reports_code("E0141", "shed<GPUFence>(() => openFence(5));", before=FENCE + kept,
                          contains="what keeps it says '@closes' on that parameter")

    def test_soundness_compound_conditions_try_scope_loops_callables_and_moves(self):
        # Valid closure factory returning @closes resource when closed, and valid move transfer.
        self.prints(
            ["1", "2"],
            "Function<GPUFence()> factory = () => openFence(1);",
            "var f1 = factory();",
            "Console.print(f1.tag());",
            "f1.close();",
            "var a = openFence(2);",
            "var b = a;",
            "Console.print(b.tag());",
            "b.close();",
            before=FENCE,
        )
        # Compound && / || must not mark optional @closes ABSENT on unguaranteed paths.
        self.reports_code("E0141", "bool cond2 = false;", "GPUFence? opt = maybeFence(true, 1);",
                          "if (opt != null && cond2) { opt.close(); }", before=FENCE)
        self.reports_code("E0141", "bool cond2 = true;", "GPUFence? opt = maybeFence(true, 1);",
                          "if (opt == null || cond2) { return; }", "opt.close();", before=FENCE)
        # try-scoped local leaked on caught throw must be rejected.
        self.reports_code("E0141",
                          "try { var f = openFence(1); mayFail(true); f.close(); } catch (IError e) {}",
                          before=FENCE)
        # Multi-iteration loop shift overwrite must reach fixpoint and reject.
        self.reports_code("E0141",
                          "GPUFence? a = null; GPUFence? b = null;",
                          "for (i64 i = 0; i < 3; i += 1) { b = a; a = openFence(i); }",
                          "if (a != null) { a.close(); }",
                          before=FENCE)
        # Closure calls returning @closes types must track discard and unclosed result.
        self.reports_code("E0141", "Function<GPUFence()> factory = () => openFence(1);", "factory();", before=FENCE)
        self.reports_code("E0141", "Function<GPUFence()> factory = () => openFence(1);",
                          "var f = factory();", before=FENCE)
        # Bound method value on @closes method and function value on @closes parameter must be rejected.
        self.reports_code("E0141", "var f = openFence(1);", "var cb = f.close;", before=FENCE)
        self.reports_code("E0141", "var fn = adopt;",
                          before=FENCE + "@noThrow void adopt(@closes GPUFence f) { f.close(); }\n")
        # Move transfer marks source closed, rejecting use-after-move and double-close.
        self.reports_code("E0141", "var a = openFence(1);", "var b = a;", "b.close();",
                          "Console.print(a.tag());", before=FENCE)
        self.reports_code("E0141", "var a = openFence(1);", "var b = a;", "b.close();", "a.close();", before=FENCE)

    def test_a_destructor_closes_its_own_object_once(self):
        port = """
class Port {
	private bool isOpen = true;
	public Port() {}
	~Port() { BODY }
	@noThrow public void check() { Console.print("check"); }
	@closes @noThrow public void close() {
		if (self.isOpen) { Console.print("closed"); }
		self.isOpen = false;
	}
}
"""
        lines = "Port port = Port();", "port.close();", 'Console.print("end");'
        self.prints(["closed", "end", "check"], *lines, before=port.replace("BODY", "self.check(); self.close();"))
        for body in ("self.close(); self.check();", "self.close(); self.isOpen = true;", "self.close(); self.close();",
                     "if (self.isOpen) { self.close(); } self.close();"):
            with self.subTest(body):
                self.reports_code("E0141", *lines, before=port.replace("BODY", body), contains="'self' was already closed")

    def test_a_class_closes_the_file_in_its_field(self):
        log = """import Library.System.File;

class Log {
	@closes private File file;

	Log(@closes File file) { self.file = file; }

	void add(string text) { self.file.writeAll(text.toBytes()); }

	void start(string path) {
		File next = File.openWrite(path);
		self.file.close();
		self.file = next;
	}

	@closes @noThrow void close() { self.file.close(); }

	@closes void finish(string text) {
		try { self.add(text); } finally { self.close(); }
	}
}
"""
        self.assertEqual(_run_gpu_prog(log + """
void main() {
	Log log = Log(File.openWrite("a.txt"));
	try {
		log.add("one");
		log.start("b.txt");
		log.add("two");
	} finally { log.close(); }
	Console.print(File.readText("a.txt") + File.readText("b.txt"));
	File.remove("a.txt");
	File.remove("b.txt");
}
"""), ["onetwo"])
        wrong = {
            "	@closes void leaves() { }": "'self.file' must be closed before leaving this function",
            "	@closes void fails() { self.add(\"\"); self.file.close(); }": "'self.file' may not be closed if an error occurs",
            "	@closes void twice() { self.file.close(); self.close(); }": "'self.file' was already closed",
            "	void replaces() { self.file = File.openWrite(\"c\"); }": "'self.file' must be closed before being overwritten",
            "	void stops() { self.file.close(); }":
                "'self.file' is closed before leaving this function: only a function with '@closes' can leave it so",
            "	void reopens() { self.file.close(); self.file = File.openWrite(\"c\"); }":
                "'self.file' is closed if an error occurs: only a function with '@closes' can leave it so",
            "	File gives() { File now = self.file; return now; }":
                "'self.file' belongs to its object, which has to close it: no other code can close, keep or replace it",
            "	void lends() { Function<void()> end = () => self.file.close(); end(); }": "'file' belongs to its object",
            "	void other(Log log) { log.file.close(); }": "'file' belongs to its object",
            "	void takes(File file) { self.file.close(); self.file = file; }":
                "'file' is borrowed: mark parameter 'file' with '@closes'",
            "}\nclass Two extends Log {\n	@closes private File more;\n	Two(@closes File file, @closes File more) { "
            "super(file); self.more = more; }\n	@closes void end() { self.more.close(); super.close(); }":
                "'Two' needs its own 'close', since it has a field to close",
        }
        folder, result = _build_gpu_prog(log.rstrip()[:-1] + "\n".join(wrong) + "\n}\n\nvoid main() {}\n")
        folder.cleanup()
        said, first = {}, len(log.splitlines())
        for each in result.diagnostics:
            said.setdefault(int(each.split(":")[1]), []).append(each)
        for code, message in wrong.items():
            with self.subTest(code):
                lines = [each for at in range(first, first + code.count("\n") + 1) for each in said.get(at, ())]
                self.assertTrue(any(message in each for each in lines), (first, lines, result.diagnostics))
            first += code.count("\n") + 1
        folder, result = _build_gpu_prog("import Library.System.File;\n\nclass Half {\n	@closes private File file = "
                                         "File.openWrite(\"c\");\n}\nstruct Pair {\n	@closes File file;\n}\n\nvoid main() {}\n")
        folder.cleanup()
        self.assertEqual(result.diagnostics, [
            "Main.btrc:3:7: error E0141: 'Half' has nothing that closes 'file'",
            "Main.btrc:7:2: error E0122: '@closes' is for a function or a field of an object, or a parameter"])

    def test_a_class_closes_the_texture_that_its_field_can_have(self):
        canvas = """import Library.GPU.Device;
import Library.GPU.Format;

class Canvas {
	private const GPUDevice device;
	@closes private GPUTexture? texture = null;

	Canvas(GPUDevice device) { self.device = device; }

	~Canvas() {
		GPUTexture? last = self.texture;
		if (last != null) { last.close(); }
	}

	/// Whether that needed another texture.
	bool resize(i32 width) {
		GPUTexture? old = self.texture;
		if (old != null) {
			if (old.width == width) { return false; }
			old.close();
			self.texture = null;
		}
		self.texture = self.device.createTexture(width, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED);
		return true;
	}

	void ready() {
		GPUTexture? now = self.texture;
		if (now == null) {
			now = self.device.createTexture(8, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED);
			self.texture = now;
		}
		Console.print(now.width);
	}
}

void main() {
	GPUDevice device = GPUDevice.createSoftware();
	try {
		Canvas canvas = Canvas(device);
		canvas.ready();
		Console.print(f"{canvas.resize(8)} {canvas.resize(16)}");
		canvas.ready();
	} finally { device.close(); }
}
"""
        self.assertEqual(_run_gpu_prog(canvas), ["8", "false true", "16"])
        for old, new, message in (
                ("			old.close();\n", "", "'self.texture' must be closed before being overwritten"),
                ("if (last != null) { last.close(); }", "", "'self.texture' must be closed before leaving this function")):
            with self.subTest(message):
                self.assertEqual(canvas.count(old), 1)
                folder, result = _build_gpu_prog(canvas.replace(old, new))
                folder.cleanup()
                self.assertTrue(any("E0141" in each and message in each for each in result.diagnostics), result.diagnostics)


if __name__ == "__main__":
    unittest.main()
