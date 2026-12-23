"""End-to-end build, live execution, `@closes` (`E0141`), and cross-target ISO C11 `-pedantic-errors` tests for `Library.Testing`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_testing.py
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

from btrc.build import build, executable_on_path  # noqa: E402


def _make_synthetic_elf64() -> bytes:
    """Minimal valid little-endian ELF64 image with `.symtab` containing `exported_fn` at 0x401000 (size 64)."""
    strtab = b"\x00exported_fn\x00layout_pass\x00"
    o_exp = 1
    o_lay = 1 + len("exported_fn") + 1
    sym0 = b"\x00" * 24
    sym1 = struct.pack("<IBBHQQ", o_exp, (1 << 4) | 2, 0, 1, 0x401000, 64)
    sym2 = struct.pack("<IBBHQQ", o_lay, (1 << 4) | 2, 0, 1, 0x402000, 128)
    symtab = sym0 + sym1 + sym2
    shoff = 64
    sym_off = 256
    str_off = sym_off + len(symtab)
    ehdr = bytearray(64)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4] = 2
    ehdr[5] = 1
    ehdr[6] = 1
    struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16, 2, 0x3E, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 0)
    sh_null = b"\x00" * 64
    sh_sym = struct.pack("<IIQQQQIIQQ", 0, 2, 0, 0, sym_off, len(symtab), 2, 0, 8, 24)
    sh_str = struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)
    return bytes(ehdr) + sh_null + sh_sym + sh_str + symtab + strtab


class TestLibraryTesting(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _pkg(self, code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
             toml: str = "", extra_files: dict[str, str] | None = None) -> Path:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TestingCase_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}\n")
        if toml:
            (pkg / "btrc.toml").write_text(toml)
        for rel, content in (extra_files or {}).items():
            p = pkg / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        (pkg / "Main.btrc").write_text(code)
        return pkg

    def _run(self, code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
             args: list[str] = (), toml: str = "", extra_files: dict[str, str] | None = None) -> list[str]:
        pkg = self._pkg(code, deps=deps, toml=toml, extra_files=extra_files)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable, *args], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()

    def _expect_diag(self, code_id: str, code: str,
                     deps: tuple[str, ...] = ("Library.Core", "Library.Testing")) -> None:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self._store, jobs=2, check_only=True)
        self.assertTrue(
            any(f"error {code_id}:" in d for d in res.diagnostics),
            f"expected error {code_id}, got: {res.diagnostics}",
        )

    def test_expect_test_runner_and_test_dir(self):
        lines = self._run("""import Library.Core.Bytes.Ascii;
import Library.Core.Data.JSON;
import Library.System.File;
import Library.System.Path;
import Library.Testing.Expect;
import Library.Testing.TestRunner;

