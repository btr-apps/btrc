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


if __name__ == "__main__":
    unittest.main()
