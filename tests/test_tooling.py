"""Tests for Step 13.5: btrc-build CLI (check, test, watch, bundle, fmt, docs, debug) and live hot-reload."""

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import tool_commands  # noqa: E402
from btrc import cli  # noqa: E402
from btrc.build import resolve_cc  # noqa: E402
from test_build import HELLO, Workspace  # noqa: E402


class ToolingTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "a test can't press Ctrl-C there without a console of its own")
    def test_a_program_ends_by_itself_after_ctrl_c(self):
        """Where a program can't take the place of btrc-build, both get the signal, and the status is the program's."""
        program = ("import sys, time\ntry:\n    print('runs', flush=True)\n    time.sleep(60)\n"
                   "except KeyboardInterrupt:\n    time.sleep(0.6)\n    sys.exit(7)")
        # A program in the background ignores the signal, and so does each one that it starts. These don't.
        starts = ("import signal, sys\nfrom btrc import cli\nsignal.signal(signal.SIGINT, signal.default_int_handler)\n"
                  "sys.exit(cli.start([sys.executable, '-c', sys.argv[1]], False))")
        with subprocess.Popen([sys.executable, "-B", "-c", starts, program], stdout=subprocess.PIPE, start_new_session=True,
                              env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")}) as started:
            self.assertEqual(started.stdout.readline(), b"runs\n")
            os.killpg(started.pid, signal.SIGINT)
            self.assertEqual(started.wait(20), 7)

    def test_the_c_compiler_has_the_arguments_that_it_was_given(self):
        ws, compiler = Workspace(self), resolve_cc()[0]
        self.assertEqual(ws.build().diagnostics, [])
        with mock.patch.dict(os.environ, BTRC_CC=f"{compiler} -DANOTHER"):
            made = ws.build()
            self.assertEqual((made.diagnostics, bool(made.executable)), ([], True))
            self.assertTrue([each for each in made.ran() if each.startswith("compile")], "it's another compiler")
            self.assertEqual(ws.build().ran(), [])
        with mock.patch.dict(os.environ, BTRC_CC=f"{compiler} --not-an-option"):
            self.assertIn("--not-an-option", "".join(ws.build().diagnostics))

    def test_check_test_fmt_docs_bundle_watch_and_debug_cli(self):
        ws = Workspace(self)
        shutil.rmtree(ws.package / "build", ignore_errors=True)
        # check (no C compile/link)
        self.assertEqual(cli.main(["check", str(ws.package), "--store", str(ws.store)]), 0)
        self.assertFalse((ws.package / "build" / "bin").exists())
        # check reports type error cleanly
        ws.edit("Geometry.btrc", "return x * x;", "return true;")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main(["check", str(ws.package), "--store", str(ws.store)]), 1)
        self.assertIn("E0103", err.getvalue())
        ws.edit("Geometry.btrc", "return true;", "return x * x;")
        # fmt --check and in-place fmt
        ws.edit("Geometry.btrc", "return x * x;", "return   x*x;")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["fmt", str(ws.package), "--check"]), 1)
        self.assertEqual(cli.main(["fmt", str(ws.package)]), 0)
        self.assertEqual(cli.main(["fmt", str(ws.package), "--check"]), 0)
        self.assertIn("return x * x;", (ws.package / "Geometry.btrc").read_text())
        # test runs executable and doc samples
        self.assertEqual(cli.main(["test", str(ws.package), "--store", str(ws.store)]), 0)
        # docs generates Markdown
        docs_dir = ws.root / "out_docs"
        self.assertEqual(cli.main(["docs", str(ws.package), "--store", str(ws.store), "--out", str(docs_dir)]), 0)
        self.assertTrue((docs_dir / "Geometry.md").exists())
        self.assertTrue((docs_dir / "index.md").exists())
        # bundle creates release binary + bundle.json manifest
        bundle_dir = ws.root / "bundle"
        self.assertEqual(cli.main(["bundle", str(ws.package), "--store", str(ws.store), "--out", str(bundle_dir)]), 0)
        manifest = json.loads((bundle_dir / "bundle.json").read_text())
        self.assertEqual(manifest["profile"], "release")
        self.assertEqual(len(manifest["outputs"]), 1)
        bundled_bin = bundle_dir / manifest["outputs"][0]["name"]
        self.assertEqual(subprocess.run([str(bundled_bin)], capture_output=True, text=True).stdout.splitlines(), HELLO)
        # watch runs bounded cycle cleanly
        self.assertEqual(cli.main(["watch", str(ws.package), "--store", str(ws.store), "--max-cycles", "1",
                                   "--interval", "1"]), 0)
        watched = tool_commands.command("watch", ws.package, "--max-cycles", "2", "--interval", "1", "--run")
        self.assertEqual((watched.returncode, watched.stdout.splitlines(), watched.stderr), (0, HELLO, ""))
        # debug --dry-run builds debug binary and writes LLDB script
        debugged = tool_commands.command("debug", ws.package, "--dry-run", "--batch", "breakpoint set --file Geometry.btrc --line 5")
        self.assertEqual((debugged.returncode, debugged.stderr), (0, ""))
        self.assertIn("lldb", debugged.stdout)
        lldb_script = (ws.package / "build" / "debug.lldb").read_text()
        self.assertIn("target.source-map", lldb_script)
        self.assertIn("Geometry.btrc", lldb_script)

    def test_lldb_stops_at_a_line_of_btrc(self):
        """After a full build, and after an edit, whose C the compiler gets through its input."""
        lldb = "/usr/bin/lldb" if sys.platform == "darwin" else shutil.which("lldb")
        if lldb is None:
            self.skipTest("there's no LLDB")
        ws = Workspace(self)
        for line, old, new in ((5, "x * x;", "x * x;"), (6, "return x * x;", "i32 twice = x + x;\n\treturn x * x + twice - 2 * x;")):
            ws.edit("Geometry.btrc", old, new)
            result = ws.build(profile="debug")
            self.assertEqual(result.diagnostics, [])
            asked = [f"breakpoint set --file Geometry.btrc --line {line}", "run", "frame variable", "kill"]
            # The development shell's own SDK has no LLDB, and the system's looks for one there.
            said = subprocess.run([lldb, "--batch", *(word for each in asked for word in ("-o", each)), result.executable],
                                  env={"PATH": "/usr/bin:/bin", "HOME": str(ws.root)}, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=120).stdout
            self.assertRegex(said, rf"stop reason = breakpoint 1\.1\n.*Hello__Geometry__square\(x=1\) at Geometry\.btrc:{line}:")
            self.assertEqual("(int32_t) twice = 2" in said, line == 6, said)

    def test_lsp_starts_the_language_server(self):
        messages = [{"id": 1, "method": "initialize", "params": {"processId": None, "rootUri": None, "capabilities": {}}},
                    {"id": 2, "method": "shutdown"}, {"method": "exit"}]
        sent = "".join(f"Content-Length: {len(text)}\r\n\r\n{text}" for text in (json.dumps({"jsonrpc": "2.0", **each}) for each in messages))
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "lsp", "--store", tool_commands.STORE], input=sent, capture_output=True,
                              text=True, timeout=300, env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")}, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn('"capabilities"', done.stdout)

    def test_live_hot_reload_cross_module_core_boxed_param_and_cached_revert(self):
        ws = Workspace(self)
        ws.write("Helper.btrc", "public i64 bump(i64 x) {\n\tFunction<i64()> f = () => { x += 1; return x; };\n\treturn f();\n}\n")
        ws.write("LiveMod.btrc", "import Hello.Helper;\n\npublic i64 version() {\n\treturn bump(10);\n}\n")
        ws.main(
            "i64 last = 0;",
            "i64 seen = 0;",
            "i64 spins = 0;",
            "while (spins < 500000000 && seen < 3) {",
            "\ti64 cur = version();",
            "\tif (cur != last) {",
            "\t\tConsole.print(cur);",
            "\t\tlast = cur;",
            "\t\tseen += 1;",
            "\t}",
            "\tspins += 1;",
            "}",
            before="import Hello.LiveMod;\n\n",
        )
        run = tool_commands.LiveRun(self, ws.package, ws.language, target="c")
        run.until(lambda: run.output.read_text() == "11\n")
        # First reload: change 10 -> 20 (calls Helper.bump with closure-boxed param).
        ws.edit("LiveMod.btrc", "bump(10)", "bump(20)")
        run.until(lambda: run.output.read_text() == "11\n21\n")
        # Second reload: revert 20 -> 10 (hits CAS store, MUST still hot-reload!).
        ws.edit("LiveMod.btrc", "bump(20)", "bump(10)")
        self.assertEqual(run.ended(), (0, "11\n21\n11\n", ""))
        self.assertEqual(run.names(), ["start", "patch", "patch"])

    def test_a_file_that_is_being_written(self):
        """Many editors empty a file, and then write it. No build in between says that something is wrong. Who really
        empties a file hears of what is missing then."""
        ws = Workspace(self)
        ws.main("Console.print(version());", before="import Hello.LiveMod;\n\n")
        path, texts = ws.package / "LiveMod.btrc", [f"public i64 version() {{\n\treturn {n};\n}}\n" for n in range(21)]
        path.write_text(texts[0])
        self.assertEqual(ws.build().diagnostics, [])
        done = threading.Event()

        def edit() -> None:
            for text in texts[1:]:
                with path.open("w") as file:
                    time.sleep(0.05)
                    file.write(text)
                time.sleep(0.01)
            done.set()

        writer = threading.Thread(target=edit)
        writer.start()
        self.addCleanup(writer.join)
        while not done.is_set():
            self.assertEqual(ws.build().diagnostics, [])
        made = ws.build()
        self.assertEqual(made.diagnostics, [])
        self.assertEqual(subprocess.run([made.executable], capture_output=True, text=True, check=True).stdout, "20\n")
        path.write_text("")
        self.assertIn("E0101", "".join(ws.build().diagnostics))

    def test_check_reports_cross_module_effects_duplicate_entry_and_empty_flag_value(self):
        # Empty `--opt=` does not swallow the next positional arg.
        vals, pos, err = cli.parse_args(["build", "--profile=", "pkg"])
        self.assertIsNone(err)
        self.assertEqual(vals["--profile"], "")
        self.assertEqual(pos, ["build", "pkg"])
        # Cross-module @realtime violation caught by `btrc-build check` without C compile.
        ws = Workspace(self)
        ws.write("Alloc.btrc", "public class Item { public i64 x = 1; }\npublic Item make() { return Item(); }\n")
        ws.write("Rt.btrc", "import Hello.Alloc;\n\n@realtime\npublic i64 bad() { Item v = make(); return v.x; }\n")
        err_io = io.StringIO()
        with redirect_stderr(err_io):
            self.assertEqual(cli.main(["check", str(ws.package), "--store", str(ws.store)]), 1)
        self.assertIn("E0136", err_io.getvalue())
        self.assertFalse((ws.package / "build" / "bin").exists())
        # Duplicate @entry across modules caught as E0113 by `btrc-build check`.
        ws2 = Workspace(self)
        ws2.write("Second.btrc", "void main() {}\n")
        err2 = io.StringIO()
        with redirect_stderr(err2):
            self.assertEqual(cli.main(["check", str(ws2.package), "--store", str(ws2.store)]), 1)
        self.assertIn("E0113", err2.getvalue())


if __name__ == "__main__":
    unittest.main()
