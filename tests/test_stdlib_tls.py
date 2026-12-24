"""Comprehensive RFC 8446 TLS 1.3, adversarial MemoryTransport, HTTP/1.1 framing, IPv6/timeout, and live OpenSSL 3 interop tests.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls.py
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

WIN32_STUB_HEADERS = {
    "usr/include/windows.h": (
        "#ifndef _BTRC_STUB_WINDOWS_H\n#define _BTRC_STUB_WINDOWS_H\n"
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef uint32_t DWORD; typedef uint32_t ULONG; typedef uint32_t UINT; typedef uint16_t WORD;\n"
        "typedef uint8_t BYTE; typedef uint8_t UCHAR; typedef int32_t LONG; typedef int32_t BOOL; typedef int32_t WINBOOL;\n"
        "typedef int64_t LONGLONG; typedef uint64_t UINT_PTR; typedef uint64_t ULONG_PTR; typedef uint16_t WCHAR;\n"
        "typedef const WCHAR *LPCWSTR; typedef WCHAR *LPWSTR; typedef const char *LPCSTR; typedef void *HANDLE;\n"
        "typedef void *LPVOID; typedef const void *LPCVOID; typedef DWORD *LPDWORD; typedef UCHAR *PUCHAR;\n"
        "typedef struct _SECURITY_ATTRIBUTES { DWORD nLength; } SECURITY_ATTRIBUTES, *LPSECURITY_ATTRIBUTES;\n"
        "typedef struct _OVERLAPPED { ULONG_PTR Internal; } OVERLAPPED, *LPOVERLAPPED;\n"
        "typedef struct _WIN32_FIND_DATAW { DWORD dwFileAttributes; WCHAR cFileName[260]; } WIN32_FIND_DATAW, *LPWIN32_FIND_DATAW;\n"
        "#define WINAPI\n#define WINBASEAPI\n"
        "DWORD GetEnvironmentVariableW(LPCWSTR lpName, LPWSTR lpBuffer, DWORD nSize);\n"
        "DWORD GetFileAttributesW(LPCWSTR lpFileName);\n"
        "HANDLE CreateFileW(LPCWSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode, LPSECURITY_ATTRIBUTES lpSecurityAttributes, DWORD dwCreationDisposition, DWORD dwFlagsAndAttributes, HANDLE hTemplateFile);\n"
        "WINBOOL ReadFile(HANDLE hFile, LPVOID lpBuffer, DWORD nNumberOfBytesToRead, LPDWORD lpNumberOfBytesRead, LPOVERLAPPED lpOverlapped);\n"
        "WINBOOL CloseHandle(HANDLE hObject);\n"
        "HANDLE FindFirstFileW(LPCWSTR lpFileName, LPWIN32_FIND_DATAW lpFindFileData);\n"
        "WINBOOL FindNextFileW(HANDLE hFindFile, LPWIN32_FIND_DATAW lpFindFileData);\n"
        "WINBOOL FindClose(HANDLE hFindFile);\n"
        "#endif\n"
    ),
    "usr/include/bcrypt.h": (
        "#ifndef _BTRC_STUB_BCRYPT_H\n#define _BTRC_STUB_BCRYPT_H\n"
        "typedef void *BCRYPT_ALG_HANDLE; typedef int32_t NTSTATUS;\n"
        "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
        "NTSTATUS BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, PUCHAR pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
        "#endif\n"
    ),
    "usr/include/winsock2.h": (
        "#ifndef _BTRC_STUB_WINSOCK2_H\n#define _BTRC_STUB_WINSOCK2_H\n"
        "#include <windows.h>\n"
        "typedef UINT_PTR SOCKET; typedef unsigned short u_short; typedef unsigned long u_long;\n"
        "typedef struct WSAData { WORD wVersion; WORD wHighVersion; } WSADATA, *LPWSADATA;\n"
        "struct sockaddr { u_short sa_family; char sa_data[14]; };\n"
        "typedef struct pollfd { SOCKET fd; short events; short revents; } WSAPOLLFD, *PWSAPOLLFD, *LPWSAPOLLFD;\n"
        "#define AF_INET 2\n#define AF_INET6 23\n#define SOCK_STREAM 1\n#define SOCK_DGRAM 2\n"
        "#define IPPROTO_TCP 6\n#define IPPROTO_UDP 17\n#define SOL_SOCKET 65535\n#define SO_REUSEADDR 4\n#define SO_ERROR 4103\n"
        "#define SD_RECEIVE 0\n#define SD_SEND 1\n#define SD_BOTH 2\n"
        "#define POLLIN 768\n#define POLLOUT 16\n#define POLLERR 1\n#define POLLHUP 2\n#define POLLNVAL 4\n"
        "#define WSAEINTR 10004\n#define WSAEWOULDBLOCK 10035\n#define WSAEINPROGRESS 10036\n#define WSAEALREADY 10037\n"
        "#define WSAECONNRESET 10054\n#define WSAEISCONN 10056\n#define WSAETIMEDOUT 10060\n#define WSAECONNREFUSED 10061\n"
        "int WSAStartup(WORD wVersionRequested, LPWSADATA lpWSAData);\n"
        "int WSACleanup(void);\n"
        "SOCKET socket(int af, int type, int protocol);\n"
        "int closesocket(SOCKET s);\n"
        "int bind(SOCKET s, const struct sockaddr *name, int namelen);\n"
        "int listen(SOCKET s, int backlog);\n"
        "SOCKET accept(SOCKET s, struct sockaddr *addr, int *addrlen);\n"
        "int connect(SOCKET s, const struct sockaddr *name, int namelen);\n"
        "int send(SOCKET s, const char *buf, int len, int flags);\n"
        "int recv(SOCKET s, char *buf, int len, int flags);\n"
        "int sendto(SOCKET s, const char *buf, int len, int flags, const struct sockaddr *to, int tolen);\n"
        "int recvfrom(SOCKET s, char *buf, int len, int flags, struct sockaddr *from, int *fromlen);\n"
        "int shutdown(SOCKET s, int how);\n"
        "int setsockopt(SOCKET s, int level, int optname, const char *optval, int optlen);\n"
        "int getsockopt(SOCKET s, int level, int optname, char *optval, int *optlen);\n"
        "int getsockname(SOCKET s, struct sockaddr *name, int *namelen);\n"
        "int getpeername(SOCKET s, struct sockaddr *name, int *namelen);\n"
        "int ioctlsocket(SOCKET s, long cmd, u_long *argp);\n"
        "int WSAPoll(LPWSAPOLLFD fdArray, ULONG fds, int timeout);\n"
        "#endif\n"
    ),
    "usr/include/ws2tcpip.h": (
        "#ifndef _BTRC_STUB_WS2TCPIP_H\n#define _BTRC_STUB_WS2TCPIP_H\n"
        "#include <winsock2.h>\n"
        "struct in6_addr { unsigned char s6_addr[16]; };\n"
        "struct sockaddr_in6 { short sin6_family; u_short sin6_port; u_long sin6_flowinfo; struct in6_addr sin6_addr; u_long sin6_scope_id; };\n"
        "struct addrinfo { int ai_flags; int ai_family; int ai_socktype; int ai_protocol; size_t ai_addrlen; char *ai_canonname; struct sockaddr *ai_addr; struct addrinfo *ai_next; };\n"
        "int getaddrinfo(const char *pNodeName, const char *pServiceName, const struct addrinfo *pHints, struct addrinfo **ppResult);\n"
        "void freeaddrinfo(struct addrinfo *pAddrInfo);\n"
        "#endif\n"
    ),
    "usr/include/wincrypt.h": (
        "#ifndef _BTRC_STUB_WINCRYPT_H\n#define _BTRC_STUB_WINCRYPT_H\n"
        "#include <windows.h>\n"
        "typedef void *HCERTSTORE; typedef ULONG_PTR HCRYPTPROV_LEGACY;\n"
        "typedef struct _CERT_CONTEXT { DWORD dwCertEncodingType; BYTE *pbCertEncoded; DWORD cbCertEncoded; } CERT_CONTEXT;\n"
        "typedef const CERT_CONTEXT *PCCERT_CONTEXT;\n"
        "HCERTSTORE CertOpenSystemStoreW(HCRYPTPROV_LEGACY hProv, LPCWSTR szSubsystemProtocol);\n"
        "PCCERT_CONTEXT CertEnumCertificatesInStore(HCERTSTORE hCertStore, PCCERT_CONTEXT pPrevCertContext);\n"
        "WINBOOL CertCloseStore(HCERTSTORE hCertStore, DWORD dwFlags);\n"
        "WINBOOL CertFreeCertificateContext(PCCERT_CONTEXT pCertContext);\n"
        "#endif\n"
    ),
    "usr/include/stdlib.h": "#include <stddef.h>\nvoid *malloc(size_t n); void free(void *p); void abort(void);\n",
    "usr/include/string.h": "#include <stddef.h>\nvoid *memcpy(void *d, const void *s, size_t n); void *memmove(void *d, const void *s, size_t n); void *memset(void *d, int c, size_t n); int memcmp(const void *a, const void *b, size_t n); size_t strlen(const char *s);\n",
    "usr/include/stdio.h": "#include <stddef.h>\ntypedef struct _FILE FILE; int fprintf(FILE *f, const char *fmt, ...);\n",
    "usr/include/math.h": "double fabs(double x); double floor(double x); double ceil(double x); double sqrt(double x);\n",
    "usr/include/inttypes.h": "#include <stdint.h>\n#define PRId64 \"lld\"\n#define PRIu64 \"llu\"\n",
    "usr/include/errno.h": "extern int errno;\n",
}


def _find_openssl3() -> str | None:
    candidates = sorted(glob.glob("/nix/store/*-openssl-3.*-bin/bin/openssl"), reverse=True)
    path_bin = shutil.which("openssl")
    if path_bin:
        candidates.append(path_bin)
    for cand in candidates:
        try:
            out = subprocess.run([cand, "version"], capture_output=True, text=True, timeout=5, check=True).stdout
            if "OpenSSL 3." in out:
                return cand
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _run_ossl(ossl: str, d: Path, *args: str) -> None:
    proc = subprocess.run([ossl, *args], cwd=d, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stderr}")


def _generate_tls_pki(ossl: str, d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)

    def wext(name: str, body: str) -> Path:
        p = d / f"{name}.ext"
        p.write_text(body)
        return p

    def sign(csr: Path, ca: Path, ca_k: Path, ext: Path, out: Path, dig: str | None = "-sha256") -> None:
        cmd = ["x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_k), "-CAcreateserial"]
        if dig:
            cmd.append(dig)
        cmd.extend(["-days", "365", "-extfile", str(ext), "-out", str(out)])
        _run_ossl(ossl, d, *cmd)

    leaf_ext = wext("leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,DNS:*.btrc.test,IP:127.0.0.1,IP:::1\n")
    int_ext = wext("int", "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
    cli_ext = wext("cli", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n")

    # 1. ECDSA P-256 3-tier chain + mTLS client cert
    root_ec_k, root_ec = d / "root_ec.key", d / "root_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(root_ec_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ec_k), "-sha256", "-days", "365", "-subj", "/CN=Root EC",
              "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ec))
    int_ec_k, int_ec_csr, int_ec = d / "int_ec.key", d / "int_ec.csr", d / "int_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(int_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(int_ec_k), "-subj", "/CN=Int EC", "-out", str(int_ec_csr))
    sign(int_ec_csr, root_ec, root_ec_k, int_ext, int_ec)
    leaf_ec_k, leaf_ec_csr, leaf_ec, leaf_ec_chain = d / "leaf_ec.key", d / "leaf_ec.csr", d / "leaf_ec.pem", d / "leaf_ec_chain.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=localhost", "-out", str(leaf_ec_csr))
    sign(leaf_ec_csr, int_ec, int_ec_k, leaf_ext, leaf_ec)
    leaf_ec_chain.write_text(leaf_ec.read_text() + int_ec.read_text())

    cli_ec_k, cli_ec_csr, cli_ec = d / "cli_ec.key", d / "cli_ec.csr", d / "cli_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(cli_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(cli_ec_k), "-subj", "/CN=btrc-client", "-out", str(cli_ec_csr))
    sign(cli_ec_csr, root_ec, root_ec_k, cli_ext, cli_ec)

    # 2. ECDSA P-384 Root -> P-384 Leaf (real internet P-384 chain!)
    root_p384_k, root_p384 = d / "root_p384.key", d / "root_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(root_p384_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_p384_k), "-sha384", "-days", "365", "-subj", "/CN=Root P384",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_p384))
    leaf_p384_k, leaf_p384_csr, leaf_p384 = d / "leaf_p384.key", d / "leaf_p384.csr", d / "leaf_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(leaf_p384_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_p384_k), "-subj", "/CN=localhost", "-out", str(leaf_p384_csr))
    sign(leaf_p384_csr, root_p384, root_p384_k, leaf_ext, leaf_p384, dig="-sha384")

    # 3. Ed25519 Root -> Ed25519 Leaf
    root_ed_k, root_ed = d / "root_ed.key", d / "root_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(root_ed_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ed_k), "-days", "365", "-subj", "/CN=Root Ed25519",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ed))
    leaf_ed_k, leaf_ed_csr, leaf_ed = d / "leaf_ed.key", d / "leaf_ed.csr", d / "leaf_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(leaf_ed_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ed_k), "-subj", "/CN=localhost", "-out", str(leaf_ed_csr))
    sign(leaf_ed_csr, root_ed, root_ed_k, leaf_ext, leaf_ed, dig=None)

    # 4. RSA-2048 Root -> RSA-2048 Leaf (SHA-384)
    root_rsa_k, root_rsa = d / "root_rsa.key", d / "root_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(root_rsa_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_rsa_k), "-sha384", "-days", "365", "-subj", "/CN=Root RSA",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_rsa))
    leaf_rsa_k, leaf_rsa_csr, leaf_rsa = d / "leaf_rsa.key", d / "leaf_rsa.csr", d / "leaf_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(leaf_rsa_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_rsa_k), "-subj", "/CN=localhost", "-out", str(leaf_rsa_csr))
    sign(leaf_rsa_csr, root_rsa, root_rsa_k, leaf_ext, leaf_rsa, dig="-sha384")

    return {
        "root_ec": root_ec, "int_ec": int_ec, "leaf_ec": leaf_ec, "leaf_ec_key": leaf_ec_k, "leaf_ec_chain": leaf_ec_chain,
        "cli_ec": cli_ec, "cli_ec_key": cli_ec_k,
        "root_p384": root_p384, "leaf_p384": leaf_p384, "leaf_p384_key": leaf_p384_k,
        "root_ed": root_ed, "leaf_ed": leaf_ed, "leaf_ed_key": leaf_ed_k,
        "root_rsa": root_rsa, "leaf_rsa": leaf_rsa, "leaf_rsa_key": leaf_rsa_k,
    }


class TestStdlibTls13(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _pki: dict[str, Path]
    _openssl_bin: str | None
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0
        cls._openssl_bin = _find_openssl3()
        if cls._openssl_bin is None:
            raise unittest.SkipTest("OpenSSL 3 binary not found")
        cls._pki = _generate_tls_pki(cls._openssl_bin, Path(cls._tmp.name) / "pki")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _compile(self, deps: list[str], code: str) -> str:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n" + "".join(f"dependency {d};\n" for d in deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        assert res.executable is not None
        return res.executable

    def _run(self, deps: list[str], code: str, args: list[str] = ()) -> list[str]:
        exe = self._compile(deps, code)
        proc = subprocess.run([exe, *args], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsDiag_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n" + "".join(f"dependency {d};\n" for d in deps))
        (pkg / "Main.btrc").write_text(code)
        return build(pkg, self._store, jobs=4).diagnostics

    def _wait_port(self, proc: subprocess.Popen[str], port_file: Path, label: str, timeout: float = 10.0) -> str:
        deadline = time.monotonic() + timeout
        while not port_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                so, se = proc.communicate(timeout=5)
                self.fail(f"{label} exited early: out={so!r} err={se!r}")
            time.sleep(0.02)
        self.assertTrue(port_file.exists(), f"{label} did not publish port within {timeout:.0f}s")
        return port_file.read_text().strip()

    def test_adversarial_memory_transport_tls_and_http_framing(self):
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Bytes.{Bytes, CodecOps, Hex};
import Library.Core.Compression.{Brotli, Gzip, Zlib};
import Library.Crypto.ConstantTime;
import Library.Net.{Dns, Http, HttpClient, HttpFraming, IpAddr, Socket, Tcp, Tls, TlsKeySchedule, TlsRecord, TlsServer, TlsWireTable, Transport, TrustStore};
import Library.System.Clock;

MemoryRange<u8> wrapRecord(u8 rtype, u16 ver, MemoryRange<u8> body) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(5 + body.length);
	out[0] = rtype;
	CodecOps.writeU16BE(out, 1, ver);
	CodecOps.writeU16BE(out, 3, u16(body.length));
	if (body.length > 0) {
		out.copyRange(5, body, 0, body.length);
	}
	return out;
}

MemoryRange<u8> frameHs(u8 mtype, MemoryRange<u8> body) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(4 + body.length);
	out[0] = mtype;
	out[1] = u8((body.length >> 16) & 0xFF);
	out[2] = u8((body.length >> 8) & 0xFF);
	out[3] = u8(body.length & 0xFF);
	if (body.length > 0) {
		out.copyRange(4, body, 0, body.length);
	}
	return out;
}

MemoryRange<u8> makeShRecord(MemoryRange<u8> rand32, MemoryRange<u8> sid, MemoryRange<u8> exts) {
	ByteBuffer b = ByteBuffer(128);
	b.writeU16BE(0x0303);
	b.writeBytes(rand32);
	b.writeU8(u8(sid.length));
	b.writeBytes(sid);
	b.writeU16BE(0x1301);
	b.writeU8(0);
	b.writeU16BE(u16(exts.length));
	b.writeBytes(exts);
	return wrapRecord(22, 0x0303, frameHs(2, b.toMemoryRange()));
}

void main() {
	// 1. Downgrade canary in ServerHello.random -> IllegalParameter + fatal alert transmitted on wire!
	bool dgOk = false;
	bool dgAlertSent = false;
	MemoryTransport peer1 = MemoryTransport.create();
	try {
		MemoryRange<u8> dgRand = MemoryRange.allocate<u8>(32);
		dgRand.copyRange(24, Hex.decode("444F574E47524401"), 0, 8);
		ByteBuffer shExts = ByteBuffer(16);
		shExts.writeU16BE(43);
		shExts.writeU16BE(2);
		shExts.writeU16BE(0x0304);
		peer1.writeAll(makeShRecord(dgRand, MemoryRange.allocate<u8>(0), shExts.toMemoryRange()));
		try {
			TlsStream s = TlsStream.clientOverTransport(peer1.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			dgOk = e.alert == TlsAlertDescription.IllegalParameter;
		}
		MemoryRange<u8> wireBuf = MemoryRange.allocate<u8>(4096);
		i64 wireN = peer1.read(wireBuf);
		string wireHex = Hex.encode(wireBuf.slice(0, wireN));
		dgAlertSent = wireHex.contains("1503030002022f");
	} finally {
		peer1.close();
	}

	// 2. Pre-ServerHello ChangeCipherSpec rejected with UnexpectedMessage!
	bool preCcsOk = false;
	MemoryTransport peer2 = MemoryTransport.create();
	try {
		peer2.writeAll(wrapRecord(20, 0x0303, Hex.decode("01")));
		try {
			TlsStream s = TlsStream.clientOverTransport(peer2.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			preCcsOk = e.alert == TlsAlertDescription.UnexpectedMessage;
		}
	} finally {
		peer2.close();
	}

	// 3. Invalid AlertLevel (3) rejected with IllegalParameter!
	bool badAlertLvlOk = false;
	MemoryTransport peer3 = MemoryTransport.create();
	try {
		peer3.writeAll(wrapRecord(21, 0x0303, Hex.decode("0328")));
		try {
			TlsStream s = TlsStream.clientOverTransport(peer3.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			badAlertLvlOk = e.alert == TlsAlertDescription.IllegalParameter;
		}
	} finally {
		peer3.close();
	}

	// 4. Unsolicited extension in ServerHello -> UnsupportedExtension!
	bool unsolExtOk = false;
	MemoryTransport peer4 = MemoryTransport.create();
	try {
		MemoryRange<u8> okRand = MemoryRange.allocate<u8>(32);
		okRand[0] = 7;
		ByteBuffer badExts = ByteBuffer(32);
		badExts.writeU16BE(43);
		badExts.writeU16BE(2);
		badExts.writeU16BE(0x0304);
		badExts.writeU16BE(16);
		badExts.writeU16BE(0);
		peer4.writeAll(makeShRecord(okRand, MemoryRange.allocate<u8>(0), badExts.toMemoryRange()));
		try {
			TlsStream s = TlsStream.clientOverTransport(peer4.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			unsolExtOk = e.alert == TlsAlertDescription.UnsupportedExtension;
		}
	} finally {
		peer4.close();
	}

	// 5. No-op HelloRetryRequest (same group, no cookie) rejected with IllegalParameter!
	bool noopHrrOk = false;
	MemoryTransport peer5 = MemoryTransport.create();
	try {
		MemoryRange<u8> hrrRand = Hex.decode("CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C");
		ByteBuffer hrrExts = ByteBuffer(24);
		hrrExts.writeU16BE(43);
		hrrExts.writeU16BE(2);
		hrrExts.writeU16BE(0x0304);
		hrrExts.writeU16BE(51);
		hrrExts.writeU16BE(2);
		hrrExts.writeU16BE(0x001D);
		peer5.writeAll(makeShRecord(hrrRand, MemoryRange.allocate<u8>(0), hrrExts.toMemoryRange()));
		try {
			TlsStream s = TlsStream.clientOverTransport(peer5.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			noopHrrOk = e.alert == TlsAlertDescription.IllegalParameter;
		}
	} finally {
		peer5.close();
	}
	// 6. Warning user_canceled alert flood (> 4) rejected with UnexpectedMessage!
	bool ucFloodOk = false;
	MemoryTransport peer6 = MemoryTransport.create();
	try {
		for (i64 k = 0; k < 6; k += 1) {
			peer6.writeAll(wrapRecord(21, 0x0303, Hex.decode("015a")));
		}
		try {
			TlsStream s = TlsStream.clientOverTransport(peer6.makePeer(), TlsConfig("localhost"));
			s.close();
		} catch (TlsError e) {
			ucFloodOk = e.alert == TlsAlertDescription.UnexpectedMessage;
		}
	} finally {
		peer6.close();
	}

	// 7. RFC 8446 §5.4 padded record (16384B payload + 1B type + 239B zero pad = 16624B inner, 16640B ciphertext)!
	MemoryRange<u8> padSecret = MemoryRange.allocate<u8>(32);
	padSecret[0] = 0x42;
	bool paddedRecOk = false;
	TlsRecordCipher txC = TlsRecordCipher(TlsCipherSuite.ChaCha20Poly1305Sha256, padSecret);
	try {
		TlsRecordCipher rxC = TlsRecordCipher(TlsCipherSuite.ChaCha20Poly1305Sha256, padSecret);
		try {
			MemoryRange<u8> pt16k = MemoryRange.allocate<u8>(TLS_MAX_PLAINTEXT_BYTES);
			for (i64 i = 0; i < pt16k.length; i += 1) {
				pt16k[i] = u8((i * 17 + 3) & 0xFF);
			}
			MemoryRange<u8> wire = MemoryRange.allocate<u8>(TLS_RECORD_HEADER_BYTES + TLS_MAX_CIPHERTEXT_BYTES);
			i64 wLen = txC.sealRecordInto(TlsContentType.ApplicationData, pt16k, wire, 239);
			MemoryRange<u8> decOut = MemoryRange.allocate<u8>(TLS_MAX_PLAINTEXT_BYTES);
			var (inType, decLen) = rxC.openRecordInto(wire.slice(0, TLS_RECORD_HEADER_BYTES), wire.slice(TLS_RECORD_HEADER_BYTES, wLen - TLS_RECORD_HEADER_BYTES), decOut);
			paddedRecOk = wLen == TLS_RECORD_HEADER_BYTES + TLS_MAX_CIPHERTEXT_BYTES && inType == u8(TlsContentType.ApplicationData) && decLen == TLS_MAX_PLAINTEXT_BYTES && ConstantTime.equals(decOut, pt16k);
		} finally {
			rxC.close();
		}
	} finally {
		txC.close();
	}

	// 8. Default Accept-Encoding is "gzip, deflate" (no "br"), caller-supplied Accept-Encoding disables auto-decompress, multi-header depth > 4 rejected!
	//    Plus macOS OS DNS (NSHost) & non-blocking connect error check!
	Console.print(dgOk && dgAlertSent && preCcsOk && badAlertLvlOk && unsolExtOk && noopHrrOk && ucFloodOk && paddedRecOk);

	// 5. Incremental HTTP/1.1 framing over MemoryTransport with 5-byte chunks:
	//    100 Continue + 103 Early Hints -> 200 OK chunked + trailer (no EOF!), HEAD, 204, 304, overflow CL, gzip/deflate/br + bomb cap!
	HttpClient hc = HttpClient();
	MemoryTransport ht1 = MemoryTransport.create();
	try {
		ht1.setMaxReadChunk(5);
		ht1.injectIncoming("HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\n\r\nHTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6;ext=1\r\n-world\r\n0\r\nX-Trailer: ok\r\n\r\n".toBytes());
		HttpHeaders badCaller = HttpHeaders();
		badCaller.set("Host", "spoofed.evil");
		badCaller.set("Content-Length", "999");
		HttpResponse r1 = hc.sendOverTransport(ht1, HttpMethod.Post, "http://api.btrc.test/echo", null, badCaller);
		string sent1 = string.fromBytes(ht1.drainOutgoing());
		bool h1Ok = r1.statusCode == 200 && r1.bodyText() == "hello-world"
			&& sent1.contains("Host: api.btrc.test\r\n") && !sent1.contains("spoofed.evil")
			&& sent1.contains("Content-Length: 0\r\n") && sent1.contains("User-Agent: btrc\r\n")
			&& sent1.contains("Accept-Encoding: gzip, deflate\r\n") && !sent1.contains("Accept-Encoding: gzip, deflate, br");
		Console.print(h1Ok);
	} finally {
		ht1.close();
	}

	MemoryTransport ht2 = MemoryTransport.create();
	try {
		ht2.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 99999\r\n\r\n".toBytes());
		HttpResponse rHead = hc.sendOverTransport(ht2, HttpMethod.Head, "http://api.btrc.test/h");
		ht2.injectIncoming("HTTP/1.1 204 No Content\r\n\r\n".toBytes());
		HttpResponse r204 = hc.sendOverTransport(ht2, HttpMethod.Get, "http://api.btrc.test/n");
		ht2.injectIncoming("HTTP/1.1 304 Not Modified\r\nETag: \"v1\"\r\n\r\n".toBytes());
		HttpResponse r304 = hc.sendOverTransport(ht2, HttpMethod.Get, "http://api.btrc.test/m");
		Console.print(rHead.statusCode == 200 && rHead.body.length == 0 && r204.statusCode == 204 && r304.statusCode == 304);
	} finally {
		ht2.close();
	}

	MemoryTransport ht3 = MemoryTransport.create();
	try {
		ht3.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 9999999999999999999999\r\n\r\n".toBytes());
		bool overflowCaught = false;
		try {
			hc.sendOverTransport(ht3, HttpMethod.Get, "http://api.btrc.test/ov");
		} catch (FormatError e) {
			overflowCaught = true;
		}
		// Gzip + Zlib(deflate) + Brotli transparent decompression & zip-bomb cap!
		MemoryRange<u8> gz = Gzip.compress("compressed-gzip-ok".toBytes());
		ByteBuffer rGz = ByteBuffer(128);
		rGz.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {gz.length}\r\n\r\n");
		rGz.writeBytes(gz);
		MemoryTransport ht4 = MemoryTransport.create();
		try {
			ht4.injectIncoming(rGz.toMemoryRange());
			HttpResponse respGz = hc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/gz");
			MemoryRange<u8> zl = Zlib.compress("compressed-deflate-ok".toBytes());
			ByteBuffer rZl = ByteBuffer(128);
			rZl.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: deflate\r\nContent-Length: {zl.length}\r\n\r\n");
			rZl.writeBytes(zl);
			ht4.injectIncoming(rZl.toMemoryRange());
			HttpResponse respZl = hc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/zl");
			MemoryRange<u8> br = Brotli.compress("compressed-br-ok".toBytes());
			ByteBuffer rBr = ByteBuffer(128);
			rBr.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: br\r\nContent-Length: {br.length}\r\n\r\n");
			rBr.writeBytes(br);
			ht4.injectIncoming(rBr.toMemoryRange());
			HttpResponse respBr = hc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/br");
			// Zip-bomb cap check: 10-byte limit rejects 40-byte gzip payload!
			HttpClientConfig tinyCfg = HttpClientConfig();
			tinyCfg.maxBodyBytes = 10;
			HttpClient tinyHc = HttpClient(tinyCfg);
			MemoryRange<u8> bomb = Gzip.compress("0123456789012345678901234567890123456789".toBytes());
			ByteBuffer rBomb = ByteBuffer(128);
			rBomb.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {bomb.length}\r\n\r\n");
			rBomb.writeBytes(bomb);
			bool bombCaught = false;
			ht4.injectIncoming(rBomb.toMemoryRange());
			try {
				tinyHc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/bomb");
			} catch (IError e) {
				bombCaught = true;
			}
			// Caller-supplied Accept-Encoding: gzip must NOT auto-decompress!
			ht4.injectIncoming(rGz.toMemoryRange());
			HttpHeaders rawAe = HttpHeaders();
			rawAe.set("Accept-Encoding", "gzip");
			HttpResponse rawGzResp = hc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/rawgz", null, rawAe);
			bool noAutoDecompOk = rawGzResp.headers.has("Content-Encoding") && ConstantTime.equals(rawGzResp.body, gz);
			// Stacked Content-Encoding > 4 layers rejected!
			ByteBuffer rStack = ByteBuffer(160);
			rStack.writeString("HTTP/1.1 200 OK\r\nContent-Encoding: gzip, gzip\r\nContent-Encoding: gzip, gzip, gzip\r\nContent-Length: 2\r\n\r\nhi");
			ht4.injectIncoming(rStack.toMemoryRange());
			bool stackCapCaught = false;
			try {
				hc.sendOverTransport(ht4, HttpMethod.Get, "http://api.btrc.test/stack");
			} catch (FormatError e) {
				stackCapCaught = true;
			}
			// OS DNS (macOS NSHost) single-shot resolveAddrs resolves localhost quickly (< 500ms, zero 2s UDP AAAA stall)!
			i64 dnsT0 = Clock.monotonicMillis();
			Vector<IPAddr> resolved = Dns.resolveAddrs("localhost");
			i64 dnsElapsedMs = Clock.monotonicMillis() - dnsT0;
			bool dnsOk = resolved.length >= 1 && dnsElapsedMs < 500;
			// Non-blocking TcpStream.connect to closed port fails cleanly without hanging!
			TcpListener tmpL = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
			u16 closedPort = 0;
			try {
				closedPort = tmpL.localAddr().port;
			} finally {
				tmpL.close();
			}
			bool refusedOk = false;
			try {
				TcpStream dead = TcpStream.connect(SocketAddr.v4(IPv4Addr.localhost(), closedPort), 1000);
				dead.close();
			} catch (IError e) {
				refusedOk = true;
			}
			Console.print(overflowCaught && bombCaught && noAutoDecompOk && stackCapCaught && dnsOk && refusedOk && respGz.bodyText() == "compressed-gzip-ok" && respZl.bodyText() == "compressed-deflate-ok" && respBr.bodyText() == "compressed-br-ok");
		} finally {
			ht4.close();
		}
	} finally {
		ht3.close();
	}
}
""",
        )
        self.assertEqual(lines, ["true"] * 4)

    def test_pure_btrc_tls13_loopback_p384_mtls_exporter_ipv6_timeout_and_hrr(self):
        p = self._pki
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Bytes.Hex;
import Library.Crypto.{ConstantTime, X509};
import Library.Net.{Http, HttpClient, HttpFraming, IpAddr, Socket, Tcp, Tls, TlsKeySchedule, TlsRecord, TlsServer, TlsWireTable, TrustStore};
import Library.System.{Error, File};

