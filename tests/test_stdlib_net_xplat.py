"""Cross-platform Library.Net tests: Web Fetch API transport, value structs, IHashable, and TrustStore listSep."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from btrc.build import build as build_pkg, executable_on_path  # noqa: E402
from tests.test_interop import LINUX_STUB_HEADERS, _unwrapped_clang  # noqa: E402
from tests.test_stdlib_tls import WIN32_STUB_HEADERS  # noqa: E402

SPEC = ROOT / "spec"
STDLIB = ROOT / "stdlib"

LINUX_NET_EXTRA_HEADERS = {
    "usr/include/sys/types.h": "#include <stddef.h>\n#include <stdint.h>\n",
    "usr/include/errno.h": (
        "extern int errno;\n"
        "#define EPERM 1\n#define ENOENT 2\n#define ESRCH 3\n#define EINTR 4\n#define EIO 5\n"
        "#define EBADF 9\n#define EAGAIN 11\n#define EWOULDBLOCK 11\n#define ENOMEM 12\n#define EACCES 13\n"
        "#define EBUSY 16\n#define EEXIST 17\n#define EXDEV 18\n#define ENOTDIR 20\n#define EISDIR 21\n"
        "#define EINVAL 22\n#define EMFILE 24\n#define ENOSPC 28\n#define EROFS 30\n#define EPIPE 32\n"
        "#define ERANGE 34\n#define EDEADLK 35\n#define ENAMETOOLONG 36\n#define ENOTEMPTY 39\n#define ELOOP 40\n"
        "#define EOPNOTSUPP 95\n#define EADDRINUSE 98\n#define EADDRNOTAVAIL 99\n#define ENETUNREACH 101\n"
        "#define ECONNRESET 104\n#define EISCONN 106\n#define ENOTCONN 107\n#define ETIMEDOUT 110\n"
        "#define ECONNREFUSED 111\n#define EHOSTUNREACH 113\n#define EALREADY 114\n#define EINPROGRESS 115\n"
    ),
    "usr/include/fcntl.h": (
        "#define O_RDONLY 0\n#define O_WRONLY 1\n#define O_RDWR 2\n"
        "#define O_CREAT 64\n#define O_EXCL 128\n#define O_TRUNC 512\n#define O_APPEND 1024\n#define O_NONBLOCK 2048\n"
        "#define F_GETFL 3\n#define F_SETFL 4\n#define F_SETFD 2\n#define FD_CLOEXEC 1\n#define F_DUPFD_CLOEXEC 1030\n"
        "int open(const char *path, int oflag, ...);\n"
        "int fcntl(int fd, int cmd, ...);\n"
    ),
    "usr/include/signal.h": (
        "#define SIGHUP 1\n#define SIGINT 2\n#define SIGQUIT 3\n#define SIGILL 4\n#define SIGTRAP 5\n"
        "#define SIGABRT 6\n#define SIGBUS 7\n#define SIGFPE 8\n#define SIGKILL 9\n#define SIGUSR1 10\n"
        "#define SIGSEGV 11\n#define SIGUSR2 12\n#define SIGPIPE 13\n#define SIGALRM 14\n#define SIGTERM 15\n"
        "#define SIGCHLD 17\n#define SIGCONT 18\n#define SIGSTOP 19\n#define SIGTSTP 20\n#define SIGTTIN 21\n"
        "#define SIGTTOU 22\n#define SIGURG 23\n#define SIGXCPU 24\n#define SIGXFSZ 25\n#define SIGVTALRM 26\n"
        "#define SIGPROF 27\n#define SIGWINCH 28\n"
        "int kill(pid_t pid, int sig);\n"
    ),
    "usr/include/spawn.h": (
        "#include <stdint.h>\n"
        "typedef int32_t pid_t;\n"
        "#define POSIX_SPAWN_SETPGROUP 2\n"
        "typedef struct { int __opaque; } posix_spawn_file_actions_t;\n"
        "typedef struct { int __opaque; } posix_spawnattr_t;\n"
        "int posix_spawn_file_actions_init(posix_spawn_file_actions_t *fa);\n"
        "int posix_spawn_file_actions_destroy(posix_spawn_file_actions_t *fa);\n"
        "int posix_spawn_file_actions_adddup2(posix_spawn_file_actions_t *fa, int fildes, int newfildes);\n"
        "int posix_spawn_file_actions_addclose(posix_spawn_file_actions_t *fa, int fildes);\n"
        "int posix_spawnattr_init(posix_spawnattr_t *attr);\n"
        "int posix_spawnattr_destroy(posix_spawnattr_t *attr);\n"
        "int posix_spawnattr_setflags(posix_spawnattr_t *attr, short flags);\n"
        "int posix_spawnattr_setpgroup(posix_spawnattr_t *attr, pid_t pgroup);\n"
        "int posix_spawn(pid_t *pid, const char *path, const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr, char *const argv[], char *const envp[]);\n"
        "int posix_spawnp(pid_t *pid, const char *file, const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr, char *const argv[], char *const envp[]);\n"
    ),
    "usr/include/poll.h": (
        "#include <stdint.h>\n"
        "typedef uint32_t nfds_t;\n"
        "#define POLLIN 1\n#define POLLOUT 4\n#define POLLERR 8\n#define POLLHUP 16\n#define POLLNVAL 32\n"
        "struct pollfd { int fd; short events; short revents; };\n"
        "int poll(struct pollfd *fds, nfds_t nfds, int timeout);\n"
    ),
    "usr/include/sys/socket.h": (
        "#ifndef _BTRC_STUB_SYS_SOCKET_H\n#define _BTRC_STUB_SYS_SOCKET_H\n"
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef uint16_t sa_family_t; typedef uint32_t socklen_t; typedef int64_t ssize_t;\n"
        "struct sockaddr { sa_family_t sa_family; char sa_data[14]; };\n"
        "#define AF_UNIX 1\n#define AF_INET 2\n#define AF_INET6 10\n"
        "#define SOCK_STREAM 1\n#define SOCK_DGRAM 2\n#define SOL_SOCKET 1\n"
        "#define SO_REUSEADDR 2\n#define SO_ERROR 4\n"
        "#define SHUT_RD 0\n#define SHUT_WR 1\n#define SHUT_RDWR 2\n#define MSG_NOSIGNAL 16384\n"
        "int socket(int domain, int type, int protocol);\n"
        "int bind(int fd, const struct sockaddr *addr, socklen_t len);\n"
        "int listen(int fd, int backlog);\n"
        "int accept(int fd, struct sockaddr *addr, socklen_t *len);\n"
        "int connect(int fd, const struct sockaddr *addr, socklen_t len);\n"
        "ssize_t send(int fd, const void *buf, size_t n, int flags);\n"
        "ssize_t recv(int fd, void *buf, size_t n, int flags);\n"
        "ssize_t sendto(int fd, const void *buf, size_t n, int flags, const struct sockaddr *addr, socklen_t addr_len);\n"
        "ssize_t recvfrom(int fd, void *buf, size_t n, int flags, struct sockaddr *addr, socklen_t *addr_len);\n"
        "int shutdown(int fd, int how);\n"
        "int setsockopt(int fd, int level, int optname, const void *optval, socklen_t optlen);\n"
        "int getsockopt(int fd, int level, int optname, void *optval, socklen_t *optlen);\n"
        "int getsockname(int fd, struct sockaddr *addr, socklen_t *len);\n"
        "int getpeername(int fd, struct sockaddr *addr, socklen_t *len);\n"
        "#endif\n"
    ),
    "usr/include/netinet/in.h": (
        "#ifndef _BTRC_STUB_NETINET_IN_H\n#define _BTRC_STUB_NETINET_IN_H\n"
        "#include <sys/socket.h>\n"
        "#define IPPROTO_TCP 6\n#define IPPROTO_UDP 17\n"
        "struct in6_addr { uint8_t s6_addr[16]; };\n"
        "struct sockaddr_in6 { sa_family_t sin6_family; uint16_t sin6_port; uint32_t sin6_flowinfo; struct in6_addr sin6_addr; uint32_t sin6_scope_id; };\n"
        "#endif\n"
    ),
    "usr/include/sys/un.h": (
        "#ifndef _BTRC_STUB_SYS_UN_H\n#define _BTRC_STUB_SYS_UN_H\n"
        "#include <sys/socket.h>\n"
        "struct sockaddr_un { sa_family_t sun_family; char sun_path[108]; };\n"
        "#endif\n"
    ),
    "usr/include/netdb.h": (
        "#ifndef _BTRC_STUB_NETDB_H\n#define _BTRC_STUB_NETDB_H\n"
        "#include <sys/socket.h>\n"
        "struct addrinfo { int ai_flags; int ai_family; int ai_socktype; int ai_protocol; socklen_t ai_addrlen; struct sockaddr *ai_addr; char *ai_canonname; struct addrinfo *ai_next; };\n"
        "int getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **res);\n"
        "void freeaddrinfo(struct addrinfo *res);\n"
        "#endif\n"
    ),
    "usr/include/string.h": (
        "#include <stddef.h>\n"
        "void *memcpy(void *d, const void *s, size_t n); void *memmove(void *d, const void *s, size_t n);\n"
        "void *memset(void *d, int c, size_t n); int memcmp(const void *a, const void *b, size_t n); size_t strlen(const char *s);\n"
    ),
    "usr/include/stdio.h": (
        "#include <stddef.h>\n"
        "typedef struct _FILE FILE; extern FILE *stdout; extern FILE *stderr;\n"
        "int fprintf(FILE *f, const char *fmt, ...); int fputs(const char *s, FILE *f); int puts(const char *s);\n"
        "size_t fwrite(const void *p, size_t s, size_t n, FILE *f); int fflush(FILE *f);\n"
        "int rename(const char *oldpath, const char *newpath);\n"
    ),
    "usr/include/math.h": "double fabs(double x); double floor(double x); double ceil(double x); double sqrt(double x);\n",
    "usr/include/inttypes.h": "#include <stdint.h>\n#define PRId64 \"ld\"\n#define PRIu64 \"lu\"\n",
}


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

    def test_all_7_targets_cross_compile_and_c11_pedantic(self):
        """Verifies full Library.Net + TLS 1.3 + HttpClient builds across all 7 OS targets and strict C11 cross-compiles."""
        mingw_dirs = sorted(glob.glob("/nix/store/*-zig-*/lib/zig/libc/include/any-windows-any"))
        mingw_dir = Path(mingw_dirs[-1]) if mingw_dirs else None
        clang = _unwrapped_clang()

        native_main = r"""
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
"""
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            pkg = _make_pkg(tmp, "AllTargetNetApp", ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"], native_main)
            old_sdk = os.environ.get("SDKROOT")
            try:
                # 1. Apple targets (`macos`, `ios`, `ipados`): native Security.framework + POSIX getaddrinfo + SO_ERROR.
                for tgt in ("macos", "ios", "ipados"):
                    res = build_pkg(pkg, tmp / f"store_{tgt}", jobs=2, language=SPEC, target=tgt, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"target={tgt}: {res.diagnostics}")

                # 2. Windows target: real MinGW-w64 headers (if present, else stubs) + strict clang C11 cross-compile.
                win_sdk = tmp / "win_sdk"
                if mingw_dir and mingw_dir.is_dir():
                    (win_sdk / "usr").mkdir(parents=True)
                    os.symlink(mingw_dir, win_sdk / "usr" / "include")
                else:
                    for rel, text in WIN32_STUB_HEADERS.items():
                        p = win_sdk / rel
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_text(text)
                os.environ["SDKROOT"] = str(win_sdk)
                res_win = build_pkg(pkg, tmp / "store_windows", jobs=2, language=SPEC, target="windows")
                self.assertEqual(res_win.diagnostics, [], f"target=windows: {res_win.diagnostics}")
                self.assertTrue(any("RawWinNet" in p for p in res_win.outputs), res_win.outputs)
                self.assertTrue(any("RawWinCrypt" in p for p in res_win.outputs), res_win.outputs)
                self.assertTrue(any("NetOsWindows" in p for p in res_win.outputs), res_win.outputs)
                if clang:
                    win_inc = str(mingw_dir) if (mingw_dir and mingw_dir.is_dir()) else str(win_sdk / "usr" / "include")
                    for c_path in res_win.outputs:
                        if any(k in Path(c_path).name for k in ("Win", "Socket", "Tcp", "Udp", "Dns", "TrustStore", "Tls", "Http", "NetOs", "RandomWindows", "AllTargetNetApp")):
                            cp = subprocess.run(
                                [clang, "--target=x86_64-pc-windows-gnu", "-isystem", win_inc, "-std=c11", "-pedantic-errors", "-c", c_path, "-o", str(tmp / (Path(c_path).stem + ".win.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"windows C11 compile failed for {c_path}:\n{cp.stderr}")

                # 3. Linux & Android targets: POSIX getaddrinfo + SO_ERROR + MSG_NOSIGNAL + strict clang C11 cross-compile.
                lin_sdk = tmp / "lin_sdk"
                merged_linux = dict(LINUX_STUB_HEADERS)
                merged_linux.update(LINUX_NET_EXTRA_HEADERS)
                merged_linux["usr/include/unistd.h"] += "#define _SC_PAGESIZE 30\n"
                for rel, text in merged_linux.items():
                    p = lin_sdk / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text)
                os.environ["SDKROOT"] = str(lin_sdk)
                for tgt, triple in (("linux", "x86_64-linux-gnu"), ("android", "aarch64-linux-android")):
                    res_p = build_pkg(pkg, tmp / f"store_{tgt}", jobs=2, language=SPEC, target=tgt)
                    self.assertEqual(res_p.diagnostics, [], f"target={tgt}: {res_p.diagnostics}")
                    self.assertTrue(any("RawNetDns" in p for p in res_p.outputs), res_p.outputs)
                    self.assertTrue(any("RawLinuxSock" in p for p in res_p.outputs), res_p.outputs)
                    if clang:
                        for c_path in res_p.outputs:
                            if any(k in Path(c_path).name for k in ("RawNet", "RawLinux", "Socket", "NetDns", "NetOs", "Tcp", "Udp", "Dns", "TrustStore", "Tls", "Http", "AllTargetNetApp")):
                                cp = subprocess.run(
                                    [clang, f"--target={triple}", "-isystem", str(lin_sdk / "usr" / "include"), "-std=c11", "-pedantic-errors", "-c", c_path, "-o", str(tmp / f"{tgt}_{Path(c_path).stem}.o")],
                                    capture_output=True, text=True,
                                )
                                self.assertEqual(cp.returncode, 0, f"{tgt} C11 compile failed for {c_path}:\n{cp.stderr}")
            finally:
                if old_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = old_sdk
            self.assertFalse((STDLIB / "Net" / "build").exists())
            self.assertFalse((STDLIB / "Crypto" / "build").exists())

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
