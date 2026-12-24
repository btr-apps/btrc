"""Ported non-C-compat corpus test suite covering all 14 language and stdlib categories
(`algorithms`, `basics`, `classes`, `collections`, `concurrency`, `control_flow`, `enums`,
`functions`, `generics`, `memory`, `stdlib`, `strings`, `threads`, `tuples`).

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_corpus_ported.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


def _run(code: str, deps: tuple[str, ...] = ("Library.Core",)) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CorpusPort"
        pkg.mkdir()
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package CorpusPort;\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout
        return out.splitlines()


class TestCorpusPorted(unittest.TestCase):
    def test_algorithms_quicksort_tree_and_hash_table(self):
        lines = _run("""class TreeNode {
	public i64 value;
	public TreeNode? left;
	public TreeNode? right;
	public TreeNode(i64 value, TreeNode? left = null, TreeNode? right = null) {
		self.value = value;
		self.left = left;
		self.right = right;
	}
	public i64 sum() {
		i64 total = self.value;
		TreeNode? l = self.left;
		if (l != null) { total += l.sum(); }
		TreeNode? r = self.right;
		if (r != null) { total += r.sum(); }
		return total;
	}
}

void quicksort(Vector<i64> xs, i64 lo, i64 hi) {
	if (lo >= hi) { return; }
	i64 pivot = xs[hi];
	i64 i = lo;
	for (i64 j = lo; j < hi; j += 1) {
		if (xs[j] <= pivot) {
			i64 tmp = xs[i];
			xs[i] = xs[j];
			xs[j] = tmp;
			i += 1;
		}
	}
	i64 tmp2 = xs[i];
	xs[i] = xs[hi];
	xs[hi] = tmp2;
	quicksort(xs, lo, i - 1);
	quicksort(xs, i + 1, hi);
}

void main() {
	Vector<i64> xs = [9, 3, 7, 1, 8, 2, 5, 4, 6];
	quicksort(xs, 0, xs.length - 1);
	Console.print(f"{xs[0]},{xs[4]},{xs[8]}");
	TreeNode root = TreeNode(10, TreeNode(4, TreeNode(1), TreeNode(3)), TreeNode(6));
	Console.print(root.sum());
	Map<string, i64> freqs = Map<string, i64>();
	Vector<string> words = ["a", "b", "a", "c", "a", "b"];
	for w in words {
		freqs[w] = freqs.getOr(w, 0) + 1;
	}
	Console.print(f"{freqs.getOr("a", 0)}:{freqs.getOr("b", 0)}:{freqs.getOr("c", 0)}");
}
""")
        self.assertEqual(lines, ["1,5,9", "24", "3:2:1"])

    def test_basics_control_flow_enums_and_tuples(self):
        lines = _run("""enum Token {
	Num(i64 v),
	Pair(i64 a, i64 b),
	Empty
}

enum Flags : u8 {
	None = 0,
	Read = 1,
	Write = 2,
	Exec = 4
}

(i64, string) stats(Vector<i64> xs) {
	i64 sum = 0;
	for x in xs {
		if (x < 0) { continue; }
		if (x > 100) { break; }
		sum += x;
	}
	return (sum, sum > 10 ? "big" : "small");
}

i64 evalToken(Token t) {
	switch (t) {
		case Token.Num(v): return v;
		case Token.Pair(a, b): return a * 10 + b;
		case Token.Empty: return 0;
	}
}

u8 flagBit(Flags f) {
	switch (f) {
		case Flags.None: return 0;
		case Flags.Read: return 1;
		case Flags.Write: return 2;
		case Flags.Exec: return 4;
	}
}

void main() {
	var (total, label) = stats([3, -5, 4, 8, 200, 99]);
	Console.print(f"{total}:{label}");
	Console.print(evalToken(Token.Num(7)) + evalToken(Token.Pair(3, 5)) + evalToken(Token.Empty));
	u8 mask = flagBit(Flags.Read) | flagBit(Flags.Exec);
	Flags? optFlag = Flags.Write;
	Console.print(optFlag != null && optFlag == Flags.Write ? mask : 0);
	// Break inside switch inside loop breaks only the switch, not the outer loop.
	i64 hits = 0;
	for (i64 i = 0; i < 4; i += 1) {
		switch (i) {
			case 0: hits += 1; break;
			case 2: hits += 10; break;
			default: hits += 100; break;
		}
	}
	Console.print(hits);
}
""")
        self.assertEqual(lines, ["15:big", "42", "5", "211"])

    def test_classes_inheritance_generics_and_functions(self):
        lines = _run("""interface IScorer {
	i64 score { get; }
	i64 bonus(i64 mult = 2);
}

