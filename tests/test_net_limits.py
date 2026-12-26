"""The limits that `Library.Net` promises: one deadline each for a whole write, for connecting, for a handshake and for closing.

The peers are plain Python sockets on the loopback interface. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_limits
"""

from __future__ import annotations

import contextlib
import select
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

from btrc.build import build
from test_stdlib_tls import _find_openssl3, _generate_tls_pki, _run_ossl
from manifests import manifest
from patience import connection_of

# The program's limit is 0.5 s. A run that takes longer than this many seconds has no deadline at all.
KILL_AFTER = 20

CLIENT = """import Library.Net.{IPAddr, SocketAddr, TCP, TLS, TLSConfig, Transport};
import Library.Core.Time.Clock;
import Library.System.Process;

/// Writes 16 MiB at a time until no more fits, and says how it ended and whether it kept to one limit; then writes once more. Windows takes
/// the first of them into its buffers whole.
void writeTooMuch(ITransport stream) {
	i64 start = Clock.monotonicNanos();
	string end = "written";
	MemoryRange<u8> much = MemoryRange.allocate<u8>(16777216);
	try {
		for (i64 i = 0; i < 64; i += 1) {
			start = Clock.monotonicNanos();
			stream.writeAll(much);
		}
	} catch (PlatformError e) {
		end = e.kind == ErrorKind.TimedOut ? "timed out" : e.message();
	}
	i64 tookMs = (Clock.monotonicNanos() - start) / 1000000;
	Console.print(f"{end} {tookMs >= 450 && tookMs < 5000 ? "in time" : f"after {tookMs} ms"}");
}

void main() {
	SocketAddr peer = SocketAddr.v4(IPv4Addr.localhost(), PORT);
	BODY
}
"""
TCP = """TCPStream tcp = TCPStream.connect(peer, 5000);
	try {
		tcp.setWriteTimeout(500);
		writeTooMuch(tcp);
	} finally {
		tcp.close();
	}"""
TLS = """TLSConfig config = TLSConfig("localhost");
	config.verifyCertificates = false;
	config.writeTimeoutMs = 500;
	TLSStream tls = TLSStream.connect(peer, config);
	try {
		writeTooMuch(tls);
		try {
			tls.writeText("more");
			Console.print("wrote after the failure");
		} catch (StateError e) {
			Console.print("refused");
		}
	} finally {
		tls.close();
	}"""


@contextlib.contextmanager
def peer(serve: Callable[[socket.socket, threading.Event], None]) -> Iterator[int]:
    """Listens on a loopback port, serves one connection on its own thread, and yields the port."""
    done = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def run() -> None:
            with contextlib.suppress(OSError), listener.accept()[0] as conn:
                serve(conn, done)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            done.set()
            thread.join(1)


def never_reads(conn: socket.socket, done: threading.Event) -> None:
    done.wait(KILL_AFTER)


def reads_slowly(conn: socket.socket, done: threading.Event) -> None:
    """Takes 32 KiB every tenth of a second, so that every single send makes progress and 16 MiB would take most of a minute."""
    while not done.wait(0.1) and conn.recv(32768):
        pass


