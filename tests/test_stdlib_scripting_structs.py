"""Tests for `Library.Scripting` and Round-2 value-struct layout, hashing, codec, and DSP invariants.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_scripting_structs.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from test_build import run_program  # noqa: E402


class _SharedStoreTestCase(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str, *, native: bool = False) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps, native=native))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, 60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.splitlines()


class TestStdlibScripting(_SharedStoreTestCase):
    def test_language_semantics_closures_collections_try_catch_and_host_callbacks(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Bytecode, Engine, Error, Permissions, Value};

void main() {
	ScriptPermissions perms = ScriptPermissions();
	perms.grant("addTax");
	ScriptEngine eng = ScriptEngine(perms);

	// 1. Pratt precedence, unary, ternary, and short-circuit && / ||
	Console.print(eng.eval("2 + 3 * 4 - 10 / 2 + 7 % 4").toString());
	Console.print(eng.eval("!(3 > 5) ? (2 == 2 ? 10 : 20) : 30").toString());
	Console.print(eng.eval("let hits = 0; fn bump(v) { hits += 1; return v; } let a = false && bump(true); let b = true || bump(false); hits").toString());

	// 2. Recursion (Fibonacci) + lexical closures with mutable capture + arrow lambdas
	Console.print(eng.eval("fn fib(n) { if (n <= 1) { return n; } return fib(n - 1) + fib(n - 2); } fib(12)").toString());
	Console.print(eng.eval("fn counter(init) { let v = init; return (step) => { v += step; return v; }; } let c = counter(10); let r1 = c(3); let r2 = c(5); r1 * 100 + r2").toString());
	Console.print(eng.eval("let sq = x => x * x; sq(9)").toString());

	// 3. Lists, maps, indexing, member access, loops (for-in, C-for, break/continue), builtins
	Console.print(eng.eval("let xs = [10, 20, 30]; xs[1] += 5; push(xs, 40); let total = 0; for (let x in xs) { if (x == 10) { continue; } total += x; } total").toString());
	Console.print(eng.eval("let m = { name: \"btrc\", score: 10 }; m.score += 32; m.name + \":\" + str(m.score) + \":\" + str(contains(m, \"score\"))").toString());
	Console.print(eng.eval("let s = 0; for (let i = 0; i < 10; i += 1) { if (i == 5) { break; } s += i; } join(split(\"a,b,c\", \",\"), \"-\") + \":\" + str(s) + \":\" + str(len(range(1, 5)))").toString());

	// 4. try / catch / throw across function frames & runtime errors (div by zero)
	Console.print(eng.eval("fn boom() { throw \"bad-input\"; } let out = \"\"; try { boom(); } catch (e) { out = \"caught:\" + e; } out").toString());
	Console.print(eng.eval("let out = \"\"; try { let z = 10 / 0; } catch (e) { out = e; } out").toString());

	// 5. First-class host callbacks, globals, call(), print output capture, and disassembly
	eng.setGlobal("taxRate", ScriptValue.ofInt(10));
	eng.registerHostFunction("addTax", (Vector<ScriptValue> args) => ScriptValue.ofInt(args[0].asInt() + args[1].asInt()));
	eng.eval("fn invoice(base) { let total = addTax(base, taxRate); print(\"total\", total); return total; }");
	Vector<ScriptValue> callArgs = Vector<ScriptValue>(1);
	callArgs.push(ScriptValue.ofInt(90));
	Console.print(eng.call("invoice", callArgs).toString());
	Vector<string> printed = eng.output();
	Console.print(printed.length == 1 ? printed[0] : "wrong");

	CompiledScript cs = eng.compile("1 + 2");
	ScriptValue sumVal = eng.run(cs);
	bool propsOk = sumVal.isInt && sumVal.isTruthy && !sumVal.isNull && eng.instructionsUsed > 0;
	string extraBuiltins = eng.eval("let arr = [3, 1, 2]; let last = pop(arr); str(abs(-7)) + \":\" + str(min(4, 2)) + \":\" + str(max(4, 2)) + \":\" + str(last) + \":\" + str(contains(arr, 1)) + \":\" + str(len(keys({a:1,b:2}))) + \":\" + str(len(values({a:1,b:2}))) + \":\" + str(len(range(3)))").toString();
	Console.print(cs.disassemble().contains("ADD") && propsOk && extraBuiltins == "7:2:4:2:true:2:2:3");
}
""")
        expected = [
            "12", "10", "0", "144", "1318", "81", "95", "btrc:42:true",
            "a-b-c:10:4", "caught:bad-input", "division by zero", "100", "total 100", "true",
        ]
        self.assertEqual(lines, expected)

    def test_strict_sandbox_uncatchable_budgets_depth_memory_and_permissions(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Engine, Error, Permissions, Value};

