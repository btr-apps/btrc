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
from unittest import mock

from shared_tools import thread_sanitizer
from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

ROOT = Path(__file__).resolve().parents[1]
STATUS = re.search(r"enum X509VerifyStatus : u8 \{ (.*?) \}", (ROOT / "stdlib/Crypto/X509Chain.btrc").read_text())[1].split(", ")
# What an authority may issue for, then names that this allows, names that it doesn't, and names that only this library refuses and OpenSSL lets
# through. The rules are those of RFC 5280, section 4.2.1.10, and for "text", a mail address that isn't ASCII, those of RFC 9598.
NAME_CONSTRAINTS = (
    (("mail example.com",),
     ("mail a@example.com", "mail A@EXAMPLE.com", "URI https://example.org/", "DNS example.org", "subject", "text \u00fc@example.com"),
     ("mail a@sub.example.com", "mail a@badexample.com", "mail a@example.com.example.org", "mail example.com", "mail ", "other subject", "text \u00fc@example.org"),
     ("mail @example.com", 'mail "a"@example.com')),
    (("mail .example.com",), ("mail a@sub.example.com", "mail a@b.c.example.com"), ("mail a@example.com", "mail a@subexample.com"), ()),
    (("mail root@example.com",), ("mail root@example.com", "mail root@EXAMPLE.COM"), ("mail Root@example.com", "mail toor@example.com", "mail root@sub.example.com"), ()),
    (("not mail example.com",), ("mail a@sub.example.com", "mail a@example.org", "other subject", "DNS example.com"), ("mail a@example.com", "subject", "text \u00fc@example.com"),
     ("mail a@example.com.", 'mail "a"@example.org', "mail a@[192.0.2.1]")),
    (("not mail ",), ("DNS example.com", "URI https://example.com/"), (), ("mail a@example.com", "subject")),
    (("mail example.com", "mail .example.com", "not mail root@example.com"), ("mail a@example.com", "mail root@sub.example.com"), ("mail root@example.com", "mail a@example.org"),
     ("mail  root@example.com",)),
    (("URI example.com",),
     ("URI https://example.com/", "URI https://example.com", "URI HTTPS://EXAMPLE.com:8443/a?b#c", "URI spiffe://example.com/server", "URI https://example.com?a", "mail a@example.org"),
     ("URI https://sub.example.com/", "URI https://badexample.com/", "URI https://example.com:80@example.org/", "URI https://example.org/example.com",
      "URI https://example.org?//example.com", "URI https://192.0.2.1/", "URI https://[2001:db8::1]/", "URI https:///example.com", "URI mailto:a@example.com", "URI //example.com/", "URI example.com", "URI "),
     ("URI https://a@example.com/",)),
    (("URI .example.com",), ("URI https://a.example.com/", "URI https://a.b.example.com:1/"), ("URI https://example.com/", "URI https://aexample.com/"), ()),
    (("not URI example.com",), ("URI https://sub.example.com/", "URI https://example.org/"), ("URI https://example.com/", "URI urn:example"), ("URI https://example.com./", "URI https://192.0.2.1/")),
    (("not URI ",), ("DNS example.com", "mail a@example.com"), (), ("URI https://example.com/",)),
    # A constraint that is no name can't be judged, so a name of that kind is refused.
    (("not mail exa mple.com",), ("DNS example.com",), (), ("mail a@example.com", "subject")),
    (("not URI https://example.com/",), ("DNS example.com",), (), ("URI https://example.org/",)),
)


def der(tag: int, *parts: bytes) -> bytes:
    content = b"".join(parts)
    return bytes([tag, *([0x81] if len(content) > 127 else []), len(content)]) + content


def der_name(words: str) -> bytes:
    """The `GeneralName` that `words` say: its kind and its text."""
    kind, text = words.split(" ", 1)
    if kind == "text":  # an otherName of the type SmtpUTF8Mailbox
        return der(0xA0, der(0x06, bytes.fromhex("2b06010505070809")), der(0xA0, der(0x0C, text.encode())))
    return der({"mail": 0x81, "DNS": 0x82, "URI": 0x86}[kind], text.encode())


PROGRAM = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Crypto.{ASN1, X509Certificate, X509Chain, X509Identity};
import Library.Net.{TLSKeySchedule, TrustStore};
import Library.Core.Time.Clock;
import Library.System.File;

