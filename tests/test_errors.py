"""Structured errors, checked division/remainder, runtime casts, ARC unwinding, and C ABI.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_errors.py
"""

import unittest

from test_build import run_program
from test_language import Case


class Errors(Case):
    """throw, try/catch/finally, checked / and %, Storage/Vector/string errors, and `as Type?`."""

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
