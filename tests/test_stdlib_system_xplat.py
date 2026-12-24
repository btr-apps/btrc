"""Comprehensive 7-target verification for `Library.System`, `Library.Interop.Windows`, and `Library.Interop.Web`.

Binds and compiles as strict C11 against each system's own headers, which `tests/real_headers.py` finds. A system whose
headers aren't on this machine is named as NOT TESTED at the end.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_system_xplat.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from tests import native_macos, real_headers  # noqa: E402

SPEC = ROOT / "spec"
STDLIB = ROOT / "stdlib"


class TestLibrarySystemCrossPlatform(unittest.TestCase):
    def test_zero_fallback_modules_remain_in_stdlib_system(self):
        sys_dir = STDLIB / "System"
        fallbacks = [
            str(p.relative_to(ROOT))
            for p in sys_dir.rglob("*")
            if p.is_file() and "fallback" in p.name.lower()
        ]
        self.assertEqual(fallbacks, [], f"Fallback files still present in stdlib/System: {fallbacks}")

    def test_windows_native_system_and_interop_c11_cross_compile(self):
        with tempfile.TemporaryDirectory(prefix="btrc-sys-win-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "System", sys_copy)
            app = td / "WinSysApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WinSysApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Library.Interop.Windows;\n"
            )
            (app / "Main.btrc").write_text("""import Library.Interop.Windows.WideString;
import Library.Interop.Windows.Win32;
import Library.System.AppDirs;
import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.Path;
import Library.System.PlatformTable;
import Library.System.Power;
import Library.System.PowerTypes;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.SignalTable;
import Library.System.Sync;
import Library.System.Terminal;
import Library.System.TerminalTable;
import Library.System.WorkScheduler;

