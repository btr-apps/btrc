"""Whom `Library.Net` trusts: what a `TrustStore` loads, what it says about the rest, and why a chain is refused.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_trust
"""

from __future__ import annotations

import os
import re
import shutil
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


def der(tag: int, *parts: bytes) -> bytes:
    content = b"".join(parts)
    return bytes([tag, *([0x81] if len(content) > 127 else []), len(content)]) + content


PROGRAM = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Crypto.{ASN1, X509Certificate, X509Chain};
import Library.Net.{TLSConfig, TLSKeySchedule, TrustStore};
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
			TLSConfig.readIdentity(arguments[0], arguments[1]);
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

    def shared(self, store: str, host: str, *distrusted: str, connections: int = 2) -> tuple[str, str]:
        """What the connections of eight threads say with one store's certificates, and the store once it distrusts more."""
        folder = self.made.folder
        *threads, last = self.lines("threads", str(folder / f"{store}.pem"), str(connections), host,
                                    self.made.chain("leaf", "ca"), *(str(folder / f"{name}.pem") for name in distrusted))
        self.assertEqual(threads, threads[:1] * 8)
        return threads[0], last

    def test_the_thread_sanitizer_finds_nothing(self) -> None:
        with thread_sanitizer(self, self.tmp):
            program = self.build("TrustThreads", PROGRAM)
        with mock.patch.object(self, "program", program):
            self.assertEqual(self.shared("root", "localhost", "root", connections=25)[0], "0 trusted")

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


if __name__ == "__main__":
    unittest.main()
