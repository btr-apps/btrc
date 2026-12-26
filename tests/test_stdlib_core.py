"""Tests for `Library.Core` prelude foundation (`stdlib/Core/`): `string`, `StringBuilder`,
`Vector`, `Map` (O(1) hash + `IHashable` + insertion order), `Set`, `MemoryRange` (`asBytes`/
`reinterpret`), `Error` hierarchy, and pure-btrc IEEE-754 `Math`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_core.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "spec"
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


class TestStdlibCorePrelude(unittest.TestCase):
    def test_round1_soundness_aliasing_overflow_sort_map_and_ieee754(self):
        # 1. Verify MemoryRange.reinterpret<bool>() is rejected at compile time.
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "BadReinterp"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("BadReinterp", "Library.Core"))
            (pkg / "Main.btrc").write_text(
                "void main() {\n"
                "\tMemoryRange<u8> bs = MemoryRange.allocate<u8>(4);\n"
                "\tMemoryRange<bool> bad = bs.reinterpret<bool>();\n"
                "\tConsole.print(bad[0]);\n"
                "}\n"
            )
            res = build(pkg, td / "store", language=SPEC)
            self.assertTrue(any("E010" in d or "reinterpret" in d for d in res.diagnostics), res.diagnostics)

        # 2. Verify strict-aliasing safety under --profile release (-O2) AND all overflow/sort/Map/Math/parseF64 fixes.
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "ReleaseCheck"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("ReleaseCheck", "Library.Core"))
            (pkg / "Main.btrc").write_text("""import Library.Core.Concurrency.Task;
f32 aliasSum(MemoryRange<u32> r, MemoryRange<f32> fr) {
	f32 before = fr[0];
	r[0] = 0x40000000;
	f32 after = fr[0];
	return before + after;
}

