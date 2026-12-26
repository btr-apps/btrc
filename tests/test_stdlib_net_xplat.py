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

import real_headers  # noqa: E402
from btrc import loader, templates  # noqa: E402
from btrc.build import build as build_pkg  # noqa: E402
from tests import native_sdks  # noqa: E402
from tests.test_interop import _unwrapped_clang  # noqa: E402
from tests.test_stdlib_tls import CROSS_TRIPLES, native_sysroot  # noqa: E402
from manifests import here, manifest  # noqa: E402

SPEC = ROOT / "spec"
STDLIB = ROOT / "stdlib"

LINUX_BINDINGS = ("Library.Net.RawNet", "Library.Net.RawNetDNS", "Library.Net.RawLinuxSock", "Library.Crypto.RawRandomLinux")


def _make_pkg(tmp: Path, name: str, deps: list[str], main_code: str) -> Path:
    pkg = tmp / name
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "btrc.toml").write_text(manifest(name, *deps))
    (pkg / "Main.btrc").write_text(main_code)
    return pkg


class TestStdlibNetCrossPlatform(unittest.TestCase):
    def _dependency_outputs(self) -> dict[Path, int]:
        """An app build must leave its dependencies alone, including any previous builds of their own."""
        outputs = {}
        for package in ("Net", "System", "Crypto"):
            folder = STDLIB / package / "build"
            if folder.exists():
                for path in (folder, *folder.rglob("*")):
                    outputs[path] = path.lstat().st_mtime_ns
        return outputs

    def setUp(self):
        self.before = self._dependency_outputs()

    def tearDown(self):
        self.assertEqual(self._dependency_outputs(), self.before)

    def test_web_target_sends_over_a_transport_and_says_that_it_cannot_connect(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = _make_pkg(
                tmp,
                "WebNetApp",
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Core.Bytes.{ByteWriter, Hex};
import Library.Core.Compression.Gzip;
import Library.Net.{HTTP, HTTPClient, HTTPFraming, IPAddr, Transport, URL};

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

	// 2. HTTPClient.sendOverTransport works identically on target="web"
	MemoryTransport mt = MemoryTransport.create();
	bool transportOk = false;
	try {
		MemoryRange<u8> gz = Gzip.compress("web-fetch-gzip-ok".toBytes());
		ByteWriter rawResp = ByteWriter(128);
		rawResp.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {gz.length}\r\n\r\n");
		rawResp.writeBytes(gz);
		mt.injectIncoming(rawResp.toMemoryRange());
		HTTPResponse r = HTTPClient.sendOverTransport(mt, HTTPMethod.Get, "https://btr.dev/hello");
		transportOk = r.statusCode == 200 && r.bodyText() == "web-fetch-gzip-ok";
	} finally {
		mt.close();
	}

	// 3. HTTPClient can't wait for `fetch`, and says so.
	string refusal = "";
	try {
		HTTPClient().get("https://btr.dev/api/v1?x=1");
	} catch (PlatformError e) {
		refusal = f"{e.kind == ErrorKind.Unsupported} {e.message()}";
	}
	Console.print(f"{ipHashOk}:{transportOk}:{refusal}");
}
""",
            )
            with real_headers.system("web", self) as web:
                res = build_pkg(pkg, tmp / "store_web", jobs=2, language=SPEC, target="web")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                self.assertTrue(res.outputs)
                program = web.link(res.outputs, tmp, "net.wasm")
            with self.subTest(run="WASI"):
                out = real_headers.run_wasi(program, timeout=120)  # Chrome alone can need 15 s to open on a busy machine
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(out.stdout.strip(), "true:true:true HTTPClient.send 'https://btr.dev/api/v1?x=1': "
                                 "a page with one thread can't wait for an answer. A program without a window can, if it's built with `--processor wasm32_threads`")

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
import Library.Crypto.{ASN1, X509Certificate, X509Chain};
import Library.Net.{HTTPFraming, IPAddr, SocketAddr, TrustStore, UDP};
import Library.System.Env;

void main() {
	// 1. IPv4Addr, IPv6Addr, SocketAddr value structs + IHashable in Map & Set
	IPv4Addr a1 = IPv4Addr.parse("127.0.0.1");
	IPv4Addr a2 = IPv4Addr.localhost();
	IPv4Addr a3 = IPv4Addr(192, 168, 1, 1);
	Map<IPv4Addr, string> m4 = Map<IPv4Addr, string>();
	m4[a1] = "loop";
	m4[a3] = "lan";
	bool v4Ok = a1 == a2 && a1.hashCode() == a2.hashCode() && a1.toU32() == 0x7F000001 && m4[a2] == "loop" && m4.length == 2;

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
	m6[g1] = 42;
	bool v6Ok = g1 == g2 && g1.hashCode() == g2.hashCode() && g1[0] == 0xfe80 && g1[7] == 1 && g1.toString() == "fe80::1" && m6[g2] == 42 && v6BoundsOk;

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

	// 2. Value struct copy semantics for HTTPLimits, X509VerifyResult, ASN1Element, PEMBlock, UDPDatagram
	HTTPLimits l1 = HTTPLimits(1024, 2048, 512, 4);
	HTTPLimits l2 = l1;
	l2.maxBodyBytes = 9999;
	X509VerifyResult vr = X509VerifyResult.ok();
	ASN1Element elem = ASN1.parseExact(Hex.decode("0500"));
	PEMBlock pb = PEMBlock("TEST", Hex.decode("0500"));
	UDPDatagram dg = UDPDatagram("hi".toBytes(), s1);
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
import Library.Net.{DNS, HTTP, HTTPClient, IPAddr, SocketAddr, TCP, TLS, TLSServer, TrustStore, UDP};

void main() {
	TCPStream s = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), 443));
	s.close();
	UDPSocket u = UDPSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	u.close();
	Vector<IPv4Addr> ips = DNS.resolveIPv4("localhost");
	TrustStore ts = TrustStore.system();
	HTTPClient hc = HTTPClient();
	HTTPResponse resp = hc.get("https://example.com/");
	Console.print(f"{ips.length}:{ts.length}:{resp.statusCode}");
}
""")

    def _check_against_real_headers(self, target: str, sdk: real_headers.System | None, bindings: tuple[str, ...]) -> None:
        """Read the same headers to bind the APIs and to compile every generated file as strict C11."""
        spec = templates.load(loader.load(SPEC), target)
        flags = spec.flags_for("")
        self.assertIn("-std=c11", flags)
        self.assertIn("-pedantic-errors", flags)
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ):
            tmp = Path(raw)
            if sdk:
                os.environ["SDKROOT"] = str(sdk.root)
                if target == here():
                    # On Linux the host compiler would read glibc even in the musl test.
                    os.environ.update(native_sdks.emits_only(self, tmp, sdk))
            pkg = self._native_app(tmp)
            processor = sdk.processor if sdk and spec.processors else ""
            res = build_pkg(pkg, tmp / "store", jobs=4, language=SPEC, target=target, processor=processor)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            # A linked build lists only the files that go beside the executable in outputs.
            if res.executable:
                folder = pkg / "build" / (f"{target}-{processor}" if processor else target)
                sources = sorted(map(str, folder.rglob("*.c")))
            else:
                sources = list(res.outputs)
            self.assertLessEqual(set(bindings), {Path(out).stem for out in sources})
            if sdk:
                sdk.compiler.extend(flags)
                sdk.compile(sources, tmp)
            else:
                self.assertIsNotNone(res.executable)

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_apple_targets_check(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = self._native_app(tmp)
            for target in ("macos", "ios", "ipados"):
                res = build_pkg(pkg, tmp / f"store_{target}", jobs=2, language=SPEC, target=target, check_only=True)
                self.assertEqual(res.diagnostics, [], f"target={target}: {res.diagnostics}")

    def test_windows_builds_against_mingw_w64_headers(self):
        with real_headers.system("windows", self) as windows:
            self._check_against_real_headers("windows", windows, (
                "Library.Net.RawWinNet", "Library.Net.RawWinCrypt", "Library.System.RawWinFs",
                "Library.System.FolderBackend", "Library.Crypto.RawRandomWindows"))

    def test_linux_builds_against_glibc_headers(self):
        if here() == "linux" and "CS_GNU_LIBC_VERSION" in os.confstr_names and os.confstr("CS_GNU_LIBC_VERSION"):
            self._check_against_real_headers("linux", None, LINUX_BINDINGS)
            return
        with tempfile.TemporaryDirectory() as raw:
            clang = _unwrapped_clang()
            root = native_sysroot("glibc", Path(raw) / "sdk")
            if not clang or not root:
                self.skipTest("glibc needs clang and the glibc headers")
            compiler = [clang, "--target=" + CROSS_TRIPLES["glibc"], "-isystem", str(root / "usr/include")]
            glibc = real_headers.System(self, root, "x86_64", compiler)
            self._check_against_real_headers("linux", glibc, LINUX_BINDINGS)

    def test_linux_builds_against_musl_headers(self):
        with real_headers.system("linux", self) as musl:
            self._check_against_real_headers("linux", musl, LINUX_BINDINGS)

    def test_android_builds_against_ndk_r29_headers(self):
        with real_headers.system("android", self, "aarch64") as android:
            self._check_against_real_headers("android", android, LINUX_BINDINGS)

    def test_live_posix_getaddrinfo_so_error_ipv6_udp_and_http_limits(self):
        """Live host verification of POSIX getaddrinfo DNS, SO_ERROR connect refusal, IPv6 inout UDP, and HTTPLimits body cap."""
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = _make_pkg(
                tmp,
                "LivePosixNetTest",
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Net.{DNS, HTTP, HTTPClient, HTTPFraming, IPAddr, SocketAddr, TCP, Transport, UDP};

void main() {
	// 1. Native POSIX getaddrinfo DNS resolution (`RawNetDNS` / `HostResolverPosix`, no NSHost).
	Vector<IPAddr> addrs = DNS.resolveAddrs("localhost");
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
	TCPListener tmpL = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	u16 closedPort = 0;
	try {
		closedPort = tmpL.localAddr().port;
	} finally {
		tmpL.close();
	}
	bool refusedOk = false;
	try {
		TCPStream s = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), closedPort), 10000);
		s.close();
	} catch (PlatformError e) {
		refusedOk = e.kind == ErrorKind.ConnectionRefused;
	}

	// 3. Live IPv6 UDP loopback using single-syscall inout socklen_t & SockAddrIn6.byteSize().
	UDPSocket uRecv = UDPSocket.bind(SocketAddr.v6(IPv6Addr.localhost(), 0));
	bool udp6Ok = false;
	try {
		UDPSocket uSend = UDPSocket.bind(SocketAddr.v6(IPv6Addr.localhost(), 0));
		try {
			SocketAddr dst = uRecv.localAddr();
			uSend.sendTo("ipv6-inout-ok".toBytes(), dst);
			if (uRecv.pollReadable(2000)) {
				UDPDatagram dg = uRecv.recvFrom(256);
				udp6Ok = dg.bodyText() == "ipv6-inout-ok" && dg.sender == uSend.localAddr();
			}
		} finally {
			uSend.close();
		}
	} finally {
		uRecv.close();
	}

	// 4. Audit #35: HTTPClientConfig.limits() enforces maxBodyBytes cleanly on sendOverTransport.
	HTTPClientConfig cfg = HTTPClientConfig();
	cfg.maxBodyBytes = 8;
	MemoryTransport mt = MemoryTransport.create();
	bool bodyCapOk = false;
	try {
		mt.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 16\r\n\r\n0123456789abcdef".toBytes());
		HTTPClient.sendOverTransport(mt, HTTPMethod.Get, "https://btr.dev/big", config = cfg);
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
