"""Passwords and tokens in the store of each system.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest test_system_secrets

The program `tests/secrets` writes and reads secrets of an app with a random name, and removes them. It never does so in the Keychain or the
wallet of the person whose computer this is: Apple's part runs in the iOS simulator and with a keychain in a file of its own, and Linux' part on a
bus and in a home of its own.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from btrc.build import build
from test_build import ROOT
from test_net_limits import LimitsTestCase
from test_system_dbus import private_bus
from tests import devices, native_sdks, real_headers

import secret_service

PACKAGE = ROOT / "stdlib/System/Secrets"
PROGRAM = Path(__file__).parent / "secrets"
# How many checks the program has.
CHECKS = 70

# Entries in memory, of which the one after `left` others fails, as if the program had been stopped there.
PROBE = """import Library.Core.Text.SecretText;
import Library.System.Secrets.SecretParts;

class Stopped extends Error {
	Stopped() {
		super("stopped");
	}
}

class Entries implements ISecretEntries {
	Map<string, MemoryRange<u8>> kept = {};
	i64 left = -1;
	i64 longest = 0;

	private void step() {
		if (self.left == 0) {
			throw Stopped();
		}
		self.left -= 1;
	}

	public MemoryRange<u8>? read(string key) {
		return self.kept[key]?.clone();
	}

	public void write(string key, MemoryRange<u8> bytes) {
		self.step();
		self.longest = Math.max(self.longest, bytes.length);
		self.kept[key] = bytes.clone();
	}

	public bool remove(string key) {
		if (!self.kept.has(key)) {
			return false;
		}
		self.step();
		self.kept.remove(key);
		return true;
	}
}

const i64 ENTRY = 40;
const i64 MOST = 200;

SecretText? textOf(i64 length, string letter) {
	return length < 0 ? null : SecretText(letter.repeat(length).toBytes());
}

bool same(SecretText? a, SecretText? b) {
	return a == null || b == null ? a == null && b == null : a == b;
}

/// Writes or removes, and is stopped before the step with this number. Returns whether it went to its end.
bool cut(Entries entries, SecretText? next, i64 steps) {
	entries.left = steps;
	try {
		if (next == null) {
			SecretParts(entries, ENTRY, MOST).remove("k");
		} else {
			SecretParts(entries, ENTRY, MOST).write("k", next.bytes);
		}
		return true;
	} catch (Stopped e) {
		return false;
	} finally {
		entries.left = -1;
	}
}

/// How many entries a secret of this length has.
i64 entriesOf(i64 length) {
	return length < 0 ? 0 : (length < ENTRY ? 1 : 1 + (length + 23) / 24);
}

public void probe() {
	i64 stops = 0;
	i64 longest = 0;
	Vector<i64> lengths = [-1, 0, 5, 39, 40, 48, 49, 100, 200];
	for before in lengths {
		for after in lengths {
			for afterwards in lengths {
				bool isOver = false;
				for (i64 steps = 0; !isOver; steps += 1) {
					Entries entries = Entries();
					SecretParts parts = SecretParts(entries, ENTRY, MOST);
					SecretText? first = textOf(before, "a");
					SecretText? second = textOf(after, "b");
					SecretText? third = textOf(afterwards, "c");
					cut(entries, first, -1);
					isOver = cut(entries, second, steps);
					SecretText? now = parts.read("k");
					if (!same(now, second) && (isOver || !same(now, first))) {
						Console.print(f"FAILED {before} to {after}, stopped at {steps}");
					}
					cut(entries, third, -1);
					if (!same(parts.read("k"), third) || entries.kept.length != entriesOf(afterwards)) {
						Console.print(f"FAILED {before} to {after}, stopped at {steps}, then {afterwards}: {entries.kept.length} entries");
					}
					longest = Math.max(longest, entries.longest);
					stops += 1;
				}
			}
		}
	}
	Console.print(f"{stops} stops, {longest} bytes at most");
	damaged();
}

