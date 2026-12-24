"""Whom `Library.Net` trusts: what a `TrustStore` loads, what it says about the rest, and why a chain is refused.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_trust
"""

from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import ssl
import subprocess
import sys
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

ROOT = Path(__file__).resolve().parents[1]
STATUS = re.search(r"enum X509VerifyStatus : u8 \{ (.*?) \}", (ROOT / "stdlib/Crypto/X509.btrc").read_text())[1].split(", ")
PROGRAM = """import Library.Crypto.{Asn1, ConstantTime, X509, X509Identity, X509Key};
import Library.Net.{TlsKeySchedule, TrustStore};
import Library.System.{Clock, Error, File, Terminal};

/// Reads the private key in `path` as the documentation says, wipes the text, and keeps the key until this is killed.
void holdKey(string path) {
	MemoryRange<u8> text = MemoryRange.allocate<u8>(File.info(path).size);
	File file = File.openRead(path);
	try {
		i64 filled = 0;
		while (filled < text.length) {
			filled += file.read(text.sliceFrom(filled));
		}
	} finally {
		file.close();
	}
	X509PrivateKey key = X509PrivateKey.parsePemBytes(text);
	ConstantTime.wipe(text);
	Stdio.writeStdout(f"holds a key of kind {u8(key.kind)}\\n");
	Clock.sleepMillis(60000);
	Console.print(f"{u8(key.kind)}");
}

/// Asks `verifier` about the chain in the file `arguments[2]` for the host `arguments[0]`, `arguments[1]` days from now.
void check(ICertificateVerifier verifier, Vector<string> arguments) {
	Vector<MemoryRange<u8>> chain = Vector<MemoryRange<u8>>();
	for block in Asn1.decodePemBlocks(File.readText(arguments[2])) {
		chain.push(block.der);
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
		} else if (what == "hold") {
			holdKey(arguments[0]);
		} else if (what == "identity") {
			X509Identity.fromPem(File.readText(arguments[0]), File.readText(arguments[1]));
			Console.print("belong together");
		} else if (what == "load") {
			TrustStore store = arguments.isEmpty ? TrustStore.system() : TrustStore.fromPemFile(arguments[0]);
			Console.print(f"{store.length} loaded");
			for reason in store.skipped {
				Console.print(reason);
			}
		}
	} catch (IError e) {
		Console.print(e.message());
	}
}
"""
CA = "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
LEAF = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"


# In the package `Library.Net` itself, since what a setting means is its own business.
SETTINGS = """import Library.Net.TrustSetting;

/// Reads "nothing", or entries as "policy/limited/result" with a comma between them, where "-" is an entry that doesn't say.
Vector<TrustSetting>? read(string text) {
	if (text == "nothing") {
		return null;
	}
	Vector<TrustSetting> out = Vector<TrustSetting>();
	for entry in text.split(",") {
		if (!entry.isEmpty) {
			Vector<string> parts = entry.split("/");
			out.push(TrustSetting(parts[0] == "-" ? null : parts[0], parts[1] == "limited", parts[2].parseI64()));
		}
	}
	return out;
}

public class Probe {
	public static bool isNeverTrusted(string ofUser, string ofAdministrator) {
		return isNeverTrusted(read(ofUser), read(ofAdministrator));
	}
}
"""
SETTINGS_MAIN = """import Library.Net.Probe;

void main() {
	for (i64 i = 1; i + 1 < Runtime.args().length; i += 2) {
		Console.print(Probe.isNeverTrusted(Runtime.arg(i), Runtime.arg(i + 1)) ? "never" : "not denied");
	}
}
"""

