"""Tests for Step 13.3: declarative comment-preserving formatter."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import formatter, jobs  # noqa: E402
from btrc.build import LANGUAGE  # noqa: E402
from btrc.lexer import lex  # noqa: E402
from btrc.parser import Parser  # noqa: E402


def ast_of(source: str, loaded):
    tokens = lex(source, loaded.symbols)
    return [tree for _, tree in Parser(tokens, loaded.grammar).declarations(loaded.top)]


class FormatterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loaded = jobs.language({"language": str(LANGUAGE), "identity": "fmt-test"})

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
        formatted = formatter.format_source(messy, self.loaded)
        self.assertIn("//! Module doc.", formatted)
        self.assertIn("/// Computes a sum.", formatted)
        self.assertIn("// inline", formatted)
        self.assertIn("// before return", formatted)
        self.assertIn("public i64 add(i64 a, i64 b) {", formatted)
        self.assertIn("\ti64 neg = -a; // inline", formatted)
        self.assertIn("\tif (neg < b) {", formatted)
        self.assertIn("\t\treturn a + b;", formatted)
        self.assertNotIn("\n\n\n", formatted)
        # Strict idempotency and exact AST preservation.
        self.assertEqual(formatter.format_source(formatted, self.loaded), formatted)
        self.assertEqual(ast_of(formatted, self.loaded), ast_of(messy, self.loaded))

    def test_preserves_interpolated_strings_and_generics(self):
        src = (
            'public string show(Vector<i64> xs) {\n'
            '\treturn f"count={xs.length + 1} ok";\n'
            '}\n'
        )
        formatted = formatter.format_source(src, self.loaded)
        self.assertIn("Vector<i64> xs", formatted)
        self.assertIn('f"count={xs.length + 1} ok"', formatted)
        self.assertEqual(formatter.format_source(formatted, self.loaded), formatted)
        self.assertEqual(ast_of(formatted, self.loaded), ast_of(src, self.loaded))

    def test_all_corpus_btrc_files_are_idempotent_and_ast_preserving(self):
        corpus = ROOT / "tests" / "corpus"
        files = sorted(corpus.rglob("*.btrc"))
        self.assertGreater(len(files), 5)
        for path in files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                original = path.read_text()
                once = formatter.format_source(original, self.loaded)
                twice = formatter.format_source(once, self.loaded)
                self.assertEqual(twice, once, f"formatter not idempotent on {path.name}")
                self.assertEqual(ast_of(once, self.loaded), ast_of(original, self.loaded),
                                 f"formatter changed AST on {path.name}")

    def test_invalid_syntax_raises_format_error(self):
        with self.assertRaises(formatter.FormatError):
            formatter.format_source("public i64 broken( {", self.loaded)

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
            out = formatter.format_source(src, loaded)
            self.assertIn("// hi\n", out)
            self.assertIn("\tgive 1 + 2 ~\n", out)
            self.assertEqual(formatter.format_source(out, loaded), out)
            self.assertEqual(ast_of(out, loaded), ast_of(src, loaded))


if __name__ == "__main__":
    unittest.main()