Vector<const MemoryRange<u8>> chainOf(string pem) {
	Vector<const MemoryRange<u8>> chain = [];
	for block in ASN1.decodePEMBlocks(pem) {
		chain.push(block.der);
	}
	return chain;
}

/// Asks `verifier` about the chain in the file `arguments[2]` for the host `arguments[0]`, `arguments[1]` days from now.
void check(ICertificateVerifier verifier, Vector<string> arguments) {
	i64 days = arguments[1].parseI64() || 0;
	try {
		verifier.verifyPeerChain(TrustAnchors.joined(chainOf(File.readText(arguments[2]))), arguments[0], Clock.unixSeconds() + days * 86400);
		Console.print("0 trusted");
	} catch (TLSCertificateError e) {
		Console.print(f"{u8(e.verifyStatus)} {e.message()}");
	}
}

/// A connection of a server: an object of the thread that serves it, which has the certificates that all connections share.
class Connection {
	private const TrustAnchors anchors;
	private Vector<string> said = [];

	Connection(TrustAnchors anchors) {
		self.anchors = anchors;
	}

	void check(string host, string pem) {
		try {
			X509Certificate shown = self.anchors.verifyPeerChain(TrustAnchors.joined(chainOf(pem)), host);
			self.said.push(shown.rawDER == chainOf(pem)[0] ? "0 trusted" : "another certificate");
		} catch (TLSCertificateError e) {
			self.said.push(f"{u8(e.verifyStatus)} {e.message()}");
		}
	}

	string verdict() {
		return string.join(self.said, "; ");
	}
}

/// What `count` connections say about the chain `pem`, each verdict once.
@send Vector<string> serve(TrustAnchors anchors, string host, string pem, i64 count) {
	Vector<string> found = [];
	for (i64 i = 0; i < count; i += 1) {
		Connection connection = Connection(anchors);
		connection.check(host, pem);
		if (!found.contains(connection.verdict())) {
			found.push(connection.verdict());
		}
	}
	return found;
}

/// The connections of eight threads ask the same certificates of `store` about the chain in the file `arguments[2]` for the host `arguments[1]`,
/// `arguments[0]` of them on each thread. If there is a third file, its certificate is distrusted from then on, and the last line is what the
/// store says after that.
void checkWithThreads(TrustStore store, Vector<string> arguments) {
	i64 count = arguments[0].parseI64() || 1;
	string host = arguments[1];
	string pem = File.readText(arguments[2]);
	TrustAnchors anchors = store.anchors();
	if (arguments.length > 3) {
		store.addDistrustedDER(chainOf(File.readText(arguments[3]))[0]);
	}
	Vector<Task<Vector<string>>> tasks = [];
	for (i64 i = 0; i < 8; i += 1) {
		tasks.push(spawn(() => serve(anchors, host, pem, count)));
	}
	for task in tasks {
		for verdict in task.join() {
			Console.print(verdict);
		}
	}
	check(store.anchors(), [host, "0", arguments[2]]);
}