void main() {
	// 1. Expect assertions (passing paths)
	Expect.isTrue(i64(2) + 2 == 4);
	Expect.isFalse(i64(1) > 2);
	Expect.equal(i64(42), 42);
	Expect.equal("btrc", "btrc");
	Expect.equalText("btrc", "btrc");
	Expect.equalNumber(i64(100), 100);
	Expect.notEqual(i64(1), 2);
	Expect.near(3.14159, 3.1416, 1e-3);
	Expect.lessThan(i64(3), 5);
	Expect.lessOrEqual(i64(5), 5);
	Expect.greaterThan(i64(9), 4);
	Expect.greaterOrEqual(i64(4), 4);
	Expect.contains("hello world", "world");
	Vector<i64> nums = [10, 20, 30];
	Expect.containsItem(nums, 20);
	i64? optVal = 77;
	i64 unwrapped = Expect.notNull(optVal);
	i64? nilVal = null;
	Expect.isNull(nilVal);
	string caughtMsg = Expect.throws(() => { throw InvalidArgumentError("bad-input"); }, "bad-input");
	Console.print(unwrapped == 77 && caughtMsg.contains("bad-input"));

	// 2. Expect failure diagnostics (AssertionError properties)
	bool failedNearNan = false;
	try {
		Expect.near(Math.nan(), 1.0, 0.1, "nan-check");
	} catch (AssertionError e) {
		failedNearNan = e.check == "near" && e.detail == "nan-check" && e.message().contains("near");
	}
	bool failedThrows = false;
	try {
		Expect.throws(() => { i64 x = 1; }, "boom");
	} catch (AssertionError e) {
		failedThrows = e.check == "throws" && e.actual.contains("no error");
	}
	bool failedEq = false;
	try {
		Expect.equalText("left", "right", "mismatch");
	} catch (AssertionError e) {
		failedEq = e.check == "equal" && e.expected == "\\"right\\"" && e.actual == "\\"left\\"";
	}
	// NaN and +Inf / negative tolerance edge guards
	Expect.throws(() => { Expect.near(1.0, 1.0, Math.inf()); }, "tolerance");
	Expect.throws(() => { Expect.near(1.0, 1.0, -0.1); }, "tolerance");
	Expect.throws(() => { Expect.lessOrEqual(Math.nan(), 5.0); }, "lessOrEqual");
	Expect.throws(() => { Expect.greaterOrEqual(Math.nan(), 5.0); }, "greaterOrEqual");
	Console.print(failedNearNan && failedThrows && failedEq);

	// 3. TestSuite + TestRunner filtering, timing, JSON and human reports
	TestSuite suite = TestSuite("MathSuite")
		.add("adds", () => { Expect.equal(i64(1) + 2, 3); }, "fast")
		.add("fails", () => { Expect.equalNumber(i64(1), 2, "intentional"); }, "slow")
		.add("near_pi", () => { Expect.near(Math.pi(), 3.14159, 1e-4); }, "fast");
	TestRunner runner = TestRunner().addSuite(suite);
	TestSummary full = runner.runAll();
	Console.print(full.total == 3 && full.passed == 2 && full.failed == 1 && full.skipped == 0 && !full.allPassed);
	TestSummary filtered = runner.runAll("fast");
	Console.print(filtered.total == 3 && filtered.passed == 2 && filtered.failed == 0 && filtered.skipped == 1 && filtered.allPassed);
	JSONValue parsed = JSON.parse(full.toJson());
	string human = full.toHumanSummary();
	// Defensive copy and i64 duration saturation in TestSummary
	Vector<TestResult> copyRes = full.results;
	copyRes.clear();
	Expect.equal(full.results.length, 3);
	TestSummary satSum = TestSummary([TestResult("S", "a", TestStatus.Passed, I64_MAX - 5), TestResult("S", "b", TestStatus.Passed, 100)]);
	Expect.equal(satSum.totalDurationNanos, I64_MAX);
	Console.print(JSON.asObject(parsed) != null && human.contains("[PASS] MathSuite.adds") && human.contains("[FAIL] MathSuite.fails"));

	// 4. TestDir isolation, prefix/path/symlink validation, and recursive cleanup
	Expect.throws(() => { TestDir _a = TestDir.create("../bad"); _a.close(); }, "prefix");
	Expect.throws(() => { TestDir _b = TestDir.create("a/b"); _b.close(); }, "prefix");
	Expect.throws(() => { TestDir _c = TestDir.create("a\\\\b"); _c.close(); }, "prefix");
	string dirRoot = "";
	TestDir td = TestDir.create("btrc_ut_");
	try {
		dirRoot = td.root;
		string nested = td.writeText("sub/deep/hello.txt", "world");
		Expect.isTrue(td.exists("sub/deep/hello.txt"));
		Expect.equalText(td.readText("sub/deep/hello.txt"), "world");
		td.writeBytes("bin/data.bin", "ABC".toBytes());
		MemoryRange<u8> raw = td.readBytes("bin/data.bin");
		Expect.equal(raw.length, 3);
		bool badDotDot = false;
		try { td.path("../escape.txt"); } catch (InvalidArgumentError e) { badDotDot = e.message().contains("safe relative"); }
		bool badAbs = false;
		try { td.path("/etc/passwd"); } catch (InvalidArgumentError e) { badAbs = e.message().contains("safe relative"); }
		bool badDot = false;
		try { td.path("."); } catch (InvalidArgumentError e) { badDot = e.message().contains("non-root"); }
		bool badSubDot = false;
		try { td.path("sub/.."); } catch (InvalidArgumentError e) { badSubDot = e.message().contains("non-root"); }
		File.symlink("/tmp", Path.join(dirRoot, "esc_link"));
		bool badLink = false;
		try { td.path("esc_link"); } catch (InvalidArgumentError e) { badLink = e.message().contains("symlink"); }
		bool badLinkSub = false;
		try { td.path("esc_link/file.txt"); } catch (InvalidArgumentError e) { badLinkSub = e.message().contains("symlink"); }
		Console.print(!nested.isEmpty && !td.isClosed && badDotDot && badAbs && badDot && badSubDot && badLink && badLinkSub);
	} finally {
		td.close();
	}
	Console.print(!File.exists(dirRoot));
}
""")
        self.assertEqual(lines, ["true"] * 7)

        # Static @closes E0141 leak and double-close checks on TestDir
        self._expect_diag("E0141", 'import Library.Testing.TestRunner;\nvoid main() { TestDir td = TestDir.create("leak_"); Console.print(td.root); }\n')
        self._expect_diag("E0141", 'import Library.Testing.TestRunner;\nvoid main() { TestDir td = TestDir.create("dbl_"); td.close(); td.close(); }\n')

    def test_process_metrics_live_and_normalization(self):
        lines = self._run("""import Library.Core.Bytes.Ascii;
import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.ProcessMetrics;

void main() {
	ProcessSnapshot s0 = ProcessMetrics.sample(0);
	// Burn brief measurable CPU & wall time
	u64 acc = 1;
	for (i64 i = 0; i < 400000; i += 1) {
		acc = acc * 6364136223846793005 + u64(i);
	}
	ProcessSnapshot s1 = ProcessMetrics.sample(5);
	ProcessDelta delta = ProcessMetrics.diff(s0, s1);
	Expect.greaterThan(s0.rssBytes, 0);
	Expect.greaterThan(s1.rssBytes, 0);
	Expect.greaterThan(s1.wallNanos, s0.wallNanos);
	Expect.greaterOrEqual(s1.cpuNanos, s0.cpuNanos);
	Expect.equal(delta.allocDelta, 5);
	Expect.equal(ProcessMetrics.normalizeRssBytes(4096, true), 4096);
	Expect.equal(ProcessMetrics.normalizeRssBytes(4096, false), 4194304);
	Expect.equal(ProcessMetrics.normalizeRssBytes(-1, false), 0);
	Expect.equal(ProcessMetrics.normalizeRssBytes(I64_MAX, false), I64_MAX);
	JSONValue j = JSON.parse(s1.toJson());
	Console.print(acc != 0 && delta.wallDeltaNanos > 0 && JSON.asObject(j) != null);
}
""")
        self.assertEqual(lines, ["true"])

    def test_unix_socket_live_roundtrip_timeouts_guards_and_closes(self):
        lines = self._run("""import Library.System.Clock;
import Library.System.Error;
import Library.System.File;
import Library.System.RawPosix;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UnixSocket;

class TrickleWorker {
	private UnixStream peer;
	private bool sendHdr;

	public TrickleWorker(@closes UnixStream peer, bool sendHdr) {
		self.peer = peer;
		self.sendHdr = sendHdr;
	}

	@send public void run() {
		try {
			if (self.sendHdr) {
				MemoryRange<u8> hdr = MemoryRange.allocate<u8>(4);
				hdr[0] = 0; hdr[1] = 0; hdr[2] = 0; hdr[3] = 32;
				self.peer.writeAll(hdr);
			}
			MemoryRange<u8> one = MemoryRange.allocate<u8>(1);
			one[0] = 'x';
			for (i64 i = 0; i < 10; i += 1) {
				try { usleep(20000); } catch (PlatformError ignored) {}
				try { self.peer.writeAll(one); } catch (IError ignored) { break; }
			}
		} finally {
			self.peer.close();
		}
	}
}

class ClientWorker {
	private UnixStream cli;

