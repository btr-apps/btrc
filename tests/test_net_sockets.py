"""Addresses, name lookup and datagrams of `Library.Net` against the system's own sockets.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_sockets
"""

from __future__ import annotations

import contextlib
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Net.{DNS, IPAddr, SocketAddr, TCP, UDP, UnixSocket};
import Library.Core.Time.Clock;
import Library.System.Process;

string failure(PlatformError e) {
	return f"{PlatformError.kindLabel(e.kind)}, code {e.code == 0 ? "missing" : "given"}, {e.operation}";
}

/// Binds to a link-local address, which exists once for each interface, and connects to it.
void linkLocal(string address) {
	TCPListener listener = TCPListener.bind(SocketAddr.parse(address));
	try {
		SocketAddr bound = listener.localAddr();
		TCPStream client = TCPStream.connect(bound);
		try {
			TCPStream server = listener.accept();
			try {
				client.writeText("scoped");
				Console.print(string.fromBytes(server.readExact(6)));
				Console.print(bound == SocketAddr.parse(bound.toString()) && client.peerAddr() == bound && server.localAddr() == bound);
			} finally {
				server.close();
			}
		} finally {
			client.close();
		}
	} finally {
		listener.close();
	}
}

/// Tells the test, which listens on `port`, where this program can be reached.
void tell(SocketAddr mine, u16 port) {
	TCPStream test = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port));
	try {
		test.writeText(f"{mine.port}");
	} finally {
		test.close();
	}
}

void datagrams(i32 wanted, u16 test) {
	UDPSocket udp = UDPSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		tell(udp.localAddr(), test);
		for (i32 i = 0; i < 3; i += 1) {
			UDPDatagram got = udp.recvFrom(wanted);
			Console.print(f"{got.bodyText()} {got.truncated}");
		}
	} finally {
		udp.close();
	}
}

/// Says hello to two clients, passing over whoever is gone already.
void accepts(u16 test) {
	TCPListener listener = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		tell(listener.localAddr(), test);
		// Both clients are there, and the first is gone again, before the first accept.
		Clock.sleepMillis(500);
		while (true) {
			TCPStream server = listener.accept();
			try {
				if (server.read(MemoryRange.allocate<u8>(1)) == 1) {
					Console.print("served");
					return;
				}
			} catch (PlatformError e) {
				Console.print("gone");
			} finally {
				server.close();
			}
		}
	} finally {
		listener.close();
	}
}

/// Reads a line and a frame that are there already, and longer than one read of the stream, without waiting for them.
void alreadyThere(string path) {
	UnixListener listener = UnixListener.bind(path);
	try {
		UnixStream near = UnixStream.connect(path);
		try {
			UnixStream? accepted = listener.accept();
			try {
				near.sendLine("x".repeat(6000));
				string line = accepted?.recvLine(65536, 0) || "";
				Console.print(line.length);
				near.sendFrame(MemoryRange.allocate<u8>(6000));
				MemoryRange<u8> frame = accepted?.recvFrame(65536, 0) || MemoryRange.allocate<u8>(0);
				Console.print(frame.length);
			} finally {
				accepted?.close();
			}
		} finally {
			near.close();
		}
	} catch (PlatformError e) {
		Console.print(e.message());
	} finally {
		listener.close();
	}
}

void main() {
	string step = Runtime.arg(1);
	if (step == "unix") {
		alreadyThere(Runtime.arg(2));
	} else if (step == "link-local") {
		linkLocal(Runtime.arg(2));
	} else if (step == "datagrams") {
		datagrams(4, u16(Runtime.arg(2).parseI64() || 0));
	} else if (step == "accept") {
		accepts(u16(Runtime.arg(2).parseI64() || 0));
	} else if (step == "unknown name") {
		try {
			TCPStream.connectHost("no-such-name.invalid", 80).close();
		} catch (PlatformError e) {
			Console.print(failure(e));
		}
	} else if (step == "addresses") {
		for text in ["[fe80::1%3]:80", "[::1]:443", "127.0.0.1:0", "[fe80::1%]:80", "[fe80::1%x]:80", "[fe80::1%4294967296]:80", "[::1%1%2]:80", "[%1]:80"] {
			Console.print(SocketAddr.tryParse(text)?.toString() || "refused");
		}
		Console.print(SocketAddr.parse("[fe80::1%3]:80") == SocketAddr.parse("[fe80::1%4]:80"));
		Console.print(SocketAddr.parse("[fe80::1%3]:80").hashCode() == SocketAddr.parse("[fe80::1%4]:80").hashCode());
	}
}
"""

# In a copy of the package, what stands in for the system's resolver: a name is its own answer, one or more addresses joined by `+`.
RESOLVER = """
Vector<SocketAddr> osResolveHost(string host) {
	if (host == "slow.example") {
		Clock.sleepMillis(1000);
		return [SocketAddr.v4(IPv4Addr(127, 0, 0, 1), 0)];
	}
	if (host.startsWith("code ")) {
		throw posixLookupError(i32(host.sliceFrom(5).parseI64() || 0), host);
	}
	return host == "nothing" ? Vector<SocketAddr>() : host.split("+").map((text) => SocketAddr.parse(text.contains(":") ? f"[{text}]:0" : f"{text}:0"));
}
"""

NAMES = """import Library.Core.Memory.Runtime;
import Library.Net.{DNS, IPAddr, SocketAddr, TCP};
import Library.Core.Time.Clock;
import Library.System.{Process, Terminal};

