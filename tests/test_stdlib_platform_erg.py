"""End-to-end tests for RFC 7693 `Library.Crypto.BLAKE2s` and `Library.System` ergonomics
(`Process.effectiveUid`, `Process.run` with `env`/`cwd`/`stdinData`/`timeoutMs`,
`FileInfo.uid`, `File.atomicWrite` mode, `File.openReadWrite`, and `ApplicationDirectories`).

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_platform_erg.py
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from tests import real_headers  # noqa: E402
from manifests import manifest  # noqa: E402

# The iOS bindings read Apple's headers, which only a Mac has.
HERE = ("ios", "ipados") if sys.platform == "darwin" else ("linux",)


class TestPlatformErgonomicsAndBlake2s(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrc-plat-erg-")
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str, cwd: Path | None = None, no_rings: bool = False) -> list[str]:
        """What a program prints. With `no_rings` it is an error if it leaves objects that keep each other."""
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"PlatTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4, profile="debug" if no_rings else "")
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run(
            [res.executable],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=cwd,
        )
        return proc.stdout.splitlines()

    def test_blake2s_rfc7693_vectors_keyed_streaming_and_errors(self):
        lines = self._run(["Library.Core", "Library.Crypto"], """
import Library.Core.Bytes.Hex;
import Library.Crypto.{BLAKE2s, ConstantTime, Digest, Errors};

void main() {
	// Official RFC 7693 Appendix B / hashlib reference vectors: empty, "abc", custom digest lengths.
	Console.print(BLAKE2s.hashStringHex(""));
	Console.print(BLAKE2s.hashStringHex("abc"));
	Console.print(BLAKE2s.hashStringHex("abc", 16));
	Console.print(BLAKE2s.hashHex("abc".toBytes(), 1));

	// Keyed 32-byte digest (WireGuard MAC/KDF pattern) + keyed empty message + 16-byte MAC.
	MemoryRange<u8> wgKey = MemoryRange.allocate<u8>(32);
	for (i64 i = 0; i < 32; i += 1) {
		wgKey[i] = u8(i);
	}
	Console.print(BLAKE2s.hashKeyedHex(wgKey, "abc".toBytes(), 32));
	Console.print(BLAKE2s.hashKeyedHex(wgKey, "".toBytes(), 32));
	Console.print(BLAKE2s.hashKeyedHex("wireguard-mac-key".toBytes(), "handshake-init".toBytes(), 16));

	// Multi-block (> 64 bytes) one-shot vs byte-by-byte / chunked streaming + IDigest + finishInto + reset.
	MemoryRange<u8> big = MemoryRange.allocate<u8>(200);
	for (i64 i = 0; i < 200; i += 1) {
		big[i] = u8((i * 37 + 13) & 0xFF);
	}
	string bigOneShot = BLAKE2s.hashHex(big, 32);
	Console.print(bigOneShot);

	BLAKE2s st = BLAKE2s(32);
	st.update(big.subrange(0, 17));
	st.update(big.subrange(17, 64));
	st.update(big.subrange(81, 63));
	st.update(big.subrange(144, 56));
	MemoryRange<u8> outBuf = MemoryRange.allocate<u8>(32);
	st.finishInto(outBuf);
	Console.print(Hex.encode(outBuf) == bigOneShot);

	// Reuse after finishInto (automatic reset) through IDigest interface.
	IDigest asDigest = st;
	asDigest.updateString("abc");
	MemoryRange<u8> abcOut = asDigest.finish();
	Console.print(asDigest.digestSize == 32 && asDigest.blockSize == 64 && Hex.encode(abcOut) == BLAKE2s.hashStringHex("abc"));

	// Keyed streaming reuse across two messages.
	BLAKE2s keyed = BLAKE2s(32, wgKey);
	keyed.updateString("a");
	keyed.updateString("bc");
	string k1 = Hex.encode(keyed.finish());
	keyed.updateString("abc");
	string k2 = Hex.encode(keyed.finish());
	Console.print(k1 == k2 && k1 == BLAKE2s.hashKeyedHex(wgKey, "abc".toBytes(), 32));

	// Validation: invalid outLen (0, 33), invalid key (>32), short finishInto buffer.
	bool badLenLo = false;
	bool badLenHi = false;
	bool badKey = false;
	bool badOut = false;
	try { BLAKE2s(0); } catch (InvalidArgumentError e) { badLenLo = true; }
	try { BLAKE2s(33); } catch (InvalidArgumentError e) { badLenHi = true; }
	try { BLAKE2s(32, MemoryRange.allocate<u8>(33)); } catch (InvalidKeyError e) { badKey = true; }
	try { st.finishInto(MemoryRange.allocate<u8>(16)); } catch (InvalidArgumentError e) { badOut = true; }
	Console.print(badLenLo && badLenHi && badKey && badOut);
}
""")
        wg_key = bytes(range(32))
        big = bytes((i * 37 + 13) & 0xFF for i in range(200))
        expected = [
            "69217a3079908094e11121d042354a7c1f55b6482ca1a51e1b250dfd1ed0eef9",
            "508c5e8c327c14e2e1a72ba34eeb452f37458b209ed63a294d999b4c86675982",
            hashlib.blake2s(b"abc", digest_size=16).hexdigest(),
            hashlib.blake2s(b"abc", digest_size=1).hexdigest(),
            hashlib.blake2s(b"abc", key=wg_key, digest_size=32).hexdigest(),
            hashlib.blake2s(b"", key=wg_key, digest_size=32).hexdigest(),
            hashlib.blake2s(b"handshake-init", key=b"wireguard-mac-key", digest_size=16).hexdigest(),
            hashlib.blake2s(big, digest_size=32).hexdigest(),
            "true",
            "true",
            "true",
            "true",
        ]
        self.assertEqual(lines, expected)

    def test_system_process_ergonomics_stdin_env_cwd_timeout_and_euid(self):
        with tempfile.TemporaryDirectory(prefix="btrc-proc-erg-") as work:
            sub = Path(work) / "subwork"
            sub.mkdir()
            sub_real = str(sub.resolve())
            lines = self._run(["Library.Core", "Library.System"], f"""