/// How many allocations a check of the chain in the file `path` needs, once the store is ready.
i64 allocations(TrustStore store, string path) {
	MemoryRange<u8> chain = TrustAnchors.joined(chainOf(File.readText(path)));
	TrustAnchors anchors = store.anchors();
	anchors.verifyPeerChain(chain.clone(), "localhost");
	i64 before = Runtime.allocationCount();
	anchors.verifyPeerChain(chain.clone(), "localhost");
	return Runtime.allocationCount() - before;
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
			TrustStore store = TrustStore.fromPEMFile(arguments[0]);
			arguments.removeAt(0);
			check(store.anchors(), arguments);
		} else if (what == "threads") {
			TrustStore store = TrustStore.fromPEMFile(arguments[0]);
			arguments.removeAt(0);
			checkWithThreads(store, arguments);
		} else if (what == "allocations") {
			for path in arguments.slice(1, arguments.length) {
				Console.print(allocations(TrustStore.fromPEMFile(path), arguments[0]));
			}
		} else if (what == "identity") {
			X509Identity.fromPEM(File.readText(arguments[0]), File.readText(arguments[1]));
			Console.print("belong together");
		} else if (what == "load") {
			TrustStore store = arguments.isEmpty ? TrustStore.system() : TrustStore.fromPEMFile(arguments[0]);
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
SETTINGS_MAIN = """import Library.Core.Memory.Runtime;
import Library.Net.Probe;

void main() {
	for (i64 i = 1; i + 1 < Runtime.args().length; i += 2) {
		Console.print(Probe.isNeverTrusted(Runtime.arg(i), Runtime.arg(i + 1)) ? "never" : "not denied");
	}
}
"""

# Settings as `SecTrustSettingsCopyTrustSettings` gives them, but made here: nothing on the Mac is changed.
READ_SETTINGS = """import Library.Net.SystemTrust;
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

    def shared(self, store: str, host: str, *distrusted: str, connections: int = 2) -> tuple[str, str]:
        """What the connections of eight threads say with one store's certificates, and the store once it distrusts more."""
        folder = self.made.folder
        *threads, last = self.lines("threads", str(folder / f"{store}.pem"), str(connections), host,
                                    self.made.chain("leaf", "ca"), *(str(folder / f"{name}.pem") for name in distrusted))
        self.assertEqual(threads, threads[:1] * 8)
        return threads[0], last

    def test_threads_share_the_certificates_of_a_store(self) -> None:
        made = self.made
        damaged = "-----BEGIN CERTIFICATE-----\nMAMCAQU=\n-----END CERTIFICATE-----\n"
        made.make("other_root", "other_root", CA)
        # openssl writes what a certificate isn't for behind it.
        made.run("x509", "-in", "root.pem", "-addreject", "serverAuth", "-trustout", "-out", "rejected.pem")
        made.run("x509", "-in", "root.pem", "-addtrust", "emailProtection", "-trustout", "-out", "for_mail.pem")
        for name in ("root", "other_root"):
            (made.folder / f"partly_{name}.pem").write_text(damaged + (made.folder / f"{name}.pem").read_text())
        for store, host, status, words in (
            ("root", "localhost", "Valid", "trusted"), ("root", "elsewhere", "HostnameMismatch", "'elsewhere'"),
            ("rejected", "localhost", "ExtendedKeyUsageViolation", "distrusted"), ("for_mail", "localhost", "ExtendedKeyUsageViolation", "serverAuth"),
            ("partly_other_root", "localhost", "UntrustedRoot", "(1 certificates of the trust store couldn't be loaded)"),
        ):
            shared, last = self.shared(store, host)
            number, text = shared.split(" ", 1)
            self.assertEqual((STATUS[int(number)], words in text, last), (status, True, shared), shared)
        # What the threads have stays as it was, and the store knows of the certificate that is distrusted now.
        shared, last = self.shared("partly_root", "localhost", "ca")
        self.assertEqual((shared, STATUS[int(last.split()[0])]), ("0 trusted", "ExtendedKeyUsageViolation"))

    def test_a_thousand_connections_share_them(self) -> None:
        self.assertEqual(self.shared("root", "localhost", connections=125), ("0 trusted", "0 trusted"))

    def test_the_number_of_roots_doesnt_matter_for_a_check(self) -> None:
        made = self.made
        roots = [(made.folder / "root.pem").read_text()]
        for number in range(40):
            made.run("req", "-x509", "-key", "root.key", "-days", "2", "-subj", f"/CN=Root {number}",
                     "-out", "one_more.pem")
            roots.append((made.folder / "one_more.pem").read_text())
        for name, some in (("few", roots[:2]), ("many", roots)):
            (made.folder / f"{name}.pem").write_text("".join(some))
        few, many = self.lines("allocations", made.chain("leaf", "ca"),
                               str(made.folder / "few.pem"), str(made.folder / "many.pem"))
        self.assertEqual(few, many)

    def test_the_thread_sanitizer_finds_nothing(self) -> None:
        with thread_sanitizer(self, self.tmp):
            program = self.build("TrustThreads", PROGRAM)
        with mock.patch.object(self, "program", program):
            self.assertEqual(self.shared("root", "localhost", "root", connections=25)[0], "0 trusted")

    def test_roots_can_have_the_same_name(self) -> None:
        """A root that was renewed with another key keeps its name, and in some stores both are there."""
        made = self.made
        keys = "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
        for number in range(3):
            made.make(f"renewed{number}", f"renewed{number}", CA + "subjectKeyIdentifier=hash\n", subject="/CN=renewed")
        for number in range(3):
            made.make(f"of{number}", f"renewed{number}", LEAF + keys * (number < 2))  # the last one says no key
        for names, trusted in (((0, 1, 2), (0, 1, 2)), ((2, 1, 0), (0, 1, 2)), ((0, 2), (0, 2)), ((1,), (1,))):
            store = Path(made.chain(*(f"renewed{number}" for number in names)))
            for number in range(3):
                got = self.verdict("store", str(store), "localhost", "0", made.chain(f"of{number}"))[0]
                self.assertEqual(got, "Valid" if number in trusted else "BadSignature", (names, number))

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

    def test_constraints_on_mail_addresses_and_uris(self) -> None:
        subject = {"subject": "someone@example.com", "other subject": "someone@example.org"}
        for at, (constraints, allowed, refused, refused_here) in enumerate(NAME_CONSTRAINTS):
            lists = b"".join(der(tag, *(der(0x30, der_name(each.removeprefix("not "))) for each in constraints if each.startswith("not ") == (tag == 0xA1)))
                             for tag in (0xA0, 0xA1) if any(each.startswith("not ") == (tag == 0xA1) for each in constraints))
            self.made.make(f"names{at}", "root", f"{CA}nameConstraints=critical,DER:{der(0x30, lists).hex(':')}\n")
            for number, name in enumerate((*allowed, *refused, *refused_here)):
                leaf, mail = f"names{at}_{number}", subject.get(name)
                names = der(0x30, der_name("DNS localhost"), b"" if mail else der_name(name))
                self.made.make(leaf, f"names{at}", LEAF.replace("DNS:localhost", f"DER:{names.hex(':')}"), subject=f"/CN={leaf}/emailAddress={mail}" if mail else "")
                ours = self.refused(leaf, f"names{at}")
                theirs = subprocess.run([self.made.openssl, "verify", "-CAfile", "root.pem", "-untrusted", f"names{at}.pem", f"{leaf}.pem"],
                                        cwd=self.made.folder, capture_output=True, text=True, timeout=60, check=False)
                with self.subTest(constraints=constraints, name=name):
                    self.assertEqual(ours[0], "Valid" if name in allowed else "NameConstraintsViolation", ours)
                    self.assertEqual(theirs.returncode == 0, name not in refused, theirs.stderr)

    def test_a_key_has_to_belong_to_its_certificate(self) -> None:
        folder = self.made.folder
        self.assertEqual(self.lines("identity", str(folder / "leaf.pem"), str(folder / "leaf.key")), ["belong together"])
        self.assertIn("doesn't belong", self.lines("identity", str(folder / "leaf.pem"), str(folder / "ca.key"))[0])

    def test_only_a_certificate_authority_can_issue(self) -> None:
        made = self.made
        made.make("plain", "root", LEAF)
        made.make("not_said", "root", "keyUsage=critical,keyCertSign\n")
        made.make("no_sign", "root", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature\n")
        for issuer, status in (("plain", "NotCA"), ("not_said", "NotCA"), ("no_sign", "KeyUsageViolation")):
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
        manifest, policy = net / "btrc.toml", '\t"kSecPolicyOid",\n'
        text = manifest.read_text()
        self.assertEqual(text.count(policy), 1)
        manifest.write_text(text.replace(policy, policy + """\t"SecPolicyCreateSSL", "SecPolicyCreateBasicX509", "NSNumber.numberWithUnsignedInt:",
	"NSMutableDictionary.dictionaryWithCapacity:", "NSMutableDictionary.setObject:forKey:", "NSMutableArray.arrayWithCapacity:",
	"NSMutableArray.addObject:",
"""))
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
            ("localhost", 0, made.chain("under_no_ca", "no_ca", "root"), "NotCA", "(code -67605)"),
            ("localhost", 0, made.chain("long", "root"), "UntrustedRoot", "(code -67901)"),
            # What the certificate says about itself is checked before the system is asked.
            ("other", 0, good, "HostnameMismatch", "'other'"), ("localhost", 400, good, "Expired", "expired"),
            ("localhost", -1, good, "NotYetValid", "not yet valid"), ("localhost", 0, made.chain("ca", "root"), "HostnameMismatch", "'localhost'"),
        ):
            got, words = self.verdict("system", host, str(days), chain)
            self.assertEqual((got, words.endswith(code) or code in words), (status, True), words)


if __name__ == "__main__":
    unittest.main()