	public ClientWorker(@closes UnixStream cli) {
		self.cli = cli;
	}

	@send public (string?, string?, MemoryRange<u8>?) runRoundTrip() {
		try {
			self.cli.sendLine("hello-line-1");
			self.cli.sendLine("hello-line-2");
			string? r1 = self.cli.recvLineBlocking(4096);
			string? r2 = self.cli.recvLineBlocking(4096);
			MemoryRange<u8> binPayload = MemoryRange.allocate<u8>(4);
			binPayload[0] = 'B';
			binPayload[1] = 'T';
			binPayload[2] = 'R';
			binPayload[3] = 'C';
			self.cli.sendFrame(binPayload);
			self.cli.sendFrame(MemoryRange.allocate<u8>(0));
			MemoryRange<u8>? fr = self.cli.recvFrameBlocking(4096);
			return (r1, r2, fr);
		} finally {
			self.cli.close();
		}
	}
}

void main() {
	// 1. Path length (> 103 bytes), empty path, and NUL byte validation
	string tooLong = "/tmp/" + "a".repeat(100);
	Expect.throws(() => { validateUnixSocketPath(""); }, "empty");
	Expect.throws(() => { validateUnixSocketPath(tooLong); }, "103");
	MemoryRange<u8> nulBytes = MemoryRange.allocate<u8>(6);
	nulBytes[0] = 'a';
	nulBytes[1] = '/';
	nulBytes[2] = 0;
	nulBytes[3] = 'b';
	Expect.throws(() => { validateUnixSocketPath(string.fromBytes(nulBytes, 4)); }, "NUL");
	Console.print(true);

	// 2. Live AF_UNIX listener + concurrent spawn client with line & frame protocols + poll timeouts
	string sockPath = "";
	TestDir td = TestDir.create("u_");
	try {
		sockPath = td.path("d.sock");
		UnixListener listener = UnixListener.bind(sockPath, 16);
		try {
			// Idle accept timeout returns null cleanly via poll()
			UnixStream? noneYet = listener.accept(25);
			bool acceptTimedOut = noneYet == null;
			noneYet?.close();
			Expect.isTrue(acceptTimedOut);
			Expect.isTrue(File.exists(sockPath));

			// Connect client (kernel backlog) and run full-duplex line + binary frame exchange on spawned worker thread
			UnixStream cli = UnixStream.connect(sockPath);
			ClientWorker worker = ClientWorker(cli);
			var clientTask = spawn(worker.runRoundTrip);

			UnixStream? maybeSrv = listener.accept(2000);
			try {
				if (maybeSrv == null) {
					Expect.fail("expected client connection");
					return;
				}
				string? l1 = maybeSrv.recvLine(4096, 2000);
				string? l2 = maybeSrv.recvLine(4096, 2000);
				Expect.equalText(Expect.notNull(l1), "hello-line-1");
				Expect.equalText(Expect.notNull(l2), "hello-line-2");
				maybeSrv.sendLine("ack:hello-line-1");
				maybeSrv.sendLine("ack:hello-line-2");

				MemoryRange<u8>? f1 = maybeSrv.recvFrame(4096, 2000);
				MemoryRange<u8> payload = Expect.notNull(f1);
				Expect.equalText(string.fromBytes(payload, payload.length), "BTRC");
				MemoryRange<u8>? emptyF = maybeSrv.recvFrame(4096, 2000);
				Expect.equal(Expect.notNull(emptyF).length, 0);
				maybeSrv.sendFrame(f"frame-ok:{payload.length}".toBytes());

				// Peer closes cleanly -> recvLine returns null EOF
				string? eofLine = maybeSrv.recvLine(4096, 2000);
				Expect.isNull(eofLine);
				var (r1, r2, fr) = clientTask.join();
				Expect.equalText(Expect.notNull(r1), "ack:hello-line-1");
				Expect.equalText(Expect.notNull(r2), "ack:hello-line-2");
				MemoryRange<u8> frBytes = Expect.notNull(fr);
				Expect.equalText(string.fromBytes(frBytes, frBytes.length), "frame-ok:4");
			} finally {
				maybeSrv?.close();
			}

			// Idle timeout, batched multi-line carryover, maxBytes DoS rejection, and frame header preservation on timeout
			UnixStream idleCli = UnixStream.connect(sockPath);
			try {
				UnixStream? idleSrvOpt = listener.accept(2000);
				try {
					if (idleSrvOpt == null) {
						Expect.fail("expected idle client connection");
						return;
					}
					bool timedOut = false;
					try { idleCli.recvLine(256, 30); } catch (IError e) { timedOut = e.message().contains("timed out"); }
					bool badLf = false;
					try { idleCli.sendLine("bad\\nline"); } catch (InvalidArgumentError e) { badLf = true; }
					Expect.isTrue(timedOut && badLf);
					// Batched single-write multi-line carryover
					idleSrvOpt.writeAll("l1\\nl2\\nl3\\n".toBytes());
					Expect.equalText(Expect.notNull(idleCli.recvLine(64, 500)), "l1");
					Expect.equalText(Expect.notNull(idleCli.recvLine(64, 500)), "l2");
					Expect.equalText(Expect.notNull(idleCli.recvLine(64, 500)), "l3");
					// Mid-payload frame timeout preserves 4-byte length header for retry
					MemoryRange<u8> part1 = MemoryRange.allocate<u8>(6);
					part1[0] = 0; part1[1] = 0; part1[2] = 0; part1[3] = 6;
					part1[4] = 'A'; part1[5] = 'B';
					idleSrvOpt.writeAll(part1);
					bool frTimedOut = false;
					try { idleCli.recvFrame(64, 30); } catch (IError e) { frTimedOut = e.message().contains("timed out"); }
					Expect.isTrue(frTimedOut);
					idleSrvOpt.writeAll("CDEF".toBytes());
					MemoryRange<u8> fullFr = Expect.notNull(idleCli.recvFrame(64, 500));
					Expect.equalText(string.fromBytes(fullFr, fullFr.length), "ABCDEF");
					// maxBytes DoS rejections on recvLine and recvFrame
					idleSrvOpt.writeAll("0123456789ABCDEF\\n".toBytes());
					bool lineOver = false;
					try { idleCli.recvLine(8, 500); } catch (FormatError e) { lineOver = e.message().contains("maxBytes"); }
					Expect.isTrue(lineOver);
					// Drain the oversized line then verify oversized frame rejection
					Expect.equalText(Expect.notNull(idleCli.recvLine(64, 500)), "0123456789ABCDEF");
					idleSrvOpt.sendFrame("0123456789ABCDEF".toBytes());
					bool frameOver = false;
					try { idleCli.recvFrame(8, 500); } catch (FormatError e) { frameOver = e.message().contains("maxBytes"); }
					Expect.isTrue(frameOver);
				} finally {
					idleSrvOpt?.close();
				}
				// Writing to peer-closed socket throws SystemError instead of killing process with SIGPIPE
				bool sawEpipe = false;
				try {
					for (i64 k = 0; k < 4; k += 1) {
						idleCli.writeAll("sigpipe-check".toBytes());
					}
				} catch (SystemError e) {
					sawEpipe = true;
				}
				Expect.isTrue(sawEpipe);
			} finally {
				idleCli.close();
			}
			// Slow-trickling peer terminates promptly near 50ms deadline for both recvLine and recvFrame
			for (i64 mode = 0; mode < 2; mode += 1) {
				UnixStream tCli = UnixStream.connect(sockPath);
				try {
					UnixStream? tSrv = listener.accept(2000);
					if (tSrv == null) { Expect.fail("expected trickle peer"); return; }
					TrickleWorker tw = TrickleWorker(tSrv, mode == 1);
					var twTask = spawn(tw.run);
					i64 t0 = Clock.monotonicNanos();
					bool trickleTimedOut = false;
					try {
						if (mode == 0) { tCli.recvLine(64, 50); } else { tCli.recvFrame(64, 50); }
					} catch (IError e) {
						trickleTimedOut = e.message().contains("timed out");
					}
					i64 elapsedNs = Clock.monotonicNanos() - t0;
					twTask.join();
					Expect.isTrue(trickleTimedOut && elapsedNs < 160000000);
				} finally {
					tCli.close();
				}
			}
			Console.print(true);
		} finally {
			listener.close();
		}
		// Auto-unlink verified after close()
		Console.print(!File.exists(sockPath));
	} finally {
		td.close();
	}
}
""")
        self.assertEqual(lines, ["true", "true", "true"])

        # Static @closes E0141 leak & double-close checks on UnixListener and UnixStream
        self._expect_diag("E0141", 'import Library.Testing.UnixSocket;\nvoid main() { UnixListener l = UnixListener.bind("/tmp/btrc_leak_l.sock"); Console.print(l.path); }\n')
        self._expect_diag("E0141", 'import Library.Testing.UnixSocket;\nvoid main() { UnixListener l = UnixListener.bind("/tmp/btrc_dbl_l.sock"); l.close(); l.close(); }\n')
        self._expect_diag("E0141", 'import Library.Testing.UnixSocket;\nvoid main() { UnixStream s = UnixStream.connect("/tmp/btrc_leak_s.sock"); Console.print(s.isClosed); }\n')
        self._expect_diag("E0141", 'import Library.Testing.UnixSocket;\nvoid main() { UnixStream s = UnixStream.connect("/tmp/btrc_dbl_s.sock"); s.close(); s.close(); }\n')

    def test_qa_suite_bfs_coverage_monkey_and_budgets(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.QASuite;

class CounterModel {
	public string state = "idle";
	public i64 level = 0;
	public CounterModel() {}
}

void main() {
	CounterModel m = CounterModel();
	QASuite suite = QASuite("TransportFSM", "idle", () => {
		m.state = "idle";
		m.level = 0;
	}, QABudget.forRefreshHz(120))
		.addEdge("idle", "play", "playing", () => { m.state = "playing"; m.level = 1; })
		.addEdge("playing", "pause", "paused", () => { m.state = "paused"; m.level = 2; })
		.addEdge("paused", "resume", "playing", () => { m.state = "playing"; m.level = 1; })
		.addEdge("playing", "stop", "idle", () => { m.state = "idle"; m.level = 0; })
		.addEdge("paused", "stop", "idle", () => { m.state = "idle"; m.level = 0; })
		.addInvariant("level_valid", () => m.level >= 0 && m.level <= 2)
		.addJourney("play_pause_resume_stop", ["play", "pause", "resume", "stop"]);

	// 1. BFS shortest path + 100% state & edge coverage proof
	Vector<QAEdge>? sp = suite.shortestPath("idle", "paused");
	Expect.equal(Expect.notNull(sp).length, 2);
	suite.recordFrameSample(4000000, 0, 16000000);
	QACoverageReport rep = suite.verifyFullCoverage();
	Expect.isTrue(rep.passed);
	Expect.equal(rep.totalStates, 3);
	Expect.equal(rep.visitedStates, 3);
	Expect.equal(rep.totalEdges, 5);
	Expect.equal(rep.visitedEdges, 5);
	Expect.near(rep.stateCoveragePct, 100.0, 1e-6);
	Expect.near(rep.edgeCoveragePct, 100.0, 1e-6);
	Expect.isTrue(JSON.asObject(JSON.parse(rep.toJson())) != null);
	Console.print(true);

	// 2. Deterministic xorshift64* seeded monkey reproducibility
	QACoverageReport mk1 = suite.runMonkey(1337, 30);
	QACoverageReport mk2 = suite.runMonkey(1337, 30);
	QACoverageReport mk3 = suite.runMonkey(9001, 30);
	Expect.isTrue(mk1.passed && mk2.passed && mk1.trace.length == 30 && mk2.trace.length == 30);
	bool identical = true;
	bool differs = false;
	for (i64 i = 0; i < 30; i += 1) {
		if (mk1.trace[i] != mk2.trace[i]) {
			identical = false;
		}
		if (mk1.trace[i] != mk3.trace[i]) {
			differs = true;
		}
	}
	Console.print(identical && differs);

	// 3. QABudget enforcement: maxFrameAllocs(0) & 120Hz frame budget (8.33ms)
	suite.recordFrameSample(10000000, 1, 16000000);
	QACoverageReport budgetFail = suite.verifyFullCoverage();
	Expect.isFalse(budgetFail.passed);
	bool sawBudget = false;
	bool sawAlloc = false;
	bool sawHitch = false;
	for v in budgetFail.violations {
		if (v.code == "frame_budget") { sawBudget = true; }
		if (v.code == "frame_allocs") { sawAlloc = true; }
		if (v.code == "hitch_count") { sawHitch = true; }
	}
	Console.print(sawBudget && sawAlloc && sawHitch);

	// 4. Unreachable state & edge detection
	QASuite broken = QASuite("BrokenFSM", "start", () => {})
		.addEdge("start", "go", "mid", () => {})
		.addState("island")
		.addEdge("island", "orphan", "mid", () => {});
	QACoverageReport badRep = broken.verifyFullCoverage();
	Expect.isFalse(badRep.passed);
	Expect.equal(badRep.unreachableStates.length, 1);
	Expect.equal(badRep.unreachableEdges.length, 1);
	Expect.isNull(broken.shortestPath("start", "island"));
	// Self-loops, multi-edges, '->' names, defensive copies, and refreshHz upper bound
	QASuite tricky = QASuite("TrickyFSM", "a->b", () => {})
		.addEdge("a->b", "tick", "a->b", () => {})
		.addEdge("a->b", "c", "end", () => {})
		.addEdge("a->b", "c", "end", () => {})
		.addEdge("a->b", "to_a", "a", () => {})
		.addEdge("a", "b->c", "end", () => {});
	QACoverageReport trickyRep = tricky.verifyFullCoverage();
	Expect.isTrue(trickyRep.passed && trickyRep.totalEdges == 5 && trickyRep.visitedEdges == 5);
	Vector<string> traceCopy = trickyRep.trace;
	traceCopy.clear();
	Expect.greaterThan(trickyRep.trace.length, 0);
	Expect.throws(() => { QABudget(1000000001); });
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_ui_telemetry_and_live_watchdog_with_symbolication(self):
        elf_path = Path(self._tmp.name) / "watchdog_syms.elf"
        elf_path.write_bytes(_make_synthetic_elf64())
        lines = self._run("""import Library.Core.Bytes.Ascii;