void main() {
	i64 mono = Clock.monotonicNanos();
	i64 wall = Clock.realtimeNanos();
	Clock.sleepMillis(1);
	Clock.waitMillis(1);

	Mutex mu = Mutex();
	CondVar cv = CondVar();
	mu.withLock(() => { cv.wakeAll(); });
	BlockingQueue<i64> bq = BlockingQueue<i64>(4);
	bq.tryPush(7);
	bq.close();
	WorkScheduler ws = WorkScheduler(1, 2);
	try {
		ws.submit(WorkPriority.Visible, () => {});
	} finally {
		ws.close();
	}

	PowerState ps = PowerState.current();
	Env.set("BTRC_WIN_TEST", "1");
	bool hasVar = Env.getBool("BTRC_WIN_TEST", false);
	Env.unset("BTRC_WIN_TEST");
	string host = Env.hostName();
	i64 page = Env.pageSize();
	PlatformInfo plat = Env.platform();
	string cfg = ApplicationDirectories.configDir("btrc", TargetOs.Windows, {"APPDATA": "C:\\\\App"});

	File f = File.create("C:\\\\temp\\\\demo.txt");
	try {
		f.writeAll("hello".toBytes());
		f.sync();
		f.seek(0, SeekFrom.Start);
		f.truncate(5);
		FileInfo fi = f.fileInfo();
		Console.print(fi.size);
	} finally {
		f.close();
	}
	bool ex = File.exists("C:\\\\temp\\\\demo.txt");
	string linked = File.readLink("C:\\\\temp\\\\demo.txt");
	File.atomicWriteText("C:\\\\temp\\\\demo2.txt", "world", 0o600);
	File.rename("C:\\\\temp\\\\demo2.txt", "C:\\\\temp\\\\demo3.txt");
	File.remove("C:\\\\temp\\\\demo3.txt");

	Directory.createAll("C:\\\\temp\\\\sub\\\\leaf");
	Vector<DirEntry> entries = Directory.list("C:\\\\temp");
	string cwd = Directory.current();
	Directory.setCurrent(cwd);
	Directory.remove("C:\\\\temp\\\\sub\\\\leaf");

	MappedFile mf = MappedFile.openReadOnly("C:\\\\temp\\\\demo.txt");
	try {
		MemoryRange<u8> sl = mf.readSlice(0, 0);
		Console.print(sl.length);
	} finally {
		mf.close();
	}

	ProcessSnapshot snap = ProcessMetrics.sample();
	string exe = Process.executablePath();
	string? found = Process.findExecutable("cmd");
	ChildProcess ch = Process.spawn("cmd.exe", ["/c", "exit 0"]);
	try {
		ch.tryWait();
		ch.kill(Signal.SIGTERM);
		ch.wait();
	} finally {
		ch.close();
	}
	ProcessOutput out = Process.run("cmd.exe", ["/c", "echo hi"], {"A": "1"}, null, "in".toBytes(), 1000);

	bool tty = Terminal.isTty();
	Stdio.writeStdout(Terminal.style("ok", SgrStyle.Bold));
	u32 cpus = processorCount();
	PowerSnapshot pws = powerStatus();
	bool pwEq = pws == PowerSnapshot(pws.onAcPower, pws.batteryPercent);
	Console.print(f"{mono}:{wall}:{ps.isSupported}:{hasVar}:{host}:{page}:{plat.target == TargetOs.Windows}:{cfg}:{ex}:{linked}:{entries.length}:{snap.rssBytes}:{exe}:{found != null}:{out.isSuccess}:{tty}:{cpus}:{pwEq}");
}
""")
            with real_headers.system("windows", self) as windows:
                r_sys = build.build(sys_copy, td / "store_sys", target="windows", jobs=2, check_only=True)
                self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                r_app = build.build(app, td / "store_app", target="windows", jobs=2)
                self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
                self.assertTrue(r_app.outputs)

                joined_c = "\n".join(Path(p).read_text() for p in r_app.outputs if "Library.System" in p or "Library.Interop.Windows" in p)
                for api in (
                    "QueryPerformanceCounter",
                    "QueryPerformanceFrequency",
                    "GetSystemTimePreciseAsFileTime",
                    "Sleep",
                    "InitializeSRWLock",
                    "AcquireSRWLockExclusive",
                    "ReleaseSRWLockExclusive",
                    "InitializeConditionVariable",
                    "SleepConditionVariableSRW",
                    "GetSystemPowerStatus",
                    "SystemStatusFlag",
                    "SetLastError",
                    "GetEnvironmentVariableW",
                    "SetEnvironmentVariableW",
                    "GetEnvironmentStringsW",
                    "FreeEnvironmentStringsW",
                    "GetComputerNameW",
                    "GetSystemInfo",
                    "GetModuleFileNameW",
                    "CreateProcessW",
                    "CreateNamedPipeW",
                    "PIPE_REJECT_REMOTE_CLIENTS",
                    "BCryptGenRandom",
                    "InitializeProcThreadAttributeList",
                    "UpdateProcThreadAttribute",
                    "DeleteProcThreadAttributeList",
                    "PROC_THREAD_ATTRIBUTE_HANDLE_LIST",
                    "CreateEventW",
                    "WaitForMultipleObjects",
                    "CREATE_NO_WINDOW",
                    "PROC_THREAD_ATTRIBUTE_JOB_LIST",
                    "TerminateJobObject",
                    "JOB_OBJECT_LIMIT_BREAKAWAY_OK",
                    "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE",
                    "CreateToolhelp32Snapshot",
                    "WAIT_FAILED",
                    "GetOverlappedResult",
                    "CancelIoEx",
                    "FILE_FLAG_OVERLAPPED",
                    "FILE_READ_ATTRIBUTES",
                    "SYNCHRONIZE",
                    "STARTF_USESTDHANDLES",
                    "hStdInput",
                    "hStdOutput",
                    "hStdError",
                    "hProcess",
                    "hThread",
                    "WaitForSingleObject",
                    "GetExitCodeProcess",
                    "TerminateProcess",
                    "CreateFileMappingW",
                    "MapViewOfFile",
                    "UnmapViewOfFile",
                    "btrc__copy_bytes_at__",
                    "btrc__wstr_len_at__",
                    "sizeof(STARTUPINFOEXW)",
                    "sizeof(SECURITY_ATTRIBUTES)",
                    "sizeof(PROCESS_MEMORY_COUNTERS)",
                    "GetProcessMemoryInfo",
                    "GetProcessTimes",
                    "CreateFileW",
                    "SetFilePointerEx",
                    "FILE_FLAG_BACKUP_SEMANTICS",
                    "MoveFileExW",
                    "GetFileAttributesExW",
                    "FindFirstFileW",
                    "FindNextFileW",
                    "FindClose",
                    "GetConsoleMode",
                ):
                    self.assertIn(api, joined_c, f"Expected real Win32 API `{api}` in emitted C")
                for forbidden in ("SetStdHandle", "PeekNamedPipe", "OpenProcess", "SetFilePointer(", "STILL_ACTIVE", "fmemopen", "__BTRC_TRACKED_ENV_KEYS"):
                    self.assertNotIn(forbidden, joined_c, f"Forbidden workaround `{forbidden}` still present in Windows C")

                windows.compile(r_app.outputs, td)

    def test_web_native_system_and_interop_wasm32_and_host_c11_oracle(self):
        with tempfile.TemporaryDirectory(prefix="btrc-sys-web-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "System", sys_copy)
            app = td / "WebSysApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WebSysApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Library.Interop.Web;\n"
            )
            (app / "Main.btrc").write_text("""import Library.Interop.Web.WebPlatform;
