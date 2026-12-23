"""End-to-end build and live execution tests for `Library.System` and `Library.Net` (Step 16).

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_system_net.py
"""

from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System"), args: list[str] = (), run_in_tempdir: bool = False) -> list[str]:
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
        proc = subprocess.run([res.executable, *args], check=True, capture_output=True, text=True, timeout=30, cwd=td if run_in_tempdir else None)
        return proc.stdout.splitlines()


def _make_synthetic_elf64() -> bytes:
    """Builds a minimal valid little-endian ELF64 image with .symtab and .strtab."""
    strtab = b"\x00exported_fn\x00internal_fn\x00"
    off_exp = 1
    off_int = 1 + len("exported_fn") + 1
    # 3 Elf64_Sym entries (24 bytes each): null, exported global (STB_GLOBAL=1, STT_FUNC=2), local (STB_LOCAL=0)
    sym0 = b"\x00" * 24
    sym1 = struct.pack("<IBBHQQ", off_exp, (1 << 4) | 2, 0, 1, 0x401000, 64)
    sym2 = struct.pack("<IBBHQQ", off_int, (0 << 4) | 2, 0, 1, 0x401040, 32)
    symtab = sym0 + sym1 + sym2
    # Layout: 64-byte ELF header, 3 * 64-byte section headers at offset 64, symtab at 256, strtab at 328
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
    # mach_header_64 (32) + LC_SYMTAB (24) = 56; symtab at 64 (3 * 16 = 48), strtab at 112
    hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    symoff = 64
    stroff = symoff + 48
    cmd = struct.pack("<IIIIII", 0x02, 24, symoff, 3, stroff, len(strtab))
    pad = b"\x00" * (symoff - len(hdr) - len(cmd))
    # nlist_64: n_strx(u32), n_type(u8), n_sect(u8), n_desc(u16), n_value(u64)
    n1 = struct.pack("<IBBHQ", o_pub, 0x0F, 1, 0, 0x100003F00)   # N_SECT | N_EXT -> exported
    n2 = struct.pack("<IBBHQ", o_priv, 0x0E, 1, 0, 0x100003F80)  # N_SECT local -> not exported
    n3 = struct.pack("<IBBHQ", o_dbg, 0x20, 0, 0, 0x0)           # N_STAB -> filtered out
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
    opt_size = 240  # PE32+ standard optional header with 16 data directories
    sec_off = opt_off + opt_size
    sym_off = 0x400
    # COFF Header: Machine, NumberOfSections=1, ..., PointerToSymbolTable, NumberOfSymbols=2, SizeOfOptionalHeader
    struct.pack_into("<HHIIIHH", img, coff_off, 0x8664, 1, 0, sym_off, 2, opt_size, 0x2002)
    # Optional Header (PE32+ magic 0x020B), DataDirectory[0] at opt_off + 112 -> RVA 0x2000, Size 0x100
    struct.pack_into("<H", img, opt_off, 0x020B)
    struct.pack_into("<II", img, opt_off + 112, 0x2000, 0x100)
    # Section header ".edata": VirtualSize=0x100, VirtualAddress=0x2000, RawSize=0x100, RawOffset=0x200
    img[sec_off:sec_off + 6] = b".edata"
    struct.pack_into("<IIII", img, sec_off + 8, 0x100, 0x2000, 0x100, 0x200)
    # Export Directory at file offset 0x200 (RVA 0x2000)
    # NumFuncs=1, NumNames=1, FuncsRVA=0x2040, NamesRVA=0x2044, OrdsRVA=0x2048, NameStr at 0x2050
    struct.pack_into("<IIIII", img, 0x200 + 20, 1, 1, 0x2040, 0x2044, 0x2048)
    struct.pack_into("<I", img, 0x240, 0x1234)  # function RVA
    struct.pack_into("<I", img, 0x244, 0x2050)  # name RVA
    struct.pack_into("<H", img, 0x248, 0)       # ordinal 0
    img[0x250:0x250 + 11] = b"DllExportA\x00"
    # COFF Symbol Table at 0x400 (2 records * 18 = 36 bytes), string table at 0x424
    # Sym 0: short name "coff_fn" (external, section 1, value 0x500)
    img[sym_off:sym_off + 7] = b"coff_fn"
    struct.pack_into("<IhhBB", img, sym_off + 8, 0x500, 1, 0, 2, 0)
    # Sym 1: long name in string table at offset 4 "very_long_coff_symbol" (static/local class 3, sec 1, val 0x600)
    struct.pack_into("<IIIhhBB", img, sym_off + 18, 0, 4, 0x600, 1, 0, 3, 0)
    long_name = b"very_long_coff_symbol\x00"
    str_off = sym_off + 36
    struct.pack_into("<I", img, str_off, 4 + len(long_name))
    img[str_off + 4:str_off + 4 + len(long_name)] = long_name
    return bytes(img)


