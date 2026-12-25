"""Tests for Step 13.5: btrc-build CLI (check, test, watch, bundle, fmt, docs, debug) and live hot-reload."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import tool_commands  # noqa: E402
from btrc import cli, live  # noqa: E402
from test_build import HELLO, Workspace  # noqa: E402


class ToolingTests(unittest.TestCase):
    def test_check_test_fmt_docs_bundle_watch_and_debug_cli(self):
        import shutil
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
        # debug --dry-run builds debug binary and writes LLDB script
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["debug", str(ws.package), "--store", str(ws.store), "--dry-run",
                                       "--batch", "breakpoint set --file Geometry.btrc --line 5"]), 0)
        self.assertIn("lldb", out.getvalue())
        lldb_script = (ws.package / "build" / "debug.lldb").read_text()
        self.assertIn("target.source-map", lldb_script)
        self.assertIn("Geometry.btrc", lldb_script)

    def test_lsp_starts_the_language_server(self):
        messages = [{"id": 1, "method": "initialize", "params": {"processId": None, "rootUri": None, "capabilities": {}}},
                    {"id": 2, "method": "shutdown"}, {"method": "exit"}]
        sent = "".join(f"Content-Length: {len(text)}\r\n\r\n{text}" for text in (json.dumps({"jsonrpc": "2.0", **each}) for each in messages))
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "lsp", "--store", tool_commands.own_store()], input=sent, capture_output=True,
                              text=True, timeout=300, env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")}, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn('"capabilities"', done.stdout)

    def test_live_hot_reload_swaps_function_body_in_running_process(self):
        ws = Workspace(self)
        ws.write("LiveMod.btrc", "public i32 version() {\n\treturn 1;\n}\n")
        ws.main(
            "i32 last = 0;",
            "i64 spins = 0;",
            "while (spins < 500000000) {",
            "\ti32 cur = version();",
            "\tif (cur != last) {",
            "\t\tConsole.print(cur);",
            "\t\tlast = cur;",
            "\t\tif (cur == 42) {",
            "\t\t\tbreak;",
            "\t\t}",
            "\t}",
            "\tspins += 1;",
            "}",
            before="import Hello.LiveMod;\n\n",
        )
        sess = live.LiveSession(ws.package, ws.store, ws.language)
        self.addCleanup(sess.stop)
        errs = sess.start()
        self.assertEqual(errs, [])
        pid_before = sess.proc.pid
        # Wait briefly so the running process prints initial `1` and enters its loop.
        time.sleep(0.05)
        # Edit LiveMod.btrc on disk to return 42 and trigger live patch reload without restarting!
        ws.edit("LiveMod.btrc", "return 1;", "return 42;")
        reloaded, poll_errs = sess.poll()
        self.assertEqual(poll_errs, [])
        self.assertTrue(reloaded)
        # Wait for the SAME process (same PID) to observe `42` and exit cleanly.
        self.assertEqual(sess.proc.wait(timeout=10), 0)
        self.assertEqual(sess.proc.pid, pid_before)
        out, err = sess.stop()
        self.assertEqual(err, "")
        self.assertEqual(out.splitlines(), ["1", "42"])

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
        sess = live.LiveSession(ws.package, ws.store, ws.language, target="c")
        self.addCleanup(sess.stop)
        self.assertEqual(sess.start(), [])
        time.sleep(0.05)
        # First reload: change 10 -> 20 (calls Helper.bump with closure-boxed param).
        ws.edit("LiveMod.btrc", "bump(10)", "bump(20)")
        reloaded1, errs1 = sess.poll()
        self.assertEqual(errs1, [])
        self.assertTrue(reloaded1)
        time.sleep(0.05)
        # Second reload: revert 20 -> 10 (hits CAS store, MUST still hot-reload!).
        ws.edit("LiveMod.btrc", "bump(20)", "bump(10)")
        reloaded2, errs2 = sess.poll()
        self.assertEqual(errs2, [])
        self.assertTrue(reloaded2)
        self.assertEqual(sess.proc.wait(timeout=10), 0)
        out, err = sess.stop()
        self.assertEqual(err, "")
        self.assertEqual(out.splitlines(), ["11", "21", "11"])

    def test_check_reports_cross_module_effects_duplicate_entry_and_empty_flag_value(self):
        # Empty `--opt=` does not swallow the next positional arg.
        vals, pos, _, _, err = cli.parse_args(["build", "--profile=", "pkg"])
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