string asks(i32 timeoutMs) {
	i64 start = Clock.monotonicMillis();
	string end = "";
	try {
		end = DNS.resolveEndpoints("slow.example", 80, timeoutMs)[0].toString();
	} catch (PlatformError e) {
		end = e.message();
	}
	return f"{end} {Clock.monotonicMillis() - start < 700 ? "early" : "late"}";
}

void slow() {
	Console.print(asks(200));
	Console.print(asks(5000));
	Console.print(asks(-1));
	// The last thread to let go of an abandoned lookup is the lookup's own.
	Clock.sleepMillis(1500);
	try {
		TCPStream.connectHost("slow.example", 1, 200).close();
	} catch (PlatformError e) {
		Console.print(e.message());
	}
	Clock.sleepMillis(1500);
}

/// Connects to `host`, says where that led and how long it took, and stays connected until the peer ends the connection.
void connects(string host, u16 port, i32 limit) {
	i64 start = Clock.monotonicMillis();
	try {
		TCPStream tcp = TCPStream.connectHost(host, port, limit);
		try {
			// Not `Console.print`, whose text stays in this program until it ends.
			Stdio.writeStdout(f"{tcp.peerAddr()} {Clock.monotonicMillis() - start}\\n");
			tcp.writeText("hello");
			tcp.readAll();
		} finally {
			tcp.close();
		}
	} catch (PlatformError e) {
		Console.print(f"{PlatformError.kindLabel(e.kind).replace(" ", "-")} {Clock.monotonicMillis() - start}");
	}
}

