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

    def _run(self, deps: list[str], code: str, cwd: Path | None = None) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"PlatTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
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
	st.update(big.slice(0, 17));
	st.update(big.slice(17, 64));
	st.update(big.slice(81, 63));
	st.update(big.slice(144, 56));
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
import Library.System.Error;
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
	ProcessOutput beforeCwd = Process.run("/bin/pwd");
	ProcessOutput inSub = Process.run("/bin/pwd", null, null, "{sub_real}");
	ProcessOutput afterCwd = Process.run("/bin/pwd");
	Console.print(inSub.isSuccess && inSub.stdout.trim() == "{sub_real}" && beforeCwd.stdout == afterCwd.stdout);

	// 5. Small stdinData piped into cat
	ProcessOutput smallCat = Process.run("/bin/cat", null, null, null, "hello-wireguard-stdin".toBytes());
	Console.print(smallCat.isSuccess && smallCat.stdout == "hello-wireguard-stdin");

	// 6. Large stdinData (>128 KiB) echoed back via cat concurrently without pipe deadlock
	i64 bigLen = 196608;
	MemoryRange<u8> bigIn = MemoryRange.allocate<u8>(bigLen);
	for (i64 i = 0; i < bigLen; i += 1) {{
		bigIn[i] = u8(65 + (i % 26));
	}}
	ProcessOutput bigCat = Process.run("/bin/cat", null, null, null, bigIn);
	Console.print(bigCat.isSuccess && bigCat.stdout.length == bigLen && bigCat.stdout.byteAt(0) == 65 && bigCat.stdout.byteAt(bigLen - 1) == u8(65 + ((bigLen - 1) % 26)));

	// 7. Large stdinData into child that exits immediately (must NOT crash with SIGPIPE!)
	ProcessOutput earlyExit = Process.run("/bin/sh", ["-c", "exit 0"], null, null, bigIn);
	Console.print(earlyExit.isSuccess);

	// 8. timeoutMs succeeds when fast, throws SystemError(TimedOut) when exceeded (even with large unread stdinData!), and rejects < 0
	ProcessOutput fastOk = Process.run("/bin/sh", ["-c", "printf 'fast'"], null, null, null, 2000);
	bool timedOutOk = false;
	try {{
		Process.run("/bin/sleep", ["5"], null, null, null, 80);
	}} catch (SystemError e) {{
		timedOutOk = e.kind == SystemErrorKind.TimedOut;
	}}
	bool bigStdinTimedOutOk = false;
	try {{
		Process.run("/bin/sleep", ["5"], null, null, bigIn, 80);
	}} catch (SystemError e) {{
		bigStdinTimedOutOk = e.kind == SystemErrorKind.TimedOut;
	}}
	// Grandchild holding stdio open in background must be killed promptly with the process group (no 30s hang!)
	bool grandchildTimedOutOk = false;
	try {{
		Process.run("/bin/sh", ["-c", "sleep 30 & sleep 30"], null, null, null, 80);
	}} catch (SystemError e) {{
		grandchildTimedOutOk = e.kind == SystemErrorKind.TimedOut;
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

	// 2. atomicWrite default (mode = null) honors process umask rather than forcing 0o644
	File.writeText("{secret_path}.ref", "ref");
	FileInfo refInfo = File.info("{secret_path}.ref");
	File.atomicWriteText("{secret_path}", "PublicConfig = ok\\n");
	FileInfo pubInfo = File.info("{secret_path}");
	Console.print((pubInfo.mode & 0o777) == (refInfo.mode & 0o777) && File.readText("{secret_path}") == "PublicConfig = ok\\n");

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
import Library.System.AppDirs;
import Library.System.Env;
import Library.System.PlatformTable;

void main() {
	// Apple (macOS / iOS / iPadOS)
	Map<string, string> macEnv = {"HOME": "/Users/alice"};
	Console.print(ApplicationDirectories.configDir("btrvpn", TargetOs.MacOS, macEnv));
	Console.print(ApplicationDirectories.cacheDir("btrvpn", TargetOs.MacOS, macEnv));
	Console.print(ApplicationDirectories.dataDir("btrvpn", TargetOs.MacOS, macEnv));
	Console.print(ApplicationDirectories.stateDir("btrvpn", TargetOs.MacOS, macEnv));

	// Linux default (~/.config, ~/.cache, ~/.local/share, ~/.local/state)
	Map<string, string> linuxDefEnv = {"HOME": "/home/bob"};
	Console.print(ApplicationDirectories.configDir("btrphoto", TargetOs.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.cacheDir("btrphoto", TargetOs.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.dataDir("btrphoto", TargetOs.Linux, linuxDefEnv));
	Console.print(ApplicationDirectories.stateDir("btrphoto", TargetOs.Linux, linuxDefEnv));

	// Linux XDG overrides (absolute honored; relative ignored per XDG spec)
	Map<string, string> xdgEnv = {
		"HOME": "/home/bob",
		"XDG_CONFIG_HOME": "/etc/xdg-user",
		"XDG_CACHE_HOME": "/var/tmp/bob-cache",
		"XDG_DATA_HOME": "relative/ignored",
		"XDG_STATE_HOME": "/var/lib/bob-state"
	};
	Console.print(ApplicationDirectories.configDir("btrphoto", TargetOs.Linux, xdgEnv));
	Console.print(ApplicationDirectories.cacheDir("btrphoto", TargetOs.Linux, xdgEnv));
	Console.print(ApplicationDirectories.dataDir("btrphoto", TargetOs.Linux, xdgEnv));
	Console.print(ApplicationDirectories.stateDir("btrphoto", TargetOs.Linux, xdgEnv));

	// Windows APPDATA / LOCALAPPDATA
	Map<string, string> winEnv = {"APPDATA": "C:\\\\Users\\\\carol\\\\AppData\\\\Roaming", "LOCALAPPDATA": "C:\\\\Users\\\\carol\\\\AppData\\\\Local"};
	Console.print(ApplicationDirectories.configDir("btrvpn", TargetOs.Windows, winEnv));
	Console.print(ApplicationDirectories.cacheDir("btrvpn", TargetOs.Windows, winEnv));
	Console.print(ApplicationDirectories.dataDir("btrvpn", TargetOs.Windows, winEnv));
	Console.print(ApplicationDirectories.stateDir("btrvpn", TargetOs.Windows, winEnv));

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
			ApplicationDirectories.configDir(bad, TargetOs.MacOS, macEnv);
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
            (app / "package.btrd").write_text("package AppDirsCross;\ndependency Library.Core;\ndependency Library.System;\n")
            (app / "Main.btrc").write_text(
                "import Library.System.AppDirs;\n"
                "import Library.System.PlatformTable;\n\n"
                "void main() {\n"
                "\tMap<string, string> env = {\"HOME\": \"/u\", \"APPDATA\": \"C:\\\\App\"};\n"
                "\tConsole.print(ApplicationDirectories.configDir(\"btrvpn\", TargetOs.Windows, env));\n"
                "}\n"
            )
            for tgt in ("windows", "web"):
                with self.subTest(target=tgt):
                    r_sys = build(sys_copy, td / f"store_sys_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                    r_app = build(app, td / f"store_app_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)


if __name__ == "__main__":
    unittest.main()