import Library.Interop.Web.WebSystem;
import Library.System.AppDirs;
import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.PlatformTable;
import Library.System.Power;
import Library.System.PowerTypes;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Sync;
import Library.System.Terminal;
import Library.System.TerminalTable;
import Library.System.WorkScheduler;

bool isUnsupported(Function<void()> action) {
	try {
		action();
	} catch (SystemError e) {
		return e.kind == SystemErrorKind.Unsupported;
	}
	return false;
}

void main() {
	i64 mono = Clock.monotonicNanos();
	i64 wall = Clock.realtimeNanos();
	Clock.waitMillis(1);
	bool sleepUnsupported = isUnsupported(() => { Clock.sleepMillis(1); });
	bool identityUnsupported = isUnsupported(() => { Process.pid(); }) && isUnsupported(() => { Process.parentPid(); })
		&& isUnsupported(() => { Process.uid(); }) && isUnsupported(() => { Process.effectiveUid(); });
	bool hostNameUnsupported = isUnsupported(() => { Env.hostName(); });
	bool cwdUnsupported = isUnsupported(() => { Directory.current(); });

	WorkScheduler ws = WorkScheduler(2, 2);
	bool singleThread = false;
	try {
		singleThread = ws.workerCount == 0;
		ws.submit(WorkPriority.Visible, () => {});
	} finally {
		ws.close();
	}

	Mutex mu = Mutex();
	CondVar cv = CondVar();
	bool waitUnsupported = false;
	mu.lock();
	try {
		cv.wait(mu);
	} catch (StateError e) {
		waitUnsupported = e.message().contains("unsupported");
	} finally {
		mu.unlock();
	}

	PowerState ps = PowerState.current();
	bool powerHonest = !ps.isSupported && ps.status == BatteryStatus.Unknown;
	bool powerStructEq = WebPowerState(false, 0) == WebPowerState(false, 0) && WebPowerState(false, 0) != WebPowerState(false, null);
	bool batteryOk = batteryPercent(0.0) == 0 && batteryPercent(0.505) == 51 && batteryPercent(1.0) == 100
		&& batteryPercent(Math.nan()) == null && batteryPercent(-0.5) == null && batteryPercent(1.5) == null;

	PlatformInfo plat = Env.platform();
	i64 page = Env.pageSize();
	string? ua = Env.get("USER_AGENT") || Env.get("LANG") || Env.get("HARDWARE_CONCURRENCY");
	bool envSetUnsupported = false;
	try {
		Env.set("BTRC_WEB_KEY", "ok");
	} catch (SystemError e) {
		envSetUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool envBadName = false;
	try {
		Env.set("BAD=KEY", "ok");
	} catch (InvalidArgumentError ignored) {
		envBadName = true;
	}
	Env.unset("BTRC_WEB_KEY");
	string cfg = ApplicationDirectories.configDir("btrc");

	bool fileUnsupported = !File.exists("demo.txt");
	try {
		File f = File.openRead("demo.txt");
		f.close();
		fileUnsupported = false;
	} catch (SystemError e) {
		fileUnsupported = fileUnsupported && e.kind == SystemErrorKind.Unsupported;
	}
	bool dirUnsupported = false;
	try {
		Directory.list("/");
	} catch (SystemError e) {
		dirUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool procUnsupported = false;
	try {
		Process.run("echo");
	} catch (SystemError e) {
		procUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool exeUnsupported = false;
	try {
		Process.executablePath();
	} catch (SystemError e) {
		exeUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool shellWordsOk = ShellWords.quote("a b") == "'a b'";

	bool mmapUnsupported = false;
	try {
		MappedFile mf = MappedFile.openReadOnly("demo.bin");
		mf.close();
	} catch (SystemError e) {
		mmapUnsupported = e.kind == SystemErrorKind.Unsupported;
	}

	ProcessSnapshot snap = ProcessMetrics.sample();
	bool usageUnknown = !snap.hasUsage && snap.toJSON().contains("\\"rss_bytes\\": null");
	bool ttyFalse = !Terminal.isTty();
	string styled = Terminal.style("web", SgrStyle.Bold);
	bool sec = isSecureOrigin("https://btr.dev");
	u32 cores = hardwareConcurrency();
	f64 pnow = performanceNowMillis();
	f64 dnow = dateNowMillis();
	Console.print(f"{mono >= 0}:{wall >= 0}:{singleThread}:{waitUnsupported}:{powerHonest}:{powerStructEq}:{plat.target == TargetOs.Web}:{page == 65536}:{hostNameUnsupported}:{ua == null}:{envSetUnsupported}:{envBadName}:{cfg == \"/config/btrc\"}:{fileUnsupported}:{dirUnsupported}:{procUnsupported}:{exeUnsupported}:{shellWordsOk}:{mmapUnsupported}:{snap.wallNanos >= 0}:{ttyFalse}:{styled.contains(\"web\")}:{sec}:{cores == 0}:{pnow >= 0.0 && dnow >= 0.0}:{sleepUnsupported}:{identityUnsupported}:{cwdUnsupported}:{batteryOk}:{usageUnknown}");
}
""")
            r_sys = build.build(sys_copy, td / "store_sys", target="web", jobs=2, check_only=True)
            self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
            r_app = build.build(app, td / "store_app", target="web", jobs=2)
            self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
            self.assertTrue(r_app.outputs)

            joined_c = "\n".join(Path(p).read_text() for p in r_app.outputs if "Library.Interop.Web" in p or "Library.System" in p)
            for marker in (
                'import_module("Performance"), import_name("now")',
                'import_module("Performance"), import_name("timeOrigin")',
                'import_module("Date"), import_name("now")',
                'import_module("Navigator"), import_name("hardwareConcurrency")',
                'import_module("Navigator"), import_name("userAgent")',
                'import_module("Navigator"), import_name("language")',
                'import_module("BatteryManager"), import_name("charging")',
                'import_module("Storage"), import_name("getItem")',
            ):
                self.assertIn(marker, joined_c, f"Expected W3C WebIDL WASM import `{marker}` in emitted C")
            # What a page keeps in localStorage is not an environment variable.
            env_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith("Library.System.HostEnvBackend.c"))
            self.assertNotIn("Interop__Web", env_c)

            cc = build.executable_on_path("cc")
            exe = td / "web_sys_oracle"
            comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *r_app.outputs, "-o", str(exe)],
                                  capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            out = subprocess.check_output([str(exe)], text=True).strip()
            self.assertEqual(out, ":".join(["true"] * 30))
            with real_headers.system("web", self) as web:
                web.compile(r_app.outputs, td)

    @native_macos.live_macos
    def test_apple_systems_bind_against_the_apple_sdk(self):
        for target in ("macos", "ios", "ipados"):
            with self.subTest(target=target), tempfile.TemporaryDirectory(prefix="btrc-sys-apple-") as raw:
                shutil.copytree(STDLIB / "System", Path(raw) / "System")
                result = build.build(Path(raw) / "System", Path(raw) / "store", target=target, jobs=2, check_only=True)
                self.assertEqual(result.diagnostics, [], result.diagnostics)

    def test_every_binding_of_system_reads_each_systems_own_headers(self):
        """The whole package, also the parts that no program here uses."""
        for target in ("linux", "android", "windows"):
            with (self.subTest(target=target), tempfile.TemporaryDirectory(prefix="btrc-sys-whole-") as raw,
                  real_headers.system(target, self)):
                for name in ("System", "Interop/Windows" if target == "windows" else "Interop/Posix"):
                    copy = Path(raw) / name.replace("/", "")
                    shutil.copytree(STDLIB / name, copy)
                    result = build.build(copy, Path(raw) / "store", target=target, jobs=2, check_only=True)
                    self.assertEqual(result.diagnostics, [], result.diagnostics)

    def test_host_posix_mapped_file_direct_memory_view(self):
        """Verifies live host POSIX `MappedFile` direct memory reads with zero `fmemopen`/`snprintf`."""
        with tempfile.TemporaryDirectory(prefix="btrc-sys-mmap-") as raw:
            td = Path(raw)
            app = td / "MmapLiveApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package MmapLiveApp;\ndependency Library.Core;\ndependency Library.System;\n"
            )
            (app / "Main.btrc").write_text("""import Library.System.{Directory, Error, File, MappedFile, Path};

void main() {
	string dir = Directory.makeTempDir("btrc_mmap_");
	try {
		string dataPath = Path.join(dir, "sample.bin");
		string emptyPath = Path.join(dir, "empty.bin");
		File.writeText(dataPath, "0123456789abcdef");
		File.writeText(emptyPath, "");

		MappedFile mf = MappedFile.openReadOnly(dataPath);
		bool lenOk = false;
		bool byteOk = false;
		bool sliceOk = false;
		bool copyOk = false;
		bool oobOk = false;
		bool negCountOk = false;
		try {
			lenOk = mf.length == 16 && !mf.isClosed;
			byteOk = mf.readByteAt(0) == '0' && mf.readByteAt(10) == 'a' && mf.readByteAt(15) == 'f';
			MemoryRange<u8> sl = mf.readSlice(4, 6);
			sliceOk = string.fromBytes(sl, sl.length) == "456789" && mf.readSlice(16, 0).length == 0;
			MemoryRange<u8> dst = MemoryRange.allocate<u8>(8);
			dst[0] = 'X';
			dst[7] = 'Y';
			mf.copyInto(10, dst, 1, 6);
			MemoryRange<u8> tail = MemoryRange.allocate<u8>(4);
			mf.copyInto(12, tail, 0, null);
			copyOk = string.fromBytes(dst, dst.length) == "XabcdefY" && string.fromBytes(tail, tail.length) == "cdef";
			try {
				mf.readByteAt(16);
			} catch (IndexError ignored) {
				oobOk = true;
			}
			try {
				mf.readSlice(0, -1);
			} catch (InvalidArgumentError ignored) {
				negCountOk = true;
			}
		} finally {
			mf.close();
		}

		MappedFile emptyMf = MappedFile.openReadOnly(emptyPath);
		bool emptyOk = false;
		try {
			emptyOk = emptyMf.length == 0 && emptyMf.readSlice(0, 0).length == 0;
		} finally {
			emptyMf.close();
		}

		bool dirErrOk = false;
		try {
			MappedFile bad = MappedFile.openReadOnly(dir);
			bad.close();
		} catch (SystemError e) {
			dirErrOk = e.kind == SystemErrorKind.IsDirectory;
		}

		Console.print(f"{lenOk}:{byteOk}:{sliceOk}:{copyOk}:{oobOk}:{negCountOk}:{emptyOk}:{dirErrOk}");
	} finally {
		Directory.removeAll(dir);
	}
}
""")
            res = build.build(app, td / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            mmap_files = [
                p for p in (app / "build").rglob("*.c")
                if "MappedFilePosix" in p.name or "RawPosixMmap" in p.name
            ]
            self.assertTrue(mmap_files, "Expected emitted POSIX MappedFile C files under app/build")
            mmap_c = "\n".join(p.read_text() for p in mmap_files)
            self.assertIn("btrc__copy_bytes_at__", mmap_c)
            self.assertNotIn("fmemopen", mmap_c)
            self.assertNotIn("snprintf", mmap_c)
            out = subprocess.check_output([res.executable], text=True, timeout=30).strip()
            self.assertEqual(out, ":".join(["true"] * 8))


if __name__ == "__main__":
    unittest.main()
