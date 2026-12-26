"""Passwords and tokens in the store of each system.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest test_system_secrets

The program `tests/secrets` writes and reads secrets of an app with a random name, and removes them. It never does so in the Keychain or the
wallet of the person whose computer this is: Apple's part runs in the iOS simulator, and Linux' part on a bus and in a home of its own.
"""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from test_build import ROOT
from test_net_limits import LimitsTestCase
from tests import devices, real_headers

PACKAGE = ROOT / "stdlib/System/Secrets"
PROGRAM = Path(__file__).parent / "secrets"
# How many checks the program has.
CHECKS = 68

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

	public void write(string key, const MemoryRange<u8> bytes) {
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
        self.check("windows")


if __name__ == "__main__":
    unittest.main()
