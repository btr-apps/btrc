"""What the documentation says allocates nothing is counted, for many lengths, and what it says is wiped is looked for in a program's memory.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_memory
"""

from __future__ import annotations

import contextlib
import hmac
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import unittest
from collections.abc import Iterator, Mapping
from pathlib import Path
from unittest import mock

import manifests
import real_headers
import shared_tools
from shared_tools import without_sanitizer
from test_crypto_stack import compiler as with_options
from test_net_limits import KILL_AFTER, LimitsTestCase, peer
from test_stdlib_tls import _find_openssl3


# Does what the first argument says, says that it is ready, and stays until its input ends, so that its memory can be read.
SECRETS = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Crypto.{Ed25519Keys, X509Key};
import Library.Net.{ChannelStream, IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSServer, TLSWireTable};
import Library.System.{File, Terminal};

void stay() {
	string mark = f"this program was asked to {Runtime.arg(1)}";
	Stdio.writeStdout("ready\\n");
	Stdio.readStdin(1);
	Console.print(mark);
}

MemoryRange<u8> readFile(string path) {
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
	return text;
}

/// Reads the private key in `path` as the documentation says, and wipes the text.
X509PrivateKey readKey(string path) {
	MemoryRange<u8> text = readFile(path);
	X509PrivateKey key = X509PrivateKey.parsePEM(text);
	text.wipe();
	return key;
}

/// Keeps the key in `path` until the input ends.
void holdKey(string path) {
	X509PrivateKey key = readKey(path);
	stay();
	Console.print(f"{u8(key.kind)}");
}

/// Reads the key in `path`, signs with it if `signs`, and lets go of it.
void useKey(string path, bool signs) {
	X509PrivateKey key = readKey(path);
	if (!signs) {
		return;
	}
	X509SignatureAlgorithm algorithm = X509SignatureAlgorithm.Ed25519;
	if (key.kind == X509PublicKeyKind.RSA) {
		algorithm = X509SignatureAlgorithm.RsaPssSha256;
	} else if (key.kind == X509PublicKeyKind.P256) {
		algorithm = X509SignatureAlgorithm.EcdsaSha256;
	} else if (key.kind == X509PublicKeyKind.P384) {
		algorithm = X509SignatureAlgorithm.EcdsaSha384;
	}
	key.sign(algorithm, "message".toBytes());
}

/// Gets `length` bytes over TLS, sends them back and wipes them. Then it stays, with the connection open or closed.
void echo(string step, bool isServer, i64 length) {
	SocketAddr peer = SocketAddr.v4(IPv4Addr.localhost(), u16(Runtime.arg(3).parseI64() || 0));
	Vector<TLSCipherSuite> suites = Vector<TLSCipherSuite>();
	for suite in [TLSCipherSuite.Aes128GcmSha256, TLSCipherSuite.Aes256GcmSha384, TLSCipherSuite.ChaCha20Poly1305Sha256] {
		if (u16(suite) == u16(Runtime.arg(4).parseI64() || 0)) {
			suites.push(suite);
		}
	}
	TLSStream stream = isServer ? serve(peer, suites) : call(peer, suites);
	try {
		MemoryRange<u8> text = MemoryRange.allocate<u8>(length);
		i64 filled = 0;
		while (filled < length) {
			filled += stream.read(text.sliceFrom(filled));
		}
		stream.writeAll(text);
		if (step != "left") {
			text.wipe();
		}
		if (step == "renewed") {
			stream.requestKeyUpdate();
			stream.writeText("!");
			stream.read(MemoryRange.allocate<u8>(1));
		}
		if (step != "closed" && step != "left") {
			stay();
		}
	} finally {
		stream.close();
	}
	stay();
}

TLSStream call(SocketAddr peer, Vector<TLSCipherSuite> suites) {
	TLSConfig config = TLSConfig("localhost");
	config.verifyCertificates = false;
	config.cipherSuites = suites;
	return TLSStream.clientOverTransport(TCPStream.connect(peer), config, "localhost");
}

TLSStream serve(SocketAddr peer, Vector<TLSCipherSuite> suites) {
	TLSServerConfig config = TLSServerConfig.fromPEMFiles(Runtime.arg(6), Runtime.arg(7));
	config.cipherSuites = suites;
	return TLSStream.serverOverTransport(TCPStream.connect(peer), config);
}