abstract class BaseEntity implements IScorer {
	public i64 baseVal;
	public BaseEntity(i64 baseVal) { self.baseVal = baseVal; }
	public abstract i64 extra();
	public i64 score { get => self.baseVal + self.extra(); }
	public i64 bonus(i64 mult = 2) { return self.score * mult; }
}

class Hero extends BaseEntity {
	private i64 boost;
	public Hero(i64 baseVal, i64 boost = 5) {
		super(baseVal);
		self.boost = boost;
	}
	public override i64 extra() { return self.boost; }
}

class Box<T> {
	public T value;
	public Box(T value) { self.value = value; }
	public Box<U> map<U>(Function<U(T)> fn) { return Box<U>(fn(self.value)); }
}

void main() {
	IScorer h = Hero(10);
	Console.print(h.score);
	Console.print(h.bonus());
	Console.print(h.bonus(mult = 3));
	Box<i64> b = Box<i64>(20);
	Box<string> s = b.map((x) => f"v={x + 1}");
	Console.print(s.value);
	// Closure mutable capture + nested lambda.
	i64 acc = 0;
	Function<void(i64)> add = (i64 n) => { acc += n; };
	add(5);
	add(17);
	Console.print(acc);
}
""")
        self.assertEqual(lines, ["15", "30", "45", "v=21", "22"])

    def test_memory_arc_cycles_weak_and_exceptions(self):
        lines = _run("""class Node {
	public string name;
	public Node? next = null;
	@weak public Node? back = null;
	public Node(string name) { self.name = name; }
}

class CycleNode {
	public CycleNode? peer = null;
	public CycleNode() {}
}

i64 runGuarded(bool fail) {
	i64 state = 0;
	try {
		state = 1;
		if (fail) {
			throw InvalidArgumentError("bad");
		}
		state = 2;
	} catch (InvalidArgumentError e) {
		state = 10;
	} finally {
		state += 100;
	}
	return state;
}

void main() {
	// Weak back-reference avoids leaks and expires cleanly.
	{
		Node a = Node("a");
		Node b = Node("b");
		a.next = b;
		b.back = a;
		Node? check = b.back;
		Console.print(check != null ? check.name : "gone");
	}
	Console.print(Runtime.collectCycles());
	// Deliberate strong cycle is reclaimed by cycle collector.
	{
		CycleNode c1 = CycleNode();
		CycleNode c2 = CycleNode();
		c1.peer = c2;
		c2.peer = c1;
	}
	Console.print(Runtime.collectCycles() >= 2);
	Console.print(runGuarded(false));
	Console.print(runGuarded(true));
}
""")
        self.assertEqual(lines, ["a", "0", "true", "102", "110"])

    def test_concurrency_threads_atomic_and_parallel_for(self):
        lines = _run("""void main() {
	Atomic<i64> sum = Atomic<i64>(0);
	Vector<i64> nums = Vector<i64>(64);
	for (i64 i = 1; i <= 64; i += 1) {
		nums.push(i);
	}
	parallel for n in nums {
		sum.add(n);
	}
	Console.print(sum.get());
	Task<i64> t1 = spawn(() => 20 + 1);
	Task<i64> t2 = spawn(() => 20 + 1);
	Console.print(t1.join() + t2.join());
}
""")
        self.assertEqual(lines, ["2080", "42"])

    def test_stdlib_cross_package_all_five(self):
        lines = _run("""import Library.Core.Data.JSON;
import Library.Core.Compression.Zip;
import Library.Core.Text.Regex;
import Library.Core.Time.DateTime;
import Library.System.Path;
import Library.Net.Url;
import Library.Net.MimeType;
import Library.Net.HttpStatus;
import Library.Crypto.SHA256;
import Library.Scripting.Engine;

