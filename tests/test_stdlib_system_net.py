"""End-to-end build and live execution tests for `Library.System` and `Library.Net`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_system_net.py
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System"), args: list[str] = (), run_in_tempdir: bool = False, extra_env: dict[str, str] | None = None) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "SysNetTest"
        pkg.mkdir()
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package SysNetTest;\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        run_env = {**os.environ, **extra_env} if extra_env else None
        proc = subprocess.run([res.executable, *args], check=True, capture_output=True, text=True, timeout=30, cwd=td if run_in_tempdir else None, env=run_env)
        return proc.stdout.splitlines()


def _make_synthetic_elf64() -> bytes:
    """Builds a minimal valid little-endian ELF64 image with .symtab and .strtab."""
    strtab = b"\x00exported_fn\x00internal_fn\x00"
    off_exp = 1
    off_int = 1 + len("exported_fn") + 1
    sym0 = b"\x00" * 24
    sym1 = struct.pack("<IBBHQQ", off_exp, (1 << 4) | 2, 0, 1, 0x401000, 64)
    sym2 = struct.pack("<IBBHQQ", off_int, (0 << 4) | 2, 0, 1, 0x401040, 32)
    symtab = sym0 + sym1 + sym2
    shoff = 64
    sym_off = 256
    str_off = sym_off + len(symtab)
    ehdr = bytearray(64)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4] = 2  # ELFCLASS64
    ehdr[5] = 1  # ELFDATA2LSB
    ehdr[6] = 1
    struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16, 2, 0x3E, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 0)
    sh_null = b"\x00" * 64
    sh_sym = struct.pack("<IIQQQQIIQQ", 0, 2, 0, 0, sym_off, len(symtab), 2, 0, 8, 24)
    sh_str = struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)
    return bytes(ehdr) + sh_null + sh_sym + sh_str + symtab + strtab


def _make_synthetic_macho64() -> bytes:
    """Builds a minimal valid little-endian Mach-O 64 image with LC_SYMTAB and nlist_64 entries."""
    strtab = b"\x00_public_api\x00_priv_helper\x00_debug_stab\x00"
    o_pub = 1
    o_priv = o_pub + len("_public_api") + 1
    o_dbg = o_priv + len("_priv_helper") + 1
    hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    symoff = 64
    stroff = symoff + 48
    cmd = struct.pack("<IIIIII", 0x02, 24, symoff, 3, stroff, len(strtab))
    pad = b"\x00" * (symoff - len(hdr) - len(cmd))
    n1 = struct.pack("<IBBHQ", o_pub, 0x0F, 1, 0, 0x100003F00)
    n2 = struct.pack("<IBBHQ", o_priv, 0x0E, 1, 0, 0x100003F80)
    n3 = struct.pack("<IBBHQ", o_dbg, 0x20, 0, 0, 0x0)
    return hdr + cmd + pad + n1 + n2 + n3 + strtab


def _make_synthetic_pecoff() -> bytes:
    """Builds a minimal valid PE32+ image with BOTH an Export Directory and a COFF Symbol Table."""
    img = bytearray(0x600)
    img[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", img, 0x3C, pe_off)
    img[pe_off:pe_off + 4] = b"PE\x00\x00"
    coff_off = pe_off + 4
    opt_off = coff_off + 20
    opt_size = 240
    sec_off = opt_off + opt_size
    sym_off = 0x400
    struct.pack_into("<HHIIIHH", img, coff_off, 0x8664, 1, 0, sym_off, 2, opt_size, 0x2002)
    struct.pack_into("<H", img, opt_off, 0x020B)
    struct.pack_into("<II", img, opt_off + 112, 0x2000, 0x100)
    img[sec_off:sec_off + 6] = b".edata"
    struct.pack_into("<IIII", img, sec_off + 8, 0x100, 0x2000, 0x100, 0x200)
    struct.pack_into("<IIIII", img, 0x200 + 20, 1, 1, 0x2040, 0x2044, 0x2048)
    struct.pack_into("<I", img, 0x240, 0x1234)
    struct.pack_into("<I", img, 0x244, 0x2050)
    struct.pack_into("<H", img, 0x248, 0)
    img[0x250:0x250 + 11] = b"DllExportA\x00"
    img[sym_off:sym_off + 7] = b"coff_fn"
    struct.pack_into("<IhhBB", img, sym_off + 8, 0x500, 1, 0, 2, 0)
    struct.pack_into("<IIIhhBB", img, sym_off + 18, 0, 4, 0x600, 1, 0, 3, 0)
    long_name = b"very_long_coff_symbol\x00"
    str_off = sym_off + 36
    struct.pack_into("<I", img, str_off, 4 + len(long_name))
    img[str_off + 4:str_off + 4 + len(long_name)] = long_name
    return bytes(img)


class TestLibrarySystem(unittest.TestCase):
    def test_tables_error_path_and_env_clock(self):
        lines = _run_prog("""import Library.Core.Time.{Duration, Timer};
import Library.System.Clock;
import Library.System.Env;
import Library.System.Error;
import Library.System.ErrorTable;
import Library.System.File;
import Library.System.Path;
import Library.System.PlatformTable;
import Library.System.Process;
import Library.System.RawPosix;
import Library.System.SignalTable;

