"""Comprehensive end-to-end tests for opt-in `Library.Core` subsystems and `.btrd` table packs.

Covers: Collections, Pools, Bytes, Math, Text, Data (Python `json.dumps` parity), Time (pre-1970
Hinnant dates), Compression (Python `zlib`/`gzip`/`zipfile` cross-interop + Brotli), Commands,
and State, Computed and Bindings (one run for each change, a value that needs itself, `@weak` in a function that shows).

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
import unittest
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str, args: list[str] | None = None, no_rings: bool = False) -> list[str]:
    """What a program prints. With `no_rings` it is an error if it leaves objects that keep each other."""
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CoreExtraTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("CoreExtraTest", "Library.Core"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=4, profile="debug" if no_rings else "")
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable, *(args or [])], capture_output=True, text=True)
        if proc.returncode != 0 or no_rings and proc.stderr:
            raise AssertionError(f"exit {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc.stdout.splitlines()


class TestStdlibCoreExtra(unittest.TestCase):
    def test_bytes_bits_bitstream_hashes_base64_and_math_python_cross_check(self):
        samples = [
            b"", b"a", b"ab", b"abc", b"123456789", b"The quick brown fox jumps over the lazy dog",
            bytes(range(64)), b"x" * 55, b"y" * 56, b"z" * 128,
        ]
        hex_inputs = [s.hex() for s in samples]
        big_a = (1 << 100) + 9876543210123456789
        big_b = (1 << 40) + 1234567890123

        lines = _run_prog("""
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.{Base64, Bits, BitStream, ByteReader, Bytes, ByteWriter, CRC32, Hash, Hex};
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

	// Bits Hacker's Delight + Bits.nextPow2
	bool bitsOk = Bits.clz64(0) == 64 && Bits.clz64(1) == 63 && Bits.clz64(0x8000000000000000) == 0
		&& Bits.ctz64(0) == 64 && Bits.ctz64(1) == 0 && Bits.ctz64(0x8000000000000000) == 63
		&& Bits.popcount64(0xF0F0F0F0F0F0F0F0) == 32 && Bits.isPow2(4096) && !Bits.isPow2(4095)
		&& Bits.nextPow2(1000) == 1024 && Bits.bswap32(0x12345678) == 0x78563412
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
	// From byte 1: 00000000 01 101 1 01, 71 zeros and a one
	MemoryRange<u8> bits = MemoryRange.allocate<u8>(12);
	bits[0] = 0xFF; bits[2] = 0x6D; bits[11] = 0x01;
	BitReader late = BitReader(bits, 1, "too short");
	bool zerosOk = late.readZerosMSB() == 9 && late.readSignedBitsMSB(3) == -3 && late.readZerosMSB() == 0 && late.readZerosMSB() == 1
		&& late.bytePosition == 3 && late.peekBitsLSB(0) == 0 && late.readZerosMSB() == 71 && late.isEOF;
	try { late.readBitsMSB(1); zerosOk = false; } catch (FormatError e) { zerosOk = zerosOk && e.message() == "too short"; }
	Console.print(f"bitstream:{lsbOk && msbOk && zerosOk}");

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
	bool hexOk = hexBadOdd && hexBadChar && Hex.encode(hexRaw) == "deadbeef" && Hex.encode(hexRaw, upper = true) == "DEADBEEF";
	Console.print(f"b64err:{b64Reject && b64CanonReject && hexOk}");

	// CRC32C Castagnoli official test vector ("123456789" -> 0xE3069283 = 3808858755)
	Console.print(f"crc32c:{CRC32.compute(\"123456789\".toBytes(), castagnoli = true)}");
	// A hash of parts and of the whole
	Hash hash = Hash();
	hash.addText("foo"); hash.addText("bar");
	Console.print(f"fnv:{hash.value == Hash.of(\"foobar\")}:{Hash.of(\"foobar\")}");

	// Int128 / UInt128 arithmetic vs Python
	UInt128 a = UInt128.one().shl(100) + UInt128.fromU64(9876543210123456789);
	UInt128 b = UInt128.one().shl(40) + UInt128.fromU64(1234567890123);
	var (q, r) = a.divRem(b);
	Int128 sn = -Int128.fromI64(1000000000000) * Int128.fromI64(1000000000000);
	Console.print(f"u128:{q.toString()}:{r.toString()}:{(q * b + r) == a}:{sn.toString()}");

	// Random determinism & shuffle
	Random r1 = Random(12345);
	Random r2 = Random(12345);
	bool det = r1.nextU64() == r2.nextU64() && r1.nextF64() == r2.nextF64();
	Vector<i64> deck = [0, 1, 2, 3, 4, 5, 6, 7];
	r1.shuffle(deck);
	i64 sum = 0;
	for x in deck { sum += x; }
	Random sm = Random(99);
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

        lines = _run_prog("""
import Library.Core.Memory.Runtime;
import Library.Core.Data.{JSON, JSONTape, TOML};
import Library.Core.Time.{DateTime, Duration, ManualClock, Stopwatch};

void main() {
	Vector<string> args = Runtime.args();
	JSONValue parsed = JSON.parse(args[1]);
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = -1, escapeNonASCII = true));
	Console.print("IND_UTF8_BEGIN");
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = 2, escapeNonASCII = false));
	Console.print("IND_ASCII_BEGIN");
	Console.print(JSON.stringify(parsed, sortKeys = true, indent = 2, escapeNonASCII = true));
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
	bool jtPathOk = portNode != null && jt.intAt(portNode) == 9090 && missNode == null
		&& arrNode != null && arrElem1 != null && jt.intAt(arrElem1) == 20 && jt.elementAt(arrNode, 5) == null && jt.findField(0, "none") == null;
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
	bool rtOk = tName == "btrc" && Math.abs(tPi - 3.1415) < 1e-9 && tInlineB
		&& rName != null && (TOML.asString(rName) || "") == "btrc"
		&& rHex != null && (TOML.asInt(rHex) || 0) == 0xDEADBEEF
		&& rGen != null && rGen.length == 2;
	bool dupReject = false;
	try { TOML.parse("k = 1\\nk = 2\\n"); } catch (FormatError e) { dupReject = true; }
	Console.print(f"toml:{tomlOk && rtOk}:{hexVal == 0xDEADBEEF}:{genLen}:{dupReject}");

	// Duration + Timer
	ManualClock clk = ManualClock(0);
	Stopwatch sw = Stopwatch.startNew(clk);
	BudgetTimer bt = BudgetTimer(Duration.fromMillis(16), clk);
	Deadline dl = Deadline.after(Duration.fromMillis(10), clk);
	clk.advance(Duration.fromMillis(8));
	bool midOk = sw.elapsed() == Duration.fromMillis(8) && !bt.isExpired && bt.remaining() == Duration.fromMillis(8) && !dl.isExpired;
	clk.advance(Duration.fromMillis(10));
	Deadline dl2 = Deadline(dl.nanos, ManualClock(999));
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

        lines = _run_prog("""
import Library.Core.Memory.Runtime;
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

    def test_a_watcher_hears_of_the_next_write_whatever_was_written_before(self):
        lines = _run_prog("""
import Library.Core.Concurrency.WriteWatchers;
import Library.Core.Reactive.{Bindings, State};

class Listener implements IWriteWatcher {
	i64 heard = 0;
	@noThrow public void onStateWritten() { self.heard += 1; }
}

void main() {
	State<i64> a = State(1);
	a.value = 2; // Before anybody watches, and no Bindings has looked at it.
	Listener listener = Listener();
	Bindings bindings = Bindings();
	i64 shown = 0;
	bindings.add(() => { shown = a.value; });
	bindings.watchWrites(listener);
	a.value = 3;
	a.value = 4;
	i64 first = listener.heard;
	bindings.runChanged();
	a.value = 5;
	Console.print(f"{first} {shown} {listener.heard}");
}
""")
        self.assertEqual(lines, ["1 4 2"])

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

        lines = _run_prog("""
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.{Bits, BitStream, ByteReader, Bytes, ByteWriter, Hex};
import Library.Core.Memory.BufferPool;
import Library.Core.Compression.{Brotli, CompressionError, Deflate, Gzip, Zip, Zlib};
import Library.Core.Data.{JSON, TOML};
import Library.Core.Math.Int128;
import Library.Core.Reactive.Bindings;
import Library.Core.Reactive.State;
import Library.Core.Text.{Glob, Regex, UTF8};
import Library.Core.Time.{DateTime, Duration};

class Holder { public i64 v = 0; public Holder() {} }
bool tomlFails(string s) { try { TOML.parse(s); return false; } catch (FormatError e) { return true; } }
bool regexFails(string p) { try { Regex.compile(p); return false; } catch (FormatError e) { return true; } }
bool zipFails(MemoryRange<u8> b) { try { ZipReader.open(b); return false; } catch (CompressionError e) { return true; } }
bool brotliFailsMsg(MemoryRange<u8> b, string want) {
	try { Brotli.decompress(b); return false; } catch (CompressionError e) { return e.message().contains(want); }
}

void main() {
	Vector<string> args = Runtime.args();
	{
		// An error in one function doesn't keep the others from the change.
		State<i64> s = State(1);
		Computed<i64> c = Computed(() => s.value * 3);
		Bindings bindings = Bindings();
		Holder h = Holder(); Holder w = Holder();
		bindings.add(() => { if (s.value == 7) { throw StateError("boom"); } });
		bindings.add(() => { h.v = c.value; });
		bindings.add(() => { i64 now = c.value; Holder? live = @weak(w); if (live != null) { live.v = now; } });
		bool threw = false;
		s.value = 7;
		try { bindings.runChanged(); } catch (StateError e) { threw = e.message().contains("boom"); }
		Console.print(f"react_batch:{threw && c.value == 21 && h.v == 21 && w.v == 21}");
	}
	{
		State<i64> ds = State(0); Holder dh = Holder();
		{
			Bindings owner = Bindings();
			owner.add(() => { dh.v += ds.value; });
			ds.value = 5; owner.runChanged();
		}
		i64 beforeSet = dh.v; ds.value = 100;
		Console.print(f"react_drop:{beforeSet == 5 && dh.v == 5}");
	}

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
	bool misc = Bits.bitReverseLow(1, 0) == 0 && Duration(-9223372036854775808).toString().startsWith("-") && Duration(1).inMillisRoundedUp() == 1 && Duration(1000000).inMillisRoundedUp() == 1 && Duration(-1).inMillisRoundedUp() == 0;
	// Round-1 regression checks: Regex NFA budget, JSON finite/UTF-8, TOML 4-5 quotes/UTF-8, BufferPool double-release.
	bool reBomb = regexFails("((((a{10}){10}){10}){10})");
	JSONValue j0 = JSON.parse("0e999");
	bool j0Ok = JSON.stringify(j0) == "0.0";
	bool jInfErr = false; try { JSON.parse("1e500"); } catch (FormatError e) { jInfErr = true; }
	string badUTF8 = "\\"" + "é".slice(1, 2) + "\\"";
	bool jUTF8Err = false; try { JSON.parse(badUTF8); } catch (FormatError e) { jUTF8Err = true; }
	string badTomlUTF8 = "k = " + badUTF8;
	bool tUTF8Err = false; try { TOML.parse(badTomlUTF8); } catch (FormatError e) { tUTF8Err = true; }
	Map<string, TOMLValue> tm4 = TOML.parse("a = \\"\\"\\"hello\\"\\"\\"\\"\\nb = '''world'''''");
	TOMLValue? tma = tm4["a"]; TOMLValue? tmb = tm4["b"];
	bool tmQOk = false;
	if (tma != null && tmb != null) {
		string sa = ""; string sb = "";
		switch (tma) { case TOMLValue.Text(s): sa = s; default: sa = ""; }
		switch (tmb) { case TOMLValue.Text(s): sb = s; default: sb = ""; }
		tmQOk = sa == "hello\\"" && sb == "world''";
	}
	BufferPool bp = BufferPool(1024); MemoryRange<u8> b1 = bp.acquire(64); bool dblRel = false; bp.release(b1);
	try { bp.release(b1); } catch (StateError e) { dblRel = true; }
	bool subRel = !bp.release(MemoryRange.allocate<u8>(128).subrange(0, 64));
	Console.print(f"misc_strict:{jsonEmptyDepth && reNeg && i128Div0 && i128Min == \"-170141183460469231731687303715884105728\" && dtBad && u16Bad && UTF8.codePointCount(u16Odd) == 2 && u8Trunc && misc && reBomb && j0Ok && jInfErr && jUTF8Err && tUTF8Err && tmQOk && dblRel && subRel}");
}
""", args=[z_slip.hex(), z_abs.hex(), bytes(z_trunc).hex(), bytes(z_zip64).hex(),
           bytes(gz_bad_crc).hex(), bytes(gz_bad_hcrc).hex(), bytes(zl_bad).hex(),
           br_dup.hex(), br_over.hex(), br_single_cl.hex(), br_complex_multi.hex()], no_rings=True)

        self.assertEqual(lines, [
            "react_batch:true", "react_drop:true", "toml_strict:true", "glob_strict:true",
            "zip_strict:true", "comp_strict:true", "misc_strict:true",
        ])


if __name__ == "__main__":
    unittest.main()