void main() {
	string step = Runtime.arg(1);
	if (step == "slow") {
		slow();
	} else if (step == "connect") {
		connects(Runtime.arg(2), u16(Runtime.arg(3).parseI64() || 0), i32(Runtime.arg(4).parseI64() || 0));
	} else {
		try {
			DNS.resolveEndpoints(step, 80);
		} catch (PlatformError e) {
			Console.print(f"{PlatformError.kindLabel(e.kind)} {e.code}");
		}
	}
}
"""


def link_local() -> tuple[str, int] | None:
    """A link-local address of this machine and the number of its interface."""
    if sys.platform == "darwin":
        return "fe80::1", socket.if_nametoindex("lo0")
    for line in Path("/proc/net/if_inet6").read_text().splitlines():
        address, index, _, scope, _, _ = line.split()
        if scope == "20":
            return ":".join(re.findall("....", address)), int(index, 16)
    return None


def is_reached_without_btrc(address: str, index: int) -> bool:
    """Whether a connection between two sockets of Python arrives at `address`."""
    with socket.socket(socket.AF_INET6) as listener, socket.socket(socket.AF_INET6) as client:
        listener.settimeout(KILL_AFTER)
        client.settimeout(KILL_AFTER)
        try:
            listener.bind((address, 0, 0, index))
            listener.listen()
            client.connect(listener.getsockname())
            listener.accept()[0].close()
        except OSError:
            return False
        return True


class TestSockets(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Sockets", PROGRAM)

    def lines(self, *arguments: str, limit: int = KILL_AFTER) -> list[str]:
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=limit, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def start(self, step: str) -> tuple[subprocess.Popen[str], int]:
        """A running program, and the port that it says it listens on."""
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(KILL_AFTER)
            process = subprocess.Popen([self.program, step, str(listener.getsockname()[1])], stdout=subprocess.PIPE, text=True)
            self.addCleanup(process.communicate)
            self.addCleanup(process.kill)
            with listener.accept()[0] as told:
                return process, int(told.makefile().read())

    def test_an_address_keeps_its_interface(self) -> None:
        self.assertEqual(self.lines("addresses"), ["[fe80::1%3]:80", "[::1]:443", "127.0.0.1:0", *["refused"] * 5, "false", "false"])
        found = link_local()
        if found is None:
            self.skipTest("this machine has no link-local address")
        # Some Macs at times accept no such connection on any interface, not even between two sockets of Python.
        try:
            lines = self.lines("link-local", f"[{found[0]}%{found[1]}]:0", limit=6 * KILL_AFTER)
        except subprocess.TimeoutExpired:
            if not is_reached_without_btrc(*found):
                self.skipTest("this machine doesn't accept a connection to its own link-local address without btrc either")
            self.fail("nothing was accepted, and without btrc a connection arrives")
        self.assertEqual(lines, ["scoped", "true"])

    def test_a_limit_of_zero_takes_what_is_there(self) -> None:
        self.assertEqual(self.lines("unix", str(self.tmp / "s")), ["6000", "6000"])

    def test_an_unknown_name_gives_the_code_of_the_system(self) -> None:
        self.assertRegex(self.lines("unknown name")[0], "^(not found|system error), code given, getaddrinfo$")

    def test_a_datagram_says_when_it_was_cut(self) -> None:
        process, port = self.start("datagrams")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for sent in (b"0123456789", b"0123", b"\xff!"):
                sender.sendto(sent, ("127.0.0.1", port))
            self.assertEqual(process.communicate(timeout=KILL_AFTER)[0].splitlines(), ["0123 true", "0123 false", "\ufffd! false"])

    def test_a_client_that_gave_up_does_not_end_the_listener(self) -> None:
        process, port = self.start("accept")
        with socket.create_connection(("127.0.0.1", port)) as gone:
            gone.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        with socket.create_connection(("127.0.0.1", port)) as client:
            client.sendall(b"!")
            self.assertEqual(process.communicate(timeout=KILL_AFTER)[0].splitlines()[-1], "served")


class Listener:
    """Listens at `address`. With `full` it accepts nobody and its queue is full, so that the system leaves the next connection waiting."""

    def __init__(self, address: str, port: int = 0, full: bool = False) -> None:
        self.address, self.waiting = address, []
        self.socket = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
        self.socket.bind((address, port))
        self.socket.listen(0 if full else 16)
        self.socket.settimeout(KILL_AFTER)
        self.port = self.socket.getsockname()[1]
        while full and len(self.waiting) < 600:
            waiting = socket.socket(self.socket.family)
            waiting.setblocking(False)
            waiting.connect_ex(self.socket.getsockname())
            self.waiting.append(waiting)
            # The queue has room for one at least. If that takes long, the machine is busy, and the queue isn't full yet.
            if not select.select([], [waiting], [], 0.3 if len(self.waiting) > 1 else KILL_AFTER)[1]:
                break

    def make_room(self) -> None:
        """Lets everybody in who is waiting, and goes away again."""
        for waiting in self.waiting:
            waiting.close()
        self.socket.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                self.socket.accept()[0].close()
        self.socket.settimeout(KILL_AFTER)

    def close(self) -> None:
        for each in (self.socket, *self.waiting):
            each.close()


class TestNames(LimitsTestCase):
    """What a program does with the resolver's answer, which these tests give themselves."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        copy = cls.tmp / "Net"
        shutil.copytree(ROOT / "stdlib" / "Net", copy, ignore=shutil.ignore_patterns("build"))
        resolver = copy / "HostResolverPosix.btrc"
        text = resolver.read_text()
        for old, new in (("Vector<SocketAddr> osResolveHost(", "Vector<SocketAddr> systemResolveHost("),
                         ("import Library.Net.HostLookup;", "import Library.Net.{HostLookup, IPAddr};\nimport Library.Core.Time.Clock;")):
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        resolver.write_text(text + RESOLVER)
        cls.program = cls.build("Names", NAMES, {"Library.Net": copy})

    def lines(self, *arguments: str) -> list[str]:
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.splitlines()

    def test_a_caller_can_stop_waiting_for_a_name(self) -> None:
        timed_out = "getaddrinfo 'slow.example': looking up the name timed out"
        self.assertEqual(self.lines("slow"), [f"{timed_out} early", "127.0.0.1:80 late", "127.0.0.1:80 late", timed_out])

    def test_a_name_without_addresses_is_not_found(self) -> None:
        for code in (socket.EAI_NONAME, socket.EAI_NODATA):
            self.assertEqual(self.lines(f"code {code}"), [f"not found {code}"])
        self.assertEqual(self.lines(f"code {socket.EAI_AGAIN}"), [f"system error {socket.EAI_AGAIN}"])

    def listen(self, address: str, port: int = 0, full: bool = False) -> Listener:
        listener = Listener(address, port, full)
        self.addCleanup(listener.close)
        return listener

    def connect(self, addresses: list[str], port: int, limit: int) -> tuple[str, int]:
        """Where connecting to a name with these addresses led, or how it failed, and the milliseconds that took."""
        process = subprocess.Popen([self.program, "connect", "+".join(addresses), str(port), str(limit)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        self.process = process
        end, took = process.stdout.readline().split()
        return end.rsplit(":", 1)[0].strip("[]"), int(took)

    def test_a_silent_address_costs_a_quarter_of_a_second(self) -> None:
        for silent, working in (("::1", "127.0.0.1"), ("127.0.0.1", "::1")):
            with self.subTest(silent=silent):
                server = self.listen(working)
                self.listen(silent, server.port, full=True)
                end, took = self.connect([silent, working], server.port, 3000)
                self.assertEqual(end, working)
                self.assertIn(took, range(250, 1500))
                with server.socket.accept()[0] as conn:
                    self.assertEqual(conn.recv(5), b"hello")
                    if sys.platform == "linux":
                        links = [os.readlink(entry) for entry in Path(f"/proc/{self.process.pid}/fd").iterdir()]
                        self.assertEqual(len([link for link in links if link.startswith("socket:")]), 1, "the attempt that lost is still open")

    @unittest.skipUnless(sys.platform == "linux", "needs many addresses of this machine")
    def test_an_address_that_refuses_costs_nothing(self) -> None:
        server = self.listen("127.0.0.99")
        end, took = self.connect([*(f"127.0.0.{i}" for i in range(2, 22)), server.address], server.port, 10000)
        self.assertEqual(end, server.address)
        self.assertLess(took, 2500, "waiting a quarter of a second after each of 20 addresses takes 5 s")

    def test_all_addresses_refuse(self) -> None:
        port = self.listen("127.0.0.1").port
        for addresses in (["::1"], ["::1"] * 3):
            for limit in (5000, -1):
                end, took = self.connect(addresses, port, limit)
                self.assertEqual(end, "connection-refused")
                self.assertLess(took, 2500)

    def test_all_addresses_are_silent(self) -> None:
        first = self.listen("127.0.0.1", full=True)
        self.listen("::1", first.port, full=True)
        for addresses in (["127.0.0.1"], ["::1", "127.0.0.1"], ["::1", "127.0.0.1"] * 3):
            for limit in (100, 700):
                end, took = self.connect(addresses, first.port, limit)
                self.assertEqual(end, "timed-out")
                self.assertIn(took, range(limit, limit + 1000))

    @unittest.skipUnless(sys.platform == "linux", "needs many addresses of this machine")
    def test_the_families_take_turns(self) -> None:
        server = self.listen("::1")
        silent = [self.listen(f"127.0.0.{i}", server.port, full=True).address for i in range(2, 14)]
        end, took = self.connect([*silent, "::1"], server.port, 4000)
        self.assertEqual(end, "::1")
        self.assertIn(took, range(250, 2500), "after each of 12 addresses it takes 3 s")

    @unittest.skipUnless(sys.platform == "linux", "macOS asks again at other times")
    def test_an_address_that_answers_late_still_wins(self) -> None:
        late = self.listen("::1", full=True)
        self.listen("127.0.0.1", late.port, full=True)
        # The system asks again after a second, and then there is room.
        timer = threading.Timer(0.6, late.make_room)
        timer.start()
        self.addCleanup(timer.join)
        end, took = self.connect(["::1", "127.0.0.1"], late.port, 5000)
        self.assertEqual(end, "::1")
        self.assertIn(took, range(600, 4000))

    def test_a_name_with_no_address_at_all(self) -> None:
        self.assertEqual(self.lines("connect", "nothing", "80", "1000")[0].split()[0], "not-found")


if __name__ == "__main__":
    unittest.main()
