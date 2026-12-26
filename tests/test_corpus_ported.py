"""Programs from the tests of the first btrc: small ones that use much of the language at once, and
ones that use several packages of the standard library together.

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

import real_headers  # noqa: E402
from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run(code: str, deps: tuple[str, ...] = ("Library.Core",)) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CorpusPort"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("CorpusPort", *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout
        return out.splitlines()


class TestCorpusPorted(unittest.TestCase):
    def test_crypto_and_scripting_round1_hardening(self):
        lines = _run(r"""import Library.Crypto.{Channel, Ed25519Keys, Errors};
import Library.Scripting.{Bytecode, Engine, Error, Opcode, Permissions, Value};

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
	ScriptEngine vm = ScriptEngine(ScriptPermissions.strict(5000, 16, 200));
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
		ScriptEngine vmLim = ScriptEngine(ScriptPermissions.strict(5000, 4, 20));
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
            (pkg / "btrc.toml").write_text(manifest("CryptoCross", "Library.Core", "Library.Crypto"))
            (pkg / "Main.btrc").write_text(
                "import Library.Crypto.SystemRandom;\n"
                "void main() {\n"
                "\tMemoryRange<u8> r = SystemRandom.bytes(32);\n"
                "\tConsole.print(r.length);\n"
                "}\n"
            )
            with real_headers.system("web", self):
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


if __name__ == "__main__":
    unittest.main()
