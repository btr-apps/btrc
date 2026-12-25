"""Tests for Step 13.3: declarative comment-preserving formatter."""

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import shared_tools  # noqa: E402, F401
from btrc import cli, formatter, jobs  # noqa: E402
from btrc.build import LANGUAGE  # noqa: E402
from btrc.lexer import lex  # noqa: E402
from btrc.parser import LEAF, NODE, Parser  # noqa: E402
from formatted import Refused, format_source  # noqa: E402


def ast_of(source: str, loaded):
    """The trees without the numbers of their tokens, which change with a comma after a list's last item."""
    def plain(tree: list) -> tuple:
        if tree[0] == NODE:
            return tree[1], *map(plain, tree[4])
        return tree[2] if tree[0] == LEAF else [plain(each) for each in tree[1]]
    tokens = lex(source, loaded.symbols)
    return [plain(tree) for _, tree in Parser(tokens, loaded.grammar).declarations(loaded.top)]


class FormatterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loaded = jobs.language({"language": str(LANGUAGE), "identity": "fmt-test"})

    def formatted(self, source, language=None):
        """Check that formatting preserves the syntax tree and a second pass changes nothing."""
        language = self.loaded if language is None else language
        result = format_source(source, language)
        self.assertEqual(format_source(result, language), result)
        self.assertEqual(ast_of(result, language), ast_of(source, language))
        return result

    def test_normalizes_spacing_indentation_and_preserves_comments(self):
        messy = (
            "//! Module doc.\n\n\n"
            "import Hello.Geometry;\n"
            "/// Computes a sum.\n"
            "public i64 add(i64 a,i64 b){\n"
            "i64 neg=-a; // inline\n\n\n"
            "// before return\n"
            "if(neg<b){\n"
            "return a+b;\n"
            "}\n"
            "return 0;\n"
            "}\n"
        )
        formatted = self.formatted(messy)
        self.assertIn("//! Module doc.", formatted)
        self.assertIn("/// Computes a sum.", formatted)
        self.assertIn("// inline", formatted)
        self.assertIn("// before return", formatted)
        self.assertIn("public i64 add(i64 a, i64 b) {", formatted)
        self.assertIn("\ti64 neg = -a; // inline", formatted)
        self.assertIn("\tif (neg < b) {", formatted)
        self.assertIn("\t\treturn a + b;", formatted)
        self.assertNotIn("\n\n\n", formatted)

    def test_all_corpus_btrc_files_are_idempotent_and_ast_preserving(self):
        corpus = ROOT / "tests" / "corpus"
        files = sorted(corpus.rglob("*.btrc"))
        self.assertGreater(len(files), 5)
        for path in files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.formatted(path.read_text())

    def test_a_list_keeps_the_lines_of_its_items(self):
        """Where its first item starts on a line of its own, and so do arguments and parameters.
        Any other list goes on one line."""
        table = "Vector<i32> codes() {\n\treturn [\n\t\t1, 2, 3, // three\n\t\t4, 5,\n\t];\n}\n"
        rows = ("void show() {\n\tVector<Vector<i32>> rows = [\n\t\t[1, 2], [3], // end\n\t\t[\n"
                "\t\t\t4,\n\t\t\t5,\n\t\t],\n"
                "\t];\n}\n")
        names = 'void show() {\n\tMap<string, i32> names = {\n\t\t"a": 1,\n\t\t"b": 2,\n\t};\n}\n'
        for source, expected in (
                (table, table), (rows, rows), (names, names),
                ("Vector<i32> codes() {\nreturn [\n1,2,  3, // three\n   4,5];\n}\n", table),
                ("Vector<i32> codes() { return [1,\n2]; }\n", "Vector<i32> codes() {\n\treturn [1, 2];\n}\n"),
                ("void show(\ni32 a, i32 b) { f(\n1,\n2); f(1,\n2); Vector<i32> none = [\n]; }\n",
                 "void show(\n\ti32 a, i32 b,\n) {\n\tf(\n\t\t1,\n\t\t2,\n\t);\n"
                 "\tf(1, 2);\n\tVector<i32> none = [];\n}\n"),
                ("void show() { column(\nspacing = 8, children = [\nlabel(\"a\"),\nbutton(\"b\", onPress = () => { "
                 "press();\n})]); }\n",
                 "void show() {\n\tcolumn(\n\t\tspacing = 8, children = [\n\t\t\tlabel(\"a\"),\n\t\t\tbutton(\"b\", "
                 "onPress = () => {\n\t\t\t\tpress();\n\t\t\t}),\n\t\t],\n\t);\n}\n"),
                ("class A implements\nB, C { }\n", "class A implements B, C {}\n")):
            with self.subTest(source=source):
                self.assertEqual(format_source(source, self.loaded), expected)

    def test_a_list_ends_with_a_comma_where_its_bracket_starts_a_line(self):
        for source, expected in (
                ("enum Color { Red, Green, }", "enum Color { Red, Green }"),
                ("enum Color {\nRed, Green }", "enum Color {\n\tRed, Green,\n}"),
                ("enum Color {\n/// Warm.\nRed\n, // red\nGreen // green\n}",
                 "enum Color {\n\t/// Warm.\n\tRed, // red\n\tGreen, // green\n}"),
                ("import Hello.{\n\tOne,\n\tTwo\n};", "import Hello.{\n\tOne,\n\tTwo,\n};"),
                ("import Hello.{One, Two,};", "import Hello.{One, Two};"),
                ("void show(i64 a,\ni64 b,) { f(a, b,); }", "void show(i64 a, i64 b) {\n\tf(a, b);\n}"),
                ("void show() { f(1, // one\n2 // two\n); }",
                 "void show() {\n\tf(1, // one\n\t2, // two\n\t);\n}"),
                ("Box<Box<i64,>,> made(Box<Box<i64>,> box) { return box; }",
                 "Box<Box<i64>> made(Box<Box<i64>> box) {\n\treturn box;\n}")):
            with self.subTest(source=source):
                self.assertEqual(format_source(source, self.loaded), expected + "\n")
                self.assertEqual(format_source(expected, self.loaded), expected + "\n")
                self.assertEqual(ast_of(source, self.loaded), ast_of(expected, self.loaded))

    def test_a_bracket_before_the_end_of_an_optional_part_adds_no_space(self):
        """The pattern has `z] ]])`, whose space only keeps the two brackets apart."""
        for start in ("@gpu(compute)", "@gpu(compute, workgroup = [8, 8, 1])"):
            source = f"{start} public void clear(ReadWriteBuffer<f32> values) {{}}\n"
            with self.subTest(start=start):
                self.assertEqual(format_source(source, self.loaded), source)
                self.assertEqual(format_source(source.replace(") public", " ) public"), self.loaded), source)

    def test_an_accessor_with_a_block_or_a_comment_puts_each_one_on_a_line(self):
        def wrapped(*lines):
            return "\n".join(["class Row {", *(f"\t{line}" for line in lines), "}", ""])

        written = ("public i64 a {", "\tget => self.b;", "\tset {", "\t\tself.b = value;", "\t}", "}")
        for source, lines in (
                ("public i64 a { get => self.b; set { self.b = value; } }", written),
                ("public i64 a { get => self.b; set {\n\t\tself.b = value;\n\t} }", written),
                ("\n".join(written), written),
                ("public i64 a { get => self.b; private set {} }", (
                    "public i64 a {", "\tget => self.b;", "\tprivate set {}", "}")),
                ("public i64 a { get { return 1; } }", ("public i64 a {", "\tget {", "\t\treturn 1;", "\t}", "}")),
                ("public override i64 a { get { return 1; } set { self.b = value; } }", (
                    "public override i64 a {", "\tget {", "\t\treturn 1;", "\t}", *written[2:])),
                ("public i64 a { get;\n/// Only this class sets it.\nprivate set; } = 5;", (
                    "public i64 a {", "\tget;", "\t/// Only this class sets it.", "\tprivate set;", "} = 5;")),
                ("public i64 a { get; // now\nset; }", ("public i64 a {", "\tget; // now", "\tset;", "}"))):
            with self.subTest(source=source):
                self.assertEqual(self.formatted(f"class Row {{\n{source}\n}}\n"), wrapped(*lines))
        for short in ("public i64 a { get; private set; }", "public i64 a { get; set; } = 5;", "public i64 a { get => self.b; }",
                      'public string a { get => "//"; } // short'):
            with self.subTest(short=short):
                self.assertEqual(self.formatted(wrapped(short)), wrapped(short))

    def test_invalid_syntax_raises_format_error(self):
        with self.assertRaises(Refused):
            format_source("public i64 broken( {", self.loaded)

    def test_formats_non_btrc_mini_language(self):
        with tempfile.TemporaryDirectory(prefix="btrc-mini-fmt-") as d:
            mini = Path(d)
            (mini / "mini.btrd").write_text(
                '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\n'
                '@is(num) @range(-2147483648, 2147483647) type num;\n'
                '@irreducible("def name begin body ... finish")\n'
                'Decl fn(@declares Function<num> name, @body Stmt body);\n'
                '@irreducible("give value ~") @terminates\nStmt give(@result num value);\n'
                '@irreducible("a + b", precedence = 5)\nnum add(num a, num b);\n'
                '@irreducible("n")\nnum lit(Number<num> n);\n'
            )
            (mini / "c.btrd").write_text(
                '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n'
                '@probe("int main(void){return 0;}")\n'
                '@file("{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
                '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
                '@emit("int") type num;\n'
                '@emit("int {name}(void) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
                '@emit("return {value};") irreducible give;\n'
                '@emit("{a} + {b}") irreducible add;\n@emit("{n}") irreducible lit;\n'
            )
            loaded = jobs.language({"language": str(mini), "identity": "mini-fmt"})
            src = "// hi\ndef f begin give 1+2 ~ finish\n"
            out = self.formatted(src, loaded)
            self.assertIn("// hi\n", out)
            self.assertIn("\tgive 1 + 2 ~\n", out)

    def test_edge_cases_eof_comments_nested_generics_classes_try_catch_and_leading_blank(self):
        # 1. Trailing EOF comment without final newline is preserved.
        eof_src = "public i64 f() { return 1; }\n// trailing eof comment"
        eof_fmt = format_source(eof_src, self.loaded)
        self.assertIn("// trailing eof comment\n", eof_fmt)
        self.assertEqual(format_source(eof_fmt, self.loaded), eof_fmt)
        # 2. Leading blank line before leading comment produces no spurious blank line.
        lead_fmt = format_source("\n// lead\npublic i64 f() { return 1; }\n", self.loaded)
        self.assertTrue(lead_fmt.startswith("// lead\npublic i64 f()"), repr(lead_fmt))
        # 3. Split `>>` in nested generics preserves space after closing `>>` and `)>`.
        gen_src = (
            "public i64 nested(Vector<Vector<i64>> xs) {\n"
            "\tFunction<i64(Vector<Vector<i64>>)> g = (Vector<Vector<i64>> ys) => 1;\n"
            '\tConsole.print(f"count={xs.length + 1} ok");\n'
            "\treturn g(xs);\n"
            "}\n"
        )
        gen_fmt = self.formatted(gen_src)
        self.assertIn("Vector<Vector<i64>> xs", gen_fmt)
        self.assertIn('f"count={xs.length + 1} ok"', gen_fmt)
        self.assertIn("Function<i64(Vector<Vector<i64>>)> g", gen_fmt)
        self.assertIn("(Vector<Vector<i64>> ys) => 1;", gen_fmt)
        # 4. Non-generic class keeps space before `{`.
        cls_src = "public class C {\n\tpublic i64 x;\n}\n"
        cls_fmt = format_source(cls_src, self.loaded)
        self.assertIn("public class C {", cls_fmt)
        self.assertEqual(format_source(cls_fmt, self.loaded), cls_fmt)
        # 5. `try / catch / finally` does not double-indent `catch`.
        try_src = (
            "public i64 safe() {\n"
            "\ttry { return 1; } catch (Error e) { return 2; } finally { i64 z = 0; }\n"
            "}\n"
        )
        try_fmt = self.formatted(try_src)
        self.assertNotIn("\t\tcatch", try_fmt)
        # 6. Float/string dots, adjacent `- -x`, constructors, tuples, @blocking, implements, enums.
        more = (
            "public f64 flt() {\n\treturn 3.14 + 1.0;\n}\n\n"
            'public string strs(string s) {\n\tstring a = "hello.world";\n\tstring b = "foo";\n'
            '\tif (s == "a.b.c") {\n\t\treturn a + b;\n\t}\n\treturn b;\n}\n\n'
            "public i64 dblNeg(i64 x) {\n\treturn - -x;\n}\n\n"
            "public (i64, i64, i64) triple() {\n\treturn (1, 2, 3);\n}\n\n"
            "public class Sub {\n\tpublic i64 x;\n\tpublic Sub(i64 v) {\n\t\ti64 k = v + 1;\n\t\tself.x = k;\n\t}\n}\n"
        )
        m_fmt = self.formatted(more)
        self.assertIn("return 3.14 + 1.0;\n}", m_fmt)
        self.assertIn('string a = "hello.world";\n\tstring b = "foo";', m_fmt)
        self.assertIn('if (s == "a.b.c") {', m_fmt)
        self.assertIn("return - -x;", m_fmt)
        self.assertIn("public (i64, i64, i64) triple()", m_fmt)
        self.assertIn("return (1, 2, 3);", m_fmt)
        self.assertIn("\tpublic Sub(i64 v) {\n\t\ti64 k = v + 1;\n\t\tself.x = k;\n\t}", m_fmt)
        # Real Core corpus formatting checks (constructors, @blocking, implements, enums).
        core = ROOT / "stdlib" / "Core"
        self.assertIn("@blocking(spawn, threadWait)", format_source((core / "Concurrency" / "Parallel.btrc").read_text(), self.loaded))
        self.assertIn("implements IIterable<T> {", format_source((core / "Vector.btrc").read_text(), self.loaded))
        self.assertIn("\t@send static Storage<T> withRoom(i64 capacity) {\n\t\tif (capacity < 0) {",
                      format_source((core / "Memory" / "Storage.btrc").read_text(), self.loaded))
        self.assertIn("SequentiallyConsistent = 4 }",
                      format_source((core / "Concurrency" / "Atomic.btrc").read_text(), self.loaded))
        mapping = format_source((core / "Map.btrc").read_text(), self.loaded)
        self.assertIn("operator []", mapping)
        self.assertIn("operator []=", mapping)
        self.assertIn("operator ==", format_source((core / "String.btrc").read_text(), self.loaded))
        # Prefix-symbol separation prevents `- --x` merging into `---x` in a mini-language.
        with tempfile.TemporaryDirectory(prefix="btrc-sym-fmt-") as d:
            mini = Path(d)
            (mini / "mini.btrd").write_text(
                '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\n'
                '@is(num) @range(-2147483648, 2147483647) type num;\n'
                '@irreducible("def name(p) { body ... }")\n'
                'Decl fn(@declares Function<num> name, @declares Variable<num> p, @body Stmt body);\n'
                '@irreducible("give v;") @terminates\nStmt give(@result num v);\n'
                '@irreducible("-x", precedence = 9)\nnum neg(num x);\n'
                '@irreducible("--x", precedence = 9)\nnum dec(num x);\n'
                '@irreducible("v")\nnum var(Variable<num> v);\n'
            )
            (mini / "c.btrd").write_text(
                '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n'
                '@probe("int main(void){return 0;}")\n'
                '@file("{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
                '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
                '@emit("int") type num;\n@emit("int {name}(int {p}) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
                '@emit("return {v};") irreducible give;\n@emit("(-({x}))") irreducible neg;\n'
                '@emit("(({x})-1)") irreducible dec;\n@emit("{v}") irreducible var;\n'
            )
            ml = jobs.language({"language": str(mini), "identity": "mini-sym"})
            msrc = "def f(x) { give - --x; }\n"
            mout = self.formatted(msrc, ml)
            self.assertIn("- --x", mout)
        # Constructor with `parent` (`super(...)`) + body statements formats cleanly.
        sup_src = "public class Base { public i64 a; public Base(i64 x) { self.a = x; } }\npublic class Der extends Base { public i64 b; public Der(i64 x) { super(x); self.b = x; } }\n"
        sup_fmt = self.formatted(sup_src)
        self.assertIn("\tpublic Der(i64 x) {\n\t\tsuper(x);\n\t\tself.b = x;\n\t}", sup_fmt)

    def test_code_in_a_string_is_formatted_like_other_code(self):
        source = 'void show() {\n\tshow(f"a  {b+c }  {f"{ d }  "}");\n}\n'
        self.assertEqual(format_source(source, self.loaded),
                         'void show() {\n\tshow(f"a  {b + c}  {f"{d}  "}");\n}\n')

    def test_long_and_deep_code(self):
        """A long sum isn't deep. Code that is too deep for the stack of a thread is an error."""
        long = "void show() {\n\tx = " + " + ".join(["a.b(c)"] * 20000) + ";\n}\n"
        self.assertEqual(format_source(long, self.loaded), long)
        deep = "void show() {\n\tx = " + "(" * 150 + "1" + ")" * 150 + ";\n}\n"
        self.assertEqual(format_source(deep, self.loaded), deep)
        with self.assertRaisesRegex(Refused, r"^2:\d+: code can't be nested more than 200 levels deep$"):
            format_source(deep.replace("1", "(" * 100000), self.loaded)

    def test_files_and_folders(self):
        """All that can be formatted is, and each problem is named, in the order of the files."""
        with tempfile.TemporaryDirectory(prefix="btrc-fmt-") as folder:
            root = Path(folder)
            deep = "x = " + "(" * 150 + "1" + ")" * 150 + ";"
            texts = {"A.btrc": b"void a( ) { }", "B.btrc": b"void b() {}\n", "Sub/C.btrc": b"void c() {\n\t\xc3\xa9;\n}\n",
                     "Sub/D.btrc": b"\xff", "Sub/E.btrc": b"void e() {\r\n\tf();\r\n}\r\n", "build/F.btrc": b"void  f() {}",
                     "Sub/build/G.btrc": b"void  g() {}", "note.txt": b"void  n() {}",
                     "Z.btrc": f"void z() {{ {deep} }}".encode()}
            for name, text in texts.items():
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_bytes(text)
            broken = [f"{root}/Sub/C.btrc:2:2: nothing here starts with 'é'", f"{root}/Sub/D.btrc:1:1: the text isn't UTF-8"]
            run = formatter.command(language=LANGUAGE)

            def lines(*more: str) -> list[str]:
                done = subprocess.run([*run, *more], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
                return done.stderr.splitlines()

            self.assertEqual(lines("--check", folder), [
                f"needs formatting: {root}/A.btrc", *broken, f"needs formatting: {root}/Z.btrc"])
            self.assertEqual({name: (root / name).read_bytes() for name in texts}, texts)
            self.assertEqual(lines(folder), broken)
            changed = {"A.btrc": b"void a() {}\n", "Z.btrc": f"void z() {{\n\t{deep}\n}}\n".encode()}
            self.assertEqual({name: (root / name).read_bytes() for name in texts}, {**texts, **changed})
            self.assertEqual(lines(f"{root}/none.btrc")[0].count("none.btrc"), 1)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["fmt", str(root / "A.btrc"), str(root / "B.btrc"), "--check"]), 0)


if __name__ == "__main__":
    unittest.main()