import Library.Core.Data.JSON;
import Library.Core.Time.Duration;
import Library.System.Clock;
import Library.System.Env;
import Library.System.File;
import Library.System.Symbols;
import Library.Testing.Expect;
import Library.Testing.QaTables;
import Library.Testing.TestRunner;
import Library.Testing.UITelemetry;
import Library.Testing.UIWatchdog;

void main() {
	// 1. QaTables declarative phases, severities, and 60/120/240Hz presets
	Expect.equal(qaPhaseCount(), 7);
	Expect.equal(qaSeverityCount(), 4);
	Expect.equal(refreshPresetCount(), 3);
	Expect.equalText(qaPhaseName(QaPhase.Reconcile), "reconcile");
	Expect.isTrue(qaPhaseIsRealtimeCritical(QaPhase.Audio) && !qaPhaseIsRealtimeCritical(QaPhase.Layout));
	Expect.equal(refreshPresetFrameBudgetNs(RefreshPreset.Hz120), 8333333);
	Expect.equal(frameBudgetNanosForHz(240), 4166666);
	Expect.throws(() => { frameBudgetNanosForHz(1000000001); });
	Expect.throws(() => { UITelemetry(1000000001); });
	Console.print(true);

	// 2. UITelemetry 2,048-frame ring wrap-around, percentiles, hitches, and BTRC_TELEMETRY_OUT export
	UITelemetry tel = UITelemetry(60);
	Expect.equal(tel.capacity, 2048);
	// Push 2,100 frames (oldest 52 evicted cleanly); totalNs = 1_000_000..10_000_000ns
	for (i64 i = 0; i < 2100; i += 1) {
		i64 ns = ((i % 100) + 1) * 100000;
		tel.recordFrame(ns / 6, ns / 6, ns / 6, ns / 6, ns / 6, ns - (ns / 6) * 5, 0, ns);
	}
	TelemetryStats st = tel.summarize();
	Expect.equal(st.sampleCount, 2048);
	Expect.equal(st.totalFrames, 2100);
	Expect.equal(st.hitchCount, 0);
	Expect.isTrue(st.withinBudget);
	Expect.isTrue(st.p50Ns > 0 && st.p95Ns >= st.p50Ns && st.p99Ns >= st.p95Ns && st.maxNs >= st.p99Ns);

	// Push one hitch frame with allocDelta > 0 -> withinBudget flips false; verify latest property & negative override guard
	tel.recordFrame(1000000, 1000000, 1000000, 20000000, 1000000, 1000000, 3);
	Expect.equal(Expect.notNull(tel.latest).allocDelta, 3);
	Expect.throws(() => { tel.recordFrame(1, 1, 1, 1, 1, 1, 0, -5); });
	TelemetryStats st2 = tel.summarize();
	Expect.equal(st2.hitchCount, 1);
	Expect.equal(st2.maxAllocDelta, 3);
	Expect.isFalse(st2.withinBudget);
	// Large-duration overflow-safe mean & alloc saturation
	UITelemetry bigTel = UITelemetry(60);
	i64 hugeNs = I64_MAX - 10;
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, I64_MAX - 1, hugeNs);
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, 10, hugeNs);
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, 10, hugeNs);
	TelemetryStats bigSt = bigTel.summarize();
	Expect.equal(bigSt.meanNs, hugeNs);
	Expect.equal(bigSt.totalAllocDelta, I64_MAX);

	TestDir td = TestDir.create("tel_");
	try {
		string outPath = td.path("telemetry.json");
		Env.set("BTRC_TELEMETRY", "1");
		Env.set("BTRC_TELEMETRY_OUT", outPath);
		Expect.isTrue(UITelemetry.isEnvEnabled());
		string? wrote = tel.exportToEnvPathIfSet(false);
		Expect.equalText(Expect.notNull(wrote), outPath);
		JSONValue parsed = JSON.parse(File.readText(outPath));
		Expect.isTrue(JSON.asObject(parsed) != null);
		Env.unset("BTRC_TELEMETRY");
		Env.unset("BTRC_TELEMETRY_OUT");
	} finally {
		td.close();
	}
	Console.print(true);

	// 3. Live UIWatchdog 5ms background thread stall detection + BinarySymbols symbolication + clean close()
	MemoryRange<u8> elfBytes = File.readBytes(Runtime.arg(1));
	UIWatchdog wd = UIWatchdog(25, 5);
	try {
		wd.loadSymbolsFromBinary(elfBytes);
		// Beat at address 0x401010 inside exported_fn (0x401000..0x401040)
		wd.beat(42, QaPhase.Layout, 0x401010);
		Clock.sleepMillis(75);
		wd.pause();
		Expect.greaterOrEqual(wd.stallCount, 1);
		Expect.greaterOrEqual(wd.maxStallNanos, 25000000);
		Vector<StallEvent> evs = wd.stallEvents();
		Expect.greaterOrEqual(evs.length, 1);
		StallEvent first = evs[0];
		Expect.equal(first.frameIndex, 42);
		Expect.equal(first.phase, QaPhase.Layout);
		Expect.equalText(first.symbolName, "exported_fn+0x10");
		Expect.isTrue(JSON.asObject(JSON.parse(wd.toJson())) != null);
	} finally {
		wd.close();
	}
	// 4. SymbolResolver alias & nested overlap, stall ring wraparound (>256), and prompt close with large pollIntervalMs
	SymbolResolver sr = SymbolResolver.fromSymbols([
		SymbolEntry("alias_lbl", 0x5000, 0, true),
		SymbolEntry("outer_fn", 0x5000, 64, true),
		SymbolEntry("inner_fn", 0x5010, 16, true)
	]);
	Expect.equalText(Expect.notNull(sr.resolve(0x5000)), "outer_fn");
	Expect.equalText(Expect.notNull(sr.resolve(0x5018)), "inner_fn+0x8");
	Expect.equalText(Expect.notNull(sr.resolve(0x5030)), "outer_fn+0x30");
	i64 tCloseStart = Clock.monotonicNanos();
	UIWatchdog wrapWd = UIWatchdog(10, 500, sr);
	try {
		for (i64 i = 0; i < 270; i += 1) {
			i64 baseNs = i * 100000000;
			wrapWd.beatAt(baseNs, i, QaPhase.Paint, 0x5030);
			Expect.isTrue(wrapWd.pollOnce(baseNs + 20000000));
		}
		wrapWd.pause();
		Vector<StallEvent> wrapped = wrapWd.stallEvents();
		Expect.equal(wrapWd.stallCount, 270);
		Expect.equal(wrapped.length, 256);
		Expect.equal(wrapped[0].frameIndex, 14);
		Expect.equal(wrapped[255].frameIndex, 269);
		Expect.equalText(wrapped[255].symbolName, "outer_fn+0x30");
	} finally {
		wrapWd.close();
	}
	Expect.lessThan(Clock.monotonicNanos() - tCloseStart, 350000000);
	i64 overMs = I64_MAX / NANOS_PER_MILLI + 1;
	Expect.throws(() => { UIWatchdog _o1 = UIWatchdog(overMs, 5); _o1.close(); });
	Expect.throws(() => { UIWatchdog _o2 = UIWatchdog(25, overMs); _o2.close(); });
	Console.print(true);
}
""", args=[str(elf_path)])
        self.assertEqual(lines, ["true"] * 3)

        # Static @closes E0141 leak and double-close checks on UIWatchdog
        self._expect_diag("E0141", "import Library.Testing.UIWatchdog;\nvoid main() { UIWatchdog wd = UIWatchdog(32, 5); Console.print(wd.stallCount); }\n")
        self._expect_diag("E0141", "import Library.Testing.UIWatchdog;\nvoid main() { UIWatchdog wd = UIWatchdog(32, 5); wd.close(); wd.close(); }\n")

    def test_png_diff_visual_assertions_crop2x_and_filmstrip(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Media.Image;
import Library.Testing.Expect;
import Library.Testing.PngDiff;

void main() {
	// Build two 8x8 RGBA8 images and encode through real PNG bytes
	ImageBuffer imgA = ImageBuffer.allocateRGBA8(8, 8);
	ImageBuffer imgB = ImageBuffer.allocateRGBA8(8, 8);
	for (i64 y = 0; y < 8; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			imgA.setPixelRGBA8(x, y, 40, 80, 120, 255);
			imgB.setPixelRGBA8(x, y, 40, 80, 120, 255);
		}
	}
	// Identical PNG round-trip -> 0 changed pixels, matching 64-char SHA-256
	MemoryRange<u8> pngA = PngDiff.encodePng(imgA);
	MemoryRange<u8> pngB0 = PngDiff.encodePng(imgB);
	ImageDiffResult same = PngDiff.comparePng(pngA, pngB0);
	Expect.equal(same.changedPixels, 0);
	Expect.equal(same.totalPixels, 64);
	Expect.near(same.changedFraction, 0.0, 1e-9);
	Expect.equal(same.maxChannelDelta, 0);
	Expect.equal(same.beforeSha256.length, 64);
	Expect.equalText(same.beforeSha256, same.afterSha256);
	PngDiff.assertNoJump(imgA, imgB, 0.0);
	Expect.throws(() => { PngDiff.assertVisualChange(imgA, imgB, 0.01); }, "assertVisualChange");
	Console.print(true);

	// Mutate a 4x4 quadrant (16/64 = 0.25 of pixels) by +100 red
	for (i64 y = 0; y < 4; y += 1) {
		for (i64 x = 0; x < 4; x += 1) {
			imgB.setPixelRGBA8(x, y, 140, 80, 120, 255);
		}
	}
	ImageDiffResult diff = PngDiff.comparePng(pngA, PngDiff.encodePng(imgB));
	Expect.equal(diff.changedPixels, 16);
	Expect.near(diff.changedFraction, 0.25, 1e-6);
	Expect.equal(diff.maxChannelDelta, 100);
	Expect.notEqual(diff.beforeSha256, diff.afterSha256);
	var (mr, mg, mb, ma) = diff.diffImage.getPixelRGBA8(1, 1);
	Expect.isTrue(mr == 255 && mg == 0 && mb == 200 && ma == 255);
	PngDiff.assertVisualChange(imgA, imgB, 0.20);
	Expect.throws(() => { PngDiff.assertNoJump(imgA, imgB, 0.10); }, "assertNoJump");
	// ROI restricted to unchanged bottom-right 4x4 reports 0 changes
	ImageDiffResult roiQuiet = PngDiff.compare(imgA, imgB, DiffRoi(4, 4, 4, 4));
	Expect.equal(roiQuiet.changedPixels, 0);
	// Out-of-bounds ROI rejected cleanly
	Expect.throws(() => { PngDiff.compare(imgA, imgB, DiffRoi(6, 6, 4, 4)); }, "exceeds image bounds");
	Expect.isTrue(JSON.asObject(JSON.parse(diff.toJson())) != null);
	Console.print(true);

	// crop2x nearest-neighbor exact 2x replication + composeFilmstrip PNG contact sheet
	ImageBuffer z = PngDiff.crop2x(imgB, 3, 3, 2, 2);
	Expect.equal(z.width, 4);
	Expect.equal(z.height, 4);
	var (r00, _, _, _) = z.getPixelRGBA8(0, 0);
	var (r11, _, _, _) = z.getPixelRGBA8(1, 1);
	var (r22, _, _, _) = z.getPixelRGBA8(2, 2);
	Expect.isTrue(r00 == 140 && r11 == 140 && r22 == 40);
	ImageBuffer sheet = PngDiff.composeFilmstrip([imgA, imgB, diff.diffImage], ["before", "after", "diff"], 2, 8, 8);
	ImageBuffer decodedSheet = PngDiff.decodePng(PngDiff.encodePng(sheet));
	Expect.equal(decodedSheet.width, sheet.width);
	Expect.equal(decodedSheet.height, sheet.height);
	Expect.greaterThan(decodedSheet.width, 20);
	Expect.greaterThan(decodedSheet.height, 20);
	// Regression guards: dimension mismatch, invalid tolerance, crop2x OOB, tiny thumbW < 8, non-finite meanAbsError
	Expect.throws(() => { PngDiff.compare(imgA, ImageBuffer.allocateRGBA8(4, 4)); }, "mismatch");
	Expect.throws(() => { PngDiff.compare(imgA, imgB, null, -1); }, "channelTolerance");
	Expect.throws(() => { PngDiff.compare(imgA, imgB, null, 256); }, "channelTolerance");
	Expect.throws(() => { PngDiff.crop2x(imgA, 6, 6, 4, 4); }, "out of image bounds");
	ImageBuffer tinySheet = PngDiff.composeFilmstrip([imgA, imgB], ["long-label-text", "x"], 2, 4, 4);
	var (padR, padG, padB, _) = tinySheet.getPixelRGBA8(15, 11);
	Expect.isTrue(padR == 20 && padG == 22 && padB == 26);
	ImageDiffResult infSanitized = ImageDiffResult(0, 4, 0, Math.inf(), "a", "b", imgA);
	Expect.near(infSanitized.meanAbsError, 0.0, 1e-9);
	Expect.isTrue(JSON.asObject(JSON.parse(infSanitized.toJson())) != null);
	Console.print(true);
}
""", deps=("Library.Core", "Library.Media", "Library.Testing"))
        self.assertEqual(lines, ["true"] * 3)

    def test_goals_schema_cross_package_generation_and_cross_target_c11(self):
        # 1. Built-in SampleGoals + cross-package consumer `[[generate]]` reusing `@Library.Testing:tables/goals_schema.btrd`
        consumer_toml = (
            "[[generate]]\n"
            "module = \"ConsumerGoals\"\n"
            "schema = [\"@Library.Testing:tables/goals_schema.btrd\", \"tables/app_goals.btrd\"]\n"
            "template = \"@Library.Testing:tables/goals_emit.btrd\"\n"
        )
        app_goals_btrd = (
            "@row(\"milestone\", id = \"v1\", title = \"Release V1\", order = 1)\n"
            "row V1;\n"
            "@row(\"goal\", id = \"fps_60\", title = \"60fps \\\"pro\\\"\\\\line1\\nline2\", category = \"perf\", metric = \"fps\", comparator = \"gte\", target = 60, unit = \"fps\", verify_cmd = \"btrc-build \\\"test\\\"\\\\run\", milestone = \"v1\", weight = 2)\n"
            "row Fps60;\n"
            "@row(\"goal\", id = \"leaks_zero\", title = \"Zero leaks\", category = \"safety\", metric = \"leaks\", comparator = \"eq\", target = 0, unit = \"count\", verify_cmd = \"btrc-build test\", milestone = \"v1\", weight = 1)\n"
            "row LeaksZero;\n"
        )
        # 1a. Built-in SampleGoals catalog
        sample_lines = self._run(
            """import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.SampleGoals;

void main() {
	Expect.equal(declaredGoalCount(), 6);
	GoalRegistry sampleReg = buildGoalRegistry();
	Expect.equal(sampleReg.goalCount, 6);
	Expect.equal(sampleReg.milestoneCount, 2);
	Expect.isTrue(sampleReg.goalsInCategory("performance").length == 2);
	Expect.isTrue(JSON.asObject(JSON.parse(goalCatalogJson())) != null);

	Map<string, i64> meas = Map<string, i64>();
	meas["frame_p99_ns"] = 12000000;
	meas["max_frame_allocs"] = 0;
	meas["hitch_count"] = 0;
	meas["peak_rss_bytes"] = 64000000;
	meas["edge_coverage_pct"] = 100;
	meas["watchdog_stalls"] = 0;
	GoalReport allOk = evaluateGoalCatalog(meas);
	Expect.isTrue(allOk.allPassed && allOk.passedGoals == 6 && allOk.failedGoals == 0 && allOk.pendingGoals == 0);
	Expect.near(allOk.progressPercent, 100.0, 1e-6);
	Console.print(true);
}
""",
            deps=("Library.Core", "Library.Testing"),
        )
        self.assertEqual(sample_lines, ["true"])

        # 1b. Cross-package consumer `[[generate]]` reusing `@Library.Testing:tables/goals_schema.btrd`
        lines = self._run(
            """import Library.Core.Bytes.Ascii;
import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.Goals;
import ConsumerGoals;

void main() {
	Expect.equal(declaredGoalCount(), 2);
	GoalRegistry appReg = buildGoalRegistry();
	Expect.equal(appReg.goalCount, 2);
	// Verify :escape round-trip for quotes, backslashes, and newlines + defensive copies + weight saturation
	GoalSpec g0 = Expect.notNull(appReg.goal("fps_60"));
	Expect.isTrue(g0.title.contains("\\"pro\\"") && g0.title.contains("\\\\") && g0.title.contains("\\n"));
	Expect.isTrue(g0.verifyCmd.contains("\\"test\\"") && g0.verifyCmd.contains("\\\\"));
	Vector<GoalSpec> goalsCopy = appReg.goals;
	goalsCopy.clear();
	Expect.equal(appReg.goalCount, 2);
	Map<string, i64> appMeas = Map<string, i64>();
	appMeas["fps"] = 120;
	appMeas["leaks"] = 1;
	GoalReport appRep = evaluateGoalCatalog(appMeas);
	Vector<GoalEvaluation> evalCopy = appRep.evaluations;
	evalCopy.clear();
	Expect.equal(appRep.evaluations.length, 2);
	Expect.isFalse(appRep.allPassed);
	Expect.equal(appRep.passedGoals, 1);
	Expect.equal(appRep.failedGoals, 1);
	Expect.near(appRep.progressPercent, 66.666666, 1e-3);
	Expect.isTrue(JSON.asObject(JSON.parse(appRep.toJson())) != null);
	GoalSpec heavy1 = GoalSpec("h1", "H1", "c", "m1", GoalComparator.Equal, 1, "u", "cmd", "v1", I64_MAX - 5);
	GoalSpec heavy2 = GoalSpec("h2", "H2", "c", "m2", GoalComparator.Equal, 1, "u", "cmd", "v1", 100);
	GoalReport satRep = GoalReport([GoalEvaluation(heavy1, GoalStatus.Passed, 1), GoalEvaluation(heavy2, GoalStatus.Passed, 1)]);
	Expect.equal(satRep.totalWeight, I64_MAX);
	Expect.equal(satRep.passedWeight, I64_MAX);
	Console.print(true);
}
""",
            deps=("Library.Core", "Library.Testing"),
            toml=consumer_toml,
            extra_files={"tables/app_goals.btrd": app_goals_btrd},
        )
        self.assertEqual(lines, ["true"])

        # 2. Cross-target C11 -pedantic-errors verification on web (+ live web C11 oracle) and host target
        cross_pkg = self._pkg(
            """import Library.Media.Image;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.PngDiff;
import Library.Testing.ProcessMetrics;
import Library.Testing.QASuite;
import Library.Testing.QaTables;
import Library.Testing.SampleGoals;
import Library.Testing.TestRunner;
import Library.Testing.UITelemetry;
import Library.Testing.UIWatchdog;
import Library.Testing.UnixSocket;

void main() {
	Expect.equal(qaPhaseCount(), 7);
	TestSuite s = TestSuite("Cross").add("ok", () => { Expect.isTrue(true); });
	TestSummary sum = s.run();
	Expect.isTrue(sum.allPassed && sum.passed == 1);
	ProcessSnapshot snap = ProcessMetrics.sample();
	Expect.greaterOrEqual(snap.rssBytes, 0);
	Expect.throws(() => { validateUnixSocketPath(""); });
	UITelemetry tel = UITelemetry(60);
	tel.recordFrame(100, 100, 100, 100, 100, 100, 0);
	Expect.isTrue(tel.summarize().withinBudget);
	UIWatchdog wd = UIWatchdog(10, 5);
	try {
		wd.beatAt(1000, 1, QaPhase.Input, 0);
		Expect.isTrue(wd.pollOnce(20000000));
	} finally {
		wd.close();
	}
	ImageBuffer img = ImageBuffer.allocateRGBA8(2, 2);
	Expect.equal(PngDiff.compare(img, img).changedPixels, 0);
	QASuite qa = QASuite("Mini", "a", () => {}).addEdge("a", "go", "b", () => {});
	Expect.isTrue(qa.verifyFullCoverage().passed);
	Expect.equal(declaredGoalCount(), 6);
	Console.print("cross-c11-ok");
}
""",
            deps=("Library.Core", "Library.Media", "Library.Testing"),
        )
        res_web = build(cross_pkg, Path(self._tmp.name) / "store_web", target="web", jobs=2)
        self.assertEqual(res_web.diagnostics, [], f"target=web failed: {res_web.diagnostics}")
        self.assertTrue(res_web.outputs)
        cc = executable_on_path("cc")
        exe = Path(self._tmp.name) / "testing_web_c11_oracle"
        comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *res_web.outputs, "-o", str(exe)],
                              capture_output=True, text=True)
        self.assertEqual(comp.returncode, 0, comp.stderr)
        oracle = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(oracle.stdout.strip(), "cross-c11-ok")

        # Also verify host target builds & executes cleanly with strict ISO C11
        res_host = build(cross_pkg, Path(self._tmp.name) / "store_host", jobs=2)
        self.assertEqual(res_host.diagnostics, [], f"host build failed: {res_host.diagnostics}")
        host_run = subprocess.run([res_host.executable], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(host_run.stdout.strip(), "cross-c11-ok")

        # Verify no stray build/ directory inside repo stdlib/Testing
        self.assertFalse((ROOT / "stdlib" / "Testing" / "build").exists())


if __name__ == "__main__":
    unittest.main()