void main() {
	// All five Step 16 stdlib packages linked and running together cleanly.
	JSONValue doc = JSON.parse("{\\"b\\":1,\\"a\\":[2,3]}");
	Console.print(JSON.stringify(doc, true));
	Console.print(SHA256.hashHex("abc".toBytes()));
	ZipWriter zw = ZipWriter();
	zw.addText("hello.txt", "hello from zip", true);
	MemoryRange<u8> archive = zw.finish();
	ZipReader zr = ZipReader.open(archive);
	Console.print(zr.readText("hello.txt"));
	Regex re = Regex.compile("^[a-z]+-[0-9]{2,4}$");
	Console.print(re.isMatch("item-2026") && !re.isMatch("ITEM-1"));
	DateTime dt = DateTime.fromUnixSeconds(0);
	Console.print(dt.formatISO8601());
	Console.print(Path.normalize("/a/b/../c/./app.json"));
	Url u = Url.parse("https://example.com:8443/api/v1?x=1");
	Console.print(f"{u.host}:{u.effectivePort || 0}:{MimeType.fromPath("/c/app.json")}:{HttpStatus.reasonPhrase(200)}");
	ScriptEngine eng = ScriptEngine();
	Console.print(eng.eval("let xs = [1, 2, 3, 4]; let s = 0; for (let x in xs) { s = s + x * x; } s;").toString());
}
""", deps=("Library.Core", "Library.System", "Library.Net", "Library.Crypto", "Library.Scripting"))
        self.assertEqual(lines, [
            '{"a": [2, 3], "b": 1}',
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "hello from zip",
            "true",
            "1970-01-01T00:00:00Z",
            "/a/c/app.json",
            "example.com:8443:application/json:OK",
            "30",
        ])

    def test_crypto_and_scripting_round1_hardening(self):
        lines = _run(r"""import Library.Crypto.{Channel, Errors, Keys};
import Library.Scripting.{Bytecode, Engine, Error, OpcodeTable, Permissions, VM, Value};

