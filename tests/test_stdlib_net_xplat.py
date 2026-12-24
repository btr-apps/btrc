"""Cross-platform Library.Net tests: Web Fetch API transport, value structs, IHashable, and TrustStore listSep."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build, loader, templates  # noqa: E402
from btrc.build import build as build_pkg, executable_on_path  # noqa: E402
from tests.test_interop import _unwrapped_clang  # noqa: E402
from tests.test_stdlib_tls import CROSS_TRIPLES, native_sysroot  # noqa: E402

SPEC = ROOT / "spec"
STDLIB = ROOT / "stdlib"

LINUX_BINDINGS = ("Library.Net.RawNet", "Library.Net.RawNet6", "Library.Net.RawNetDns", "Library.Net.RawLinuxSock", "Library.Crypto.RawRandomLinux")


def _make_pkg(tmp: Path, name: str, deps: list[str], main_code: str) -> Path:
    pkg = tmp / name
    pkg.mkdir(parents=True, exist_ok=True)
    dep_lines = "".join(f"dependency {d};\n" for d in deps)
    (pkg / "package.btrd").write_text(f"package {name};\n{dep_lines}")
    (pkg / "Main.btrc").write_text(main_code)
    return pkg


class TestStdlibNetCrossPlatform(unittest.TestCase):
    def test_no_http_transport_fallback_stub_files(self):
        self.assertFalse((STDLIB / "Net" / "HttpTransportFallback.btrc").exists())
        self.assertFalse((STDLIB / "Net" / "tables" / "http_transport_fallback.btrd").exists())
        self.assertTrue((STDLIB / "Net" / "HttpTransportNative.btrc").exists())
        self.assertTrue((STDLIB / "Net" / "HttpTransportWeb.btrc").exists())
        self.assertTrue((STDLIB / "Net" / "tables" / "fetch.webidl").exists())

    def test_web_fetch_transport_c11_codegen_and_host_oracle(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = _make_pkg(
                tmp,
                "WebNetApp",
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Core.Bytes.{Bytes, Hex};
import Library.Core.Compression.Gzip;
import Library.Crypto.X509;
import Library.Net.{Http, HttpClient, HttpFraming, IpAddr, TlsKeySchedule, Transport, Url};
import Library.System.Error;

class DummyWebVerifier implements ICertificateVerifier {
	public DummyWebVerifier() {}
	public X509Certificate verifyPeerChain(Vector<MemoryRange<u8>> certChainDer, string serverName, i64? nowUnixSeconds = null, bool requireServerAuth = true, bool requireClientAuth = false) {
		throw StateError("unused");
	}
}

void main() {
	// 1. Value struct IHashable IPv4Addr & IPv6Addr work on target="web"
	IPv4Addr v4a = IPv4Addr.parse("10.0.0.1");
	IPv4Addr v4b = IPv4Addr(10, 0, 0, 1);
	IPv6Addr v6a = IPv6Addr.parse("2001:db8::1");
	IPv6Addr v6b = IPv6Addr(0x2001, 0x0db8, 0, 0, 0, 0, 0, 1);
	Set<IPv4Addr> s4 = Set<IPv4Addr>();
	s4.add(v4a);
	s4.add(v4b);
	Set<IPv6Addr> s6 = Set<IPv6Addr>();
	s6.add(v6a);
	s6.add(v6b);
	bool ipHashOk = s4.length == 1 && s6.length == 1 && v4a.hashCode() == v4b.hashCode() && v6a.hashCode() == v6b.hashCode() && v6a.toString() == "2001:db8::1";

	// 2. HttpClient.sendOverTransport works identically on target="web"
	HttpClient hc = HttpClient();
	MemoryTransport mt = MemoryTransport.create();
	bool transportOk = false;
	try {
		MemoryRange<u8> gz = Gzip.compress("web-fetch-gzip-ok".toBytes());
		ByteBuffer rawResp = ByteBuffer(128);
		rawResp.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {gz.length}\r\n\r\n");
		rawResp.writeBytes(gz);
		mt.injectIncoming(rawResp.toMemoryRange());
		HttpResponse r = hc.sendOverTransport(mt, HttpMethod.Get, "https://btr.dev/hello");
		transportOk = r.statusCode == 200 && r.bodyText() == "web-fetch-gzip-ok";
	} finally {
		mt.close();
	}

	// 3. HttpClient.get dispatches to WebHttpTransportSession -> FetchApi_fetch (in non-WASM C11 host oracle, status 0 throws StateError cleanly)
	bool webFetchThrown = false;
	try {
		HttpHeaders hdrs = HttpHeaders();
		hdrs.set("X-Test", "1");
		hc.get("https://btr.dev/api/v1?x=1", hdrs);
	} catch (StateError e) {
		webFetchThrown = e.message().contains("Web Fetch");
	}

	// 4. WebHttpTransportSession fails closed on custom TLS security overrides browser fetch() cannot honor!
	bool noVerifyBlocked = false;
	try {
		HttpClientConfig c1 = HttpClientConfig();
		c1.verifyCertificates = false;
		HttpClient(c1).get("https://btr.dev/insecure");
	} catch (SystemError e) {
		noVerifyBlocked = e.kind == SystemErrorKind.Unsupported;
	}
	bool pinnedBlocked = false;
	try {
		HttpClientConfig c2 = HttpClientConfig.withPinnedRootsDer([Hex.decode("3000")]);
		HttpClient(c2).get("https://btr.dev/pinned");
	} catch (SystemError e) {
		pinnedBlocked = e.kind == SystemErrorKind.Unsupported;
	}
	bool verifierBlocked = false;
	try {
		HttpClientConfig c3 = HttpClientConfig();
		c3.certificateVerifier = DummyWebVerifier();
		HttpClient(c3).get("https://btr.dev/verifier");
	} catch (SystemError e) {
		verifierBlocked = e.kind == SystemErrorKind.Unsupported;
	}
	bool mtlsBlocked = false;
	try {
		HttpClientConfig c4 = HttpClientConfig();
		c4.clientCertChainDer = [Hex.decode("3000")];
		HttpClient(c4).get("https://btr.dev/mtls");
	} catch (SystemError e) {
		mtlsBlocked = e.kind == SystemErrorKind.Unsupported;
	}
	bool timeBlocked = false;
	try {
		HttpClientConfig cTime = HttpClientConfig();
		cTime.verificationTimeUnix = 1700000000;
		HttpClient(cTime).get("https://btr.dev/time");
	} catch (SystemError e) {
		timeBlocked = e.kind == SystemErrorKind.Unsupported;
	}
	bool failClosedOk = noVerifyBlocked && pinnedBlocked && verifierBlocked && mtlsBlocked && timeBlocked;

	// 5. maxRedirects == 0 also dispatches cleanly with follow = false!
	bool maxRedirZeroThrown = false;
	try {
		HttpClientConfig c5 = HttpClientConfig();
		c5.maxRedirects = 0;
		HttpClient(c5).get("https://btr.dev/noredir");
	} catch (StateError e) {
		maxRedirZeroThrown = e.message().contains("Web Fetch");
	}

	Console.print(f"{ipHashOk}:{transportOk}:{webFetchThrown}:{failClosedOk}:{maxRedirZeroThrown}");
}
""",
            )
            res = build_pkg(pkg, tmp / "store_web", jobs=2, language=SPEC, target="web")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertTrue(res.outputs)
            raw_fetch_c = [p for p in res.outputs if "RawWebFetch" in p]
            self.assertEqual(len(raw_fetch_c), 1, res.outputs)
            fetch_src = Path(raw_fetch_c[0]).read_text()
            self.assertIn('import_module("FetchApi")', fetch_src)
            self.assertIn('import_name("fetch")', fetch_src)
            self.assertIn('import_module("FetchHeaders")', fetch_src)
            self.assertIn('import_name("entriesFlat")', fetch_src)
            self.assertIn('import_module("FetchResponse")', fetch_src)

            # Live host ISO C11 -pedantic-errors compile + run oracle on Web cross-emitted outputs.
            cc = executable_on_path("cc")
            self.assertIsNotNone(cc)
            exe = tmp / "web_net_oracle"
            comp = subprocess.run(
                [cc, "-std=c11", "-pedantic-errors", *res.outputs, "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(comp.returncode, 0, comp.stderr)
            out = subprocess.check_output([str(exe)], text=True, timeout=15).strip()
            self.assertEqual(out, "true:true:true:true:true")

            # Clean check: no build/ left inside stdlib/Net
            self.assertFalse((STDLIB / "Net" / "build").exists())

    def test_pod_structs_ihashable_and_truststore_platform_list_sep(self):
        openssl_bin = None
        for cand in sorted(Path("/nix/store").glob("*-openssl-3.*-bin/bin/openssl")):
            openssl_bin = str(cand)
            break
        if openssl_bin is None:
            openssl_bin = shutil.which("openssl")
        self.assertIsNotNone(openssl_bin, "openssl binary required for TrustStore SSL_CERT_DIR test")

        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            dir_a, dir_b = tmp / "ca_a", tmp / "ca_b"
            dir_a.mkdir()
            dir_b.mkdir()
            for idx, d in enumerate((dir_a, dir_b)):
                subprocess.run(
                    [
                        openssl_bin, "req", "-x509", "-newkey", "ec",
                        "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-pkeyopt", "ec_param_enc:named_curve",
                        "-nodes", "-keyout", str(tmp / f"k{idx}.pem"),
                        "-out", str(d / f"root{idx}.pem"),
                        "-days", "10", "-subj", f"/CN=BtrcXplatRoot{idx}",
                    ],
                    check=True, capture_output=True, text=True,
                )

            pkg = _make_pkg(
                tmp,
                "NetStructsTest",
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Core.Bytes.Hex;
import Library.Crypto.{Asn1, X509, X509Chain};
import Library.Net.{HttpFraming, IpAddr, Socket, TrustStore, Udp};
import Library.System.Env;

void main() {
	// 1. IPv4Addr, IPv6Addr, SocketAddr value structs + IHashable in Map & Set
	IPv4Addr a1 = IPv4Addr.parse("127.0.0.1");
	IPv4Addr a2 = IPv4Addr.localhost();
	IPv4Addr a3 = IPv4Addr(192, 168, 1, 1);
	Map<IPv4Addr, string> m4 = Map<IPv4Addr, string>();
	m4.set(a1, "loop");
	m4.set(a3, "lan");
	bool v4Ok = a1 == a2 && a1.hashCode() == a2.hashCode() && a1.toU32() == 0x7F000001 && m4.get(a2) == "loop" && m4.length == 2;

	IPv6Addr g1 = IPv6Addr.parse("fe80::1");
	IPv6Addr g2 = IPv6Addr(0xfe80, 0, 0, 0, 0, 0, 0, 1);
	bool v6BoundsOk = false;
	try {
		u16 bad = g1[8];
		Console.print(bad);
	} catch (IndexError e) {
		v6BoundsOk = true;
	}
	Map<IPv6Addr, i64> m6 = Map<IPv6Addr, i64>();
	m6.set(g1, 42);
	bool v6Ok = g1 == g2 && g1.hashCode() == g2.hashCode() && g1[0] == 0xfe80 && g1[7] == 1 && g1.toString() == "fe80::1" && m6.get(g2) == 42 && v6BoundsOk;

	SocketAddr s1 = SocketAddr.v4(a1, 443);
	SocketAddr s2 = SocketAddr.parse("127.0.0.1:443");
	SocketAddr s3 = SocketAddr.v6(IPv6Addr.localhost(), 443);
	SocketAddr s4 = SocketAddr.v4(a1, 80);
	Set<SocketAddr> sSet = Set<SocketAddr>();
	sSet.add(s1);
	sSet.add(s2);
	sSet.add(s3);
	sSet.add(s4);
	bool saOk = s1 == s2 && s1.hashCode() == s2.hashCode() && sSet.length == 3 && s1 != s3 && s1 != s4;

	// 2. Value struct copy semantics for HttpLimits, X509VerifyResult, Asn1Element, PemBlock, UdpDatagram
	HttpLimits l1 = HttpLimits(1024, 2048, 512, 4);
	HttpLimits l2 = l1;
	l2.maxBodyBytes = 9999;
	X509VerifyResult vr = X509VerifyResult.ok();
	Asn1Element elem = Asn1.parseExact(Hex.decode("0500"));
	PemBlock pb = PemBlock("TEST", Hex.decode("0500"));
	UdpDatagram dg = UdpDatagram("hi".toBytes(), s1);
	bool podOk = l1.maxBodyBytes == 2048 && l2.maxBodyBytes == 9999 && vr.isValid && elem.tag == 0x05 && pb.label == "TEST" && dg.bodyText() == "hi" && dg.sender == s1;

	// 3. TrustStore.system() splits multi-dir SSL_CERT_DIR via PlatformInfo.current().listSep
	TrustStore ts = TrustStore.system();
	bool tsOk = ts.length == 2 && PlatformInfo.current().listSep == ":";

	Console.print(f"{v4Ok}:{v6Ok}:{saOk}:{podOk}:{tsOk}");
}
""",
            )
            res = build_pkg(pkg, tmp / "store_host", jobs=2, language=SPEC)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            exe = res.executable
            env = dict(os.environ)
            env.pop("CURL_CA_BUNDLE", None)
            env.pop("SSL_CERT_FILE", None)
            env["NIX_SSL_CERT_FILE"] = "/no-cert-file.crt"
            env["SSL_CERT_DIR"] = f"{dir_a}:{dir_b}"
            out = subprocess.check_output([exe], env=env, text=True, timeout=15).strip()
            self.assertEqual(out, "true:true:true:true:true")

    def _native_app(self, tmp: Path) -> Path:
        """A package that uses every socket, DNS, trust store, TLS and HTTP binding."""
        return _make_pkg(tmp, "NativeNetApp", ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"], r"""
import Library.Net.{Dns, Http, HttpClient, IpAddr, Socket, Tcp, Tls, TlsServer, TrustStore, Udp};

void main() {
	TcpStream s = TcpStream.connect(SocketAddr.v4(IPv4Addr.localhost(), 443));
	s.close();
	UdpSocket u = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	u.close();
	Vector<IPv4Addr> ips = Dns.resolveIPv4("localhost");
	TrustStore ts = TrustStore.system();
	HttpClient hc = HttpClient();
	HttpResponse resp = hc.get("https://example.com/");
	Console.print(f"{ips.length}:{ts.length}:{resp.statusCode}");
}
""")

    def _check_against_real_headers(self, target: str, platform: str, bindings: tuple[str, ...]) -> None:
        """Binds `platform`'s real C headers for `target` and compiles every generated C file with the flags that target builds with."""
        clang = _unwrapped_clang()
        if clang is None:
            self.skipTest("no unwrapped clang to cross-compile with")
        flags = templates.load(loader.load(SPEC), target).flags_for("")
        self.assertIn("-std=c11", flags)
        self.assertIn("-pedantic-errors", flags)
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            sysroot = native_sysroot(platform, tmp / "sdk")
            if sysroot is None:
                self.skipTest(f"no real {platform} headers in the Nix store")
            pkg = self._native_app(tmp)
            with mock.patch.dict(os.environ, {"SDKROOT": str(sysroot)}):
                res = build_pkg(pkg, tmp / "store", jobs=4, language=SPEC, target=target)
            self.assertEqual(res.diagnostics, [])
            made = {Path(out).stem for out in res.outputs}
            self.assertLessEqual(set(bindings), made)
            failures = []
            for c_path in res.outputs:
                cp = subprocess.run(
                    [clang, f"--target={CROSS_TRIPLES[platform]}", "-isystem", str(sysroot / "usr" / "include"), *flags, "-c", c_path, "-o", os.devnull],
                    capture_output=True, text=True,
                )
                if cp.returncode != 0:
                    failures.append(f"{Path(c_path).name}:\n{cp.stderr[:2000]}")
            self.assertEqual(failures, [])

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_apple_targets_check(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = self._native_app(tmp)
            for target in ("macos", "ios", "ipados"):
                res = build_pkg(pkg, tmp / f"store_{target}", jobs=2, language=SPEC, target=target, check_only=True)
                self.assertEqual(res.diagnostics, [], f"target={target}: {res.diagnostics}")
        for package in ("Net", "Crypto"):
            self.assertFalse((STDLIB / package / "build").exists())

    def test_windows_builds_against_mingw_w64_headers(self):
        self._check_against_real_headers("windows", "windows", (
            "Library.Net.RawWinNet", "Library.Net.RawWinNet6", "Library.Net.RawWinCrypt", "Library.Net.RawWinFs",
            "Library.Net.RawWinFind", "Library.Crypto.RawRandomWindows"))

    def test_linux_builds_against_glibc_headers(self):
        self._check_against_real_headers("linux", "glibc", LINUX_BINDINGS)

    def test_linux_builds_against_musl_headers(self):
        self._check_against_real_headers("linux", "musl", LINUX_BINDINGS)

    def test_android_builds_against_ndk_r29_headers(self):
        self._check_against_real_headers("android", "android", LINUX_BINDINGS)

    def test_live_posix_getaddrinfo_so_error_ipv6_udp_and_http_limits(self):
        """Live host verification of POSIX getaddrinfo DNS, SO_ERROR connect refusal, IPv6 inout UDP, and HttpLimits body cap."""
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = _make_pkg(
                tmp,
                "LivePosixNetTest",
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Net.{Dns, Http, HttpClient, HttpFraming, IpAddr, Socket, Tcp, Transport, Udp};
import Library.System.Error;

void main() {
	// 1. Native POSIX getaddrinfo DNS resolution (`RawNetDns` / `NetDnsPosix`, no NSHost).
	Vector<IPAddr> addrs = Dns.resolveAddrs("localhost");
	bool hasLoop = false;
	for a in addrs {
		switch (a) {
			case IPAddr.V4(v4):
				if (v4 == IPv4Addr.localhost()) {
					hasLoop = true;
				}
			case IPAddr.V6(v6):
				if (v6 == IPv6Addr.localhost()) {
					hasLoop = true;
				}
		}
	}

	// 2. Non-blocking TCP connect refusal surfaced accurately via getsockopt(SOL_SOCKET, SO_ERROR).
	TcpListener tmpL = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	u16 closedPort = 0;
	try {
		closedPort = tmpL.localAddr().port;
	} finally {
		tmpL.close();
	}
	bool refusedOk = false;
	try {
		TcpStream s = TcpStream.connect(SocketAddr.v4(IPv4Addr.localhost(), closedPort), 2000);
		s.close();
	} catch (SystemError e) {
		refusedOk = e.kind == SystemErrorKind.ConnectionRefused;
	}

	// 3. Live IPv6 UDP loopback using single-syscall inout socklen_t & SockAddrIn6.byteSize().
	UdpSocket uRecv = UdpSocket.bind(SocketAddr.v6(IPv6Addr.localhost(), 0));
	bool udp6Ok = false;
	try {
		UdpSocket uSend = UdpSocket.bind(SocketAddr.v6(IPv6Addr.localhost(), 0));
		try {
			SocketAddr dst = uRecv.localAddr();
			uSend.sendTo("ipv6-inout-ok".toBytes(), dst);
			if (uRecv.pollReadable(2000)) {
				UdpDatagram dg = uRecv.recvFrom(256);
				udp6Ok = dg.bodyText() == "ipv6-inout-ok" && dg.sender == uSend.localAddr();
			}
		} finally {
			uSend.close();
		}
	} finally {
		uRecv.close();
	}

	// 4. Audit #35: HttpClientConfig.limits() enforces maxBodyBytes cleanly on sendOverTransport.
	HttpClientConfig cfg = HttpClientConfig();
	cfg.maxBodyBytes = 8;
	HttpClient hc = HttpClient(cfg);
	MemoryTransport mt = MemoryTransport.create();
	bool bodyCapOk = false;
	try {
		mt.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 16\r\n\r\n0123456789abcdef".toBytes());
		hc.sendOverTransport(mt, HttpMethod.Get, "https://btr.dev/big");
	} catch (FormatError e) {
		bodyCapOk = true;
	} finally {
		mt.close();
	}

	Console.print(f"{hasLoop}:{refusedOk}:{udp6Ok}:{bodyCapOk}");
}
""",
            )
            res = build_pkg(pkg, tmp / "store_live", jobs=2, language=SPEC)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True, timeout=15).strip()
            self.assertEqual(out, "true:true:true:true")


if __name__ == "__main__":
    unittest.main()
