"""Whom `Library.Net` trusts on Windows: its verifier for TLS with chains made here, and an HTTPS exchange of its own client and server.

The program is built with the headers of MinGW-w64 and runs in Wine, or on Windows 11 if a `wine` that stands for it is first on PATH.
The verifier gets a chain engine whose only root is in memory. One test writes a root into the store of the machine, and takes it out again:
it does so in Wine, whose machine is a folder of the test, and on Windows 11 only if BTRC_WINDOWS_THROWAWAY says that nobody uses the guest afterwards.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_trust_windows
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import shutil
import struct
import subprocess
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

from btrc.build import build
from manifests import manifest
from test_net_limits import LimitsTestCase
from test_net_trust import CA, LEAF, STATUS, Certificates
from tests import native_sdks, real_headers

ROOT = Path(__file__).resolve().parents[1]
WINE_SECONDS = 600
SYMBOLS = ('\t"CertGetCertificateChain",\n',
           '\t"CertGetCertificateChain",\n\t"CertCreateCertificateChainEngine",\n\t"CERT_CHAIN_ENGINE_CONFIG",\n')
OVERRIDES = ("[native.bindings.overrides.CertGetCertificateChain]\n",
             '[native.bindings.overrides.CertCreateCertificateChainEngine]\nstatus = "winBool"\n'
             '[native.bindings.overrides.CertCreateCertificateChainEngine.parameters]\narg1 = "out"\n\n'
             "[native.bindings.overrides.CertGetCertificateChain]\n")

# In a copy of the package `Library.Net`, because only the package itself can give the verifier another engine.
PROBE = """import Library.Core.Bytes.Hex;
import Library.Crypto.{ASN1, X509Certificate, X509OIDs};
import Library.Net.{ChainVerifierWindows, RawWinCrypt, SystemTrust, TLSKeySchedule};

/// Windows' verifier with the certificates in `rootsPEM` as its only roots, or with the machine's for no text.
class ProbeVerifier implements ICertificateVerifier {
	private const string rootsPEM;

	ProbeVerifier(string rootsPEM) {
		self.rootsPEM = rootsPEM;
	}

	@exclusive @send public X509Certificate verifyPeerChain(@exclusive const MemoryRange<u8> chain, string serverName, i64? nowUnixSeconds = null, bool requireServerAuth = true, bool requireClientAuth = false) {
		return WindowsChainVerifier.verifyWith(Probe.engine(self.rootsPEM), chain, serverName, nowUnixSeconds, requireServerAuth, requireClientAuth);
	}
}

public class Probe {
	/// The certificates in the text `pem` as DER.
	public static Vector<const MemoryRange<u8>> certificates(string pem) {
		Vector<const MemoryRange<u8>> out = [];
		for block in ASN1.decodePEMBlocks(pem) {
			out.push(block.der);
		}
		return out;
	}

	/// An engine with the certificates in `rootsPEM` as its only roots, or the machine's own for no text.
	static CertChainEngine? engine(string rootsPEM) {
		if (rootsPEM.isEmpty) {
			return null;
		}
		CertStore roots = CertOpenStore("Memory", 0, 0, 0, null);
		for der in Probe.certificates(rootsPEM) {
			CertAddEncodedCertificateToStore(roots, u32(X509_ASN_ENCODING()), der, u32(CERT_STORE_ADD_ALWAYS()));
		}
		CERT_CHAIN_ENGINE_CONFIG config = CERT_CHAIN_ENGINE_CONFIG();
		// Without its last field, which came with Windows 8 and which Wine doesn't know.
		config.cbSize = u32(CERT_CHAIN_ENGINE_CONFIG.byteSize() - 8);
		config.hExclusiveRoot = roots;
		return CertCreateCertificateChainEngine(config);
	}

	public static ICertificateVerifier verifier(string rootsPEM) {
		return ProbeVerifier(rootsPEM);
	}

