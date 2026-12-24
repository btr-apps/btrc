"""Whom `Library.Net` trusts: what a `TrustStore` loads, what it says about the rest, and why a chain is refused.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_trust
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

ROOT = Path(__file__).resolve().parents[1]
STATUS = re.search(r"enum X509VerifyStatus : u8 \{ (.*?) \}", (ROOT / "stdlib/Crypto/X509.btrc").read_text())[1].split(", ")
PROGRAM = """import Library.Crypto.X509;
import Library.Net.{TlsKeySchedule, TrustStore};
import Library.System.{Clock, Error, File};

/// Asks `verifier` about the chain in the file `arguments[2]` for the host `arguments[0]`, `arguments[1]` days from now.
void check(ICertificateVerifier verifier, Vector<string> arguments) {
	Vector<MemoryRange<u8>> chain = Vector<MemoryRange<u8>>();
	for cert in X509Certificate.parsePemBundle(File.readText(arguments[2]), true) {
		chain.push(cert.rawDer);
	}
	i64 days = arguments[1].parseI64() || 0;
	try {
		verifier.verifyPeerChain(chain, arguments[0], Clock.unixSeconds() + days * 86400);
		Console.print("0 trusted");
	} catch (TlsCertificateError e) {
		Console.print(f"{u8(e.verifyStatus)} {e.message()}");
	}
}

void main() {
	Vector<string> arguments = Runtime.args();
	string what = arguments[1];
	arguments.removeAt(0);
	arguments.removeAt(0);
	try {
		if (what == "system") {
			ICertificateVerifier? verifier = TrustStore.platformVerifier();
			if (verifier != null) {
				check(verifier, arguments);
			}
		} else if (what == "store") {
			TrustStore store = TrustStore.fromPemFile(arguments[0]);
			arguments.removeAt(0);
			check(store, arguments);
		}
	} catch (IError e) {
		Console.print(e.message());
	}
}
"""
CA = "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
LEAF = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"


class Certificates:
    """Makes certificates in `folder`, each in a file of its own."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True)
        self.folder, self.openssl = folder, _find_openssl3()
        if self.openssl is None:
            raise unittest.SkipTest("needs OpenSSL 3 to make certificates")

    def run(self, *arguments: str) -> None:
        subprocess.run([self.openssl, *arguments], cwd=self.folder, check=True, capture_output=True, timeout=60)

    def make(self, name: str, issuer: str, extensions: str, subject: str = "", days: int = 365) -> Path:
        """Makes `name`, signed by `issuer`, or by itself if that is the same."""
        self.run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{name}.key")
        self.run("req", "-new", "-key", f"{name}.key", "-subj", subject or f"/CN={name}", "-out", f"{name}.csr")
        (self.folder / f"{name}.ext").write_text(extensions)
        signer = ["-key", f"{name}.key"] if issuer == name else ["-CA", f"{issuer}.pem", "-CAkey", f"{issuer}.key", "-CAcreateserial"]
        self.run("x509", "-req", "-in", f"{name}.csr", *signer, "-sha256", "-days", str(days), "-extfile", f"{name}.ext", "-out", f"{name}.pem")
        return self.folder / f"{name}.pem"

    def chain(self, *names: str) -> str:
        out = self.folder / ("-".join(names) + ".chain")
        out.write_text("".join((self.folder / f"{name}.pem").read_text() for name in names))
        return str(out)


class TestTrust(LimitsTestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.made = Certificates(cls.tmp / "certificates")
        cls.made.make("root", "root", CA)
        cls.made.make("ca", "root", CA)
        cls.made.make("leaf", "ca", LEAF)
        cls.program = cls.build("TrustCases", PROGRAM)

    def lines(self, *arguments: str, **environment: str) -> list[str]:
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False,
                              env={**os.environ, **environment})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.removesuffix("\n").split("\n")

    def verdict(self, *arguments: str) -> tuple[str, str]:
        """The status that `arguments` lead to, and the words."""
        number, words = self.lines(*arguments)[0].split(" ", 1)
        return STATUS[int(number)], words

    @unittest.skipUnless(sys.platform == "darwin", "asks macOS")
    def test_macos_says_what_is_wrong(self) -> None:
        made = self.made
        made.make("no_ca", "root", LEAF)
        made.make("under_no_ca", "no_ca", LEAF)
        made.make("long", "root", LEAF, days=1000)
        good = made.chain("leaf", "ca", "root")
        for host, days, chain, status, code in (
            ("localhost", 0, good, "UntrustedRoot", "(code -67843)"),
            ("localhost", 0, made.chain("under_no_ca", "no_ca", "root"), "NotCa", "(code -67605)"),
            ("localhost", 0, made.chain("long", "root"), "UntrustedRoot", "(code -67901)"),
            # What the certificate says about itself is checked before the system is asked.
            ("other", 0, good, "HostnameMismatch", "'other'"), ("localhost", 400, good, "Expired", "expired"),
            ("localhost", -1, good, "NotYetValid", "not yet valid"), ("localhost", 0, made.chain("ca", "root"), "HostnameMismatch", "'localhost'"),
        ):
            got, words = self.verdict("system", host, str(days), chain)
            self.assertEqual((got, words.endswith(code) or code in words), (status, True), words)


if __name__ == "__main__":
    unittest.main()
