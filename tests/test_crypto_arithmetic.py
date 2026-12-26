"""The arithmetic under the public key algorithms against Python's integers, at the values where carries and special points show.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_arithmetic
"""

from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase

TABLE = Path(__file__).resolve().parents[1] / "stdlib" / "Crypto" / "NISTPoints.btrc"


P25519 = 2**255 - 19


# Ed25519's curve `y^2 - x^2 = 1 + d x^2 y^2`, its base point and that point's order
D25519 = -121665 * pow(121666, -1, P25519) % P25519
B25519 = 15112221349535400772501151409588531511454012693041857206046113283949847762202, 4 * pow(5, -1, P25519) % P25519
N25519 = 2**252 + 27742317777372353535851937790883648493


def edwards(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """`a + b` on Ed25519's curve. RFC 8032 section 5.1.4."""
    k = D25519 * a[0] * b[0] * a[1] * b[1] % P25519
    return ((a[0] * b[1] + b[0] * a[1]) * pow(1 + k, -1, P25519) % P25519, (a[1] * b[1] + a[0] * b[0]) * pow(1 - k, -1, P25519) % P25519)


def edwards_times(k: int, a: tuple[int, int]) -> tuple[int, int]:
    total = 0, 1
    for bit in bin(k)[2:]:
        total = edwards(total, total)
        if bit == "1":
            total = edwards(total, a)
    return total


def edwards_bytes(a: tuple[int, int]) -> str:
    return (a[1] | (a[0] & 1) << 255).to_bytes(32, "little").hex()


# This module goes into a copy of the package, since programs reach no points of Ed25519.
MULTIPLES = """import Library.Core.Bytes.Hex;
import Library.Crypto.Edwards25519;

/// `a B + b p`, or `a B` alone without a point.
public string multiple(string a, string b, string p) {
	if (p == "") {
		return Hex.encode(EdMultiple(Hex.decode(a)).toBytes());
	}
	return Hex.encode(EdMultiple(Hex.decode(a), Hex.decode(b), EdPoint.fromBytes(Hex.decode(p))).toBytes());
}
"""
MULTIPLES_PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Crypto.Multiples;

void main() {
	for (i64 i = 1; i + 2 < Runtime.args().length; i += 3) {
		Console.print(multiple(Runtime.arg(i), Runtime.arg(i + 1), Runtime.arg(i + 2)));
	}
}
"""

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Crypto.{BigInt, Ed25519, Errors, NISTCurve, X25519};

string answer(string what, string a, string b, string c) {
	switch (what.length == 0 ? 0 : i64(what.toBytes()[0])) {
		case 107: // k: the public key of a
			return Hex.encode(b == "p256" ? NISTCurve.p256().publicKey(Hex.decode(a)) : NISTCurve.p384().publicKey(Hex.decode(a)));
		case 115: // s: the shared secret of a and the point c
			return Hex.encode(b == "p256" ? NISTCurve.p256().sharedSecret(Hex.decode(a), Hex.decode(c)) : NISTCurve.p384().sharedSecret(Hex.decode(a), Hex.decode(c)));
		case 118: // v: whether c is a signature of the digest b under the key a
			MemoryRange<u8> key = Hex.decode(a);
			bool good = key.length == 65 ? NISTCurve.p256().verifyDigest(key, Hex.decode(b), Hex.decode(c)) : NISTCurve.p384().verifyDigest(key, Hex.decode(b), Hex.decode(c));
			return f"{good}";
		case 101: // e: whether c is a signature of the text b under the Ed25519 key a
			return f"{Ed25519.verify(Hex.decode(a), Hex.decode(b), Hex.decode(c))}";
		case 120: // x: X25519
			return Hex.encode(X25519.scalarMult(Hex.decode(a), Hex.decode(b)));
		default: // powers: a^b modulo c, twice
			BigInt m = BigInt.fromHex(c);
			BigInt power = BigInt.fromHex(a).modPow(BigInt.fromHex(b), m);
			BigInt again = BigInt.fromHex(a).modPowConstantTime(BigInt.fromHex(b), m, Math.max(BigInt.fromHex(b).bitLength, 1));
			return power == again ? Hex.encode(power.toBigEndian(300)) : "the two ways differ";
	}
}

void main() {
	for (i64 i = 1; i + 3 < Runtime.args().length; i += 4) {
		try {
			Console.print(answer(Runtime.arg(i), Runtime.arg(i + 1), Runtime.arg(i + 2), Runtime.arg(i + 3)));
		} catch (IError e) {
			Console.print(f"refused: {e.message()}");
		}
	}
}
"""


class TestArithmetic(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Arithmetic", PROGRAM)

    def check(self, cases: list[tuple[str, str, str, str]], expected: list[str]) -> None:
        for start in range(0, len(cases), 100):
            part = cases[start:start + 100]
            done = subprocess.run([self.program, *(text for case in part for text in case)], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            for case, answer, wanted in zip(part, done.stdout.splitlines(), expected[start:start + 100], strict=True):
                self.assertEqual(answer, wanted, case)

    def test_multiples_of_ed25519(self) -> None:
        crypto = self.tmp / "Crypto"
        shutil.copytree(TABLE.parent, crypto, ignore=shutil.ignore_patterns("build"))
        (crypto / "Multiples.btrc").write_text(MULTIPLES)
        program = self.build("Multiples", MULTIPLES_PROGRAM, {"Library.Crypto": crypto}, uses="Core")
        pick = random.Random(8032)
        edges = [0, 1, 2, 15, 16, 2**31, 2**32 - 1, 2**32, 2**128, 2**252, 2**255 - 1, 2**256 - 1, N25519 - 1, N25519, N25519 + 1, 8 * N25519]
        # All teeth of the comb in one step, and all bits of one tooth
        edges += [sum(2**(32 * tooth + 7) for tooth in range(8)), (2**32 - 1) << 96] + [pick.randrange(2**256) for _ in range(12)]
        minus_b = P25519 - B25519[0], B25519[1]
        root = pow(2, (P25519 - 1) // 4, P25519)
        points = [B25519, minus_b, (0, 1), (0, P25519 - 1), (root, 0), edwards_times(pick.randrange(N25519), B25519)]
        cases = [(a, 0, None) for a in edges] + [(a, b, points[at % len(points)]) for at, (a, b) in enumerate(zip(edges, edges[::-1], strict=True))]
        # Both products are the same point, or opposite ones, or one of them is the identity.
        cases += [(a, a, point) for a in (1, 5, 2**200 + 3) for point in (B25519, minus_b)] + [(0, 5, B25519), (5, 0, B25519), (0, 0, B25519)]
        arguments, wanted = [], []
        for a, b, point in cases:
            arguments += [a.to_bytes(32, "little").hex(), b.to_bytes(32, "little").hex(), edwards_bytes(point) if point else ""]
            wanted.append(edwards_bytes(edwards(edwards_times(a, B25519), edwards_times(b, point) if point else (0, 1))))
        done = subprocess.run([program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        for case, answer, expected in zip(cases, done.stdout.splitlines(), wanted, strict=True):
            self.assertEqual(answer, expected, case)