void main() {
	// Typed ErrorPlatform + live host errno classification
	Console.print(SystemError.kindFromPlatform(ErrorPlatform.Win32, 2) == SystemErrorKind.NotFound);
	Console.print(SystemError.kindFromPlatform(ErrorPlatform.Wsa, 10061) == SystemErrorKind.ConnectionRefused);
	Console.print(SystemError.kindFromPlatform(ErrorPlatform.OsStatus, -43) == SystemErrorKind.NotFound);
	Console.print(SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 35) == "EAGAIN" && SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 11) == "EDEADLK" && SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 61) == "ECONNREFUSED" && SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 48) == "EADDRINUSE" && SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 54) == "ECONNRESET" && SystemError.symbolFromPlatform(ErrorPlatform.Darwin, 62) == "ELOOP");
	Console.print(SystemError.symbolFromPlatform(ErrorPlatform.Linux, 11) == "EAGAIN" && SystemError.symbolFromPlatform(ErrorPlatform.Linux, 35) == "EDEADLK" && SystemError.symbolFromPlatform(ErrorPlatform.Linux, 111) == "ECONNREFUSED" && SystemError.symbolFromPlatform(ErrorPlatform.Posix, 35) == "UNKNOWN");
	Console.print(SystemError.kindFromErrno(i32(EAGAIN())) == SystemErrorKind.WouldBlock && SystemError.kindFromErrno(i32(ECONNREFUSED())) == SystemErrorKind.ConnectionRefused);

	// Typed Signal + SignalAction + TargetOs
	Console.print(Process.signalNumber(Signal.SIGCHLD) == i32(SIGCHLD()) && Process.signalNumber(Signal.SIGSTOP) == i32(SIGSTOP()));
	Console.print(Process.signalNumberForOs(TargetOs.MacOS, Signal.SIGCHLD) == 20 && Process.signalNumberForOs(TargetOs.MacOS, Signal.SIGTSTP) == 18 && Process.signalNumberForOs(TargetOs.MacOS, Signal.SIGBUS) == 10 && Process.signalNumberForOs(TargetOs.MacOS, Signal.SIGURG) == 16 && Process.signalNumberForOs(TargetOs.MacOS, Signal.SIGSTOP) == 17);
	Console.print(Process.signalNumberForOs(TargetOs.Linux, Signal.SIGCHLD) == 17 && Process.signalNumberForOs(TargetOs.Linux, Signal.SIGTSTP) == 20 && Process.signalNumberForOs(TargetOs.Linux, Signal.SIGBUS) == 7 && Process.signalNumberForOs(TargetOs.Linux, Signal.SIGURG) == 23 && Process.signalNumberForOs(TargetOs.Linux, Signal.SIGSTOP) == 19);
	Console.print(!Process.signalIsCatchable(Signal.SIGKILL) && Process.signalIsCatchable(Signal.SIGTERM) && Process.signalDefaultAction(Signal.SIGTERM) == SignalAction.Terminate && Process.signalName(Signal.SIGTERM) == "SIGTERM");

	PlatformInfo win = PlatformInfo.forOs(TargetOs.Windows);
	Console.print(win.pathSep == "\\\\" && win.exeSuffix == ".exe" && win.lineEnding == "\\r\\n" && !win.isPosix);
	PlatformInfo mac = PlatformInfo.forOs(TargetOs.MacOS);
	Console.print(mac.dylibSuffix == ".dylib" && mac.isPosix && mac.isDesktop && !mac.isMobile);
	PlatformInfo web = PlatformInfo.forOs(TargetOs.Web);
	Console.print(web.exeSuffix == ".wasm" && !web.isPosix);
	PlatformInfo cur = PlatformInfo.current();
	Console.print(cur.isPosix && !cur.os.isEmpty);

	// Path utilities + edge cases
	Console.print(Path.normalize("/a/b/../c/./d//e") == "/a/c/d/e");
	Console.print(Path.normalize("a/../../b") == "../b");
	Console.print(Path.normalize("") == ".");
	Console.print(Path.join("/usr/local/", "bin") == "/usr/local/bin");
	Console.print(Path.join("/usr", "/etc/../etc/hosts") == "/etc/hosts");
	Console.print(Path.parent("/a/b/c.txt") == "/a/b");
	Console.print(Path.fileName("/a/b/c.txt") == "c.txt");
	Console.print(Path.extension("/a/b/archive.tar.gz") == ".gz");
	Console.print(Path.extension("/home/.bashrc") == "");
	Console.print(Path.stem("/a/b/hello.btrc") == "hello");
	Console.print(Path.withExtension("/a/b/hello.btrc", "c") == "/a/b/hello.c" && Path.withExtension("/", "txt") == "/" && Path.withExtension(".", "txt") == ".");
	Console.print(Path.relativeTo("/a/b/c/d", "/a/b/x") == "../c/d");
	Console.print(Path.split("/a//b/c").length == 3);
	Console.print(Path.hasTrailingSeparator("/tmp/") && !Path.hasTrailingSeparator("/tmp"));
	Console.print(Path.isSafeRelative("sub/dir/file.txt") && !Path.isSafeRelative("../escape") && !Path.isSafeRelative("/abs") && !Path.isSafeRelative("C:foo") && !Path.isSafeRelative("C:/foo"));

	// Env + getBool + Process identity + Clock Duration/Stopwatch/Deadline/BudgetTimer
	Env.set("BTRC_STEP16_TEST", "ok_val");
	Console.print(Env.has("BTRC_STEP16_TEST") && Env.getOr("BTRC_STEP16_TEST", "no") == "ok_val");
	Env.unset("BTRC_STEP16_TEST");
	Console.print(!Env.has("BTRC_STEP16_TEST") && Env.getOr("BTRC_STEP16_TEST", "fb") == "fb");
	Env.set("BTRC_BOOL_T", "  TrUe ");
	Env.set("BTRC_BOOL_F", "off");
	Env.set("BTRC_BOOL_X", "maybe");
	bool boolOk = Env.getBool("BTRC_BOOL_T", false) && !Env.getBool("BTRC_BOOL_F", true) && Env.getBool("BTRC_BOOL_X", true) && !Env.getBool("BTRC_BOOL_UNSET_XYZ", false);
	Env.unset("BTRC_BOOL_T");
	Env.unset("BTRC_BOOL_F");
	Env.unset("BTRC_BOOL_X");
	Console.print(boolOk);
	Console.print(Process.pid() > 0 && Process.parentPid() > 0 && Env.pageSize() >= 4096 && Runtime.cpuCount() >= 1 && !Env.hostName().isEmpty);

	Stopwatch sw = Clock.stopwatch();
	Deadline dl = Clock.deadlineAfter(Duration.fromMillis(500));
	BudgetTimer bt = Clock.budgetTimer(Duration.fromMillis(500));
	Clock.sleep(Duration.fromMillis(15));
	Console.print(sw.elapsed().totalNanos >= 10000000 && !dl.isExpired && !bt.isExpired && Clock.unixSeconds() > 1700000000);

	// Structured SystemError from real missing file (portable message format)
	bool caughtNotFound = false;
	try {
		File.readText("/nonexistent_btrc_step16_path_xyz");
	} catch (SystemError e) {
		string msg = e.message();
		caughtNotFound = e.kind == SystemErrorKind.NotFound && e.osCode > 0 && e.path == "/nonexistent_btrc_step16_path_xyz" && msg.contains("(code ") && !msg.contains("(errno ");
	}
	Console.print(caughtNotFound);
}
""")
        self.assertEqual(lines, ["true"] * 35)

    def test_file_and_directory_lifecycle(self):
        lines = _run_prog("""import Library.System.Directory;
import Library.System.Error;
import Library.System.File;
import Library.System.Path;

void main() {
	string root = Directory.makeTempDir("btrc_sys_");
	try {
		string sub = Path.join(root, "nested/deep");
		Directory.createAll(sub);
		string f1 = Path.join(sub, "hello.txt");
		File.writeText(f1, "hello");
		Console.print(File.exists(f1) && File.readText(f1) == "hello");

		// File handle append, seek, truncate, sync, info
		File fh = File.openAppend(f1);
		try {
			fh.writeAll(" world!".toBytes());
			fh.sync();
		} finally {
			fh.close();
		}
		Console.print(File.readText(f1) == "hello world!");
		File rw = File.create(Path.join(root, "rw.bin"));
		try {
			rw.writeAll("abcdefgh".toBytes());
			rw.truncate(5);
			rw.seek(2, SeekFrom.Start);
			MemoryRange<u8> rest = rw.readAll();
			Console.print(string.fromBytes(rest) == "cde");
			Console.print(rw.fileInfo().size == 5);
		} finally {
			rw.close();
		}

		// atomicWrite, copy, rename, setPermissions, symlink, readLink, linkInfo, info
		File.atomicWriteText(f1, "atomic-v2");
		Console.print(File.readText(f1) == "atomic-v2");
		Console.print(Directory.list(sub).length == 1);
		string f2 = Path.join(root, "copied.txt");
		i64 copied = File.copy(f1, f2);
		Console.print(copied == 9 && File.readText(f2) == "atomic-v2");
		File.setPermissions(f2, 0o644);
		string f3 = Path.join(root, "moved.txt");
		File.rename(f2, f3);
		Console.print(!File.exists(f2) && File.exists(f3));
		string lnk = Path.join(root, "link.txt");
		File.symlink(f3, lnk);
		Console.print(File.readLink(lnk) == f3 && File.linkInfo(lnk).isSymlink && File.info(lnk).isFile && File.info(sub).isDirectory);

		// atomicWrite failure cleanup (renaming over directory must leave 0 temp files)
		string failTargetDir = Path.join(root, "cannot_overwrite_dir");
		Directory.create(failTargetDir);
		i64 beforeCount = Directory.list(root).length;
		bool atomicFailed = false;
		try {
			File.atomicWriteText(failTargetDir, "should-rollback");
		} catch (SystemError e) {
			atomicFailed = true;
		}
		Console.print(atomicFailed && Directory.list(root).length == beforeCount);

		// Dangling symlink rejected cleanly by Directory.createAll
		string dangling = Path.join(root, "dangling_link");
		File.symlink(Path.join(root, "does_not_exist_target"), dangling);
		bool caughtDangling = false;
		try {
			Directory.createAll(dangling);
		} catch (SystemError e) {
			caughtDangling = e.kind == SystemErrorKind.AlreadyExists;
		}
		Console.print(caughtDangling);

		// walk & current directory (verify DirEntry.isDirectory)
		Vector<DirEntry> walked = Directory.walk(root);
		bool sawDir = false;
		for entry in walked {
			if (entry.isDirectory) {
				sawDir = true;
				break;
			}
		}
		Console.print(walked.length >= 5 && sawDir);
		Console.print(!Directory.current().isEmpty);
	} finally {
		Directory.removeAll(root);
	}
	Console.print(!File.exists(root));
}
""")
        self.assertEqual(lines, ["true"] * 14)

    def test_process_terminal_power_and_cli(self):
        lines = _run_prog("""import Library.System.CLI;