def certificate(test: unittest.TestCase, folder: Path) -> tuple[Path, Path]:
    """A certificate for localhost that signs itself, and its key: `cert.pem` and `key.pem` in `folder`."""
    openssl = _find_openssl3()
    if openssl is None:
        test.skipTest("needs OpenSSL 3 to make a certificate")
    cert, key = folder / "cert.pem", folder / "key.pem"
    _run_ossl(openssl, folder, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
              "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert))
    return cert, key


class LimitsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def build(cls, name: str, main: str, copies: Mapping[str, Path] = types.MappingProxyType({}), profile: str = "", uses: str = "Core Crypto System Net", **target: str) -> Path:
        """Builds a program from `main`, which `uses` these libraries; `copies` are changed packages to use in place of the ones with these names.
        `target` can have the names `target` and `processor`."""
        result = build(cls.package(name, main, copies, uses), cls.tmp / "store", jobs=4, profile=profile, **target)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        return result.executable

    @classmethod
    def package(cls, name: str, main: str, copies: Mapping[str, Path] = types.MappingProxyType({}), uses: str = "Core Crypto System Net") -> Path:
        """The folder of a new package with the program `main`, which `uses` these libraries."""
        package = cls.tmp / name
        package.mkdir()
        used = [f"Library.{other}" for other in uses.split() if f"Library.{other}" not in copies]
        (package / "btrc.toml").write_text(manifest(name, *used, folders=copies))
        (package / "Main.btrc").write_text(main)
        return package

    def certificate(self) -> tuple[Path, Path]:
        return certificate(self, self.tmp)

    def tls(self, serve: Callable[[socket.socket, threading.Event], None]) -> Callable[[socket.socket, threading.Event], None]:
        """`serve` behind a TLS 1.3 handshake."""
        cert, key = self.certificate()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(cert, key)

        def run(conn: socket.socket, done: threading.Event) -> None:
            with context.wrap_socket(conn, server_side=True) as secured:
                serve(secured, done)
        return run


class TestWriteDeadline(LimitsTestCase):
    def client(self, name: str, body: str, port: int) -> list[str]:
        executable = self.build(name, CLIENT.replace("PORT", str(port)).replace("BODY", body))
        done = subprocess.run([executable], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_tcp_write_to_a_peer_that_never_reads(self) -> None:
        with peer(never_reads) as port:
            self.assertEqual(self.client("TcpNeverReads", TCP, port), ["timed out in time"])

    def test_tcp_write_to_a_slow_peer_has_one_deadline(self) -> None:
        with peer(reads_slowly) as port:
            self.assertEqual(self.client("TcpSlowPeer", TCP, port), ["timed out in time"])

    def test_tls_write_to_a_peer_that_never_reads(self) -> None:
        with peer(self.tls(never_reads)) as port:
            self.assertEqual(self.client("TlsNeverReads", TLS, port), ["timed out in time", "refused"])

    def test_tls_write_to_a_slow_peer_has_one_deadline(self) -> None:
        with peer(self.tls(reads_slowly)) as port:
            self.assertEqual(self.client("TlsSlowPeer", TLS, port), ["timed out in time", "refused"])


# One step for each program run, with a peer that doesn't do its part.
DEFAULTS = """import Library.Core.Memory.Runtime;
import Library.Crypto.Ed25519Keys;
import Library.Net.{ChannelStream, IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSServer, Transport};
import Library.Core.Time.Clock;
import Library.System.File;

/// Turned on, it leaves no room in the connection's buffer before the next write, whose time counts from `startNs`.
class Stuffing {
	bool on = false;
	i64 startNs = 0;
}

/// A TCP connection whose buffer can be filled behind the back of the stream above it.
class StuffedTransport implements ITransport {
	private TCPStream tcp;
	private Stuffing stuffing;

	StuffedTransport(@closes TCPStream tcp, Stuffing stuffing) {
		self.tcp = tcp;
		self.stuffing = stuffing;
	}

	/// How many nanoseconds that took.
	private i64 stuff() {
		i64 start = Clock.monotonicNanos();
		if (self.stuffing.on) {
			self.stuffing.on = false;
			// As much as fits, until not even a byte does. The network of an emulated phone goes on taking what is there for a while.
			while (self.fits(16777216) || self.fits(1)) {}
			self.stuffing.startNs = Clock.monotonicNanos();
			return self.stuffing.startNs - start;
		}
		return 0;
	}

	private bool fits(i64 size) {
		try {
			self.tcp.writeAllBefore(MemoryRange.allocate<u8>(size), Clock.monotonicNanos() + 300000000);
			return true;
		} catch (PlatformError e) {
			return false;
		}
	}

	public i64 read(MemoryRange<u8> buffer) {
		return self.tcp.read(buffer);
	}

	public i64? readDeadline() {
		return self.tcp.readDeadline();
	}

	public i64 readBefore(MemoryRange<u8> buffer, i64? deadlineNs) {
		return self.tcp.readBefore(buffer, deadlineNs);
	}

	public i64 write(const MemoryRange<u8> data) {
		self.stuff();
		return self.tcp.write(data);
	}

	public void writeAll(const MemoryRange<u8> data) {
		self.stuff();
		self.tcp.writeAll(data);
	}

	public i64? writeDeadline() {
		return self.tcp.writeDeadline();
	}

	public void writeAllBefore(const MemoryRange<u8> data, i64? deadlineNs) {
		i64 tookNs = self.stuff();
		self.tcp.writeAllBefore(data, deadlineNs == null ? null : deadlineNs + tookNs);
	}

	public i64? readNow(MemoryRange<u8> buffer) { return self.readBefore(buffer, null); }
	public (i64, bool) writeNow(const MemoryRange<u8> data) { return self.writeUntilReadable(data, null); }
	public (i64, bool) writeUntilReadable(const MemoryRange<u8> data, i64? deadlineNs) {
		self.writeAllBefore(data, deadlineNs);
		return (data.length, true);
	}

	@realtime public bool isClosed { get => self.tcp.isClosed; }

	@closes @noThrow public void close() {
		self.tcp.close();
	}
}

/// `tcp`, once something has come from it. The time of a handshake begins then.
TCPStream onceItSpeaks(@closes TCPStream tcp) {
	try {
		tcp.pollReadable(300000);
		return tcp;
	} catch (IError e) {
		tcp.close();
		throw e;
	}
}

/// Says how `what` ended and whether that took about `limitMs`.
void report(string what, i64 startNs, i64 limitMs) {
	i64 tookMs = (Clock.monotonicNanos() - startNs) / 1000000;
	Console.print(tookMs >= limitMs * 9 / 10 && tookMs < limitMs + 4000 ? f"{what} in time" : f"{what} after {tookMs} ms");
}

void main() {
	string step = Runtime.arg(1);
	SocketAddr peer = SocketAddr.v4(IPv4Addr.localhost(), u16(Runtime.arg(2).parseI64() || 0));
	// What every limit is set to, in milliseconds, or 0 to leave them as they are.
	i32 limit = i32(Runtime.arg(3).parseI64() || 0);
	TLSConfig config = TLSConfig("localhost");
	config.verifyCertificates = false;
	if (limit > 0) {
		if (step != "tls-close") {
			config.handshakeTimeoutMs = limit;
		}
		config.closeTimeoutMs = limit;
	}
	Ed25519SigningKey own = Ed25519SigningKey.fromSeed(MemoryRange.allocate<u8>(32));
	TrustedKeys keys = TrustedKeys();
	keys.add("own", own.publicKey());
	Stuffing stuffing = Stuffing();
	i64 start = Clock.monotonicNanos();
	try {
		if (step == "connect") {
			TCPStream tcp = limit > 0 ? TCPStream.connect(peer, limit) : TCPStream.connect(peer);
			tcp.close();
			report("connected", start, 0);
		} else if (step == "tls-client") {
			TLSStream.connect(peer, config).close();
			report("shook hands", start, 0);
		} else if (step == "tls-server") {
			TLSServerConfig serving = TLSServerConfig.fromPEM(File.readText(Runtime.arg(4)), File.readText(Runtime.arg(5)));
			if (limit > 0) {
				serving.handshakeTimeoutMs = limit;
			}
			start = Clock.monotonicNanos();
			TLSStream.serverOverTransport(TCPStream.connect(peer), serving).close();
			report("shook hands", start, 0);
		} else if (step == "channel") {
			ChannelStream channel = limit > 0 ? ChannelStream.client(TCPStream.connect(peer), own, keys, limit) : ChannelStream.client(TCPStream.connect(peer), own, keys);
			channel.close();
			report("shook hands", start, 0);
		} else if (step == "tls-close") {
			TLSStream tls = TLSStream.clientOverTransport(StuffedTransport(TCPStream.connect(peer), stuffing), config);
			stuffing.on = true;
			tls.close();
			report("closed", stuffing.startNs, limit > 0 ? limit : 2000);
		} else if (step == "channel-close") {
			ChannelStream channel = ChannelStream.client(StuffedTransport(TCPStream.connect(peer), stuffing), own, keys);
			if (limit > 0) {
				channel.setCloseTimeout(limit);
			}
			stuffing.on = true;
			channel.close();
			report("closed", stuffing.startNs, limit > 0 ? limit : 2000);
		} else {
			// The other side of `channel-close`: after its handshake it waits until it is stopped.
			ChannelStream channel = ChannelStream.server(onceItSpeaks(TCPStream.connect(peer)), own, keys);
			try {
				channel.receive();
			} finally {
				channel.close();
			}
		}
	} catch (IError e) {
		report(e.message().contains("timed out") ? "timed out" : e.message(), start, limit > 0 ? limit : 10000);
	}
}
"""


def silent(conn: socket.socket, done: threading.Event) -> None:
    done.wait(KILL_AFTER)


def drips_a_record(conn: socket.socket, done: threading.Event) -> None:
    """Announces a handshake record of 16 KiB and sends a byte of it every tenth of a second, so that every single read makes progress."""
    conn.sendall(bytes([22, 3, 3, 0x40, 0]))
    while not done.wait(0.1):
        conn.sendall(b"\0")


@contextlib.contextmanager
def full_backlog() -> Iterator[int]:
    """Yields the port of a listener that accepts nobody and whose queue is full, so that the system leaves the next connection waiting."""
    with contextlib.ExitStack() as stack, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(0)
        for _ in range(600):
            waiting = stack.enter_context(socket.socket())
            waiting.setblocking(False)
            waiting.connect_ex(listener.getsockname())
            if not select.select([], [waiting], [], 0.3)[1]:
                break
        yield listener.getsockname()[1]


class TestDefaultDeadlines(LimitsTestCase):
    """Every step ends by itself: after ten seconds, or two for closing, when the program sets nothing, and after 0.3 when it says so."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.executable = cls.build("Defaults", DEFAULTS)

    def ends(self, step: str, port: int, limit: int, *files: Path) -> str:
        done = subprocess.run([self.executable, step, str(port), str(limit), *files], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_connect(self) -> None:
        # macOS itself ends such a connection attempt before ten seconds are over.
        for limit in (0, 300) if sys.platform == "linux" else (300,):
            with self.subTest(limit=limit), full_backlog() as port:
                self.assertEqual(self.ends("connect", port, limit), "timed out in time")

    def test_handshakes_with_a_silent_peer(self) -> None:
        self.tls(silent)
        for step in ("tls-client", "tls-server", "channel"):
            for limit in (0, 300):
                with self.subTest(step, limit=limit), peer(silent) as port:
                    self.assertEqual(self.ends(step, port, limit, self.tmp / "cert.pem", self.tmp / "key.pem"), "timed out in time")

    def test_tls_handshakes_with_a_peer_that_drips(self) -> None:
        self.tls(silent)
        for step in ("tls-client", "tls-server"):
            for limit in (0, 300):
                with self.subTest(step, limit=limit), peer(drips_a_record) as port:
                    self.assertEqual(self.ends(step, port, limit, self.tmp / "cert.pem", self.tmp / "key.pem"), "timed out in time")

    def test_tls_close_with_a_peer_that_stopped_reading(self) -> None:
        for limit in (0, 300):
            with self.subTest(limit=limit), peer(self.tls(never_reads)) as port:
                self.assertEqual(self.ends("tls-close", port, limit), "closed in time")

    def test_channel_close_with_a_peer_that_stopped_reading(self) -> None:
        def shakes_hands_and_stops(conn: socket.socket, done: threading.Event) -> None:
            for source, target, count in ((conn, answering, 40), (answering, conn, 32), (conn, answering, 145), (answering, conn, 113)):
                while count > 0 and (data := source.recv(count)):
                    target.sendall(data)
                    count -= len(data)
            done.wait(KILL_AFTER)

        for limit in (0, 300):
            with self.subTest(limit=limit), socket.create_server(("127.0.0.1", 0)) as listener:
                # This one is there first, since a program can take longer to start than a handshake may.
                other = subprocess.Popen([self.executable, "answer", str(listener.getsockname()[1]), "0"], stdout=subprocess.DEVNULL)
                try:
                    with connection_of(other, listener, KILL_AFTER) as answering, peer(shakes_hands_and_stops) as port:
                        self.assertEqual(self.ends("channel-close", port, limit), "closed in time")
                finally:
                    other.kill()
                    other.wait()


CHANNEL = """import Library.Core.Memory.Runtime;
import Library.Crypto.{Channel, Ed25519Keys, Errors};
import Library.Net.{ChannelStream, IPAddr, SocketAddr, TCP};
import Library.Core.Time.Clock;

Ed25519SigningKey identity(u8 number) {
	MemoryRange<u8> seed = MemoryRange.allocate<u8>(32);
	seed.fill(number);
	return Ed25519SigningKey.fromSeed(seed);
}

/// Says every message that arrives, a long one by its length, and how the channel ended.
void listen(ChannelStream channel) {
	try {
		while (true) {
			MemoryRange<u8>? message = channel.receive();
			if (message == null) {
				Console.print("end");
				return;
			}
			Console.print(message.length > 100 ? f"{message.length} bytes" : string.fromBytes(message, message.length));
		}
	} catch (AuthenticationError e) {
		Console.print(f"refused {channel.isClosed}");
	} catch (PlatformError e) {
		Console.print(f"{e.kind == ErrorKind.BrokenPipe ? "cut off" : e.message()} {channel.isClosed}");
	}
}

void main() {
	bool calls = Runtime.arg(1) == "client";
	SocketAddr peer = SocketAddr.v4(IPv4Addr.localhost(), u16(Runtime.arg(2).parseI64() || 0));
	// What the client's handshake may take, in milliseconds.
	i32 limit = i32(Runtime.arg(3).parseI64() || 0);
	ChannelPairing attempt = ChannelPairing(identity(calls ? 1 : 2));
	i64 start = Clock.monotonicNanos();
	try {
		TCPStream tcp = TCPStream.connect(peer, 5000);
		tcp.setReadTimeout(10000);
		ChannelStream channel = calls ? ChannelStream.pairAsClient(tcp, attempt, limit) : ChannelStream.pairAsServer(tcp, attempt, 10000);
		try {
			Console.print(channel.pairingCode);
			Console.print(channel.peer == identity(calls ? 2 : 1).publicKey());
			try {
				channel.send("too early".toBytes());
				Console.print("sent before the user confirmed");
			} catch (StateError e) {}
			try {
				channel.receive();
				Console.print("received before the user confirmed");
			} catch (StateError e) {}
			channel.confirmPairing();
			if (calls) {
				channel.send("hello".toBytes());
				channel.rekey();
				channel.send(MemoryRange.allocate<u8>(1048576));
				channel.send(MemoryRange.allocate<u8>(0));
			} else {
				listen(channel);
			}
		} finally {
			channel.close();
		}
	} catch (PlatformError e) {
		i64 tookMs = (Clock.monotonicNanos() - start) / 1000000;
		Console.print(f"{e.kind == ErrorKind.TimedOut ? "timed out" : e.message()} {tookMs >= 450 && tookMs < 3000 ? "in time" : f"after {tookMs} ms"}");
	}
}
"""
# What the client has sent when its handshake is done: the commitment, then its key and its proof.
CLIENT_HANDSHAKE_BYTES = 40 + 145


def drips(conn: socket.socket, done: threading.Event) -> None:
    """Sends a byte every tenth of a second, so that every single read makes progress and the answer would take three seconds."""
    while not done.wait(0.1):
        conn.sendall(b"\0")


class TestChannelStream(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.executable = cls.build("Talk", CHANNEL)

    def talk(self, change: Callable[[bytes], bytes] = lambda sent: sent) -> tuple[list[str], list[str], bytes]:
        """Runs a client and a server with this test as the wire between them, returning what each said and what the client sent.

        `change` gets everything the client has sent so far and returns what the server should have by now.
        """
        sent = bytearray()
        with socket.create_server(("127.0.0.1", 0)) as listener:
            def start(role: str) -> tuple[subprocess.Popen[str], socket.socket]:
                process = subprocess.Popen([self.executable, role, str(listener.getsockname()[1]), "10000"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                return process, connection_of(process, listener, KILL_AFTER)
            server, to_server = start("server")
            client, to_client = start("client")

            def answers() -> None:
                with contextlib.suppress(OSError):
                    while data := to_server.recv(65536):
                        to_client.sendall(data)
            thread = threading.Thread(target=answers, daemon=True)
            thread.start()
            passed = 0
            with contextlib.suppress(OSError):
                while data := to_client.recv(65536):
                    sent += data
                    wanted = change(bytes(sent))
                    to_server.sendall(wanted[passed:])
                    passed = len(wanted)
            with contextlib.suppress(OSError):
                to_server.shutdown(socket.SHUT_WR)
            # After a refusal the client goes on sending, and where socket buffers are small it waits until somebody reads that.
            with contextlib.suppress(OSError):
                while to_client.recv(65536):
                    pass
            said = []
            for process in (client, server):
                out, err = process.communicate(timeout=KILL_AFTER)
                self.assertEqual(process.returncode, 0, err)
                said.append(out.splitlines())
            to_client.close()
            to_server.close()
            thread.join(1)
        return said[0], said[1], bytes(sent)

    def test_two_processes_talk_and_know_each_other(self) -> None:
        client, server, sent = self.talk()
        self.assertRegex(client[0], r"^[0-9]{6}$")
        self.assertEqual(client, [server[0], "true"])
        self.assertEqual(server[1:], ["true", "hello", "1048576 bytes", "", "end"])
        self.assertNotIn(b"hello", sent)

    def test_a_cut_connection_is_not_a_clean_end(self) -> None:
        _, _, sent = self.talk()
        # Where each frame starts: four bytes of length, then as many as they say. They are "hello", the new keys, the long message, the empty
        # one and the end.
        starts = [CLIENT_HANDSHAKE_BYTES]
        while starts[-1] < len(sent):
            starts.append(starts[-1] + 4 + int.from_bytes(sent[starts[-1]:starts[-1] + 4], "big"))
        self.assertEqual((len(starts), starts[-1], starts[1] - starts[0]), (6, len(sent), 26))
        came = ["hello", None, "1048576 bytes", ""]
        for number, start in enumerate(starts[:-1]):
            for cut in {start, start + 2, start + 4, starts[number + 1] - 1}:
                with self.subTest(frame=number, cut=cut - start):
                    _, server, _ = self.talk(lambda sent, cut=cut: sent[:cut])
                    self.assertEqual(server[1:], ["true", *(each for each in came[:number] if each is not None), "cut off true"])

    def test_a_changed_frame_or_length_ends_the_channel(self) -> None:
        for at, value in ((CLIENT_HANDSHAKE_BYTES, 0xFF), (CLIENT_HANDSHAKE_BYTES + 3, 0x10), (CLIENT_HANDSHAKE_BYTES + 10, None)):
            def change(sent: bytes, at: int = at, value: int | None = value) -> bytes:
                if len(sent) <= at:
                    return sent
                return sent[:at] + bytes([sent[at] ^ 1 if value is None else value]) + sent[at + 1:]
            with self.subTest(at=at):
                self.assertEqual(self.talk(change)[1][1:], ["true", "refused true"])

    def test_the_handshake_has_one_deadline(self) -> None:
        for serve in (never_reads, drips):
            with self.subTest(serve.__name__), peer(serve) as port:
                done = subprocess.run([self.executable, "client", str(port), "500"], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
                self.assertEqual((done.returncode, done.stdout.splitlines()), (0, ["timed out in time"]), done.stderr)


# Work that a task does away from the thread that started it. Every call blocks, so a program with a window makes it from a task.
SPAWN = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Crypto.{Channel, Ed25519Keys};
import Library.Net.{ChannelStream, DNS, HTTPClient, IPAddr, SocketAddr, TCP, TLS, TLSConfig, UDP};

Ed25519SigningKey key(u8 number) {
	MemoryRange<u8> seed = MemoryRange.allocate<u8>(32);
	seed[0] = number;
	return Ed25519SigningKey.fromSeed(seed);
}

TrustedKeys trusting(Ed25519SigningKey peer) {
	TrustedKeys keys = TrustedKeys();
	keys.add("peer", peer.publicKey());
	return keys;
}

void main() {
	u16 port = u16(Runtime.arg(1).parseI64() || 0);
	BODY
}
"""
SPAWN_TCP = """Task<string> echoed = spawn(() => {
		TCPStream tcp = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port));
		try {
			tcp.setReadTimeout(5000);
			tcp.writeText("over tcp");
			return string.fromBytes(tcp.readExact(8));
		} finally {
			tcp.close();
		}
	});
	Console.print(echoed.join());"""
SPAWN_OTHERS = """Task<i64> datagram = spawn(() => {
		UDPSocket udp = UDPSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
		try {
			udp.sendTextTo("over udp", udp.localAddr());
			return udp.recvFrom().data.length;
		} finally {
			udp.close();
		}
	});
	Task<bool> found = spawn(() => DNS.resolveAddrs("localhost").length > 0);
	Task<i64> signed = spawn(() => Ed25519SigningKey.generate().sign("x".toBytes()).length);
	Console.print(f"{datagram.join()} {found.join()} {signed.join()}");"""
# The first client connects and says nothing, and the second one is served all the same. HANDSHAKE says where the second handshake runs.
SPAWN_TLS = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Crypto.Errors;
import Library.Net.{IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSServer};
import Library.System.File;

string serve(TLSPendingConnection connection) {
	TLSStream tls = connection.handshake();
	try {
		tls.writeText(string.fromBytes(tls.readExact(5)).toUpperASCII());
		return "served";
	} finally {
		tls.close();
	}
}

string ask(SocketAddr address, string rootPem) {
	TLSStream tls = TLSStream.connect(address, TLSConfig.withPinnedRootPEM("localhost", rootPem));
	try {
		tls.writeText("hello");
		return string.fromBytes(tls.readExact(5));
	} finally {
		tls.close();
	}
}

void main() {
	TLSServer server = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), TLSServerConfig.fromPEM(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2))));
	try {
		SocketAddr address = server.localAddr();
		string rootPem = File.readText(Runtime.arg(3));
		TCPStream silent = TCPStream.connect(address);
		try {
			TLSPendingConnection? first = server.accept();
			if (first == null) {
				throw StateError("no client");
			}
			try {
				Task<string> answer = spawn(() => ask(address, rootPem));
				TLSPendingConnection? second = server.accept();
				if (second == null) {
					throw StateError("no client");
				}
				try {
					Console.print(HANDSHAKE);
					Console.print(answer.join());
				} finally {
					second.close();
				}
			} finally {
				first.close();
			}
		} finally {
			silent.close();
		}
	} finally {
		server.close();
	}
}
"""
SPAWN_HTTP = """Task<string> body = spawn(() => HTTPClient().get(f"http://127.0.0.1:{port}/").bodyText());
	Console.print(body.join());"""
SPAWN_CHANNEL = """TCPListener listener = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		SocketAddr address = listener.localAddr();
		Task<string> client = spawn(() => {
			ChannelStream channel = ChannelStream.client(TCPStream.connect(address), key(1), trusting(key(2)));
			try {
				channel.send("over a channel".toBytes());
				return string.fromBytes(channel.receive() || MemoryRange.allocate<u8>(0));
			} finally {
				channel.close();
			}
		});
		TCPStream? accepted = listener.accept();
		if (accepted == null) {
			throw StateError("no client");
		}
		ChannelStream channel = ChannelStream.server(accepted, key(2), trusting(key(1)));
		try {
			channel.send(channel.receive() || MemoryRange.allocate<u8>(0));
			Console.print(client.join());
		} finally {
			channel.close();
		}
	} finally {
		listener.close();
	}"""


def echoes(conn: socket.socket, done: threading.Event) -> None:
    while data := conn.recv(4096):
        conn.sendall(data)


class TestInsideSpawn(LimitsTestCase):
    def output(self, name: str, program: str, *arguments: str) -> list[str]:
        done = subprocess.run([self.build(name, program), *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.splitlines()

    def test_tcp(self) -> None:
        executable = self.build("SpawnTcp", SPAWN.replace("BODY", SPAWN_TCP))
        with peer(echoes) as port:
            done = subprocess.run([executable, str(port)], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.stdout.strip(), done.stderr), ("over tcp", ""))

    def test_udp_names_and_signatures(self) -> None:
        executable = self.build("SpawnOthers", SPAWN.replace("BODY", SPAWN_OTHERS))
        done = subprocess.run([executable, "0"], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.stdout.strip(), done.stderr), ("8 true 64", ""))

    def tls_pair(self, name: str, handshake: str) -> list[str]:
        openssl = _find_openssl3()
        if openssl is None:
            self.skipTest("needs OpenSSL 3 to make a certificate")
        made = _generate_tls_pki(openssl, self.tmp / f"pki-{name}")
        files = (str(made[each]) for each in ("leaf_ec_chain", "leaf_ec_key", "root_ec"))
        return self.output(name, SPAWN_TLS.replace("HANDSHAKE", handshake), *files)

    def test_tls_client(self) -> None:
        self.assertEqual(self.tls_pair("SpawnTlsClient", "serve(second)"), ["served", "HELLO"])

    # Today: E0141 for the connection. A task can't take over an object that another thread has made, even one that nobody else uses.
    @unittest.expectedFailure
    def test_tls_handshake_of_an_accepted_connection(self) -> None:
        self.assertEqual(self.tls_pair("SpawnTlsServer", "spawn(() => serve(second)).join()"), ["served", "HELLO"])

    def test_http(self) -> None:
        def answers(conn: socket.socket, done: threading.Event) -> None:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nover http")

        with peer(answers) as port:
            self.assertEqual(self.output("SpawnHttp", SPAWN.replace("BODY", SPAWN_HTTP), str(port)), ["over http"])

    def test_channel(self) -> None:
        self.assertEqual(self.output("SpawnChannel", SPAWN.replace("BODY", SPAWN_CHANNEL), "0"), ["over a channel"])


if __name__ == "__main__":
    unittest.main()