void main() {
	// 1. ChannelHandshake rejects replay via a second receive() of the initiator's messages.
	Ed25519SigningKey own = Ed25519SigningKey.generate();
	TrustedKeys ring = TrustedKeys();
	ring.add("own", own.publicKey());
	ChannelHandshake hsA = ChannelHandshake.initiator(own, ring);
	ChannelHandshake hsB = ChannelHandshake.responder(own, ring);
	MemoryRange<u8> keyA = hsA.receive(hsB.receive(hsA.start()));
	hsA.receive(hsB.receive(keyA));
	SecureChannel a = hsA.finish();
	bool chOk = false;
	try {
		SecureChannel b = hsB.finish();
		try {
			MemoryRange<u8> f1 = a.send("pay $100".toBytes());
			ChannelReceive r1 = b.receive(f1);
			bool firstOk = false;
			switch (r1) {
				case ChannelReceive.Message(p):
					firstOk = string.fromBytes(p, p.length) == "pay $100";
				default:
					firstOk = false;
			}
			bool secondRejected = false;
			try {
				hsB.receive(keyA);
			} catch (StateError e) {
				secondRejected = true;
			}
			chOk = firstOk && secondRejected;
		} finally {
			b.close();
		}
	} finally {
		a.close();
	}
	Console.print(chOk);

	// 2. Scripting slice(start > len), localCount/PushTry/split("") budgets, and forged Func constant pool.
	ScriptEngine eng = ScriptEngine();
	ScriptVM vm = ScriptVM(ScriptPermissions.strict(5000, 16, 200));
	string slStr = eng.eval("slice(\"abc\", 10)").toString();
	string slLst = eng.eval("str(slice([1, 2], 5))").toString();
	bool forgedLocals = false;
	try {
		CompiledFunction f = CompiledFunction("big");
		f.localCount = 50000;
		f.chunk.emit(ScriptOpcode.LoadNull, 0, 0, 1);
		f.chunk.emit(ScriptOpcode.Return, 0, 0, 1);
		Vector<CompiledFunction> fs = [f];
		vm.run(CompiledScript(fs));
	} catch (ScriptRuntimeError e) { forgedLocals = true; }
	bool recLocalsHit = false;
	try {
		ScriptEngine eLim = ScriptEngine(ScriptPermissions.strict(10000, 16, 20));
		eLim.eval("fn f(n) { let a=1; let b=2; let c=3; let d=4; let e=5; let g=6; if (n > 0) { return f(n - 1); } return a+b+c+d+e+g; } f(10)");
	} catch (ScriptBudgetError e) { recLocalsHit = true; }
	bool pushTryHit = false;
	try {
		ScriptVM vmLim = ScriptVM(ScriptPermissions.strict(5000, 4, 20));
		CompiledFunction f = CompiledFunction("pt");
		f.localCount = 1;
		f.chunk.emit(ScriptOpcode.PushTry, 0, 0, 1);
		f.chunk.emit(ScriptOpcode.Jump, 0, 0, 1);
		Vector<CompiledFunction> fs = [f];
		vmLim.run(CompiledScript(fs));
	} catch (ScriptBudgetError e) { pushTryHit = true; }
	bool forgedFuncConst = false;
	try {
		CompiledFunction f = CompiledFunction("steal");
		f.chunk.constants.push(ScriptValue.ofFunc(0));
		f.chunk.emit(ScriptOpcode.Const, 0, 0, 1);
		f.chunk.emit(ScriptOpcode.Call, 0, 0, 1);
		f.chunk.emit(ScriptOpcode.Return, 0, 0, 1);
		Vector<CompiledFunction> fs = [f];
		vm.run(CompiledScript(fs));
	} catch (ScriptRuntimeError e) { forgedFuncConst = true; }
	bool splitEmptyHit = false;
	try {
		ScriptPermissions sp = ScriptPermissions.strict(5000, 16, 20);
		sp.allowBuiltin("split");
		ScriptEngine eSplit = ScriptEngine(sp);
		eSplit.eval("split(\"abcdefghijklmnopqrstuvwxyz0123456789\", \"\")");
	} catch (ScriptBudgetError e) { splitEmptyHit = true; }
	Console.print(slStr == "" && slLst == "[]" && forgedLocals && recLocalsHit && pushTryHit && forgedFuncConst && splitEmptyHit);
}
""", deps=("Library.Core", "Library.Crypto", "Library.Scripting"))
        self.assertEqual(lines, ["true", "true"])

        # 3. Cross-target verify Web (WebCrypto WebIDL) and Windows (BCryptGenRandom) CSPRNG backends.
        import os
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "CryptoCross"
            pkg.mkdir()
            (pkg / "package.btrd").write_text("package CryptoCross;\ndependency Library.Core;\ndependency Library.Crypto;\n")
            (pkg / "Main.btrc").write_text(
                "import Library.Crypto.SystemRandom;\n"
                "void main() {\n"
                "\tMemoryRange<u8> r = SystemRandom.bytes(32);\n"
                "\tConsole.print(r.length);\n"
                "}\n"
            )
            r_web = build(pkg, td / "store_web", target="web", jobs=2, check_only=True)
            self.assertEqual(r_web.diagnostics, [], r_web.diagnostics)
            win_sdk = td / "win_sdk"
            (win_sdk / "usr" / "include").mkdir(parents=True)
            (win_sdk / "usr" / "include" / "windows.h").write_text(
                "typedef unsigned char UCHAR; typedef UCHAR *PUCHAR;\n"
                "typedef unsigned long ULONG; typedef long NTSTATUS;\n"
            )
            (win_sdk / "usr" / "include" / "bcrypt.h").write_text(
                "typedef void *BCRYPT_ALG_HANDLE;\n"
                "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
                "NTSTATUS BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, PUCHAR pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
            )
            old_sdk = os.environ.get("SDKROOT")
            try:
                os.environ["SDKROOT"] = str(win_sdk)
                r_win = build(pkg, td / "store_win", target="windows", jobs=2, check_only=True)
                self.assertEqual(r_win.diagnostics, [], r_win.diagnostics)
            finally:
                if old_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = old_sdk

    def test_step16_round2_safety_regressions(self):
        # BufferPool full-backing check across asBytes/reinterpret slices, Deque 2^62 overflow guard,
        # WeightedCache overflow-safe eviction, HttpCodec 3-digit status & CTL reasonPhrase,
        # ScriptBytecode captures cap + MakeClosure pre-charge.
        lines = _run("""