	/// What Windows says by itself: the bits of the chain that it finds, and the error of its policy for TLS about that chain.
	public static string asked(string rootsPEM, Vector<const MemoryRange<u8>> chain, string host, i64 now, bool ofClient) {
		CertStore others = CertOpenStore("Memory", 0, 0, 0, null);
		CERT_CHAIN_CONTEXTView? found = WindowsChainVerifier.chainOf(Probe.engine(rootsPEM), others, chain, now, [ofClient ? OID_EKU_CLIENT_AUTH : OID_EKU_SERVER_AUTH]);
		if (found == null) {
			return "no chain";
		}
		u32 error = WindowsChainVerifier.policyError(found, ofClient ? AUTHTYPE_CLIENT() : AUTHTYPE_SERVER(), host);
		return f"{Hex.encodeNumber(found.TrustStatus.dwErrorStatus)} {Hex.encodeNumber(error)}";
	}
}
"""
PROGRAM = """import Library.Core.Concurrency.{Atomic, Task};
import Library.Core.Time.Clock;
import Library.Crypto.X509Chain;
import Library.Net.{HTTP, HTTPClient, HTTPFraming, IPAddr, Probe, SocketAddr, TLS, TLSConfig, TLSKeySchedule, TLSServer, TrustStore};
import Library.System.File;

string textOf(string name) {
	return name == "-" ? "" : File.readText(name);
}

/// One line of cases.txt: name, file of the roots or "-", file of the chain, host or "-", days from now, "server" or "client".
void check(Vector<string> words) {
	string roots = textOf(words[1]);
	Vector<const MemoryRange<u8>> chain = Probe.certificates(File.readText(words[2]));
	string host = words[3] == "-" ? "" : words[3];
	i64 now = Clock.unixSeconds() + (words[4].parseI64() || 0) * 86400;
	bool ofClient = words[5] == "client";
	string verdict = "0 trusted";
	try {
		Probe.verifier(roots).verifyPeerChain(TrustAnchors.joined(chain), host, now, !ofClient, ofClient);
	} catch (TLSCertificateError e) {
		verdict = f"{u8(e.verifyStatus)} {e.message()}";
	}
	Console.print(f"{words[0]}|{verdict}|{Probe.asked(roots, chain, host, now, ofClient)}");
}

/// Answers one request over HTTPS with its first line, for a client that asks for `host` and trusts Windows with `root` as its only root.
string exchange(string root, string host) {
	Atomic<i64> port = Atomic<i64>(0);
	Task<string> serving = spawn(() => {
		TLSServer server = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), TLSServerConfig.fromPEMFiles("server.chain", "leaf.key"));
		try {
			port.set(i64(server.localAddr().port));
			TLSStream? stream = server.acceptAndHandshake();
			if (stream == null) {
				throw StateError("no client");
			}
			try {
				MemoryRange<u8> request = MemoryRange.allocate<u8>(4096);
				string line = string.fromBytes(request.sliceTo(stream.read(request))).split("\\r\\n")[0];
				stream.writeText(f"HTTP/1.1 200 OK\\r\\nContent-Length: {line.length}\\r\\nConnection: close\\r\\n\\r\\n{line}");
			} finally {
				stream.close();
			}
			return "served";
		} catch (IError refused) {
			// The client's alert, or an error of the socket if the client was gone before all of the server's messages were sent.
			return "refused";
		} finally {
			server.close();
		}
	});
	while (port.get() == 0) {
		Clock.sleepMillis(1);
	}
	string got = "";
	try {
		HTTPClientConfig config = HTTPClientConfig();
		config.certificateVerifier = Probe.verifier(root);
		got = HTTPClient(config).get(f"https://{host}:{port.get()}/hello").bodyText();
	} catch (TLSCertificateError e) {
		got = f"{u8(e.verifyStatus)}";
	}
	return f"{got}, {serving.join()}";
}

