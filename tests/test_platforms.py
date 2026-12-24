"""Step 15 tests for all 7 OS target overlays (`macos`, `ios`, `ipados`, `linux`, `windows`,
`android`, `web`): native host execution, multi-target cross-emit C verification, and helper checks.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build, loader, templates  # noqa: E402
from manifests import manifest  # noqa: E402

CORPUS = ROOT / "tests" / "corpus"
SPEC = ROOT / "spec"
ALL_OS_TARGETS = ("macos", "ios", "ipados", "linux", "windows", "android", "web")


class PlatformTargetsTests(unittest.TestCase):
    def _make_app(self, td: Path) -> Path:
        pkg = td / "PlatDemo"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest("PlatDemo", folders={"Library.Core": ROOT / "stdlib" / "Core"}))
        (pkg / "Program.btrc").write_text(
            "import Library.Core.Concurrency.{Task, Thread};\n\n"
            "i32 main(Vector<string> args) {\n"
            "\ti64 cpus = Thread.cpuCount();\n"
            "\ti64 base = 21;\n"
            "\tTask<i64> t = spawn(() => base * 2);\n"
            "\ti64 got = t.join();\n"
            "\tConsole.print(got);\n"
            "\treturn cpus >= 1 && args.length >= 1 ? 0 : 1;\n"
            "}\n"
        )
        return pkg

    def test_all_seven_os_targets_load_and_inherit_cleanly(self):
        loaded = loader.load(SPEC)
        self.assertEqual(templates.load(loaded).name, "c")
        for name in ALL_OS_TARGETS:
            t = templates.load(loaded, name)
            self.assertEqual(t.name, name)
            self.assertEqual(t.extends, "ios" if name == "ipados" else "c")
            self.assertTrue(t.probe, name)
        self.assertEqual(templates.load(loaded, "windows").probe_ext, "exe")
        self.assertEqual(templates.load(loaded, "web").probe_ext, "wasm")
        self.assertIn("-lkernel32", templates.load(loaded, "windows").flags_of("link", ""))
        self.assertEqual(templates.load(loaded, "linux").flags_of("link", "live").count("-rdynamic"), 1)
        self.assertIn("-undefined", templates.load(loaded, "macos").flags_for("patch"))

    def test_native_host_target_builds_and_runs_and_foreign_targets_cross_emit(self):
        host_target = "macos" if sys.platform == "darwin" else ("linux" if sys.platform.startswith("linux") else "")
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = self._make_app(td)
            store = str(td / "store")
            for target_name in ALL_OS_TARGETS:
                with self.subTest(target=target_name):
                    res = build.build(str(pkg), store, 2, str(SPEC), target=target_name)
                    self.assertEqual(res.diagnostics, [], target_name)
                    if target_name == host_target:
                        self.assertIsNotNone(res.executable, target_name)
                        run = subprocess.run([res.executable, "arg1"], check=True, capture_output=True, text=True)
                        self.assertEqual(run.returncode, 0)
                        self.assertEqual(run.stdout.strip(), "42")
                    else:
                        self.assertIsNone(res.executable, target_name)
                        self.assertTrue(res.outputs, f"{target_name} should cross-emit C outputs")
                        joined = "\n".join(Path(p).read_text() for p in res.outputs)
                        if target_name == "windows":
                            self.assertIn("#include <windows.h>", joined)
                            self.assertIn("CreateThread", joined)
                            self.assertNotIn("#include <pthread.h>", joined)
                            self.assertNotIn("#include <unistd.h>", joined)
                        elif target_name == "web":
                            self.assertNotIn("#include <pthread.h>", joined)
                            self.assertNotIn("#include <unistd.h>", joined)
                            self.assertNotIn("#include <dlfcn.h>", joined)
                            self.assertIn("btrc__thread_start__", joined)
                            # Web target emits pure ISO C11 with zero OS headers: compile & execute live as oracle!
                            cc = build.executable_on_path("cc")
                            exe = td / "web_oracle"
                            comp = subprocess.run(
                                [cc, "-std=c11", "-pedantic-errors", *res.outputs, "-o", str(exe)],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(comp.returncode, 0, comp.stderr)
                            wrun = subprocess.run([str(exe), "arg1"], check=True, capture_output=True, text=True)
                            self.assertEqual(wrun.returncode, 0)
                            self.assertEqual(wrun.stdout.strip(), "42")
                        else:
                            self.assertIn("#include <pthread.h>", joined)

    def test_a_windows_program_links_with_each_compiler(self):
        # They bring different sets of libraries: only what is in all of them can be named, as in Microsoft's own.
        found = [each for each in (["zig", "cc", "-target", "x86_64-windows-gnu"], ["x86_64-w64-mingw32-gcc"])
                 if build.executable_on_path(each[0])]
        if not found:
            self.skipTest("no compiler for Windows is on the path")
        flags = templates.load(loader.load(SPEC), "windows")
        with tempfile.TemporaryDirectory() as raw:
            pkg = self._make_app(Path(raw))
            made = build.build(str(pkg), str(Path(raw) / "store"), 2, str(SPEC), target="windows")
            self.assertEqual(made.diagnostics, [])
            for compiler in found:
                with self.subTest(compiler=compiler[0]):
                    exe = Path(raw) / f"{compiler[0]}.exe"
                    done = subprocess.run([*compiler, *flags.flags_for(""), *made.outputs, *flags.flags_of("link"), "-o",
                                           str(exe)], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertTrue(exe.exists())

    def test_live_profile_emits_platform_specific_loaders(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = self._make_app(td)
            store = str(td / "store")
            for target_name, needle in (("windows", "LoadLibraryA"), ("web", "btrc__live_lookup__")):
                res = build.build(str(pkg), store, 2, str(SPEC), target=target_name, profile="live")
                self.assertEqual(res.diagnostics, [], target_name)
                joined = "\n".join(Path(p).read_text() for p in res.outputs)
                self.assertIn(needle, joined, target_name)


if __name__ == "__main__":
    unittest.main()