class TestLibrarySystem(unittest.TestCase):
    def test_tables_error_path_and_env_clock(self):
        lines = _run_prog("""import Library.System.Clock;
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
	// Declarative .btrd tables (strict Darwin vs Linux separation)
	Console.print(errorTableCount() >= 80);
	Console.print(SystemError.kindFromPlatform("win32", 2) == SystemErrorKind.NotFound);
	Console.print(SystemError.kindFromPlatform("wsa", 10061) == SystemErrorKind.ConnectionRefused);
	Console.print(SystemError.kindFromPlatform("osstatus", -43) == SystemErrorKind.NotFound);
	Console.print(errorSymbol("darwin", 35) == "EAGAIN" && errorSymbol("darwin", 11) == "EDEADLK" && errorSymbol("darwin", 61) == "ECONNREFUSED" && errorSymbol("darwin", 48) == "EADDRINUSE" && errorSymbol("darwin", 54) == "ECONNRESET" && errorSymbol("darwin", 62) == "ELOOP");
	Console.print(errorSymbol("linux", 11) == "EAGAIN" && errorSymbol("linux", 35) == "EDEADLK" && errorSymbol("linux", 111) == "ECONNREFUSED" && errorSymbol("posix", 35) == "UNKNOWN");
	Console.print(posixErrnoSymbol(i32(EAGAIN())) == "EAGAIN" && posixErrnoSymbol(i32(EDEADLK())) == "EDEADLK" && posixErrnoSymbol(i32(ECONNREFUSED())) == "ECONNREFUSED" && hostSignalNumber("SIGCHLD") == i32(SIGCHLD()) && hostSignalNumber("SIGSTOP") == i32(SIGSTOP()));
	Console.print(signalCount() >= 25);
	Console.print(signalNumberForOs("darwin", "SIGCHLD") == 20 && signalNumberForOs("darwin", "SIGTSTP") == 18 && signalNumberForOs("darwin", "SIGBUS") == 10 && signalNumberForOs("darwin", "SIGURG") == 16 && signalNumberForOs("darwin", "SIGSTOP") == 17);
	Console.print(signalNumberForOs("linux", "SIGCHLD") == 17 && signalNumberForOs("linux", "SIGTSTP") == 20 && signalNumberForOs("linux", "SIGBUS") == 7 && signalNumberForOs("linux", "SIGURG") == 23 && signalNumberForOs("linux", "SIGSTOP") == 19);
	Console.print(signalIsCatchable("SIGKILL") == false && signalIsCatchable("SIGTERM") == true);
	Console.print(signalDefaultAction("SIGTERM") == "terminate");
	Console.print(platformCount() == 7);
	PlatformInfo win = PlatformInfo.forOs("windows");
	Console.print(win.pathSep == "\\\\" && win.exeSuffix == ".exe" && win.lineEnding == "\\r\\n" && !win.isPosix);
	PlatformInfo mac = PlatformInfo.forOs("macos");
	Console.print(mac.dylibSuffix == ".dylib" && mac.isPosix && mac.isDesktop && !mac.isMobile);
	PlatformInfo web = PlatformInfo.forOs("web");
	Console.print(web.exeSuffix == ".wasm" && !web.isPosix);

	// Path utilities + edge cases
	Console.print(Path.normalize("/a/b/../c/./d//e") == "/a/c/d/e");
	Console.print(Path.normalize("a/../../b") == "../b");
	Console.print(Path.normalize("") == ".");
	Console.print(Path.join("/usr/local/", "bin") == "/usr/local/bin");
	Console.print(Path.join("/usr", "/etc/../etc/hosts") == "/etc/hosts");
	Console.print(Path.dirname("/a/b/c.txt") == "/a/b");
	Console.print(Path.basename("/a/b/c.txt") == "c.txt");
	Console.print(Path.extension("/a/b/archive.tar.gz") == ".gz");
	Console.print(Path.extension("/home/.bashrc") == "");
	Console.print(Path.stem("/a/b/hello.btrc") == "hello");
	Console.print(Path.withExtension("/a/b/hello.btrc", "c") == "/a/b/hello.c" && Path.withExtension("/", "txt") == "/" && Path.withExtension(".", "txt") == ".");
	Console.print(Path.relativeTo("/a/b/c/d", "/a/b/x") == "../c/d");
	Console.print(Path.split("/a//b/c").length == 3);
	Console.print(Path.hasTrailingSep("/tmp/") && !Path.hasTrailingSep("/tmp"));
	Console.print(Path.isSafeRelative("sub/dir/file.txt") && !Path.isSafeRelative("../escape") && !Path.isSafeRelative("/abs"));

	// Env + Clock
	Env.set("BTRC_STEP16_TEST", "ok_val");
	Console.print(Env.has("BTRC_STEP16_TEST") && Env.getOr("BTRC_STEP16_TEST", "no") == "ok_val");
	Env.unset("BTRC_STEP16_TEST");
	Console.print(!Env.has("BTRC_STEP16_TEST") && Env.getOr("BTRC_STEP16_TEST", "fb") == "fb");
	Console.print(Env.pid() > 0 && Env.ppid() > 0 && Env.pageSize() >= 4096 && Env.cpuCount() >= 1 && !Env.hostname().isEmpty);
	i64 t0 = Clock.monotonicNanos();
	Clock.sleepMillis(15);
	i64 t1 = Clock.monotonicNanos();
	Console.print(t1 - t0 >= 10000000 && Clock.unixSeconds() > 1700000000);

	// Structured SystemError from real missing file
	bool caughtNotFound = false;
	try {
		File.readText("/nonexistent_btrc_step16_path_xyz");
	} catch (SystemError e) {
		caughtNotFound = e.kind == SystemErrorKind.NotFound && e.osCode > 0 && e.path == "/nonexistent_btrc_step16_path_xyz";
	}
	Console.print(caughtNotFound);
}
""")
        self.assertEqual(lines, ["true"] * 36)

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

		// File handle append, seek, truncate, flush, stat
		File fh = File.openAppend(f1);
		try {
			fh.writeAll(" world!".toBytes());
			fh.flush();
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
			Console.print(string.fromBytes(rest, rest.length) == "cde");
			Console.print(rw.info().size == 5);
		} finally {
			rw.close();
		}

		// atomicWrite, copy, rename, chmod, symlink, readLink
		File.atomicWriteText(f1, "atomic-v2");
		Console.print(File.readText(f1) == "atomic-v2");
		Console.print(Directory.list(sub).length == 1);
		string f2 = Path.join(root, "copied.txt");
		i64 copied = File.copy(f1, f2);
		Console.print(copied == 9 && File.readText(f2) == "atomic-v2");
		File.chmod(f2, 0o644);
		string f3 = Path.join(root, "moved.txt");
		File.rename(f2, f3);
		Console.print(!File.exists(f2) && File.exists(f3));
		string lnk = Path.join(root, "link.txt");
		File.symlink(f3, lnk);
		Console.print(File.readLink(lnk) == f3 && File.lstat(lnk).isSymlink && File.stat(lnk).isFile);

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

		// walk & current directory
		Vector<DirEntry> walked = Directory.walk(root);
		Console.print(walked.length >= 5);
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
import Library.System.Power;
import Library.System.Process;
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

	// Live Process.run capturing stdout, stderr, and exit code
	ProcessOutput out = Process.run("/bin/sh", ["-c", "printf 'out-ok'; printf 'err-ok' >&2; exit 7"]);
	Console.print(out.exitCode == 7 && !out.success && out.stdout == "out-ok" && out.stderr == "err-ok");

	// Simultaneous large stdout + stderr (verifies non-blocking dual pipe drain)
	ProcessOutput big = Process.run("/bin/sh", ["-c", "i=0; while [ $i -lt 500 ]; do printf 'OOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOO\\n'; printf 'EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE\\n' >&2; i=$((i+1)); done"]);
	Console.print(big.success && big.stdout.length == 32500 && big.stderr.length == 32500);

	// Spawn + tryWait + killByName("SIGTERM") + wait
	ChildProcess child = Process.spawn("sleep", ["10"]);
	try {
		Console.print(child.pid > 0 && child.tryWait() == null);
		child.killByName("SIGTERM");
		i32 st = child.wait();
		Console.print(st > 128 && child.terminationSignal == hostSignalNumber("SIGTERM"));
	} finally {
		child.close();
	}

	// Terminal VT100/ANSI output & Power WakeLock
	Console.print(vtEntryCount() >= 45);
	string styled = Terminal.style("hi", "bold");
	string colored = Terminal.color("ok", "green", "black");
	Console.print(styled.startsWith(Terminal.csiPrefix() + "1m") && styled.endsWith(Terminal.ansiReset()));
	Console.print(colored.startsWith(Terminal.csiPrefix() + "32;40m") && Terminal.moveCursor(3, 7) == Terminal.csiPrefix() + "3;7H");
	Console.print(Terminal.clearScreen() == Terminal.csiPrefix() + "2J" + Terminal.csiPrefix() + "H");
	PowerState ps = PowerState.current();
	u8? pct = ps.percent;
	Console.print(pct == null || pct <= 100);
	WakeLock wl = WakeLock.acquire(WakeReason.Audio, "dsp-render");
	bool activeBefore = false;
	try {
		activeBefore = wl.isActive && wl.label == "dsp-render" && wl.reason == WakeReason.Audio;
	} finally {
		wl.close();
	}
	Console.print(activeBefore);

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
""")
        self.assertEqual(lines, ["true"] * 17)

    def test_sync_multithreaded_blocking_queue_and_realtime_handoff(self):
        lines = _run_prog("""import Library.System.Sync;

