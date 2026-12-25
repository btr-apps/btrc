"""Structured errors, checked division/remainder, runtime casts, ARC unwinding, and C ABI.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_errors.py
"""

import unittest

from test_build import run_program
from test_language import Case


class Errors(Case):
    """throw, try/catch/finally, checked / and %, Storage/Vector/string errors, and `as Type?`."""

    NOTE = (
        "class Note {\n"
        "\tpublic i64 id;\n"
        "\tpublic Note(i64 id) {\n"
        "\t\tself.id = id;\n"
        "\t}\n"
        "\t~Note() {\n"
        "\t\tConsole.print(-self.id);\n"
        "\t}\n"
        "}\n\n"
    )

    def run_program(self, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        proc = run_program(result.executable)
        return workspace, proc

    def test_a_checked_division_leaves_its_throw_out_of_the_function_that_uses_it(self):
        lines = [f"try {{ Console.print({call}); }} catch (IError error) {{ Console.print(error.message()); }}"
                 for call in ("half(9, 2)", "half(9, 0)", "rest(9, 2)", "rest(9, 0)")]
        workspace = self.prints(["4", "division by zero", "1", "remainder by zero"], *lines, before="""
i64 half(i64 all, i64 by) { return all / by; }
u32 rest(u32 all, u32 by) { return all % by; }
""", corpus="Gallery")
        written = workspace.c("Gallery.Program")
        self.assertIn("divisionByZero", written)
        self.assertIn("remainderByZero", written)
        self.assertNotIn("ArithmeticError__ArithmeticError", written)

    def test_a_program_s_own_failed_and_call_are_apart_from_those_of_a_call_that_throws(self):
        """The target writes `failed__1` and `call__1` beside a call that can throw."""
        self.prints(["49"], "Console.print(pick([4, 5], 1));", before="""
i64 pick(Vector<i64> numbers, i64 at) {
	i64 failed = 1;
	i64 call = 2;
	i64 old = 3;
	i64 temporary = 4;
	i64 found = numbers[at];
	{
		i64 failed = 10;
		i64 call = 20;
		found = found + numbers[at - 1] + failed + call;
	}
	return found + failed + call + old + temporary;
}
""", corpus="Gallery")

    def test_throw_try_catch_finally_and_multi_catch(self):
        helper = (
            "public class FileError implements IError {\n"
            "\tpublic string path;\n"
            "\tpublic FileError(string path) {\n"
            "\t\tself.path = path;\n"
            "\t}\n"
            "\t@send public string message() {\n"
            "\t\treturn f\"file:{self.path}\";\n"
            "\t}\n"
            "}\n\n"
            "public i64 failWith(i64 kind) {\n"
            "\tif (kind == 1) {\n"
            "\t\tthrow ArithmeticError(\"bad math\");\n"
            "\t}\n"
            "\tif (kind == 2) {\n"
            "\t\tthrow FileError(\"a.txt\");\n"
            "\t}\n"
            "\tif (kind == 3) {\n"
            "\t\tIError inner = ArithmeticError(\"root\");\n"
            "\t\tthrow Error(\"wrapped\", inner);\n"
            "\t}\n"
            "\treturn 42;\n"
            "}\n"
        )
        before = (
            "import Gallery.Helper;\n\n"
            "string probe(i64 kind) {\n"
            "\ttry {\n"
            "\t\ti64 v = failWith(kind);\n"
            "\t\treturn f\"ok:{v}\";\n"
            "\t} catch (ArithmeticError e) {\n"
            "\t\treturn f\"arith:{e.message()}\";\n"
            "\t} catch (Error e) {\n"
            "\t\tIError? c = e.cause;\n"
            "\t\tstring tail = c != null ? c.message() : \"none\";\n"
            "\t\treturn f\"err:{e.message()}:{tail}\";\n"
            "\t} catch (IError e) {\n"
            "\t\treturn f\"ierr:{e.message()}\";\n"
            "\t}\n"
            "}\n\n"
            "void rethrower() {\n"
            "\ttry {\n"
            "\t\tfailWith(1);\n"
            "\t} catch (ArithmeticError e) {\n"
            "\t\tConsole.print(\"caught-inner\");\n"
            "\t\tthrow e;\n"
            "\t} finally {\n"
            "\t\tConsole.print(\"inner-finally\");\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["ok:42", "arith:bad math", "ierr:file:a.txt", "err:wrapped:root",
             "caught-inner", "inner-finally", "outer:bad math", "fin-only", "caught-fin-only"],
            "Console.print(probe(0));",
            "Console.print(probe(1));",
            "Console.print(probe(2));",
            "Console.print(probe(3));",
            "try {",
            "\trethrower();",
            "} catch (IError e) {",
            "\tConsole.print(f\"outer:{e.message()}\");",
            "}",
            "try {",
            "\ttry {",
            "\t\tthrow Error(\"fin-pass\");",
            "\t} finally {",
            "\t\tConsole.print(\"fin-only\");",
            "\t}",
            "} catch (Error e) {",
            "\tConsole.print(\"caught-fin-only\");",
            "}",
            before=before, corpus="Gallery", Helper=helper)

    def test_unhandled_error_prints_to_stderr_and_exits_one(self):
        _, proc = self.run_program('throw Error("kaboom");')
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr.splitlines(), ["unhandled error: kaboom"])
        # Nested try/catch inside finally must preserve the outer error's reporter.
        before = (
            "class Custom implements IError {\n"
            "\t@send public string message() { return \"custom-boom\"; }\n"
            "}\n\n"
        )
        _, proc2 = self.run_program(
            "try {",
            "\tthrow Custom();",
            "} finally {",
            "\ttry {",
            '\t\tthrow ArithmeticError("ignored");',
            "\t} catch (ArithmeticError e) {",
            '\t\tConsole.print("inner-handled");',
            "\t}",
            "}",
            before=before)
        self.assertEqual(proc2.returncode, 1)
        self.assertEqual(proc2.stdout.splitlines(), ["inner-handled"])
        self.assertEqual(proc2.stderr.splitlines(), ["unhandled error: custom-boom"])

    def test_finally_control_flow_matrix(self):
        before = (
            self.NOTE +
            "i64 returnWithFinally() {\n"
            "\ttry {\n"
            "\t\treturn 10;\n"
            "\t} finally {\n"
            "\t\tConsole.print(i64(99));\n"
            "\t}\n"
            "}\n\n"
            "Note finallyOverridesReturn() {\n"
            "\ttry {\n"
            "\t\treturn Note(1);\n"
            "\t} finally {\n"
            "\t\treturn Note(2);\n"
            "\t}\n"
            "}\n\n"
            "i64 finallyOverridesThrow() {\n"
            "\ttry {\n"
            "\t\tNote n = Note(3);\n"
            "\t\tthrow Error(\"swallowed\");\n"
            "\t} finally {\n"
            "\t\treturn 77;\n"
            "\t}\n"
            "}\n\n"
            "void nestedFinally() {\n"
            "\tfor (i64 i = 0; i < 4; i++) {\n"
            "\t\ttry {\n"
            "\t\t\ttry {\n"
            "\t\t\t\tif (i == 1) {\n"
            "\t\t\t\t\tcontinue;\n"
            "\t\t\t\t}\n"
            "\t\t\t\tif (i == 3) {\n"
            "\t\t\t\t\tbreak;\n"
            "\t\t\t\t}\n"
            "\t\t\t\tConsole.print(i);\n"
            "\t\t\t} finally {\n"
            "\t\t\t\tConsole.print(i + 100);\n"
            "\t\t\t}\n"
            "\t\t} finally {\n"
            "\t\t\tConsole.print(i + 200);\n"
            "\t\t}\n"
            "\t}\n"
            "}\n\n"
            "void switchAndInnerLoop() {\n"
            "\tfor (i64 i = 0; i < 2; i++) {\n"
            "\t\tswitch (i) {\n"
            "\t\t\tcase 0:\n"
            "\t\t\t\ttry {\n"
            "\t\t\t\t\ti64 k = 0;\n"
            "\t\t\t\t\twhile (k < 5) {\n"
            "\t\t\t\t\t\tif (k == 1) {\n"
            "\t\t\t\t\t\t\tbreak;\n"
            "\t\t\t\t\t\t}\n"
            "\t\t\t\t\t\tk++;\n"
            "\t\t\t\t\t}\n"
            "\t\t\t\t\tConsole.print(k + 50);\n"
            "\t\t\t\t\tcontinue;\n"
            "\t\t\t\t} finally {\n"
            "\t\t\t\t\tConsole.print(i64(60));\n"
            "\t\t\t\t}\n"
            "\t\t\tdefault:\n"
            "\t\t\t\tConsole.print(i + 70);\n"
            "\t\t}\n"
            "\t\tConsole.print(i + 80);\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["99", "10", "-1", "2", "-2", "-3", "77",
             "0", "100", "200", "101", "201", "2", "102", "202", "103", "203",
             "51", "60", "71", "81"],
            "Console.print(returnWithFinally());",
            "{",
            "\tNote got = finallyOverridesReturn();",
            "\tConsole.print(got.id);",
            "}",
            "Console.print(finallyOverridesThrow());",
            "nestedFinally();",
            "switchAndInnerLoop();",
            before=before, corpus="Gallery")

    def test_arc_unwind_releases_everything_without_leaks(self):
        before = (
            self.NOTE +
            "Note failNote(i64 id) {\n"
            "\tNote tmp = Note(id);\n"
            "\tthrow Error(\"nope\");\n"
            "}\n\n"
            "bool failBool(i64 id) {\n"
            "\tNote tmp = Note(id);\n"
            "\tthrow Error(\"bool-nope\");\n"
            "}\n\n"
            "string failStr(i64 id) {\n"
            "\tNote tmp = Note(id);\n"
            "\tthrow Error(\"str-nope\");\n"
            "}\n\n"
            "void takeThree(Note a, Note b, Note c) {\n"
            "\tConsole.print(a.id + b.id + c.id);\n"
            "}\n\n"
            "class WithBodyFail {\n"
            "\tpublic Note a = Note(20);\n"
            "\tpublic WithBodyFail() {\n"
            "\t\tthrow Error(\"ctor-body\");\n"
            "\t}\n"
            "\t~WithBodyFail() {\n"
            "\t\tConsole.print(i64(9999));\n"
            "\t}\n"
            "}\n\n"
            "class WithFieldFail {\n"
            "\tpublic Note first = Note(21);\n"
            "\tpublic Note second = failNote(22);\n"
            "\t~WithFieldFail() {\n"
            "\t\tConsole.print(i64(9998));\n"
            "\t}\n"
            "}\n\n"
            "class Parent {\n"
            "\tpublic Note p;\n"
            "\tpublic Parent(Note p) {\n"
            "\t\tself.p = p;\n"
            "\t}\n"
            "\t~Parent() {\n"
            "\t\tConsole.print(i64(9997));\n"
            "\t}\n"
            "}\n\n"
            "class Child extends Parent {\n"
            "\tpublic Note c = Note(24);\n"
            "\tpublic Child(bool badSuper) {\n"
            "\t\tsuper(badSuper ? failNote(23) : Note(25));\n"
            "\t\tthrow Error(\"child-fail\");\n"
            "\t}\n"
            "\t~Child() {\n"
            "\t\tConsole.print(i64(9996));\n"
            "\t}\n"
            "}\n\n"
        )
        # Note destructors print -id; partial ctors must NOT print 9996..9999!
        self.prints(
            ["-2", "-1", "caught-args",
             "-4", "-3", "caught-list",
             "-6", "-5", "caught-fstr",
             "-7", "caught-and",
             "-8", "caught-while",
             "-20", "caught-body",
             "-22", "-21", "caught-field",
             "-23", "caught-super",
             "-24", "-25", "caught-child"],
            # Multi-arg call unwind releases earlier arg Note(1) and callee local Note(2).
            "try {",
            "\ttakeThree(Note(1), failNote(2), Note(99));",
            "} catch (IError e) {",
            '\tConsole.print("caught-args");',
            "}",
            # List literal unwind releases already-pushed Note(3).
            "try {",
            "\tVector<Note> xs = [Note(3), failNote(4)];",
            "\tConsole.print(xs.length);",
            "} catch (IError e) {",
            '\tConsole.print("caught-list");',
            "}",
            # f-string unwind releases StringBuilder and earlier temporaries.
            "try {",
            '\tNote holder = Note(5);',
            '\tstring s = f"id={holder.id}:{failStr(6)}";',
            "\tConsole.print(s);",
            "} catch (IError e) {",
            '\tConsole.print("caught-fstr");',
            "}",
            # Short-circuit && skips RHS when LHS is false, unwinds when RHS throws.
            "bool skip = false && failBool(99);",
            "try {",
            "\tbool boom = true && failBool(7);",
            "\tConsole.print(boom);",
            "} catch (IError e) {",
            '\tConsole.print("caught-and");',
            "}",
            # Loop condition throwing unwinds cleanly.
            "try {",
            "\twhile (failBool(8)) {",
            "\t\tConsole.print(i64(99));",
            "\t}",
            "} catch (IError e) {",
            '\tConsole.print("caught-while");',
            "}",
            # Partial constructor unwinding (body, field init, super arg, subclass body).
            "try { WithBodyFail w = WithBodyFail(); } catch (IError e) { Console.print(\"caught-body\"); }",
            "try { WithFieldFail w = WithFieldFail(); } catch (IError e) { Console.print(\"caught-field\"); }",
            "try { Child c = Child(true); } catch (IError e) { Console.print(\"caught-super\"); }",
            "try { Child c = Child(false); } catch (IError e) { Console.print(\"caught-child\"); }",
            before=before, corpus="Gallery")

    def test_checked_division_and_remainder(self):
        self.prints(
            ["5", "1", "2", "1", "-128", "0", "-32768", "0", "-2147483648", "0",
             "-9223372036854775808", "0", "3", "2", "inf",
             "zero-div-s", "zero-rem-s", "zero-div-u", "zero-rem-u"],
            "i64 q = 10 / 2;",
            "u8 r = 10 % 3;",
            "Console.print(q);",
            "Console.print(r);",
            "i32 a = 7;",
            "a /= 3;",
            "Console.print(a);",
            "a %= 1;",
            "i16 s16 = 5;",
            "Console.print(s16 % 2);",
            # Signed MIN / -1 wraps to MIN, MIN % -1 is 0 (matches types.md, no SIGFPE).
            "i8 m8 = -128;",
            "i8 neg8 = -1;",
            "Console.print(m8 / neg8);",
            "Console.print(m8 % neg8);",
            "i16 m16 = -32768;",
            "i16 neg16 = -1;",
            "Console.print(m16 / neg16);",
            "Console.print(m16 % neg16);",
            "i32 m32 = -2147483648;",
            "i32 neg32 = -1;",
            "Console.print(m32 / neg32);",
            "Console.print(m32 % neg32);",
            "i64 m64 = -9223372036854775808;",
            "i64 neg64 = -1;",
            "Console.print(m64 / neg64);",
            "Console.print(m64 % neg64);",
            "u32 u = 11;",
            "u64 u2 = 11;",
            "Console.print(u / 3);",
            "Console.print(u2 % 3);",
            # Float division follows IEEE 754 and does not throw.
            "f64 f = 1.0 / 0.0;",
            "Console.print(f);",
            "i64 z = 0;",
            "try { i64 bad = 10 / z; Console.print(bad); } catch (ArithmeticError e) { Console.print(\"zero-div-s\"); }",
            "try { i64 bad = 10 % z; Console.print(bad); } catch (ArithmeticError e) { Console.print(\"zero-rem-s\"); }",
            "u64 uz = 0;",
            "try { u64 bad = 10 / uz; Console.print(bad); } catch (ArithmeticError e) { Console.print(\"zero-div-u\"); }",
            "try { u64 bad = 10 % uz; Console.print(bad); } catch (ArithmeticError e) { Console.print(\"zero-rem-u\"); }",
            before="", corpus="Gallery")

    def test_core_bounds_and_allocation_errors(self):
        self.prints(
            ["vec-get-oob", "vec-neg-oob", "vec-set-oob", "str-oob", "cap-neg", "cap-oom"],
            "Vector<i64> xs = [10, 20];",
            "try { Console.print(xs[2]); } catch (IndexError e) { Console.print(\"vec-get-oob\"); }",
            "try { Console.print(xs[-1]); } catch (IndexError e) { Console.print(\"vec-neg-oob\"); }",
            "try { xs[5] = 1; } catch (IndexError e) { Console.print(\"vec-set-oob\"); }",
            'string s = "hi";',
            "try { Console.print(s.byteAt(2)); } catch (IndexError e) { Console.print(\"str-oob\"); }",
            "try { Vector<i64> bad = Vector(-1); Console.print(bad.length); } catch (IndexError e) { Console.print(\"cap-neg\"); }",
            # Overflowing capacity hits SIZE_MAX / sizeof(int64_t) deterministically -> OutOfMemory.
            "try { Vector<i64> huge = Vector(9223372036854775807); Console.print(huge.length); } catch (OutOfMemory e) { Console.print(\"cap-oom\"); }",
            before="", corpus="Gallery")

    def test_try_cast_as_optional(self):
        other = (
            "public interface ITagged {\n"
            "\ti64 tag();\n"
            "}\n\n"
            "public class Widget implements ITagged {\n"
            "\tpublic i64 n;\n"
            "\tpublic Widget(i64 n) { self.n = n; }\n"
            "\tpublic i64 tag() { return self.n; }\n"
            "\t~Widget() { Console.print(-self.n); }\n"
            "}\n"
        )
        before = (
            "import Gallery.Other;\n\n"
            "interface INamed { string name(); }\n\n"
            "class Animal implements INamed {\n"
            "\tpublic string title;\n"
            "\tpublic Animal(string title) { self.title = title; }\n"
            "\tpublic string name() { return self.title; }\n"
            "}\n\n"
            "class Dog extends Animal implements ITagged {\n"
            "\tpublic Dog(string title) { super(title); }\n"
            "\tpublic i64 tag() { return 7; }\n"
            "}\n\n"
            "class Cat extends Animal {\n"
            "\tpublic Cat(string title) { super(title); }\n"
            "}\n\n"
            "class Box<T> {\n"
            "\tpublic T item;\n"
            "\tpublic Box(T item) { self.item = item; }\n"
            "}\n\n"
        )
        self.prints(
            ["rex", "false", "7", "true", "true", "false", "99", "9", "-9"],
            "Animal a = Dog(\"rex\");",
            "Dog? d = a as Dog?;",
            "if (d != null) { Console.print(d.name()); }",
            "Cat? c = a as Cat?;",
            "Console.print(c != null);",
            "INamed named = a;",
            "ITagged? tagged = named as ITagged?;",
            "if (tagged != null) { Console.print(tagged.tag()); }",
            "Animal? opt = a;",
            "Console.print((opt as Dog?) != null);",
            "Animal? empty = null;",
            "Console.print((empty as Dog?) == null);",
            "Console.print((empty as Dog?) != null);",
            "Box<i64> b = Box(99);",
            "Box<i64>? b2 = b as Box<i64>?;",
            "if (b2 != null) { Console.print(b2.item); }",
            "{",
            "\tITagged w = Widget(9);",
            "\tWidget? w2 = w as Widget?;",
            "\tif (w2 != null) { Console.print(w2.n); }",
            "}",
            before=before, corpus="Gallery", Other=other)
        self.reports(
            "Program.btrc:3:16: error E0121: type cast may fail: write `as Type?` with `?`",
            'IError e = Error("x");',
            "Error bad = e as Error;",
            before="", corpus="Gallery")

    def test_error_diagnostics_and_c_abi(self):
        # E0138: empty try, duplicate catch, shadowed catch.
        self.reports("Program.btrc:2:2: error E0138: 'try' needs at least one handler or cleanup block",
                     "try { Console.print(i64(1)); }", before="", corpus="Gallery")
        self.reports("Program.btrc:2:30: error E0138: duplicate handler for 'Error'",
                     "try { } catch (Error a) { } catch (Error b) { }", before="", corpus="Gallery")
        self.reports("Program.btrc:2:31: error E0138: handler for 'ArithmeticError' is already covered by 'IError'",
                     "try { } catch (IError a) { } catch (ArithmeticError b) { }", before="", corpus="Gallery")
        # E0103: non-IError throw or catch.
        self.reports("Program.btrc:2:8: error E0103: expected IError, found a number",
                     "throw 42;", before="", corpus="Gallery")
        self.reports("Program.btrc:2:17: error E0103: expected IError, found i64",
                     "try { } catch (i64 e) { }", before="", corpus="Gallery")
        # E0109: missing return when catch falls through.
        self.reports("Program.btrc:1:5: error E0109: 'f' returns i64, but it can reach its end without returning",
                     "Console.print(f());",
                     before="i64 f() {\n\ttry { return 1; } catch (IError e) { Console.print(e.message()); }\n}\n\n",
                     corpus="Gallery")
        # E0133: throw/try without prelude.
        self.reports("Program.btrc:4:2: error E0133: 'IError' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", "throw 1;")
        # C ABI: no setjmp/longjmp, uses _Thread_local btrc__error__, and @noThrow calls emit zero btrc__failed__().
        before = (
            "@noThrow\n"
            "i64 fastAdd(i64 a, i64 b) {\n"
            "\treturn a + b;\n"
            "}\n\n"
            "@realtime\n"
            "i64 caller(i64 x) {\n"
            "\treturn fastAdd(x, 1) + fastAdd(x, 2);\n"
            "}\n\n"
        )
        workspace = self.prints(["13"], "Console.print(caller(5));", before=before, corpus="Gallery")
        c = workspace.c("Gallery.Program")
        self.assertNotIn("setjmp", c)
        self.assertNotIn("longjmp", c)
        self.assertIn("_Thread_local void *btrc__error__", c)
        caller_body = c.split("int64_t Gallery__Program__caller(int64_t x) {")[1].split("\n}\n")[0]
        self.assertNotIn("btrc__failed__", caller_body)

    def test_step9_soundness_regressions(self):
        # 1. super(Note(25)) must release its argument when the parent constructor throws (no leak).
        before_super = (
            self.NOTE +
            "class ParentFail {\n"
            "\tpublic Note p;\n"
            "\tpublic ParentFail(Note p) { self.p = p; throw Error(\"parent-fails\"); }\n"
            "\t~ParentFail() { Console.print(i64(9999)); }\n"
            "}\n\n"
            "class ChildFail extends ParentFail {\n"
            "\tpublic ChildFail() { super(Note(25)); }\n"
            "}\n\n"
        )
        self.prints(["-25", "caught-parent"],
                    "try { ChildFail c = ChildFail(); } catch (IError e) { Console.print(\"caught-parent\"); }",
                    before=before_super, corpus="Gallery")
        # 2. finally escaping with break cancels pending return: E0109 caught in btrc, outer RC local released!
        self.reports(
            "Program.btrc:1:5: error E0109: 'badBreak' returns i64, but it can reach its end without returning",
            "Console.print(badBreak(0));",
            before="i64 badBreak(i64 x) {\n\tswitch (x) {\n\t\tcase 0:\n\t\t\ttry { return 1; } finally { break; }\n"
                   "\t\tdefault:\n\t\t\treturn 2;\n\t}\n}\n\n", corpus="Gallery")
        before_leak = (
            self.NOTE +
            "void breakReleases(i64 x) {\n"
            "\tNote n = Note(31);\n"
            "\tswitch (x) {\n"
            "\t\tcase 0:\n"
            "\t\t\ttry { return; } finally { break; }\n"
            "\t\tdefault:\n"
            "\t\t\treturn;\n"
            "\t}\n"
            "}\n\n"
            "i64 innerLoopBreakOk() {\n"
            "\ttry {\n"
            "\t\treturn 7;\n"
            "\t} finally {\n"
            "\t\twhile (true) { break; }\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(["-31", "7"], "breakReleases(0);", "Console.print(innerLoopBreakOk());",
                    before=before_leak, corpus="Gallery")
        # 3. Symmetric numeric widening on checked / and %.
        self.prints(["5", "1", "2", "2", "5", "1"],
                    "u8 a = 10; i64 b = 2; Console.print(a / b); Console.print(b * 5 / a);",
                    "u8 a2 = 10; i64 b2 = 4; Console.print(a2 % b2); Console.print(b2 % a2 == 4 ? i64(2) : i64(0));",
                    "i32 i = 10; f64 f = 2.0; Console.print(i / f); Console.print((f * 5.0) / i);",
                    before="", corpus="Gallery")
        # 4. @raise validates reporter signature and never collides across different error types.
        self.reports(
            "Program.btrc:3:23: error E0103: 'A.f' takes 0 arguments, not 1",
            '@raise(Error("x"), A.f)',
            before="class A { public static void f() {} }\n", corpus="Gallery")
        self.prints(["arith", "err"],
                    "try { @raise(ArithmeticError(\"arith\"), Error.report) } catch (IError e) { Console.print(e.message()); }",
                    "try { throw Error(\"err\"); } catch (IError e) { Console.print(e.message()); }",
                    before="", corpus="Gallery")
        # 5. @divideUnchecked / @remainderUnchecked are restricted to @native packages.
        self.reports("Program.btrc:2:16: error E0123: only a package with `native = true` can use '@divideUnchecked'",
                     "Console.print(@divideUnchecked(i64(4), i64(2)));", before="", corpus="Gallery")
        # 6. Constructor uninitialized field cannot be satisfied solely inside try/catch.
        self.reports("Program.btrc:4:3: error E0116: the constructor must set 'item' on each way through this 'try' that goes on",
                     "BadInit b = BadInit();",
                     before="class BadInit {\n\tpublic string item;\n\tpublic BadInit() {\n"
                            "\t\ttry { self.item = \"ok\"; } catch (IError e) {}\n\t}\n}\n\n", corpus="Gallery")

    def test_a_constructor_sets_a_field_on_each_way_that_goes_on(self):
        store = """class Failure extends Error {{
\tpublic Failure(string message) {{
\t\tsuper(message);
\t}}
}}

string read(string path) {{
\tif (path == "") {{
\t\tthrow Failure("no path");
\t}}
\treturn f"text of {{path}}";
}}

class Store {{
\tpublic string text;
\tpublic Vector<string> list;

\tpublic Store(string path) {{
{}
\t}}
}}

"""
        again = store.format("""\t\ttry {
\t\t\tself.list = [read("a")];
\t\t\tself.text = read(path);
\t\t} catch (Failure error) {
\t\t\tself.text = f"none: {error.message()}";
\t\t\tself.list = [];
\t\t}
\t\tself.list.push(self.text);""")
        self.leaves([], "Store set = Store(\"p\");", "Console.print(set.list.length);", "Store none = Store(\"\");",
                    "Console.print(none.list[0]);", printed=["2", "none: no path"], before=again)
        ends = store.format("""\t\ttry {
\t\t\tself.text = read(path);
\t\t} catch (Failure error) {
\t\t\tthrow Failure(f"store: {error.message()}");
\t\t} finally {
\t\t\tself.list = ["a"];
\t\t}""")
        self.leaves([], "Console.print(Store(\"p\").text);", "try {", "Store none = Store(\"\");", "Console.print(none.text);",
                    "} catch (Failure error) {", "Console.print(error.message());", "}",
                    printed=["text of p", "store: no path"], before=ends)
        branch = store.format("""\t\tself.list = [];
\t\tif (path == "a") {
\t\t\tself.text = f"first {path}";
\t\t} else if (path == "b") {
\t\t\tself.text = "second";
\t\t} else {
\t\t\tthrow Failure("neither");
\t\t}""")
        self.prints(["first a", "second"], "Console.print(Store(\"a\").text);", "Console.print(Store(\"b\").text);",
                    before=branch, corpus="Gallery")
        way = "on each way through this 'try' that goes on"
        for body, expected in (
                ("\t\tself.list = [];\n\t\ttry {\n\t\t\tself.text = read(path);\n\t\t} catch (Failure error) {\n\t\t}",
                 f"20:3: error E0116: the constructor must set 'text' {way}"),
                ("\t\ttry {\n\t\t\tself.text = read(path);\n\t\t} catch (Failure error) {\n\t\t}\n\t\tself.list = [self.text];",
                 f"23:3: error E0116: 'self' can't be used until the constructor sets 'text' {way}"),
                ("\t\tself.list = [];\n\t\ttry {\n\t\t\tself.text = read(path);\n\t\t} catch (Failure error) {\n"
                 "\t\t\tself.text = self.text;\n\t\t}",
                 "23:4: error E0116: 'self' can't be used until the constructor sets 'text'"),
                ("\t\tself.list = [];\n\t\tif (path == \"\") {\n\t\t\tself.text = path;\n\t\t} else {\n\t\t}",
                 "20:3: error E0116: the constructor must set 'text' on each way through this 'if' that goes on"),
                ("\t\tself.list = [];\n\t\tif (path == \"\") {\n\t\t\treturn;\n\t\t} else {\n\t\t\tself.text = path;\n\t\t}",
                 "21:4: error E0116: the constructor returns before it sets 'text'")):
            with self.subTest(body=body):
                self.reports(f"Program.btrc:{expected}", "Store(\"p\");", before=store.format(body), corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
