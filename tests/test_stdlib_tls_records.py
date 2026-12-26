"""The TLS 1.3 record path allocates nothing once the handshake is over.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_tls_records.py
"""

from __future__ import annotations

import contextlib
import re
import shutil
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase

ROOT = Path(__file__).resolve().parents[1]

PROBE = """//! Two ends of a TLS connection that is past its handshake, for tests/test_stdlib_tls_records.py.

import Library.Core.Memory.Runtime;
import Library.Crypto.ConstantTime;
import Library.Net.{SocketAddr, TCP, TLSKeySchedule, TLSRecord, TLSWireTable, TLSWireTypes, Transport};

/// One direction of a connection in memory that is set aside once.
class Slots {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(131072);
	i64 start = 0;
	i64 end = 0;
}

class SlotTransport implements ITransport {
	private Slots incoming;
	private Slots outgoing;

	@noThrow SlotTransport(Slots incoming, Slots outgoing) {
		self.incoming = incoming;
		self.outgoing = outgoing;
	}

	public i64 read(MemoryRange<u8> buffer) {
		i64 count = Math.min(buffer.length, self.incoming.end - self.incoming.start);
		buffer.copyRange(0, self.incoming.bytes, self.incoming.start, count);
		self.incoming.start += count;
		return count;
	}

	public i64? readDeadline() {
		return null;
	}

	public i64 readBefore(MemoryRange<u8> buffer, i64? deadlineNs) {
		return self.read(buffer);
	}

	public i64 write(const MemoryRange<u8> data) {
		if (self.outgoing.start == self.outgoing.end) {
			self.outgoing.start = 0;
			self.outgoing.end = 0;
		}
		self.outgoing.bytes.copyRange(self.outgoing.end, data, 0, data.length);
		self.outgoing.end += data.length;
		return data.length;
	}

	public void writeAll(const MemoryRange<u8> data) {
		self.write(data);
	}

	public i64? writeDeadline() {
		return null;
	}

	public void writeAllBefore(const MemoryRange<u8> data, i64? deadlineNs) {
		self.write(data);
	}

	public i64? readNow(MemoryRange<u8> buffer) { return self.readBefore(buffer, null); }
	public (i64, bool) writeNow(const MemoryRange<u8> data) { return self.writeUntilReadable(data, null); }
	public (i64, bool) writeUntilReadable(const MemoryRange<u8> data, i64? deadlineNs) {
		self.writeAllBefore(data, deadlineNs);
		return (data.length, true);
	}

	@realtime public bool isClosed { get => false; }

	@closes @noThrow public void close() {}
}

/// A stream whose keys are set by hand.
class End {
	private TLSRecordEngine engine;

	End(ITransport transport, bool isServer, TLSCipherSuite suite, MemoryRange<u8> secret) {
		self.engine = TLSRecordEngine(transport, isServer);
		self.engine.setNegotiated(suite, TLSNamedGroup.X25519);
		self.engine.changeWriteKey(secret);
		self.engine.changeReadKey(secret);
		self.engine.establish(secret, "", "", false);
	}

	void write(const MemoryRange<u8> data) {
		self.engine.writeAll(data);
	}

	/// Reads `length` bytes in pieces of up to `into.length` and returns their sum.
	i64 read(MemoryRange<u8> into, i64 length) {
		i64 sum = 0;
		i64 have = 0;
		while (have < length) {
			i64 count = self.engine.read(into);
			for (i64 i = 0; i < count; i += 1) {
				sum += i64(into[i]);
			}
			have += count;
		}
		return sum;
	}
}

public class RecordProbe {
	/// Sends `data` there and back `rounds` times, reading it in pieces of another length each time, and returns how often that allocated, or -1
	/// if something else arrived.
	private static i64 exchange(ITransport one, ITransport other, TLSCipherSuite suite, MemoryRange<u8> data, i64 rounds) {
		MemoryRange<u8> secret = MemoryRange.allocate<u8>(48);
		Vector<MemoryRange<u8>> buffers = Vector<MemoryRange<u8>>();
		// Less than a record, a byte less, just one, more than one.
		Vector<i64> sizes = [5000, 1, 16383, 16384, 32768];
		for size in sizes {
			buffers.push(MemoryRange.allocate<u8>(size));
		}
		End client = End(one, false, suite, secret);
		End server = End(other, true, suite, secret);
		i64 sum = 0;
		for (i64 i = 0; i < data.length; i += 1) {
			sum += i64(data[i]);
		}
		i64 before = 0;
		for (i64 round = 0; round <= rounds; round += 1) {
			if (round == 1) {
				before = Runtime.allocationCount();
			}
			MemoryRange<u8> into = buffers[round % buffers.length];
			client.write(data);
			if (server.read(into, data.length) != sum) {
				return -1;
			}
			server.write(data);
			if (client.read(into, data.length) != sum) {
				return -1;
			}
		}
		return Runtime.allocationCount() - before;
	}

	public static i64 inMemory(TLSCipherSuite suite, MemoryRange<u8> data, i64 rounds) {
		Slots one = Slots();
		Slots other = Slots();
		SlotTransport near = SlotTransport(one, other);
		SlotTransport far = SlotTransport(other, one);
		try {
			return RecordProbe.exchange(near, far, suite, data, rounds);
		} finally {
			near.close();
			far.close();
		}
	}

	/// As `inMemory` over sockets: both ends connect to `relay`, or to each other without one.
	public static i64 overTCP(TLSCipherSuite suite, MemoryRange<u8> data, i64 rounds, u16 relay = 0) {
		TCPListener listener = TCPListener.bind(SocketAddr.parse("127.0.0.1:0"));
		try {
			SocketAddr meeting = relay == 0 ? listener.localAddr() : SocketAddr.parse(f"127.0.0.1:{relay}");
			TCPStream one = TCPStream.connect(meeting);
			try {
				TCPStream? other = relay == 0 ? listener.accept() : TCPStream.connect(meeting);
				if (other == null) {
					throw StateError("no client");
				}
				try {
					return RecordProbe.exchange(one, other, suite, data, rounds);
				} finally {
					other.close();
				}
			} finally {
				one.close();
			}
		} finally {
			listener.close();
		}
	}

	/// Seals and opens a record of every length up to `most`, and returns how often that allocated, or -1 if one didn't come back.
	public static i64 records(TLSCipherSuite suite, i64 most) {
		MemoryRange<u8> secret = MemoryRange.allocate<u8>(48);
		MemoryRange<u8> record = MemoryRange.allocate<u8>(most + 100);
		TLSRecordCipher sender = TLSRecordCipher(suite, secret);
		try {
			TLSRecordCipher receiver = TLSRecordCipher(suite, secret);
			try {
				i64 before = Runtime.allocationCount();
				bool same = true;
				for (i64 length = 0; length <= most; length += 1) {
					record.fill(7);
					MemoryRange<u8> sealed = sender.seal(TLSContentType.ApplicationData, record, length);
					var (kind, opened) = receiver.open(sealed);
					same = same && kind == u8(TLSContentType.ApplicationData) && opened.length == length && (length == 0 || opened[0] == 7 && opened[length - 1] == 7);
				}
				return same ? Runtime.allocationCount() - before : -1;
			} finally {
				receiver.close();
			}
		} finally {
			sender.close();
		}
	}
}
"""

