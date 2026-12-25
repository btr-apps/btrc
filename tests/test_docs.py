"""Tests for `btrc-build docs` and `docs-test`: the pages of Markdown, and the samples in doc comments, built and run."""

import json
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

import tool_commands
from test_build import ROOT
from manifests import here
from btrc import bind_gen, manifest


def package_files(language: Path) -> None:
    """Give a small language the build's package format and host settings."""
    spec = ROOT / "spec"
    shutil.copy(spec / "manifest.toml", language)
    bindings = (spec / "language" / "bindings.btrd").read_text()
    host = next(part for part in bindings.split("\n\n") if part.endswith("surface host;"))
    (language / "host.btrd").write_text(host + "\n")


class DocsTests(unittest.TestCase):
    def test_generates_markdown_from_btrc_and_btrd_docs(self):
        with tempfile.TemporaryDirectory(prefix="btrc-docgen-") as tmp:
            out_dir = Path(tmp) / "docs"
            written = tool_commands.write_docs([ROOT / "tests" / "corpus" / "Hello" / "Geometry.btrc",
                                            ROOT / "spec" / "language" / "tuples.btrd"], out_dir)
            names = {p.name for p in written}
            self.assertEqual(names, {"Geometry.md", "tuples.md", "index.md"})
            geom_md = (out_dir / "Geometry.md").read_text()
            self.assertIn("# Geometry", geom_md)
            self.assertIn("Small integer helpers.", geom_md)
            self.assertIn("## `square`", geom_md)
            self.assertIn("i32 square(i32)", geom_md)
            self.assertIn("Overflow wraps.", geom_md)
            self.assertIn("[Geometry](Geometry.md)", (out_dir / "index.md").read_text())

    def test_runs_fenced_samples_including_bare_snippets_compile_only_error_and_ignore(self):
        with tempfile.TemporaryDirectory(prefix="btrc-docrun-") as tmp:
            root = Path(tmp)
            src = root / "Guide.btrc"
            src.write_text(
                "//! Guide with runnable, compile-only, error, and ignored samples.\n"
                "//! ```btrc\n"
                "//! i64 x = 20 + 22;\n"
                "//! Console.print(x); // => 42\n"
                "//! ```\n"
                "//! ```btrc compile-only\n"
                "//! public i64 helper(i64 a) { return a * 2; }\n"
                "//! ```\n"
                "//! ```btrc error E0103\n"
                "//! i64 bad = true;\n"
                "//! ```\n"
                "//! ```btrc ignore\n"
                "//! this is not valid syntax at all\n"
                "//! ```\n\n"
                "/// Adds one.\n"
                "/// ```btrc\n"
                "/// i64 a = 1;\n"
                "/// i64 b = a + 2;\n"
                "/// Console.print(b); // => 3\n"
                "/// ```\n"
                "public i64 inc(i64 n) { return n + 1; }\n"
            )
            results = tool_commands.run_samples([src], deps=[("Library.Core", ROOT / "stdlib" / "Core")])
            self.assertEqual(len(results), 5)
            for item in results:
                self.assertTrue(item["ok"], f"sample at line {item['line']} failed: {item['message']}")
            self.assertEqual(results[0]["output"], ["42"])
            self.assertEqual(results[1]["mode"], "compile-only")
            self.assertEqual(results[2]["mode"], "error")
            self.assertEqual(results[3]["mode"], "ignore")
            self.assertEqual(results[4]["output"], ["3"])

    def test_the_samples_in_the_comments_of_the_language_run(self):
        """They can use Library.Core without a word about it."""
        done = tool_commands.command("docs-test", ROOT / "spec" / "language", "--json")
        self.assertGreater(len(json.loads(done.stdout)), 20)
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_failing_expected_output_is_reported(self):
        with tempfile.TemporaryDirectory(prefix="btrc-docfail-") as tmp:
            root = Path(tmp)
            src = root / "Bad.btrc"
            src.write_text(
                "//! ```btrc\n"
                "//! Console.print(i64(7)); // => 99\n"
                "//! ```\n"
                "public i64 ok() { return 1; }\n"
            )
            results = tool_commands.run_samples([src])
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0]["ok"])
            self.assertIn("99", results[0]["message"])

    def test_runs_samples_in_non_btrc_mini_language_via_entry_pattern(self):
        with tempfile.TemporaryDirectory(prefix="btrc-mini-doc-") as tmp:
            root = Path(tmp)
            mini = root / "lang"
            mini.mkdir()
            package_files(mini)
            (mini / "mini.btrd").write_text(
                '//! Mini language.\n'
                '//! ```mini\n'
                '//! say 7 ~\n'
                '//! ```\n'
                '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\n'
                '@is(num) @range(-2147483648, 2147483647) type num;\n'
                '@entry @irreducible("start { body ... }")\nDecl entry(@body Stmt body);\n'
                '@irreducible("say value ~")\nStmt say(num value);\n'
                '@irreducible("n")\nnum lit(Number<num> n);\n'
            )
            (mini / "c.btrd").write_text(
                '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n'
                '@probe("int main(void){return 0;}")\n'
                '@file("{includes:\\n}\\n{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
                '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
                '@emit("int") type num;\n'
                '@emit("int main(void) {{\\n\\t{body:\\n}\\n\\treturn 0;\\n}}") irreducible entry;\n'
                '@emit("printf(\\\"%d\\\\n\\\", {value});") @include("stdio.h") irreducible say;\n'
                '@emit("{n}") irreducible lit;\n'
            )
            results = tool_commands.run_samples([mini / "mini.btrd"], language=mini)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["ok"], results[0]["message"])
            self.assertEqual(results[0]["output"], ["7"])

    def test_public_undocumented_dedup_default_ctor_annotated_entry_and_stem_disambiguation(self):
        with tempfile.TemporaryDirectory(prefix="btrc-docedge-") as tmp:
            root = Path(tmp)
            (root / "subA").mkdir()
            (root / "subB").mkdir()
            a_file = root / "subA" / "Item.btrc"
            b_file = root / "subB" / "Item.btrc"
            a_file.write_text(
                "/// Box doc.\n"
                "/// ```btrc\n"
                "/// @noThrow void main() { Console.print(i64(5)); }\n"
                "/// ```\n"
                "public class Box<T> {\n"
                "\t/// Count property.\n"
                "\t/// ```btrc\n"
                "\t/// Console.print(i64(9)); // => 9\n"
                "\t/// ```\n"
                "\tpublic i64 count { get; set; } = 0;\n"
                "\tpublic T x;\n"
                "}\n\n"
                "public i64 undoc(i64 n) { return n; }\n"
            )
            b_file.write_text("public i64 other() { return 2; }\n")
            out_dir = root / "docs"
            written = tool_commands.write_docs([a_file, b_file], out_dir)
            names = {p.name for p in written}
            self.assertEqual(names, {"subA_Item.md", "subB_Item.md", "index.md"})
            md_a = (out_dir / "subA_Item.md").read_text()
            self.assertIn("## `undoc`", md_a)
            self.assertEqual(md_a.count("Box doc."), 1)
            self.assertEqual(md_a.count("Count property."), 1)
            results = tool_commands.run_samples([a_file], deps=[("Library.Core", ROOT / "stdlib" / "Core")])
            self.assertEqual(len(results), 2)
            self.assertTrue(all(r["ok"] for r in results), results)
            self.assertEqual([r["output"] for r in results], [["5"], ["9"]])

    def test_what_cannot_be_read_is_an_error(self):
        with tempfile.TemporaryDirectory(prefix="btrc-docerr-") as tmp:
            broken, out = Path(tmp) / "Broken.btrc", Path(tmp) / "docs"
            broken.write_text("/// Says hello.\npublic void hello( {}\n")
            for path, says in ((broken, "E0001"), (Path(tmp) / "Missing.btrc", "Missing.btrc")):
                with self.subTest(path.name):
                    done = tool_commands.command("docs", path, "--out", out)
                    self.assertEqual(done.returncode, 1)
                    self.assertIn(says, done.stderr)
                    self.assertFalse(out.exists())

    def test_every_sample_of_the_standard_library_runs(self):
        """Each sample is built with its own package and what that one depends on. UI's are in test_stdlib_ui."""
        lib = ROOT / "stdlib"
        packages = manifest.stdlib_packages()
        folders = {Path(path): name for name, path in packages.items()}
        sources = {}
        for file in sorted(lib.rglob("*.btrc")):
            if "build" not in file.relative_to(lib).parts:
                folder = next(parent for parent in file.parents if parent in folders)
                sources.setdefault(folder, []).append(str(file))
        host, samples = here(), {}
        for folder, paths in sources.items():
            name = folders[folder]
            if name == "Library.UI":
                continue
            data = tomllib.loads((folder / "btrc.toml").read_text())
            modules, errors = bind_gen.platform_files(str(folder), data, host, paths)
            self.assertEqual(errors, [])
            files = [path for path in paths if modules.get(path) != "" and "```btrc" in Path(path).read_text()]
            if files:
                samples[name] = files, data["package"].get("stdlib", [])
        self.assertIn("Library.Testing", samples)
        for package, (files, needs) in samples.items():
            deps = [(name, packages[name]) for name in sorted({package, *needs})]
            for item in tool_commands.run_samples(files, deps=deps):
                with self.subTest(file=Path(item["file"]).name, line=item["line"]):
                    self.assertEqual((item["mode"], item["message"]), ("run", ""))


if __name__ == "__main__":
    unittest.main()
