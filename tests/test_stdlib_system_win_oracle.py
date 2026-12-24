"""Real MinGW-w64 header verification and live host unit tests for Windows formatting/path logic.

Verifies that ALL 7 Windows binding modules (`Interop.Windows.Raw`, `Library.System.RawWinFs`, `Library.System.RawWinMapping`,
`RawWinProc`, `RawWinAttr`, `RawWinFind`, `RawWinPseudo`) bind with zero diagnostics and compile
under strict ISO C11 (`clang --target=x86_64-pc-windows-gnu -std=c11 -pedantic-errors -fsyntax-only`)
against REAL MinGW-w64 headers, AND executes live host unit tests for `WinProcessFormat` and
`Path.isRootOnly`.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_system_win_oracle.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from tests.test_interop import _unwrapped_clang  # noqa: E402

STDLIB = ROOT / "stdlib"


def _find_real_mingw_headers() -> Path | None:
    """Dynamically locates real MinGW-w64 headers via `zig env` or Nix store scan (never hardcoded hashes)."""
    zig = shutil.which("zig")
    if zig:
        try:
            out = subprocess.check_output([zig, "env"], text=True, timeout=10)
            info = json.loads(out)
            lib_dir = info.get("lib_dir")
            if lib_dir:
                cand = Path(lib_dir) / "libc" / "include" / "any-windows-any"
                if (cand / "windows.h").is_file():
                    return cand
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    nix_store = Path("/nix/store")
    if nix_store.is_dir():
        for pattern in (
            "*-zig-*/lib/zig/libc/include/any-windows-any",
            "*mingw*/include",
        ):
            for cand in sorted(nix_store.glob(pattern)):
                if (cand / "windows.h").is_file() and (cand / "bcrypt.h").is_file() and (cand / "psapi.h").is_file():
                    return cand
    return None


class TestLibrarySystemWindowsRealSdkAndFormat(unittest.TestCase):
    def test_real_mingw_w64_headers_bind_and_strict_c11_compile(self):
        mingw = _find_real_mingw_headers()
        if mingw is None:
            self.skipTest("real MinGW-w64 headers not found in PATH or /nix/store")
        unw = _unwrapped_clang()
        self.assertIsNotNone(unw, "unwrapped clang required for real MinGW-w64 strict C11 verification")

        with tempfile.TemporaryDirectory(prefix="btrc-sys-mingw-") as raw:
            td = Path(raw)
            win_copy = td / "InteropWindowsCopy"
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "Interop" / "Windows", win_copy)
            shutil.copytree(STDLIB / "System", sys_copy)

            app = td / "WinMinGWApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WinMinGWApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Interop.Windows;\n"
            )
            (app / "Main.btrc").write_text("""import Interop.Windows.Win32;
import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.Power;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Sync;
import Library.System.Terminal;