/// A part that is missing, cut off, or from another write is an error, never a shorter or mixed text.
void damaged() {
	Vector<string> ways = ["missing", "shorter", "of another write", "head"];
	for way in ways {
		Entries entries = Entries();
		SecretParts parts = SecretParts(entries, ENTRY, MOST);
		parts.write("k", "a".repeat(100).toBytes());
		MemoryRange<u8> part = entries.read("k#1.1") || MemoryRange.allocate<u8>(0);
		switch (way) {
			case "missing":
				entries.remove("k#1.1");
				break;
			case "shorter":
				entries.write("k#1.1", part.sliceTo(part.length - 1));
				break;
			case "head":
				entries.write("k", part.sliceTo(20));
				break;
			default:
				part[3] = part[3] ^ 1;
				entries.write("k#1.1", part);
		}
		try {
			Console.print(f"{way}: {parts.read("k") == null}");
		} catch (FormatError e) {
			Console.print(f"{way}: {e.message()}");
		}
	}
}
"""
DAMAGED = "a part of the secret is missing in the store: write it again, or remove it"


class TestSecrets(LimitsTestCase):
    maxDiff = None

    def test_a_program_that_is_stopped_leaves_the_old_or_the_new_secret(self) -> None:
        """It's stopped before each step of a write and of a removal, with short and long secrets, and the next write leaves nothing behind."""
        copy = Path(shutil.copytree(PACKAGE, self.tmp / "Secrets", ignore=shutil.ignore_patterns("build")))
        (copy / "Probe.btrc").write_text(PROBE)
        program = self.build("Parts", "import Library.System.Secrets.Probe;\n\nvoid main() {\n\tprobe();\n}\n", {"Library.System.Secrets": copy}, uses="Core")
        done = subprocess.run([program], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.stderr, "")
        lines = done.stdout.splitlines()
        self.assertRegex(lines[0], r"^\d{4} stops, 40 bytes at most$")
        self.assertEqual(lines[1:], [f"{way}: {DAMAGED}" for way in ("missing", "shorter", "of another write", "head")])

    def check(self, name: str) -> None:
        if why := devices.device(name).missing():
            real_headers.not_tested(f"{self.id()}: no {name} here: {why}")
            return
        done = devices.run_on(name, PROGRAM, timeout=600)
        self.assertEqual((done.output.splitlines(), done.exit), ([f"{CHECKS} passed"], 0))

    def test_on_an_iphone(self) -> None:
        self.check("iphone")

    def test_on_android(self) -> None:
        self.check("android")

    def test_on_the_oldest_android(self) -> None:
        self.check("android-10")

    def test_on_windows(self) -> None:
        """In Wine, or in the session of the person who has signed in to a Windows guest. If that session keeps entries only until its end, the
        program says that there is no store, and a copy of it that wants no more than that has to pass everything."""
        if not real_headers.REAL_WINDOWS:
            # Wine keeps an entry as a key of its registry, whose name has at most 255 characters with the app's name and the part's number.
            program = self.copied(PROGRAM, "for-wine")
            source = (program / "Main.btrc").read_text()
            self.assertEqual(source.count('"n".repeat(255)'), 1)
            (program / "Main.btrc").write_text(source.replace('"n".repeat(255)', '"n".repeat(200)'))
            self.assertIn(self.windows("wine", program), ([f"{CHECKS} passed"], []))
            return
        said = self.windows("windows", self.copied(PROGRAM, "for-windows"))
        if said and said != [f"{CHECKS} passed"]:
            self.assertEqual(said, ["FAILED Secrets.write: this session of Windows keeps no secrets after its end (code 1312)"])
            real_headers.not_tested(f"{self.id()}: secrets on Windows 11 after the person has signed out, which this guest keeps none for")
            package = self.copied(PACKAGE, "ForSession")
            source = (package / "SecretsWindows.btrc").read_text()
            self.assertEqual(source.count("CRED_PERSIST_LOCAL_MACHINE()"), 2)
            (package / "SecretsWindows.btrc").write_text(source.replace("CRED_PERSIST_LOCAL_MACHINE()", "CRED_PERSIST_SESSION()"))
            facts = (package / "btrc.toml").read_text()
            (package / "btrc.toml").write_text(facts.replace('"CRED_PERSIST_LOCAL_MACHINE"', '"CRED_PERSIST_SESSION"'))
            program = self.copied(PROGRAM, "program")
            facts = (program / "btrc.toml").read_text().replace(', "Library.System.Secrets"]', "]")
            (program / "btrc.toml").write_text(f'{facts}\n[dependencies]\n"Library.System.Secrets" = {{ path = "{package}" }}\n')
            said = self.windows("windows-session", program)
        self.assertIn(said, ([f"{CHECKS} passed"], []))

    def copied(self, package: Path, name: str) -> Path:
        """A copy without what earlier builds have left."""
        return Path(shutil.copytree(package, self.tmp / name, ignore=shutil.ignore_patterns("build")))

    def windows(self, name: str, package: Path) -> list[str]:
        """What the program prints on Windows, or nothing if this machine can't run it."""
        folder = self.tmp / name
        folder.mkdir()
        with real_headers.system("windows", self, "x86_64") as sdk:
            with mock.patch.dict(os.environ, {"BTRC_CC": str(native_sdks._script(folder / "cc", sdk.compiler))}):
                result = build(package, self.tmp / "store-windows", target="windows", processor="x86_64", jobs=4)
            self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
            sources = result.outputs or sorted(map(str, (package / "build/windows-x86_64").rglob("*.c")))
            program = sdk.link([*sources, "-ladvapi32", "-lws2_32"], folder, "secrets.exe")
        done = real_headers.run_windows(self, program, folder, 900)
        self.assertEqual(done.returncode if done else 0, 0, done and done.stderr)
        return done.stdout.splitlines() if done else []

    def test_a_session_over_the_network_on_windows(self) -> None:
        """Windows gives it no Credential Manager. The program hears so, and keeps nothing in another place."""
        if why := devices.device("windows").missing():
            real_headers.not_tested(f"{self.id()}: no windows here: {why}")
            self.skipTest(why)
        self.assertEqual(devices.run_on("windows", PROGRAM, ["isAvailable"]).output.strip(), "false")
        self.assertRegex(devices.run_on("windows", PROGRAM, ["keep", f"btrc-test-{secrets.token_hex(8)}", "01ff"]).output.strip(),
                         r"^FAILED Secrets.write: this session of Windows keeps no secrets after its end")


