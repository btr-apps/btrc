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
		} else if (what == "load") {
			TrustStore store = arguments.isEmpty ? TrustStore.system() : TrustStore.fromPemFile(arguments[0]);
			Console.print(f"{store.length} loaded");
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

    def refused(self, *names: str, host: str = "localhost") -> tuple[str, str]:
        return self.verdict("store", str(self.made.folder / "root.pem"), host, "0", self.made.chain(*names))

    # Today such a store is empty and nobody says so.
    @unittest.expectedFailure
    def test_a_store_that_loads_nothing_is_an_error_that_says_why(self) -> None:
        folder, good = self.made.folder, (self.made.folder / "root.pem").read_text()
        head, body, tail = good.split("\n", 1)[0], good.split("\n", 1)[1].rsplit("\n", 2)[0], "-----END CERTIFICATE-----\n"
        damaged = f"{head}\n{body.replace(body[40:60], 'A' * 20)}\n{tail}"
        for name, text, why in (("words", "not a certificate", "no certificate"), ("damaged", damaged, "tag"), ("key", (folder / "root.key").read_text(), "no certificate"),
                                ("cut", good.rsplit("\n", 2)[0], "unterminated"), ("base64", f"{head}\n****\n{tail}", "Base64")):
            path = folder / f"{name}.txt"
            path.write_text(text)
            for line in (self.lines("load", str(path))[0], self.lines("load", SSL_CERT_FILE=str(path))[0]):
                self.assertTrue(line.endswith("loaded") is False and why in line, (name, line))
        self.assertIn("nothing-here.pem", self.lines("load", str(folder / "nothing-here.pem"))[0])
        empty = folder / "empty"
        empty.mkdir()
        self.assertIn(str(empty), self.lines("load", SSL_CERT_DIR=str(empty))[0])
        (empty / "damaged.pem").write_text(damaged)
        self.assertIn("damaged.pem", self.lines("load", SSL_CERT_DIR=str(empty))[0])

    # Today the common name counts as a host name when there are no alternative names.
    @unittest.expectedFailure
    def test_a_common_name_is_no_host_name(self) -> None:
        self.made.make("no_names", "ca", LEAF.replace("subjectAltName=DNS:localhost\n", ""), subject="/CN=localhost")
        self.assertEqual(self.refused("no_names", "ca")[0], "HostnameMismatch")

    # Today only the alternative names are held against such a constraint.
    @unittest.expectedFailure
    def test_a_constraint_on_mail_addresses_covers_the_subjects(self) -> None:
        self.made.make("mail_ca", "root", CA + "nameConstraints=critical,permitted;email:example.org\n")
        self.made.make("mail", "mail_ca", LEAF, subject="/CN=mail/emailAddress=someone@example.com")
        self.made.make("no_mail", "mail_ca", LEAF)
        self.assertEqual((self.refused("mail", "mail_ca")[0], self.refused("no_mail", "mail_ca")[0]), ("NameConstraintsViolation", "Valid"))

    def test_only_a_certificate_authority_can_issue(self) -> None:
        made = self.made
        made.make("plain", "root", LEAF)
        made.make("not_said", "root", "keyUsage=critical,keyCertSign\n")
        made.make("no_sign", "root", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature\n")
        for issuer, status in (("plain", "NotCa"), ("not_said", "NotCa"), ("no_sign", "KeyUsageViolation")):
            made.make(f"under_{issuer}", issuer, LEAF)
            self.assertEqual(self.refused(f"under_{issuer}", issuer)[0], status, issuer)

    # Today a critical policy extension is refused as unknown, and one that isn't critical has no effect.
    @unittest.expectedFailure
    def test_policies_are_checked_as_openssl_does(self) -> None:
        made, one, two, any_policy = self.made, "1.2.3.4.1", "1.2.3.4.2", "2.5.29.32.0"
        need, wrong = "policyConstraints=critical,requireExplicitPolicy:{}\n", {}
        cases = {
            # name: (extensions of the outer CA, of the inner one, of the leaf, whether the chain is good)
            "same": (f"certificatePolicies=critical,{one}\n" + need.format(0), f"certificatePolicies={one}\n", f"certificatePolicies={one}\n", True),
            "other": (f"certificatePolicies={one}\n" + need.format(0), f"certificatePolicies={one}\n", f"certificatePolicies={two}\n", False),
            "none": (f"certificatePolicies={one}\n" + need.format(0), f"certificatePolicies={one}\n", "", False),
            "gap": (f"certificatePolicies={one}\n" + need.format(0), "", f"certificatePolicies={one}\n", False),
            "nobody_asks": (f"certificatePolicies={one}\n", "", f"certificatePolicies={two}\n", True),
            "any": (f"certificatePolicies={any_policy}\n" + need.format(0), f"certificatePolicies={any_policy}\n", f"certificatePolicies={two}\n", True),
            "any_inhibited": (f"certificatePolicies={any_policy}\ninhibitAnyPolicy=critical,0\n" + need.format(0), f"certificatePolicies={any_policy}\n", f"certificatePolicies={two}\n", False),
            "any_inhibited_later": (f"certificatePolicies={any_policy}\ninhibitAnyPolicy=critical,1\n" + need.format(0), f"certificatePolicies={any_policy}\n", f"certificatePolicies={two}\n", True),
            "mapped": (f"certificatePolicies={one}\npolicyMappings=critical,{one}:{two}\n" + need.format(0), f"certificatePolicies={two}\n", f"certificatePolicies={two}\n", True),
            "mapped_away": (f"certificatePolicies={one}\npolicyMappings=critical,{one}:{two}\n" + need.format(0), f"certificatePolicies={one}\n", f"certificatePolicies={one}\n", False),
            "mapped_from_any": (f"certificatePolicies={any_policy}\npolicyMappings={one}:{two}\n" + need.format(0), f"certificatePolicies={two}\n", f"certificatePolicies={two}\n", True),
            "mapping_inhibited": (f"certificatePolicies={one}\npolicyConstraints=critical,requireExplicitPolicy:0,inhibitPolicyMapping:0\n",
                                  f"certificatePolicies={one}\npolicyMappings={one}:{two}\n", f"certificatePolicies={two}\n", False),
            "asked_one_later": (need.format(1), "", "", False), "asked_two_later": (need.format(2), "", "", False), "asked_too_late": (need.format(3), "", "", True),
            "leaf_asks": ("", "", need.format(0), False),
        }
        for name, (outer, inner, leaf, good) in cases.items():
            for part, issuer, extensions in ((f"{name}_outer", "root", CA + outer), (f"{name}_inner", f"{name}_outer", CA + inner), (f"{name}_leaf", f"{name}_inner", LEAF + leaf)):
                made.make(part, issuer, extensions)
            names = (f"{name}_leaf", f"{name}_inner", f"{name}_outer")
            says = subprocess.run([made.openssl, "verify", "-policy_check", "-policy", any_policy, "-CAfile", "root.pem", "-untrusted", made.chain(*names[1:]), f"{names[0]}.pem"],
                                  cwd=made.folder, capture_output=True, text=True, timeout=60, check=False)
            if (self.refused(*names)[0], says.returncode == 0) != ("Valid" if good else "PolicyViolation", good):
                wrong[name] = (self.refused(*names), says.stdout + says.stderr)
        self.assertEqual(wrong, {})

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