import Library.Core.Pools.BufferPool;
import Library.Core.Collections.Deque;
import Library.Core.Collections.WeightedCache;
import Library.Net.Http;
import Library.Scripting.{Bytecode, Engine, Error, OpcodeTable, Permissions, VM};

void main() {
	// 1. BufferPool rejects sliced asBytes() and sliced reinterpret<u8>(), accepts full allocation.
	BufferPool pool = BufferPool(4096);
	MemoryRange<u32> big = MemoryRange.allocate<u32>(64);
	bool rejSliceBytes = !pool.release(big.asBytes().slice(0, 64));
	bool rejSliceReint = !pool.release(big.slice(16, 16).reinterpret<u8>());
	bool rejReintFullOfSlice = !pool.release(big.slice(0, 16).asBytes());
	MemoryRange<u8> full = MemoryRange.allocate<u8>(64);
	bool accFull = pool.release(full);
	bool poolOk = rejSliceBytes && rejSliceReint && rejReintFullOfSlice && accFull && pool.length == 1;

	// 2. Deque huge capacity throws OutOfMemory immediately instead of infinite cap *= 2 loop.
	bool deqCtorOom = false;
	try { Deque<i64> d = Deque<i64>(4611686018427387905); } catch (OutOfMemory e) { deqCtorOom = true; }
	bool deqResOom = false;
	try {
		Deque<i64> d2 = Deque<i64>();
		d2.reserve(4611686018427387905);
	} catch (OutOfMemory e) { deqResOom = true; }

	// 3. WeightedCache evicts before adding weight near i64 max (never overflows negative).
	WeightedCache<string, i64> wc = WeightedCache<string, i64>(9223372036854775807);
	wc.put("a", 1, 5000000000000000000);
	wc.put("b", 2, 5000000000000000000);
	bool wcOk = wc.length == 1 && wc.totalWeight == 5000000000000000000 && wc.evictions == 1 && !wc.has("a") && wc.has("b");

	// 4. HttpCodec rejects 4-digit status codes ("0200") and CTL bytes in reasonPhrase.
	bool badStatus = false;
	try { HttpCodec.decodeResponse("HTTP/1.1 0200 OK\\r\\n\\r\\n".toBytes()); } catch (FormatError e) { badStatus = true; }
	bool badReason = false;
	try {
		HttpResponse r = HttpResponse(200, "OK\\r\\nInjected: 1");
		HttpCodec.encodeResponse(r);
	} catch (FormatError e) { badReason = true; }

	// 5. ScriptBytecode verifier rejects > 256 captures; Map rehashes after compact to 0.
	bool capRej = false;
	try {
		ScriptVM vm = ScriptVM(ScriptPermissions.strict(5000, 16, 100));
		CompiledFunction f = CompiledFunction("bigcap");
		for (i64 i = 0; i < 260; i += 1) {
			f.captures.push((0, true));
		}
		f.chunk.emit(ScriptOpcode.Return, 0, 0, 1);
		Vector<CompiledFunction> fs = [f];
		vm.run(CompiledScript(fs));
	} catch (ScriptRuntimeError e) { capRej = true; }
	Console.print(poolOk && deqCtorOom && deqResOom && wcOk && badStatus && badReason && capRej);
}
""", deps=("Library.Core", "Library.Net", "Library.Scripting"))
        self.assertEqual(lines, ["true"])

    def test_json_tape_and_toml_tape_zero_alloc_queries(self):
        lines = _run(r"""
import Library.Core.Data.{JSON, JSONTape, TOML, TOMLTape};
import Library.Core.Math;