void main() {
	i64 mono = Clock.monotonicNanos();
	i64 wall = Clock.realtimeNanos();
	Mutex mu = Mutex();
	CondVar cv = CondVar();
	mu.withLock(() => { cv.wakeAll(); });
	PowerState ps = PowerState.current();
	Env.set("BTRC_MINGW", "1");
	string? v = Env.get("BTRC_MINGW");
	string host = Env.hostName();
	i64 page = Env.pageSize();

	File f = File.openAppend("C:\\\\temp\\\\append.log");
	try {
		f.writeAll("hi".toBytes());
		i64 pos = f.seek(0, SeekFrom.Current);
		f.truncate(pos);
		FileInfo fi = f.fileInfo();
		Console.print(fi.size);
	} finally {
		f.close();
	}
	File.symlink("append.log", "C:\\\\temp\\\\append.lnk");
	string target = File.readLink("C:\\\\temp\\\\append.lnk");
	FileInfo statInfo = File.info("C:\\\\temp\\\\append.lnk");
	FileInfo lstatInfo = File.linkInfo("C:\\\\temp\\\\append.lnk");
	Vector<DirEntry> ents = Directory.list("C:\\\\temp");
	string cwd = Directory.current();

	MappedFile mf = MappedFile.openReadOnly("C:\\\\temp\\\\append.log");
	try {
		Console.print(mf.length);
	} finally {
		mf.close();
	}

	ProcessSnapshot snap = ProcessMetrics.sample();
	ProcessOutput out = Process.run("cmd.exe", ["/c", "echo ok"], {"PATH": "C:\\\\Windows"}, "C:\\\\temp", "data".toBytes(), 500);
	ChildProcess ch = Process.spawn("cmd.exe", ["/c", "exit 259"], ["FOO=bar"]);
	try {
		i32? code = ch.tryWait();
		Console.print(code || 0);
	} finally {
		ch.close();
	}
	bool tty = Terminal.isTty();
	Console.print(f"{mono}:{wall}:{ps.lowPowerMode}:{v != null}:{host}:{page}:{target}:{statInfo.isSymlink}:{lstatInfo.isSymlink}:{ents.length}:{cwd}:{snap.rssBytes}:{out.exitCode}:{tty}");
}
""")

            old_sdk = os.environ.get("SDKROOT")
            try:
                os.environ["SDKROOT"] = str(mingw)
                r_win = build.build(win_copy, td / "store_win", target="windows", jobs=2, check_only=True)
                self.assertEqual(r_win.diagnostics, [], r_win.diagnostics)
                r_sys = build.build(sys_copy, td / "store_sys", target="windows", jobs=2, check_only=True)
                self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                r_app = build.build(app, td / "store_app", target="windows", jobs=2)
                self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
                self.assertTrue(r_app.outputs)

                # Confirm all 7 Windows binding modules were emitted against real MinGW-w64 headers.
                emitted_names = {Path(p).name for p in r_app.outputs}
                for mod in (
                    "Interop.Windows.Raw.c",
                    "Library.System.RawWinFs.c",
                    "Library.System.RawWinMapping.c",
                    "Library.System.RawWinProc.c",
                    "Library.System.RawWinAttr.c",
                    "Library.System.RawWinFind.c",
                    "Library.System.RawWinPseudo.c",
                ):
                    self.assertIn(mod, emitted_names, f"Missing emitted binding module `{mod}`")

                # Verify zero-allocation ClockWindows (no calloc inside ClockWindows.c) and MSDN-compliant overlapped WriteFile.
                clock_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith("Library.System.ClockBackend.c"))
                self.assertNotIn("calloc", clock_c)
                # The binding wrappers the clock calls return their struct by value, so they allocate no record either.
                for mod, fn in (("Interop.Windows.Raw", "QueryPerformanceCounter"), ("Interop.Windows.Raw", "QueryPerformanceFrequency"),
                                ("Library.System.RawWinFs", "GetSystemTimePreciseAsFileTime")):
                    raw_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith(f"{mod}.c"))
                    start = raw_c.index(f"__{fn}(void) {{")
                    self.assertNotIn("alloc__", raw_c[start:raw_c.index("\n}\n", start)], fn)
                proc_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith("Library.System.ProcessBackend.c"))
                self.assertIn("UpdateProcThreadAttribute", proc_c)
                self.assertIn("DeleteProcThreadAttributeList", proc_c)
                self.assertIn("ResetEvent", proc_c)
                self.assertIn("WaitForMultipleObjects", proc_c)
                self.assertIn("AssignProcessToJobObject", proc_c)
                self.assertIn("TerminateJobObject", proc_c)
                self.assertIn("PIPE_REJECT_REMOTE_CLIENTS", proc_c)
                self.assertIn("WAIT_FAILED", proc_c)
                self.assertNotIn("STILL_ACTIVE", proc_c)
                raw_fs_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith("Library.System.RawWinFs.c"))
                self.assertIn("GetCurrentDirectoryW", raw_fs_c)
                self.assertIn("SystemStatusFlag", raw_fs_c)

                # Compile EVERY emitted Windows C file under strict ISO C11 `-pedantic-errors` against REAL MinGW-w64 headers!
                for c_file in r_app.outputs:
                    if "Library.System" in c_file or "Interop.Windows" in c_file or "WinMinGWApp" in c_file:
                        cp = subprocess.run(
                            [
                                unw,
                                "--target=x86_64-pc-windows-gnu",
                                "-std=c11",
                                "-pedantic-errors",
                                "-fsyntax-only",
                                "-isystem",
                                str(mingw),
                                c_file,
                            ],
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(cp.returncode, 0, f"MinGW-w64 strict C11 failed for {c_file}:\n{cp.stderr}")
            finally:
                if old_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = old_sdk

    def test_win_process_format_and_path_root_live_host(self):
        """Runs a live host test exercising `WinProcessFormat` (quoting, env merge/sort, UTF-16LE block) and `Path.isRootOnly`."""
        with tempfile.TemporaryDirectory(prefix="btrc-sys-winfmt-") as raw:
            td = Path(raw)
            app = td / "WinFmtHostApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WinFmtHostApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Interop.Windows;\n"
            )
            (app / "Main.btrc").write_text("""import Interop.Windows.WideString;