import Library.System.Env;
import Library.System.Power;
import Library.System.Process;
import Library.System.SignalTable;
import Library.System.Terminal;
import Library.System.TerminalTable;

void main() {
	// ShellWords quoting & splitting round-trip
	Vector<string> words = ["echo", "hello world", "it's", "a\\"b", ""];
	string cmd = ShellWords.join(words);
	Vector<string> parsedWords = ShellWords.split(cmd);
	Console.print(parsedWords.length == 5 && parsedWords[1] == "hello world" && parsedWords[2] == "it's" && parsedWords[4] == "");
	bool badQuote = false;
	try {
		ShellWords.split("echo 'unterminated");
	} catch (FormatError e) {
		badQuote = true;
	}
	Console.print(badQuote);

	// Live Process.run capturing parent-inherited env AND runtime Env.set/Env.unset propagation
	ProcessOutput parentEnvOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_PARENT_ENV_INHERIT\\""]);
	Env.set("BTRC_FULL_ENV_INHERIT", "preserved_42");
	ProcessOutput envOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_FULL_ENV_INHERIT\\""]);
	Env.unset("BTRC_FULL_ENV_INHERIT");
	ProcessOutput unsetOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_FULL_ENV_INHERIT\\""]);
	Console.print(parentEnvOut.isSuccess && parentEnvOut.stdout == "from_parent_99" && envOut.isSuccess && envOut.stdout == "preserved_42" && unsetOut.isSuccess && unsetOut.stdout.isEmpty);

	ProcessOutput out = Process.run("/bin/sh", ["-c", "printf 'out-ok'; printf 'err-ok' >&2; exit 7"]);
	Console.print(out.exitCode == 7 && !out.isSuccess && out.stdout == "out-ok" && out.stderr == "err-ok" && Process.runStatus("/bin/sh", ["-c", "exit 3"]) == 3);

	// Simultaneous large stdout + stderr (verifies concurrent blocking dual pipe drain without deadlock)
	ProcessOutput big = Process.run("/bin/sh", ["-c", "i=0; while [ $i -lt 500 ]; do printf 'OOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOO\\n'; printf 'EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE\\n' >&2; i=$((i+1)); done"]);
	// Large stderr-first (>128KB before any stdout) + idle child sleep (zero-polling blocking reads)
	ProcessOutput errFirst = Process.run("/bin/sh", ["-c", "i=0; while [ $i -lt 2048 ]; do printf 'EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE\\n' >&2; i=$((i+1)); done; sleep 0.05; printf 'tail-out'"]);
	Console.print(big.isSuccess && big.stdout.length == 32500 && big.stderr.length == 32500 && errFirst.isSuccess && errFirst.stderr.length == 133120 && errFirst.stdout == "tail-out");

	// Spawn + tryWait + typed kill(Signal.SIGTERM) + wait + isClosed
	ChildProcess child = Process.spawn("sleep", ["10"]);
	try {
		Console.print(!child.isClosed && child.pid > 0 && child.tryWait() == null);
		child.kill(Signal.SIGTERM);
		i32 st = child.wait();
		Console.print(st > 128 && child.terminationSignal == Process.signalNumber(Signal.SIGTERM));
	} finally {
		child.close();
	}

	// Typed Terminal VT100/ANSI output & honest PowerState
	string styled = Terminal.style("hi", SgrStyle.Bold);
	string colored = Terminal.color("ok", AnsiColor.Green, AnsiColor.Black);
	Console.print(styled.startsWith(Terminal.csiPrefix() + "1m") && styled.endsWith(Terminal.ansiReset()));
	Console.print(colored.startsWith(Terminal.csiPrefix() + "32;40m") && Terminal.moveCursor(3, 7) == Terminal.csiPrefix() + "3;7H");
	Console.print(Terminal.clearScreen() == Terminal.csiPrefix() + "2J" + Terminal.csiPrefix() + "H");
	PowerState ps = PowerState.current();
	u8? pct = ps.percent;
	Console.print((!ps.isSupported && pct == null) || (ps.isSupported && (pct == null || pct <= 100)));

	// Declarative CLIParser
	CommandDef def = CommandDef("btrtool", "Sample CLI", "1.0")
		.addFlag("verbose", "v", "Verbose logs")
		.addFlag("force", "f", "Overwrite output")
		.addOption("port", "p", "NUM", "Listen port", "8080", false)
		.addOption("token", "t", "STR", "Auth token", null, true)
		.addArg("input", "Input file", true, false)
		.addArg("extras", "Extra args", false, true);
	ParsedArgs pa = CLIParser.parse(def, ["-vf", "--port=9090", "-t", "sec", "--", "--literal", "extra1"]);
	Console.print(pa.hasFlag("verbose") && pa.hasFlag("force") && !pa.helpRequested);
	i64? portNum = pa.optionI64("port");
	Console.print(portNum != null && portNum == 9090 && pa.optionOr("token", "") == "sec");
	Console.print(pa.positional(0) == "--literal" && pa.positionals().length == 2);
	string help = CLIParser.formatHelp(def);
	Console.print(help.contains("Usage: btrtool") && help.contains("--port") && help.contains("[default: 8080]") && help.contains("[required]"));
	bool caughtUnknown = false;
	try {
		CLIParser.parse(def, ["--bogus", "-t", "x", "in"]);
	} catch (CLIError e) {
		caughtUnknown = e.message().contains("unknown");
	}
	bool caughtMissing = false;
	try {
		CLIParser.parse(def, ["in"]);
	} catch (CLIError e) {
		caughtMissing = e.message().contains("token");
	}
	Console.print(caughtUnknown && caughtMissing);
}
""", extra_env={"BTRC_PARENT_ENV_INHERIT": "from_parent_99"})
        self.assertEqual(lines, ["true"] * 16)

    def test_sync_work_scheduler_and_process_metrics(self):
        lines = _run_prog("""import Library.System.ProcessMetrics;