void main() {
	// Strict-aliasing under -O2: 1.0f + 2.0f MUST equal 3.0f (not 2.0f).
	Vector<u32> v = [0x3F800000];
	{
		MemoryRange<u32> r = v.memoryRange();
		MemoryRange<f32> fr = r.reinterpret<f32>();
		Console.print(aliasSum(r, fr) == 3.0);
	}

	// string.repeat mul overflow and StringBuilder.reserve overflow / > 2^62.
	bool repOvf = false;
	try { "abcd".repeat(4611686018427387905); } catch (OutOfMemory e) { repOvf = true; }
	bool sbWrap = false;
	try { StringBuilder sb = StringBuilder(); sb.append("hi"); sb.reserve(9223372036854775806); } catch (OutOfMemory e) { sbWrap = true; }
	bool sbHuge = false;
	try { StringBuilder sb2 = StringBuilder(); sb2.reserve(4611686018427387905); } catch (OutOfMemory e) { sbHuge = true; }
	Console.print(repOvf && sbWrap && sbHuge);

	// Vector.sortBy re-entrancy rejection (no UAF/SIGSEGV) and exception safety (no lost element).
	Vector<string> sv = ["c", "b", "a"];
	bool reentRejected = false;
	try {
		sv.sortBy((string a, string b) => {
			sv.clear();
			return a < b ? -1 : 1;
		});
	} catch (RangeOpenError e) { reentRejected = true; }
	Vector<i64> iv = [30, 20, 10];
	i64 calls = 0;
	bool sortThrew = false;
	try {
		iv.sortBy((i64 a, i64 b) => {
			calls += 1;
			if (calls == 3) { throw StateError("boom"); }
			return a < b ? -1 : (b < a ? 1 : 0);
		});
	} catch (StateError e) { sortThrew = true; }
	i64 ivSum = iv[0] + iv[1] + iv[2];
	Console.print(reentRejected && sv.length == 3 && sortThrew && ivSum == 60);

	// Map.remove immediately releases RC MemoryRange + NaN key consistency.
	Vector<i64> mv = [1, 2, 3];
	Map<string, MemoryRange<i64>> mm = Map<string, MemoryRange<i64>>();
	mm["r"] = mv.memoryRange();
	mm.remove("r");
	mv.push(4);
	Map<f64, i64> fm = Map<f64, i64>();
	fm[Math.nan()] = 10;
	fm[Math.nan()] = 20;
	i64? nanVal = fm[Math.nan()];
	Console.print(mv.length == 4 && fm.length == 1 && nanVal != null && nanVal == 20);

	// Atomic Storage.pinned concurrent pin/unpin across threads.
	Vector<i64> tv = [1, 2, 3, 4];
	Task<i64> t1 = spawn(() => {
		i64 acc = 0;
		for (i64 i = 0; i < 200; i += 1) { MemoryRange<i64> view = tv.memoryRange(); acc += view[0]; }
		return acc;
	});
	Task<i64> t2 = spawn(() => {
		i64 acc = 0;
		for (i64 i = 0; i < 200; i += 1) { MemoryRange<i64> view = tv.memoryRange(); acc += view[1]; }
		return acc;
	});
	i64 threadSum = t1.join() + t2.join();
	tv.push(5);
	Console.print(threadSum == 600 && tv.length == 5);

	// string.parseF64: 0e400 == 0.0, subnormals preserved, huge mantissa/exp cancellation.
	f64? z400 = "0e400".parseF64();
	f64? sub = "1e-310".parseF64();
	f64? norm = "0.0000000001e310".parseF64();
	Console.print(z400 != null && !Math.isNaN(z400) && z400 == 0.0 && sub != null && sub > 0.0 && sub < 1e-308 && norm != null && Math.isFinite(norm) && Math.abs(norm - 1e300) < 1e286);

	// IEEE-754 Math: ldexp huge exp O(1), Payne-Hanek sin(1e20)/sin(1e308) + near-zero precision, atan(-0.0), hypot, pow, atan2, round.
	f64 ldBig = Math.ldexp(1.0, 1000000000000);
	f64 s20 = Math.sin(1e20);
	f64 c20 = Math.cos(1e20);
	f64 s308 = Math.sin(1e308);
	f64 nearZeroX = Math.f64FromBits(4681810650962603288);
	f64 sNear = Math.sin(nearZeroX);
	bool nearOk = Math.abs(sNear - (-4.012922631446047e-12)) < 1e-24;
	bool atanNegZ = (Math.f64ToBits(Math.atan(-0.0)) >> 63) == 1 && Math.atan(-0.0) == 0.0;
	bool trigOk = Math.abs(s20) <= 1.0 && Math.abs(s308) <= 1.0 && Math.abs(s20 * s20 + c20 * c20 - 1.0) < 1e-13 && nearOk && atanNegZ;
	bool hypOk = Math.isNaN(Math.hypot(Math.nan(), 0.0)) && Math.isNaN(Math.hypot(0.0, Math.nan())) && Math.isInfinite(Math.hypot(Math.inf(), Math.nan()));
	bool powOk = Math.pow(-1.0, Math.inf()) == 1.0 && Math.pow(-1.0, 1e19) == 1.0 && Math.pow(1.0, Math.nan()) == 1.0 && Math.isInfinite(Math.pow(-Math.inf(), 0.5)) && Math.pow(-Math.inf(), 0.5) > 0.0;
	bool at2Ok = Math.abs(Math.atan2(Math.inf(), Math.inf()) - Math.pi() / 4.0) < 1e-14 && Math.abs(Math.atan2(-Math.inf(), -Math.inf()) + 3.0 * Math.pi() / 4.0) < 1e-14;
	bool rndOk = Math.round(0.49999999999999994) == 0.0 && (Math.f64ToBits(Math.trunc(-0.5)) >> 63) == 1;
	Console.print(Math.isInfinite(ldBig) && trigOk && hypOk && powOk && at2Ok && rndOk);
}
""")
            res = build(pkg, td / "store", language=SPEC, profile="release")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            out = subprocess.run([res.executable], capture_output=True, text=True, check=True, timeout=15)
            self.assertEqual(out.stdout.strip().splitlines(), ["true"] * 7)

            # Negative compile check: MemoryRange<bool>.asBytes() is refused to prevent mutable _Bool aliasing UB.
            bad_pkg = td / "BoolBytesBad"
            bad_pkg.mkdir()
            (bad_pkg / "btrc.toml").write_text(manifest("BoolBytesBad", "Library.Core"))
            (bad_pkg / "Main.btrc").write_text(
                "void main() {\n"
                "\tMemoryRange<bool> bm = MemoryRange.allocate<bool>(4);\n"
                "\tMemoryRange<u8> bs = bm.asBytes();\n"
                "\tConsole.print(bs.length);\n"
                "}\n"
            )
            bad_res = build(bad_pkg, td / "store_bad", language=SPEC)
            self.assertIsNone(bad_res.executable)
            self.assertTrue(any("asBytes" in d for d in bad_res.diagnostics), bad_res.diagnostics)


if __name__ == "__main__":
    unittest.main()
