"""Addresses, name lookup and datagrams of `Library.Net` against the system's own sockets.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_sockets
"""

from __future__ import annotations

import re
import shutil
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from btrc.build import build
from test_net_limits import KILL_AFTER, LimitsTestCase

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """import Library.Net.{Dns, IpAddr, Socket, Tcp, Udp};
import Library.System.{Clock, Error, Process};

string failure(SystemError e) {
	return f"{SystemError.kindLabel(e.kind)}, code {e.osCode == 0 ? "missing" : "given"}, {e.operation}";
}

/// Binds to a link-local address, which exists once for each interface, and connects to it.
void linkLocal(string address) {
	TcpListener listener = TcpListener.bind(SocketAddr.parse(address));
	try {
		SocketAddr bound = listener.localAddr();
		TcpStream client = TcpStream.connect(bound);
		try {
			TcpStream server = listener.accept();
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
	TcpStream test = TcpStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port));
	try {
		test.writeText(f"{mine.port}");
	} finally {
		test.close();
	}
}

void datagrams(i32 wanted, u16 test) {
	UdpSocket udp = UdpSocket.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		tell(udp.localAddr(), test);
		for (i32 i = 0; i < 3; i += 1) {
			UdpDatagram got = udp.recvFrom(wanted);
			Console.print(f"{got.bodyText()} {got.truncated}");
		}
	} finally {
		udp.close();
	}
}

/// Says hello to two clients, passing over whoever is gone already.
void accepts(u16 test) {
	TcpListener listener = TcpListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	try {
		tell(listener.localAddr(), test);
		// Both clients are there, and the first is gone again, before the first accept.
		Clock.sleepMillis(500);
		while (true) {
			TcpStream server = listener.accept();
			try {
				if (server.read(MemoryRange.allocate<u8>(1)) == 1) {
					Console.print("served");
					return;
				}
			} catch (SystemError e) {
				Console.print("gone");
			} finally {
				server.close();
			}
		}
	} finally {
		listener.close();
	}
}

void main() {
	string step = Runtime.arg(1);
	if (step == "link-local") {
		linkLocal(Runtime.arg(2));
	} else if (step == "datagrams") {
		datagrams(4, u16(Runtime.arg(2).parseI64() || 0));
	} else if (step == "accept") {
		accepts(u16(Runtime.arg(2).parseI64() || 0));
	} else if (step == "unknown name") {
		try {
			TcpStream.connectHost("no-such-name.invalid", 80).close();
		} catch (SystemError e) {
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

# In a copy of the package, a system resolver that takes a second.
SLOW_RESOLVER = """import Library.Net.{HostLookup, IpAddr, Socket, Tcp, Dns};
import Library.System.{Clock, Error};

string asks(i32 timeoutMs) {
	i64 start = Clock.monotonicMillis();
	string end = "";
	try {
		end = Dns.resolveEndpoints("slow.example", 80, timeoutMs)[0].toString();
	} catch (SystemError e) {
		end = e.message();
	}
	return f"{end} {Clock.monotonicMillis() - start < 700 ? "early" : "late"}";
}

void main() {
	Console.print(asks(200));
	Console.print(asks(5000));
	Console.print(asks(-1));
	// The last thread to let go of an abandoned lookup is the lookup's own.
	Clock.sleepMillis(1500);
	try {
		TcpStream.connectHost("slow.example", 1, 200).close();
	} catch (SystemError e) {
		Console.print(e.message());
	}
	Clock.sleepMillis(1500);
}
"""


def link_local() -> str | None:
    """A link-local address of this machine as `[address%scope]:0`."""
    if sys.platform == "darwin":
        return f"[fe80::1%{socket.if_nametoindex('lo0')}]:0"
    for line in Path("/proc/net/if_inet6").read_text().splitlines():
        address, index, _, scope, _, _ = line.split()
        if scope == "20":
            return f"[{':'.join(re.findall('....', address))}%{int(index, 16)}]:0"
    return None


class TestSockets(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Sockets", PROGRAM)

    def lines(self, *arguments: str) -> list[str]:
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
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
        address = link_local()
        if address is None:
            self.skipTest("this machine has no link-local address")
        self.assertEqual(self.lines("link-local", address), ["scoped", "true"])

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

    def test_a_caller_can_stop_waiting_for_a_name(self) -> None:
        copy = self.tmp / "Net"
        shutil.copytree(ROOT / "stdlib" / "Net", copy, ignore=shutil.ignore_patterns("build"))
        for hooks in (copy / "tables").glob("net_os_*.btrd"):
            text = hooks.read_text()
            slow = re.sub(r"osResolveHost\(string host\) \{\{ return \w+\(host\); \}\}",
                          r"osResolveHost(string host) {{ Clock.sleepMillis(1000); return HostAddresses([SocketAddr.v4(IPv4Addr(127, 0, 0, 1), 0)]); }}", text)
            self.assertNotEqual(slow, text)
            hooks.write_text(slow.replace(r"import Library.Net.HostLookup;", r"import Library.Net.HostLookup;\nimport Library.Net.IpAddr;\nimport Library.Net.Socket;\nimport Library.System.Clock;"))
        (copy / "Main.btrc").write_text(SLOW_RESOLVER)
        made = build(copy, self.tmp / "store", jobs=4)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        timed_out = "getaddrinfo 'slow.example': looking up the name timed out"
        self.assertEqual(done.stdout.splitlines(), [f"{timed_out} early", "127.0.0.1:80 late", "127.0.0.1:80 late", timed_out])


if __name__ == "__main__":
    unittest.main()