import Library.System.Sync;
import Library.System.WorkScheduler;

void main() {
	// 1. Mutex withLock, CondVar wakeOne/wakeAll, and @send cross-thread lock/wait/wakeOne
	Mutex mu = Mutex();
	CondVar cv = CondVar();
	cv.wakeOne();
	cv.wakeAll();
	i64 counter = 0;
	mu.withLock(() => { counter += 42; });
	Atomic<i32> readyFlag = Atomic<i32>(0);
	var wakeTask = spawn(() => { mu.lock(); try { readyFlag.set(1); cv.wakeOne(); } finally { mu.unlock(); } });
	mu.lock(); try { while (readyFlag.get() == 0) { cv.wait(mu); } } finally { mu.unlock(); }
	wakeTask.join();
	Console.print(counter == 42 && readyFlag.get() == 1);

	// 2. BlockingQueue tryPush / tryPop / close()
	BlockingQueue<i64> bq = BlockingQueue<i64>(2);
	bool tp1 = bq.tryPush(10);
	bool tp2 = bq.tryPush(20);
	bool tp3 = bq.tryPush(30);
	bool lenTwo = bq.length == 2;
	i64? p1v = bq.tryPop();
	i64? p2v = bq.tryPop();
	i64? p3v = bq.tryPop();
	bq.close();
	Console.print(tp1 && tp2 && !tp3 && lenTwo && p1v == 10 && p2v == 20 && p3v == null && bq.isClosed && !bq.push(99) && !bq.tryPush(99));

	// 3. Multi-threaded bounded BlockingQueue<i64> stress test (2 producers x 1500, 2 consumers)
	BlockingQueue<i64> q = BlockingQueue<i64>(16);
	var p1 = spawn(() => { for (i64 i = 1; i <= 1500; i += 1) { q.push(i); } });
	var p2 = spawn(() => { for (i64 i = 1; i <= 1500; i += 1) { q.push(i); } });
	Atomic<i64> sum = Atomic<i64>(0);
	Atomic<i64> got = Atomic<i64>(0);
	var c1 = spawn(() => { while (true) { i64? v = q.pop(); if (v != null) { sum.add(v); got.add(1); } else { break; } } });
	var c2 = spawn(() => { while (true) { i64? v = q.pop(); if (v != null) { sum.add(v); got.add(1); } else { break; } } });
	p1.join();
	p2.join();
	q.close();
	c1.join();
	c2.join();
	Console.print(got.get() == 3000 && sum.get() == 2251500 && q.isClosed);

	// 4. WorkScheduler close(), isClosed, and atomic failedJobCount tracking
	WorkScheduler sched = WorkScheduler(2, 4);
	try {
		bool wasOpen = !sched.isClosed;
		Atomic<i64> okRan = Atomic<i64>(0);
		sched.submit(WorkPriority.Critical, () => { okRan.add(1); }, 0);
		sched.submit(WorkPriority.Visible, () => { throw StateError("intentional worker failure"); }, 0);
		while (sched.completedCount < 2) {}
		Console.print(wasOpen && okRan.get() == 1 && sched.failedJobCount == 1);
	} finally {
		sched.close();
	}

	// 5. ProcessMetrics live sampling, diff, normalizeRssBytes, JSON serialization
	ProcessSnapshot s0 = ProcessMetrics.sample(10);
	i64 burn = 0;
	for (i64 i = 0; i < 50000; i += 1) { burn += i; }
	ProcessSnapshot s1 = ProcessMetrics.sample(25);
	ProcessDelta d = ProcessMetrics.diff(s0, s1);
	Console.print(burn > 0 && s0.rssBytes > 0 && s1.wallNanos >= s0.wallNanos && d.allocDelta == 15 && ProcessMetrics.normalizeRssBytes(10, false) == 10240 && s1.toJSON().contains("rss_bytes"));
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_binary_symbols_elf64_macho64_pecoff_and_self_exe(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            elf_p = td / "sample.elf"
            macho_p = td / "sample.macho"
            pe_p = td / "sample.pe"
            elf_p.write_bytes(_make_synthetic_elf64())
            macho_p.write_bytes(_make_synthetic_macho64())
            pe_p.write_bytes(_make_synthetic_pecoff())
            bad_elf = bytearray(64)
            bad_elf[0:4] = b"\x7fELF"
            bad_elf[4] = 2
            bad_elf[5] = 1
            struct.pack_into("<HHIQQQIHHHHHH", bad_elf, 16, 2, 0x3E, 1, 0, 0, 0x7FFFFFFFFFFFFFE0, 0, 64, 0, 0, 64, 1, 0)
            bad_elf_p = td / "bad.elf"
            bad_elf_p.write_bytes(bytes(bad_elf))
            bad_pe = bytearray(_make_synthetic_pecoff())
            struct.pack_into("<II", bad_pe, 0x80 + 4 + 20 + 112, 0x2150, 0x40)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 20 + 240 + 8, 0x400)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 8, 0)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 12, 0)
            bad_pe_p = td / "bad_bss.pe"
            bad_pe_p.write_bytes(bytes(bad_pe))

            lines = _run_prog("""import Library.System.File;
import Library.System.Symbols;

bool hasSym(Vector<SymbolEntry> syms, string name, u64 addr, bool exported) {
	for (i64 i = 0; i < syms.length; i += 1) {
		SymbolEntry s = syms[i];
		if (s.name == name && s.address == addr && s.isExported == exported) {
			return true;
		}
	}
	return false;
}

void main() {
	// 1. ELF64 + SymbolResolver
	MemoryRange<u8> elf = File.readBytes(Runtime.arg(1));
	Console.print(BinarySymbols.detectFormat(elf) == BinaryFormat.Elf64);
	Vector<SymbolEntry> elfSyms = BinarySymbols.parse(elf);
	Console.print(elfSyms.length == 2 && hasSym(elfSyms, "exported_fn", 0x401000, true) && hasSym(elfSyms, "internal_fn", 0x401040, false));
	SymbolResolver resolver = SymbolResolver.fromBinaryBytes(elf);
	SymbolEntry? hit = resolver.findEntry(0x401010);
	Vector<SymbolEntry> mixed = [
		SymbolEntry("unsized_early", 0x1000, 0, true),
		SymbolEntry("sized_mid", 0x1100, 0x40, true),
		SymbolEntry("outer_fn", 0x2000, 0x200, true),
		SymbolEntry("inner_fn", 0x2100, 0x20, true),
		SymbolEntry("unsized_tail", 0x3000, 0, true)
	];
	SymbolResolver mixRes = SymbolResolver.fromSymbols(mixed);
	bool mixOk = mixRes.resolve(0x1150) == null && mixRes.resolve(0x2150) == "outer_fn+0x150" && mixRes.resolve(0x2110) == "inner_fn+0x10" && mixRes.resolve(0x3020) == "unsized_tail+0x20";
	Console.print(resolver.length == 2 && hit != null && hit.name == "exported_fn" && resolver.resolve(0x401000) == "exported_fn" && resolver.resolve(0x401010) == "exported_fn+0x10" && resolver.resolve(0x401050) == "internal_fn+0x10" && resolver.resolve(0x999999) == null && mixOk);

	// 2. Mach-O 64
	MemoryRange<u8> macho = File.readBytes(Runtime.arg(2));
	Console.print(BinarySymbols.detectFormat(macho) == BinaryFormat.MachO64);
	Vector<SymbolEntry> machoSyms = BinarySymbols.parse(macho);
	Console.print(machoSyms.length == 2 && hasSym(machoSyms, "_public_api", 0x100003F00, true) && hasSym(machoSyms, "_priv_helper", 0x100003F80, false));

	// 3. PE/COFF (Export Directory + COFF Symbol Table)
	MemoryRange<u8> pe = File.readBytes(Runtime.arg(3));
	Console.print(BinarySymbols.detectFormat(pe) == BinaryFormat.PeCoff);
	Vector<SymbolEntry> peSyms = BinarySymbols.parse(pe);
	Console.print(peSyms.length == 3 && hasSym(peSyms, "DllExportA", 0x1234, true) && hasSym(peSyms, "coff_fn", 0x500, true) && hasSym(peSyms, "very_long_coff_symbol", 0x600, false));

	// 4. Malformed ELF64 overflow & PE/COFF BSS virtual tail must fail safely without IndexError
	MemoryRange<u8> badElf = File.readBytes(Runtime.arg(4));
	MemoryRange<u8> badPe = File.readBytes(Runtime.arg(5));
	Console.print(BinarySymbols.parse(badElf).length == 0 && BinarySymbols.parse(badPe).length == 0);

	// 5. Live compiled btrc binary itself (argv[0])
	MemoryRange<u8> selfBin = File.readBytes(Runtime.arg(0));
	BinaryFormat selfFmt = BinarySymbols.detectFormat(selfBin);
	Vector<SymbolEntry> selfSyms = BinarySymbols.parse(selfBin);
	bool foundMain = false;
	for (i64 i = 0; i < selfSyms.length; i += 1) {
		string nm = selfSyms[i].name;
		if (nm == "_main" || nm == "main") {
			foundMain = true;
			break;
		}
	}
	Console.print((selfFmt == BinaryFormat.MachO64 || selfFmt == BinaryFormat.Elf64) && selfSyms.length > 0 && foundMain);
}
""", args=[str(elf_p), str(macho_p), str(pe_p), str(bad_elf_p), str(bad_pe_p)])
            self.assertEqual(lines, ["true"] * 9)


