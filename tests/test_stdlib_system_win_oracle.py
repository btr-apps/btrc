"""Tests of `WinProcessFormat` and `Path.isRootOnly` of `Library.System`: Windows text rules, run on this machine.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_system_win_oracle.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from manifests import manifest  # noqa: E402


class TestLibrarySystemWindowsRealSdkAndFormat(unittest.TestCase):
    def test_win_process_format_and_path_root_live_host(self):
        """Runs a live host test exercising `WinProcessFormat` (quoting, env merge/sort, UTF-16LE block) and `Path.isRootOnly`."""
        with tempfile.TemporaryDirectory(prefix="btrc-sys-winfmt-") as raw:
            td = Path(raw)
            app = td / "WinFmtHostApp"
            app.mkdir()
            (app / "btrc.toml").write_text(manifest("WinFmtHostApp", "Library.Core", "Library.System", "Library.Interop.Windows"))
            (app / "Main.btrc").write_text("""import Library.Interop.Windows.WideString;
import Library.System.Path;
import Library.System.WinProcessFormat;

string makeNULString(string prefix, string suffix) {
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

	bool qNULRejected = false;
	try {
		quoteWinArg(makeNULString("ab", "cd"));
	} catch (InvalidArgumentError ignored) {
		qNULRejected = true;
	}
	bool cmdNULRejected = false;
	try {
		buildWinCommandLine(makeNULString("cmd", ".exe"), []);
	} catch (InvalidArgumentError ignored) {
		cmdNULRejected = true;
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
	bool valNULRejected = false;
	try {
		mergeWinEnvList([], {"OK": makeNULString("bad", "val")});
	} catch (InvalidArgumentError ignored) {
		valNULRejected = true;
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
	bool entryNULRejected = false;
	try {
		encodeWinEnvBlock([makeNULString("K=v1", "v2")]);
	} catch (InvalidArgumentError ignored) {
		entryNULRejected = true;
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

	Console.print(f"{qEmpty}:{qPlain}:{qSpace}:{qTab}:{qQuotes}:{qTrailBs}:{qBsQuote}:{cmdLineOk}:{qNULRejected}:{cmdNULRejected}:{emptyBlockOk}:{mergeOk}:{blockOk}:{valNULRejected}:{badEntryRejected}:{emptyKeyRejected}:{entryNULRejected}:{rootsOk}:{dirSlashOk}:{batchOk}:{unsafeRejected}:{caseOk}");
}
""")
            res = build.build(app, td / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            out = subprocess.check_output([res.executable], text=True, timeout=30).strip()
            self.assertEqual(out, ":".join(["true"] * 22))


if __name__ == "__main__":
    unittest.main()