/// The key of the other side. It's no secret.
Ed25519SigningKey otherKey() {
	MemoryRange<u8> seed = MemoryRange.allocate<u8>(32);
	seed.fill(7);
	return Ed25519SigningKey.fromSeed(seed);
}

/// The other side of a channel, for a caller with the key `expected`.
ChannelStream answer(TCPListener listener, const MemoryRange<u8> expected) {
	TrustedKeys known = TrustedKeys();
	known.add("the caller", Ed25519PublicKey(expected));
	TCPStream? accepted = listener.accept();
	if (accepted == null) {
		throw StateError("nobody has called");
	}
	return ChannelStream.server(accepted, otherKey(), known);
}

/// Sends the last 32 bytes of the file in `path` over a channel, with a key made of the first 32, and says how many bytes have come back.
i64 speak(SocketAddr address, string path) {
	MemoryRange<u8> secrets = readFile(path);
	TrustedKeys known = TrustedKeys();
	known.add("the other", otherKey().publicKey());
	ChannelStream channel = ChannelStream.client(TCPStream.connect(address), Ed25519SigningKey.fromSeed(secrets.subrange(0, 32)), known);
	try {
		channel.send(secrets.subrange(32, 32));
		secrets.wipe();
		MemoryRange<u8> back = channel.receive() || MemoryRange.allocate<u8>(0);
		back.wipe();
		return back.length;
	} finally {
		channel.close();
	}
}

/// Both sides of a channel. With `keeps` it stays before the key and the message are wiped.
void talk(string path, bool keeps) {
	MemoryRange<u8> secrets = readFile(path);
	Ed25519SigningKey caller = Ed25519SigningKey.fromSeed(secrets.subrange(0, 32));
	secrets.wipe();
	TCPListener listener = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		SocketAddr address = listener.localAddr();
		Task<i64> calling = spawn(() => speak(address, path));
		ChannelStream channel = answer(listener, caller.publicKey().bytes());
		try {
			MemoryRange<u8> message = channel.receive() || MemoryRange.allocate<u8>(0);
			channel.send(message);
			if (calling.join() != 32) {
				throw StateError("the message hasn't come back");
			}
			if (keeps) {
				stay();
				Console.print(caller.publicKey().toHex());
			}
			message.wipe();
		} finally {
			channel.close();
		}
	} finally {
		listener.close();
	}
}

void main() {
	string step = Runtime.arg(1);
	if (step == "talk" || step == "keep talking") {
		talk(Runtime.arg(2), step == "keep talking");
		stay();
	} else if (step == "hold") {
		holdKey(Runtime.arg(2));
	} else if (step == "leave") {
		readFile(Runtime.arg(2));
		stay();
	} else if (step == "drop" || step == "use") {
		useKey(Runtime.arg(2), step == "use");
		stay();
	} else {
		echo(step, Runtime.arg(2) == "server", Runtime.arg(5).parseI64() || 0);
	}
}
"""


# Makes a key, uses it, and wipes it or lets go of it as the first argument says. Then it says that it is ready and stays until its input ends.
FREED = """import Library.Core.Memory.Runtime;
import Library.Crypto.Poly1305;
import Library.System.Terminal;

/// The same bytes as `freed_key` in the test. The program doesn't have them before it makes them.
u8 keyByte(i64 seed, i64 at) {
	return u8((seed * 97 + at * at * 31 + at * 7) & 0xff);
}

MemoryRange<u8> made(i64 seed) {
	MemoryRange<u8> key = MemoryRange.allocate<u8>(32);
	for (i64 at = 0; at < key.length; at += 1) {
		key[at] = keyByte(seed, at);
	}
	return key;
}

u64 sum(MemoryRange<u8> bytes) {
	u64 total = 0;
	for value in bytes {
		total = total * 31 + u64(value);
	}
	return total;
}

void stay(u64 total) {
	string mark = f"this program was asked to {Runtime.arg(1)}";
	Console.printError(f"ready {total}");
	Stdio.readStdin(1);
	Console.printError(mark);
}