@unittest.skipUnless(sys.platform == "darwin", "the Keychain is Apple's own")
class TestKeychain(LimitsTestCase):
    """The program on macOS, in a keychain that the test makes in its folder. The copy of the package that it uses names that keychain in every call, and
    no part of it can read or write the person's Library or bring up a window."""

    maxDiff = None

    def alone(self, *command: str, stdin: bytes = b"") -> subprocess.CompletedProcess:
        library = Path.home() / "Library"
        rules = f"""(version 1) (allow default) (deny file-write* (subpath "{library}") (subpath "/Library"))
            (deny file-read* (subpath "{library}/Keychains")) (deny mach-lookup (global-name "com.apple.securityd.xpc"))"""
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "LC_ALL": "C.UTF-8"}
        return subprocess.run(["/usr/bin/sandbox-exec", "-p", rules, *command], input=stdin, env=env, capture_output=True, timeout=300)

    def package(self, keychain: Path) -> Path:
        """A copy of the package whose calls name `keychain`."""
        package = Path(shutil.copytree(PACKAGE, self.tmp / "Named", ignore=shutil.ignore_patterns("build")))
        for file, changes in (("SecretsApple.btrc", (
            ("/// What the entry of a secret is found by.\n", f"""KeychainRef named() {{
	SecKeychainSetUserInteractionAllowed(false);
	return made(SecKeychainOpen("{keychain}"));
}}

/// What the entry of a secret is found by.
"""),
            ("kSecAttrAccount());\n", "kSecAttrAccount());\n\tNSMutableDictionary_setObject_forKey(entry, made(NSArray_arrayWithObject(named())), kSecMatchSearchList());\n"),
            ("\tfill(entry, data);\n\ttry {\n\t\tSecItemAdd", "\tfill(entry, data);\n\tNSMutableDictionary_setObject_forKey(entry, named(), kSecUseKeychain());\n\ttry {\n\t\tSecItemAdd"),
        )), ("btrc.toml", (
            ('"Security/SecItem.h",', '"Security/SecItem.h", "Security/SecKeychain.h", "Foundation/NSArray.h",'),
            ('"SecItemAdd", "SecItemCopyMatching",', '"SecKeychainOpen", "SecKeychainSetUserInteractionAllowed", "kSecUseKeychain", "kSecMatchSearchList", '
             '"NSArray.arrayWithObject:", "SecItemAdd", "SecItemCopyMatching",'),
            ('KeychainRef = { types = ["CFTypeRef", "id"]', 'KeychainRef = { types = ["CFTypeRef", "id", "SecKeychainRef"]'),
            ("[native.bindings.overrides]\nSecItemAdd", '[native.bindings.overrides]\nSecKeychainOpen = { parameters = { keychain = "out" } }\nSecItemAdd'),
        ))):
            text = (package / file).read_text()
            for old, new in changes:
                self.assertEqual(text.count(old), 1, old)
                text = text.replace(old, new)
            (package / file).write_text(text)
        return package

    def keychain(self, does: str, file: Path, stdin: bytes = b"") -> None:
        done = self.alone(sys.executable, "-B", str(Path(__file__).with_name("keychain_file.py")), does, str(file), stdin=stdin)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, b"0"), done.stderr)

    def test_a_keychain_of_its_own(self) -> None:
        """All checks. Then a secret is there in the next run, isn't in the file as plain text, and can't be read once the keychain is locked."""
        keychain = self.tmp / "test.keychain"
        self.keychain("make", keychain, secrets.token_hex(16).encode())
        program = Path(shutil.copytree(PROGRAM, self.tmp / "program", ignore=shutil.ignore_patterns("build")))
        facts = (program / "btrc.toml").read_text().replace(', "Library.System.Secrets"]', "]")
        (program / "btrc.toml").write_text(f'{facts}\n[dependencies]\n"Library.System.Secrets" = {{ path = "{self.package(keychain)}" }}\n')
        result = build(program, self.tmp / "store", jobs=4)
        self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))

        def says(*words: str) -> str:
            done = self.alone(result.executable, *words)
            self.assertEqual((done.stderr, done.returncode), (b"", 0))
            return done.stdout.decode().strip()

        self.assertEqual(says(), f"{CHECKS} passed")
        secret, app = secrets.token_bytes(3000), f"btrc-test-{secrets.token_hex(8)}"
        self.assertEqual((says("isAvailable"), says("keep", app, secret.hex()), says("show", app)), ("true", "", secret.hex()))
        kept = keychain.read_bytes()
        self.assertEqual((app.encode() in kept, secret[:32] in kept), (True, False))
        self.keychain("lock", keychain)
        self.assertEqual(says("show", app), "FAILED Secrets.read: the Keychain is locked, or the person has refused (code -25293)")
        self.assertEqual(keychain.read_bytes(), kept)