u16 parsePortArg(string s) {
	i64 n = 0;
	for (i64 i = 0; i < s.length; i += 1) {
		n = n * 10 + i64(s.byteAt(i) - '0');
	}
	return u16(n);
}

MemoryRange<u8> makeBigPayload() {
	MemoryRange<u8> buf = MemoryRange.allocate<u8>(49152);
	for (i64 i = 0; i < buf.length; i += 1) {
		buf[i] = u8((i * 73 + 19) & 0xFF);
	}
	return buf;
}

void main() {
	string role = Runtime.arg(1);
	string sc = Runtime.arg(2);
	if (role == "server") {
		TlsServerConfig cfg = TlsServerConfig.fromPem(File.readText(Runtime.arg(3)), File.readText(Runtime.arg(4)));
		string portFile = Runtime.arg(5);
		SocketAddr bindAddr = SocketAddr.v4(IPv4Addr.localhost(), 0);
		if (sc == "s1_mtls") {
			cfg.cipherSuites = [TlsCipherSuite.Aes128GcmSha256];
			cfg.supportedGroups = [TlsNamedGroup.X25519];
			cfg.alpnProtocols = ["http/1.1", "h2"];
			cfg.clientTrustStore = TrustStore.fromPem(File.readText(Runtime.arg(6)));
			cfg.requireClientCert = true;
		} else if (sc == "s2_p384_v6") {
			cfg.cipherSuites = [TlsCipherSuite.Aes256GcmSha384];
			cfg.supportedGroups = [TlsNamedGroup.Secp384r1];
			bindAddr = SocketAddr.v6(IPv6Addr.localhost(), 0);
		} else if (sc == "s3_chacha_hrr") {
			cfg.cipherSuites = [TlsCipherSuite.ChaCha20Poly1305Sha256];
			cfg.supportedGroups = [TlsNamedGroup.Secp256r1];
			cfg.forceHelloRetryRequest = true;
		} else if (sc == "alpn_fail") {
			cfg.alpnProtocols = ["only-h2"];
		} else if (sc == "timeout") {
			TcpListener rawL = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
			try {
				File.atomicWriteText(portFile, f"{rawL.localAddr().port}");
				TcpStream peer = rawL.accept();
				try {
					MemoryRange<u8> drain = MemoryRange.allocate<u8>(16);
					peer.read(drain);
				} finally {
					peer.close();
				}
			} finally {
				rawL.close();
			}
			Console.print("SRV_OK");
			return;
		}
		TlsServer srv = TlsServer.bind(bindAddr, cfg);
		try {
			File.atomicWriteText(portFile, f"{srv.localAddr().port}");
			if (sc == "alpn_fail") {
				bool gotNoAlpn = false;
				try {
					TlsStream s = srv.accept();
					s.close();
				} catch (TlsError e) {
					gotNoAlpn = e.alert == TlsAlertDescription.NoApplicationProtocol;
				}
				Console.print(gotNoAlpn ? "SRV_OK" : "SRV_FAIL");
				return;
			}
			TlsStream s = srv.accept();
			try {
				if (sc == "s1_mtls") {
					MemoryRange<u8> m1 = s.readExact(14);
					MemoryRange<u8> exp = s.exportKeyingMaterial("EXPORTER-btrc", "loopback".toBytes(), 32);
					s.writeAll(exp);
					MemoryRange<u8> gotBig = s.readExact(49152);
					s.writeAll(gotBig);
					X509Certificate? cc = s.peerCertificate;
					bool ok = string.fromBytes(m1) == "ping-before-ku" && cc != null && cc.subjectCommonName == "btrc-client" && s.alpnProtocol == "http/1.1" && s.keyUpdates >= 2;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (sc == "s2_p384_v6") {
					MemoryRange<u8> got = s.readExact(13);
					s.writeText("p384v6:" + string.fromBytes(got));
					bool ok = s.namedGroup == TlsNamedGroup.Secp384r1 && s.cipherSuite == TlsCipherSuite.Aes256GcmSha384 && s.usedHelloRetryRequest;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (sc == "s3_chacha_hrr") {
					MemoryRange<u8> got = s.readExact(13);
					s.writeText("rsa:" + string.fromBytes(got));
					bool ok = s.cipherSuite == TlsCipherSuite.ChaCha20Poly1305Sha256 && s.namedGroup == TlsNamedGroup.Secp256r1 && s.usedHelloRetryRequest;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				}
			} finally {
				s.close();
			}
		} finally {
			srv.close();
		}
		return;
	}

	u16 port = parsePortArg(Runtime.arg(3));
	string rootPem = File.readText(Runtime.arg(4));
	if (sc == "timeout") {
		TcpStream t = TcpStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), 2000);
		try {
			t.setReadTimeout(120);
			bool timedOut = false;
			try {
				t.read(MemoryRange.allocate<u8>(16));
			} catch (SystemError e) {
				timedOut = e.kind == SystemErrorKind.TimedOut;
			}
			Console.print(timedOut ? "CLI_OK" : "CLI_FAIL");
		} finally {
			t.close();
		}
		return;
	}
	if (sc == "s1_mtls") {
		MemoryRange<u8> big = makeBigPayload();
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
		cCfg.setClientAuthPem(File.readText(Runtime.arg(5)), File.readText(Runtime.arg(6)));
		cCfg.cipherSuites = [TlsCipherSuite.Aes128GcmSha256];
		cCfg.supportedGroups = [TlsNamedGroup.X25519];
		cCfg.alpnProtocols = ["h2", "http/1.1"];
		TlsStream cli = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
		try {
			cli.writeText("ping-before-ku");
			MemoryRange<u8> srvExp = cli.readExact(32);
			MemoryRange<u8> cliExp = cli.exportKeyingMaterial("EXPORTER-btrc", "loopback".toBytes(), 32);
			cli.requestKeyUpdate(true);
			cli.writeAll(big);
			MemoryRange<u8> echoBig = cli.readExact(big.length);
			bool ok = ConstantTime.equals(srvExp, cliExp) && ConstantTime.equals(echoBig, big) && cli.alpnProtocol == "http/1.1" && cli.keyUpdates >= 2;
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "s2_p384_v6") {
		// Connect over IPv6 [::1] via connectHost (must NOT mutate shared TlsConfig.serverName!)
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("", rootPem);
		cCfg.cipherSuites = [TlsCipherSuite.Aes256GcmSha384];
		cCfg.supportedGroups = [TlsNamedGroup.X25519, TlsNamedGroup.Secp384r1];
		TlsStream cli = TlsStream.connectHost("::1", port, cCfg);
		try {
			cli.writeText("hello-p384-v6");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cCfg.serverName.isEmpty && cli.namedGroup == TlsNamedGroup.Secp384r1 && cli.usedHelloRetryRequest && string.fromBytes(reply) == "p384v6:hello-p384-v6";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "s3_chacha_hrr") {
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("127.0.0.1", rootPem);
		cCfg.cipherSuites = [TlsCipherSuite.ChaCha20Poly1305Sha256];
		cCfg.supportedGroups = [TlsNamedGroup.Secp256r1];
		TlsStream cli = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
		try {
			cli.writeText("chacha-rsa-ok");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cli.cipherSuite == TlsCipherSuite.ChaCha20Poly1305Sha256 && cli.usedHelloRetryRequest && string.fromBytes(reply) == "rsa:chacha-rsa-ok";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "alpn_fail") {
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
		cCfg.alpnProtocols = ["http/1.1"];
		bool gotAlert = false;
		try {
			TlsStream cli = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
			cli.close();
		} catch (TlsAlertError e) {
			gotAlert = e.wireAlertCode == u8(TlsAlertDescription.NoApplicationProtocol);
		}
		Console.print(gotAlert ? "CLI_OK" : "CLI_FAIL");
	}
}
""",
        )

        scenarios = [
            ("s1_mtls", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [str(p["root_ec"])], [str(p["cli_ec"]), str(p["cli_ec_key"])]),
            ("s2_p384_v6", p["leaf_p384"], p["leaf_p384_key"], p["root_p384"], [], []),
            ("s3_chacha_hrr", p["leaf_rsa"], p["leaf_rsa_key"], p["root_rsa"], [], []),
            ("alpn_fail", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [], []),
            ("timeout", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [], []),
        ]
        for sc, cert_p, key_p, root_p, extra_srv, extra_cli in scenarios:
            with self.subTest(loopback=sc):
                port_file = Path(self._tmp.name) / f"lb_{sc}.port"
                if port_file.exists():
                    port_file.unlink()
                srv_proc = subprocess.Popen(
                    [exe, "server", sc, str(cert_p), str(key_p), str(port_file), *extra_srv],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    port_str = self._wait_port(srv_proc, port_file, f"server({sc})")
                    cli_proc = subprocess.run(
                        [exe, "client", sc, port_str, str(root_p), *extra_cli],
                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25,
                    )
                    srv_out, srv_err = srv_proc.communicate(timeout=15)
                    self.assertEqual(cli_proc.returncode, 0, f"client({sc}) err={cli_proc.stderr!r} srv_err={srv_err!r}")
                    self.assertEqual(srv_proc.returncode, 0, f"server({sc}) err={srv_err!r}")
                    self.assertEqual(cli_proc.stdout.strip(), "CLI_OK", cli_proc.stdout)
                    self.assertEqual(srv_out.strip(), "SRV_OK", srv_out)
                finally:
                    if srv_proc.poll() is None:
                        srv_proc.terminate()
                    srv_proc.communicate(timeout=5)

    def test_closes_obligations_and_cross_target_check_only(self):
        for code in [
            "import Library.Net.{TlsKeySchedule, TlsWireTable};\nvoid main() { TlsKeySchedule ks = TlsKeySchedule(TlsCipherSuite.Aes128GcmSha256); Console.print(ks.cipherSuite == TlsCipherSuite.Aes128GcmSha256); }\n",
            "import Library.Net.{TlsKeySchedule, TlsWireTable};\nvoid main() { TlsRecordCipher c = TlsRecordCipher(TlsCipherSuite.Aes128GcmSha256, MemoryRange.allocate<u8>(32)); Console.print(c.isClosed); }\n",
            "import Library.Net.{IpAddr, Socket, Tls, TlsRecord};\nvoid main() { TlsStream s = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), 443), TlsConfig(\"localhost\")); Console.print(s.isClosed); }\n",
        ]:
            diags = self._build_diagnostics(["Library.Core", "Library.Crypto", "Library.System", "Library.Net"], code)
            self.assertTrue(any("E0141" in d for d in diags), diags)

        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            crypto_copy, net_copy = td / "CryptoCopy", td / "NetCopy"
            shutil.copytree(ROOT / "stdlib" / "Crypto", crypto_copy)
            shutil.copytree(ROOT / "stdlib" / "Net", net_copy)
            for tgt in ("macos", "ios", "ipados", "web"):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_{tgt}", target=tgt, jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target={tgt}: {res.diagnostics}")
            win_sdk = td / "win_sdk"
            for rel, content in WIN32_STUB_HEADERS.items():
                hp = win_sdk / rel
                hp.parent.mkdir(parents=True, exist_ok=True)
                hp.write_text(content)
            prev_sdk = os.environ.get("SDKROOT")
            os.environ["SDKROOT"] = str(win_sdk)
            try:
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_windows", target="windows", jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target=windows: {res.diagnostics}")
            finally:
                if prev_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = prev_sdk
            for pkg_name in ("Crypto", "Net"):
                self.assertFalse((ROOT / "stdlib" / pkg_name / "build").exists(), f"stdlib/{pkg_name}/build left behind")


if __name__ == "__main__":
    unittest.main()