import Library.System.Process;

void main() {{
	// 1. effectiveUid matches host OS geteuid()
	Console.print(Process.effectiveUid());

	// 2. Default args=null works cleanly
	ProcessOutput trueRes = Process.run("true");
	Console.print(trueRes.isSuccess && trueRes.exitCode == 0);

	// 3. Env map overrides propagate and preserve PATH
	Map<string, string> env = {{"BTRC_ERG_SECRET": "wg-42", "BTRC_ERG_MODE": "strict"}};
	ProcessOutput envRes = Process.run("/bin/sh", ["-c", "printf '%s:%s' \\"$BTRC_ERG_SECRET\\" \\"$BTRC_ERG_MODE\\""], env);
	Console.print(envRes.isSuccess && envRes.stdout == "wg-42:strict");

	// 4. cwd runs child in requested directory without mutating parent cwd
	ProcessOutput beforeCwd = Process.run("pwd");
	ProcessOutput inSub = Process.run("pwd", null, null, "{sub_real}");
	ProcessOutput afterCwd = Process.run("pwd");
	Console.print(inSub.isSuccess && inSub.stdout.trim() == "{sub_real}" && beforeCwd.stdout == afterCwd.stdout);

	// 5. Small stdinData piped into cat
	ProcessOutput smallCat = Process.run("cat", null, null, null, "hello-wireguard-stdin".toBytes());
	Console.print(smallCat.isSuccess && smallCat.stdout == "hello-wireguard-stdin");

	// 6. Large stdinData (>128 KiB) echoed back via cat concurrently without pipe deadlock
	i64 bigLen = 196608;
	MemoryRange<u8> bigIn = MemoryRange.allocate<u8>(bigLen);
	for (i64 i = 0; i < bigLen; i += 1) {{
		bigIn[i] = u8(65 + (i % 26));
	}}
	ProcessOutput bigCat = Process.run("cat", null, null, null, bigIn);
	Console.print(bigCat.isSuccess && bigCat.stdout.length == bigLen && bigCat.stdout.byteAt(0) == 65 && bigCat.stdout.byteAt(bigLen - 1) == u8(65 + ((bigLen - 1) % 26)));

	// 7. Large stdinData into child that exits immediately (must NOT crash with SIGPIPE!)
	ProcessOutput earlyExit = Process.run("/bin/sh", ["-c", "exit 0"], null, null, bigIn);
	Console.print(earlyExit.isSuccess);

	// 8. timeoutMs succeeds when fast, throws PlatformError(TimedOut) when exceeded (even with large unread stdinData!), and rejects < 0
	ProcessOutput fastOk = Process.run("/bin/sh", ["-c", "printf 'fast'"], null, null, null, 2000);
	bool timedOutOk = false;
	try {{
		Process.run("sleep", ["5"], null, null, null, 80);
	}} catch (PlatformError e) {{
		timedOutOk = e.kind == ErrorKind.TimedOut;
	}}
	bool bigStdinTimedOutOk = false;
	try {{
		Process.run("sleep", ["5"], null, null, bigIn, 80);
	}} catch (PlatformError e) {{
		bigStdinTimedOutOk = e.kind == ErrorKind.TimedOut;
	}}
	// Grandchild holding stdio open in background must be killed promptly with the process group (no 30s hang!)
	bool grandchildTimedOutOk = false;
	try {{
		Process.run("/bin/sh", ["-c", "sleep 30 & sleep 30"], null, null, null, 80);
	}} catch (PlatformError e) {{
		grandchildTimedOutOk = e.kind == ErrorKind.TimedOut;
	}}
	bool negRejected = false;
	try {{
		Process.run("true", null, null, null, null, -1);
	}} catch (InvalidArgumentError e) {{
		negRejected = true;
	}}
	Console.print(fastOk.isSuccess && fastOk.stdout == "fast" && timedOutOk && bigStdinTimedOutOk && grandchildTimedOutOk && negRejected);
}}
""")
            self.assertEqual(lines, [str(os.geteuid()), "true", "true", "true", "true", "true", "true", "true"])

    def test_system_file_ergonomics_uid_atomic_mode_and_open_read_write(self):
        with tempfile.TemporaryDirectory(prefix="btrc-file-erg-") as work:
            secret_path = str((Path(work) / "wg0.conf").resolve())
            rw_path = str((Path(work) / "wipe.bin").resolve())
            lines = self._run(["Library.Core", "Library.System"], f"""