void main() {
	// 1. Infinite loop hits ScriptBudgetError and CANNOT be caught by script try/catch!
	ScriptEngine eng1 = ScriptEngine(ScriptPermissions.strict(300, 16, 100));
	bool loopCaughtAsBudget = false;
	try {
		eng1.eval("try { while (true) {} } catch (e) { 12345 }");
	} catch (ScriptBudgetError e) {
		loopCaughtAsBudget = true;
	}
	Console.print(loopCaughtAsBudget);

	// 2. Deep recursion hits call-depth ScriptBudgetError and CANNOT be caught by script try/catch!
	ScriptEngine eng2 = ScriptEngine(ScriptPermissions.strict(50000, 10, 500));
	bool depthCaughtAsBudget = false;
	try {
		eng2.eval("fn dive(n) { return dive(n + 1); } try { dive(0); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		depthCaughtAsBudget = true;
	}
	Console.print(depthCaughtAsBudget);

	// 3. Memory allocation bomb hits memory ScriptBudgetError (uncatchable)!
	ScriptPermissions memPerms = ScriptPermissions.strict(50000, 16, 20);
	memPerms.allowBuiltin("range");
	ScriptEngine eng3 = ScriptEngine(memPerms);
	bool memCaughtAsBudget = false;
	try {
		eng3.eval("try { range(100); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		memCaughtAsBudget = true;
	}
	Console.print(memCaughtAsBudget);

	// 4. Disallowed builtin throws uncatchable ScriptSandboxError!
	ScriptEngine eng4 = ScriptEngine(ScriptPermissions.strict(5000, 16, 100));
	bool disallowedHit = false;
	try {
		eng4.eval("try { len([1, 2, 3]); } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		disallowedHit = true;
	}
	Console.print(disallowedHit);

	// 5. Read-only sandbox forbids index mutation and push() with uncatchable ScriptSandboxError!
	ScriptEngine eng5 = ScriptEngine(ScriptPermissions.readOnly());
	bool roIndexHit = false;
	try {
		eng5.eval("let a = [1, 2]; try { a[0] = 9; } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		roIndexHit = true;
	}
	bool roPushHit = false;
	try {
		eng5.eval("let b = [1, 2]; try { push(b, 3); } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		roPushHit = true;
	}
	Console.print(roIndexHit && roPushHit);

	// 6. Compile error carries line info + ScriptPermissions mutation isolation & negative quota rejection
	bool compileErr = false;
	try { eng5.compile("let x = 1 +\n \"unterminated"); } catch (ScriptCompileError e) { compileErr = e.line == 2; }
	ScriptPermissions isoP = ScriptPermissions.strict(5000, 16, 100);
	ScriptEngine engIso = ScriptEngine(isoP);
	isoP.allowAllBuiltins = true;
	isoP.allowBuiltin("len");
	ScriptPermissions snapP = engIso.permissions;
	snapP.allowAllBuiltins = true;
	snapP.allowBuiltin("len");
	bool permIsoOk = false;
	try { engIso.eval("len([1, 2])"); } catch (ScriptSandboxError e) { permIsoOk = true; }
	bool negQuotaOk = false;
	try { ScriptPermissions.strict(-1, 16, 100); } catch (InvalidArgumentError e) { negQuotaOk = true; }
	ScriptPermissions negP = ScriptPermissions();
	negP.maxCallDepth = -5;
	bool negVmOk = false;
	try { ScriptEngine(negP); } catch (InvalidArgumentError e) { negVmOk = true; }
	Console.print(compileErr && permIsoOk && negQuotaOk && negVmOk);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_adversarial_sandbox_recursion_cycles_bytecode_and_numerics(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Bytecode, Engine, Error, Opcode, Permissions, Value};

void main() {
	// 1. String concat bomb MUST throw uncatchable ScriptBudgetError before allocating MBs!
	ScriptEngine eBomb = ScriptEngine(ScriptPermissions.strict(50000, 16, 200));
	bool concatHit = false;
	try {
		eBomb.eval("let s = \"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\"; try { for (let i = 0; i < 18; i += 1) { s = s + s; } } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		concatHit = true;
	}
	// 2. join() and str() amplification bombs MUST throw uncatchable ScriptBudgetError!
	ScriptPermissions ampP = ScriptPermissions.strict(50000, 16, 90);
	ampP.allowBuiltin("push");
	ampP.allowBuiltin("join");
	ampP.allowBuiltin("str");
	bool joinHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { join(xs, s); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		joinHit = true;
	}
	bool strHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { str(xs); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		strHit = true;
	}
	bool throwBombHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { throw xs; } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		throwBombHit = true;
	}
	Console.print(concatHit && joinHit && strHit && throwBombHit);

	// 3. Deep compiler nesting (parens, blocks, else-if chain) throws ScriptCompileError cleanly (NO SIGSEGV!)
	ScriptEngine eng = ScriptEngine();
	StringBuilder deepExpr = StringBuilder();
	for (i64 i = 0; i < 2000; i += 1) { deepExpr.append("("); }
	deepExpr.append("1");
	for (i64 i = 0; i < 2000; i += 1) { deepExpr.append(")"); }
	bool deepExprErr = false;
	try { eng.compile(deepExpr.toString()); } catch (ScriptCompileError e) { deepExprErr = true; }
	StringBuilder deepBlk = StringBuilder();
	for (i64 i = 0; i < 120; i += 1) { deepBlk.append("{ "); }
	deepBlk.append("1;");
	for (i64 i = 0; i < 120; i += 1) { deepBlk.append(" }"); }
	bool deepBlkErr = false;
	try { eng.compile(deepBlk.toString()); } catch (ScriptCompileError e) { deepBlkErr = true; }
	StringBuilder deepIf = StringBuilder();
	deepIf.append("if (false) { 1; }");
	for (i64 i = 0; i < 110; i += 1) { deepIf.append(" else if (false) { 1; }"); }
	bool deepIfErr = false;
	try { eng.compile(deepIf.toString()); } catch (ScriptCompileError e) { deepIfErr = true; }
	Console.print(deepExprErr && deepBlkErr && deepIfErr);

	// 4. Cyclic list/map str() and == NEVER SIGSEGV!
	string cycList = eng.eval("let a = [1]; a[0] = a; str(a)").toString();
	string cycMap = eng.eval("let m = { k: 1 }; m.self = m; str(m)").toString();
	string cycEq = eng.eval("let a = [1]; a[0] = a; let b = [1]; b[0] = b; let hit = false; try { let r = a == b; } catch (e) { hit = true; } hit").toString();
	Console.print(cycList.contains("...") && cycMap.contains("...") && cycEq == "true");

	// 5. Malformed bytecode (empty, Jump -1, Const 99, MakeList 10, MakeMap/Call i64.max, entry upval, fwd closure, fall-off TryHandler, PopTry)
	ScriptEngine vm = ScriptEngine(ScriptPermissions());
	bool badEmpty = false;
	try { vm.run(CompiledScript(Vector<CompiledFunction>())); } catch (ScriptRuntimeError e) { badEmpty = true; }
	bool badJump = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.Jump, -1, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badJump = true; }
	bool badConst = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.Const, 99, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badConst = true; }
	bool badList = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.MakeList, 10, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badList = true; }
	bool badMapMax = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.MakeMap, 9223372036854775807, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badMapMax = true; }
	bool badCallMax = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.LoadNull, 0, 0, 1); f.chunk.emit(ScriptOpcode.Call, 9223372036854775807, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badCallMax = true; }
	bool badEntryCap = false;
	try { CompiledFunction f = CompiledFunction("b"); f.captures.push((0, true)); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badEntryCap = true; }
	bool badFwdCap = false;
	try { CompiledFunction f0 = CompiledFunction("e"); f0.chunk.emit(ScriptOpcode.MakeClosure, 1, 0, 1); CompiledFunction f1 = CompiledFunction("c"); f1.captures.push((0, true)); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f0); fs.push(f1); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badFwdCap = true; }
	bool fallOffOk = false;
	try {
		CompiledFunction f0 = CompiledFunction("e");
		f0.chunk.emit(ScriptOpcode.MakeClosure, 1, 0, 1);
		f0.chunk.emit(ScriptOpcode.Call, 0, 0, 1);
		f0.chunk.emit(ScriptOpcode.Throw, 0, 0, 1);
		CompiledFunction f1 = CompiledFunction("c");
		f1.localCount = 1;
		f1.chunk.emit(ScriptOpcode.PushTry, 1, 0, 1);
		Vector<CompiledFunction> fs = Vector<CompiledFunction>();
		fs.push(f0);
		fs.push(f1);
		vm.run(CompiledScript(fs));
	} catch (ScriptRuntimeError e) { fallOffOk = true; }
	bool badPopTry = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.PopTry, 0, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badPopTry = true; }
	Console.print(badEmpty && badJump && badConst && badList && badMapMax && badCallMax && badEntryCap && badFwdCap && fallOffOk && badPopTry);

	// 6. Variant-exact constant interning: Int(1) != Float(1.0)
	Console.print(eng.eval("let a = 1; let b = 1.0; type(a) + \":\" + type(b) + \":\" + str(b / 2)").toString());

	// 7. for-in uses OpLen (works under strict no-builtins AND shadowed let len = 999)
	ScriptEngine eStrict = ScriptEngine(ScriptPermissions.strict(5000, 16, 100));
	Console.print(eStrict.eval("let len = 999; let s = 0; for (let x in [10, 20, 30]) { s += x; } s + len").toString());

	// 8. int(Inf/NaN/out-of-range), range() overflow safety, exact i64 compare, i64.min / -1
	string intInf = eng.eval("let r = \"ok\"; try { int(1e300 * 1e300); } catch (e) { r = \"err\"; } r").toString();
	string intBig = eng.eval("let r = \"ok\"; try { int(1e30); } catch (e) { r = \"err\"; } r").toString();
	string rngPos = eng.eval("str(range(9223372036854775800, 9223372036854775807, 10))").toString();
	string rngNeg = eng.eval("str(range(-9223372036854775800, -9223372036854775807, -10))").toString();
	string i64Cmp = eng.eval("9007199254740992 < 9007199254740993 && 9007199254740993 > 9007199254740992").toString();
	string minDiv = eng.eval("let m = -9223372036854775807 - 1; let r = \"ok\"; try { let z = m / -1; } catch (e) { r = e; } r").toString();
	Console.print(f"{intInf}|{intBig}|{rngPos}|{rngNeg}|{i64Cmp}|{minDiv}");

	// 9. Read-only sandbox blocks SetGlobal & DefineGlobal overwrite + hex overflow + post-verify bytecode mutation isolation
	ScriptEngine eRo = ScriptEngine(ScriptPermissions.readOnly());
	eRo.setGlobal("cfg", ScriptValue.ofInt(1));
	bool roGlobalHit = false;
	try { eRo.eval("try { cfg = 2; } catch (e) { 0 }"); } catch (ScriptSandboxError e) { roGlobalHit = true; }
	bool roRedefHit = false;
	try { eRo.eval("let cfg = 2;"); } catch (ScriptSandboxError e) { roRedefHit = true; }
	bool hexOvfHit = false;
	try { eng.compile("0x8000000000000000"); } catch (ScriptCompileError e) { hexOvfHit = true; }
	CompiledScript isoCs = eng.compile("fn get42() { mutate(); return 42; } get42()");
	ScriptPermissions isoPerms = ScriptPermissions();
	isoPerms.grant("mutate");
	ScriptEngine isoVm = ScriptEngine(isoPerms);
	isoVm.registerHostFunction("mutate", (Vector<ScriptValue> args) => {
		isoCs.functions[1].chunk.patchA(0, 999999);
		isoCs.functions[1].chunk.constants.clear();
		isoCs.functions[1].localCount = 50000;
		return ScriptValue.ofNull();
	});
	bool bcIsoOk = isoVm.run(isoCs).asInt() == 42 && isoVm.call("get42", Vector<ScriptValue>()).asInt() == 42;
	Console.print(roGlobalHit && roRedefHit && hexOvfHit && bcIsoOk);
}
""")
        expected = [
            "true", "true", "true", "true", "int:float:0.5", "1059",
            "err|err|[9223372036854775800]|[-9223372036854775800]|true|integer division overflow", "true",
        ]
        self.assertEqual(lines, expected)


class TestStdlibRound2Structs(_SharedStoreTestCase):
    def test_script_value_splitmix_exact_int_float_and_bounded_cyclic_map_hash(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.Value;

void main() {
	// 1. Integer distribution across 512 consecutive integers (low 9 bits must spread widely, not cluster on 1 bucket).
	Set<u64> fullHashes = Set<u64>();
	Set<u64> lowBuckets = Set<u64>();
	Map<ScriptValue, i64> svMap = Map<ScriptValue, i64>();
	for (i64 i = -128; i < 384; i += 1) {
		ScriptValue sv = ScriptValue.ofInt(i);
		u64 h = sv.hashCode();
		fullHashes.add(h);
		lowBuckets.add(h & u64(511));
		svMap[sv] = i * 3;
	}
	bool mapLookupOk = true;
	for (i64 i = -32; i < 32; i += 1) {
		if ((svMap[ScriptValue.ofFloat(f64(i))] || -999999) != i * 3) {
			mapLookupOk = false;
		}
	}
	Console.print(fullHashes.length == 512 && lowBuckets.length > 250 && mapLookupOk);

	// 2. Exact Int/Float equality & hash consistency above 2^53 and at i64 boundaries.
	i64 p53 = 9007199254740992;
	i64 p53p1 = 9007199254740993;
	ScriptValue iP53 = ScriptValue.ofInt(p53);
	ScriptValue iP53p1 = ScriptValue.ofInt(p53p1);
	ScriptValue fP53 = ScriptValue.ofFloat(9007199254740992.0);
	ScriptValue iZero = ScriptValue.ofInt(0);
	ScriptValue fNegZero = ScriptValue.ofFloat(-0.0);
	ScriptValue iMin = ScriptValue.ofInt(-9223372036854775807 - 1);
	ScriptValue fMin = ScriptValue.ofFloat(-9223372036854775808.0);
	ScriptValue iMax = ScriptValue.ofInt(9223372036854775807);
	ScriptValue fTwo63 = ScriptValue.ofFloat(9223372036854775808.0);
	bool eqExact = iP53 == fP53 && fP53 == iP53 && !(iP53p1 == fP53) && !(fP53 == iP53p1)
		&& iZero == fNegZero && fNegZero == iZero
		&& iMin == fMin && fMin == iMin && !(iMax == fTwo63) && !(fTwo63 == iMax);
	bool hashExact = iP53.hashCode() == fP53.hashCode() && iP53p1.hashCode() != iP53.hashCode()
		&& iZero.hashCode() == fNegZero.hashCode() && iMin.hashCode() == fMin.hashCode();
	Map<ScriptValue, i64> bigMap = Map<ScriptValue, i64>();
	bigMap[iP53] = 100;
	bigMap[iP53p1] = 200;
	bool bigMapOk = (bigMap[fP53] || -1) == 100 && (bigMap[iP53p1] || -1) == 200 && bigMap.length == 2;
	Console.print(eqExact && hashExact && bigMapOk);

	// 3. Cyclic ScriptData.Map hashing stays strictly bounded & order-independent (including > 16 entries).
	Map<string, ScriptValue> cyc = Map<string, ScriptValue>();
	ScriptValue cycVal = ScriptValue.ofMap(cyc);
	for (i64 i = 0; i < 16; i += 1) {
		cyc[f"k{i}"] = cycVal;
	}
	u64 cycHash = cycVal.hashCode();
	Map<string, ScriptValue> m1 = Map<string, ScriptValue>();
	Map<string, ScriptValue> m2 = Map<string, ScriptValue>();
	m1["a"] = ScriptValue.ofInt(1);
	m1["b"] = ScriptValue.ofFloat(2.0);
	m2["b"] = ScriptValue.ofInt(2);
	m2["a"] = ScriptValue.ofFloat(1.0);
	ScriptValue vm1 = ScriptValue.ofMap(m1);
	ScriptValue vm2 = ScriptValue.ofMap(m2);
	Map<string, ScriptValue> big1 = Map<string, ScriptValue>();
	Map<string, ScriptValue> big2 = Map<string, ScriptValue>();
	for (i64 i = 0; i < 20; i += 1) {
		big1[f"e{i}"] = ScriptValue.ofInt(i);
		big2[f"e{19 - i}"] = ScriptValue.ofInt(19 - i);
	}
	ScriptValue vBig1 = ScriptValue.ofMap(big1);
	ScriptValue vBig2 = ScriptValue.ofMap(big2);
	bool scalarFastOk = ScriptValue.ofNull().toString() == "null" && ScriptValue.ofBool(true).toString() == "true"
		&& ScriptValue.ofInt(42).toString() == "42" && ScriptValue.ofText("hi").toString() == "hi"
		&& ScriptValue.ofFunc(3).toString() == "<fn#3>" && ScriptValue.ofNative("abs").toString() == "<native:abs>"
		&& ScriptValue.ofFunc(3) == ScriptValue.ofFunc(3) && ScriptValue.ofNative("abs") == ScriptValue.ofNative("abs");
	Console.print(cycHash != u64(0) && vm1 == vm2 && vm1.hashCode() == vm2.hashCode()
		&& vBig1 == vBig2 && vBig1.hashCode() == vBig2.hashCode() && scalarFastOk);
	cyc.clear(); // it has itself
}
""")
        self.assertEqual(lines, ["true", "true", "true"])

    def test_hardware_media_system_packed_layouts_and_realtime_codecs(self):
        lines = self._run([
            "Library.Core",
            "Library.Commands",
            "Library.Image",
            "Library.Hardware",
            "Library.System",
            "Library.Scripting",
        ], r"""
import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Bytes.Bytes;
import Library.Core.Data.JSON;
import Library.Core.Math.ParameterRange;
import Library.Hardware.{Bluetooth, Gamepad, HID, PacketHeaders, USB};
import Library.Image.{Exif, ExifTables, RawImage};
import Library.Scripting.{Bytecode, Opcode};
import Library.System.{Env, File, PowerState, ProcessMetrics};

u64 hashViaInterface(IHashable h) {
	return h.hashCode();
}

@layout(little) struct ReportHeader {
	u8 id = 0;
	u8 kind = 0;
	u16 length = 0;
}

@realtime bool realtimePacketRoundTrip(MemoryRange<u8> buf) {
	ReportHeader hdr = ReportHeader(u8(7), u8(2), u16(512));
	if (!buf.tryWrite(4, hdr)) {
		return false;
	}
	ReportHeader? dec = buf.tryRead<ReportHeader>(4);
	if (dec == null || !(dec == hdr)) {
		return false;
	}
	if (buf.tryWrite(buf.length - 2, hdr) || buf.tryWrite(-1, hdr)) {
		return false;
	}
	bool codecOpsOk = Bytes.tryWriteU64BE(buf, 0, u64(0x0102030405060708))
		&& (Bytes.tryReadU64BE(buf, 0) || u64(0)) == u64(0x0102030405060708)
		&& Bytes.tryReadU64BE(buf, buf.length - 4) == null
		&& !Bytes.tryWriteU64BE(buf, buf.length - 4, u64(1))
		&& Bytes.tryWriteF64LE(buf, 8, 3.25)
		&& (Bytes.tryReadF64LE(buf, 8) || 0.0) == 3.25;
	return codecOpsOk && buf.tryRead<ReportHeader>(buf.length - 2) == null;
}

@realtime bool verifyRealtimeConstructors() {
	GamepadState gs = GamepadState();
	HIDReportItem hi = HIDReportItem(HIDItemType.Main, u8(8), u8(1), u32(2), i32(2));
	HIDReportField hf = HIDReportField(HIDReportKind.Input, u8(0), u16(1), u32(1), u32(2), i32(-127), i32(127), u32(8), u32(2), u32(2));
	USBEndpointInfo ep = USBEndpointInfo(u8(0x81), u8(1), USBDirection.In, USBTransferType.Bulk, u16(64), u8(1));
	FileInfo fi = FileInfo(128, true, false, false, u32(0o644), 1000, u32(501));
	ProcessSnapshot ps = ProcessSnapshot(4096, 100, 200, 3);
	ProcessDelta pd = ProcessDelta(512, 50, 100, 1);
	ScriptInstruction si = ScriptInstruction(ScriptOpcode.Add, 1, 2, 3);
	return gs == GamepadState() && hi == HIDReportItem(HIDItemType.Main, u8(8), u8(1), u32(2), i32(2))
		&& hf == HIDReportField(HIDReportKind.Input, u8(0), u16(1), u32(1), u32(2), i32(-127), i32(127), u32(8), u32(2), u32(2))
		&& ep == USBEndpointInfo(u8(0x81), u8(1), USBDirection.In, USBTransferType.Bulk, u16(64), u8(1))
		&& fi == FileInfo(128, true, false, false, u32(0o644), 1000, u32(501))
		&& ps == ProcessSnapshot(4096, 100, 200, 3) && pd == ProcessDelta(512, 50, 100, 1)
		&& si == ScriptInstruction(ScriptOpcode.Add, 1, 2, 3);
}

void main() {
	Console.print(f"BLEAddress {@sizeOf<BLEAddress>()}, BluetoothUUID {@sizeOf<BluetoothUUID>()}");
	Console.print(f"HIDReportItem {@sizeOf<HIDReportItem>()}, GamepadState {@sizeOf<GamepadState>()}");
	Console.print(f"ExifEntry {@sizeOf<ExifEntry>()}, ScriptInstruction {@sizeOf<ScriptInstruction>()}");
	Console.print(f"PlatformInfo {@sizeOf<PlatformInfo>()}, FileInfo {@sizeOf<FileInfo>()}, PowerState {@sizeOf<PowerState>()}");

	BLEAddress pubAddr = BLEAddress.parse("AA:BB:CC:DD:EE:FF", BLEAddressType.Public);
	BLEAddress rndAddr = BLEAddress.parse("AA:BB:CC:DD:EE:FF", BLEAddressType.Random);
	MemoryRange<u8> pdu = MemoryRange.allocate<u8>(8);
	pdu[0] = 0x40; pdu[1] = 6;
	pdu[2] = 0xFF; pdu[3] = 0xEE; pdu[4] = 0xDD; pdu[5] = 0xCC; pdu[6] = 0xBB; pdu[7] = 0xAA;
	BLEAdvPacket parsedPDU = BLEAdvPacket.parsePDU(pdu, 0);
	BLEAddress? pduAddr = parsedPDU.advertiserAddress;
	Map<BluetoothUUID, i64> uuidMap = Map<BluetoothUUID, i64>();
	BluetoothUUID u1 = BluetoothUUID.fromShort16(u16(0x180F));
	BluetoothUUID u2 = BluetoothUUID.parse("180f");
	uuidMap[u1] = 99;
	MemoryRange<u8> adBytes = MemoryRange.allocate<u8>(2);
	adBytes[0] = 1; adBytes[1] = 2;
	BLEAdStructure ad1 = BLEAdStructure(u8(0x01), adBytes);
	BLEAdStructure ad2 = BLEAdStructure(u8(0x01), adBytes);
	ExifEntry ex1 = ExifEntry(u16(ExifTag.Orientation), ExifFieldType.Short, u32(1), ExifValue.Unsigned(u64(6)));
	ExifEntry ex2 = ExifEntry(u16(ExifTag.Orientation), ExifFieldType.Short, u32(1), ExifValue.Unsigned(u64(6)));
	CameraColorProfile cp1 = CameraColorProfile.linearSRGB(0.0, 65535.0);
	CameraColorProfile cp2 = CameraColorProfile.linearSRGB(0.0, 65535.0);
	Commands commands = Commands();
	CommandParameter src = CommandParameter("src", description = "input", positional = true);
	bool hwExifOk = pubAddr != rndAddr && pubAddr.toString() == "AA:BB:CC:DD:EE:FF" && f"{pubAddr}" == "AA:BB:CC:DD:EE:FF"
		&& pduAddr != null && pduAddr == rndAddr && pduAddr.addressType == BLEAddressType.Random
		&& u1 == u2 && u1.hashCode() == u2.hashCode() && hashViaInterface(u1) == u1.hashCode() && (uuidMap[u2] || -1) == 99
		&& ad1 == ad2 && ex1 == ex2 && ex1.tag == ExifTag.Orientation && ex1.tagName == "Orientation"
		&& cp1 == cp2 && PlatformInfo.current() == PlatformInfo.current()
		&& PowerState(BatteryStatus.Full, u8(100), true, false, true) == PowerState(BatteryStatus.Full, u8(100), true, false, true)
		&& commands.number("gain", "Gain", 0.5).range == ParameterRange(0.0, 1.0, 0.5)
		&& commands.number("cutoff", "Cutoff", 0.5, max = 2.0).range != ParameterRange(0.0, 1.0, 0.5)
		&& commands.text("title", "Title", "Untitled").value == "Untitled"
		&& src.name == "src" && src.required && src.positional && src.accepts(JSONValue.Text("a.btrc")) && !src.accepts(JSONValue.Int(1));
	Console.print(hwExifOk);

	// Compare the realtime packet writer with the layout of the same header.
	MemoryRange<u8> wire = MemoryRange.allocate<u8>(16);
	bool rtCodecOk = realtimePacketRoundTrip(wire);
	ReportHeader hEnc = ReportHeader(u8(7), u8(2), u16(512));
	MemoryRange<u8> refEnc = MemoryRange.allocate<u8>(Bytes.sizeOf<ReportHeader>());
	refEnc.write(0, hEnc);
	MemoryRange<u8> wire2 = MemoryRange.allocate<u8>(16);
	bool wireMatch = wire2.tryWrite(4, hEnc) && wire2[4] == refEnc[0] && wire2[5] == refEnc[1] && wire2[6] == refEnc[2] && wire2[7] == refEnc[3];
	Console.print(rtCodecOk && wireMatch && verifyRealtimeConstructors());
}
""", native=True)
        self.assertEqual(lines, [
            "BLEAddress 8, BluetoothUUID 16",
            "HIDReportItem 16, GamepadState 40",
            "ExifEntry 48, ScriptInstruction 32",
            "PlatformInfo 1, FileInfo 32, PowerState 6",
            "true", "true",
        ])

    def test_audio_dsp_slab_parity_and_packed_layouts(self):
        lines = self._run(["Library.Core", "Library.Audio"], r"""
import Library.Audio.DSP.{AudioMath, AudioParameters, AudioProcessor, BiquadFilter, Effects, ReverbDelay, SignalGraph, SmoothParam};
import Library.Audio.{AudioTransport, MIDI};
import Library.Core.Collections.Handle;
import Library.Core.Math.Curve;

@dsp bool verifyDspConstructors() {
	BiquadFilter bf = BiquadFilter();
	TempoEntry te = TempoEntry(480, 500000, 0.5);
	MPEVoice mv = MPEVoice();
	SignalEdge se = SignalEdge(Handle<SignalNode>(1), Handle<SignalNode>(2), 0.75);
	return bf.processSample(1.0) == 1.0 && te.tick == 480 && mv.timbre == 0.5 && se.gain == 0.75;
}

void main() {
	// 1. 64B cache-line aligned Audio DSP structs + BiquadProcessor 64B-aligned alloc + @dsp constructors + MIDIFile.decode empty metaBytes == null.
	bool audioSizesOk = @sizeOf<BiquadFilter>() == 64 && @alignOf<BiquadFilter>() == 64
		&& @sizeOf<SmoothParam>() == 64 && @alignOf<SmoothParam>() == 64
		&& @sizeOf<AudioTransport>() == 64 && @alignOf<AudioTransport>() == 64;
	BiquadProcessor bp = BiquadProcessor(BiquadType.LowPass, 1000.0, 0.707, 0.0);
	IAudioProcessorState bpState = bp.newState(48000.0, 64);
	MemoryRange<f32> bpL = MemoryRange.allocate<f32>(16);
	MemoryRange<f32> bpR = MemoryRange.allocate<f32>(16);
	bpL[0] = 1.0; bpR[0] = -1.0;
	bpState.processBlock(bpL, bpR, 16);
	bool bpOk = Math.isFinite(f64(bpL[0])) && Math.isFinite(f64(bpR[0])) && bpL[0] > 0.0 && bpR[0] < 0.0
		&& TempoEntry(480, 500000, 0.5) == TempoEntry(480, 500000, 0.5)
		&& SignalEdge(Handle<SignalNode>(1), Handle<SignalNode>(2), 0.75) == SignalEdge(Handle<SignalNode>(1), Handle<SignalNode>(2), 0.75)
		&& CurvePoint(10.0, 0.5) == CurvePoint(10.0, 0.5);
	MIDITrack trk = MIDITrack();
	trk.events.push(MIDIEvent.noteOn(0, 0, 60, 100));
	trk.events.push(MIDIEvent.endOfTrack(120));
	MIDIFile mf = MIDIFile(0, 480);
	mf.tracks.push(trk);
	MIDIFile decoded = MIDIFile.decode(mf.encode());
	bool midiEOTNull = decoded.tracks[0].events[1].metaBytes == null;
	Console.print(audioSizesOk && bpOk && verifyDspConstructors() && midiEOTNull);

	// 2. ReverbTank single-slab processBlock vs processSample bit-exact parity + reset() repeatability.
	ReverbTank tankBlock = ReverbTank(48000.0, 1.0);
	ReverbTank tankSample = ReverbTank(48000.0, 1.0);
	i64 n = 2500;
	MemoryRange<f32> bL = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> bR = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> sL = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> sR = MemoryRange.allocate<f32>(n);
	bL[0] = 0.8; bR[0] = -0.6;
	sL[0] = 0.8; sR[0] = -0.6;
	bL[37] = 0.4; bR[37] = 0.25;
	sL[37] = 0.4; sR[37] = 0.25;
	f32 fb = 0.72; f32 dp = 0.2; f32 pre = 24.0; f32 wd = 0.85; f32 mix = 0.35;
	tankBlock.processBlock(bL, bR, n, fb, dp, pre, wd, mix);
	for (i64 i = 0; i < n; i += 1) {
		f32 xL = sanitizeSample(sL[i]);
		f32 xR = sanitizeSample(sR[i]);
		var (wL, wR) = tankSample.processSample(xL, xR, fb, dp, pre, wd);
		sL[i] = sanitizeSample(xL * (1.0 - mix) + wL * mix);
		sR[i] = sanitizeSample(xR * (1.0 - mix) + wR * mix);
	}
	bool reverbParity = true;
	bool reverbNonZero = false;
	for (i64 i = 0; i < n; i += 1) {
		if (bL[i] != sL[i] || bR[i] != sR[i]) {
			reverbParity = false;
		}
		if (i > 1200 && (Math.abs(bL[i]) > 1e-6 || Math.abs(bR[i]) > 1e-6)) {
			reverbNonZero = true;
		}
	}
	tankBlock.reset();
	MemoryRange<f32> rL = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> rR = MemoryRange.allocate<f32>(n);
	rL[0] = 0.8; rR[0] = -0.6;
	rL[37] = 0.4; rR[37] = 0.25;
	tankBlock.processBlock(rL, rR, n, fb, dp, pre, wd, mix);
	bool reverbResetOk = true;
	for (i64 i = 0; i < n; i += 1) {
		if (rL[i] != bL[i] || rR[i] != bR[i]) {
			reverbResetOk = false;
		}
	}

	// 3. DelayProcessor hoisted-buffer processBlock vs per-sample DelayLine bit-exact parity.
	DelayProcessor dpProc = DelayProcessor(500.0);
	IAudioProcessorState delay = dpProc.newState(48000.0, n);
	dpProc.parameters[DELAY_PARAM_TIME_L_MS] = 2.5;
	dpProc.parameters[DELAY_PARAM_TIME_R_MS] = 3.75;
	dpProc.parameters[DELAY_PARAM_FEEDBACK] = 0.45;
	dpProc.parameters[DELAY_PARAM_MIX] = 0.5;
	DelayLine refDL = DelayLine(i64(Math.ceil(0.5 * 48000.0)) + 16);
	DelayLine refDR = DelayLine(i64(Math.ceil(0.5 * 48000.0)) + 16);
	MemoryRange<f32> dL = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> dR = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> eL = MemoryRange.allocate<f32>(n);
	MemoryRange<f32> eR = MemoryRange.allocate<f32>(n);
	dL[0] = 0.9; dR[0] = -0.5;
	eL[0] = 0.9; eR[0] = -0.5;
	delay.processBlock(dL, dR, n);
	for (i64 i = 0; i < n; i += 1) {
		f32 xL = sanitizeSample(eL[i]);
		f32 xR = sanitizeSample(eR[i]);
		f32 tL = refDL.readInterpolatedF64(120.0);
		f32 tR = refDR.readInterpolatedF64(180.0);
		refDL.write(xL + tL * 0.45);
		refDR.write(xR + tR * 0.45);
		eL[i] = sanitizeSample(xL * 0.5 + tL * 0.5);
		eR[i] = sanitizeSample(xR * 0.5 + tR * 0.5);
	}
	bool delayParity = true;
	for (i64 i = 0; i < n; i += 1) {
		if (dL[i] != eL[i] || dR[i] != eR[i]) {
			delayParity = false;
		}
	}
	Console.print(reverbParity && reverbNonZero && reverbResetOk && delayParity);
}
""", native=True)
        self.assertEqual(lines, ["true", "true"])


if __name__ == "__main__":
    unittest.main()
