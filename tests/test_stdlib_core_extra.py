"""Comprehensive end-to-end tests for opt-in `Library.Core` subsystems and `.btrd` table packs.

Covers: Collections, Pools, Bytes, Math, Text, Data (Python `json.dumps` parity), Time (pre-1970
Hinnant dates), Compression (Python `zlib`/`gzip`/`zipfile` cross-interop + Brotli), Commands,
and Reactive (diamond glitch-freedom, cycle detection, `@weak` subscriptions, `@closes`).

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_core_extra.py
"""

import base64
import datetime
import gzip
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str, args: list[str] | None = None) -> tuple[list[str], float]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CoreExtraTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("CoreExtraTest", "Library.Core"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        t0 = time.perf_counter()
        proc = subprocess.run([res.executable, *(args or [])], capture_output=True, text=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if proc.returncode != 0:
            raise AssertionError(f"exit {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc.stdout.splitlines(), elapsed_ms


class TestStdlibCoreExtra(unittest.TestCase):
    def test_collections_all_and_weighted_cache_zero_cycles(self):
        lines, _ = _run_prog("""
import Library.Core.Collections.{Array, Deque, FlatIntMap, Heap, HandleTable, PersistentMap, WeightedCache, IntervalIndex, RangeMaximum};
@realtime i64 flatIntLookupRt(FlatIntMap m, i64 k) { return m.has(k) ? (m.get(k) || -1) : -1; }
@realtime bool flatIntRemoveRt(FlatIntMap m, i64 k) { return m.remove(k); }
@realtime void flatIntClearRt(FlatIntMap m) { m.clear(); }

class Payload {
	public i64 id;
	public Payload(i64 id) { self.id = id; }
}

void main() {
	// Array
	Array<i64> arr = Array<i64>(5, 3);
	arr[1] = 10; arr[4] = 20;
	i64 arrSum = 0;
	for x in arr { arrSum += x; }
	Array<i64> z = Array.zeroed<i64>(3);
	arr.copyRange(1, arr, 0, 3); // overlapping forward copy: [3, 3, 10, 3, 20]
	Console.print(f"arr:{arrSum}:{z[2]}:{arr[2]}:{arr.slice(1, 4).length}");

	// Deque wrap-around across growth
	Deque<i64> dq = Deque<i64>(4);
	for (i64 i = 0; i < 20; i += 1) {
		dq.pushBack(i);
		if ((i & 1) == 0) { dq.pushFront(-i - 1); }
	}
	i64 f0 = dq.popFront() || 0;
	i64 b0 = dq.popBack() || 0;
	Console.print(f"dq:{f0}:{b0}:{dq.length}");

	// Heap (min, max, custom comparator)
	Heap<i64> mh = Heap.minHeap<i64>();
	for (i64 i = 50; i >= 1; i -= 1) { mh.push(i); }
	bool sorted = true;
	for (i64 i = 1; i <= 50; i += 1) {
		i64? v = mh.pop();
		if (v == null || v != i) { sorted = false; }
	}
	Heap<string> custom = Heap<string>((a, b) => a.length < b.length ? -1 : (a.length > b.length ? 1 : 0));
	custom.push("longest"); custom.push("a"); custom.push("mid");
	Console.print(f"heap:{sorted}:{custom.pop() || \"\"}:{custom.pop() || \"\"}");

	// HandleTable generation invalidation & @realtime lookup
	HandleTable<string> ht = HandleTable<string>(4);
	Handle<string> h1 = ht.insert("v1");
	Handle<string> h2 = ht.insert("v2");
	string? rem = ht.remove(h1);
	Handle<string> h3 = ht.insert("v3");
	bool slotReused = h1.slot == h3.slot;
	bool genBumped = h3.generation == h1.generation + 1;
	Console.print(f"ht:{rem || \"\"}:{!ht.isValid(Handle<string>())}:{!ht.isValid(h1)}:{ht[h1] == null}:{ht[h3] || \"\"}:{slotReused && genBumped}:{ht.length}");

	// PersistentMap structural sharing & immutability
	PersistentMap<string, i64> m0 = PersistentMap<string, i64>();
	PersistentMap<string, i64> m1 = m0;
	for (i64 i = 0; i < 120; i += 1) { m1 = m1.set(f"k{i}", i); }
	PersistentMap<string, i64> m2 = m1.set("k50", 9999).remove("k10");
	Console.print(f"pm:{m0.length}:{m1.length}:{m2.length}:{m1[\"k50\"] || -1}:{m2.getOr(\"k50\", -1)}:{m1.has(\"k10\")}:{!m2.has(\"k10\")}");

	// WeightedCache LRU + O(1) eviction callback + zero ARC reference cycles
	{
		Vector<string> evictedKeys = Vector<string>();
		Vector<i64> evictedIds = Vector<i64>();
		WeightedCache<string, Payload> cache = WeightedCache<string, Payload>(10, (string k, Payload v) => {
			evictedKeys.push(k);
			evictedIds.push(v.id);
		});
		cache.put("a", Payload(1), 4);
		cache.put("b", Payload(2), 4);
		Payload? pa = cache["a"]; // promote 'a' so 'b' becomes LRU
		cache.put("c", Payload(3), 4); // evicts 'b' -> fires onEvict("b", 2)
		cache.remove("a"); // explicit remove must NOT fire onEvict
		cache.put("d", Payload(4), 6); // fits (4 + 6 = 10), no eviction
		cache.onEvict = (string k, Payload v) => { evictedKeys.push(f"cb2:{k}"); evictedIds.push(v.id); };
		bool hasCb = cache.onEvict != null;
		cache.put("e", Payload(5), 4); // evicts 'c' -> fires cb2
		cache.onEvict = null;
		cache.put("f", Payload(6), 6); // evicts 'd' with null callback (silent)
		bool okCache = hasCb && cache.onEvict == null && pa != null && pa.id == 1 && !cache.has("a") && !cache.has("b") && !cache.has("c")
			&& !cache.has("d") && cache.has("e") && cache.has("f") && cache.totalWeight == 10 && cache.evictions == 3
			&& evictedKeys.length == 2 && evictedKeys[0] == "b" && evictedIds[0] == 2
			&& evictedKeys[1] == "cb2:c" && evictedIds[1] == 3;
		Console.print(f"wc:{okCache}");
	}
	i64 cycles = Runtime.collectCycles();
	Console.print(f"wc_cycles:{cycles}");

	// IntervalIndex point & range overlap queries
	IntervalIndex<string> idx = IntervalIndex<string>();
	idx.insert(0, 10, "A");
	idx.insert(5, 20, "B");
	idx.insert(15, 25, "C");
	idx.insert(30, 40, "D");
	Console.print(f"ii:{idx.queryPoint(7).length}:{idx.queryPoint(17).length}:{idx.queryRange(12, 31).length}");

	// RangeMaximum @realtime query & update
	Vector<i64> initVals = [4, 2, 9, 1, 7, 5, 8, 3];
	RangeMaximum rm = RangeMaximum.fromValues(initVals);
	i64 q1 = rm.query(1, 6);
	rm.update(3, 100);
	i64 q2 = rm.query(2, 5);
	rm.update(2, -50);
	i64 q3 = rm.query(0, 3);
	Console.print(f"rm:{q1}:{q2}:{q3}:{rm[3] == 100}");
	// FlatIntMap preallocated @realtime get/has/remove/clear + backward-shift delete + auto-grow
	FlatIntMap fm = FlatIntMap(8);
	bool fmInitOk = fm.capacity == 8 && fm.isEmpty;
	for (i64 i = -40; i < 60; i += 1) { fm.put(i * 17, i * 3); }
	fm.put(0, 777); fm.put(I64_MIN, 11); fm.put(I64_MAX, 22);
	bool fmOk = fmInitOk && fm.capacity >= 128 && fm.length == 102 && flatIntLookupRt(fm, 0) == 777 && flatIntLookupRt(fm, I64_MIN) == 11 && flatIntLookupRt(fm, I64_MAX) == 22;
	for (i64 i = -40; i < 60; i += 2) { if (!flatIntRemoveRt(fm, i * 17)) { fmOk = false; } }
	for (i64 i = -39; i < 60; i += 2) { if (flatIntLookupRt(fm, i * 17) != i * 3) { fmOk = false; } }
	i64 capBeforeClear = fm.capacity;
	fmOk = fmOk && !flatIntRemoveRt(fm, 999999) && fm.length == 52 && flatIntLookupRt(fm, I64_MIN) == 11 && flatIntLookupRt(fm, I64_MAX) == 22;
	flatIntClearRt(fm);
	Console.print(f"fm:{fmOk && fm.isEmpty && fm.capacity == capBeforeClear && flatIntLookupRt(fm, I64_MIN) == -1}");
}
""")
        self.assertEqual(lines, [
            "arr:39:0:10:3", "dq:-19:19:28", "heap:true:a:mid", "ht:v1:true:true:true:v3:true:2",
            "pm:0:120:119:50:9999:true:true", "wc:true", "wc_cycles:0", "ii:2:2:3", "rm:9:100:4:true", "fm:true",
        ])

    def test_pools_all(self):
        lines, _ = _run_prog("""
import Library.Core.Pools.{Arena, BufferPool, RingWindow, SlabPool, SlotPool};
@realtime i64 findSlotRt(SlotPool<string> sp, i64 key) { return sp.findSlot(key); }

void main() {
	// ByteArena alignment, mark/rewind, tryAllocate/allocate OOM, reset
	ByteArena arena = ByteArena(64);
	var a1 = arena.tryAllocate(3, 1);
	i64 m = arena.mark();
	var a2 = arena.tryAllocate(10, 8);
	bool aligned = a1 != null && a2 != null && arena.used == 18;
	var oom = arena.tryAllocate(100, 8);
	bool allocOom = false;
	try {
		arena.allocate(100, 8);
	} catch (OutOfMemory e) {
		allocOom = true;
	}
	arena.rewind(m);
	bool rewound = arena.used == 3;
	var a3 = arena.allocate(4, 4);
	bool allocOk = a3.length == 4 && arena.used == 8;
	arena.reset();
	Console.print(f"arena:{aligned && allocOom && allocOk}:{oom == null}:{rewound}:{arena.used}:{arena.remaining}");

	// BufferPool bucketing, reuse, retention cap, .length
	BufferPool bp = BufferPool(512);
	var b1 = bp.acquire(100);
	var b2 = bp.acquire(200);
	bool r1 = bp.release(b1);
	bool r2 = bp.release(b2);
	var b3 = bp.acquire(300);
	bool r3 = bp.release(b3);
	var b4 = bp.acquire(90);
	Console.print(f"bp:{b1.length}:{r1 && r2 && !r3 && bp.length == 1}:{bp.reuseHits}:{b4.length}:{bp.retainedBytes}");

	// SlabPool O(1) acquire/release/full
	SlabPool<i64> slab = SlabPool<i64>(2);
	i64 s0 = slab.acquire(11);
	i64 s1 = slab.acquire(22);
	i64 sFull = slab.acquire(33);
	i64? rel = slab.release(s0);
	i64 s2 = slab.acquire(44);
	Console.print(f"slab:{sFull == -1}:{rel || 0}:{s2 == s0}:{slab.get(s2) || 0}:{slab.length}");

	// SlotPool residency, pinned window, stale generation drop, .length
	SlotPool<string> sp = SlotPool<string>(2);
	sp.setVisibleWindow(10, 12);
	var (sl0, g0) = sp.acquireSlot(10);
	var (sl1, g1) = sp.acquireSlot(11);
	bool c0 = sp.commit(sl0, g0, "page10");
	bool c1 = sp.commit(sl1, g1, "page11");
	// Both slots pinned in visible window -> acquireSlot(99) refuses eviction
	var (blocked, _) = sp.acquireSlot(99);
	// Scroll window to [11, 13): key 10 is now evictable!
	sp.setVisibleWindow(11, 13);
	var (sl2, g2) = sp.acquireSlot(12);
	// Stale commit with old generation g0 MUST be rejected!
	bool staleRejected = !sp.commit(sl0, g0, "stale10");
	bool freshOk = sp.commit(sl2, g2, "page12");
	Console.print(f"sp:{c0 && c1 && sp.length == 2 && findSlotRt(sp, 11) == sl1 && findSlotRt(sp, 12) == sl2 && findSlotRt(sp, 10) == -1}:{blocked == -1}:{sl2 == sl0}:{staleRejected}:{freshOk}:{sp.stateOf(sl2) == SlotResidency.Ready}");

	// RingWindow sliding eviction
	RingWindow<i64> rw = RingWindow<i64>(3);
	for (i64 i = 1; i <= 5; i += 1) { rw.push(i * 10); }
	Console.print(f"rw:{rw.length}:{rw.oldest() || 0}:{rw.newest() || 0}:{rw[1]}:{rw.totalPushed}");
}
""")
        self.assertEqual(lines, [
            "arena:true:true:true:0:64", "bp:128:true:1:128:256", "slab:true:11:true:44:2",
            "sp:true:true:true:true:true:true", "rw:3:30:50:40:5",
        ])

    def test_bytes_bits_bitstream_hashes_base64_and_math_python_cross_check(self):
        samples = [
            b"", b"a", b"ab", b"abc", b"123456789", b"The quick brown fox jumps over the lazy dog",
            bytes(range(64)), b"x" * 55, b"y" * 56, b"z" * 128,
        ]
        hex_inputs = [s.hex() for s in samples]
        big_a = (1 << 100) + 9876543210123456789
        big_b = (1 << 40) + 1234567890123

        lines, _ = _run_prog("""
import Library.Core.Bytes.{Base64, Bits, BitStream, ByteReader, Bytes, ByteWriter, CRC32, Fnv1a64, Hex};
import Library.Core.Math.{Int128, Random};

void main() {
	// ByteReader/ByteWriter LE/BE + float round-trip + negative capacity guard
	bool negCapErr = false;
	try { ByteWriter(-1); } catch (InvalidArgumentError e) { negCapErr = true; }
	ByteWriter bb = ByteWriter();
	bb.writeU8(0x42);
	bb.writeU16LE(0x1234); bb.writeU16BE(0x5678);
	bb.writeU32LE(0xDEADBEEF); bb.writeU32BE(0xCAFEBABE);
	bb.writeU64LE(0x0123456789ABCDEF); bb.writeU64BE(0xFEDCBA9876543210);
	bb.writeF32LE(f32(-12.25)); bb.writeF64LE(3.141592653589793);
	ByteReader br = ByteReader(bb.toMemoryRange());
	bool binOk = negCapErr && br.readU8() == 0x42 && br.readU16LE() == 0x1234 && br.readU16BE() == 0x5678
		&& br.readU32LE() == 0xDEADBEEF && br.readU32BE() == 0xCAFEBABE
		&& br.readU64LE() == 0x0123456789ABCDEF && br.readU64BE() == 0xFEDCBA9876543210
		&& br.readF32LE() == f32(-12.25) && br.readF64LE() == 3.141592653589793 && br.isEOF;
	Console.print(f"bin:{binOk}");

	// Bits Hacker's Delight + Math.nextPow2
	bool bitsOk = Bits.clz64(0) == 64 && Bits.clz64(1) == 63 && Bits.clz64(0x8000000000000000) == 0
		&& Bits.ctz64(0) == 64 && Bits.ctz64(1) == 0 && Bits.ctz64(0x8000000000000000) == 63
		&& Bits.popcount64(0xF0F0F0F0F0F0F0F0) == 32 && Bits.isPow2(4096) && !Bits.isPow2(4095)
		&& Math.nextPow2(1000) == 1024 && Bits.bswap32(0x12345678) == 0x78563412
		&& Bits.rotl32(0x12345678, 8) == 0x34567812 && Bits.rotr32(0x12345678, 8) == 0x78123456
		&& Bits.bitReverse8(0xB4) == 0x2D;
	Console.print(f"bits:{bitsOk}");

	// BitStream LSB & MSB round-trip
	BitWriter bwl = BitWriter();
	bwl.writeBitsLSB(0x5, 3); bwl.writeBitsLSB(0x1AB, 9); bwl.writeBitsLSB(0x3F, 6);
	BitReader brl = BitReader(bwl.finishLSB());
	bool lsbOk = brl.readBitsLSB(3) == 0x5 && brl.readBitsLSB(9) == 0x1AB && brl.readBitsLSB(6) == 0x3F;
	BitWriter bwm = BitWriter();
	bwm.writeBitsMSB(0x5, 3); bwm.writeBitsMSB(0x1AB, 9); bwm.writeBitsMSB(0x3F, 6);
	BitReader brm = BitReader(bwm.finishMSB());
	bool msbOk = brm.readBitsMSB(3) == 0x5 && brm.readBitsMSB(9) == 0x1AB && brm.readBitsMSB(6) == 0x3F;
	Console.print(f"bitstream:{lsbOk && msbOk}");

	// Strict branchless Base64 + Hex rejection and round-trip
	bool b64Reject = false;
	try { Base64.decode("Zg="); } catch (FormatError e) { b64Reject = true; }
	bool b64CanonReject = false;
	try { Base64.decode("AB=="); } catch (FormatError e) { b64CanonReject = true; }
	bool hexBadOdd = false;
	try { Hex.decode("abc"); } catch (FormatError e) { hexBadOdd = true; }
	bool hexBadChar = false;
	try { Hex.decode("zz"); } catch (FormatError e) { hexBadChar = true; }
	MemoryRange<u8> hexRaw = Hex.decode("DeAdBeEf");
	bool hexOk = hexBadOdd && hexBadChar && Hex.encode(hexRaw) == "deadbeef" && Hex.encodeUpper(hexRaw) == "DEADBEEF";
	Console.print(f"b64err:{b64Reject && b64CanonReject && hexOk}");

	// CRC32C Castagnoli official test vector ("123456789" -> 0xE3069283 = 3808858755)
	Console.print(f"crc32c:{CRC32.computeCString(\"123456789\")}");
	// FNV-1a 64-bit incremental vs one-shot
	Fnv1a64 fnv = Fnv1a64();
	fnv.updateString("foo"); fnv.updateString("bar");
	Console.print(f"fnv:{fnv.finish() == Fnv1a64.hashString(\"foobar\")}:{Fnv1a64.hashString(\"foobar\")}");

	// Int128 / UInt128 arithmetic vs Python
	UInt128 a = UInt128.one().shl(100) + UInt128.fromU64(9876543210123456789);
	UInt128 b = UInt128.one().shl(40) + UInt128.fromU64(1234567890123);
	var (q, r) = a.divRem(b);
	Int128 sn = -Int128.fromI64(1000000000000) * Int128.fromI64(1000000000000);
	Console.print(f"u128:{q.toString()}:{r.toString()}:{(q * b + r) == a}:{sn.toString()}");

	// Random determinism & shuffle
	PCG32 r1 = PCG32(12345, 6789);
	PCG32 r2 = PCG32(12345, 6789);
	bool det = r1.nextU64() == r2.nextU64() && r1.nextF64() == r2.nextF64();
	Vector<i64> deck = [0, 1, 2, 3, 4, 5, 6, 7];
	r1.shuffle(deck);
	i64 sum = 0;
	for x in deck { sum += x; }
	SplitMix64 sm = SplitMix64(99);
	f64 u = sm.nextF64();
	Console.print(f"rng:{det}:{sum == 28}:{u >= 0.0 && u < 1.0}");

	// Cross-check every hex input arg for Base64, Hex, CRC32
	Vector<string> args = Runtime.args();
	for (i64 i = 1; i < args.length; i += 1) {
		MemoryRange<u8> raw = Hex.decode(args[i]);
		string b64s = Base64.encode(raw, false, true);
		string b64u = Base64.encode(raw, true, false);
		bool rt = Base64.decode(b64s, false, true) == raw && Base64.decode(b64u, true, false) == raw && Hex.encode(raw) == args[i];
		u32 crc = CRC32.compute(raw);
		Console.print(f"vec:{rt}:{b64s}:{b64u}:{crc}");
	}
}
""", args=hex_inputs)

        self.assertEqual(lines[0], "bin:true")
        self.assertEqual(lines[1], "bits:true")
        self.assertEqual(lines[2], "bitstream:true")
        self.assertEqual(lines[3], "b64err:true")
        self.assertEqual(lines[4], "crc32c:3808858755")
        exp_fnv = 14695981039346656037
        for b in b"foobar":
            exp_fnv = ((exp_fnv ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(lines[5], f"fnv:true:{exp_fnv}")
        self.assertEqual(lines[6], f"u128:{big_a // big_b}:{big_a % big_b}:true:{-10**24}")
        self.assertEqual(lines[7], "rng:true:true:true")
        for idx, raw in enumerate(samples):
            exp_b64 = base64.b64encode(raw).decode("ascii")
            exp_url = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
            exp_crc = zlib.crc32(raw) & 0xFFFFFFFF
            self.assertEqual(lines[8 + idx], f"vec:true:{exp_b64}:{exp_url}:{exp_crc}")

    def test_text_utf8_unicode_plurals_glob_and_regex_redos(self):
        lines, elapsed_ms = _run_prog("""
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.ByteReader;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Core.Text.Locale;
import Library.Core.Text.UTF8;
import Library.Core.Text.Unicode;
import Library.Core.Text.Plurals;
import Library.Core.Text.Glob;
import Library.Core.Text.Regex;

void main() {
	// UTF8 strict validation + Unicode §3.9 maximal-subpart lossy + UTF-16LE surrogate pairs + Locale
	MemoryRange<u8> overlong = Hex.decode("c080");
	MemoryRange<u8> surr = Hex.decode("eda080");
	MemoryRange<u8> oob = Hex.decode("f4908080");
	StringBuilder emSb = StringBuilder();
	emSb.append("Hi "); emSb.appendChar(0x1F600); emSb.appendChar(0x4E2D);
	string em = emSb.toString();
	MemoryRange<u8> u16 = UTF8.encodeUTF16LE(em);
	MemoryRange<u16> u16z = UTF8.encodeUTF16UnitsNullTerminated(em);
	bool maxSubpartOk = UTF8.toCodePoints(UTF8.decodeLossy(Hex.decode("e282"))).length == 1
		&& UTF8.toCodePoints(UTF8.decodeLossy(Hex.decode("f09f98"))).length == 1
		&& UTF8.toCodePoints(UTF8.decodeLossy(Hex.decode("e08080"))).length == 3
		&& UTF8.toCodePoints(UTF8.decodeLossy(surr)).length == 3
		&& UTF8.decodeUTF16UnitsNullTerminated(u16z) == em
		&& UTF8.encode(0x41).length == 1 && UTF8.encode(0x00E9).length == 2
		&& UTF8.encode(0x4E2D).length == 3 && UTF8.encode(0x1F600).length == 4
		&& Locale.normalizeTag("en_us") == "en-US"
		&& Locale.normalizeTag("zh_hant_tw") == "zh-Hant-TW"
		&& Locale.normalizeTag("") == ""
		&& Locale.normalizeTag("__--") == ""
		&& Locale.normalizeTag("--en__US--") == "en-US";
	Console.print(f"utf8:{!UTF8.isValid(overlong)}:{!UTF8.isValid(surr)}:{!UTF8.isValid(oob)}:{UTF8.isValidString(em)}:{UTF8.codePointCount(em)}:{UTF8.decodeUTF16LE(u16) == em}:{UTF8.toCodePoints(UTF8.decodeLossy(overlong))[0] == 0xFFFD && maxSubpartOk}");

	// Unicode properties, case folding, display width, NFC/NFD, grapheme clusters
	StringBuilder decSb = StringBuilder();
	decSb.append("caf"); decSb.appendChar(0x0065); decSb.appendChar(0x0301);
	string nfdCafe = decSb.toString();
	StringBuilder hangul = StringBuilder();
	hangul.appendChar(0xD55C); hangul.appendChar(0xAE00); // 한글
	string hStr = hangul.toString();
	// Grapheme: CRLF + e-acute(decomposed) + ZWJ emoji family + US flag pair = 4 clusters!
	StringBuilder gsb = StringBuilder();
	gsb.append("\\r\\n");
	gsb.appendChar(0x0065); gsb.appendChar(0x0301);
	gsb.appendChar(0x1F469); gsb.appendChar(0x200D); gsb.appendChar(0x1F680);
	gsb.appendChar(0x1F1FA); gsb.appendChar(0x1F1F8);
	Console.print(f"uni:{Unicode.isLetter(0x03A9)}:{Unicode.isDigit(55)}:{Unicode.isWhitespace(0x3000)}:{Unicode.toLower(\"CAFÉ\") == \"café\"}:{Unicode.toUpper(\"café\") == \"CAFÉ\"}:{Unicode.displayWidth(em)}:{Unicode.normalizeNFC(nfdCafe) == \"café\"}:{Unicode.normalizeNFC(Unicode.normalizeNFD(hStr)) == hStr}:{Unicode.graphemeCount(gsb.toString())}");

	// CLDR Plurals across families
	bool plOk = Plurals.pluralCategory("en-US", 1) == PluralCategory.One && Plurals.pluralCategory("en-US", 0) == PluralCategory.Other
		&& Plurals.pluralCategory("fr", 0) == PluralCategory.One && Plurals.pluralCategory("zh", 1) == PluralCategory.Other
		&& Plurals.pluralCategory("ru", 1) == PluralCategory.One && Plurals.pluralCategory("ru", 2) == PluralCategory.Few
		&& Plurals.pluralCategory("ru", 5) == PluralCategory.Many && Plurals.pluralCategory("ru", 11) == PluralCategory.Many
		&& Plurals.pluralCategory("ru", 21) == PluralCategory.One && Plurals.pluralCategory("pl", 2) == PluralCategory.Few
		&& Plurals.pluralCategory("pl", 12) == PluralCategory.Many && Plurals.pluralCategory("cs", 3) == PluralCategory.Few
		&& Plurals.pluralCategory("ar", 0) == PluralCategory.Zero && Plurals.pluralCategory("ar", 2) == PluralCategory.Two
		&& Plurals.pluralCategory("ar", 5) == PluralCategory.Few && Plurals.pluralCategory("ar", 15) == PluralCategory.Many
		&& Plurals.pluralCategory("cy", 6) == PluralCategory.Many && Plurals.pluralCategory("lt", 22) == PluralCategory.Few;
	Console.print(f"plurals:{plOk}");

	// Glob
	bool globOk = Glob.matchPath("src/**/*.btrc", "src/a/b/c.btrc")
		&& Glob.matchPath("src/**/*.btrc", "src/c.btrc")
		&& !Glob.matchPath("src/*.btrc", "src/a/c.btrc")
		&& Glob.match("file_[0-9][!a-z].txt", "file_7X.txt")
		&& !Glob.match("file_[0-9][!a-z].txt", "file_7x.txt")
		&& !Glob.match("*a*a*a*a*a*b", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
	Console.print(f"glob:{globOk}");

	// Regex features + Thompson NFA ReDoS immunity: a?^25 a^25 on a^25!
	Regex re1 = Regex.compile("^[a-z]+([0-9]{2,4})|(foo|bar)$");
	Regex reHex = Regex.compile("[[:xdigit:]]+");
	Regex reWs = Regex.compile("\\\\s+");
	Regex redos = Regex.compile("a?".repeat(25) + "a".repeat(25));
	string a25 = "a".repeat(25);
	string a24b = "a".repeat(24) + "b";
	var mf = reHex.find("zz 0xDEADBEEF!");
	Console.print(f"regex:{re1.isMatch(\"abc123\")}:{re1.isMatch(\"xyz bar\")}:{!re1.isMatch(\"NOPE\")}:{mf != null && mf.text == \"0\"}:{reHex.findAll(\"g 1a f9 z\").length}:{reWs.replaceAll(\"a   b\\tc\", \"-\")}:{redos.isMatch(a25)}:{!redos.isMatch(a24b)}");
}
""")
        self.assertEqual(lines, [
            "utf8:true:true:true:true:5:true:true", "uni:true:true:true:true:true:7:true:true:4",
            "plurals:true", "glob:true", "regex:true:true:true:true:2:a-b-c:true:true",
        ])
        # Full binary including Thompson NFA a?^25 a^25 must avoid exponential backtracking (2^25 steps).
        self.assertLess(elapsed_ms, 5000.0)

    def test_json_python_parity_toml_and_time_pre1970(self):
        # Verify exact Python json.dumps parity across compact, indented, sorted, and ensure_ascii modes.
        py_obj = {
            "z": [1, 2.5, True, False, None, "café 😀\n\t\"\\"],
            "a": {"nested": [], "empty": {}, "zero": 0, "floatInt": 1.0},
            "m": "plain",
        }
        exp_compact_ascii = json.dumps(py_obj, sort_keys=True, ensure_ascii=True)
        exp_indent_utf8 = json.dumps(py_obj, sort_keys=True, indent=2, ensure_ascii=False)
        exp_indent_ascii = json.dumps(py_obj, sort_keys=True, indent=2, ensure_ascii=True)

        # Pre-1970 + modern UTC timestamps verified against Python datetime
        test_dates = [
            (1969, 12, 31, 23, 59, 59), (1969, 12, 31, 0, 0, 0), (1960, 2, 29, 12, 30, 45),
            (1900, 3, 1, 0, 0, 0), (1970, 1, 1, 0, 0, 0), (2000, 2, 29, 6, 15, 0), (2026, 12, 22, 20, 48, 46),
        ]
        ts_args = [str(int(datetime.datetime(*d, tzinfo=datetime.timezone.utc).timestamp())) for d in test_dates]

        lines, _ = _run_prog("""
import Library.Core.Data.{JSON, JSONTape, TOML, TOMLTape};
import Library.Core.Time.{DateTime, Duration, Timer};

void main() {
	Vector<string> args = Runtime.args();
	JSONValue parsed = JSON.parse(args[1]);
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = -1, escapeNonAscii = true));
	Console.print("IND_UTF8_BEGIN");
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = 2, escapeNonAscii = false));
	Console.print("IND_ASCII_BEGIN");
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = 2, escapeNonAscii = true));
	Console.print("IND_END");

	// Strict RFC 8259 rejections + JSONTape.findPath
	bool bad0 = false; try { JSON.parse("01"); } catch (FormatError e) { bad0 = true; }
	bool bad1 = false; try { JSON.parse("[1,]"); } catch (FormatError e) { bad1 = true; }
	bool bad2 = false; try { JSON.parse("\\"\\\\uD800\\""); } catch (FormatError e) { bad2 = true; }
	bool bad3 = false; try { JSON.parse("[[[1]]]", 2); } catch (FormatError e) { bad3 = true; }
	JSONTape jt = JSONTape.parse("{\\"server\\": {\\"port\\": 8080, \\"port\\": 9090}, \\"arr\\": [10, 20], \\"name\\": \\"ok\\"}");
	i64? portNode = jt.findPath("server.port");
	i64? missNode = jt.findPath("server.missing");
	i64? arrNode = jt.findField(0, "arr");
	i64? arrElem1 = arrNode != null ? jt.elementAt(arrNode, 1) : null;
	TOMLTape tt = TOMLTape.parse("[srv]\\nport = 8080\\nvals = [3, 4]\\n");
	i64? tPort = tt.findPath("srv.port");
	i64? tVals = tt.findPath("srv.vals");
	i64? tElem0 = tVals != null ? tt.elementAt(tVals, 0) : null;
	bool jtPathOk = portNode != null && jt.intAt(portNode) == 9090 && missNode == null
		&& arrNode != null && arrElem1 != null && jt.intAt(arrElem1) == 20 && jt.elementAt(arrNode, 5) == null && jt.findField(0, "none") == null
		&& tPort != null && tt.intAt(tPort) == 8080 && tt.findPath("srv.nope") == null
		&& tVals != null && tElem0 != null && tt.intAt(tElem0) == 3 && tt.elementAt(tVals, 5) == null && tt.findField(0, "none") == null;
	Console.print(f"json_err:{bad0 && bad1 && bad2 && bad3 && jtPathOk}");

	// Strict TOML v1.0 parser + extractors + TOML.stringify round-trip
	string doc = "# header\\nname = \\"btrc\\"\\nhex = 0xDEAD_BEEF\\noct = 0o755\\nbin = 0b1010_0101\\npi = 3.14_15\\nlit = 'c:\\\\raw'\\nml = \\"\\"\\"\\nline1\\nline2\\"\\"\\"\\ninline = { a = 1, b = true }\\n[a.b]\\narr = [1, 2, 3,]\\n[[gen]]\\nmod = \\"One\\"\\n[[gen]]\\nmod = \\"Two\\"\\n";
	Map<string, TOMLValue> t = TOML.parse(doc);
	bool tomlOk = t.has("name") && t.has("hex") && t.has("oct") && t.has("bin") && t.has("pi")
		&& t.has("lit") && t.has("ml") && t.has("inline") && t.has("a") && t.has("gen");
	TOMLValue? vHex = t["hex"]; TOMLValue? vGen = t["gen"]; TOMLValue? vName = t["name"];
	TOMLValue? vPi = t["pi"]; TOMLValue? vInl = t["inline"];
	i64 hexVal = vHex != null ? (TOML.asInt(vHex) || 0) : 0;
	Vector<TOMLValue>? genArr = vGen != null ? TOML.asArray(vGen) : null;
	i64 genLen = genArr != null ? genArr.length : 0;
	string tName = vName != null ? (TOML.asString(vName) || "") : "";
	f64 tPi = vPi != null ? (TOML.asFloat(vPi) || 0.0) : 0.0;
	Map<string, TOMLValue>? tInline = vInl != null ? TOML.asTable(vInl) : null;
	TOMLValue? vInlB = tInline != null ? tInline["b"] : null;
	bool tInlineB = vInlB != null && TOML.asBool(vInlB) == true;
	Map<string, TOMLValue> rt = TOML.parse(TOML.stringify(t, sortKeys = true));
	TOMLValue? rName = rt["name"]; TOMLValue? rHex = rt["hex"]; TOMLValue? rGenVal = rt["gen"];
	Vector<TOMLValue>? rGen = rGenVal != null ? TOML.asArray(rGenVal) : null;
	bool rtOk = tName == "btrc" && Math.absFloat(tPi - 3.1415) < 1e-9 && tInlineB
		&& rName != null && (TOML.asString(rName) || "") == "btrc"
		&& rHex != null && (TOML.asInt(rHex) || 0) == 0xDEADBEEF
		&& rGen != null && rGen.length == 2;
	bool dupReject = false;
	try { TOML.parse("k = 1\\nk = 2\\n"); } catch (FormatError e) { dupReject = true; }
	Console.print(f"toml:{tomlOk && rtOk}:{hexVal == 0xDEADBEEF}:{genLen}:{dupReject}");

	// Duration + Timer
	ManualClock clk = ManualClock(0);
	Stopwatch sw = Stopwatch.startNew(clk.source());
	BudgetTimer bt = BudgetTimer(Duration.fromMillis(16), clk.source());
	Deadline dl = Deadline.after(Duration.fromMillis(10), clk.source());
	clk.advance(Duration.fromMillis(8));
	bool midOk = sw.elapsed() == Duration.fromMillis(8) && !bt.isExpired && bt.remaining() == Duration.fromMillis(8) && !dl.isExpired;
	clk.advance(Duration.fromMillis(10));
	Deadline dl2 = Deadline(dl.deadlineNanos, ManualClock(999).source());
	Map<Deadline, i64> dlMap = Map<Deadline, i64>();
	dlMap[dl] = 11;
	bool dlHit = dlMap[dl2] == 11;
	dlMap[dl2] = 22;
	bool dlMapOk = dl == dl2 && dl.hashCode() == dl2.hashCode() && dlHit && dlMap[dl] == 22 && dlMap.length == 1;
	bool endOk = bt.isExpired && dl.isExpired && dlMapOk && (Duration.fromMillis(1500).toString() == "1.5s");
	Console.print(f"time_helpers:{midOk && endOk}");

	// Pre-1970 + leap-year Hinnant DateTime checks + read-only properties + operator +/-
	bool leapOk = !DateTime.isLeapYear(1900) && DateTime.isLeapYear(2000) && DateTime.isLeapYear(1600) && DateTime.isLeapYear(1960);
	DateTime tz = DateTime.parseISO8601("2026-12-22T22:48:46.25+02:00");
	DateTime tzPlus = tz + Duration.fromSeconds(60);
	bool dtOpsOk = (tzPlus - tz) == Duration.fromSeconds(60)
		&& tz.year == 2026 && tz.month == 12 && tz.day == 22 && tz.hour == 20 && tz.minute == 48 && tz.second == 46 && tz.nanosecond == 250000000;
	Console.print(f"dt_meta:{leapOk && dtOpsOk}:{tz.formatISO8601()}");
	for (i64 i = 2; i < args.length; i += 1) {
		i64 ts = args[i].parseI64() || 0;
		DateTime dt = DateTime.fromUnixSeconds(ts);
		string iso = dt.formatISO8601();
		DateTime back = DateTime.parseISO8601(iso);
		Console.print(f"dt:{iso}:{back.toUnixSeconds() == ts}:{dt.dayOfWeek()}");
	}
}
""", args=[exp_compact_ascii, *ts_args])

        self.assertEqual(lines[0], exp_compact_ascii)
        i_u8 = lines.index("IND_UTF8_BEGIN")
        i_asc = lines.index("IND_ASCII_BEGIN")
        i_end = lines.index("IND_END")
        self.assertEqual("\n".join(lines[i_u8 + 1:i_asc]), exp_indent_utf8)
        self.assertEqual("\n".join(lines[i_asc + 1:i_end]), exp_indent_ascii)
        tail = lines[i_end + 1:]
        self.assertEqual(tail[:4], ["json_err:true", "toml:true:true:2:true", "time_helpers:true", "dt_meta:true:2026-12-22T20:48:46.25Z"])
        for idx, d in enumerate(test_dates):
            dt_py = datetime.datetime(*d, tzinfo=datetime.timezone.utc)
            exp_iso = dt_py.strftime("%Y-%m-%dT%H:%M:%SZ")
            # Python weekday(): Mon=0..Sun=6 -> Sun=0..Sat=6 is (weekday + 1) % 7
            exp_dow = (dt_py.weekday() + 1) % 7
            self.assertEqual(tail[4 + idx], f"dt:{exp_iso}:true:{exp_dow}")

    def test_compression_python_zlib_gzip_zipfile_interop_and_brotli(self):
        payload = (
            b"btrc pure compression interop test! " * 30
            + bytes(range(256))
            + b"AAAAABBBBBCCCCCDDDDDEEEEE" * 10
        )
        # Produce raw Deflate streams from Python in all 3 RFC 1951 block modes: stored, fixed, dynamic!
        c_stored = zlib.compressobj(0, zlib.DEFLATED, -15)
        raw_stored = c_stored.compress(payload) + c_stored.flush()
        c_fixed = zlib.compressobj(6, zlib.DEFLATED, -15, 8, zlib.Z_FIXED)
        raw_fixed = c_fixed.compress(payload) + c_fixed.flush()
        c_dyn = zlib.compressobj(9, zlib.DEFLATED, -15)
        raw_dyn = c_dyn.compress(payload) + c_dyn.flush()

        py_zlib = zlib.compress(payload, level=9)
        py_gzip = gzip.compress(payload)

        # Build a multi-entry JAR/ZIP archive with Python zipfile (both STORED and DEFLATED)
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n", compress_type=zipfile.ZIP_STORED)
            zf.writestr("pkg/Data.bin", payload, compress_type=zipfile.ZIP_DEFLATED)
        py_zip = zbuf.getvalue()

        lines, _ = _run_prog("""
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.ByteReader;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Core.Compression.{Adler32, Brotli, CompressionError, Deflate, Gzip, Zip, Zlib};

@realtime u32 adlerComputeRt(MemoryRange<u8> data) { return Adler32.compute(data); }

void main() {
	Vector<string> args = Runtime.args();
	MemoryRange<u8> orig = Hex.decode(args[1]);
	MemoryRange<u8> pStored = Hex.decode(args[2]);
	MemoryRange<u8> pFixed = Hex.decode(args[3]);
	MemoryRange<u8> pDyn = Hex.decode(args[4]);
	MemoryRange<u8> pZlib = Hex.decode(args[5]);
	MemoryRange<u8> pGzip = Hex.decode(args[6]);
	MemoryRange<u8> pZip = Hex.decode(args[7]);

	// Decode all Python-generated streams
	Console.print(f"adler:{Adler32.compute(orig)}");
	Console.print(f"py_stored:{Deflate.decompress(pStored) == orig}");
	Console.print(f"py_fixed:{Deflate.decompress(pFixed) == orig}");
	Console.print(f"py_dyn:{Deflate.decompress(pDyn) == orig}");
	Console.print(f"py_zlib:{Zlib.decompress(pZlib) == orig}");
	Console.print(f"py_gzip:{Gzip.decompress(pGzip) == orig}");
	ZipReader zr = ZipReader.open(pZip);
	bool pyZipOk = zr.length == 2
		&& zr.readText("META-INF/MANIFEST.MF") == "Manifest-Version: 1.0\\n"
		&& zr.readEntry("pkg/Data.bin") == orig;
	Console.print(f"py_zip:{pyZipOk}");

	// Emit btrc-compressed streams for Python to verify!
	Console.print("OUT_DEF:" + Hex.encode(Deflate.compress(orig)));
	Console.print("OUT_ZLIB:" + Hex.encode(Zlib.compress(orig)));
	Console.print("OUT_GZIP:" + Hex.encode(Gzip.compress(orig, "payload.bin")));
	ZipWriter zw = ZipWriter();
	zw.addText("hello.txt", "Hello from btrc ZipWriter!", false);
	zw.addEntry("blob.bin", orig, true);
	Console.print("OUT_ZIP:" + Hex.encode(zw.finish()));

	// Brotli round-trip + decompression bomb guards on Gzip, Zlib, Brotli
	MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
	bool brEmpty = Brotli.decompress(Brotli.compress(empty)).length == 0;
	MemoryRange<u8> brOrig = Brotli.compress(orig);
	bool brFull = Brotli.decompress(brOrig) == orig;
	MemoryRange<u8> lowEnt = "AAABBBCCCAAABBBCCCAAABBBCCCAAABBBCCC".toBytes();
	MemoryRange<u8> brLow = Brotli.compress(lowEnt);
	bool brHuff = Brotli.decompress(brLow) == lowEnt && brLow.length < lowEnt.length;
	bool gzBomb = false; try { Gzip.decompress(pGzip, 16); } catch (CompressionError e) { gzBomb = true; }
	bool zlBomb = false; try { Zlib.decompress(pZlib, 16); } catch (CompressionError e) { zlBomb = true; }
	bool brBomb = false; try { Brotli.decompress(brOrig, 16); } catch (CompressionError e) { brBomb = true; }
	bool brHuffBomb = false; try { Brotli.decompress(brLow, 16); } catch (CompressionError e) { brHuffBomb = true; }
	bool defNeg = false; try { Deflate.decompress(pStored, -1); } catch (InvalidArgumentError e) { defNeg = true; }
	bool gzNeg = false; try { Gzip.decompress(pGzip, -5); } catch (InvalidArgumentError e) { gzNeg = true; }
	bool zlNeg = false; try { Zlib.decompress(pZlib, -1); } catch (InvalidArgumentError e) { zlNeg = true; }
	bool brNeg = false; try { Brotli.decompress(brOrig, -2); } catch (InvalidArgumentError e) { brNeg = true; }
	Console.print(f"brotli:{brEmpty && brFull && brHuff && gzBomb && zlBomb && brBomb && brHuffBomb && defNeg && gzNeg && zlNeg && brNeg}");
}
""", args=[payload.hex(), raw_stored.hex(), raw_fixed.hex(), raw_dyn.hex(), py_zlib.hex(), py_gzip.hex(), py_zip.hex()])

        self.assertEqual(lines[0], f"adler:{zlib.adler32(payload) & 0xFFFFFFFF}")
        self.assertEqual(lines[1], "py_stored:true")
        self.assertEqual(lines[2], "py_fixed:true")
        self.assertEqual(lines[3], "py_dyn:true")
        self.assertEqual(lines[4], "py_zlib:true")
        self.assertEqual(lines[5], "py_gzip:true")
        self.assertEqual(lines[6], "py_zip:true")

        out_def = bytes.fromhex(lines[7].removeprefix("OUT_DEF:"))
        out_zlib = bytes.fromhex(lines[8].removeprefix("OUT_ZLIB:"))
        out_gzip = bytes.fromhex(lines[9].removeprefix("OUT_GZIP:"))
        out_zip = bytes.fromhex(lines[10].removeprefix("OUT_ZIP:"))
        self.assertEqual(lines[11], "brotli:true")

        self.assertEqual(zlib.decompress(out_def, -15), payload)
        self.assertLess(len(out_def), len(payload))
        self.assertEqual(zlib.decompress(out_zlib), payload)
        self.assertEqual(gzip.decompress(out_gzip), payload)
        with zipfile.ZipFile(io.BytesIO(out_zip), "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(zf.read("hello.txt"), b"Hello from btrc ZipWriter!")
            self.assertEqual(zf.read("blob.bin"), payload)

    def test_commands_and_reactive_diamond_weak_cycle(self):
        lines, _ = _run_prog("""
import Library.Core.Data.JSON;
import Library.Core.Commands.Commands;
import Library.Core.Reactive.Reactive;

class DocState { public i64 x = 0; public i64 y = 0; public DocState() {} }
class WeakListener { public Vector<i64> log; public WeakListener(Vector<i64> log) { self.log = log; } }

void main() {
	DocState doc = DocState();
	CommandDispatcher disp = CommandDispatcher(64, 500);
	disp.register(CommandSpec("moveX", "Move X", true, "dragX"), (JSONValue p) => {
		i64 prev = doc.x; i64 next = prev;
		Map<string, JSONValue>? f = JSON.asObject(p);
		JSONValue? xv = f != null ? f["x"] : null;
		if (xv != null) { next = JSON.asInt(xv) || prev; }
		doc.x = next;
		return CommandOutcome(JSONValue.Int(next), () => { doc.x = prev; }, () => { doc.x = next; });
	});
	disp.register(CommandSpec("moveY", "Move Y", true, ""), (JSONValue p) => {
		i64 prev = doc.y; i64 next = prev;
		Map<string, JSONValue>? f = JSON.asObject(p);
		JSONValue? yv = f != null ? f["y"] : null;
		if (yv != null) { next = JSON.asInt(yv) || prev; }
		doc.y = next;
		return CommandOutcome(JSONValue.Int(next), () => { doc.y = prev; }, () => { doc.y = next; });
	});
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 1, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveX\\", \\"arguments\\": {\\"x\\": 10}}}", 100);
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 2, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveX\\", \\"arguments\\": {\\"x\\": 25}}}", 200);
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 3, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveX\\", \\"arguments\\": {\\"x\\": 40}}}", 300);
	bool coalOk = doc.x == 40 && disp.history.undoCount == 1;
	disp.history.beginTransaction("moveBoth");
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 4, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveX\\", \\"arguments\\": {\\"x\\": 99}}}", 2000);
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 5, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveY\\", \\"arguments\\": {\\"y\\": 77}}}", 2001);
	disp.history.commitTransaction();
	bool txCommitOk = doc.x == 99 && doc.y == 77 && disp.history.undoCount == 2;
	disp.history.beginTransaction("abortMe");
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 6, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"moveY\\", \\"arguments\\": {\\"y\\": 500}}}", 3000);
	disp.history.rollbackTransaction();
	bool txRollOk = doc.y == 77 && disp.history.undoCount == 2;
	string u1 = disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": \\"u1\\", \\"method\\": \\"history/undo\\"}", 4000);
	bool afterUndo1 = doc.x == 40 && doc.y == 0 && u1.contains("\\"jsonrpc\\": \\"2.0\\"") && u1.contains("\\"id\\": \\"u1\\"") && u1.contains("\\"result\\": true");
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 8, \\"method\\": \\"history/undo\\"}", 4001);
	bool afterUndo2 = doc.x == 0 && doc.y == 0;
	disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 9, \\"method\\": \\"history/redo\\"}", 4002);
	bool afterRedo1 = doc.x == 40 && doc.y == 0;
	string badCmd = disp.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 10, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"does.not.exist\\"}}", 4003);
	Console.print(f"cmd:{coalOk && txCommitOk && txRollOk && afterUndo1 && afterUndo2 && afterRedo1}:{badCmd.contains("-32601")}:{disp.journal.length > 0}");

	ReactiveGraph g = ReactiveGraph();
	StateCell<i64> a = StateCell<i64>(g, 2);
	ComputedCell<i64> b = ComputedCell<i64>(g, () => a.get() * 10);
	ComputedCell<i64> c = ComputedCell<i64>(g, () => a.get() + 1);
	ComputedCell<i64> d = ComputedCell<i64>(g, () => b.get() + c.get());
	bool peekBefore = d.peek() == 23;
	Vector<i64> dSeen = Vector<i64>();
	Subscription subD = d.subscribe((v) => { dSeen.push(v); });
	try {
		a.set(5);
		g.batch(() => { a.set(6); a.set(10); });
	} finally { subD.close(); }
	bool diamondOk = peekBefore && dSeen.length == 2 && dSeen[0] == 56 && dSeen[1] == 111 && d.peek() == 111;

	Vector<i64> weakLog = Vector<i64>();
	Subscription? weakSub = null;
	try {
		{
			WeakListener wl = WeakListener(weakLog);
			weakSub = a.subscribeWeak(wl, (o, v) => { o.log.push(v); });
			a.set(12);
		}
		a.value = 13;
	} finally { if (weakSub != null) { weakSub.close(); } }
	bool weakOk = weakLog.length == 1 && weakLog[0] == 12 && a.value == 13 && d.value == (13 * 10 + 13 + 1);

	ComputedCell<i64>? cycRef = null;
	bool cycleCaught = false;
	try {
		ComputedCell<i64> cyc = ComputedCell<i64>(g, () => {
			if (cycRef != null) { return cycRef.get() + 1; }
			return a.get();
		});
		cycRef = cyc;
		a.set(14);
	} catch (StateError err) { cycleCaught = true; }
	Console.print(f"reactive:{diamondOk}:{weakOk}:{cycleCaught}");
}
""")
        self.assertEqual(lines, ["cmd:true:true:true", "reactive:true:true:true"])

    def test_audit_regressions_and_negative_cases(self):
        # Build malicious ZIPs (Zip-Slip ../../etc/passwd, absolute /etc/passwd, truncated CD, ZIP64 sentinel)
        def make_zip(name: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(name, b"evil")
            return buf.getvalue()

        z_slip = make_zip("../../etc/passwd")
        z_abs = make_zip("/etc/passwd")
        z_ok = make_zip("good.txt")
        # Truncated CD: shorten archive inside CD while patching EOCD cd_size larger than remaining bytes
        eocd_off = z_ok.rfind(b"PK\x05\x06")
        z_trunc = bytearray(z_ok)
        z_trunc[eocd_off + 12:eocd_off + 16] = (9999).to_bytes(4, "little")
        # ZIP64 sentinel: set total entries in EOCD to 0xFFFF
        z_zip64 = bytearray(z_ok)
        z_zip64[eocd_off + 10:eocd_off + 12] = (0xFFFF).to_bytes(2, "little")
        # Bad Gzip with FHCRC flag (0x02) + corrupted 2-byte header CRC
        gz_raw = bytearray(gzip.compress(b"hello world"))
        gz_bad_crc = bytearray(gz_raw)
        gz_bad_crc[-8] ^= 0xFF
        gz_bad_hcrc = bytearray(gz_raw[:10])
        gz_bad_hcrc[3] |= 0x02  # FHCRC
        gz_bad_hcrc.extend(b"\xDE\xAD")
        gz_bad_hcrc.extend(gz_raw[10:])
        # Bad Zlib checksum
        zl_bad = bytearray(zlib.compress(b"hello world"))
        zl_bad[-1] ^= 0xFF
        def pack_lsb(bits_list: list[tuple[int, int]]) -> bytes:
            val, cnt, out = 0, 0, bytearray()
            for v, n in bits_list:
                val |= (v & ((1 << n) - 1)) << cnt
                cnt += n
                while cnt >= 8:
                    out.append(val & 0xFF)
                    val >>= 8
                    cnt -= 8
            if cnt > 0:
                out.append(val & 0xFF)
            return bytes(out)

        def br_meta(mlen: int) -> list[tuple[int, int]]:
            return [(0, 1), (1, 1), (0, 1), (0, 2), (mlen - 1, 16), (0, 1), (0, 1), (0, 1), (0, 2), (0, 4), (0, 2), (0, 1), (0, 1)]

        def bitrev8(x: int) -> int:
            return int(f"{x:08b}"[::-1], 2)

        br_dup = pack_lsb(br_meta(1) + [(1, 2), (1, 2), (65, 8), (65, 8)])
        # Oversubscribed clTree: hskip=0, codeLens=[2, 1, 1] -> space = 32 - 8 - 16 - 16 = -8 < 0
        br_over = pack_lsb(br_meta(1) + [(0, 2), (0b011, 3), (0b0111, 4), (0b0111, 4)])
        # Positive complex prefix code #1: single-symbol clTree (clLens[8]=3 at clOrder[10]) -> uniform 8-bit litTree -> "AZ"
        br_single_cl = pack_lsb(
            br_meta(2) + [(0, 2)] + [(0b00, 2)] * 10 + [(0b10, 2)] + [(0b00, 2)] * 7
            + [(1, 2), (0, 2), (16, 10), (1, 2), (0, 2), (0, 6), (bitrev8(65), 8), (bitrev8(90), 8)]
        )
        # Positive complex prefix code #2: multi-symbol clTree (clOrder[1]=2:len1, [4]=0:len2, [6]=17:len2) + repeat-17 -> "ABCD"
        br_complex_multi = pack_lsb(
            br_meta(4)
            + [(0, 2), (0b00, 2), (0b0111, 4), (0b00, 2), (0b00, 2), (0b011, 3), (0b00, 2), (0b011, 3)]
            + [(0b11, 2), (6, 3), (0b11, 2), (6, 3), (0, 1), (0, 1), (0, 1), (0, 1)]
            + [(1, 2), (0, 2), (32, 10), (1, 2), (0, 2), (0, 6), (0b00, 2), (0b10, 2), (0b01, 2), (0b11, 2)]
        )

        lines, _ = _run_prog("""
import Library.Core.Bytes.{Bits, BitStream, ByteReader, Bytes, ByteWriter, Hex};
import Library.Core.Pools.BufferPool;
import Library.Core.Compression.{Brotli, CompressionError, Deflate, Gzip, Zip, Zlib};
import Library.Core.{Commands.Commands, Data.JSON, Data.TOML, Math.Int128, Reactive.Reactive};
import Library.Core.Text.{Glob, Regex, UTF8};
import Library.Core.Time.{DateTime, Duration};

class Holder { public i64 v = 0; public Holder() {} }
class SubOwner { Subscription sub; public SubOwner(@closes Subscription s) { self.sub = s; } }
bool tomlFails(string s) { try { TOML.parse(s); return false; } catch (FormatError e) { return true; } }
bool regexFails(string p) { try { Regex.compile(p); return false; } catch (FormatError e) { return true; } }
bool zipFails(MemoryRange<u8> b) { try { ZipReader.open(b); return false; } catch (CompressionError e) { return true; } }
bool brotliFailsMsg(MemoryRange<u8> b, string want) {
	try { Brotli.decompress(b); return false; } catch (CompressionError e) { return e.message().contains(want); }
}

void main() {
	Vector<string> args = Runtime.args();
	{
		ReactiveGraph g = ReactiveGraph();
		StateCell<i64> s = StateCell<i64>(g, 1);
		ComputedCell<i64> c = ComputedCell<i64>(g, () => s.get() * 3);
		Holder h = Holder();
		Subscription? s1 = null; Subscription? s2 = null; Subscription? s3 = null; Subscription? s4 = null;
		bool threw = false;
		try {
			s1 = s.subscribe((v) => { h.v = v; });
			s2 = c.subscribe((v) => { h.v = v; });
			s3 = s.subscribeWeak(h, (o, v) => { o.v = v; });
			s4 = c.subscribeWeak(h, (o, v) => { o.v = v; });
			try { g.batch(() => { s.set(7); throw StateError("boom"); }); } catch (StateError e) { threw = true; }
		} finally {
			if (s1 != null) { s1.close(); } if (s2 != null) { s2.close(); }
			if (s3 != null) { s3.close(); } if (s4 != null) { s4.close(); }
		}
		Console.print(f"react_batch:{threw && c.get() == 21 && h.v == 21}");
	}
	{
		ReactiveGraph dg = ReactiveGraph(); StateCell<i64> ds = StateCell<i64>(dg, 0); Holder dh = Holder();
		{ SubOwner owner = SubOwner(ds.subscribe((v) => { dh.v += v; })); ds.set(5); }
		i64 beforeSet = dh.v; ds.set(100);
		Console.print(f"react_drop:{beforeSet == 5 && dh.v == 5}");
	}
	Console.print(f"react_cycles:{Runtime.collectCycles()}");

	string deep = "[".repeat(70) + "1" + "]".repeat(70);
	StringBuilder ctrl = StringBuilder(); ctrl.append("a = \\"x"); ctrl.appendByte(7); ctrl.append("\\"");
	bool tomlBad = tomlFails("[a]\\nx = 1\\n[a]\\ny = 2\\n") && tomlFails("a.b = 1\\n[a]\\nc = 2\\n")
		&& tomlFails("a = { x = 1 }\\na.y = 2\\n") && tomlFails("a = { x = 1 }\\n[a]\\ny = 2\\n")
		&& tomlFails("x = { a = { b = 1 }, a.c = 2 }\\n") && tomlFails("[a.b.c]\\nx = 1\\n[a]\\nb.d = 2\\n[a.b]\\ne = 3\\n")
		&& tomlFails("a = [1, 2]\\n[[a]]\\nx = 1\\n") && tomlFails("x = 01\\n") && tomlFails("x = 1__2\\n")
		&& tomlFails("x = _1\\n") && tomlFails("x = 1_\\n") && tomlFails("x = 0X10\\n") && tomlFails("x = 0O7\\n")
		&& tomlFails("x = 0B1\\n") && tomlFails("x = 1.\\n") && tomlFails("x = .5\\n")
		&& tomlFails(ctrl.toString()) && tomlFails("x = \\"\\"\\"\\\\ a\\"\\"\\"\\n") && tomlFails("x = " + deep + "\\n");
	Console.print(f"toml_strict:{tomlBad}");

	bool globOk = !Glob.matchPath("a/**/b", "a/xb") && !Glob.matchPath("**/foo.btrc", "barfoo.btrc")
		&& !Glob.matchPath("foo**/bar", "foobar") && Glob.matchPath("foo**/bar", "foo/bar")
		&& Glob.matchPath("a/**/b", "a/b") && Glob.matchPath("a/**/b", "a/x/b")
		&& Glob.matchPath("a/**/b", "a/x/y/b") && Glob.matchPath("**/foo.btrc", "foo.btrc") && Glob.matchPath("**/foo.btrc", "bar/foo.btrc");
	Console.print(f"glob_strict:{globOk}");

	bool zipBad = zipFails(Hex.decode(args[1])) && zipFails(Hex.decode(args[2]))
		&& zipFails(Hex.decode(args[3])) && zipFails(Hex.decode(args[4]));
	Console.print(f"zip_strict:{zipBad}");

	bool brBad = brotliFailsMsg(Hex.decode(args[8]), "duplicate") && brotliFailsMsg(Hex.decode(args[9]), "code-length");
	bool brPos = string.fromBytes(Brotli.decompress(Hex.decode(args[10]))) == "AZ"
		&& string.fromBytes(Brotli.decompress(Hex.decode(args[11]))) == "ABCD";
	bool defBad = false; try { Deflate.decompress(Hex.decode("0101000000")); } catch (CompressionError e) { defBad = true; }
	bool zlBad = false; try { Zlib.decompress(Hex.decode(args[7])); } catch (CompressionError e) { zlBad = true; }
	bool gzCrc = false; try { Gzip.decompress(Hex.decode(args[5])); } catch (CompressionError e) { gzCrc = true; }
	bool gzHcrc = false; try { Gzip.decompress(Hex.decode(args[6])); } catch (CompressionError e) { gzHcrc = true; }
	Console.print(f"comp_strict:{brBad && brPos && defBad && zlBad && gzCrc && gzHcrc}");

	Holder st = Holder();
	CommandDispatcher d = CommandDispatcher(64, 5000);
	d.register(CommandSpec("set", "Set", true, "drag", JSON.parse("{\\"required\\": [\\"v\\"]}")), (JSONValue p) => {
		i64 prev = st.v; i64 nxt = prev;
		Map<string, JSONValue>? f = JSON.asObject(p);
		JSONValue? vv = f != null ? f["v"] : null;
		if (vv != null) { nxt = JSON.asInt(vv) || prev; }
		st.v = nxt;
		return CommandOutcome(JSONValue.Int(nxt), () => { st.v = prev; }, () => { st.v = nxt; });
	});
	d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 1, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 0}}}", 5); // pre-gesture
	d.history.beginGesture("drag"); // MUST seal pre-gesture top record!
	d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 2, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 1}}}", 10);
	d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 3, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 2}}}", 20);
	d.history.endGesture();
	d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 4, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 3}}}", 25); // sealed -> MUST NOT merge!
	bool sealOk = d.history.undoCount == 3;
	d.undo(); bool redoAvail = d.history.canRedo;
	d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 5, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 4}}}", 30);
	bool redoCleared = !d.history.canRedo;
	string badParams = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 6, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": 123}}", 40);
	string missReq = d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 7, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {}}}", 41);
	bool txUndoErr = false; bool txRedoErr = false; bool txThrew = false;
	try {
		d.history.transaction("auto", () => {
			d.handleMcpJSON("{\\"jsonrpc\\": \\"2.0\\", \\"id\\": 8, \\"method\\": \\"tools/call\\", \\"params\\": {\\"name\\": \\"set\\", \\"arguments\\": {\\"v\\": 99}}}", 50);
			try { d.history.undo(); } catch (StateError e) { txUndoErr = true; }
			try { d.history.redo(); } catch (StateError e) { txRedoErr = true; }
			throw StateError("fail");
		});
	} catch (StateError e) { txThrew = true; }
	Console.print(f"cmd_strict:{sealOk && redoAvail && redoCleared && txThrew && txUndoErr && txRedoErr && st.v == 4 && badParams.contains("-32602") && missReq.contains("-32602")}");

	bool jsonEmptyDepth = false; try { JSON.parse("[[[]]]", 2); } catch (FormatError e) { jsonEmptyDepth = true; }
	JSON.parse("[[]]", 2);
	bool reNeg = regexFails("[abc") && regexFails("(abc") && regexFails("*abc")
		&& regexFails("(".repeat(70) + "a" + ")".repeat(70))
		&& Regex.compile("[\\\\D]+").isMatch("abc") && !Regex.compile("^[\\\\D]+$").isMatch("123");
	bool i128Div0 = false; try { Int128.fromI64(1) / Int128.zero(); } catch (ArithmeticError e) { i128Div0 = true; }
	string i128Min = Int128(0x8000000000000000, 0).toString();
	bool dtBad = false; try { DateTime(2023, 2, 29); } catch (InvalidArgumentError e) { dtBad = true; }
	bool u16Bad = false; try { UTF8.decodeUTF16LE(Hex.decode("00d8"), false); } catch (FormatError e) { u16Bad = true; }
	string u16Odd = UTF8.decodeUTF16LE(Hex.decode("4100ff"), true);
	bool u8Trunc = !UTF8.isValid(Hex.decode("e282"));
	bool misc = Bits.bitReverseLow(1, 0) == 0 && Duration(-9223372036854775808).toString().startsWith("-");
	// Round-1 regression checks: Regex NFA budget, JSON finite/UTF-8, TOML 4-5 quotes/UTF-8, BufferPool double-release.
	bool reBomb = regexFails("((((a{10}){10}){10}){10})");
	JSONValue j0 = JSON.parse("0e999");
	bool j0Ok = JSON.stringify(j0) == "0.0";
	bool jInfErr = false; try { JSON.parse("1e500"); } catch (FormatError e) { jInfErr = true; }
	string badUtf8 = "\\"" + "é".slice(1, 2) + "\\"";
	bool jUtf8Err = false; try { JSON.parse(badUtf8); } catch (FormatError e) { jUtf8Err = true; }
	string badTomlUtf8 = "k = " + badUtf8;
	bool tUtf8Err = false; try { TOML.parse(badTomlUtf8); } catch (FormatError e) { tUtf8Err = true; }
	Map<string, TOMLValue> tm4 = TOML.parse("a = \\"\\"\\"hello\\"\\"\\"\\"\\nb = '''world'''''");
	TOMLValue? tma = tm4.get("a"); TOMLValue? tmb = tm4.get("b");
	bool tmQOk = false;
	if (tma != null && tmb != null) {
		string sa = ""; string sb = "";
		switch (tma) { case TOMLValue.Text(s): sa = s; default: sa = ""; }
		switch (tmb) { case TOMLValue.Text(s): sb = s; default: sb = ""; }
		tmQOk = sa == "hello\\"" && sb == "world''";
	}
	BufferPool bp = BufferPool(1024); MemoryRange<u8> b1 = bp.acquire(64); bool dblRel = false; bp.release(b1);
	try { bp.release(b1); } catch (StateError e) { dblRel = true; }
	bool subRel = !bp.release(MemoryRange.allocate<u8>(128).slice(0, 64));
	Console.print(f"misc_strict:{jsonEmptyDepth && reNeg && i128Div0 && i128Min == \"-170141183460469231731687303715884105728\" && dtBad && u16Bad && UTF8.codePointCount(u16Odd) == 2 && u8Trunc && misc && reBomb && j0Ok && jInfErr && jUtf8Err && tUtf8Err && tmQOk && dblRel && subRel}");
}
""", args=[z_slip.hex(), z_abs.hex(), bytes(z_trunc).hex(), bytes(z_zip64).hex(),
           bytes(gz_bad_crc).hex(), bytes(gz_bad_hcrc).hex(), bytes(zl_bad).hex(),
           br_dup.hex(), br_over.hex(), br_single_cl.hex(), br_complex_multi.hex()])

        self.assertEqual(lines, [
            "react_batch:true", "react_drop:true", "react_cycles:0", "toml_strict:true", "glob_strict:true",
            "zip_strict:true", "comp_strict:true", "cmd_strict:true", "misc_strict:true",
        ])


if __name__ == "__main__":
    unittest.main()