import Library.System.File;
import Library.System.Process;

void main() {{
	// 1. atomicWriteText with mode = 0o600 applies strict secret permissions before rename
	File.atomicWriteText("{secret_path}", "PrivateKey = secret\\n", 0o600);
	FileInfo secretInfo = File.info("{secret_path}");
	bool secretModeOk = (secretInfo.mode & 0o777) == 0o600 && secretInfo.uid == Process.uid() && File.readText("{secret_path}") == "PrivateKey = secret\\n";
	Console.print(secretModeOk);

	// 2. Without a mode, atomicWrite keeps the mode of the file it replaces, and a new file follows the umask
	File.writeText("{secret_path}.ref", "ref");
	FileInfo refInfo = File.info("{secret_path}.ref");
	File.atomicWriteText("{secret_path}", "PrivateKey = other\\n");
	File.atomicWriteText("{secret_path}.new", "PublicConfig = ok\\n");
	FileInfo pubInfo = File.info("{secret_path}.new");
	Console.print((pubInfo.mode & 0o777) == (refInfo.mode & 0o777) && File.readText("{secret_path}.new") == "PublicConfig = ok\\n"
		&& (File.info("{secret_path}").mode & 0o777) == 0o600 && File.readText("{secret_path}") == "PrivateKey = other\\n");

	// 3. openReadWrite opens non-truncating O_RDWR for in-place overwrite/wipe
	File.writeText("{rw_path}", "0123456789ABCDEF");
	File rw = File.openReadWrite("{rw_path}");
	try {{
		FileInfo openInfo = rw.fileInfo();
		rw.seek(4, SeekFrom.Start);
		rw.writeAll("ZZZZ".toBytes());
		rw.seek(0, SeekFrom.Start);
		MemoryRange<u8> after = rw.readAll();
		Console.print(openInfo.uid == Process.uid() && openInfo.size == 16 && string.fromBytes(after) == "0123ZZZZ89ABCDEF");
	}} finally {{
		rw.close();
	}}
}}
""")
            self.assertEqual(lines, ["true", "true", "true"])

    def test_app_dirs_cross_platform_live_and_traversal_rejection(self):
        lines = self._run(["Library.Core", "Library.System"], """
import Library.System.ApplicationDirectories;
import Library.System.Env;
import Library.System.TargetOS;