u64 variable(i64 seed) {
	u8[32] key = [0; 32];
	for (i64 at = 0; at < 32; at += 1) {
		key[at] = keyByte(seed, at);
	}
	u64 total = sum(@memoryRange(key));
	@memoryRange(key).wipe();
	return total;
}

u64 range(i64 seed, bool wipes) {
	MemoryRange<u8> key = made(seed);
	u64 total = sum(key);
	if (wipes) {
		key.wipe();
	}
	return total;
}

/// Stays while the program still has the key's memory.
void hold(i64 seed, bool wipes) {
	MemoryRange<u8> key = made(seed);
	u64 total = sum(key);
	if (wipes) {
		key.wipe();
	}
	stay(total);
}

/// An object that has the key inside it, and wipes itself when it ends.
Poly1305 authenticator(i64 seed) {
	MemoryRange<u8> key = made(seed);
	Poly1305 mac = Poly1305(key);
	mac.update(key.subrange(0, 5));
	key.wipe();
	return mac;
}

void main() {
	string how = Runtime.arg(1);
	i64 seed = Runtime.arg(2).parseI64() || 0;
	u64 total = 0;
	if (how == "held" || how == "held and wiped") {
		hold(seed, how == "held and wiped");
		return;
	}
	if (how == "living object") {
		Poly1305 living = authenticator(seed);
		stay(0);
		living.wipe();
		return;
	}
	if (how == "object") {
		authenticator(seed);
	} else if (how == "variable") {
		total = variable(seed);
	} else {
		total = range(seed, how == "range");
	}
	stay(total);
}
"""


def freed_key(seed: int) -> bytes:
    return bytes((seed * 97 + at * at * 31 + at * 7) & 0xff for at in range(32))


@contextlib.contextmanager
def memory(command: list[object], stream: str) -> Iterator[bytes]:
    """What a program has in its memory when it says on `stream` that it is ready. What isn't in there says something only if the memory
    was read, so the program holds a mark that has to be."""
    child = subprocess.Popen([*map(str, command)], stdin=subprocess.PIPE, **{stream: subprocess.PIPE})
    try:
        said = getattr(child, stream).readline()
        if not said.startswith(b"ready"):
            raise AssertionError(said)
        held = shared_tools.memory_of(child)
        if f"this program was asked to {command[1]}".encode() not in held:
            raise AssertionError(f"{len(held)} bytes were read, and they aren't the program's memory")
        yield held
    finally:
        child.kill()
        child.wait()
        getattr(child, stream).close()
        child.stdin.close()  # on another device the program goes on when this one is killed, which only started it there


def expand(secret: bytes, label: str, length: int) -> bytes:
    """HKDF-Expand-Label of RFC 8446 section 7.1 without a context, for up to one hash."""
    name = b"tls13 " + label.encode()
    info = length.to_bytes(2, "big") + bytes([len(name)]) + name + b"\0\1"
    return hmac.new(secret, info, "sha384" if len(secret) == 48 else "sha256").digest()[:length]


def parts(secrets: Mapping[str, bytes]) -> dict[str, bytes]:
    """Pieces of each secret in either order of its bytes. A copy of 24 bytes or more has one of them, wherever it starts."""
    return {f"{name} {order} {at}": value[at:at + 16] for name, secret in secrets.items()
            for order, value in (("forwards", secret), ("backwards", secret[::-1])) for at in range(0, len(secret) - 15, 8)}


@unittest.skipUnless(sys.platform == "linux", "reads another process's memory through /proc")
class TestNoCompilerRemovesAWipe(LimitsTestCase):
    """A C compiler may leave out a write to memory that nothing reads before it is freed, so a key that was overwritten with zeros can
    still be there. The keys that nobody wipes show that the search finds them. An allocator may overwrite what it
    gets back, so a wiped key is looked for before that as well."""

    def test_a_wiped_key_is_gone(self) -> None:
        for compiler, options in (("gcc", "-O2"), ("gcc", "-O3"), ("gcc", "-O3 -flto"), ("clang", "-O2"), ("clang", "-O3")):
            with self.subTest(compiler=compiler, options=options):
                found = real_headers.c_compiler(compiler)
                if found is None:
                    raise real_headers.missing(self.id(), compiler)
                name = re.sub(r"\W", "", f"Freed{compiler}{options}")
                with mock.patch.dict(os.environ, with_options(self.tmp, found, options)):
                    program = self.build(name, FREED, profile="release")
                key = freed_key(5)
                # Poly1305 keeps the second half of its key as four words of 32 bits in numbers of 64.
                forms = {at: key[at:at + 8] for at in range(0, 32, 8)} | {f"word {at}": key[at:at + 4] + bytes(4) + key[at + 4:at + 8] for at in (16, 24)}
                left = {}
                for how in ("held", "held and wiped", "kept", "range", "variable", "living object", "object"):
                    with memory([program, how, 5], "stderr") as held:
                        left[how] = [form for form, part in forms.items() if part in held]
                if manifests.here() != "linux":  # other allocators overwrite some of what they get back
                    left["kept"] = [0, 8, 16, 24]
                self.assertEqual(left, {"held": [0, 8, 16, 24], "held and wiped": [], "kept": [0, 8, 16, 24], "range": [], "variable": [],
                                        "living object": ["word 16", "word 24"], "object": []})


@unittest.skipUnless(sys.platform == "linux", "reads another process's memory through /proc")
class TestSecretsAreWiped(LimitsTestCase):
    """The program gives no memory back, so what it has let go of is there as it left it. A key's text and a message that it doesn't wipe
    show that the search finds them."""

    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        without_sanitizer("it takes terabytes of addresses, too many to read them all")
        super().setUpClass()
        cls.openssl = _find_openssl3()
        if cls.openssl is None:
            raise unittest.SkipTest("needs OpenSSL 3 to make keys")
        with shared_tools.nothing_given_back(cls.tmp):
            cls.program = cls.build("Secrets", SECRETS)

    def ossl(self, *arguments: object) -> str:
        return subprocess.run([self.openssl, *map(str, arguments)], check=True, capture_output=True, text=True, timeout=60).stdout

    def ready(self, *arguments: object) -> contextlib.AbstractContextManager[bytes]:
        return memory([self.program, *arguments], "stdout")

    def assert_gone(self, wanted: Mapping[str, bytes], held: bytes, step: str) -> None:
        self.assertEqual([what for what, part in wanted.items() if part in held], [], step)

    def lines(self, file: Path) -> dict[str, bytes]:
        """Pieces of the text of the private key in `file`."""
        return {f"text {line} {at}": body[at:at + 24].encode() for line, body in enumerate(file.read_text().split("\n")[1:-2]) for at in range(0, len(body) - 23, 8)}

    def test_a_private_key_leaves_nothing(self) -> None:
        for name, *options in (
            ("ec256", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"), ("ec384", "EC", "-pkeyopt", "ec_paramgen_curve:P-384"), ("ed25519", "ED25519"),
            ("rsa2048", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"), ("rsa3072", "RSA", "-pkeyopt", "rsa_keygen_bits:3072"),
        ):
            pkcs8, own = self.tmp / f"{name}.key", self.tmp / f"{name}.own.key"
            self.ossl("genpkey", "-algorithm", *options, "-out", pkcs8)
            files = [pkcs8]
            if name != "ed25519":  # the others have an older form as well, "EC PRIVATE KEY" or "RSA PRIVATE KEY"
                self.ossl("pkey", "-in", pkcs8, "-traditional", "-out", own)
                files.append(own)
            fields = re.findall(r"^(priv|privateExponent|prime1|prime2|exponent1|exponent2|coefficient):\n((?: +[0-9a-f:]+\n)+)",
                                self.ossl("pkey", "-in", pkcs8, "-noout", "-text"), re.M)
            self.assertEqual(len(fields), 6 if "rsa" in name else 1)
            secret = parts({field: bytes.fromhex(re.sub(r"[\s:]", "", digits)).lstrip(b"\0") for field, digits in fields})
            for file in files:
                text = self.lines(file)
                with self.subTest(file.name):
                    with self.ready("leave", file) as held:
                        self.assertEqual([what for what, part in text.items() if part not in held], [])
                    with self.ready("hold", file) as held:
                        self.assertTrue(any(part in held for part in secret.values()))
                        self.assert_gone(text, held, "hold")
                    for step in ("drop", "use"):
                        with self.ready(step, file) as held:
                            self.assert_gone({**text, **secret}, held, step)

    def session(self, step: str, role: str, suite: int, length: int) -> tuple[bytes, dict[str, bytes], bytes]:
        """The program's memory after an exchange with Python's OpenSSL, the secrets that OpenSSL had for it, and the text that went over."""
        certificate, key = self.certificate()
        log = self.tmp / "secrets.log"
        log.unlink(missing_ok=True)
        text = random.Random(length).randbytes(length)

        def exchange(conn: socket.socket, done: threading.Event) -> None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if role == "client" else ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_3
            context.keylog_filename = str(log)
            if role == "client":
                context.load_cert_chain(certificate, key)
            else:
                context.load_verify_locations(certificate)
            with context.wrap_socket(conn, server_side=role == "client", server_hostname=None if role == "client" else "localhost") as secured:
                secured.sendall(text)
                back = b""
                while len(back) < length:
                    back += secured.recv(65536)
                if step == "renewed":
                    secured.sendall(secured.recv(1))
                done.wait(KILL_AFTER)
        with peer(exchange) as port, self.ready(step, role, port, suite, length, certificate, key) as held:
            pass
        secrets = {name: bytes.fromhex(secret) for name, _, secret in (line.split() for line in log.read_text().splitlines() if line[0] != "#")}
        for name, secret in list(secrets.items()):
            if "TRAFFIC" in name and not name.endswith("_N"):
                secrets[f"{name} key"] = expand(secret, "key", 16 if suite == 0x1301 else 32)
                if name.endswith("_0"):
                    secrets[f"{name} next"] = after = expand(secret, "traffic upd", len(secret))
                    self.assertEqual(secrets.pop(f"{name[:-1]}N", after), after)
        self.assertEqual(len(secrets), 11)  # five from the log, a key for each but the exporter's, and what comes next for two
        return held, secrets, text

    def test_a_channel_leaves_nothing(self) -> None:
        file = self.tmp / "channel"
        file.write_bytes(random.SystemRandom().randbytes(64))
        wanted = parts({"seed": file.read_bytes()[:32], "message": file.read_bytes()[32:]})
        with self.ready("keep talking", file) as held:
            self.assertEqual([what for what in ("seed forwards 0", "message forwards 0") if wanted[what] not in held], [])
        with self.ready("talk", file) as held:
            self.assert_gone(wanted, held, "talk")

    def test_a_tls_connection_leaves_nothing(self) -> None:
        handshake = ("CLIENT_HANDSHAKE_TRAFFIC_SECRET", "SERVER_HANDSHAKE_TRAFFIC_SECRET")
        held, _, text = self.session("left", "client", 0x1301, 100)
        self.assertIn(text, held)
        for role in ("client", "server"):
            for suite in (0x1301, 0x1302, 0x1303):
                for length in (100, 40000):
                    with self.subTest(role=role, suite=hex(suite), length=length):
                        held, secrets, _ = self.session("open", role, suite, length)
                        self.assertTrue(all(secrets[name] in held for name in ("CLIENT_TRAFFIC_SECRET_0", "SERVER_TRAFFIC_SECRET_0", "EXPORTER_SECRET")))
                        self.assert_gone(parts({name: secret for name, secret in secrets.items() if name.startswith(handshake)}), held, "open")
                        held, secrets, _ = self.session("renewed", role, suite, length)
                        self.assertTrue(secrets["CLIENT_TRAFFIC_SECRET_0 next"] in held and secrets["SERVER_TRAFFIC_SECRET_0 next"] in held)
                        self.assert_gone(parts({name: secret for name, secret in secrets.items() if "next" not in name and "EXPORTER" not in name}), held, "renewed")
                        held, secrets, text = self.session("closed", role, suite, length)
                        pieces = {f"text {at}": text[at:at + 16] for at in range(0, length - 15, 16)}
                        self.assert_gone({**parts(secrets), **pieces, **(self.lines(self.tmp / "key.pem") if role == "server" else {})}, held, "closed")


if __name__ == "__main__":
    unittest.main()