class TestLibraryNet(unittest.TestCase):
    def test_url_mime_http_status_and_codec(self):
        lines = _run_prog("""import Library.Net.Http;
import Library.Net.HttpStatus;
import Library.Net.MimeType;
import Library.Net.Url;

void main() {
	// URL RFC 3986 parsing, tryParse, IPv6, percent-encoding, query, relative resolution
	Url u = Url.parse("HTTPS://alice:pw@Example.COM:8443/v1/items?a=1&msg=hello%20world#top");
	Console.print(u.scheme == "https" && u.userInfo == "alice:pw" && u.host == "example.com" && u.port == u16(8443) && u.effectivePort == u16(8443));
	Console.print(u.path == "/v1/items" && u.query == "a=1&msg=hello%20world" && u.fragment == "top");
	Console.print(f"{u}" == "https://alice:pw@example.com:8443/v1/items?a=1&msg=hello%20world#top");
	Url? okTry = Url.tryParse("https://btrc.dev/ok");
	Console.print(okTry != null && okTry.host == "btrc.dev" && Url.tryParse("not a url") == null && Url.tryParse("") == null);

	Url v6 = Url.parse("http://[2001:db8::1]:8080/status");
	Console.print(v6.host == "2001:db8::1" && v6.port == u16(8080) && v6.toString() == "http://[2001:db8::1]:8080/status");
	Url defPort = Url.parse("https://btrc.dev/docs");
	Url unkPort = Url.parse("custom://btrc.dev/docs");
	Console.print(defPort.port == null && defPort.query == null && defPort.fragment == null && defPort.effectivePort == u16(443) && unkPort.effectivePort == null);

	Url base = Url.parse("https://example.com/a/b/c/page.html?x=1");
	Console.print(base.resolve("../d/./e?y=2#f").toString() == "https://example.com/a/b/d/e?y=2#f");
	Console.print(base.resolve("/root/path").toString() == "https://example.com/root/path");
	Console.print(base.resolve("//cdn.example.com/app.js").toString() == "https://cdn.example.com/app.js");

	string enc = Url.percentEncode("hello world/a+b", true);
	Console.print(enc == "hello%20world%2Fa%2Bb" && Url.percentDecode(enc) == "hello world/a+b");
	Vector<(string, string)> qp = Url.parseQuery("k1=v+1&k2=a%26b");
	var (qk0, qv0) = qp[0];
	var (qk1, qv1) = qp[1];
	Console.print(qp.length == 2 && qk0 == "k1" && qv0 == "v 1" && qk1 == "k2" && qv1 == "a&b");
	Console.print(Url.encodeQuery(qp) == "k1=v%201&k2=a%26b");
	bool badPct = false;
	try {
		Url.percentDecode("bad%2G");
	} catch (FormatError e) {
		badPct = true;
	}
	Console.print(badPct);

	// MimeType (no Library.System.Path dependency) & typed HttpStatusCategory
	Console.print(MimeType.fromExtension(".PNG") == "image/png" && !MimeType.isText("image/png") && !MimeType.isCompressible("image/png"));
	Console.print(MimeType.fromPath("/srv/index.html") == "text/html; charset=utf-8" && MimeType.isText("text/html; charset=utf-8") && MimeType.isCompressible("text/html; charset=utf-8"));
	Console.print(MimeType.fromPath("data.json") == "application/json" && MimeType.fromPath("C:\\\\dir\\\\pic.PNG") == "image/png" && MimeType.fromPath("/a.b/noext") == "application/octet-stream" && MimeType.fromPath("/home/.bashrc") == "application/octet-stream");
	Console.print(HttpStatus.reasonPhrase(200) == "OK" && HttpStatus.reasonPhrase(404) == "Not Found" && HttpStatus.reasonPhrase(418) == "I'm a Teapot" && HttpStatus.reasonPhrase(503) == "Service Unavailable");
	Console.print(HttpStatus.category(101) == HttpStatusCategory.Informational && HttpStatus.category(200) == HttpStatusCategory.Success && HttpStatus.category(308) == HttpStatusCategory.Redirect && HttpStatus.category(404) == HttpStatusCategory.ClientError && HttpStatus.category(502) == HttpStatusCategory.ServerError && HttpStatus.category(999) == HttpStatusCategory.Unknown);
	Console.print(HttpStatus.isInformational(101) && HttpStatus.isSuccess(204) && HttpStatus.isRedirect(308) && HttpStatus.isClientError(429) && HttpStatus.isServerError(502));

	// HTTP/1.1 request/response Content-Length + chunked round-trips + HttpHeaders.isEmpty
	HttpHeaders reqH = HttpHeaders();
	bool emptyInit = reqH.isEmpty;
	reqH["Host"] = "example.com";
	reqH.set("Content-Type", "application/json");
	reqH.add("X-Tag", "one");
	reqH.add("x-tag", "two");
	bool nonEmptyAfter = !reqH.isEmpty;
	HttpRequest req = HttpRequest.withText(HttpMethod.Post, "/api/v1/echo", "{\\"ok\\":true}", reqH);
	MemoryRange<u8> rawReq = HttpCodec.encodeRequest(req, false);
	HttpRequest decReq = HttpCodec.decodeRequest(rawReq);
	Console.print(emptyInit && nonEmptyAfter && decReq.method == HttpMethod.Post && decReq.target == "/api/v1/echo" && decReq.bodyText() == "{\\"ok\\":true}");
	Console.print(decReq.headers["host"] == "example.com" && decReq.headers.getAll("X-Tag").length == 2);

	// Chunked response encode/decode + small chunk size + chunk extension/trailer decode
	HttpHeaders respH = HttpHeaders();
	respH.set("Content-Type", "text/plain");
	HttpResponse resp = HttpResponse.withText(201, "chunked-payload-body-1234567890", respH);
	MemoryRange<u8> rawChunked = HttpCodec.encodeResponse(resp, true);
	HttpResponse decResp = HttpCodec.decodeResponse(rawChunked);
	Console.print(decResp.statusCode == 201 && decResp.reasonPhrase == "Created" && decResp.bodyText() == "chunked-payload-body-1234567890");
	MemoryRange<u8> smallChunks = HttpCodec.encodeChunked("abcdefghijklm".toBytes(), 4);
	MemoryRange<u8> smallDec = HttpCodec.decodeChunked(smallChunks);
	Console.print(string.fromBytes(smallDec) == "abcdefghijklm");
	MemoryRange<u8> extChunked = "5;ext=1\\r\\nHello\\r\\n6\\r\\n World\\r\\n0\\r\\nX-Trailer: yes\\r\\n\\r\\n".toBytes();
	MemoryRange<u8> extDec = HttpCodec.decodeChunked(extChunked);
	Console.print(string.fromBytes(extDec) == "Hello World");

	// Security & negative tests: URL, IPv6, HTTP CRLF injection, chunked hex overflow, request smuggling
	bool urlBad = true;
	Vector<string> badUrls = ["http://example.com:+80/", "http://a:80:90/", "http://[bad]/", "http://[1.2.3.4::1]/"];
	for (i64 i = 0; i < badUrls.length; i += 1) {
		bool threw = false;
		try {
			Url.parse(badUrls[i]);
		} catch (FormatError e) {
			threw = true;
		}
		if (!threw) {
			urlBad = false;
		}
	}
	bool badResolve = false;
	try {
		base.resolve("bad\\r\\npath");
	} catch (FormatError e) {
		badResolve = true;
	}
	Console.print(urlBad && badResolve);

	// HTTP CRLF injection rejections
	bool crlfBlocked = true;
	HttpHeaders testH = HttpHeaders();
	bool t1 = false;
	try { testH.set("X-Test", "ok\\r\\nEvil: 1"); } catch (FormatError e) { t1 = true; }
	bool t2 = false;
	try { testH.add("Bad Name", "val"); } catch (FormatError e) { t2 = true; }
	bool t3 = false;
	try { HttpCodec.encodeRequest(HttpRequest.withText(HttpMethod.Get, "/ok\\r\\nEvil: 1", "")); } catch (FormatError e) { t3 = true; }
	bool t4 = false;
	try { HttpCodec.encodeResponse(HttpResponse(200, "OK\\r\\nInject: 1")); } catch (FormatError e) { t4 = true; }
	crlfBlocked = t1 && t2 && t3 && t4;
	Console.print(crlfBlocked);

	// Chunked hex overflow & missing terminator rejections
	bool chunkSafe = true;
	Vector<string> badChunks = [
		"FFFFFFFFFFFFFFEC\\r\\nab\\r\\n0\\r\\n\\r\\n",
		"10000000000000000\\r\\n\\r\\n",
		"7FFFFFFFFFFFFFFF\\r\\n\\r\\n",
		"5 \\r\\nHello\\r\\n0\\r\\n\\r\\n",
		"f\\r\\n0\\r\\n\\r\\n",
		"0\\r\\n",
		"0\\r\\nX-Trailer: 1\\r\\n"
	];
	for (i64 i = 0; i < badChunks.length; i += 1) {
		bool threw = false;
		try {
			HttpCodec.decodeChunked(badChunks[i].toBytes());
		} catch (FormatError e) {
			threw = true;
		}
		if (!threw) {
			chunkSafe = false;
		}
	}
	Console.print(chunkSafe);

	// HTTP smuggling rejections
	bool smugBlocked = true;
	Vector<string> badReqs = [
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: chunked\\r\\nContent-Length: 5\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nContent-Length: 5\\r\\nContent-Length: 5\\r\\n\\r\\nhello",
		"POST / HTTP/1.1\\r\\nContent-Length: +5\\r\\n\\r\\nhello",
		"POST / HTTP/1.1\\r\\nContent-Length : 5\\r\\n\\r\\nhello",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: xchunked\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: chunked, gzip\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: chunked, chunked\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: , chunked\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: chunked,\\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: \\r\\n\\r\\n0\\r\\n\\r\\n",
		"POST / HTTP/1.1\\r\\nTransfer-Encoding: chunked\\r\\nTransfer-Encoding: chunked\\r\\n\\r\\n0\\r\\n\\r\\n"
	];
	for (i64 i = 0; i < badReqs.length; i += 1) {
		bool threw = false;
		try {
			HttpCodec.decodeRequest(badReqs[i].toBytes());
		} catch (FormatError e) {
			threw = true;
		}
		if (!threw) {
			smugBlocked = false;
		}
	}
	Console.print(smugBlocked);
}
""", deps=("Library.Core", "Library.System", "Library.Net"))
        self.assertEqual(lines, ["true"] * 28)

    def test_live_tcp_udp_unix_loopback_and_dns(self):
        lines = _run_prog("""import Library.Net.Dns;
import Library.Net.Http;
import Library.Net.IpAddr;
import Library.Net.Socket;
import Library.Net.Tcp;
import Library.Net.Udp;
import Library.Net.UnixSocket;
import Library.System.Directory;
import Library.System.Error;
import Library.System.File;
import Library.System.Path;

bool unixSendBlockingRoundTrip(UnixStream cli, UnixStream srv) {
	Task<bool> t = spawn(() => {
		cli.sendLine("worker-line");
		MemoryRange<u8>? fr = cli.recvFrameBlocking(1024);
		if (fr != null) {
			return fr.length == 5 && fr[0] == 'r' && fr[4] == 'y';
		}
		return false;
	});
	string? got = srv.recvLineBlocking(1024);
	srv.sendFrame("reply".toBytes());
	bool workerOk = t.join();
	return workerOk && got == "worker-line";
}

void main() {
	// 1. Unified parse / tryParse on IPv4Addr, IPv6Addr, IPAddr, SocketAddr
	IPv4Addr v4 = IPv4Addr.parse("127.0.0.1");
	IPv6Addr v6a = IPv6Addr.parse("2001:0db8:0000:0000:0000:0000:0000:0001");
	IPv6Addr v6b = IPv6Addr.parse("2001:db8::1");
	IPv6Addr? v6m = IPv6Addr.tryParse("::ffff:127.0.0.1");
	bool badV4Throws = false;
	try { IPv4Addr.parse("256.0.0.1"); } catch (FormatError e) { badV4Throws = true; }
	bool badV6Throws = false;
	try { IPv6Addr.parse("1.2.3.4::1"); } catch (FormatError e) { badV6Throws = true; }
	IPAddr? anyIp = tryParseIPAddr("::1");
	bool anyIpOk = false;
	if (anyIp != null) {
		switch (anyIp) {
			case IPAddr.V6(addr):
				anyIpOk = addr == IPv6Addr.localhost();
			case IPAddr.V4(_):
				anyIpOk = false;
		}
	}
	Console.print(v4 == IPv4Addr.localhost() && IPv4Addr.tryParse("256.0.0.1") == null && badV4Throws);
	Console.print(v6a == v6b && v6a[0] == 0x2001 && v6a.toString() == "2001:db8::1" && v6m != null && IPv6Addr.tryParse("1.2.3.4::1") == null && badV6Throws && anyIpOk);
	SocketAddr sa4 = SocketAddr.parse("127.0.0.1:8080");
	SocketAddr sa6 = SocketAddr.parse("[::1]:9000");
	Console.print(sa4.toString() == "127.0.0.1:8080" && sa6.toString() == "[::1]:9000" && SocketAddr.tryParse("bad") == null);
	Vector<string> locIps = Dns.resolve("localhost");
	Console.print(locIps.contains("127.0.0.1"));
	Vector<string> hostHits = Dns.parseHostsContent("# comment\\n10.0.0.5\\tapi.local mybox\\n", "API.LOCAL");
	Console.print(hostHits.length == 1 && hostHits[0] == "10.0.0.5");

	// RFC 1035 DNS encodeQuery + decodeARecords
	MemoryRange<u8> q = Dns.encodeQuery("example.com", 0x1234, 1);
	MemoryRange<u8> ans = MemoryRange.allocate<u8>(q.length + 16);
	for (i64 i = 0; i < q.length; i += 1) { ans[i] = q[i]; }
	ans[2] = 0x81; ans[3] = 0x80; ans[7] = 1;
	i64 o = q.length;
	ans[o] = 0xC0; ans[o + 1] = 12; ans[o + 2] = 0; ans[o + 3] = 1;
	ans[o + 4] = 0; ans[o + 5] = 1; ans[o + 10] = 0; ans[o + 11] = 4;
	ans[o + 12] = 93; ans[o + 13] = 184; ans[o + 14] = 216; ans[o + 15] = 34;
	Vector<IPv4Addr> aRecs = Dns.decodeARecords(ans, u16(0x1234));
	bool wrongTxid = Dns.decodeARecords(ans, u16(0x9999)).length == 0;
	ans[3] = 0x83; bool nxReject = Dns.decodeARecords(ans, u16(0x1234)).length == 0;
	ans[3] = 0x80; ans[o] = 0x40; bool badTagReject = Dns.decodeARecords(ans, u16(0x1234)).length == 0;
	bool tooLongDns = false;
	try { string seg = "a".repeat(60); Dns.encodeQuery(f"{seg}.{seg}.{seg}.{seg}.{seg}", 1, 1); } catch (FormatError e) { tooLongDns = true; }
	Console.print(aRecs.length == 1 && aRecs[0].toString() == "93.184.216.34" && wrongTxid && nxReject && badTagReject && tooLongDns);

	// 2. Real localhost loopback TcpListener (port 0) <-> TcpStream HTTP/1.1 exchange + isClosed
	TcpListener listener = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		SocketAddr bound = listener.localAddr();
		Console.print(!listener.isClosed && bound.port > 0 && bound.ipv4 != null && bound.ipv4 == IPv4Addr.localhost() && listener.localAddr() == bound);
		TcpStream client = TcpStream.connect(bound);
		try {
			Console.print(!client.isClosed && listener.pollAcceptable(2000));
			TcpStream server = listener.accept();
			try {
				Console.print(!server.isClosed && client.peerAddr().port == bound.port && server.peerAddr().port == client.localAddr().port);
				HttpHeaders h = HttpHeaders();
				h.set("Host", "localhost");
				HttpRequest req = HttpRequest.withText(HttpMethod.Post, "/ping", "hello-tcp", h);
				client.writeAll(HttpCodec.encodeRequest(req, false));
				client.shutdown(ShutdownMode.Write);
				HttpRequest gotReq = HttpCodec.decodeRequest(server.readAll());
				Console.print(gotReq.method == HttpMethod.Post && gotReq.target == "/ping" && gotReq.bodyText() == "hello-tcp");
				HttpHeaders rh = HttpHeaders();
				rh.set("X-Server", "btrc-net");
				HttpResponse resp = HttpResponse.withText(200, "pong:" + gotReq.bodyText(), rh);
				server.writeAll(HttpCodec.encodeResponse(resp, true));
				server.shutdown(ShutdownMode.Write);
				HttpResponse gotResp = HttpCodec.decodeResponse(client.readAll());
				Console.print(gotResp.statusCode == 200 && gotResp.headers.get("x-server") == "btrc-net" && gotResp.bodyText() == "pong:hello-tcp");
			} finally { server.close(); }
		} finally { client.close(); }
		// Verify writing to a closed TCP peer raises SystemError (BrokenPipe) without SIGPIPE death (both connect and accept paths).
		bool cliPipeOk = false;
		bool srvPipeOk = false;
		MemoryRange<u8> probe = MemoryRange.allocate<u8>(256);
		MemoryRange<u8> drain = MemoryRange.allocate<u8>(16);
		TcpStream c2 = TcpStream.connect(bound);
		try {
			TcpStream s2 = listener.accept();
			s2.close();
			c2.pollReadable(2000);
			c2.read(drain);
			for (i64 k = 0; k < 64 && !cliPipeOk; k += 1) {
				try { c2.write(probe); c2.pollReadable(20); } catch (SystemError e) { if (e.kind == SystemErrorKind.BrokenPipe) { cliPipeOk = true; } }
			}
		} finally { c2.close(); }
		TcpStream? s3 = null;
		try {
			TcpStream c3 = TcpStream.connect(bound);
			try { s3 = listener.accept(); } finally { c3.close(); }
			if (s3 != null) {
				s3.pollReadable(2000);
				s3.read(drain);
				for (i64 k = 0; k < 64 && !srvPipeOk; k += 1) {
					try { s3.write(probe); s3.pollReadable(20); } catch (SystemError e) { if (e.kind == SystemErrorKind.BrokenPipe) { srvPipeOk = true; } }
				}
			}
		} finally { s3?.close(); }
		Console.print(cliPipeOk && srvPipeOk);
	} finally { listener.close(); }

	// 3. Real localhost loopback UdpSocket datagram exchange + bodyText() + isClosed
	UdpSocket uSrv = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		UdpSocket uCli = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
		try {
			SocketAddr srvAddr = uSrv.localAddr();
			SocketAddr cliAddr = uCli.localAddr();
			Console.print(!uSrv.isClosed && !uCli.isClosed && srvAddr.port > 0 && cliAddr.port > 0 && srvAddr.port != cliAddr.port);
			i64 sent = uCli.sendTextTo("hello-udp-123", srvAddr);
			Console.print(sent == 13 && uSrv.pollReadable(2000));
			UdpDatagram d1 = uSrv.recvFrom(1024);
			Console.print(d1.bodyText() == "hello-udp-123" && d1.sender == cliAddr);
			uSrv.sendTextTo("reply:" + d1.bodyText(), d1.sender);
			Console.print(uCli.pollReadable(2000));
			UdpDatagram d2 = uCli.recvFrom(1024);
			Console.print(d2.bodyText() == "reply:hello-udp-123" && d2.sender == srvAddr);
		} finally { uCli.close(); }
	} finally { uSrv.close(); }

	// 4. Relocated Library.Net.UnixSocket live AF_UNIX line + binary frame round-trip + auto-unlink
	string sockPath = "btrc_net_unix.sock";
	UnixListener uListener = UnixListener.bind(sockPath);
	bool unixOk = false;
	try {
		UnixStream uClient = UnixStream.connect(sockPath);
		try {
			UnixStream? uServer = uListener.accept(2000);
			if (uServer != null) {
				try {
					uClient.sendLine("hello-unix-line");
					string? gotLine = uServer.recvLine(1024, 2000);
					uServer.sendFrame("bin-frame-42".toBytes());
					MemoryRange<u8>? gotFrame = uClient.recvFrame(1024, 2000);
					// Also verify -1 blocking delegation on read/recvLine/recvFrame and @send ops from worker thread.
					uClient.sendLine("neg-timeout-line");
					string? gotNegLine = uServer.recvLine(1024, -1);
					uServer.sendFrame("neg-timeout-frame".toBytes());
					MemoryRange<u8>? gotNegFrame = uClient.recvFrame(1024, -1);
					bool sendThreadOk = unixSendBlockingRoundTrip(uClient, uServer);
					bool timedOut = false;
					try {
						uServer.recvLine(1024, 20);
					} catch (SystemError e) {
						timedOut = e.kind == SystemErrorKind.TimedOut;
					}
					unixOk = !uListener.isClosed && !uClient.isClosed && gotLine == "hello-unix-line" && gotFrame != null && string.fromBytes(gotFrame) == "bin-frame-42" && gotNegLine == "neg-timeout-line" && gotNegFrame != null && string.fromBytes(gotNegFrame) == "neg-timeout-frame" && sendThreadOk && timedOut;
				} finally { uServer.close(); }
			}
		} finally { uClient.close(); }
	} finally { uListener.close(); }
	Console.print(unixOk && !File.exists(sockPath));
}
""", deps=("Library.Core", "Library.System", "Library.Net"), run_in_tempdir=True)
        self.assertEqual(lines, ["true"] * 18)

    def test_cross_target_windows_and_web_builds(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "CrossTargetCheck"
            pkg.mkdir()
            (pkg / "package.btrd").write_text(
                "package CrossTargetCheck;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Library.Net;\n"
            )
            (pkg / "Main.btrc").write_text(
                "import Library.Net.Http;\n"
                "import Library.Net.HttpStatus;\n"
                "import Library.Net.IpAddr;\n"
                "import Library.Net.MimeType;\n"
                "import Library.Net.UnixSocket;\n"
                "import Library.Net.Url;\n"
                "import Library.System.CLI;\n"
                "import Library.System.ErrorTable;\n"
                "import Library.System.Path;\n"
                "import Library.System.PlatformTable;\n"
                "import Library.System.ProcessMetrics;\n"
                "import Library.System.SignalTable;\n"
                "import Library.System.Symbols;\n"
                "import Library.System.TerminalTable;\n\n"
                "void main() {\n"
                "\tstring p = Path.join(\"/a\", \"b.txt\");\n"
                "\tUrl u = Url.parse(\"https://example.com/\" + p);\n"
                "\tstring m = MimeType.fromPath(u.path);\n"
                "\tstring r = HttpStatus.reasonPhrase(200);\n"
                "\tbool okCat = HttpStatus.category(200) == HttpStatusCategory.Success;\n"
                "\tIPAddr ip = parseIPAddr(\"127.0.0.1\");\n"
                "\tProcessSnapshot snap = ProcessMetrics.sample();\n"
                "\tTargetOs osTag = TargetOs.Windows;\n"
                "\tErrorPlatform ep = ErrorPlatform.Win32;\n"
                "\tSignal sig = Signal.SIGTERM;\n"
                "\tSgrStyle st = SgrStyle.Bold;\n"
                "\tvalidateUnixSocketPath(\"/tmp/a.sock\");\n"
                "\tHttpRequest req = HttpRequest.withText(HttpMethod.Get, u.path, m + r);\n"
                "\tConsole.print(f\"{req.target}:{okCat}:{snap.rssBytes}:{osTag == TargetOs.Windows}:{ep == ErrorPlatform.Win32}:{sig == Signal.SIGTERM}:{st == SgrStyle.Bold}\");\n"
                "}\n"
            )
            sys_copy = td / "SystemCopy"
            shutil.copytree(ROOT / "stdlib" / "System", sys_copy)
            for tgt in ("windows", "web"):
                res = build(pkg, td / f"store_{tgt}", target=tgt, jobs=2, check_only=True)
                self.assertEqual(res.diagnostics, [], f"cross-target check failed on target={tgt}: {res.diagnostics}")
                sys_res = build(sys_copy, td / f"store_sys_{tgt}", target=tgt, jobs=2, check_only=True)
                self.assertEqual(sys_res.diagnostics, [], f"Library.System cross-target check failed on target={tgt}: {sys_res.diagnostics}")
            for pkg_name in ("System", "Net"):
                self.assertFalse((ROOT / "stdlib" / pkg_name / "build").exists(),
                                 f"{pkg_name} left build/ directory behind in repo")

    def test_http_round1_smuggling_and_ctl_hardening(self):
        lines = _run_prog("""import Library.Net.Http;

bool reqFails(MemoryRange<u8> raw) {
	try { HttpCodec.decodeRequest(raw); return false; } catch (FormatError e) { return true; }
}

bool chunkFails(MemoryRange<u8> raw) {
	try { HttpCodec.decodeChunked(raw); return false; } catch (FormatError e) { return true; }
}

void main() {
	// 1. VT (0x0B) / FF (0x0C) in Content-Length must be rejected (OWS is SP/HTAB only).
	MemoryRange<u8> vtReq = "POST / HTTP/1.1\\r\\nContent-Length: X5Y\\r\\n\\r\\nhello".toBytes();
	vtReq[33] = 0x0B;
	vtReq[35] = 0x0C;
	Console.print(reqFails(vtReq));

	// 2. CTL bytes (0x01, 0x7F) in header values must be rejected per RFC 9110 §5.5.
	MemoryRange<u8> ctlReq = "GET / HTTP/1.1\\r\\nX-Foo: aXbYc\\r\\n\\r\\n".toBytes();
	ctlReq[24] = 0x01;
	ctlReq[26] = 0x7F;
	Console.print(reqFails(ctlReq));

	// 3. Malformed chunked trailer without valid header syntax must be rejected.
	Console.print(chunkFails("0\\r\\nnot-a-header\\r\\n\\r\\n".toBytes()));

	// 4. Valid chunked trailer passes.
	MemoryRange<u8> okChunk = HttpCodec.decodeChunked("5\\r\\nhello\\r\\n0\\r\\nX-Check: ok\\r\\n\\r\\n".toBytes());
	Console.print(string.fromBytes(okChunk) == "hello");

	// 5. Invalid HTTP version token rejected.
	Console.print(reqFails("GET / HTTP/abc\\r\\n\\r\\n".toBytes()));
}
""", deps=("Library.Core", "Library.System", "Library.Net"))
        self.assertEqual(lines, ["true"] * 5)


if __name__ == "__main__":
    unittest.main()