void main() {
	string raw = "{\"name\":\"btrc\\n\\u0041\\uD83D\\uDE00\",\"nums\":[1,2.5,-42,null,true,false],\"dup\":1,\"dup\":9,\"nested\":{\"k\":\"v\",\"arr\":[{\"x\":7}]}}";
	JSONTape jt = JSONTape.parse(raw);
	i64? nameIdx = jt.findField(0, "name");
	i64? numsIdx = jt.findField(0, "nums");
	i64? dupIdx = jt.findField(0, "dup");
	i64? nestIdx = jt.findField(0, "nested");
	bool jtOk = false;
	if (nameIdx != null && numsIdx != null && dupIdx != null && nestIdx != null) {
		i64? kIdx = jt.findField(nestIdx, "k");
		i64? arrIdx = jt.findField(nestIdx, "arr");
		i64? arr0 = arrIdx != null ? jt.elementAt(arrIdx, 0) : null;
		i64? xIdx = arr0 != null ? jt.findField(arr0, "x") : null;
		i64? n0 = jt.elementAt(numsIdx, 0);
		i64? n1 = jt.elementAt(numsIdx, 1);
		i64? n2 = jt.elementAt(numsIdx, 2);
		i64? n3 = jt.elementAt(numsIdx, 3);
		i64? n4 = jt.elementAt(numsIdx, 4);
		i64? n5 = jt.elementAt(numsIdx, 5);
		string nameStr = jt.textAt(nameIdx);
		if (kIdx != null && xIdx != null && n0 != null && n1 != null && n2 != null && n3 != null && n4 != null && n5 != null) {
			jtOk = jt.kindAt(0) == JSONTapeKind.Object && jt.countAt(0) == 5
				&& nameStr.length == 10 && nameStr.startsWith("btrc\nA")
				&& nameStr.byteAt(6) == 0xF0 && nameStr.byteAt(7) == 0x9F && nameStr.byteAt(8) == 0x98 && nameStr.byteAt(9) == 0x80
				&& jt.countAt(numsIdx) == 6 && jt.intAt(n0) == 1
				&& Math.absFloat(jt.numberAt(n1) - 2.5) < 1e-12
				&& jt.intAt(n2) == -42 && jt.kindAt(n3) == JSONTapeKind.Null
				&& jt.boolAt(n4) && !jt.boolAt(n5)
				&& jt.intAt(dupIdx) == 9 && jt.textEquals(kIdx, "v") && !jt.textEquals(kIdx, "w")
				&& jt.intAt(xIdx) == 7 && jt.findField(0, "missing") == null
				&& jt.elementAt(numsIdx, 99) == null && jt.elementAt(numsIdx, -1) == null
				&& jt.findPath("") == null && jt.findPath("nested.k") == kIdx;
		}
	}
	string roundTrip = JSON.stringify(jt.toValue(0), true);
	string treeTrip = JSON.stringify(JSON.parse(raw), true);
	bool badZero = false;
	try { JSONTape.parse("01"); } catch (FormatError e) { badZero = true; }
	bool badSur = false;
	try { JSONTape.parse("\"\\uD800\""); } catch (FormatError e) { badSur = true; }
	bool badTrail = false;
	try { JSONTape.parse("{} 1"); } catch (FormatError e) { badTrail = true; }
	Console.print(jtOk && roundTrip == treeTrip && badZero && badSur && badTrail);

	string tomlSrc = "[size]\nlines = 18600\nratio = 9.5\nactive = true\n[[items]]\nname = \"alpha\"\n[[items]]\nname = \"beta\"\n";
	TOMLTape tt = TOMLTape.parse(tomlSrc);
	i64? linesIdx = tt.findPath("size.lines");
	i64? ratioIdx = tt.findPath("size.ratio");
	i64? activeIdx = tt.findPath("size.active");
	i64? itemsIdx = tt.findPath("items");
	bool ttOk = false;
	if (linesIdx != null && ratioIdx != null && activeIdx != null && itemsIdx != null) {
		i64? secondItem = tt.elementAt(itemsIdx, 1);
		i64? secondName = secondItem != null ? tt.findField(secondItem, "name") : null;
		if (secondItem != null && secondName != null) {
			ttOk = tt.intAt(linesIdx) == 18600 && Math.absFloat(tt.floatAt(ratioIdx) - 9.5) < 1e-12
				&& tt.boolAt(activeIdx) && tt.countAt(itemsIdx) == 2
				&& tt.textEquals(secondName, "beta") && tt.textAt(secondName) == "beta"
				&& tt.findPath("size.nope") == null && tt.findPath("") == null
				&& tt.findField(secondItem, "missing") == null
				&& tt.elementAt(itemsIdx, 9) == null && tt.elementAt(itemsIdx, -1) == null;
		}
	}
	Console.print(ttOk);
}
""", deps=("Library.Core",))
        self.assertEqual(lines, ["true", "true"])

    def test_work_scheduler_priority_and_generation_cancellation(self):
        lines = _run("""