@realtime bool rtPush(Handoff<i64> ring, i64 v) {
	return ring.tryPush(v);
}

@realtime i64? rtPop(Handoff<i64> ring) {
	return ring.tryPop();
}

void main() {
	// 1. Mutex withLock, CondVar, and Handoff capacity guard
	Mutex mu = Mutex();
	CondVar cv = CondVar();
	cv.signal();
	cv.broadcast();
	i64 counter = 0;
	mu.withLock(() => { counter += 42; });
	bool capReject = false;
	try {
		Handoff<i64> bad = Handoff<i64>(1073741825);
	} catch (InvalidArgumentError e) {
		capReject = true;
	}
	Console.print(counter == 42 && capReject);

	// 1b. BlockingQueue tryPush / tryPop / closed-push behavior
	BlockingQueue<i64> bq = BlockingQueue<i64>(2);
	try {
		bool tp1 = bq.tryPush(10);
		bool tp2 = bq.tryPush(20);
		bool tp3 = bq.tryPush(30);
		bool lenTwo = bq.length == 2;
		i64? p1v = bq.tryPop();
		i64? p2v = bq.tryPop();
		i64? p3v = bq.tryPop();
		bq.close();
		Console.print(tp1 && tp2 && !tp3 && lenTwo && p1v == 10 && p2v == 20 && p3v == null && !bq.push(99) && !bq.tryPush(99));
	} finally {
		bq.close();
	}

	// 2. Multi-threaded bounded BlockingQueue<i64> stress test (2 producers x 1500, 2 consumers)
	BlockingQueue<i64> q = BlockingQueue<i64>(16);
	try {
		var p1 = spawn(() => {
			for (i64 i = 1; i <= 1500; i += 1) {
				q.push(i);
			}
		});
		var p2 = spawn(() => {
			for (i64 i = 1; i <= 1500; i += 1) {
				q.push(i);
			}
		});
		Atomic<i64> sum = Atomic<i64>(0);
		Atomic<i64> got = Atomic<i64>(0);
		var c1 = spawn(() => {
			while (true) {
				i64? v = q.pop();
				if (v != null) {
					sum.add(v);
					got.add(1);
				} else {
					break;
				}
			}
		});
		var c2 = spawn(() => {
			while (true) {
				i64? v = q.pop();
				if (v != null) {
					sum.add(v);
					got.add(1);
				} else {
					break;
				}
			}
		});
		p1.join();
		p2.join();
		q.close();
		c1.join();
		c2.join();
		Console.print(got.get() == 3000 && sum.get() == 2251500 && q.isClosed);
	} finally {
		q.close();
	}

	// 3. Lock-free SPSC @realtime Handoff<i64> stress test (8000 ordered items)
	Handoff<i64> ring = Handoff<i64>(64);
	Console.print(ring.capacity == 64 && ring.approximateLength == 0 && ring.isEmpty && !ring.isFull);
	var prod = spawn(() => {
		for (i64 i = 1; i <= 8000; i += 1) {
			while (!rtPush(ring, i)) {
			}
		}
	});
	var cons = spawn(() => {
		i64 expected = 1;
		i64 acc = 0;
		bool ordered = true;
		while (expected <= 8000) {
			i64? v = rtPop(ring);
			if (v != null) {
				if (v != expected) {
					ordered = false;
				}
				acc += v;
				expected += 1;
			}
		}
		return ordered ? acc : -1;
	});
	prod.join();
	i64 ringSum = cons.join();
	Console.print(ringSum == 32004000 && ring.approximateLength == 0 && ring.isEmpty);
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
            # Malformed ELF64 with e_shoff = 0x7FFFFFFFFFFFFFE0 (signed i64 overflow bait)
            bad_elf = bytearray(64)
            bad_elf[0:4] = b"\x7fELF"
            bad_elf[4] = 2
            bad_elf[5] = 1
            struct.pack_into("<HHIQQQIHHHHHH", bad_elf, 16, 2, 0x3E, 1, 0, 0, 0x7FFFFFFFFFFFFFE0, 0, 64, 0, 0, 64, 1, 0)
            bad_elf_p = td / "bad.elf"
            bad_elf_p.write_bytes(bytes(bad_elf))
            # Malformed PE32+ whose export dir RVA points into unbacked BSS virtual tail (rawSize < virtualSize)
            bad_pe = bytearray(_make_synthetic_pecoff())
            struct.pack_into("<II", bad_pe, 0x80 + 4 + 20 + 112, 0x2150, 0x40)  # expRva beyond rawSize 0x100
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 20 + 240 + 8, 0x400)     # VirtualSize = 0x400, RawSize = 0x100
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 8, 0)                     # no COFF symtab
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
	// 1. ELF64
	MemoryRange<u8> elf = File.readBytes(Runtime.arg(1));
	Console.print(BinarySymbols.detectFormat(elf) == BinaryFormat.Elf64);
	Vector<SymbolEntry> elfSyms = BinarySymbols.parse(elf);
	Console.print(elfSyms.length == 2 && hasSym(elfSyms, "exported_fn", 0x401000, true) && hasSym(elfSyms, "internal_fn", 0x401040, false));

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
            self.assertEqual(lines, ["true"] * 8)