import Library.System.Path;
import Library.System.WinProcessFormat;

string makeNulString(string prefix, string suffix) {
	MemoryRange<u8> raw = MemoryRange.allocate<u8>(prefix.length + 1 + suffix.length);
	for (i64 i = 0; i < prefix.length; i += 1) {
		raw[i] = prefix.byteAt(i);
	}
	raw[prefix.length] = 0;
	for (i64 i = 0; i < suffix.length; i += 1) {
		raw[prefix.length + 1 + i] = suffix.byteAt(i);
	}
	return string.fromBytes(raw, raw.length);
}

bool rejects(string program, string arg) {
	try {
		buildWinCommandLine(program, [arg]);
	} catch (InvalidArgumentError ignored) {
		return true;
	}
	return false;
}

void main() {
	// 1. quoteWinArg & buildWinCommandLine
	bool qEmpty = quoteWinArg("") == "\\"\\"";
	bool qPlain = quoteWinArg("hello") == "hello";
	bool qSpace = quoteWinArg("a b") == "\\"a b\\"";
	bool qTab = quoteWinArg("a\\tb") == "\\"a\\tb\\"";
	bool qQuotes = quoteWinArg("a\\"b") == "\\"a\\\\\\"b\\"";
	bool qTrailBs = quoteWinArg("C:\\\\Program Files\\\\") == "\\"C:\\\\Program Files\\\\\\\\\\"";
	bool qBsQuote = quoteWinArg("foo\\\\\\"bar") == "\\"foo\\\\\\\\\\\\\\"bar\\"";
	bool cmdLineOk = buildWinCommandLine("app.exe", ["plain", "two words", ""]) == "\\"app.exe\\" plain \\"two words\\" \\"\\"";
	bool dirSlashOk = buildWinCommandLine("C:\\\\my tools\\\\x", []) == "\\"C:\\\\my tools\\\\x\\"";
	bool batchOk = isWinBatchFile("a.bat") && isWinBatchFile("C:\\\\b.CMD. .") && !isWinBatchFile("bat") && !isWinBatchFile("a.bat.exe")
		&& buildWinCommandLine("a.bat", ["x&y", "z"]) == "cmd.exe /e:on /v:off /d /c \\"\\"a.bat\\" \\"x&y\\" \\"z\\"\\"";
	bool unsafeRejected = rejects("a.bat", "q\\"&calc") && rejects("a.cmd", "%PATH%") && rejects("a.bat ", "x\\ny") && rejects("a\\"b.exe", "x") && !rejects("a.exe", "%q\\"");

	bool qNulRejected = false;
	try {
		quoteWinArg(makeNulString("ab", "cd"));
	} catch (InvalidArgumentError ignored) {
		qNulRejected = true;
	}
	bool cmdNulRejected = false;
	try {
		buildWinCommandLine(makeNulString("cmd", ".exe"), []);
	} catch (InvalidArgumentError ignored) {
		cmdNulRejected = true;
	}

	// 2. encodeWinEnvBlock empty -> 4 zero bytes (double-NUL UTF-16LE)
	MemoryRange<u8> emptyBlock = encodeWinEnvBlock([]);
	bool emptyBlockOk = emptyBlock.length == 4 && emptyBlock[0] == 0 && emptyBlock[1] == 0 && emptyBlock[2] == 0 && emptyBlock[3] == 0;

	// 3. mergeWinEnvList case-insensitive override + case-insensitive sort
	Vector<string> baseEnv = ["zeta=1", "Path=C:\\\\Old", "ALPHA=a"];
	Map<string, string> overrides = {"PATH": "C:\\\\New", "beta": "b"};
	Vector<string> merged = mergeWinEnvList(baseEnv, overrides);
	bool mergeOk = merged.length == 4 && merged[0] == "ALPHA=a" && merged[1] == "beta=b" && merged[2] == "PATH=C:\\\\New" && merged[3] == "zeta=1";

	// 4. encodeWinEnvBlock sorts unsorted inputs & double-NUL terminates UTF-16LE
	MemoryRange<u8> block = encodeWinEnvBlock(["z=2", "A=1"]);
	// "A=1\\0z=2\\0\\0" -> 4 + 4 + 1 = 9 u16 units = 18 bytes
	bool blockOk = block.length == 18 && block[0] == 'A' && block[1] == 0 && block[6] == 0 && block[7] == 0 && block[8] == 'z' && block[14] == 0 && block[15] == 0 && block[16] == 0 && block[17] == 0;

	// Names that differ only in case are one variable to Windows: the last one stays, also outside ASCII, but a dotless i is not an I.
	bool caseOk = encodeWinEnvBlock(["Path=1", "PATH=3"]).length == 16
		&& mergeWinEnvList(["\u00e9a=1", "\u00c9A=2"], null).length == 1 && mergeWinEnvList(["\u0131=1", "I=2"], null).length == 2;

	// 5. Env validation rejects NUL in values, NUL in keys, missing '=', empty key
	bool valNulRejected = false;
	try {
		mergeWinEnvList([], {"OK": makeNulString("bad", "val")});
	} catch (InvalidArgumentError ignored) {
		valNulRejected = true;
	}
	bool badEntryRejected = false;
	try {
		encodeWinEnvBlock(["NO_EQUALS"]);
	} catch (InvalidArgumentError ignored) {
		badEntryRejected = true;
	}
	bool emptyKeyRejected = false;
	try {
		encodeWinEnvBlock(["=VALUE"]);
	} catch (InvalidArgumentError ignored) {
		emptyKeyRejected = true;
	}
	bool entryNulRejected = false;
	try {
		encodeWinEnvBlock([makeNulString("K=v1", "v2")]);
	} catch (InvalidArgumentError ignored) {
		entryNulRejected = true;
	}

	// 6. Path.isRootOnly across POSIX, Windows drive roots, and UNC roots
	bool rootsOk = Path.isRootOnly("/", PathStyle.Windows)
		&& Path.isRootOnly("\\\\", PathStyle.Windows)
		&& Path.isRootOnly("\\\\\\\\", PathStyle.Windows)
		&& Path.isRootOnly("\\\\\\\\srv\\\\share", PathStyle.Windows)
		&& Path.isRootOnly("C:\\\\", PathStyle.Windows)
		&& Path.isRootOnly("C:/", PathStyle.Windows)
		&& !Path.isRootOnly("C:\\\\sub", PathStyle.Windows)
		&& !Path.isRootOnly("\\\\\\\\srv\\\\share\\\\sub", PathStyle.Windows)
		&& !Path.isRootOnly(".", PathStyle.Windows)
		&& !Path.isRootOnly("rel", PathStyle.Windows);

	Console.print(f"{qEmpty}:{qPlain}:{qSpace}:{qTab}:{qQuotes}:{qTrailBs}:{qBsQuote}:{cmdLineOk}:{qNulRejected}:{cmdNulRejected}:{emptyBlockOk}:{mergeOk}:{blockOk}:{valNulRejected}:{badEntryRejected}:{emptyKeyRejected}:{entryNulRejected}:{rootsOk}:{dirSlashOk}:{batchOk}:{unsafeRejected}:{caseOk}");
}
""")
            res = build.build(app, td / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            out = subprocess.check_output([res.executable], text=True, timeout=30).strip()
            self.assertEqual(out, ":".join(["true"] * 22))


if __name__ == "__main__":
    unittest.main()