MAIN = """import Library.Core.Memory.Runtime;
import Library.Net.{RecordProbe, TLSWireTable, TLSWireTypes};

void main() {
	if (Runtime.arg(1) == "lengths") {
		Console.print(RecordProbe.inMemory(TLSCipherSuite.ChaCha20Poly1305Sha256, MemoryRange.allocate<u8>(40000), 5));
		return;
	}
	u16 relay = u16(Runtime.arg(1).parseI64() || 0);
	MemoryRange<u8> data = MemoryRange.allocate<u8>(16384);
	for (i64 i = 0; i < data.length; i += 1) {
		data[i] = u8((i * 7) & 0xFF);
	}
	MemoryRange<u8> short = data.subrange(0, 100);
	for suite in [TLSCipherSuite.ChaCha20Poly1305Sha256, TLSCipherSuite.Aes128GcmSha256, TLSCipherSuite.Aes256GcmSha384] {
		Console.print(f"records {RecordProbe.records(suite, 300)}, full {RecordProbe.inMemory(suite, data, 5)}, short {RecordProbe.inMemory(suite, short, 20)}, TCP {RecordProbe.overTCP(suite, data, 5)} and {RecordProbe.overTCP(suite, short, 20)}");
		Console.print(f"in pieces {RecordProbe.overTCP(suite, data, 5, relay)}");
	}
}
"""


def relay(listener: socket.socket, pairs: int) -> None:
    """Joins connections, `pairs` times two of them, and passes on what comes a piece at a time, so that a reader has to wait within each record."""
    def forward(source: socket.socket, target: socket.socket) -> None:
        target.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with contextlib.suppress(OSError):
            while piece := source.recv(3000):
                target.sendall(piece)
                time.sleep(0.001)
            target.shutdown(socket.SHUT_WR)

    def join(one: socket.socket, other: socket.socket) -> None:
        with one, other:
            back = threading.Thread(target=forward, args=(other, one), daemon=True)
            back.start()
            forward(one, other)
            back.join()

    with contextlib.suppress(OSError):
        for _ in range(pairs):
            threading.Thread(target=join, args=(listener.accept()[0], listener.accept()[0]), daemon=True).start()


class TestRecordPath(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        net = Path(shutil.copytree(ROOT / "stdlib" / "Net", cls.tmp / "Net", ignore=shutil.ignore_patterns("build")))
        (net / "RecordProbe.btrc").write_text(PROBE)
        cls.executable = cls.build("Records", MAIN, {"Library.Net": net})

    def lines(self, argument: object) -> list[str]:
        done = subprocess.run([self.executable, str(argument)], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.splitlines()

    def test_nothing_is_allocated_for_records_of_one_length(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            threading.Thread(target=relay, args=(listener, 3), daemon=True).start()
            lines = self.lines(listener.getsockname()[1])
        self.assertEqual(len(lines), 6)
        for line in lines:
            # Over TCP the memory for what comes in doubles when a part of a record already waits, once for each side. That's in the first round,
            # which doesn't count, unless the first record came in one piece.
            found = re.fullmatch(r"records 0, full 0, short 0, TCP (\d+) and (\d+)|in pieces (\d+)", line)
            self.assertIsNotNone(found, line)
            self.assertLessEqual(max(int(each) for each in found.groups() if each), 2, line)

    def test_nothing_is_allocated_for_records_of_different_lengths(self) -> None:
        self.assertEqual(self.lines("lengths"), ["0"])
