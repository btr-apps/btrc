"""Step 15 target inheritance (`@extends`), `@flags(stage, replace)`, `@probe(extension)`,
`BTRC_CC`, cross-emit fallback, `[[platform.modules]]`, and `i32 main(Vector<string> args)` tests.
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build, loader, meta, reader, templates  # noqa: E402

CORPUS = ROOT / "tests" / "corpus"
SPEC = ROOT / "spec"


class TargetInheritanceAndEntryTests(unittest.TestCase):
    def _copy_spec(self, td: Path) -> Path:
        dst = td / "spec"
        shutil.copytree(SPEC, dst)
        return dst

    def _make_pkg(self, td: Path, files: dict[str, str], name: str = "Demo", toml: str = "") -> Path:
        pkg = td / name
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.btrd").write_text(
            f'package {name};\n\n@path("{CORPUS / "Core"}")\ndependency Library.Core;\n'
        )
        for rel, body in files.items():
            p = pkg / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        if toml:
            (pkg / "btrc.toml").write_text(toml)
        return pkg

    def test_target_extends_chain_flags_replace_and_probe_ext(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            sp = self._copy_spec(td)
            (sp / "targets" / "child_a.btrd").write_text(
                '@extends(c)\n'
                '@flags("-DBTRC_CHILD_A=1")\n'
                '@flags("-O1", profile = default, replace)\n'
                '@flags(stage = link, "-lm")\n'
                '@probe("int main(void) { return 0; }\\n", extension = "binx")\n'
                'target child_a;\n'
                '@emit("btrc__cpu_count__()", helpers = "static inline int64_t btrc__cpu_count__(void) {{ return 77; }}")\n'
                '@include("stdint.h")\n'
                'helper cpuCountImpl;\n'
            )
            (sp / "targets" / "grand_b.btrd").write_text(
                '@extends(child_a)\n'
                '@flags("-DBTRC_GRAND_B=1")\n'
                'target grand_b;\n'
            )
            # Selective file loader keeps only grand_b -> child_a -> c and skips metal/wgsl/etc.
            chosen, kept = meta.select_btrd_files(sp, "grand_b")
            self.assertEqual(chosen, "grand_b")
            rel_kept = {str(p.relative_to(sp)) for p in kept}
            self.assertIn("targets/c.btrd", rel_kept)
            self.assertIn("targets/c/runtime.btrd", rel_kept)
            self.assertIn("targets/child_a.btrd", rel_kept)
            self.assertIn("targets/grand_b.btrd", rel_kept)
            self.assertNotIn("targets/metal.btrd", rel_kept)

            loaded = loader.load(sp)
            # Default target remains `c` (not inherited by child_a or grand_b).
            self.assertEqual(templates.load(loaded).name, "c")
            tb = templates.load(loaded, "grand_b")
            self.assertEqual(tb.extends, "child_a")
            self.assertEqual(tb.probe_ext, "binx")
            self.assertIn("-DBTRC_CHILD_A=1", tb.flags_for(""))
            self.assertIn("-DBTRC_GRAND_B=1", tb.flags_for(""))
            self.assertIn("-O1", tb.flags_for(""))
            self.assertNotIn("-O0", tb.flags_for(""))
            self.assertEqual(tb.link_flags_for(""), ["-lm"])

            pkg = self._make_pkg(td, {"Program.btrc": "void main() {\n\tConsole.print(Thread.cpuCount());\n}\n"})
            res = build.build(str(pkg), str(td / "store"), 1, str(sp), target="grand_b")
            self.assertEqual(res.diagnostics, [])
            self.assertIsNotNone(res.executable)
            self.assertTrue(res.executable.endswith(".binx"))
            out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, "77")

    def test_target_extends_and_flags_misuse_rejected(self):
        cases = [
            ('@extends(no_such)\ntarget bad1;\n', "extends unknown target 'no_such'"),
            ('@extends(bad2)\ntarget bad2;\n', "cyclic @extends chain"),
            ('@extends("c")\ntarget bad3;\n', "names one parent target"),
            ('@extends(c)\n@flags("-O1", stage = bogus)\ntarget bad4;\n', "`stage` must be `compile` or `link`"),
            ('@extends(c)\n@flags("-lm", stage = link, lines)\ntarget bad5;\n', "`lines` is only valid for `stage = compile`"),
            ('@extends(c)\n@flags()\ntarget bad6;\n', "needs at least one flag or `replace`"),
            ('@extends(c)\n@probe("int main(void){return 0;}", extension = 42)\ntarget bad7;\n',
             "@probe `extension` must be a string"),
        ]
        for body, expect in cases:
            with self.subTest(expect=expect), tempfile.TemporaryDirectory() as raw:
                sp = self._copy_spec(Path(raw))
                (sp / "targets" / "bad.btrd").write_text(body)
                with self.assertRaises(reader.LanguageError) as ctx:
                    loaded = loader.load(sp)
                    for name in loaded.targets:
                        templates.load(loaded, name)
                self.assertIn(expect, str(ctx.exception))
        # Mutual cycle across two targets
        with tempfile.TemporaryDirectory() as raw:
            sp = self._copy_spec(Path(raw))
            (sp / "targets" / "cyc_a.btrd").write_text("@extends(cyc_b)\ntarget cyc_a;\n")
            (sp / "targets" / "cyc_b.btrd").write_text("@extends(cyc_a)\ntarget cyc_b;\n")
            with self.assertRaises(reader.LanguageError) as ctx:
                loader.load(sp)
            self.assertIn("cyclic @extends chain", str(ctx.exception))

    def test_cross_emit_fallback_and_btrc_cc(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            sp = self._copy_spec(td)
            (sp / "targets" / "foreign_os.btrd").write_text(
                '@extends(c)\n'
                '@probe("#if !defined(__BTRC_FAKE_FOREIGN__)\\n#error foreign\\n#endif\\nint main(void){return 0;}\\n", '
                'extension = "fbin")\n'
                'target foreign_os;\n'
            )
            pkg = self._make_pkg(td, {"Program.btrc": "void main() {\n\tVector<i64> xs = [1, 2];\n\tConsole.print(xs.length);\n}\n"})
            # On host cc without __BTRC_FAKE_FOREIGN__, probe fails -> clean cross-emit fallback!
            res = build.build(str(pkg), str(td / "store"), 1, str(sp), target="foreign_os")
            self.assertEqual(res.diagnostics, [])
            self.assertIsNone(res.executable)
            self.assertTrue(any(p.endswith("Demo.Program.c") for p in res.outputs), res.outputs)
            # Second build hits fast no-op path preserving cross-emit outputs.
            res2 = build.build(str(pkg), str(td / "store"), 1, str(sp), target="foreign_os")
            self.assertEqual(res2.diagnostics, [])
            self.assertEqual(res2.files_read, 0)
            self.assertEqual(res2.outputs, res.outputs)

            # With BTRC_CC supplying a compiler wrapper defining __BTRC_FAKE_FOREIGN__, native compile+link succeeds!
            wrapper = td / "fake_cc"
            real_cc = build.executable_on_path("cc")
            wrapper.write_text(f'#!/bin/sh\nexec "{real_cc}" -D__BTRC_FAKE_FOREIGN__ "$@"\n')
            wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
            old_cc = os.environ.get("BTRC_CC")
            os.environ["BTRC_CC"] = str(wrapper)
            try:
                res3 = build.build(str(pkg), str(td / "store"), 1, str(sp), target="foreign_os")
            finally:
                if old_cc is None:
                    os.environ.pop("BTRC_CC", None)
                else:
                    os.environ["BTRC_CC"] = old_cc
            self.assertEqual(res3.diagnostics, [])
            self.assertIsNotNone(res3.executable)
            self.assertTrue(res3.executable.endswith(".fbin"))
            out = subprocess.run([res3.executable], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, "2")

    def test_platform_modules_filtering(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            host_os = "macos" if sys.platform == "darwin" else "linux"
            other_os = "windows"
            toml = (
                f'[[platform.modules]]\nos = ["{host_os}"]\nmodules = ["HostOnly.btrc"]\n\n'
                f'[[platform.modules]]\nos = ["{other_os}"]\nmodules = ["OtherOnly.btrc"]\n'
            )
            pkg = self._make_pkg(td, {
                "HostOnly.btrc": "public i64 tag() {\n\treturn 123;\n}\n",
                # Deliberate syntax error in inactive OS file: must be excluded cleanly!
                "OtherOnly.btrc": "this is not valid btrc on the active host\n",
                "Program.btrc": "import Demo.HostOnly;\nvoid main() {\n\tConsole.print(tag());\n}\n",
            }, toml=toml)
            res = build.build(str(pkg), str(td / "store"), 1, str(SPEC))
            self.assertEqual(res.diagnostics, [])
            out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, "123")

            # Missing active platform module reports E0144 truthfully.
            (pkg / "HostOnly.btrc").unlink()
            res_miss = build.build(str(pkg), str(td / "store"), 1, str(SPEC))
            self.assertTrue(any("E0144" in d and "HostOnly.btrc" in d for d in res_miss.diagnostics), res_miss.diagnostics)

    def test_entry_exit_code_and_cli_args(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            # i32 main() returning exit status
            pkg1 = self._make_pkg(td, {"Program.btrc": "i32 main() {\n\treturn 7;\n}\n"}, name="ExitOnly")
            r1 = build.build(str(pkg1), str(td / "store"), 1, str(SPEC))
            self.assertEqual(r1.diagnostics, [])
            p1 = subprocess.run([r1.executable], capture_output=True, text=True)
            self.assertEqual(p1.returncode, 7)

            # i32 main(Vector<string> argv) receiving command-line arguments
            pkg2 = self._make_pkg(td, {
                "Program.btrc": (
                    "i32 main(Vector<string> argv) {\n"
                    "\tConsole.print(argv.length);\n"
                    "\tfor (i64 i = 1; i < argv.length; i += 1) {\n"
                    "\t\tConsole.print(argv[i]);\n"
                    "\t}\n"
                    "\treturn i32(argv.length);\n"
                    "}\n"
                ),
            }, name="WithArgs")
            r2 = build.build(str(pkg2), str(td / "store"), 1, str(SPEC))
            self.assertEqual(r2.diagnostics, [])
            p2 = subprocess.run([r2.executable, "alpha", "beta"], capture_output=True, text=True)
            self.assertEqual(p2.returncode, 3)
            self.assertEqual(p2.stdout.splitlines(), ["3", "alpha", "beta"])

            # Missing return in i32 main() rejected
            pkg3 = self._make_pkg(td, {"Program.btrc": "i32 main() {\n\ti32 x = 1;\n}\n"}, name="NoRet")
            r3 = build.build(str(pkg3), str(td / "store"), 1, str(SPEC))
            self.assertTrue(any("returns i32" in d for d in r3.diagnostics), r3.diagnostics)

            # Wrong argument type in main(i64 args) rejected
            pkg4 = self._make_pkg(td, {"Program.btrc": "i32 main(i64 args) {\n\treturn 0;\n}\n"}, name="BadArg")
            r4 = build.build(str(pkg4), str(td / "store"), 1, str(SPEC))
            self.assertTrue(r4.diagnostics, "expected error for main(i64 args)")


if __name__ == "__main__":
    unittest.main()
