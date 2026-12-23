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


def _run_prog(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CoreTest"
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package CoreTest;\ndependency Library.Core;\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout
        return out.splitlines()


class TestStdlibCorePrelude(unittest.TestCase):
    def test_string_and_builder_rich_ops(self):
        lines = _run_prog("""void main() {
	string s = "  Hello, World!  ";
	Console.print(s.trim());
	Console.print(s.trim().toLowerAscii());
	Console.print(s.trim().toUpperAscii());
	Console.print("alpha,beta,gamma".split(",").length);
	Console.print(string.join("a-b-c".split("-"), "::"));
	Console.print("foo bar foo".replace("foo", "baz"));
	Console.print("ab".repeat(3));
	Console.print("hello".startsWith("hel"));
	Console.print("hello".endsWith("llo"));
	Console.print("hello".contains("ell"));
	Console.print("ababa".indexOf("ba", 2));
	Console.print("ababa".lastIndexOf("ba"));
	Console.print("a" + "b" + "c");
	i64? p1 = "-9223372036854775808".parseI64();
	i64? p2 = "9223372036854775808".parseI64();
	u64? p3 = "18446744073709551615".parseU64();
	f64? p4 = "-1.25e2".parseF64();
	Console.print(p1 != null && p1 == -9223372036854775808);
	Console.print(p2 == null);
	Console.print(p3 != null && p3 == 18446744073709551615);
	Console.print(p4 != null && Math.absFloat(p4 + 125.0) < 1e-12);
	StringBuilder sb = StringBuilder();
	sb.append("hi ");
	sb.appendChar(0x1F600);
	sb.appendByte(33);
	Console.print(sb.toString().length);
}
""")
        self.assertEqual(lines, [
            "Hello, World!", "hello, world!", "HELLO, WORLD!", "3", "a::b::c",
            "baz bar baz", "ababab", "true", "true", "true", "3", "3", "abc",
            "true", "true", "true", "true", "8",
        ])

    def test_vector_mutations_and_stable_sort(self):
        lines = _run_prog("""class Item {
	public i64 key;
	public i64 order;
	public Item(i64 key, i64 order) {
		self.key = key;
		self.order = order;
	}
}

void main() {
	Vector<i64> v = [5, 1, 4, 2, 3];
	v.sort();
	Console.print(f"{v[0]},{v[1]},{v[2]},{v[3]},{v[4]}");
	v.reverse();
	Console.print(f"{v[0]},{v[4]}");
	v.insert(2, 99);
	Console.print(v[2]);
	Console.print(v.removeAt(2));
	Console.print(v.contains(4));
	Console.print(v.indexOf(2));
	i64? popped = v.pop();
	Console.print(popped != null ? popped : -1);
	// Stability test over >16 elements to exercise bottom-up merge pass.
	Vector<Item> items = Vector<Item>(40);
	for (i64 i = 0; i < 40; i += 1) {
		items.push(Item(i % 4, i));
	}
	items.sortBy((a, b) => a.key - b.key);
	bool stable = true;
	for (i64 i = 1; i < items.length; i += 1) {
		Item prev = items[i - 1];
		Item cur = items[i];
		if (prev.key > cur.key || (prev.key == cur.key && prev.order >= cur.order)) {
			stable = false;
		}
	}
	Console.print(stable);
}
""")
        self.assertEqual(lines, ["1,2,3,4,5", "5,1", "99", "99", "true", "3", "1", "true"])

    def test_map_o1_hash_ihashable_and_set(self):
        lines = _run_prog("""class Point implements IHashable {
	public i64 x;
	public i64 y;
	public Point(i64 x, i64 y) { self.x = x; self.y = y; }
	public u64 hashCode() { return u64(self.x) * 1315423911 ^ u64(self.y); }
	public bool operator ==(Point other) { return self.x == other.x && self.y == other.y; }
}

void main() {
	Map<string, i64> m = Map<string, i64>();
	for (i64 i = 0; i < 1000; i += 1) {
		m[f"k{i}"] = i * 3;
	}
	Console.print(m.length);
	Console.print(m.getOr("k500", -1));
	Console.print(m.has("k999"));
	// Delete 600 keys to trigger compaction, check insertion order preserved!
	for (i64 i = 0; i < 600; i += 1) {
		m.remove(f"k{i}");
	}
	Console.print(m.length);
	Console.print(m.keyAt(0));
	Console.print(m.valueAt(0));
	Map<Point, string> pm = Map<Point, string>();
	pm[Point(3, 4)] = "hit";
	Console.print(pm.getOr(Point(3, 4), "miss"));
	Set<i64> a = Set<i64>();
	a.add(1); a.add(2); a.add(3);
	Set<i64> b = Set<i64>();
	b.add(2); b.add(3); b.add(4);
	Console.print(a.unionWith(b).length);
	Console.print(a.intersectWith(b).length);
	Console.print(a.differenceWith(b).length);
}
""")
        self.assertEqual(lines, ["1000", "1500", "true", "400", "k600", "1800", "hit", "4", "2", "1"])

    def test_memory_range_as_bytes_reinterpret_and_pin(self):
        lines = _run_prog("""void main() {
	Vector<u32> v = [0x04030201, 0x08070605];
	bool pinned = false;
	{
		MemoryRange<u32> r = v.memoryRange();
		MemoryRange<u8> bytes = r.asBytes();
		Console.print(bytes.length);
		Console.print(bytes[0] + bytes[1] + bytes[2] + bytes[3]);
		MemoryRange<u32> back = bytes.reinterpret<u32>();
		Console.print(back.length);
		Console.print(back[1] == 0x08070605);
		try {
			v.push(9);
		} catch (RangeOpenError err) {
			pinned = true;
		}
		bool misalign = false;
		try {
			MemoryRange<u8> odd = bytes.slice(1, 5);
			odd.reinterpret<u32>();
		} catch (InvalidArgumentError err) {
			misalign = true;
		}
		Console.print(misalign);
	}
	Console.print(pinned);
	v.push(9);
	Console.print(v.length);
}
""")
        self.assertEqual(lines, ["8", "10", "2", "true", "true", "true", "3"])

    def test_pure_btrc_ieee754_math(self):
        lines = _run_prog("""void main() {
	Console.print(Math.absFloat(Math.sqrt(2.0) - 1.4142135623730951) < 1e-14);
	Console.print(Math.absFloat(Math.exp(1.0) - Math.e()) < 1e-14);
	Console.print(Math.absFloat(Math.log(Math.e()) - 1.0) < 1e-14);
	Console.print(Math.absFloat(Math.log2(1024.0) - 10.0) < 1e-13);
	Console.print(Math.absFloat(Math.log10(1000.0) - 3.0) < 1e-13);
	Console.print(Math.absFloat(Math.pow(2.0, 10.0) - 1024.0) < 1e-11);
	Console.print(Math.absFloat(Math.pow(-2.0, 3.0) + 8.0) < 1e-12);
	Console.print(Math.absFloat(Math.sin(Math.pi() / 6.0) - 0.5) < 1e-14);
	Console.print(Math.absFloat(Math.cos(Math.pi() / 3.0) - 0.5) < 1e-14);
	Console.print(Math.absFloat(Math.tan(Math.pi() / 4.0) - 1.0) < 1e-14);
	Console.print(Math.absFloat(Math.atan(1.0) - Math.pi() / 4.0) < 1e-14);
	Console.print(Math.absFloat(Math.atan2(-1.0, -1.0) + 3.0 * Math.pi() / 4.0) < 1e-14);
	Console.print(Math.absFloat(Math.asin(0.5) - Math.pi() / 6.0) < 1e-14);
	Console.print(Math.absFloat(Math.acos(0.5) - Math.pi() / 3.0) < 1e-14);
	Console.print(Math.absFloat(Math.hypot(3.0, 4.0) - 5.0) < 1e-14);
	Console.print(Math.floor(-1.2) == -2.0 && Math.ceil(-1.2) == -1.0 && Math.trunc(-1.8) == -1.0);
	Console.print(Math.round(2.5) == 3.0 && Math.round(-2.5) == -3.0);
	Console.print(Math.isNaN(Math.nan()) && Math.isInfinite(Math.inf()) && !Math.isFinite(Math.inf()));
}
""")
        self.assertEqual(lines, ["true"] * 18)

    def test_round1_soundness_aliasing_overflow_sort_map_and_ieee754(self):
        # 1. Verify MemoryRange.reinterpret<bool>() is rejected at compile time.
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "BadReinterp"
            pkg.mkdir()
            (pkg / "package.btrd").write_text("package BadReinterp;\ndependency Library.Core;\n")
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
            (pkg / "package.btrd").write_text("package ReleaseCheck;\ndependency Library.Core;\n")
            (pkg / "Main.btrc").write_text("""f32 aliasSum(MemoryRange<u32> r, MemoryRange<f32> fr) {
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

	// string.repeat mul overflow and StringBuilder.reserveCapacity overflow / > 2^62.
	bool repOvf = false;
	try { "abcd".repeat(4611686018427387905); } catch (OutOfMemory e) { repOvf = true; }
	bool sbWrap = false;
	try { StringBuilder sb = StringBuilder(); sb.append("hi"); sb.reserveCapacity(9223372036854775806); } catch (OutOfMemory e) { sbWrap = true; }
	bool sbHuge = false;
	try { StringBuilder sb2 = StringBuilder(); sb2.reserveCapacity(4611686018427387905); } catch (OutOfMemory e) { sbHuge = true; }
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
	mm.set("r", mv.memoryRange());
	mm.remove("r");
	mv.push(4);
	Map<f64, i64> fm = Map<f64, i64>();
	fm.set(Math.nan(), 10);
	fm.set(Math.nan(), 20);
	i64? nanVal = fm.get(Math.nan());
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
	Console.print(z400 != null && !Math.isNaN(z400) && z400 == 0.0 && sub != null && sub > 0.0 && sub < 1e-308 && norm != null && Math.isFinite(norm) && Math.absFloat(norm - 1e300) < 1e286);

	// IEEE-754 Math: ldexp huge exp O(1), Payne-Hanek sin(1e20)/sin(1e308) + near-zero precision, atan(-0.0), hypot, pow, atan2, round.
	f64 ldBig = Math.ldexp(1.0, 1000000000000);
	f64 s20 = Math.sin(1e20);
	f64 c20 = Math.cos(1e20);
	f64 s308 = Math.sin(1e308);
	f64 nearZeroX = Math.f64FromBits(4681810650962603288);
	f64 sNear = Math.sin(nearZeroX);
	bool nearOk = Math.absFloat(sNear - (-4.012922631446047e-12)) < 1e-24;
	bool atanNegZ = (Math.f64ToBits(Math.atan(-0.0)) >> 63) == 1 && Math.atan(-0.0) == 0.0;
	bool trigOk = Math.absFloat(s20) <= 1.0 && Math.absFloat(s308) <= 1.0 && Math.absFloat(s20 * s20 + c20 * c20 - 1.0) < 1e-13 && nearOk && atanNegZ;
	bool hypOk = Math.isNaN(Math.hypot(Math.nan(), 0.0)) && Math.isNaN(Math.hypot(0.0, Math.nan())) && Math.isInfinite(Math.hypot(Math.inf(), Math.nan()));
	bool powOk = Math.pow(-1.0, Math.inf()) == 1.0 && Math.pow(-1.0, 1e19) == 1.0 && Math.pow(1.0, Math.nan()) == 1.0 && Math.isInfinite(Math.pow(-Math.inf(), 0.5)) && Math.pow(-Math.inf(), 0.5) > 0.0;
	bool at2Ok = Math.absFloat(Math.atan2(Math.inf(), Math.inf()) - Math.pi() / 4.0) < 1e-14 && Math.absFloat(Math.atan2(-Math.inf(), -Math.inf()) + 3.0 * Math.pi() / 4.0) < 1e-14;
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
            (bad_pkg / "package.btrd").write_text("package BoolBytesBad;\ndependency Library.Core;\n")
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

    def test_phase_s0_prelude_limits_math_and_ergonomics(self):
        lines = _run_prog("""void main() {
	// Prelude integer limit constants (no extra imports required)
	bool limitsOk = I8_MIN == -128 && I8_MAX == 127 && U8_MAX == 255
		&& I16_MIN == -32768 && I16_MAX == 32767 && U16_MAX == 65535
		&& I32_MIN == -2147483648 && I32_MAX == 2147483647 && U32_MAX == 4294967295
		&& I64_MIN == (-9223372036854775807 - 1) && I64_MAX == 9223372036854775807
		&& U64_MAX == u64(18446744073709551615);
	Console.print(f"limits:{limitsOk}");

	// Math.cbrt (positive, negative, zero, -0.0, exact subnormal 27*2^-1050, inf, NaN)
	f64 cPos = Math.cbrt(27.0);
	f64 cNeg = Math.cbrt(-27.0);
	f64 cZero = Math.cbrt(0.0);
	f64 cNegZero = Math.cbrt(-0.0);
	f64 cSub = Math.cbrt(Math.ldexp(27.0, -1050));
	f64 expSub = Math.ldexp(3.0, -350);
	bool cbrtOk = Math.absFloat(cPos - 3.0) < 1e-14
		&& Math.absFloat(cNeg + 3.0) < 1e-14
		&& cZero == 0.0 && (Math.f64ToBits(cNegZero) >> 63) == 1
		&& Math.absFloat(cSub - expSub) <= expSub * 1e-14
		&& Math.isInfinite(Math.cbrt(Math.inf())) && Math.cbrt(Math.inf()) > 0.0
		&& Math.isInfinite(Math.cbrt(-Math.inf())) && Math.cbrt(-Math.inf()) < 0.0
		&& Math.isNaN(Math.cbrt(Math.nan()));
	Console.print(f"cbrt:{cbrtOk}");

	// Math.clamp01<T : floating> (f32 and f64), NaN -> 0.0
	f32 nan32 = f32(Math.nan());
	bool clampOk = Math.clamp01(f32(-0.5)) == f32(0.0)
		&& Math.clamp01(f32(0.25)) == f32(0.25)
		&& Math.clamp01(f32(2.5)) == f32(1.0)
		&& Math.clamp01(nan32) == f32(0.0)
		&& Math.clamp01(f64(-1.0)) == 0.0
		&& Math.clamp01<f64>(0.75) == 0.75
		&& Math.clamp01(f64(5.0)) == 1.0
		&& Math.clamp01(Math.nan()) == 0.0;
	Console.print(f"clamp01:{clampOk}");

	// Saturating integer arithmetic
	bool satOk = Math.satAdd(I64_MAX, 10) == I64_MAX
		&& Math.satAdd(I64_MIN, -10) == I64_MIN
		&& Math.satAdd(100, -40) == 60
		&& Math.satMul(I64_MAX, 2) == I64_MAX
		&& Math.satMul(I64_MAX, -2) == I64_MIN
		&& Math.satMul(I64_MIN, -1) == I64_MAX
		&& Math.satMul(-7, 6) == -42
		&& Math.satAddU64(U64_MAX, 5) == U64_MAX
		&& Math.satAddU64(10, 20) == 30;
	Console.print(f"sat:{satOk}");

	// string.fromBytes 1-arg default, StringBuilder.appendBytes 1-arg, MemoryRange == / subrange, Map keys/values
	MemoryRange<u8> hello = "hello world".toBytes();
	string sAll = string.fromBytes(hello);
	string sSub = string.fromBytes(hello, 5);
	StringBuilder sb = StringBuilder();
	sb.appendBytes(hello.subrange(6, 5));
	MemoryRange<u8> worldA = hello.subrange(6, 5);
	MemoryRange<u8> worldB = "world".toBytes();
	MemoryRange<u8> other = "other".toBytes();
	Map<string, i64> m = {"a": 1, "b": 2};
	Vector<string> ks = m.keys();
	Vector<i64> vs = m.values();
	bool ergoOk = sAll == "hello world" && sSub == "hello" && sb.toString() == "world"
		&& worldA == worldB && worldA != other
		&& ks.length == 2 && ks[0] == "a" && ks[1] == "b"
		&& vs.length == 2 && vs[0] == 1 && vs[1] == 2;
	Console.print(f"ergo:{ergoOk}");

	// Task propagates typed StateError cleanly from worker
	Task<i64> t = spawn(() => 42);
	i64 res = t.join();
	Task<i64> tFail = spawn(() => {
		throw StateError("worker boom");
		return 0;
	});
	bool workerErr = false;
	try { tFail.join(); } catch (StateError e) { workerErr = e.message() == "worker boom"; }
	Console.print(f"task:{res == 42 && workerErr}");
}
""")
        self.assertEqual(lines, [
            "limits:true",
            "cbrt:true",
            "clamp01:true",
            "sat:true",
            "ergo:true",
            "task:true",
        ])

    def test_phase_s0_lockfree_pools_mcp_commands_and_subscription_closes(self):
        lines = _run_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Core.Pools.{BankSwitch, MpscRing, SpscRing};

class State { public i64 n = 0; public State() {} }

string rpcCall(i64 id, string name, Map<string, JSONValue> args, i64? expectRev = null, string? confirm = null) {
	Map<string, JSONValue> p = {"name": JSONValue.Text(name), "arguments": JSONValue.Object(args)};
	if (expectRev != null) { p["expectRevision"] = JSONValue.Int(expectRev); }
	if (confirm != null) { p["confirmation"] = JSONValue.Text(confirm); }
	Map<string, JSONValue> req = {"jsonrpc": JSONValue.Text("2.0"), "id": JSONValue.Int(id), "method": JSONValue.Text("tools/call"), "params": JSONValue.Object(p)};
	return JSON.stringify(JSONValue.Object(req));
}

void main() {
	// Core.Pools lock-free primitives: SpscRing, MpscRing, BankSwitch
	SpscRing<i64> sq = SpscRing<i64>(4);
	bool sqPush = sq.tryPush(10) && sq.tryPush(20) && sq.tryPush(30) && sq.tryPush(40) && !sq.tryPush(50);
	i64? sa = sq.tryPop(); i64? sb = sq.tryPop(); i64? sc = sq.tryPop(); i64? sd = sq.tryPop(); i64? se = sq.tryPop();
	bool spscOk = sqPush && sa == 10 && sb == 20 && sc == 30 && sd == 40 && se == null && sq.isEmpty;
	MpscRing<i64> mq = MpscRing<i64>(4);
	bool mqPush = mq.tryPush(1) && mq.tryPush(2) && mq.tryPush(3) && mq.tryPush(4) && !mq.tryPush(5);
	i64? m1 = mq.tryPop(); i64? m2 = mq.tryPop(); i64? m3 = mq.tryPop(); i64? m4 = mq.tryPop();
	bool mpscOk = mqPush && m1 == 1 && m2 == 2 && m3 == 3 && m4 == 4 && mq.isEmpty;
	MpscRing<i64> mtq = MpscRing<i64>(64);
	Task<i64> p1 = spawn(() => {
		i64 sent = 0;
		for (i64 i = 1; i <= 100; i += 1) {
			while (!mtq.tryPush(i)) {}
			sent += i;
		}
		return sent;
	});
	Task<i64> p2 = spawn(() => {
		i64 sent = 0;
		for (i64 i = 101; i <= 200; i += 1) {
			while (!mtq.tryPush(i)) {}
			sent += i;
		}
		return sent;
	});
	i64 gotCount = 0;
	i64 gotSum = 0;
	while (gotCount < 200) {
		i64? v = mtq.tryPop();
		if (v != null) {
			gotSum += v;
			gotCount += 1;
		}
	}
	bool mpscMtOk = gotSum == (p1.join() + p2.join()) && gotSum == 20100 && mtq.isEmpty;
	BankSwitch<i64> bank = BankSwitch<i64>([100, 200], false);
	i64? stIdx = bank.tryStage();
	bool bankOk = false;
	if (stIdx != null && bank.setStagingBank(stIdx, 300)) {
		bank.publish(stIdx);
		i64? rdIdx = bank.enter();
		if (rdIdx != null) {
			i64? val = bank.bank(rdIdx);
			bank.leave(rdIdx);
			bankOk = rdIdx == stIdx && val == 300 && bank.activeReaders(rdIdx) == 0;
		}
	}
	Console.print(f"pools:{spscOk && mpscOk && mpscMtOk && bankOk}");

	// JSON-RPC 2.0 MCP: revisions, confirmation tokens, barriers, typed JournalEventKind, toJSONValue/toJSON
	State st = State();
	CommandDispatcher disp = CommandDispatcher(64, 500);
	CommandSpec incSpec = CommandSpec("inc", "Increment", true, "");
	disp.register(incSpec, (JSONValue p) => {
		i64 prev = st.n; st.n += 1; i64 nxt = st.n;
		return CommandOutcome(JSONValue.Int(nxt), () => { st.n = prev; }, () => { st.n = nxt; });
	});
	disp.register(CommandSpec("wipe", "Wipe", false, "", null, "File", "Wipe", "", "", true, true), (JSONValue p) => {
		st.n = 0;
		return CommandOutcome(JSONValue.Bool(true));
	});
	disp.register(CommandSpec("boom", "Boom", false, ""), (JSONValue p) => {
		throw FormatError("unexpected internal failure");
		return CommandOutcome(JSONValue.Null);
	});
	disp.handleMcpJSON(rpcCall(1, "inc", Map<string, JSONValue>()), 10);
	string badParse = disp.handleMcpJSON("{not json");
	string badVer = disp.handleMcpJSON("{\\"jsonrpc\\": \\"1.0\\", \\"id\\": 2, \\"method\\": \\"tools/list\\"}");
	string badCmd = disp.handleMcpJSON(rpcCall(3, "missing.cmd", Map<string, JSONValue>()));
	string conflict = disp.handleMcpJSON(rpcCall(4, "inc", Map<string, JSONValue>(), 999));
	string internalErr = disp.handleMcpJSON(rpcCall(9, "boom", Map<string, JSONValue>()));
	string chResp = disp.handleMcpJSON(rpcCall(5, "wipe", {"mode": JSONValue.Text("all")}), 20);
	Map<string, JSONValue>? chObj = JSON.asObject(JSON.parse(chResp));
	JSONValue? chResVal = chObj != null ? chObj["result"] : null;
	Map<string, JSONValue>? chRes = chResVal != null ? JSON.asObject(chResVal) : null;
	JSONValue? tokVal = chRes != null ? chRes["confirmationToken"] : null;
	string tok = tokVal != null ? (JSON.asString(tokVal) || "") : "";
	string mismatch = disp.handleMcpJSON(rpcCall(6, "wipe", {"mode": JSONValue.Text("other")}, null, tok), 21);
	string wipeOk = disp.handleMcpJSON(rpcCall(7, "wipe", {"mode": JSONValue.Text("all")}, null, tok), 22);
	string replay = disp.handleMcpJSON(rpcCall(8, "wipe", {"mode": JSONValue.Text("all")}, null, tok), 23);
	bool rpcOk = badParse.contains("-32700") && badVer.contains("-32600") && badCmd.contains("-32601")
		&& conflict.contains("-32001") && internalErr.contains("-32603") && !internalErr.contains("-32001")
		&& mismatch.contains("-32602") && wipeOk.contains("\\"result\\": true")
		&& replay.contains("-32602") && st.n == 0 && disp.undoBarriers == 1 && !disp.history.canUndo && disp.revision == 2;
	Vector<JournalEntry> entries = disp.journal.entries();
	bool jOk = entries.length == 3 && entries[0].kind == JournalEventKind.Exec && entries[2].kind == JournalEventKind.Barrier
		&& JSON.asObject(incSpec.toJSONValue()) != null && incSpec.toJSON(true).contains("\\n")
		&& JSON.asArray(disp.journal.toJSONValue()) != null && disp.journal.toJSON(true).contains("\\n");
	Console.print(f"mcp:{rpcOk && jOk}");
}
""")
        self.assertEqual(lines, ["pools:true", "mcp:true"])

        # Verify @closes linear enforcement catches leaked Subscription at compile time (E0141).
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "LeakSub"
            pkg.mkdir()
            (pkg / "package.btrd").write_text("package LeakSub;\ndependency Library.Core;\n")
            (pkg / "Main.btrc").write_text(
                "import Library.Core.Reactive.Reactive;\n"
                "void main() {\n"
                "\tReactiveGraph g = ReactiveGraph();\n"
                "\tStateCell<i64> a = StateCell<i64>(g, 1);\n"
                "\tSubscription s = a.subscribe((v) => {});\n"
                "\tConsole.print(s.isActive);\n"
                "}\n"
            )
            res = build(pkg, td / "store", jobs=2)
            self.assertIsNone(res.executable)
            self.assertTrue(any("E0141" in d for d in res.diagnostics), res.diagnostics)

    def test_audit1_command_dispatcher_transaction_history_and_compression_polish(self):
        lines = _run_prog("""import Library.Core.Bytes.{BitStream, Bytes};
import Library.Core.Commands.Commands;
import Library.Core.Compression.{Brotli, CompressionError, Deflate, Gzip};
import Library.Core.Data.JSON;

class Counter { public i64 x = 0; public i64 y = 0; public Counter() {} }

void main() {
	// 1. CommandDispatcher.transaction: atomic journal + revision buffering, rollback, destructive rejection
	Counter c = Counter();
	CommandDispatcher d = CommandDispatcher(3, 500);
	d.register(CommandSpec("addX", "Add X", true, "dragX"), (JSONValue p) => {
		i64 prev = c.x; i64 nxt = prev + 1; c.x = nxt;
		return CommandOutcome(JSONValue.Int(nxt), () => { c.x = prev; }, () => { c.x = nxt; });
	});
	d.register(CommandSpec("addY", "Add Y", true, ""), (JSONValue p) => {
		i64 prev = c.y; i64 nxt = prev + 10; c.y = nxt;
		return CommandOutcome(JSONValue.Int(nxt), () => { c.y = prev; }, () => { c.y = nxt; });
	});
	d.register(CommandSpec("nuke", "Nuke", false, "", null, "File", "Nuke", "", "", true, false), (JSONValue p) => {
		c.x = 0; c.y = 0;
		return CommandOutcome(JSONValue.Bool(true));
	});
	JSONValue empty = JSONValue.Object(Map<string, JSONValue>());
	bool midUnbumped = false;
	d.transaction("both", () => {
		d.invoke("addX", empty, 100);
		d.invoke("addY", empty, 101);
		midUnbumped = d.revision == 0 && d.journal.length == 0 && d.isInTransaction;
	});
	bool txCommitOk = midUnbumped && !d.isInTransaction && d.revision == 1 && d.journal.length == 2
		&& d.history.undoCount == 1 && c.x == 1 && c.y == 10;
	// Rollback discards journal entries, revision bump, and reverts state
	bool rbCaught = false;
	try {
		d.transaction("failTx", () => {
			d.invoke("addX", empty, 200);
			d.invoke("addY", empty, 201);
			throw StateError("abort");
		});
	} catch (StateError e) { rbCaught = true; }
	bool txRollbackOk = rbCaught && !d.isInTransaction && d.revision == 1 && d.journal.length == 2
		&& d.history.undoCount == 1 && c.x == 1 && c.y == 10;
	// Destructive command rejected inside transaction with StateError (and prior step rolled back!)
	bool destRejected = false;
	try {
		d.transaction("badDest", () => {
			d.invoke("addX", empty, 300);
			d.invoke("nuke", empty, 301);
		});
	} catch (StateError e) { destRejected = true; }
	bool txDestOk = destRejected && !d.isInTransaction && d.revision == 1 && d.journal.length == 2 && c.x == 1;
	// Empty transaction does not bump revision
	d.transaction("noop", () => {});
	bool txEmptyOk = d.revision == 1 && d.journal.length == 2;
	// Undo reverts the committed compound transaction
	d.undo(400);
	bool txUndoOk = c.x == 0 && c.y == 0 && d.revision == 2;
	Console.print(f"tx:{txCommitOk && txRollbackOk && txDestOk && txEmptyOk && txUndoOk}");

	// 2. P0 #4 + P2 #4: negative window/depth rejected, timestamp==0 does NOT coalesce outside gesture, Deque eviction
	bool negWinErr = false;
	try {
		CommandHistory(10, -1);
	} catch (InvalidArgumentError e) {
		negWinErr = true;
	}
	bool negDepthErr = false;
	try {
		CommandHistory(-1, 100);
	} catch (InvalidArgumentError e) {
		negDepthErr = true;
	}
	CommandDispatcher d2 = CommandDispatcher(3, 5000);
	Counter c2 = Counter();
	d2.register(CommandSpec("drag", "Drag", true, "k"), (JSONValue p) => {
		i64 prev = c2.x;
		i64 nxt = prev + 1;
		c2.x = nxt;
		return CommandOutcome(JSONValue.Int(nxt), () => { c2.x = prev; }, () => { c2.x = nxt; });
	});
	// timestamp == 0 outside gesture MUST NOT coalesce
	d2.invoke("drag", empty, 0);
	d2.invoke("drag", empty, 0);
	bool noZeroCoal = d2.history.undoCount == 2;
	// timestamp == 0 inside explicit gesture DOES coalesce
	d2.history.beginGesture("k");
	d2.invoke("drag", empty, 0);
	d2.invoke("drag", empty, 0);
	d2.history.endGesture();
	bool gestureCoal = d2.history.undoCount == 3 && c2.x == 4;
	// Pushing 4th & 5th records evicts oldest O(1) from Deque keeping maxDepth == 3
	d2.invoke("drag", empty, 0);
	d2.invoke("drag", empty, 0);
	bool evictOk = d2.history.undoCount == 3 && c2.x == 6;
	// Rollback clears txBuffer even when an undoAction throws mid-rollback
	CommandHistory hThrow = CommandHistory();
	hThrow.beginTransaction("throw_rb");
	hThrow.push(CommandRecord(hThrow.allocateId(), "step", () => { throw StateError("undo boom"); }, () => {}));
	bool rbThrew = false;
	try {
		hThrow.rollbackTransaction();
	} catch (StateError e) {
		rbThrew = true;
	}
	hThrow.beginTransaction("clean_after");
	hThrow.commitTransaction();
	bool rbCleanupOk = rbThrew && hThrow.undoCount == 0 && !hThrow.isInTransaction;
	Console.print(f"hist:{negWinErr && negDepthErr && noZeroCoal && gestureCoal && evictOk && rbCleanupOk}");

	// 3. BitReader throws FormatError (no CompressionError dep), Deflate/Brotli catch FormatError -> CompressionError, Gzip rejects NUL filename, JSON.isNull
	BitReader emptyBr = BitReader(MemoryRange.allocate<u8>(0));
	bool brFmtErr = false;
	try {
		emptyBr.readBitsLSB(8);
	} catch (FormatError e) {
		brFmtErr = true;
	}
	bool defCompErr = false;
	try {
		Deflate.decompress(MemoryRange.allocate<u8>(0));
	} catch (CompressionError e) {
		defCompErr = true;
	}
	bool brCompErr = false;
	try {
		Brotli.decompress(Bytes.hexDecode("00"));
	} catch (CompressionError e) {
		brCompErr = true;
	}
	MemoryRange<u8> nulNameBytes = MemoryRange.allocate<u8>(3);
	nulNameBytes[0] = 'a';
	nulNameBytes[1] = 0;
	nulNameBytes[2] = 'b';
	bool gzNulErr = false;
	try {
		Gzip.compress("hi".toBytes(), string.fromBytes(nulNameBytes, 3));
	} catch (InvalidArgumentError e) {
		gzNulErr = true;
	}
	bool jsonNullOk = JSON.isNull(JSONValue.Null) && !JSON.isNull(JSONValue.Int(0)) && !JSON.isNull(JSONValue.Bool(false));
	Console.print(f"polish:{brFmtErr && defCompErr && brCompErr && gzNulErr && jsonNullOk}");
}
""")
        self.assertEqual(lines, ["tx:true", "hist:true", "polish:true"])

    def test_audit1_reactive_and_typed_command_schema(self):
        lines = _run_prog("""import Library.Core.Collections.WeightedCache;
import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Core.Reactive.Reactive;

class OptNode {
	public i64 tag;
	public OptNode(i64 tag) { self.tag = tag; }
}

void main() {
	// P0 #2: ComputedCell<i64?> and ComputedCell<OptNode?> cleanly hold & return null (non-flattening CellBox)
	ReactiveGraph g = ReactiveGraph();
	StateCell<bool> hasOpt = StateCell<bool>(g, false);
	ComputedCell<i64?> optInt = ComputedCell<i64?>(g, () => hasOpt.get() ? i64(42) : null);
	ComputedCell<OptNode?> optObj = ComputedCell<OptNode?>(g, () => hasOpt.get() ? OptNode(7) : null);
	bool optNullInit = optInt.get() == null && optInt.peek() == null && optObj.get() == null && optObj.peek() == null;
	hasOpt.set(true);
	OptNode? liveNode = optObj.get();
	bool optPresent = optInt.get() == 42 && liveNode != null && liveNode.tag == 7;
	hasOpt.set(false);
	bool optBackNull = optInt.get() == null && optObj.get() == null;
	Console.print(f"cellbox:{optNullInit && optPresent && optBackNull}");

	// P0 #3 & P1 #4: Kahn's epoch-stamped topological sort (dynamic diamond glitch-free) + destructor unregistration
	ReactiveGraph dg = ReactiveGraph();
	StateCell<bool> dFlag = StateCell<bool>(dg, false);
	StateCell<i64> dx = StateCell<i64>(dg, 1);
	ComputedCell<i64> dMid1 = ComputedCell<i64>(dg, () => dx.get() * 2);
	ComputedCell<i64> dMid2 = ComputedCell<i64>(dg, () => dMid1.get() + 1);
	ComputedCell<i64> dJoin = ComputedCell<i64>(dg, () => dFlag.get() ? (dx.get() + dMid2.get()) : dx.get());
	bool glitchFree = true;
	i64 leafRuns = 0;
	ComputedCell<i64> dLeaf = ComputedCell<i64>(dg, () => {
		leafRuns += 1;
		i64 xv = dx.get();
		i64 jv = dJoin.get();
		if (dFlag.peek() && jv != xv + (xv * 2 + 1)) {
			glitchFree = false;
		}
		return jv * 10 + xv;
	});
	Vector<i64> leafSeen = Vector<i64>();
	Subscription subLeaf = dLeaf.subscribe((v) => { leafSeen.push(v); });
	try {
		dFlag.set(true);
		leafRuns = 0;
		dx.set(5);
		dx.set(9);
	} finally {
		subLeaf.close();
	}
	bool dynDiamondOk = glitchFree && leafRuns == 2 && leafSeen.length == 3 && leafSeen[1] == 165 && leafSeen[2] == 289;
	i64 baseNodes = dg.nodeCount;
	{
		StateCell<i64> tmpS = StateCell<i64>(dg, 10);
		ComputedCell<i64> tmpC = ComputedCell<i64>(dg, () => dx.get() + tmpS.get());
		if (tmpC.get() != 19 || dg.nodeCount != baseNodes + 2) {
			dynDiamondOk = false;
		}
	}
	bool unregOk = dg.nodeCount == baseNodes;
	dx.set(10);

	// Audit #4 P2 #10: ComputedCell.subscribe & subscribeWeak must use peek() so notifications during
	// another ComputedCell's evaluation never record a spurious dependency on the notified cell.
	ReactiveGraph pg = ReactiveGraph();
	StateCell<i64> pSrc = StateCell<i64>(pg, 10);
	ComputedCell<i64> pComp = ComputedCell<i64>(pg, () => pSrc.get() * 2);
	Vector<i64> pSeenStrong = Vector<i64>();
	Vector<i64> pSeenWeak = Vector<i64>();
	OptNode weakOwner = OptNode(1);
	Subscription pSub1 = pComp.subscribe((v) => { pSeenStrong.push(v); });
	i64 evalRuns = 0;
	bool peekSubOk = false;
	try {
		Subscription pSub2 = pComp.subscribeWeak(weakOwner, (o, v) => { pSeenWeak.push(v + o.tag); });
		try {
			ComputedCell<i64> evaluator = ComputedCell<i64>(pg, () => {
				evalRuns += 1;
				if (evalRuns == 1) {
					pSrc.set(20);
				}
				return evalRuns;
			});
			pSrc.set(30);
			peekSubOk = evalRuns == 1 && evaluator.peek() == 1
				&& pSeenStrong.length == 2 && pSeenStrong[0] == 40 && pSeenStrong[1] == 60
				&& pSeenWeak.length == 2 && pSeenWeak[0] == 41 && pSeenWeak[1] == 61;
		} finally {
			pSub2.close();
		}
	} finally {
		pSub1.close();
	}

	// Audit #4 P1 #4: @send bulk MemoryRange operations (fill, tryFillRange, fillRange, tryCopyRange, copyRange, copyFrom).
	Task<bool> mrTask = spawn(() => {
		MemoryRange<u8> a = MemoryRange.allocate<u8>(8);
		MemoryRange<u8> b = MemoryRange.allocate<u8>(8);
		a.fill(3);
		bool tfOk = a.tryFillRange(7, 2, 4);
		a.fillRange(9, 6, 2);
		bool tcOk = b.tryCopyRange(0, a, 2, 6);
		b.copyRange(6, a, 0, 2);
		MemoryRange<u8> c = MemoryRange.allocate<u8>(8);
		c.copyFrom(b);
		return tfOk && tcOk && c[0] == 7 && c[3] == 7 && c[4] == 9 && c[6] == 3 && c[7] == 3;
	});
	bool mrSendOk = mrTask.join();
	Console.print(f"reactive:{dynDiamondOk && unregOk && peekSubOk && mrSendOk}");

	// P1 #1: Typed CommandSchema builder + full type validation (string/integer/number/boolean/object/array)
	CommandDispatcher d = CommandDispatcher();
	JSONValue typedSchema = CommandSchema()
		.param("path", ParamKind.String, true, "Target file")
		.param("count", ParamKind.Int, true)
		.param("gain", ParamKind.Number, false)
		.param("flag", ParamKind.Bool, false)
		.param("meta", ParamKind.Object, false)
		.param("tags", ParamKind.Array, false)
		.build();
	d.register(CommandSpec("typed.op", "Typed op", false, "", typedSchema), (JSONValue p) => CommandOutcome(JSONValue.Bool(true)));
	string okTyped = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 20, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a.txt\\", \\"count\\": 3, \\"gain\\": 1.5, \\"flag\\": true, \\"meta\\": {}, \\"tags\\": [1]}}}");
	string okIntAsNum = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 21, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a.txt\\", \\"count\\": 2, \\"gain\\": 4}}}");
	string badStr = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 22, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": 99, \\"count\\": 1}}}");
	string badInt = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 23, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a\\", \\"count\\": 1.5}}}");
	string badNum = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 24, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a\\", \\"count\\": 1, \\"gain\\": \\"hi\\"}}}");
	string badBool = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 25, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a\\", \\"count\\": 1, \\"flag\\": 1}}}");
	string badObj = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 26, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a\\", \\"count\\": 1, \\"meta\\": []}}}");
	string badArr = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 27, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"typed.op\\", \\"arguments\\": {\\"path\\": \\"a\\", \\"count\\": 1, \\"tags\\": {}}}}");
	bool dupParamErr = false;
	try {
		CommandSchema().param("a", ParamKind.String).param("a", ParamKind.Int);
	} catch (InvalidArgumentError e) {
		dupParamErr = true;
	}
	bool schemaTypedOk = okTyped.contains("\\"result\\": true")
		&& okIntAsNum.contains("\\"result\\": true")
		&& badStr.contains("-32602")
		&& badInt.contains("-32602")
		&& badNum.contains("-32602")
		&& badBool.contains("-32602")
		&& badObj.contains("-32602")
		&& badArr.contains("-32602")
		&& dupParamErr;
	Console.print(f"schema:{schemaTypedOk}");

	// Audit #4/#5: WeightedCache onEvict fires strictly after internal commit (safe under throw and re-entrant put/remove/clear).
	bool wcSoundOk = false;
	{
		WeightedCache<string, i64> wc1 = WeightedCache<string, i64>(8, (string k, i64 v) => {
			throw StateError(f"evict:{k}:{v}");
		});
		wc1.put("a", 1, 4);
		wc1.put("b", 2, 4);
		bool threwInsert = false;
		try {
			wc1.put("c", 3, 4);
		} catch (StateError e) {
			threwInsert = e.message() == "evict:a:1";
		}
		bool afterInsertOk = threwInsert && !wc1.has("a") && wc1.has("b") && wc1.has("c")
			&& wc1.peek("c") == 3 && wc1.length == 2 && wc1.totalWeight == 8 && wc1.evictions == 1;
		bool threwUpdate = false;
		try {
			wc1.put("b", 22, 6);
		} catch (StateError e) {
			threwUpdate = e.message() == "evict:c:3";
		}
		bool afterUpdateOk = threwUpdate && wc1.has("b") && wc1.peek("b") == 22 && !wc1.has("c")
			&& wc1.length == 1 && wc1.totalWeight == 6 && wc1.evictions == 2;

		Vector<string> reentLog = Vector<string>();
		WeightedCache<string, i64> wc2 = WeightedCache<string, i64>(10);
		wc2.onEvict = (string k, i64 v) => {
			reentLog.push(k);
			if (k == "k1") {
				wc2.put("reent", 99, 2);
			} else if (k == "k2") {
				wc2.remove("reent");
			}
		};
		wc2.put("k1", 1, 3);
		wc2.put("k2", 2, 3);
		wc2.put("k3", 3, 3);
		wc2.put("big", 800, 8);
		bool reentOk = reentLog.length == 3 && reentLog[0] == "k1" && reentLog[1] == "k2" && reentLog[2] == "k3"
			&& wc2.has("big") && wc2.peek("big") == 800 && !wc2.has("reent") && wc2.length == 1 && wc2.totalWeight == 8;
		wc2.onEvict = null;

		WeightedCache<string, i64> wc3 = WeightedCache<string, i64>(6);
		wc3.onEvict = (string k, i64 v) => {
			wc3.clear();
		};
		wc3.put("x", 1, 4);
		wc3.put("y", 2, 4);
		bool clearedOk = wc3.isEmpty && wc3.length == 0 && wc3.totalWeight == 0;
		wc3.onEvict = null;
		wc3.put("z", 7, 3);
		bool reuseAfterClear = wc3.length == 1 && wc3.totalWeight == 3 && wc3.peek("z") == 7;

		Vector<string> optIntLog = Vector<string>();
		WeightedCache<string, i64?> wcOptInt = WeightedCache<string, i64?>(8, (string k, i64? v) => {
			optIntLog.push(v == null ? f"{k}:null" : f"{k}:{v}");
		});
		wcOptInt.put("a", null, 4);
		wcOptInt.put("b", 5, 4);
		bool optIntPeekOk = wcOptInt.has("a") && wcOptInt.peek("a") == null && wcOptInt.peek("b") == 5;
		wcOptInt.put("c", null, 4);
		wcOptInt.put("d", 7, 8);
		bool optIntOk = optIntPeekOk && wcOptInt.evictions == 3 && wcOptInt.peek("d") == 7
			&& optIntLog.length == 3 && optIntLog[0] == "a:null" && optIntLog[1] == "b:5" && optIntLog[2] == "c:null";

		Vector<string> optObjLog = Vector<string>();
		WeightedCache<string, OptNode?> wcOptObj = WeightedCache<string, OptNode?>(8, (string k, OptNode? v) => {
			optObjLog.push(v == null ? f"{k}:null" : f"{k}:{v.tag}");
		});
		wcOptObj.put("n1", null, 4);
		wcOptObj.put("n2", OptNode(42), 4);
		wcOptObj.put("n3", OptNode(99), 4);
		wcOptObj.put("n2", null, 4);
		wcOptObj.put("n4", null, 8);
		bool optObjOk = wcOptObj.evictions == 3 && wcOptObj.has("n4") && wcOptObj.peek("n4") == null
			&& optObjLog.length == 3 && optObjLog[0] == "n1:null" && optObjLog[1] == "n3:99" && optObjLog[2] == "n2:null";

		wcSoundOk = afterInsertOk && afterUpdateOk && reentOk && clearedOk && reuseAfterClear && optIntOk && optObjOk;
	}
	Console.print(f"wc_sound:{wcSoundOk && Runtime.collectCycles() == 0}");
}
""")
        self.assertEqual(lines, ["cellbox:true", "reactive:true", "schema:true", "wc_sound:true"])

    def test_step19_weakref_specs_json_opt_and_24bit_codecs(self):
        lines = _run_prog("""import Library.Core.Bytes.{Bytes, CodecOps};
import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;

class BoxedItem { public string label; public BoxedItem(string label) { self.label = label; } }

@dsp u32? readDspU24(MemoryRange<u8> buf, i64 off) { return CodecOps.tryReadU24BE(buf, off); }

void main() {
	WeakRef<BoxedItem> wr = WeakRef<BoxedItem>();
	bool wrOk = !wr.isAlive && wr.value == null;
	{
		BoxedItem item = BoxedItem("alpha");
		wr.value = item;
		wrOk = wrOk && wr.isAlive && wr.value.label == "alpha";
	}
	wrOk = wrOk && !wr.isAlive && wr.value == null;
	CommandDispatcher disp = CommandDispatcher();
	disp.register(CommandSpec("file.open", "Open", false, "", null, "File", "Open...", "Primary+O"), (JSONValue p) => CommandOutcome(JSONValue.Null));
	disp.register(CommandSpec("edit.undo", "Undo", false, "", null, "Edit", "Undo", "Primary+Z"), (JSONValue p) => CommandOutcome(JSONValue.Null));
	Vector<CommandSpec> specs = disp.specs();
	bool specsOk = specs.length == 2 && specs[0].name == "file.open" && specs[0].shortcut == "Primary+O" && specs[1].name == "edit.undo";
	JSONValue? absent = null;
	Map<string, JSONValue>? fs = JSON.asObject(JSON.parse("{\\"s\\":\\"hi\\",\\"i\\":-7,\\"f\\":2.5,\\"b\\":true,\\"a\\":[1],\\"o\\":{},\\"n\\":null}"));
	bool jsonOk = fs != null && JSON.asString(absent) == null && JSON.asInt(absent) == null && JSON.asNumber(absent) == null
		&& JSON.asBool(absent) == null && JSON.asArray(absent) == null && JSON.asObject(absent) == null && !JSON.isNull(absent)
		&& JSON.isNull(fs["n"]) && JSON.asString(fs["s"]) == "hi" && JSON.asInt(fs["i"]) == -7 && JSON.asNumber(fs["f"]) == 2.5
		&& JSON.asBool(fs["b"]) == true && JSON.asArray(fs["a"]) != null && JSON.asObject(fs["o"]) != null && JSON.asString(fs["x"]) == null;
	MemoryRange<u8> buf = MemoryRange.allocate<u8>(12);
	CodecOps.writeU24LE(buf, 0, u32(0x123456)); CodecOps.writeU24BE(buf, 3, u32(0xABCDEF));
	CodecOps.writeI24LE(buf, 6, -8388608); CodecOps.writeI24BE(buf, 9, -1);
	ByteBuffer bb = ByteBuffer(); bb.writeI24LE(-12345); bb.writeI24BE(8388607); MemoryRange<u8> bbOut = bb.toMemoryRange();
	bool c24Ok = CodecOps.readU24LE(buf, 0) == u32(0x123456) && CodecOps.readU24BE(buf, 3) == u32(0xABCDEF)
		&& CodecOps.readI24LE(buf, 6) == -8388608 && CodecOps.readI24BE(buf, 9) == -1
		&& readDspU24(buf.slice(3, 3), 0) == u32(0xABCDEF) && readDspU24(buf.slice(0, 2), 0) == null
		&& readDspU24(buf, I64_MAX) == null && readDspU24(buf, I64_MAX - 1) == null && readDspU24(buf, -1) == null
		&& CodecOps.readI24LE(bbOut, 0) == -12345 && CodecOps.readI24BE(bbOut, 3) == 8388607;
	Console.print(f"step19:{wrOk && specsOk && jsonOk && c24Ok}");
}
""")
        self.assertEqual(lines, ["step19:true"])


if __name__ == "__main__":
    unittest.main()