@unittest.skipUnless(sys.platform == "linux", "the Secret Service is Linux' own")
class TestSecretService(LimitsTestCase):
    """Each test has a bus and a home of its own, so that no program of the person is asked for anything."""

    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if not shutil.which("dbus-daemon"):
            real_headers.not_tested("the secrets of Linux: there is no dbus-daemon here")
            raise unittest.SkipTest("no dbus-daemon")
        result = build(PROGRAM, cls.tmp / "store", jobs=4)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        cls.program = result.executable

    def setUp(self) -> None:
        self.new_home()

    def new_home(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="", dir=self.tmp))  # the path of a socket has at most 107 bytes
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.home), "LC_ALL": "C.UTF-8"}

    def start_bus(self) -> None:
        _, self.env["DBUS_SESSION_BUS_ADDRESS"] = private_bus(self, self.home)

    def store(self, *command: str, stdin: int | None = None, ready: str = "ready") -> subprocess.Popen:
        """Starts a store, and returns it when it has said that it's ready."""
        store = subprocess.Popen(command, env=self.env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(store.stdout.close)
        self.addCleanup(store.wait, 20)
        self.addCleanup(store.kill)
        self.assertEqual(store.stdout.readline().strip(), ready)
        return store

    def played(self, way: str) -> subprocess.Popen:
        return self.store(sys.executable, "-B", secret_service.__file__, way)

    def says(self, *words: str) -> str:
        done = subprocess.run([self.program, *words], env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual((done.stderr, done.returncode), ("", 0), done.stdout)
        return done.stdout.strip()

    def test_where_there_is_no_store(self) -> None:
        self.assertEqual(self.says("isAvailable"), "false")
        self.assertRegex(self.says("show", "nobody"), r"^FAILED Secrets.read.*there is no desktop with a store for secrets")
        self.start_bus()
        self.assertEqual(self.says("isAvailable"), "false")
        self.assertRegex(self.says("keep", "nobody", "00"), r"^FAILED Secrets.write.*the desktop has no store for secrets$")

    def test_with_a_store_that_the_test_plays(self) -> None:
        self.start_bus()
        store = self.played("open")
        self.assertEqual(self.says("isAvailable"), "true")
        secret = secret_service.SECRET.hex()
        self.assertEqual([self.says(*words) for words in (("keep", "a", secret), ("show", "a"), ("show", "b"), ("forget", "a"), ("show", "a"))],
                         ["", secret, "null", "true", "null"])
        self.assertEqual(self.says(), f"{CHECKS} passed")
        store.kill()
        self.assertEqual(set(store.stdout.read().split("\n")), {"SearchItems", "OpenSession", "ReadAlias", "Unlock", "CreateItem", "GetSecret", "SetSecret", "Delete", ""})

    def test_a_store_that_asks_the_person(self) -> None:
        """Its answer comes after more than a second, so that the wait goes on after the first look at the store."""
        denied = r"^FAILED Secrets.write.*the person hasn't unlocked the store$"
        for way, wanted in {
            "locked": ["", "01ff", "Unlock Prompt ReadAlias"], "refused": [denied, "null", "Unlock Prompt"], "empty": ["", "01ff", "CreateCollection Prompt"],
            "leaves": [r"^FAILED Secrets.write.*the store has ended while it asked the person$", r"^FAILED Secrets.read.*the desktop has no store", "Prompt"],
        }.items():
            with self.subTest(way=way):
                self.new_home()
                self.start_bus()
                store = self.played(way)
                self.assertRegex(self.says("keep", "a", "01ff"), wanted[0] or "^$")
                self.assertRegex(self.says("show", "a"), wanted[1])
                store.kill()
                self.assertLessEqual(set(wanted[2].split()), set(store.stdout.read().split()))

    def test_a_store_that_gives_something_else(self) -> None:
        """An entry that another program replaces all the time is found again, and a wrong text or a weak key is an error."""
        for way, kept, shown in (("replaced", "^$", "^01ff$"), ("damaged", "^$", r"^FAILED .*a secret that can't be decrypted$"),
                                 *((f"weak={key}", r"^FAILED .*a key that can't be one$", "^null$") for key in (0, 1, -1))):
            with self.subTest(way=way):
                self.new_home()
                self.start_bus()
                self.played(way)
                self.assertRegex(self.says("keep", "a", "01ff"), kept)
                self.assertRegex(self.says("show", "a"), shown)

    def kept_twice(self, start: Callable[[int], subprocess.Popen], pattern: str) -> None:
        """All checks with a store that `start` starts, and a secret that is there again when the store has started again. No file with this pattern has it
        as plain text."""
        secret = secrets.token_hex(3000)
        for turn in range(2):
            store = start(turn)
            self.addCleanup(store.wait, 20)
            self.addCleanup(store.kill)
            ends = time.monotonic() + 300  # it writes its files to the disk first, and a disk that is busy takes a minute for that
            while self.says("isAvailable") != "true":
                self.assertLess(time.monotonic(), ends, (self.home / f"log{turn}").read_text())
                time.sleep(0.2)
            if turn == 0:
                self.assertEqual(self.says(), f"{CHECKS} passed")
                self.assertEqual(self.says("keep", "a", secret), "")
                while not any(path.stat().st_size > len(secret) // 2 for path in self.home.rglob(pattern)):  # KDE's writes some seconds later
                    self.assertLess(time.monotonic(), ends, "the store hasn't written its file")
                    time.sleep(0.2)
            self.assertEqual(self.says("show", "a"), secret)
            store.terminate()
            store.wait(20)
        for path in self.home.rglob(pattern):
            self.assertNotIn(bytes.fromhex(secret)[:32], path.read_bytes())

    def test_with_the_store_of_gnome(self) -> None:
        """GNOME Keyring writes its files in the home of the test."""
        keyring = os.environ.get("BTRC_KEYRING")
        if not keyring:
            real_headers.not_tested("the store of GNOME: BTRC_KEYRING doesn't name it")
            self.skipTest("no GNOME Keyring")
        self.start_bus()
        password = secrets.token_hex(16)

        def start(turn: int) -> subprocess.Popen:
            with (self.home / f"log{turn}").open("w") as log:
                store = subprocess.Popen([keyring, "--foreground", "--unlock", "--components=secrets"], env=self.env, stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=log, text=True)
            store.stdin.write(password)
            store.stdin.close()
            return store

        self.kept_twice(start, "*.keyring")

    def test_with_the_store_of_kde(self) -> None:
        """KDE's ksecretd gets the key of its wallet in the way that the sign-in gives it one, so it asks nobody. Its windows would be drawn nowhere."""
        program = shutil.which("ksecretd")
        if not program:
            real_headers.not_tested("the store of KDE: there is no ksecretd here")
            self.skipTest("no ksecretd")
        self.start_bus()
        (self.home / ".config").mkdir()
        (self.home / ".config/kwalletrc").write_text("[Wallet]\nFirst Use=false\nPrompt on Open=false\n\n[org.freedesktop.secrets]\napiEnabled=true\n")
        key = secrets.token_bytes(56)

        def start(turn: int) -> subprocess.Popen:
            read, write = os.pipe()
            variables = self.env | {"QT_QPA_PLATFORM": "offscreen"}
            with socket.socket(socket.AF_UNIX) as asks, socket.socket(socket.AF_UNIX) as tells, (self.home / f"log{turn}").open("w") as log:
                asks.bind(path := str(self.home / f"sign-in{turn}"))
                asks.listen(1)
                store = subprocess.Popen([program, "--pam-login", str(read), str(asks.fileno())], env=variables | {"PAM_KWALLET5_LOGIN": path},
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=(read, asks.fileno()))
                os.close(read)
                os.write(write, key)
                os.close(write)
                tells.connect(path)
                tells.sendall("".join(f"{name}={value}\n" for name, value in variables.items()).encode())
            return store

        self.kept_twice(start, "*.kwl")


if __name__ == "__main__":
    unittest.main()
