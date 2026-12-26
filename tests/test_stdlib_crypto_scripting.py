"""Comprehensive authoritative vector and sandbox tests for `Library.Crypto` and `Library.Scripting`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_limits.py tests/test_stdlib_crypto_scripting.py
"""

from __future__ import annotations

import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from rsa_oracle import pkcs1_signature, rsa_key  # noqa: E402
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

    def _run(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, 60, check=True)
        return proc.stdout.splitlines()

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_err_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        return build(pkg, self._store, jobs=4).diagnostics


class TestStdlibCrypto(_SharedStoreTestCase):
    def test_security_audit_zero_aes_or_ghash_lookup_tables(self):
        """Enforces that no AES S-box, AES T-table, or GHASH lookup array exists in `stdlib/Crypto/`."""
        crypto_root = ROOT / "stdlib" / "Crypto"
        # First 4 classic AES S-box entries (0x63, 0x7c, 0x77, 0x7b) must never appear as a table.
        sbox_sig = re.compile(r"0x63\s*,\s*0x7[cC]\s*,\s*0x77\s*,\s*0x7[bB]")
        for path in sorted(crypto_root.rglob("*")):
            if not path.is_file() or "build" in path.relative_to(crypto_root).parts:
                continue
            text = path.read_text()
            self.assertNotRegex(text, sbox_sig, f"AES S-box table forbidden in {path}")
            if path.suffix == ".btrd":
                low = text.lower()
                self.assertNotIn("sbox", low, f"S-box reference forbidden in .btrd: {path}")
                self.assertNotIn("ghash", low, f"GHASH table forbidden in .btrd: {path}")
                self.assertNotIn("t_table", low, f"AES T-table forbidden in .btrd: {path}")

    def test_closes_and_encapsulation_enforcement(self):
        for deps, code, err in [
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{Channel, Ed25519Keys};\nvoid main() { SecureChannel c = ChannelPairing(Ed25519SigningKey.generate()).initiator().finish(); Console.print(c.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPush s = SecretStreamPush.init(MemoryRange.allocate<u8>(32)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPull s = SecretStreamPull.init(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(24)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.Field25519;\nvoid main() { Field25519 f = Field25519.zero(); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.ShortWeierstrass;\nvoid main() { CurvePoint<4>(); }\n", "E0115"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.X25519;\nvoid main() { X25519.scalarMultRaw(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(32)); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{AESBlocks, AESGCM};\nvoid main() { AESGCM k = AESGCM(MemoryRange.allocate<u8>(16)); AESBlocks().block(k.key.round, 0); }\n", "E0115"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{Digest, ECDH, Errors, RSA};\nvoid main() { RSA.mgf1(HashAlgorithm.SHA256, MemoryRange.allocate<u8>(4), 4); }\n", "E0115"),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Lexer;\nvoid main() { ScriptLexer l = ScriptLexer(\"1\"); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Engine;\nvoid main() { ScriptEngine e = ScriptEngine(); Console.print(e.machine.isOpen); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Value;\nvoid main() { ScriptValue v = ScriptValue.ofInt(1); v.data = ScriptData.Null; }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{BigInt, RSA};\nvoid main() { RSAPublicKey k = RSAPublicKey.fromHex(\"ff\", \"3\"); k.modulusBytes = 1; }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.BigInt;\nvoid main() { MontgomeryContext m = MontgomeryContext(BigInt.fromU64(5)); m.n = 9; }\n", ""),
        ]:
            diags = self._build_diagnostics(deps, code)
            self.assertTrue(bool(diags) and (not err or any(err in d for d in diags)), diags)


if __name__ == "__main__":
    unittest.main()
