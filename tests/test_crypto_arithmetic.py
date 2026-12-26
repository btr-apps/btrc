"""The arithmetic under the public key algorithms against Python's integers, at the values where carries and special points show.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_arithmetic
"""

from __future__ import annotations

import dataclasses
import hashlib
import random
import re
import shutil
import subprocess
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase

TABLE = Path(__file__).resolve().parents[1] / "stdlib" / "Crypto" / "NISTPoints.btrc"

Point = tuple[int, int] | None


@dataclasses.dataclass(frozen=True)
class Curve:
    """`y^2 = x^3 - 3 x + b` with the base point `g` of prime order `n`."""

    name: str
    bytes: int
    p: int
    n: int
    g: tuple[int, int]

    def add(self, a: Point, b: Point) -> Point:
        if a is None or b is None:
            return a or b
        if a[0] == b[0] and (a[1] + b[1]) % self.p == 0:
            return None
        slope = (3 * a[0] ** 2 - 3) * pow(2 * a[1], -1, self.p) if a == b else (b[1] - a[1]) * pow(b[0] - a[0], -1, self.p)
        x = (slope**2 - a[0] - b[0]) % self.p
        return x, (slope * (a[0] - x) - a[1]) % self.p

    def times(self, k: int, a: Point) -> Point:
        total: Point = None
        for bit in bin(k)[2:]:
            total = self.add(total, total)
            if bit == "1":
                total = self.add(total, a)
        return total

    def number(self, value: int) -> str:
        return f"{value:0{2 * self.bytes}x}"

    def encoded(self, a: Point) -> str:
        assert a is not None
        return "04" + self.number(a[0]) + self.number(a[1])


P256 = Curve("p256", 32, 2**256 - 2**224 + 2**192 + 2**96 - 1, 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551,
             (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296, 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5))
P384 = Curve("p384", 48, 2**384 - 2**128 - 2**96 + 2**32 - 1,
             0xffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973,
             (0xaa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7,
              0x3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f))
P25519 = 2**255 - 19