# Settings as `SecTrustSettingsCopyTrustSettings` gives them, but made here: nothing on the Mac is changed.
READ_SETTINGS = """import Library.Net.NetOsMac;
import Library.Net.RawMacTrust;

public class Probe {
	private static SecRef some(SecRef? made) {
		if (made == null) {
			throw StateError("macOS made nothing");
		}
		return made;
	}

	private static SecRef text(string value) {
		return Probe.some(CFStringCreateWithCString(null, value, kCFStringEncodingUTF8()));
	}

	private static SecRef entry(string key, SecRef? policy, u32? result) {
		SecRef made = Probe.some(NSMutableDictionary_dictionaryWithCapacity(3));
		if (policy != null) {
			NSMutableDictionary_setObject_forKey(made, policy, Probe.text("kSecTrustSettingsPolicy"));
		}
		if (result != null) {
			NSMutableDictionary_setObject_forKey(made, Probe.some(NSNumber_numberWithUnsignedInt(result)), Probe.text("kSecTrustSettingsResult"));
		}
		if (!key.isEmpty) {
			NSMutableDictionary_setObject_forKey(made, Probe.text("example.com"), Probe.text(key));
		}
		return made;
	}

	public static void show() {
		SecRef entries = Probe.some(NSMutableArray_arrayWithCapacity(5));
		NSMutableArray_addObject(entries, Probe.entry("", SecPolicyCreateSSL(true, null), 3));
		NSMutableArray_addObject(entries, Probe.entry("kSecTrustSettingsPolicyString", SecPolicyCreateBasicX509(), 2));
		NSMutableArray_addObject(entries, Probe.entry("kSecTrustSettingsApplication", null, 4));
		NSMutableArray_addObject(entries, Probe.entry("kSecTrustSettingsKeyUsage", null, null));
		NSMutableArray_addObject(entries, Probe.entry("", null, null));
		for setting in macReadSettings(entries) {
			string policy = setting.policy || "every policy";
			i64 result = setting.result || -1;
			Console.print(f"{policy} {setting.limited ? "limited" : "all"} {result}");
		}
	}
}
"""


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
        named = {name: "" for name in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "NIX_SSL_CERT_FILE", "SSL_CERT_DIR")}
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False,
                              env={**os.environ, **named, **environment})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.removesuffix("\n").split("\n")

    def verdict(self, *arguments: str) -> tuple[str, str]:
        """The status that `arguments` lead to, and the words."""
        number, words = self.lines(*arguments)[0].split(" ", 1)
        return STATUS[int(number)], words

    def refused(self, *names: str, host: str = "localhost") -> tuple[str, str]:
        return self.verdict("store", str(self.made.folder / "root.pem"), host, "0", self.made.chain(*names))

    def test_a_store_that_loads_nothing_is_an_error_that_says_why(self) -> None:
        folder, good = self.made.folder, (self.made.folder / "root.pem").read_text()
        head, tail = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----\n"
        damaged = f"{head}\n{base64.b64encode(bytes.fromhex('3003020105')).decode()}\n{tail}"
        for name, text, why in (("words", "not a certificate", "no certificate"), ("nothing", "", "no certificate"), ("damaged", damaged, "tbsCertificate"), ("key", (folder / "root.key").read_text(), "no certificate"),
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
        # One good certificate is enough, and the store says what became of the rest.
        (empty / "good.pem").write_text(damaged + good)
        (empty / "good.der").write_bytes(ssl.PEM_cert_to_DER_cert(good))
        loaded, *skipped = self.lines("load", SSL_CERT_DIR=str(empty))
        self.assertEqual((loaded, len(skipped)), ("1 loaded", 2), skipped)
        for name in ("damaged.pem", "good.pem"):
            self.assertTrue(any(str(empty / name) in line for line in skipped), skipped)

    def test_a_common_name_is_no_host_name(self) -> None:
        self.made.make("no_names", "ca", LEAF.replace("subjectAltName=DNS:localhost\n", ""), subject="/CN=localhost")
        self.assertEqual(self.refused("no_names", "ca")[0], "HostnameMismatch")

    def test_an_address_is_no_dns_name(self) -> None:
        self.made.make("address", "ca", LEAF.replace("DNS:localhost", "DNS:127.0.0.1,DNS:*.0.0.1,IP:127.0.0.2,IP:::1"))
        for host, status in (("127.0.0.2", "Valid"), ("::1", "Valid"), ("[::1]", "Valid"), ("0:0:0:0:0:0:0:1", "Valid"), ("127.0.0.1", "HostnameMismatch"),
                             ("[127.0.0.2", "HostnameMismatch"), ("::2", "HostnameMismatch"), ("127.1", "HostnameMismatch"), ("", "HostnameMismatch")):
            self.assertEqual(self.refused("address", "ca", host=host)[0], status, host)

    def test_a_name_beyond_ascii_or_with_a_nul_is_malformed(self) -> None:
        # The names localhost.\u00e9 in Latin-1 and in UTF-8, and "local\0host".
        for at, name in enumerate((b"localhost.\xe9", "localhost.\u00e9".encode(), b"local\0host")):
            encoded = b"\x30" + bytes([len(name) + 2]) + b"\x82" + bytes([len(name)]) + name
            self.made.make(f"odd{at}", "ca", LEAF.replace("DNS:localhost", "DER:" + ":".join(f"{byte:02x}" for byte in encoded)))
            self.assertEqual(self.refused(f"odd{at}", "ca")[0], "MalformedCertificate", name)

    def test_more_names_and_constraints_than_anyone_needs_are_refused(self) -> None:
        many = "\n".join(f"permitted;DNS.{number} = n{number}.example" for number in range(600))
        names = "\n".join(f"DNS.{number} = n{number}.example" for number in range(600))
        self.made.make("wide_ca", "root", f"{CA}nameConstraints=critical,@allowed\n[allowed]\n{many}\npermitted;DNS.600 = localhost\n")
        self.made.make("wide", "wide_ca", LEAF.replace("DNS:localhost", "@names") + f"[names]\nDNS.600 = localhost\n{names}\n")
        self.made.make("narrow", "wide_ca", LEAF)
        self.assertEqual((self.refused("wide", "wide_ca")[0], self.refused("narrow", "wide_ca")[0]), ("NameConstraintsViolation", "Valid"))

    def test_a_constraint_on_mail_addresses_covers_the_subjects(self) -> None:
        self.made.make("mail_ca", "root", CA + "nameConstraints=critical,permitted;email:example.org\n")
        self.made.make("mail", "mail_ca", LEAF, subject="/CN=mail/emailAddress=someone@example.com")
        self.made.make("no_mail", "mail_ca", LEAF)
        self.assertEqual((self.refused("mail", "mail_ca")[0], self.refused("no_mail", "mail_ca")[0]), ("NameConstraintsViolation", "Valid"))

    def test_a_key_has_to_belong_to_its_certificate(self) -> None:
        folder = self.made.folder
        self.assertEqual(self.lines("identity", str(folder / "leaf.pem"), str(folder / "leaf.key")), ["belong together"])
        self.assertIn("doesn't belong", self.lines("identity", str(folder / "leaf.pem"), str(folder / "ca.key"))[0])

    @unittest.skipUnless(sys.platform == "linux", "reads another process's memory through /proc")
    def test_the_text_of_a_private_key_is_wiped(self) -> None:
        made = self.made
        made.run("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", "held.key")
        body = "".join((made.folder / "held.key").read_text().split("\n")[1:-2])
        der = base64.b64decode(body)
        scalar = der[der.index(b"\x02\x01\x01\x04\x20") + 3:][:34]
        child = subprocess.Popen([self.program, "hold", str(made.folder / "held.key")], stdout=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline(), b"holds a key of kind 1\n")
            held = b""
            with open(f"/proc/{child.pid}/mem", "rb") as memory:
                for line in Path(f"/proc/{child.pid}/maps").read_text().splitlines():
                    start, end = (int(address, 16) for address in line.split()[0].split("-"))
                    if "rw" in line.split()[1]:
                        memory.seek(start)
                        with contextlib.suppress(OSError):
                            held += memory.read(end - start)
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.assertIn(scalar[2:], held)
        self.assertEqual({what: what.encode() in held for what in (body[:24], body[24:48], body[60:84])} | {"DER": scalar in held},
                         {body[:24]: False, body[24:48]: False, body[60:84]: False, "DER": False})

    def test_only_a_certificate_authority_can_issue(self) -> None:
        made = self.made
        made.make("plain", "root", LEAF)
        made.make("not_said", "root", "keyUsage=critical,keyCertSign\n")
        made.make("no_sign", "root", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature\n")
        for issuer, status in (("plain", "NotCa"), ("not_said", "NotCa"), ("no_sign", "KeyUsageViolation")):
            made.make(f"under_{issuer}", issuer, LEAF)
            self.assertEqual(self.refused(f"under_{issuer}", issuer)[0], status, issuer)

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

    def test_the_systems_own_roots_load(self) -> None:
        if not any(Path(place).exists() for place in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/certs/ca-bundle.crt")):
            self.skipTest("has no file of certificates")
        loaded, *skipped = self.lines("load")
        self.assertGreater(int(loaded.split()[0]), 100)
        # Apple has a root on P-521, which this library doesn't have.
        self.assertEqual([line for line in skipped if "unsupported EC curve" not in line], [])

    def net_with(self, name: str, probe: str) -> Path:
        """A copy of `Library.Net` in the folder `name`, with a module `Probe` that can use what other packages can't."""
        made = shutil.copytree(ROOT / "stdlib/Net", self.tmp / name, ignore=shutil.ignore_patterns("build"))
        (made / "Probe.btrc").write_text(probe)
        return made

    def test_what_the_settings_of_macos_mean(self) -> None:
        ssl_policy, mail, basic = "1.2.840.113635.100.1.3", "1.2.840.113635.100.1.8", "1.2.840.113635.100.1.2"
        trust_root, as_root, deny, unspecified = 1, 2, 3, 4
        cases = (  # the user's settings, the administrator's, and whether the certificate is never trusted
            ("nothing", "nothing", False),
            (f"-/all/{deny}", "nothing", True),
            ("nothing", f"-/all/{deny}", True),
            (f"{ssl_policy}/all/{deny}", "nothing", True),
            (f"{basic}/all/{deny}", "nothing", True),
            (f"/all/{deny}", "nothing", True),  # for a policy that can't be read
            (f"-/all/{trust_root}", "nothing", False),
            (f"-/all/{as_root}", "nothing", False),
            ("-/all/-", "nothing", False),
            (f"-/all/{unspecified}", "nothing", False),
            ("-/all/0", "nothing", True),
            ("-/all/77", "nothing", True),
            # Only for mail, or only for one host.
            (f"{mail}/all/{deny}", "nothing", False),
            (f"{mail}/all/{deny},{ssl_policy}/all/{trust_root}", "nothing", False),
            (f"{mail}/all/{trust_root},{ssl_policy}/all/{deny}", "nothing", True),
            (f"{ssl_policy}/limited/{deny}", "nothing", True),
            (f"{ssl_policy}/all/{trust_root},{ssl_policy}/limited/{deny}", "nothing", True),
            # An empty list trusts the certificate, and the user counts before an administrator.
            ("", "nothing", False),
            ("", f"-/all/{deny}", False),
            (f"-/all/{trust_root}", f"-/all/{deny}", False),
            (f"-/all/{deny}", f"-/all/{trust_root}", True),
            (f"-/all/{deny}", "", True),
            # What the user said is about something else, so the administrator's word counts.
            (f"{mail}/all/{trust_root}", f"-/all/{deny}", True),
            (f"{ssl_policy}/limited/{trust_root}", f"-/all/{deny}", True),
            (f"-/all/{unspecified}", f"-/all/{deny}", True),
        )
        executable = self.build("Settings", SETTINGS_MAIN, {"Library.Net": self.net_with("Net", SETTINGS)})
        arguments = [text for user, administrator, _ in cases for text in (user, administrator)]
        done = subprocess.run([executable, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=True)
        self.assertEqual([(*case[:2], line) for case, line in zip(cases, done.stdout.splitlines(), strict=True)],
                         [(*case[:2], "never" if case[2] else "not denied") for case in cases])

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_settings_of_macos_are_read(self) -> None:
        net = self.net_with("NetMac", READ_SETTINGS)
        for name, old, new in (
            ("btrc.toml", '\t"kSecPolicyOid",\n', """\t"kSecPolicyOid", "SecPolicyCreateSSL", "SecPolicyCreateBasicX509", "NSNumber.numberWithUnsignedInt:",
	"NSMutableDictionary.dictionaryWithCapacity:", "NSMutableDictionary.setObject:forKey:", "NSMutableArray.arrayWithCapacity:",
	"NSMutableArray.addObject:",\n"""),
            ("apple_sec.btrd", "NSDictionary|NSNumber", "NSDictionary|NSMutableDictionary|NSNumber"),
            ("apple_sec.btrd", "KeyType|id)", r"KeyType|id|id\\s*<\\s*NSCopying\\s*>)"),
        ):
            text = (net / name).read_text()
            self.assertEqual(text.count(old), 1, old)
            (net / name).write_text(text.replace(old, new))
        executable = self.build("ReadSettings", "import Library.Net.Probe;\nvoid main() { Probe.show(); }\n", {"Library.Net": net})
        done = subprocess.run([executable], capture_output=True, text=True, timeout=KILL_AFTER, check=True)
        self.assertEqual(done.stdout.splitlines(), ["1.2.840.113635.100.1.3 all 3", "1.2.840.113635.100.1.2 limited 2",
                                                    "every policy limited 4", "every policy limited -1", "every policy all -1"])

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