void main() {
	// Apple (macOS / iOS / iPadOS)
	Map<string, string> macEnv = {"HOME": "/Users/alice"};
	Console.print(ApplicationDirectories.configDir("btrvpn", TargetOS.MacOS, macEnv));
	Console.print(ApplicationDirectories.cacheDir("btrvpn", TargetOS.MacOS, macEnv));
	Console.print(ApplicationDirectories.dataDir("btrvpn", TargetOS.MacOS, macEnv));
	Console.print(ApplicationDirectories.stateDir("btrvpn", TargetOS.MacOS, macEnv));

	// Linux default (~/.config, ~/.cache, ~/.local/share, ~/.local/state)
	Map<string, string> linuxDefEnv = {"HOME": "/home/bob"};
	Console.print(ApplicationDirectories.configDir("btrphoto", TargetOS.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.cacheDir("btrphoto", TargetOS.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.dataDir("btrphoto", TargetOS.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.stateDir("btrphoto", TargetOS.Linux, linuxDefEnv));

	// Linux XDG overrides (absolute honored; relative ignored per XDG spec)
	Map<string, string> xdgEnv = {
		"HOME": "/home/bob",
		"XDG_CONFIG_HOME": "/etc/xdg-user",
		"XDG_CACHE_HOME": "/var/tmp/bob-cache",
		"XDG_DATA_HOME": "relative/ignored",
		"XDG_STATE_HOME": "/var/lib/bob-state"
	};
	Console.print(ApplicationDirectories.configDir("btrphoto", TargetOS.Linux, xdgEnv));
	Console.print(ApplicationDirectories.cacheDir("btrphoto", TargetOS.Linux, xdgEnv));
	Console.print(ApplicationDirectories.dataDir("btrphoto", TargetOS.Linux, xdgEnv));
	Console.print(ApplicationDirectories.stateDir("btrphoto", TargetOS.Linux, xdgEnv));

	// Windows APPDATA / LOCALAPPDATA
	Map<string, string> winEnv = {"APPDATA": "C:\\\\Users\\\\carol\\\\AppData\\\\Roaming", "LOCALAPPDATA": "C:\\\\Users\\\\carol\\\\AppData\\\\Local"};
	Console.print(ApplicationDirectories.configDir("btrvpn", TargetOS.Windows, winEnv));
	Console.print(ApplicationDirectories.cacheDir("btrvpn", TargetOS.Windows, winEnv));
	Console.print(ApplicationDirectories.dataDir("btrvpn", TargetOS.Windows, winEnv));
	Console.print(ApplicationDirectories.stateDir("btrvpn", TargetOS.Windows, winEnv));

	// Live host call uses process HOME
	string liveCfg = ApplicationDirectories.configDir("btrvpn");
	string liveHome = Env.getOr("HOME", "");
	Console.print(!liveHome.isEmpty && liveCfg.startsWith(liveHome) && liveCfg.endsWith("/btrvpn"));

	// Invalid / traversal appName rejection
	Vector<string> badNames = ["", ".", "..", "a/b", "a\\\\b", "../escape", "foo..bar", "bad:name"];
	bool allRejected = true;
	for bad in badNames {
		bool threw = false;
		try {
			ApplicationDirectories.configDir(bad, TargetOS.MacOS, macEnv);
		} catch (InvalidArgumentError e) {
			threw = true;
		}
		if (!threw) {
			allRejected = false;
		}
	}
	Console.print(allRejected);
}
""")
        self.assertEqual(lines, [
            "/Users/alice/Library/Application Support/btrvpn",
            "/Users/alice/Library/Caches/btrvpn",
            "/Users/alice/Library/Application Support/btrvpn",
            "/Users/alice/Library/Application Support/btrvpn",
            "/home/bob/.config/btrphoto",
            "/home/bob/.cache/btrphoto",
            "/home/bob/.local/share/btrphoto",
            "/home/bob/.local/state/btrphoto",
            "/etc/xdg-user/btrphoto",
            "/var/tmp/bob-cache/btrphoto",
            "/home/bob/.local/share/btrphoto",
            "/var/lib/bob-state/btrphoto",
            "C:\\Users\\carol\\AppData\\Roaming\\btrvpn",
            "C:\\Users\\carol\\AppData\\Local\\btrvpn",
            "C:\\Users\\carol\\AppData\\Roaming\\btrvpn",
            "C:\\Users\\carol\\AppData\\Local\\btrvpn",
            "true",
            "true",
        ])

    def test_system_cross_target_windows_and_web_check_only(self):
        with tempfile.TemporaryDirectory(prefix="btrc-sys-xtarget-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(ROOT / "stdlib" / "System", sys_copy)
            app = td / "AppDirsCross"
            app.mkdir()
            (app / "btrc.toml").write_text(manifest("AppDirsCross", "Library.Core", "Library.System"))
            (app / "Main.btrc").write_text(
                "import Library.System.ApplicationDirectories;\n"
                "import Library.System.TargetOS;\n\n"
                "void main() {\n"
                "\tMap<string, string> env = {\"HOME\": \"/u\", \"APPDATA\": \"C:\\\\App\"};\n"
                "\tConsole.print(ApplicationDirectories.configDir(\"btrvpn\", TargetOS.Windows, env));\n"
                "}\n"
            )
            for tgt in (*HERE, "windows", "web"):
                with self.subTest(target=tgt):
                    ctx = real_headers.for_target(tgt, self)
                    with ctx:
                        r_sys = build(sys_copy, td / f"store_sys_{tgt}", target=tgt, jobs=2, check_only=True)
                        self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                        r_app = build(app, td / f"store_app_{tgt}", target=tgt, jobs=2, check_only=True)
                        self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)

    def test_process_find_executable_and_executable_path(self):
        with tempfile.TemporaryDirectory(prefix="btrc-exec-path-") as raw:
            td = Path(raw)
            bin_dir = td / "mybin"
            bin_dir.mkdir()
            exec_file = bin_dir / "btrc_custom_tool"
            exec_file.write_text("#!/bin/sh\nexit 0\n")
            os.chmod(exec_file, 0o755)
            nonexec_file = bin_dir / "btrc_nonexec"
            nonexec_file.write_text("data\n")
            os.chmod(nonexec_file, 0o644)
            sub_dir = bin_dir / "btrc_subdir"
            sub_dir.mkdir()
            os.chmod(sub_dir, 0o755)

            pkg = td / "ExecPathApp"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("ExecPathApp", "Library.Core", "Library.System"))
            (pkg / "Main.btrc").write_text(f"""
import Library.System.Env;
import Library.System.File;
import Library.System.Process;

void main() {{
	// 1. findExecutable("sh") locates a real executable on PATH
	string? shPath = Process.findExecutable("sh");
	bool shOk = shPath != null && File.exists(shPath) && File.info(shPath).isFile && (File.info(shPath).mode & 0o111) != 0;
	Console.print(shOk);

	// 2. Direct path lookup checks regular file + executable bit, rejecting dirs, non-exec, empty, NUL, missing
	string? directExec = Process.findExecutable("{exec_file}");
	string? directNonExec = Process.findExecutable("{nonexec_file}");
	string? directDir = Process.findExecutable("{sub_dir}");
	string? missingExe = Process.findExecutable("btrc_definitely_missing_exe_99999");
	string? emptyExe = Process.findExecutable("");
	MemoryRange<u8> nulBytes = MemoryRange.allocate<u8>(4);
	nulBytes[0] = 's';
	nulBytes[1] = 'h';
	nulBytes[2] = 0;
	nulBytes[3] = 'x';
	string? nulExe = Process.findExecutable(string.fromBytes(nulBytes, 4));
	Console.print(directExec == "{exec_file}" && directNonExec == null && directDir == null && missingExe == null && emptyExe == null && nulExe == null);

	// 3. PATH lookup honors custom bin_dir and skips non-executable / directory entries
	string oldPath = Env.getOr("PATH", "/usr/bin:/bin");
	Env.set("PATH", "{bin_dir}:" + oldPath);
	string? foundCustom = Process.findExecutable("btrc_custom_tool");
	string? skippedNonExec = Process.findExecutable("btrc_nonexec");
	string? skippedDir = Process.findExecutable("btrc_subdir");
	Console.print(foundCustom == "{exec_file}" && skippedNonExec == null && skippedDir == null);

	// 4. Process.executablePath() returns the actual compiled test binary path!
	Console.print(Process.executablePath());
}}
""")
            res = build(pkg, self._store, jobs=4)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
            lines = proc.stdout.splitlines()
            self.assertEqual(lines[:3], ["true", "true", "true"])
            self.assertEqual(os.path.realpath(lines[3]), os.path.realpath(res.executable))

    def test_mapped_file_normal_empty_errors_and_closes_e0141(self):
        with tempfile.TemporaryDirectory(prefix="btrc-mmap-") as raw:
            td = Path(raw)
            data_path = td / "payload.bin"
            # Multi-page payload (20 KiB) so non-zero offsets cross page boundaries cleanly
            payload = bytes((i * 73 + 19) & 0xFF for i in range(20480))
            data_path.write_bytes(payload)
            empty_path = td / "empty.bin"
            empty_path.write_bytes(b"")
            missing_path = td / "does_not_exist.bin"
            sub_dir = td / "dir_entry"
            sub_dir.mkdir()

            lines = self._run(["Library.Core", "Library.System"], f"""
import Library.System.MappedFile;

void main() {{
	// 1. Multi-page MappedFile open, length, readSlice, copyInto, readByteAt, bounds, close & post-close guard
	MappedFile mf = MappedFile.openReadOnly("{data_path}");
	bool normalOk = false;
	try {{
		MemoryRange<u8> head = mf.readSlice(0, 16);
		MemoryRange<u8> mid = mf.readSlice(8193, 64);
		MemoryRange<u8> tail = mf.readSlice(20464, 16);
		MemoryRange<u8> emptySlice = mf.readSlice(20480, 0);
		MemoryRange<u8> dst = MemoryRange.allocate<u8>(40);
		mf.copyInto(12287, dst, 4, 32);

		bool bytesMatch = mf.length == 20480 && !mf.isClosed && emptySlice.isEmpty;
		for (i64 i = 0; i < 16; i += 1) {{
			if (head[i] != u8((i * 73 + 19) & 0xFF)) {{ bytesMatch = false; }}
			if (tail[i] != u8(((20464 + i) * 73 + 19) & 0xFF)) {{ bytesMatch = false; }}
		}}
		for (i64 i = 0; i < 64; i += 1) {{
			if (mid[i] != u8(((8193 + i) * 73 + 19) & 0xFF)) {{ bytesMatch = false; }}
		}}
		for (i64 i = 0; i < 32; i += 1) {{
			if (dst[4 + i] != u8(((12287 + i) * 73 + 19) & 0xFF)) {{ bytesMatch = false; }}
		}}
		i64 lastIdx = 20479;
		bool singleByteOk = mf.readByteAt(0) == u8(19) && mf.readByteAt(lastIdx) == u8((lastIdx * 73 + 19) & 0xFF);
		bool oobRejected = false;
		try {{ mf.readSlice(20470, 20); }} catch (IndexError e) {{ oobRejected = true; }}
		bool oobByteRejected = false;
		try {{ mf.readByteAt(20480); }} catch (IndexError e) {{ oobByteRejected = true; }}
		normalOk = bytesMatch && singleByteOk && oobRejected && oobByteRejected;
	}} finally {{
		mf.close();
	}}
	Console.print(normalOk);

	// 2. 0-byte file opens safely without EINVAL from mmap(len=0)
	MappedFile zf = MappedFile.openReadOnly("{empty_path}");
	bool zeroOk = false;
	try {{
		MemoryRange<u8> zs = zf.readSlice(0, 0);
		MemoryRange<u8> zbuf = MemoryRange.allocate<u8>(4);
		zf.copyInto(0, zbuf, 0, 0);
		bool zOob = false;
		try {{ zf.readByteAt(0); }} catch (IndexError e) {{ zOob = true; }}
		zeroOk = zf.length == 0 && !zf.isClosed && zs.isEmpty && zOob;
	}} finally {{
		zf.close();
	}}
	Console.print(zeroOk);

	// 3. Missing file throws NotFound and directory throws IsDirectory
	bool missingOk = false;
	try {{
		MappedFile bad = MappedFile.openReadOnly("{missing_path}");
		bad.close();
	}} catch (PlatformError e) {{
		missingOk = e.kind == ErrorKind.NotFound;
	}}
	bool dirOk = false;
	try {{
		MappedFile badDir = MappedFile.openReadOnly("{sub_dir}");
		badDir.close();
	}} catch (PlatformError e) {{
		dirOk = e.kind == ErrorKind.IsDirectory;
	}}
	Console.print(missingOk && dirOk);
}}
""")
            self.assertEqual(lines, ["true", "true", "true"])

            # 4. @closes E0141 enforcement when a MappedFile is never closed
            leak_pkg = td / "MappedLeakApp"
            leak_pkg.mkdir()
            (leak_pkg / "btrc.toml").write_text(manifest("MappedLeakApp", "Library.Core", "Library.System"))
            (leak_pkg / "Main.btrc").write_text(
                "import Library.System.MappedFile;\n\n"
                f"void main() {{\n\tMappedFile mf = MappedFile.openReadOnly(\"{data_path}\");\n\tConsole.print(mf.length);\n}}\n"
            )
            leak_res = build(leak_pkg, self._store, jobs=2, check_only=True)
            self.assertTrue(any("E0141" in d for d in leak_res.diagnostics), leak_res.diagnostics)

            # 4b. @closes E0141 enforcement on use-after-close
            uac_pkg = td / "MappedUseAfterCloseApp"
            uac_pkg.mkdir()
            (uac_pkg / "btrc.toml").write_text(manifest("MappedUseAfterCloseApp", "Library.Core", "Library.System"))
            (uac_pkg / "Main.btrc").write_text(
                "import Library.System.MappedFile;\n\n"
                f"void main() {{\n\tMappedFile mf = MappedFile.openReadOnly(\"{data_path}\");\n\tmf.close();\n\tConsole.print(mf.readByteAt(0));\n}}\n"
            )
            uac_res = build(uac_pkg, self._store, jobs=2, check_only=True)
            self.assertTrue(any("E0141" in d for d in uac_res.diagnostics), uac_res.diagnostics)

            # 5. Portable MappedFile + Error compile cleanly on Windows and Web targets
            port_pkg = td / "MappedCrossApp"
            port_pkg.mkdir()
            (port_pkg / "btrc.toml").write_text(manifest("MappedCrossApp", "Library.Core", "Library.System"))
            (port_pkg / "Main.btrc").write_text(
                "import Library.System.MappedFile;\n\n"
                "void main() {\n"
                "\ttry {\n"
                "\t\tMappedFile mf = MappedFile.openReadOnly(\"demo.bin\");\n"
                "\t\ttry { Console.print(mf.length); } finally { mf.close(); }\n"
                "\t} catch (PlatformError e) {\n"
                "\t\tConsole.print(e.kind == ErrorKind.Unsupported);\n"
                "\t}\n"
                "}\n"
            )
            for tgt in (*HERE, "windows", "web"):
                with self.subTest(mapped_target=tgt):
                    ctx = real_headers.for_target(tgt, self)
                    with ctx:
                        r = build(port_pkg, td / f"store_mf_{tgt}", target=tgt, jobs=2, check_only=True)
                        self.assertEqual(r.diagnostics, [], r.diagnostics)

    def test_job_queue_drop_blocking_queue_dual_path_and_power_state(self):
        """Regression: a JobQueue in a field ends with its owner, and nothing keeps that,
        BlockingQueue Mutex+CondVar works under backpressure and with a time limit, dual-separator Path handles Windows/UNC,
        and live macOS PowerState.current() returns valid structured telemetry."""
        lines = self._run(
            ["Library.Core", "Library.System"],
            """import Library.Core.Concurrency.{Atomic, JobQueue, Task};
import Library.Core.Time.Clock;
import Library.System.Path;
import Library.System.PowerState;
import Library.System.PowerTypes;
import Library.Core.Concurrency.BlockingQueue;

class JobHolder {
	public JobGroup group;
	public JobQueue<i64> jobs;

	public JobHolder(Atomic<i64> ran, BlockingQueue<i64> done) {
		JobGroup group = JobGroup(2, 4);
		self.group = group;
		self.jobs = JobQueue<i64>(group, 8, (i64 v, RunningJob job) => {
			ran.add(1, MemoryOrder.SequentiallyConsistent);
			done.push(v);
		});
	}
}

class Seen {
	@weak public JobHolder? holder = null;
}

void main() {
	// 1. A JobQueue in a field that nobody closes ends with its owner.
	Seen seen = Seen();
	Atomic<i64> ran = Atomic<i64>(0);
	BlockingQueue<i64> done = BlockingQueue<i64>(4);
	JobHolder? holder = JobHolder(ran, done);
	if (holder != null) {
		seen.holder = holder;
		for (i64 i = 0; i < 4; i += 1) {
			holder.jobs.add(i);
		}
		for (i64 i = 0; i < 4; i += 1) {
			done.pop();
		}
		done.close();
	}
	holder = null;
	Console.print(ran.get(MemoryOrder.Acquire) == 4 && seen.holder == null);

	// 2. Bounded BlockingQueue built on @send Mutex + CondVar: multi-threaded producer/consumer + backpressure.
	BlockingQueue<i64> bq = BlockingQueue<i64>(2);
	bool capOk = bq.tryPush(10) && bq.tryPush(20) && !bq.tryPush(30) && bq.length == 2;
	i64? p1 = bq.tryPop();
	i64? p2 = bq.tryPop();
	VoidTask prod = spawn(() => {
		for (i64 i = 1; i <= 16; i += 1) {
			bq.push(i);
		}
		bq.close();
	});
	i64 total = 0;
	while (true) {
		i64? item = bq.pop();
		if (item == null) {
			break;
		}
		total += item;
	}
	prod.join();
	Console.print(capOk && p1 == 10 && p2 == 20 && total == 136 && bq.isClosed && bq.length == 0);

	// A wait with a limit ends with the time, with an item, or with the queue.
	BlockingQueue<i64> slow = BlockingQueue<i64>();
	i64 asked = Clock.monotonicNanos();
	bool noneCame = slow.popWithin(20000000) == null && Clock.monotonicNanos() - asked >= 20000000 && slow.popWithin(0) == null;
	VoidTask later = spawn(() => {
		Clock.sleepMillis(5);
		slow.push(3);
	});
	i64? three = slow.popWithin(60000000000);
	later.join();
	slow.close();
	Console.print(noneCame && three == 3 && slow.popWithin(60000000000) == null);

	// 3. Windows drives, server shares and both separators, on any system when `PathStyle.Windows` asks for them.
	bool pathOk = Path.isAbsolute("C:\\\\Users\\\\alice", PathStyle.Windows)
		&& Path.isAbsolute("C:/Users/alice", PathStyle.Windows)
		&& Path.isAbsolute("\\\\\\\\srv\\\\share", PathStyle.Windows)
		&& Path.normalize("C:\\\\Users\\\\alice\\\\..\\\\bob\\\\file.txt", PathStyle.Windows) == "C:\\\\Users\\\\bob\\\\file.txt"
		&& Path.normalize("\\\\\\\\srv\\\\share\\\\a\\\\..\\\\b", PathStyle.Windows) == "\\\\\\\\srv\\\\share\\\\b"
		// UNC volume root cannot be popped by '..'
		&& Path.normalize("\\\\\\\\server\\\\share\\\\..\\\\..\\\\evil", PathStyle.Windows) == "\\\\\\\\server\\\\share\\\\evil"
		&& Path.normalize("\\\\\\\\server\\\\share\\\\..\\\\..", PathStyle.Windows) == "\\\\\\\\server\\\\share"
		&& Path.parent("\\\\\\\\server\\\\share", PathStyle.Windows) == "\\\\\\\\server\\\\share"
		&& Path.parent("\\\\\\\\server\\\\share\\\\file.txt", PathStyle.Windows) == "\\\\\\\\server\\\\share"
		&& Path.fileName("\\\\\\\\server\\\\share", PathStyle.Windows) == "\\\\\\\\server\\\\share"
		&& Path.withExtension("\\\\\\\\server\\\\share", "txt", PathStyle.Windows) == "\\\\\\\\server\\\\share"
		&& Path.join("src", "a.c", PathStyle.Windows) == "src\\\\a.c"
		&& Path.join("src", "a/b", PathStyle.Windows) == "src/a/b"
		&& Path.join("C:/src", "a", PathStyle.Windows) == "C:/src/a"
		&& Path.join("src", "a.c", PathStyle.Posix) == "src/a.c"
		&& Path.join("C:\\\\Users\\\\carol", "AppData\\\\Roaming", PathStyle.Windows) == "C:\\\\Users\\\\carol\\\\AppData\\\\Roaming"
		&& Path.fileName("C:\\\\Users\\\\alice\\\\doc.txt", PathStyle.Windows) == "doc.txt"
		&& Path.parent("C:\\\\Users\\\\alice\\\\doc.txt", PathStyle.Windows) == "C:\\\\Users\\\\alice"
		&& Path.parent("C:\\\\doc.txt", PathStyle.Windows) == "C:\\\\"
		&& Path.hasTrailingSeparator("C:\\\\tmp\\\\", PathStyle.Windows)
		&& Path.withExtension("C:\\\\dir\\\\app.old", "exe", PathStyle.Windows) == "C:\\\\dir\\\\app.exe"
		// Case-insensitive drive letters in relativeTo
		&& Path.relativeTo("C:\\\\a\\\\b", "c:\\\\a\\\\c", PathStyle.Windows) == "../b"
		&& Path.relativeTo("C:\\\\", "c:\\\\", PathStyle.Windows) == "."
		&& Path.relativeTo("C:\\\\a\\\\b", "D:\\\\a\\\\c", PathStyle.Windows) == "C:\\\\a\\\\b"
		// UNC vs POSIX and distinct UNC roots in relativeTo
		&& Path.relativeTo("\\\\\\\\srv1\\\\sh\\\\a", "\\\\\\\\srv2\\\\sh\\\\a", PathStyle.Windows) == "\\\\\\\\srv1\\\\sh\\\\a"
		&& Path.relativeTo("\\\\\\\\srv\\\\sh1\\\\a", "\\\\\\\\srv\\\\sh2\\\\a", PathStyle.Windows) == "\\\\\\\\srv\\\\sh1\\\\a"
		&& Path.relativeTo("\\\\\\\\srv\\\\sh\\\\a", "/a", PathStyle.Windows) == "\\\\\\\\srv\\\\sh\\\\a"
		&& Path.relativeTo("\\\\\\\\srv\\\\sh\\\\a\\\\b", "\\\\\\\\SRV\\\\SH\\\\a\\\\c", PathStyle.Windows) == "../b"
		&& Path.relativeTo("\\\\\\\\srv\\\\sh", "\\\\\\\\SRV\\\\SH", PathStyle.Windows) == "."
		// Drive-relative prefix preservation in parent, withExtension, and relativeTo
		&& Path.parent("C:foo", PathStyle.Windows) == "C:."
		&& Path.parent("C:foo.txt", PathStyle.Windows) == "C:."
		&& Path.parent("C:", PathStyle.Windows) == "C:."
		&& Path.parent("C:dir\\\\foo.txt", PathStyle.Windows) == "C:dir"
		&& Path.withExtension("C:foo.txt", "md", PathStyle.Windows) == "C:foo.md"
		&& Path.withExtension("C:dir\\\\foo.txt", "md", PathStyle.Windows) == "C:dir\\\\foo.md"
		&& Path.relativeTo("C:a", "c:b", PathStyle.Windows) == "../a"
		&& Path.relativeTo("C:", "c:.", PathStyle.Windows) == "."
		&& Path.relativeTo("C:a", "C:\\\\a", PathStyle.Windows) == "C:a"
		&& Path.relativeTo("C:a", "D:a", PathStyle.Windows) == "C:a"
		// `/` starts a server share too, and only Windows reads a backslash or a drive that way
		&& Path.normalize("//srv/share/a/../b", PathStyle.Windows) == "\\\\\\\\srv\\\\share\\\\b"
		&& Path.normalize("//srv/share/a/../b", PathStyle.Posix) == "/srv/share/b"
		&& Path.parent("C:\\\\x", PathStyle.Posix) == "." && Path.fileName("a/C:\\\\x", PathStyle.Posix) == "C:\\\\x"
		&& !Path.isAbsolute("C:/x", PathStyle.Posix) && !Path.isAbsolute("\\\\x", PathStyle.Posix)
		&& !Path.isSafeRelative("a\\\\b")
		&& !Path.isSafeRelative("C:\\\\foo");
	Console.print(pathOk);

	// 4. Repeated autorelease-free PowerState.current() queries + shared BatteryStatus enum.
	bool powerOk = true;
	for (i64 i = 0; i < 16; i += 1) {
		PowerState ps = PowerState.current();
		u8? pct = ps.percent;
		bool pctValid = pct == null || pct <= 100;
		bool statusValid = ps.status == BatteryStatus.Unknown
			|| ps.status == BatteryStatus.Charging
			|| ps.status == BatteryStatus.Discharging
			|| ps.status == BatteryStatus.Full
			|| ps.status == BatteryStatus.NotPresent;
		if (!pctValid || !statusValid) {
			powerOk = false;
		}
	}
	Console.print(powerOk);
}
""", no_rings=True,
        )
        self.assertEqual(lines, ["true", "true", "true", "true", "true"])


if __name__ == "__main__":
    unittest.main()
