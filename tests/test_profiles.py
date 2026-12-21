"""Tests for build profiles (default, debug, release, live) and target-driven `#line` debug info."""

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_build import HELLO, Workspace  # noqa: E402


class ProfilesAndLines(unittest.TestCase):
    def test_debug_release_live_profiles_coexist_and_run(self):
        ws = Workspace(self)
        r_def = build(ws.package, ws.store, language=ws.language)
        r_dbg = build(ws.package, ws.store, language=ws.language, profile="debug")
        r_rel = build(ws.package, ws.store, language=ws.language, profile="release")
        r_live = build(ws.package, ws.store, language=ws.language, profile="live")
        for res in (r_def, r_dbg, r_rel, r_live):
            self.assertEqual(res.diagnostics, [])
            self.assertEqual(ws.output(res), HELLO)
        # Each profile writes to its own build output path and no-ops cleanly afterward.
        self.assertNotEqual(r_def.executable, r_dbg.executable)
        self.assertNotEqual(r_dbg.executable, r_rel.executable)
        self.assertEqual(build(ws.package, ws.store, language=ws.language, profile="debug").ran(), [])
        self.assertEqual(build(ws.package, ws.store, language=ws.language, profile="release").ran(), [])
        # Default and release emit no `#line` directives; debug and live emit relative `#line` directives.
        def_c = (ws.package / "build" / "c" / "Hello.Program.c").read_text()
        rel_c = (ws.package / "build" / "c-release" / "Hello.Program.c").read_text()
        dbg_c = (ws.package / "build" / "c-debug" / "Hello.Program.c").read_text()
        live_c = (ws.package / "build" / "c-live" / "Hello.Program.c").read_text()
        self.assertNotIn("#line ", def_c)
        self.assertNotIn("#line ", rel_c)
        self.assertIn('#line 6 "Program.btrc"', dbg_c)
        self.assertIn('#line 6 "Program.btrc"', live_c)
        # Debug object embeds the btrc source filename in debug info.
        obj = (ws.package / "build" / "objects" / "c-debug" / "Hello.Program.o").read_bytes()
        self.assertIn(b"Program.btrc", obj)

    def test_moving_function_in_debug_profile_reuses_check_cache(self):
        ws = Workspace(self)
        r1 = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r1.diagnostics, [])
        dbg_file = ws.package / "build" / "c-debug" / "Hello.Geometry.c"
        before_lines = [int(m) for m in re.findall(r'#line (\d+) "Geometry\.btrc"', dbg_file.read_text())]
        self.assertTrue(before_lines)
        # Insert 10 blank lines above `square`: line numbers shift by +10, but check stays cached!
        geom = ws.package / "Geometry.btrc"
        geom.write_text("\n" * 10 + geom.read_text())
        r2 = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r2.diagnostics, [])
        self.assertNotIn("check Hello.Geometry.square", r2.ran())
        self.assertIn("compile Hello.Geometry", r2.ran())
        after_lines = [int(m) for m in re.findall(r'#line (\d+) "Geometry\.btrc"', dbg_file.read_text())]
        self.assertEqual(after_lines, [n + 10 for n in before_lines])
        self.assertEqual(ws.output(r2), HELLO)

    def test_debug_profile_generic_instances_have_line_directives(self):
        ws = Workspace(self)
        ws.write("Box.btrc", "public T bump<T : integer>(T x) {\n\tT y = x + 1;\n\treturn y;\n}\n")
        ws.main("Console.print(bump(i64(41)));", before="import Hello.Box;\n\n")
        r = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r.diagnostics, [])
        self.assertEqual(ws.output(r), ["42"])
        inst_c = (ws.package / "build" / "c-debug" / "instances" / "Hello.Box.c").read_text()
        self.assertIn('#line 2 "Box.btrc"', inst_c)
        self.assertIn('#line 3 "Box.btrc"', inst_c)

    def test_unknown_profile_reports_e0004(self):
        ws = Workspace(self)
        r = build(ws.package, ws.store, language=ws.language, profile="bogus")
        self.assertEqual(r.diagnostics, ["error E0004: target 'c' has no profile 'bogus'"])

    def test_cli_profile_flag_runs_program(self):
        ws = Workspace(self)
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "btrc", "run", str(ws.package), "--store", str(ws.store),
             "--profile", "debug"],
            capture_output=True, text=True, env={"PYTHONPATH": str(ROOT / "engine" / "python"),
                                                 "PATH": subprocess.os.environ["PATH"]},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), HELLO)


if __name__ == "__main__":
    unittest.main()