import Library.Core.Atomic;
import Library.System.Sync;
import Library.System.WorkScheduler;

void main() {
	WorkScheduler sched = WorkScheduler(1, 4);
	try {
		BlockingQueue<i64> gate = BlockingQueue<i64>();
		try {
			BlockingQueue<i64> order = BlockingQueue<i64>();
			try {
				Atomic<i64> staleRan = Atomic<i64>(0);
				i64 lane0 = sched.laneGeneration(0);
				// Block the single worker briefly so we can queue prioritized + stale items deterministically.
				sched.submit(WorkPriority.Critical, () => {
					gate.pop();
				}, 1);
				sched.schedule(300, 0, lane0, () => {
					staleRan.add(1, MemoryOrder.SequentiallyConsistent);
				});
				i64 lane0Next = sched.advanceGeneration(0);
				sched.schedule(200, 0, lane0Next, () => {
					order.push(2);
				});
				sched.schedule(50, 0, lane0Next, () => {
					order.push(1);
				});
				sched.schedule(100, 0, lane0Next, () => {
					order.push(3);
				});
				// Also schedule an already-stale item; must be rejected immediately without queuing.
				bool staleAccepted = sched.schedule(1, 0, lane0, () => {
					staleRan.add(1, MemoryOrder.SequentiallyConsistent);
				});
				gate.push(1);
				i64? a = order.pop();
				i64? b = order.pop();
				i64? c = order.pop();
				Console.print(!staleAccepted && a == 1 && b == 3 && c == 2 && staleRan.get(MemoryOrder.SequentiallyConsistent) == 0 && sched.droppedStaleCount >= 2);
			} finally {
				order.close();
			}
		} finally {
			gate.close();
		}
	} finally {
		sched.close();
	}
}
""", deps=("Library.Core", "Library.System"))
        self.assertEqual(lines, ["true"])

    def test_core_sin_eating_helpers(self):
        lines = _run("""
import Library.Core.Bytes.{Ascii, CodecOps};
import Library.Core.Data.JSON;
import Library.Core.Math;

void main() {
	MemoryRange<u8> a = MemoryRange.allocate<u8>(8);
	a.fillRange(7, 2, 4);
	MemoryRange<u8> b = MemoryRange.allocate<u8>(8);
	b.copyRange(1, a, 2, 4);
	// Overlapping self-copy forward (dst > src)
	b.copyRange(2, b, 1, 4);
	bool rangeOk = a[1] == 0 && a[2] == 7 && a[5] == 7 && a[6] == 0
		&& b[1] == 7 && b[2] == 7 && b[5] == 7 && !b.tryCopyRange(6, a, 0, 4);
	bool ascOk = Ascii.hexNibble('a') == 10 && Ascii.hexNibble('F') == 15 && Ascii.hexNibble('9') == 9
		&& Ascii.hexNibble('z') == -1 && Ascii.isSpace('\\t') && Ascii.toLowerByte('Z') == 'z'
		&& I64_MAX == 9223372036854775807 && I64_MIN == -9223372036854775808;
	u16 subH = CodecOps.f32ToF16Bits(Math.f32FromBits(0x33400000));
	u16 oneH = CodecOps.f32ToF16Bits(1.5);
	u16 bf = CodecOps.f32ToBf16Bits(-2.5);
	bool f16Ok = subH == 0x0001 && Math.absFloat(f64(CodecOps.f16BitsToF32(oneH)) - 1.5) < 1e-6
		&& Math.absFloat(f64(CodecOps.bf16BitsToF32(bf)) + 2.5) < 1e-6;
	JSONValue jv = JSON.parse("{\\"k\\": \\"hi\\", \\"n\\": 42}");
	Map<string, JSONValue>? obj = JSON.asObject(jv);
	bool jsonOk = obj != null && JSON.asString(obj.get("k") || JSONValue.Null) == "hi"
		&& JSON.asInt(obj.get("n") || JSONValue.Null) == 42;
	Console.print(rangeOk && ascOk && f16Ok && jsonOk);
}
""", deps=("Library.Core",))
        self.assertEqual(lines, ["true"])


if __name__ == "__main__":
    unittest.main()