void main() {
	for line in File.readText("cases.txt").split("\\n") {
		if (!line.isEmpty) {
			check(line.split(" "));
		}
	}
	Console.print(f"exchange|{exchange(File.readText("root.pem"), "localhost")}");
	Console.print(f"exchange with an address|{exchange(File.readText("root.pem"), "127.0.0.1")}");
	Console.print(f"exchange with the machine's roots|{exchange("", "localhost")}");
}
"""
EXPIRED, UNTRUSTED, WRONG_NAME, WRONG_USAGE = "800b0101", "800b0109", "800b010f", "800b0110"


class TestTrustOnWindows(LimitsTestCase):
    maxDiff = None

    def program(self, folder: Path, processor: str) -> Path:
        net = shutil.copytree(ROOT / "stdlib/Net", folder / "Net", ignore=shutil.ignore_patterns("build"))
        (net / "Probe.btrc").write_text(PROBE)
        text = (net / "btrc.toml").read_text()
        for old, new in (SYMBOLS, OVERRIDES, ('\nmodules = ["ChainVerifierWindows.btrc"]', '\nmodules = ["ChainVerifierWindows.btrc", "Probe.btrc"]')):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        (net / "btrc.toml").write_text(text)
        package = folder / "TrustOnWindows"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(package.name, "Library.Core", "Library.Crypto", "Library.System", folders={"Library.Net": net}))
        (package / "Main.btrc").write_text(PROGRAM)
        with real_headers.system("windows", self, processor) as sdk:
            with mock.patch.dict(os.environ, {"BTRC_CC": str(native_sdks._script(folder / "cc", sdk.compiler))}):
                result = build(package, folder / "store", target="windows", processor=processor, jobs=4)
            self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
            sources = result.outputs or sorted(map(str, (package / "build" / f"windows-{processor}").rglob("*.c")))
            return sdk.link([*sources, "-lcrypt32", "-lws2_32"], folder, "trust.exe")

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.built: Path | None = None

    def runs(self, folder: Path) -> Callable[..., str]:
        """What runs a command in Wine in this folder, which gets the program `trust.exe`, and gives its output. A skip if there is no Wine."""
        if self.built is None:
            made = self.tmp / "built"
            made.mkdir()
            type(self).built = self.program(made, "x86_64")
        shutil.copy(self.built, folder / "trust.exe")
        wine = real_headers.wine()
        if wine is None:
            real_headers.not_tested(f"{self.id()}: built, but there is no Wine to run it")
            self.skipTest("no Wine")
        real_headers.not_tested(f"{self.id()}: {'' if real_headers.REAL_WINDOWS else 'real Windows, and '}Windows on Arm")
        home = folder / "wine"
        home.mkdir()
        environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": str(home), "XDG_RUNTIME_DIR": str(home), "WINEPREFIX": str(home / "prefix"),
                       "WINEDEBUG": "-all", "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d"}
        self.addCleanup(subprocess.run, [Path(wine).with_name("wineserver"), "-k"], env=environment, timeout=60, check=False)

        def run(*command: str | Path) -> str:
            done = subprocess.run([wine, *command], cwd=folder, env=environment, capture_output=True, encoding="utf-8", errors="replace", timeout=WINE_SECONDS, check=False)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout.replace("\r", "")
        return run

    def test_windows_policy_the_chain_and_our_own_check_have_to_agree(self) -> None:
        folder = self.tmp / "windows"
        made = Certificates(folder)
        names = LEAF.replace("DNS:localhost", "DNS:localhost,DNS:*.example.com,IP:127.0.0.1,IP:::1")
        made.make("root", "root", CA)
        made.make("ca", "root", CA)
        made.make("leaf", "ca", names)
        made.make("other_root", "other_root", CA)
        made.make("other", "other_root", names)
        made.make("client", "ca", names.replace("serverAuth", "clientAuth"))
        made.make("mail", "ca", names.replace("serverAuth", "emailProtection"))
        made.make("no_ca", "ca", names)
        made.make("under_no_ca", "no_ca", names)
        made.make("limited_ca", "root", CA + "nameConstraints=critical,permitted;DNS:allowed.test\n")
        made.make("outside", "limited_ca", names)
        made.make("unknown", "ca", names + "1.2.3.4=critical,DER:05:00\n")
        shutil.copy(made.chain("leaf", "ca"), folder / "server.chain")
        good = ("root.pem", "leaf-ca.chain")
        for chain in (("other",), ("client", "ca"), ("mail", "ca"), ("under_no_ca", "no_ca", "ca"), ("leaf",), ("leaf", "ca", "root"), ("outside", "limited_ca"),
                      ("unknown", "ca")):
            made.chain(*chain)
        # name: (roots, chain, host, days from now, side), our status, whose words they are, the chain's bits, the policy's error
        ours, chains, both = "", "Windows doesn't trust", "0 0"
        cases = {
            "good": ((*good, "localhost", 0, "server"), "Valid", "trusted", both),
            "pattern": ((*good, "a.example.com", 0, "server"), "Valid", "trusted", both),
            "name_with_dot": ((*good, "a.example.com.", 0, "server"), "Valid", "trusted", both),
            "address": ((*good, "127.0.0.1", 0, "server"), "Valid", "trusted", both),
            "address6": ((*good, "::1", 0, "server"), "Valid", "trusted", both),
            "address6_in_brackets": ((*good, "[::1]", 0, "server"), "Valid", "trusted", both),
            "address6_in_full": ((*good, "0:0:0:0:0:0:0:1", 0, "server"), "Valid", "trusted", both),
            "client": (("root.pem", "client-ca.chain", "-", 0, "client"), "Valid", "trusted", both),
            "wrong_name": ((*good, "other.test", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "wrong_address": ((*good, "127.0.0.2", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "two_labels": ((*good, "a.b.example.com", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "expired": ((*good, "localhost", 400, "server"), "Expired", ours, f"1 {EXPIRED}"),
            "unknown_root": (("root.pem", "other.chain", "localhost", 0, "server"), "UntrustedRoot", chains, f"10000 {UNTRUSTED}"),
            "machines_roots": (("-", "leaf-ca.chain", "localhost", 0, "server"), "UntrustedRoot", chains, f"10000 {UNTRUSTED}"),
            "usage_of_client": (("root.pem", "client-ca.chain", "localhost", 0, "server"), "ExtendedKeyUsageViolation", ours, f"10 {WRONG_USAGE}"),
            "usage_of_server": ((*good, "-", 0, "client"), "ExtendedKeyUsageViolation", ours, f"10 {WRONG_USAGE}"),
            "usage_of_mail": (("root.pem", "mail-ca.chain", "localhost", 0, "server"), "ExtendedKeyUsageViolation", ours, f"10 {WRONG_USAGE}"),
            "issuer_is_no_ca": (("root.pem", "under_no_ca-no_ca-ca.chain", "localhost", 0, "server"), "NotCA", chains, f"410 {WRONG_USAGE}"),
            "issuer_not_sent": (("root.pem", "leaf.chain", "localhost", 0, "server"), "UntrustedRoot", chains, f"10000 {UNTRUSTED}"),
            "root_sent_by_peer": (("other_root.pem", "leaf-ca-root.chain", "localhost", 0, "server"), "UntrustedRoot", chains, f"20 {UNTRUSTED}"),
            "name_outside_of_ca": (("root.pem", "outside-limited_ca.chain", "localhost", 0, "server"), "NameConstraintsViolation", chains, f"4000 {WRONG_NAME}"),
            "unknown_extension": (("root.pem", "unknown-ca.chain", "localhost", 0, "server"), "CriticalExtensionUnsupported", ours, "8000100 800b0105"),
            "not_valid_yet": ((*good, "localhost", -1, "server"), "NotYetValid", ours, f"1 {EXPIRED}"),
            "upper_case": ((*good, "LOCALHOST", 0, "server"), "Valid", "trusted", both),
            # Windows alone accepts the first two, so our own check of the name has to stay.
            "name_in_brackets": ((*good, "[localhost]", 0, "server"), "HostnameMismatch", ours, both),
            "name_is_a_pattern": ((*good, "*.example.com", 0, "server"), "HostnameMismatch", ours, both),
            "empty_brackets": ((*good, "[]", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "only_a_dot": ((*good, ".", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "two_dots": ((*good, "localhost..", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
            "mapped_address": ((*good, "::ffff:127.0.0.1", 0, "server"), "HostnameMismatch", ours, f"0 {WRONG_NAME}"),
        }
        if not real_headers.REAL_WINDOWS:
            # Wine's policy knows no addresses in a certificate, so our verifier refuses them there. It doesn't look at the rest of the chain.
            for name in [name for name in cases if name.startswith("address")]:
                cases[name] = (cases[name][0], "HostnameMismatch", "Windows' policy for TLS", f"0 {WRONG_NAME}")
            for name, bits in {"unknown_root": 10000, "machines_roots": 10000, "issuer_not_sent": 10000, "issuer_is_no_ca": 400, "name_outside_of_ca": 4000}.items():
                cases[name] = (*cases[name][:3], f"{bits} 0")
        (folder / "cases.txt").write_text("".join(f"{name} {' '.join(map(str, words))}\n" for name, (words, *_) in cases.items()))
        program = self.runs(folder)
        said = dict(line.split("|", 1) for line in program(folder / "trust.exe").splitlines())
        for name, (_, status, words, windows) in cases.items():
            with self.subTest(name):
                verdict, _, asked = said.pop(name).partition("|")
                number, _, message = verdict.partition(" ")
                self.assertEqual((STATUS[int(number)], asked), (status, windows), verdict)
                self.assertIn(words, message)
                self.assertEqual(words == ours, not message.startswith(("Windows", "trusted")), message)
        served, number = "GET /hello HTTP/1.1, served", STATUS.index
        self.assertEqual(said, {
            "exchange": served,
            "exchange with an address": served if real_headers.REAL_WINDOWS else f"{number('HostnameMismatch')}, refused",
            "exchange with the machine's roots": f"{number('UntrustedRoot')}, refused"})

    def test_a_root_in_the_store_of_the_machine(self) -> None:
        """Somebody who runs the machine adds a root to it, and later a certificate that they don't trust any more: the next program goes by it."""
        if real_headers.REAL_WINDOWS and not os.environ.get("BTRC_WINDOWS_THROWAWAY"):
            real_headers.not_tested(f"{self.id()}: a root in the store of Windows 11, which needs a guest that nobody uses afterwards")
            self.skipTest("this machine is used by others")
        folder = self.tmp / "machine"
        made = Certificates(folder)
        for name, issuer, extensions in (("root", "root", CA), ("ca", "root", CA), ("leaf", "ca", LEAF), ("other_root", "other_root", CA), ("other", "other_root", LEAF)):
            made.make(name, issuer, extensions)
        shutil.copy(made.chain("leaf", "ca"), folder / "server.chain")
        made.chain("other")
        cases = {"ours": "- leaf-ca.chain localhost 0 server", "wrong_name": "- leaf-ca.chain other.test 0 server", "expired": "- leaf-ca.chain localhost 400 server",
                 "other": "- other.chain localhost 0 server"}
        (folder / "cases.txt").write_text("".join(f"{name} {words}\n" for name, words in cases.items()))
        run = self.runs(folder)

        def verdicts() -> dict[str, str]:
            said = dict(line.split("|", 1) for line in run(folder / "trust.exe").splitlines())
            return {name: STATUS[int(said[name].split(" ")[0])] for name in cases} | {"exchange": said["exchange with the machine's roots"]}

        unknown, refused = "UntrustedRoot", f"{STATUS.index('UntrustedRoot')}, refused"
        # Our own check of the name and the time comes before Windows is asked.
        nobody = {"ours": unknown, "wrong_name": "HostnameMismatch", "expired": "Expired", "other": unknown, "exchange": refused}
        self.assertEqual(verdicts(), nobody)
        everybody = nobody | {"ours": "Valid", "exchange": "GET /hello HTTP/1.1, served"}
        with self.kept(run, folder, "Root", "root"):
            self.assertEqual(verdicts(), everybody)
            with self.kept(run, folder, "Disallowed", "ca"):
                # Wine doesn't look into the store of the certificates that nobody may trust.
                self.assertEqual(verdicts(), nobody if real_headers.REAL_WINDOWS else everybody)
        self.assertEqual(verdicts(), nobody)

    @contextlib.contextmanager
    def kept(self, run: Callable[..., str], folder: Path, store: str, name: str) -> Iterator[None]:
        """The certificate is in this store of the machine for as long as the block runs."""
        der = base64.b64decode("".join(line for line in (folder / f"{name}.pem").read_text().splitlines() if "-----" not in line))
        print_of_it = hashlib.sha1(der).hexdigest().upper()  # the name that Windows gives it
        if real_headers.REAL_WINDOWS:
            run("certutil", "-f", "-addstore", store, f"{name}.pem")
        else:  # Wine has no certutil. The value is a list of properties, of which number 32 is the certificate.
            key = f"HKLM\\SOFTWARE\\Microsoft\\SystemCertificates\\{store}\\Certificates\\{print_of_it}"
            run("reg", "add", key, "/v", "Blob", "/t", "REG_BINARY", "/d", (struct.pack("<III", 32, 1, len(der)) + der).hex(), "/f")
        try:
            yield
        finally:
            if real_headers.REAL_WINDOWS:
                run("certutil", "-delstore", store, print_of_it)
            else:
                run("reg", "delete", key, "/f")


if __name__ == "__main__":
    unittest.main()