def x25519(k: int, u: int) -> int:
    """RFC 7748 section 5."""
    k = (k & ~7 & (2**255 - 1)) | 2**254
    u = (u & (2**255 - 1)) % P25519
    x2, z2, x3, z3 = 1, 0, u, 1
    for bit in bin(k)[2:]:
        if bit == "1":
            x2, z2, x3, z3 = x3, z3, x2, z2
        a, b, c, d = x2 + z2, x2 - z2, x3 + z3, x3 - z3
        x3, z3 = pow(d * a + c * b, 2, P25519), u * pow(d * a - c * b, 2, P25519) % P25519
        e = a * a - b * b
        x2, z2 = a * a * b * b % P25519, e * (a * a + 121665 * e) % P25519
        if bit == "1":
            x2, z2, x3, z3 = x3, z3, x2, z2
    return x2 * pow(z2, -1, P25519) % P25519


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

    def scalars(self, curve: Curve) -> list[int]:
        bits = 8 * curve.bytes
        pick = random.Random(bits)
        edges = [1, 2, 3, 15, 16, 17, 2**32, 2**64 - 1, 2**64, 2**(bits // 2), 2**(bits - 1), 2**(bits - 1) - 1, curve.n - 1, curve.n - 2, curve.n // 2]
        # One bit in each tooth of the comb, all of them in one step, and none in most.
        edges += [sum(2**(tooth * bits // 8) for tooth in range(8)), sum(15 * 2**(at * 4) for at in range(0, bits // 4 - 2, 2))]
        return edges + [pick.randrange(1, curve.n) for _ in range(12)]

    def test_the_table_of_base_points(self) -> None:
        for curve in (P256, P384):
            limbs, step = curve.bytes // 8, curve.bytes
            table = re.search(rf"const u64\[32\]\[2\]\[{limbs}\] {curve.name.upper()}_POINTS = \[(.*?)\n\];", TABLE.read_text(), re.S)
            assert table is not None
            rows = [[int(limb, 16) for limb in f"{x},{y}".split(",")] for x, y in re.findall(r"\[\[(.*?)\],\s*\[(.*?)\]\]", table[1])]
            self.assertEqual(len(rows), 32)
            for at, row in enumerate(rows):
                side, choice = divmod(at, 16)
                point = curve.times(sum(2**(step * (side + 2 * j)) for j in range(4) if choice >> j & 1), curve.g) if choice else (0, 0)
                assert point is not None
                wanted = [(value << 64 * limbs) % curve.p >> 64 * i & 2**64 - 1 for value in point for i in range(limbs)]
                self.assertEqual(row, wanted, (curve.name, at))

    def test_the_numbers_of_the_curves(self) -> None:
        for curve in (P256, P384):
            bits, p = 8 * curve.bytes, curve.p
            b = (curve.g[1] ** 2 - curve.g[0] ** 3 + 3 * curve.g[0]) % p
            for name, value in (("PRIME", p), ("R", 2**bits % p), ("R2", 4**bits % p), ("B", (b << bits) % p), ("ORDER", curve.n)):
                found = re.search(rf"const \S+ {curve.name.upper()}_{name} = [^\[]*\[(.*?)\]", TABLE.read_text())
                assert found is not None
                self.assertEqual([int(limb, 16) for limb in found[1].split(",")], [value >> at & 2**64 - 1 for at in range(0, bits, 64)], (curve.name, name))
            made = re.search(rf"{curve.name.upper()}_R2, (\w+)\)", TABLE.with_name("NISTCurve.btrc").read_text())
            assert made is not None
            self.assertEqual(int(made[1], 0), -pow(p, -1, 2**64) % 2**64, curve.name)

    def test_the_table_of_ed25519(self) -> None:
        rows = re.findall(r"\[\[(.*?)\], \[(.*?)\], \[(.*?)\]\]", TABLE.with_name("Ed25519Points.btrc").read_text())
        self.assertEqual(len(rows), 32)
        for at, row in enumerate(rows):
            side, choice = divmod(at, 16)
            x, y = edwards_times(sum(2**(32 * (side + 2 * j)) for j in range(4) if choice >> j & 1), B25519)
            wanted = [value % P25519 for value in (y - x, y + x, 2 * D25519 * x * y)]
            self.assertEqual([[int(limb, 16) for limb in each.split(",")] for each in row], [[value >> 51 * i & 2**51 - 1 for i in range(5)] for value in wanted], at)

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

    def test_ed25519_signatures_whose_r_has_a_small_order(self) -> None:
        """The equation `S B = R + k A` holds for all of these, so only a look at `R` itself refuses the ones where it has no other part."""
        pick = random.Random(8)
        y = int.from_bytes(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little")
        eighth = y * pow(2, (P25519 - 1) // 4, P25519) % P25519, y
        self.assertEqual(edwards_times(4, eighth), (0, P25519 - 1))
        cases, wanted = [], []
        for part in range(8):
            for nonce in (0, pick.randrange(1, N25519)):
                private = pick.randrange(1, N25519)
                key = edwards(edwards_times(private, B25519), eighth)
                r = edwards(edwards_times(nonce, B25519), edwards_times(part, eighth))
                text = 0
                while True:
                    k = int.from_bytes(hashlib.sha512(bytes.fromhex(edwards_bytes(r) + edwards_bytes(key)) + text.to_bytes(2)).digest(), "little") % N25519
                    if (k + part) % 8 == 0:
                        break
                    text += 1
                s = (nonce + k * private) % N25519
                self.assertEqual(edwards_times(s, B25519), edwards(r, edwards_times(k, key)))
                cases.append(("e", edwards_bytes(key), text.to_bytes(2).hex(), edwards_bytes(r) + s.to_bytes(32, "little").hex()))
                wanted.append("true" if nonce else "false")
        self.check(cases, wanted)

    def test_multiples_of_points(self) -> None:
        cases, wanted = [], []
        for curve in (P256, P384):
            minus_g = (curve.g[0], curve.p - curve.g[1])
            others = [curve.g, minus_g, curve.times(2, curve.g), curve.times(random.Random(1).randrange(curve.n), curve.g)]
            for number, k in enumerate(self.scalars(curve)):
                cases.append(("k", curve.number(k), curve.name, ""))
                wanted.append(curve.encoded(curve.times(k, curve.g)))
                other = others[number % 4]
                shared = curve.times(k, other)
                assert shared is not None
                cases.append(("s", curve.number(k), curve.name, curve.encoded(other)))
                wanted.append(curve.number(shared[0]))
        self.check(cases, wanted)

    def test_signatures_that_meet_special_points(self) -> None:
        cases, wanted = [], []
        pick = random.Random(186)
        for curve in (P256, P384):
            n, private = curve.n, pick.randrange(1, curve.n)
            key = curve.encoded(curve.times(private, curve.g))

            def case(digest: int, r: int, s: int, good: bool, curve: Curve = curve, key: str = key) -> None:
                cases.append(("v", key, curve.number(digest), curve.number(r) + curve.number(s)))
                wanted.append("true" if good else "false")

            def signed(digest: int, nonce: int, curve: Curve = curve, private: int = private) -> tuple[int, int]:
                point = curve.times(nonce, curve.g)
                assert point is not None
                r = point[0] % curve.n
                return r, pow(nonce, -1, curve.n) * (digest + r * private) % curve.n

            for digest in (0, 1, n - 1, n, 2**(8 * curve.bytes) - 1, pick.randrange(n)):
                r, s = signed(digest, pick.randrange(1, n))
                case(digest, r, s, True)
                case(digest, r, n - s, True)
                case(digest, r, s % (n - 1) + 1, False)
                case((digest + 1) % n, r, s, False)
            # Both products are the same point, so that the sum doubles it.
            half = pick.randrange(1, n)
            r, _ = signed(0, 2 * half % n)
            case(r * private % n, r, r * private * pow(half, -1, n) % n, True)
            # The products are opposite points, so that the sum is the point at infinity.
            r = pick.randrange(1, n)
            case(-r * private % n, r, pick.randrange(1, n), False)
            for r, s in ((0, 1), (1, 0), (n, 1), (1, n), (1, 1)):
                case(1, r, s, False)
        self.check(cases, wanted)

    def test_x25519_at_the_edges_of_the_field(self) -> None:
        pick = random.Random(7748)
        cases, wanted = [], []
        inputs = [2, 9, P25519 - 2, P25519 + 2, P25519 + 9, 2**255 - 1, 2**255 + 9, 2**256 - 1, 2**51 - 1, 2**51, 2**204 - 1, 2**204, 2**255 - 2**51]
        for u in inputs + [pick.randrange(2**256) for _ in range(20)]:
            k = pick.randrange(2**256)
            cases.append(("x", k.to_bytes(32, "little").hex(), u.to_bytes(32, "little").hex(), ""))
            wanted.append(x25519(k, u).to_bytes(32, "little").hex())
        for u in (0, 1, P25519 - 1, P25519, P25519 + 1):
            cases.append(("x", "07" * 32, u.to_bytes(32, "little").hex(), ""))
            wanted.append("refused: X25519 peer public key produced all-zero low-order shared secret")
        self.check(cases, wanted)

    def test_powers_modulo_numbers_of_every_width(self) -> None:
        pick = random.Random(1978)
        moduli = [3, 5, 2**31 - 1, 2**32 - 5, 2**32 + 15, 2**63 - 25, 2**63 + 29, 2**64 - 59, 2**64 - 1, 2**64 + 1, 2**64 + 13, 2**127 - 1, 2**128 - 1]
        moduli += [2**128 + 1, 2**192 - 1, P25519, P256.p, P256.n, P384.p, P384.n, 2**521 - 1]
        moduli += [pick.getrandbits(bits) | 2**(bits - 1) | 1 for bits in (33, 65, 95, 96, 97, 129, 160, 191, 193, 224, 255, 320, 1024, 2048)]
        cases, wanted = [], []
        for m in moduli:
            powers = [(0, 5), (1, 7), (m - 1, 2), (m - 1, 3), (m - 2, m - 2), (m, 2), (m + 2, 3), (2, 0), (2, 1), (pick.randrange(m), 65537)]
            if m in (2**128 - 1, 2**192 - 1):
                # The two halves are added as they are here, and the carry passes through a limb whose bits are all 1.
                powers.append(((m - 2**64 + 2) * (m + 1) + 2**64 - 1, 1))
            for base, exponent in powers + [(pick.randrange(m * m), pick.randrange(m))]:
                cases.append(("power", f"{base:x}", f"{exponent:x}", f"{m:x}"))
                wanted.append(f"{pow(base, exponent, m):0600x}")
        self.check(cases, wanted)
