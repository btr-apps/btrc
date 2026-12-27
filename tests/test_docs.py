"""Tests for `btrc-build docs` and `docs-test`: the pages of Markdown, and the samples in doc comments, built and run."""

import shutil
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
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
            modules, _, errors = bind_gen.platform_files(str(folder), data, host, paths)
            self.assertEqual(errors, [])
            files = [path for path in paths if modules.get(path) != "" and "```btrc" in Path(path).read_text()]
            if files:
                samples[name] = files, data["package"].get("stdlib", [])
        self.assertIn("Library.Testing", samples)

        def ran(package: str) -> list[dict]:
            files, needs = samples[package]
            return tool_commands.run_samples(files, deps=[(name, packages[name]) for name in sorted({package, *needs})])

        with ThreadPoolExecutor(4) as pool:
            for item in chain.from_iterable(pool.map(ran, samples)):
                with self.subTest(file=Path(item["file"]).name, line=item["line"]):
                    self.assertEqual((item["mode"], item["message"]), ("run", ""))


if __name__ == "__main__":
    unittest.main()