class TestLibraryNet(unittest.TestCase):
    def test_url_mime_http_status_and_codec(self):
        lines = _run_prog("""import Library.Net.Http;
import Library.Net.HttpStatus;
import Library.Net.HttpStatusTable;
import Library.Net.MimeTable;
import Library.Net.MimeType;
import Library.Net.Url;

void main() {
	// URL RFC 3986 parsing, IPv6, percent-encoding, query, relative resolution
	Url u = Url.parse("HTTPS://alice:pw@Example.COM:8443/v1/items?a=1&msg=hello%20world#top");
	Console.print(u.scheme == "https" && u.userInfo == "alice:pw" && u.host == "example.com" && u.port == u16(8443) && u.effectivePort == u16(8443));
	Console.print(u.path == "/v1/items" && u.query == "a=1&msg=hello%20world" && u.fragment == "top");
	Console.print(f"{u}" == "https://alice:pw@example.com:8443/v1/items?a=1&msg=hello%20world#top");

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

	// MimeType & HttpStatus generated tables
	Console.print(mimeEntryCount() >= 80);
	Console.print(MimeType.fromExtension(".PNG") == "image/png" && !MimeType.isText("image/png") && !MimeType.isCompressible("image/png"));
	Console.print(MimeType.fromPath("/srv/index.html") == "text/html; charset=utf-8" && MimeType.isText("text/html; charset=utf-8") && MimeType.isCompressible("text/html; charset=utf-8"));
	Console.print(MimeType.fromPath("data.json") == "application/json" && MimeType.isText("application/json") && MimeType.fromExtension("unknownext") == "application/octet-stream");
	Console.print(httpStatusCount() >= 60);
	Console.print(HttpStatus.reasonPhrase(200) == "OK" && HttpStatus.reasonPhrase(404) == "Not Found" && HttpStatus.reasonPhrase(418) == "I'm a Teapot" && HttpStatus.reasonPhrase(503) == "Service Unavailable");
	Console.print(HttpStatus.isInformational(101) && HttpStatus.isSuccess(204) && HttpStatus.isRedirect(308) && HttpStatus.isClientError(429) && HttpStatus.isServerError(502));

	// HTTP/1.1 request/response Content-Length + chunked round-trips
	HttpHeaders reqH = HttpHeaders();
	reqH["Host"] = "example.com";
	reqH.set("Content-Type", "application/json");
	reqH.add("X-Tag", "one");
	reqH.add("x-tag", "two");
	HttpRequest req = HttpRequest.withText(HttpMethod.Post, "/api/v1/echo", "{\\"ok\\":true}", reqH);
	MemoryRange<u8> rawReq = HttpCodec.encodeRequest(req, false);
	HttpRequest decReq = HttpCodec.decodeRequest(rawReq);
	Console.print(decReq.method == HttpMethod.Post && decReq.target == "/api/v1/echo" && decReq.bodyText() == "{\\"ok\\":true}");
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
	Console.print(string.fromBytes(smallDec, smallDec.length) == "abcdefghijklm");
	MemoryRange<u8> extChunked = "5;ext=1\\r\\nHello\\r\\n6\\r\\n World\\r\\n0\\r\\nX-Trailer: yes\\r\\n\\r\\n".toBytes();
	MemoryRange<u8> extDec = HttpCodec.decodeChunked(extChunked);
	Console.print(string.fromBytes(extDec, extDec.length) == "Hello World");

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

	// HTTP smuggling rejections: TE+CL, duplicate CL, +5 CL, space before colon, obfuscated/multi TE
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

    def test_live_tcp_udp_loopback_and_dns(self):
        lines = _run_prog("""import Library.Net.Dns;
import Library.Net.Http;
import Library.Net.IpAddr;
import Library.Net.RawNet;
import Library.Net.Socket;
import Library.Net.Tcp;
import Library.Net.Udp;
import Library.System.Error;

void main() {
	// 1. IPv4/IPv6/SocketAddr parsing & formatting + DNS resolution & RFC 1035 codec
	IPv4Addr? v4 = IPv4Addr.parse("127.0.0.1");
	IPv6Addr? v6a = IPv6Addr.parse("2001:0db8:0000:0000:0000:0000:0000:0001");
	IPv6Addr? v6b = IPv6Addr.parse("2001:db8::1");
	IPv6Addr? v6m = IPv6Addr.parse("::ffff:127.0.0.1");
	Console.print(v4 != null && v4 == IPv4Addr.localhost() && IPv4Addr.parse("256.0.0.1") == null);
	Console.print(v6a != null && v6b != null && v6a == v6b && v6a[0] == 0x2001 && v6a.toString() == "2001:db8::1" && v6m != null && IPv6Addr.parse("1.2.3.4::1") == null);
	SocketAddr sa4 = SocketAddr.parse("127.0.0.1:8080");
	SocketAddr sa6 = SocketAddr.parse("[::1]:9000");
	Console.print(sa4.toString() == "127.0.0.1:8080" && sa6.toString() == "[::1]:9000");
	Vector<string> locIps = Dns.resolve("localhost");
	Console.print(locIps.contains("127.0.0.1"));
	Vector<string> hostHits = Dns.parseHostsContent("# comment\\n10.0.0.5\\tapi.local mybox\\n", "API.LOCAL");
	Console.print(hostHits.length == 1 && hostHits[0] == "10.0.0.5");

	// RFC 1035 DNS encodeQuery + decodeARecords (TXID, QR=1, RCODE=0, reserved label tag, >255B name)
	MemoryRange<u8> q = Dns.encodeQuery("example.com", 0x1234, 1);
	MemoryRange<u8> ans = MemoryRange.allocate<u8>(q.length + 16);
	for (i64 i = 0; i < q.length; i += 1) {
		ans[i] = q[i];
	}
	ans[2] = 0x81;
	ans[3] = 0x80;
	ans[7] = 1; // ANCOUNT = 1
	i64 o = q.length;
	ans[o] = 0xC0; ans[o + 1] = 12; // compressed pointer to offset 12
	ans[o + 2] = 0; ans[o + 3] = 1; // TYPE A
	ans[o + 4] = 0; ans[o + 5] = 1; // CLASS IN
	ans[o + 10] = 0; ans[o + 11] = 4; // RDLENGTH 4
	ans[o + 12] = 93; ans[o + 13] = 184; ans[o + 14] = 216; ans[o + 15] = 34;
	Vector<IPv4Addr> aRecs = Dns.decodeARecords(ans, u16(0x1234));
	bool wrongTxid = Dns.decodeARecords(ans, u16(0x9999)).length == 0;
	ans[3] = 0x83; // NXDOMAIN
	bool nxReject = Dns.decodeARecords(ans, u16(0x1234)).length == 0;
	ans[3] = 0x80;
	ans[o] = 0x40; // reserved label tag
	bool badTagReject = Dns.decodeARecords(ans, u16(0x1234)).length == 0;
	bool tooLongDns = false;
	try {
		string seg = "a".repeat(60);
		Dns.encodeQuery(f"{seg}.{seg}.{seg}.{seg}.{seg}", 1, 1);
	} catch (FormatError e) {
		tooLongDns = true;
	}
	Console.print(aRecs.length == 1 && aRecs[0].toString() == "93.184.216.34" && wrongTxid && nxReject && badTagReject && tooLongDns);

	// Non-IPv4 socket probe safety: IPv6 and 16-byte AF_UNIX sockets must throw SystemError without caching SockLen!
	RawSocket s6 = RawSocket.open(i32(AF_INET6()), i32(SOCK_DGRAM()), 0);
	bool v6Rejected = false;
	try {
		try {
			s6.localAddr();
		} catch (SystemError e) {
			v6Rejected = true;
		}
	} finally {
		s6.close();
	}
	RawSocket su = RawSocket.open(i32(AF_UNIX()), i32(SOCK_DGRAM()), 0);
	bool unixRejected1 = false;
	bool unixRejected2 = false;
	try {
		SockAddr usa = SockAddr();
		usa.setFamily(u16(AF_UNIX()));
		MemoryRange<u8> udata = MemoryRange.allocate<u8>(14);
		MemoryRange<u8> upath = "btrc_u16_test".toBytes();
		udata.copyRange(0, upath, 0, upath.length);
		usa.setData(udata);
		bind(su.rawFd(), usa, 16);
		try {
			su.localAddr();
		} catch (SystemError e) {
			unixRejected1 = true;
		}
		try {
			su.localAddr();
		} catch (SystemError e) {
			unixRejected2 = true;
		}
	} finally {
		su.close();
	}
	SockAddr badSa = SockAddr();
	badSa.setFamily(u16(AF_INET6()));
	bool famRejected = false;
	try {
		SocketAddr.fromPosixSockAddr(badSa);
	} catch (SystemError e) {
		famRejected = true;
	}
	Console.print(v6Rejected && unixRejected1 && unixRejected2 && famRejected);

	// 2. Real localhost loopback TcpListener (port 0) <-> TcpStream HTTP/1.1 exchange
	TcpListener listener = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		SocketAddr bound = listener.localAddr();
		Console.print(bound.port > 0 && bound.ipv4 != null && bound.ipv4 == IPv4Addr.localhost() && listener.localAddr() == bound);
		TcpStream client = TcpStream.connect(bound);
		try {
			Console.print(listener.pollAcceptable(2000));
			TcpStream server = listener.accept();
			try {
				Console.print(client.peerAddr().port == bound.port && server.peerAddr().port == client.localAddr().port);
				HttpHeaders h = HttpHeaders();
				h.set("Host", "localhost");
				HttpRequest req = HttpRequest.withText(HttpMethod.Post, "/ping", "hello-tcp", h);
				client.writeAll(HttpCodec.encodeRequest(req, false));
				client.shutdown(ShutdownMode.Write);

				MemoryRange<u8> reqBytes = server.readAll();
				HttpRequest gotReq = HttpCodec.decodeRequest(reqBytes);
				Console.print(gotReq.method == HttpMethod.Post && gotReq.target == "/ping" && gotReq.bodyText() == "hello-tcp");

				HttpHeaders rh = HttpHeaders();
				rh.set("X-Server", "btrc-net");
				HttpResponse resp = HttpResponse.withText(200, "pong:" + gotReq.bodyText(), rh);
				server.writeAll(HttpCodec.encodeResponse(resp, true));
				server.shutdown(ShutdownMode.Write);

				MemoryRange<u8> respBytes = client.readAll();
				HttpResponse gotResp = HttpCodec.decodeResponse(respBytes);
				Console.print(gotResp.statusCode == 200 && gotResp.headers.get("x-server") == "btrc-net" && gotResp.bodyText() == "pong:hello-tcp");
			} finally {
				server.close();
			}
		} finally {
			client.close();
		}
	} finally {
		listener.close();
	}

	// 3. Real localhost loopback UdpSocket datagram exchange
	UdpSocket uSrv = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		UdpSocket uCli = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
		try {
			SocketAddr srvAddr = uSrv.localAddr();
			SocketAddr cliAddr = uCli.localAddr();
			Console.print(srvAddr.port > 0 && cliAddr.port > 0 && srvAddr.port != cliAddr.port);
			i64 sent = uCli.sendTextTo("hello-udp-123", srvAddr);
			Console.print(sent == 13 && uSrv.pollReadable(2000));
			UdpDatagram d1 = uSrv.recvFrom(1024);
			Console.print(d1.text() == "hello-udp-123" && d1.sender == cliAddr);
			uSrv.sendTextTo("reply:" + d1.text(), d1.sender);
			Console.print(uCli.pollReadable(2000));
			UdpDatagram d2 = uCli.recvFrom(1024);
			Console.print(d2.text() == "reply:hello-udp-123" && d2.sender == srvAddr);
		} finally {
			uCli.close();
		}
	} finally {
		uSrv.close();
	}
}
""", deps=("Library.Core", "Library.System", "Library.Net"), run_in_tempdir=True)
        self.assertEqual(lines, ["true"] * 17)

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
                "import Library.Net.MimeType;\n"
                "import Library.Net.Url;\n"
                "import Library.System.CLI;\n"
                "import Library.System.ErrorTable;\n"
                "import Library.System.Path;\n"
                "import Library.System.PlatformTable;\n"
                "import Library.System.SignalTable;\n"
                "import Library.System.Symbols;\n"
                "import Library.System.TerminalTable;\n\n"
                "void main() {\n"
                "\tstring p = Path.join(\"/a\", \"b.txt\");\n"
                "\tUrl u = Url.parse(\"https://example.com/\" + p);\n"
                "\tstring m = MimeType.fromPath(u.path);\n"
                "\tstring r = HttpStatus.reasonPhrase(200);\n"
                "\tHttpRequest req = HttpRequest.withText(HttpMethod.Get, u.path, m + r);\n"
                "\tConsole.print(req.target + platformFamily(\"windows\") + vtStyleCode(\"reset\"));\n"
                "}\n"
            )
            for tgt in ("windows", "web"):
                res = build(pkg, td / f"store_{tgt}", target=tgt, jobs=2, check_only=True)
                self.assertEqual(res.diagnostics, [], f"cross-target check failed on target={tgt}: {res.diagnostics}")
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
	Console.print(string.fromBytes(okChunk, okChunk.length) == "hello");

	// 5. Invalid HTTP version token rejected.
	Console.print(reqFails("GET / HTTP/abc\\r\\n\\r\\n".toBytes()));
}
""", deps=("Library.Core", "Library.System", "Library.Net"))
        self.assertEqual(lines, ["true"] * 5)


if __name__ == "__main__":
    unittest.main()
