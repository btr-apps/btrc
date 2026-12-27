"""Cross-platform Library.Net tests: Web Fetch API transport, value structs, IHashable, and TrustStore listSep."""

from __future__ import annotations

import os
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
                res = build_pkg(pkg, tmp / "store", jobs=2, language=SPEC, target=target, check_only=True)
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


if __name__ == "__main__":
    unittest.main()
