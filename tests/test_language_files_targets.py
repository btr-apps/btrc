"""Step 15 target inheritance (`@extends`), `@flags(stage, replace)`, `@probe(extension)`,
`BTRC_CC`, cross-emit fallback, `[[platform.modules]]`, and `i32 main(Vector<string> args)` tests.
"""

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build, loader, meta, reader, templates  # noqa: E402
from manifests import here, manifest, tables  # noqa: E402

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
        (pkg / "btrc.toml").write_text(manifest(name, folders={"Library.Core": ROOT / "stdlib" / "Core"}))
        for rel, body in files.items():
            p = pkg / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        if toml:
            tables(pkg, toml)
        return pkg

    def test_the_names_in_a_supplied_functions_template_are_reserved_from_the_start(self):
        # Waiting for the first call to reserve these names would make local names depend on what the worker built before.
        language = loader.load(SPEC)
        target = templates.load(language, "c")
        for kind, name in (("native", "processors__"), ("helper", "sysconf")):
            emits = (each.only("emit") for written in language.targets["c"].templates[kind].values()
                     for each in written if each.all("emit"))
            self.assertTrue(any(re.search(rf"\b{name}\b", text) for emit in emits
                                for text in (emit.text(), *emit.named.values())), name)
            self.assertIn(name, target.identifiers)

    def test_a_build_without_a_target_is_for_the_computer_that_it_runs_on(self):
        for said, name in (("Darwin", "macos"), ("Linux", "linux"), ("Windows_NT", "windows"), ("Plan9", "c")):
            with mock.patch.object(meta, "system", return_value=said):
                self.assertEqual(meta.select_btrd_files(SPEC)[0], name)
                self.assertEqual(templates.load(loader.load(SPEC)).name, name)
                self.assertEqual([each for each in ("macos", "linux", "windows")
                                  if not templates.load(loader.load(SPEC), each).foreign], [name] if name != "c" else [])

    def test_target_extends_chain_flags_replace_and_probe_ext(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            sp = self._copy_spec(td)
            (sp / "targets" / "child_a.btrd").write_text(
                '@extends(c)\n'
                '@flags("-DBTRC_CHILD_A=1")\n'
                '@flags("-O1", profile = default, replace)\n'
                '@flags(stage = link, "-lc")\n'
                '@flags(stage = link, "-lc", profile = linkonly)\n'
                '@probe("int main(void) { return 0; }\\n", extension = "binx")\n'
                'target child_a;\n'
                '@emit("btrc__child_first__()", helpers = "static inline int64_t btrc__child_first__(void) {{ return 77; }}")\n'
                '@include("stdint.h")\n'
                'helper childFirst;\n'
                '@emit("btrc__cpu_count__()", helpers = "static inline int64_t btrc__cpu_count__(void) {{ return {helper.childFirst}; }}")\n'
                '@include("stdint.h")\n'
                'helper cpuCountImpl;\n'
            )
            (sp / "targets" / "grand_b.btrd").write_text(
                '@extends(child_a)\n'
                '@flags("-DBTRC_GRAND_B=1")\n'
                'target grand_b;\n'
            )
            (sp / "targets" / "part_parent.btrd").write_text('@extends(c)\n@partial\ntarget part_parent;\n')
            (sp / "targets" / "part_child.btrd").write_text('@extends(part_parent)\ntarget part_child;\n')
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
            # @default isn't inherited by child_a or grand_b.
            self.assertEqual(templates.load(loaded).name, here())
            tb = templates.load(loaded, "grand_b")
            self.assertEqual(tb.extends, "child_a")
            self.assertEqual(tb.probe_ext, "binx")
            self.assertIn("-DBTRC_CHILD_A=1", tb.flags_for(""))
            self.assertIn("-DBTRC_GRAND_B=1", tb.flags_for(""))
            self.assertIn("-O1", tb.flags_for(""))
            self.assertNotIn("-O0", tb.flags_for(""))
            self.assertEqual(tb.flags_of("link", ""), ["-lm", "-lc"])
            self.assertIsNotNone(tb.flags_for("linkonly"))
            self.assertEqual(tb.flags_of("link", "linkonly"), ["-lm", "-lc", "-lc"])
            self.assertTrue(templates.load(loaded, "part_parent").partial)
            self.assertFalse(templates.load(loaded, "part_child").partial)

            pkg = self._make_pkg(td, {"Program.btrc": "import Library.Core.Concurrency.Thread;\n\nvoid main() {\n\tConsole.print(Thread.cpuCount());\n}\n"})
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
            ('@extends(c)\n@flags("-O1", stage = bogus)\ntarget bad4;\n', "`stage` must be one of compile, link, "),
            ('@extends(c)\n@flags("-lm", stage = link, lines)\ntarget bad5;\n', "`lines` is only valid for `stage = compile`"),
            ('@extends(c)\n@flags()\ntarget bad6;\n', "needs at least one flag or `replace`"),
            ('@extends(c)\n@probe("int main(void){return 0;}", extension = 42)\ntarget bad7;\n',
             "@probe `extension` must be a string"),
            # A target keeps its place when it takes what another has.
            ('@extends(c)\n@format(words)\ntarget bad8;\n', "targets/bad.btrd:1: bad8 can't combine @format with @probe"),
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

            # BTRC_CC pointing to a directory fails cleanly with E0900 (no IsADirectoryError).
            os.environ["BTRC_CC"] = str(td)
            try:
                res_dir_cc = build.build(str(pkg), str(td / "store_dir_cc"), 1, str(sp), target="foreign_os")
            finally:
                if old_cc is None:
                    os.environ.pop("BTRC_CC", None)
                else:
                    os.environ["BTRC_CC"] = old_cc
            self.assertTrue(any("E0900" in d for d in res_dir_cc.diagnostics), res_dir_cc.diagnostics)

    def test_each_system_has_its_own_file_for_one_module(self):
        host = "macos" if sys.platform == "darwin" else "linux"
        entry = '[[platform.modules]]\nmodule = "Demo.Power"\nos = ["{}"]\nfile = "Power{}.btrc"\n\n'
        files = {
            "PowerHere.btrc": "public class Power {\n\tpublic static i64 level() {\n\t\treturn 80;\n\t}\n}\n",
            "PowerThere.btrc": "not btrc, so it must not be read here\n",
            "Program.btrc": "import Demo.Power;\n\nvoid main() {\n\tConsole.print(Power.level());\n}\n",
        }

        def output(td: Path, toml: str, name: str = "Demo", target: str = "") -> tuple[list[str], str]:
            pkg = self._make_pkg(td, files, name, toml)
            result = build.build(str(pkg), str(td / "store"), 1, str(SPEC), target=target)
            return result.diagnostics, (subprocess.run([result.executable], check=True, capture_output=True, text=True).stdout
                                        if result.executable else "")

        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            both = entry.format(host, "Here") + entry.format("windows", "There")
            self.assertEqual(output(td, both), ([], "80\n"))
            # Editing the manifest gives the module another file.
            files["PowerThere.btrc"] = files["PowerHere.btrc"].replace("80", "20")
            self.assertEqual(output(td, entry.format("windows", "Here") + entry.format(host, "There")), ([], "20\n"))
            # The file has no second name, and a system without a file has no such module.
            files["Program.btrc"] = files["Program.btrc"].replace("Demo.Power;", "Demo.PowerHere;")
            self.assertEqual(output(td, both)[0], ["Program.btrc:1:8: error E0112: there's no module 'Demo.PowerHere'"])
            files["Program.btrc"] = files["Program.btrc"].replace("Demo.PowerHere;", "Demo.Power;")
            missing = "Program.btrc:1:8: error E0112: 'Demo.{}' isn't available for " + f"{host}: it is for {{}}"
            others = entry.format("windows", "There") + entry.format("web", "Here")
            self.assertEqual(output(td, others)[0], [missing.format("Power", "windows, web")])
            # The same for a file that keeps its name, and for the module of a binding.
            kept = '[[platform.modules]]\nos = ["windows", "web"]\nmodules = ["PowerThere.btrc"]\n\n'
            bound = '[[native.bindings]]\nmodule = "Demo.RawPower"\nos = ["windows"]\nheader = ["power.h"]\n\n'
            written = files["Program.btrc"]
            for name, toml, systems in (("PowerThere", kept, "windows, web"), ("RawPower", bound, "windows")):
                files["Program.btrc"] = written.replace("Demo.Power;", f"Demo.{name};")
                self.assertEqual(output(td, toml)[0], [missing.format(name, systems)])
            files["Program.btrc"] = written
            twice = output(td, entry.format(host, "Here") + entry.format(host, "There"))[0]
            self.assertEqual(twice, ["error E0004: two modules are named 'Demo.Power': PowerHere.btrc and PowerThere.btrc"])
            for wrong, message in (
                    (entry.format(host, "Here").replace("Demo.Power", "Demo.class"), "invalid platform module name 'Demo.class'"),
                    (f'[[platform.modules]]\nos = ["{host}"]\nmodule = "Demo.Power"\nmodules = ["PowerHere.btrc"]\n',
                     "invalid btrc.toml: [[platform.modules]] needs 'os' and 'modules' string lists, "
                     "or 'os', a 'module' name and its 'file'")):
                self.assertIn(f"btrc.toml: error E0144: {message}", output(td, wrong)[0])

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

            # Path traversal outside package root in [[platform.modules]] fails with E0144.
            pkg_esc = self._make_pkg(td, {
                "Program.btrc": "void main() {\n\tConsole.print(1);\n}\n",
            }, name="EscapePlat", toml=f'[[platform.modules]]\nos = ["{host_os}"]\nmodules = ["../outside.btrc"]\n')
            res_esc = build.build(str(pkg_esc), str(td / "store_esc"), 1, str(SPEC))
            self.assertTrue(any("E0144" in d for d in res_esc.diagnostics), res_esc.diagnostics)

            # @prelude package with [[platform.modules]] excludes inactive OS prelude file cleanly.
            pre_pkg = td / "PlatPre"
            pre_pkg.mkdir()
            (pre_pkg / "btrc.toml").write_text(manifest("PlatPre", folders={"Library.Core": ROOT / "stdlib" / "Core"}, prelude=True))
            tables(pre_pkg,
                f'[[platform.modules]]\nos = ["{other_os}"]\nmodules = ["BadOther.btrc"]\n'
            )
            (pre_pkg / "BadOther.btrc").write_text("syntax error in inactive prelude module\n")
            (pre_pkg / "GoodPre.btrc").write_text("public i64 preVal() {\n\treturn 99;\n}\n")
            app_pre = td / "UsePlatPre"
            app_pre.mkdir()
            (app_pre / "btrc.toml").write_text(manifest("UsePlatPre", folders={"Library.Core": ROOT / "stdlib" / "Core", "PlatPre": pre_pkg}))
            (app_pre / "Program.btrc").write_text("void main() {\n\tConsole.print(preVal());\n}\n")
            res_pre = build.build(str(app_pre), str(td / "store_pre"), 1, str(SPEC))
            self.assertEqual(res_pre.diagnostics, [], res_pre.diagnostics)
            self.assertEqual(subprocess.run([res_pre.executable], check=True, capture_output=True, text=True).stdout.strip(), "99")

            # Read-only dependency package with [[native.bindings]] builds cleanly into consumer build/bindings.
            ro_dep = td / "RoDep"
            ro_dep.mkdir()
            (ro_dep / "btrc.toml").write_text(manifest("RoDep", folders={"Library.Core": ROOT / "stdlib" / "Core"}))
            (ro_dep / "ro.h").write_text("static inline int ro_add(int a, int b) { return a + b; }\n")
            tables(ro_dep,
                '[[native.bindings]]\nmodule = "RoDep.Raw"\nconventions = "c"\nheader = ["ro.h"]\nsymbols = ["ro_add"]\n'
            )
            ro_dep.chmod(0o555)
            try:
                ro_app = td / "RoApp"
                ro_app.mkdir()
                (ro_app / "btrc.toml").write_text(manifest("RoApp", folders={"Library.Core": ROOT / "stdlib" / "Core", "RoDep": ro_dep}))
                (ro_app / "Program.btrc").write_text("import RoDep.Raw;\nvoid main() {\n\tConsole.print(ro_add(19, 23));\n}\n")
                res_ro = build.build(str(ro_app), str(td / "store_ro"), 1, str(SPEC))
                self.assertEqual(res_ro.diagnostics, [], res_ro.diagnostics)
                self.assertEqual(subprocess.run([res_ro.executable], check=True, capture_output=True, text=True).stdout.strip(), "42")
                self.assertFalse((ro_dep / "build").exists())
                # Switching target="" -> target="c" AND inserting a new dependency before RoDep keeps local headers valid.
                dep0 = td / "DepZero"
                dep0.mkdir()
                (dep0 / "btrc.toml").write_text(manifest("DepZero", folders={"Library.Core": ROOT / "stdlib" / "Core"}))
                (dep0 / "Zero.btrc").write_text("public i64 zeroVal() {\n\treturn 0;\n}\n")
                (ro_app / "btrc.toml").write_text(manifest("RoApp", folders={"Library.Core": ROOT / "stdlib" / "Core", "DepZero": dep0, "RoDep": ro_dep}))
                for obj in (ro_app / "build").rglob("*.o"):
                    obj.unlink()
                res_ro2 = build.build(str(ro_app), str(td / "store_ro"), 1, str(SPEC), target="c")
                self.assertEqual(res_ro2.diagnostics, [], res_ro2.diagnostics)
                self.assertEqual(subprocess.run([res_ro2.executable], check=True, capture_output=True, text=True).stdout.strip(), "42")

                # Another system's target is foreign under selective loading, and each target has its own folder of bindings.
                from btrc import jobs
                for _pass in range(2):
                    mt = jobs.target_of({"language": str(SPEC), "identity": "r3", "store": str(td / "store_m"), "target": "metal"})
                    self.assertTrue(mt.foreign)
                res_m = build.build(str(ro_app), str(td / "store_ro"), 1, str(SPEC), target="metal")
                self.assertTrue((ro_app / "build" / "bindings" / "metal").is_dir())
                self.assertTrue((ro_app / "build" / "bindings" / "c").is_dir())
                # Subsequent target="c" build hits fast unchanged() path (0 files read, 0 store lookups).
                res_c_fast = build.build(str(ro_app), str(td / "store_ro"), 1, str(SPEC), target="c")
                self.assertEqual(res_c_fast.diagnostics, [])
                self.assertEqual(res_c_fast.files_read, 0)
                self.assertEqual(res_c_fast.lookups, 0)
            finally:
                ro_dep.chmod(0o755)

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

            # void main(Vector<string> args) receiving command-line arguments
            pkg5 = self._make_pkg(td, {"Program.btrc": "void main(Vector<string> args) {\n\tConsole.print(args.length);\n}\n"}, name="VoidArgs")
            r5 = build.build(str(pkg5), str(td / "store"), 1, str(SPEC))
            self.assertEqual(r5.diagnostics, [])
            p5 = subprocess.run([r5.executable, "alpha"], capture_output=True, text=True)
            self.assertEqual((p5.returncode, p5.stdout), (0, "2\n"))

            # Unhygienic argIdx shadowing prevented AND @arg OOB throws IndexError cleanly
            pkg6 = self._make_pkg(td, {
                "Program.btrc": (
                    "i32 main(Vector<string> argIdx) {\n"
                    "\tbool negOob = false;\n"
                    "\tbool hiOob = false;\n"
                    "\ttry { string x = @arg(-1); Console.print(x); } catch (IndexError e) { negOob = true; }\n"
                    "\ttry { string y = @arg(999); Console.print(y); } catch (IndexError e) { hiOob = true; }\n"
                    "\tbool safeLen = @argLength(-1) == 0 && @argLength(999) == 0;\n"
                    "\tConsole.print(f\"{argIdx.length}:{negOob}:{hiOob}:{safeLen}\");\n"
                    "\treturn 0;\n"
                    "}\n"
                ),
            }, name="ArgSafety")
            r6 = build.build(str(pkg6), str(td / "store"), 1, str(SPEC))
            self.assertEqual(r6.diagnostics, [], r6.diagnostics)
            p6 = subprocess.run([r6.executable, "one"], check=True, capture_output=True, text=True)
            self.assertEqual(p6.stdout.strip(), "2:true:true:true")


if __name__ == "__main__":
    unittest.main()
