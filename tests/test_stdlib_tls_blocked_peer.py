"""A TLS stream whose peer has stopped reading: reads go on, nothing that has come is lost, and a stream that failed never seems to end well.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_stdlib_tls_blocked_peer
"""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from btrc.build import build
from test_net_limits import KILL_AFTER, LimitsTestCase

ROOT = Path(__file__).resolve().parents[1]

# In the package `Library.Net` itself, so that the peer can say whatever it wants. Both ends have the same keys, without a handshake.
PROGRAM = """import Library.Core.Bytes.Hex;
import Library.Crypto.Errors;
import Library.Net.{Socket, Tcp, Tls, TlsKeySchedule, TlsRecord, TlsWireTable, TlsWireTypes, Transport};
import Library.System.{Clock, Error};

/// The TCP connection below a TLS stream, which a test can also use behind the back of that stream.
class Line {
	TcpStream? tcp = null;

	void writeAll(MemoryRange<u8> data) {
		self.tcp?.writeAll(data);
	}

	void endWriting() {
		self.tcp?.shutdown(ShutdownMode.Write);
	}

	/// First writes as much as fits, then a byte at a time until not even one does, so that the next byte has to wait for the peer.
	void fill() {
		Vector<i64> sizes = [16777216, 1];
		for size in sizes {
			try {
				while (true) {
					self.tcp?.writeAllBefore(MemoryRange.allocate<u8>(size), Clock.monotonicNanos() + 200000000);
				}
			} catch (SystemError e) {}
		}
	}
}

class Wire implements ITransport {
	private TcpStream tcp;

	Wire(@closes TcpStream tcp, Line line) {
		self.tcp = tcp;
		line.tcp = self.tcp;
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

	public i64 write(MemoryRange<u8> data) {
		return self.tcp.write(data);
	}

	public void writeAll(MemoryRange<u8> data) {
		self.tcp.writeAll(data);
	}

	public i64? writeDeadline() {
		return self.tcp.writeDeadline();
	}

	public void writeAllBefore(MemoryRange<u8> data, i64? deadlineNs) {
		self.tcp.writeAllBefore(data, deadlineNs);
	}

	@realtime public bool isClosed { get => self.tcp.isClosed; }

	@closes @noThrow public void close() {
		self.tcp.close();
	}
}

void ready(TlsRecordEngine engine) {
	MemoryRange<u8> secret = MemoryRange.allocate<u8>(32);
	engine.setNegotiated(TlsCipherSuite.ChaCha20Poly1305Sha256, TlsNamedGroup.X25519);
	engine.changeWriteKey(secret);
	engine.changeReadKey(secret);
	engine.establish(secret, "", "", false);
}

string nameOf(IError error) {
	try {
		throw error;
	} catch (TlsAlertError e) {
		return f"told {tlsAlertName(e.wireAlertCode)}";
	} catch (TlsError e) {
		return tlsAlertName(u8(e.alert));
	} catch (SystemError e) {
		return e.kind == SystemErrorKind.TimedOut ? "timed out" : e.message();
	} catch (StateError e) {
		return "refused";
	} catch (IError e) {
		return e.message();
	}
}

/// What so many reads give.
string reads(TlsRecordEngine from, i64 count, i64 most = 64) {
	Vector<string> said = Vector<string>();
	for (i64 i = 0; i < count; i += 1) {
		MemoryRange<u8> data = MemoryRange.allocate<u8>(most);
		try {
			i64 n = from.read(data);
			said.push(n == 0 ? "end" : string.fromBytes(data.slice(0, n)));
		} catch (IError e) {
			said.push(nameOf(e));
		}
	}
	return string.join(said, ", ");
}

string write(TlsStream stream) {
	try {
		stream.writeText("x");
		return "written";
	} catch (IError e) {
		return nameOf(e);
	}
}

string poll(TlsStream stream, i32 timeoutMs) {
	try {
		return stream.pollReadable(timeoutMs) ? "ready" : "not ready";
	} catch (IError e) {
		return nameOf(e);
	}
}

/// Runs the case `what` with a `stream` that can't write if the case is about a full buffer, and with its `peer`, which `wire` leads to.
string act(string what, TlsStream stream, TlsRecordEngine peer, Line wire) {
	if (what == "one reply") {
		for text in ["a", "b", "c"] {
			peer.requestKeyUpdate();
			peer.writeText(text);
		}
		string got = reads(stream.engine, 3);
		i64 before = stream.keyUpdates;
		stream.writeText("x");
		stream.writeText("y");
		string there = reads(peer, 2);
		peer.writeText("d");
		stream.writeText("z");
		return f"{got}; {there}; {reads(stream.engine, 1)}; {reads(peer, 1)}; {stream.keyUpdates - before} for {before}";
	}
	if (what == "already there") {
		// Two records of the stream's own business come before the data.
		peer.requestKeyUpdate(false);
		peer.requestKeyUpdate(false);
		peer.writeText("nine bytes");
		string first = poll(stream, 0);
		peer.requestKeyUpdate(false);
		peer.requestKeyUpdate(false);
		peer.writeText("more");
		string old = reads(stream.engine, 1);
		stream.setReadTimeout(0);
		return f"{first}; {old}, {reads(stream.engine, 2)}";
	}
	if (what == "reply before the end") {
		peer.requestKeyUpdate();
		peer.writeText("a");
		string got = reads(stream.engine, 1);
		stream.closeWrite();
		return f"{got}; {reads(peer, 1)}; {peer.keyUpdates}";
	}
	if (what == "reply and request") {
		peer.requestKeyUpdate();
		peer.writeText("a");
		string got = reads(stream.engine, 1);
		stream.requestKeyUpdate();
		stream.writeText("x");
		string there = reads(peer, 1);
		peer.writeText("b");
		return f"{got}; {there}; {reads(stream.engine, 1)}; {stream.keyUpdates} and {peer.keyUpdates}";
	}
	if (what.startsWith("request")) {
		peer.requestKeyUpdate();
		if (what.endsWith("alone")) {
			string first = poll(stream, 300);
			peer.writeText("nine bytes");
			return f"{first}; {reads(stream.engine, 1)}";
		}
		peer.writeText("nine bytes");
		peer.closeWrite();
		return what.contains("poll") ? f"{poll(stream, 1000)}; {reads(stream.engine, 2)}" : reads(stream.engine, 2);
	}
	if (what == "changed record") {
		wire.writeAll(Hex.decode("1703030014" + "00".repeat(20)));
		string got = reads(stream.engine, 2);
		stream.setCloseTimeout(100);
		return got;
	}
	if (what != "alert alone") {
		peer.writeText("nine bytes");
	}
	if (what.startsWith("alert")) {
		peer.sendProtectedRecord(TlsContentType.Alert, Hex.decode("0230"));
	} else if (what == "close_notify" || what == "half read") {
		peer.closeWrite();
	} else if (what == "cut off") {
		wire.endWriting();
	}
	string first = what == "half read" ? reads(stream.engine, 1, 5) + "; " : "";
	string second = write(stream);
	if (what == "goes on") {
		peer.writeText("more");
		peer.closeWrite();
		return f"{second}; {reads(stream.engine, 4)}; {write(stream)}";
	}
	return f"{first}{second}; {reads(stream.engine, 3)}; {write(stream)}";
}

string run(string what, bool full, i32 writeTimeoutMs) {
	TcpListener listener = TcpListener.bind(SocketAddr.parse("127.0.0.1:0"));
	try {
		Line near = Line();
		Line far = Line();
		TlsStream stream = TlsStream(Wire(TcpStream.connect(listener.localAddr()), near));
		try {
			TlsRecordEngine peer = TlsRecordEngine(Wire(listener.accept(), far), true);
			try {
				if (full) {
					near.fill();
				}
				ready(stream.engine);
				ready(peer);
				peer.setReadTimeout(1000);
				stream.setReadTimeout(1000);
				stream.setWriteTimeout(writeTimeoutMs);
				i64 start = Clock.monotonicMillis();
				string said = act(what, stream, peer, far);
				i64 took = Clock.monotonicMillis() - start;
				return took < 900 ? said : f"{said} after {took} ms";
			} finally {
				peer.close();
			}
		} finally {
			stream.close();
		}
	} finally {
		listener.close();
	}
}

void main() {
	for (i64 i = 1; i + 2 < Runtime.args().length; i += 3) {
		Console.print(run(Runtime.arg(i), Runtime.arg(i + 1) == "full", i32(Runtime.arg(i + 2).parseI64() || 0)));
	}
}
"""

# What the peer has sent by the time the stream reads, polls or writes, and what comes of it. The write limit is 300 ms, or none for -1.
READING = {
    ("request", -1): "nine bytes, end",
    ("request", 300): "nine bytes, end",
    ("request, poll", -1): "ready; nine bytes, end",
    ("request, poll", 300): "ready; nine bytes, end",
    ("request alone", -1): "not ready; nine bytes",
    ("request alone", 300): "not ready; nine bytes",
    ("changed record", -1): "bad_record_mac, refused",
}
WRITING = {
    ("alert", 300): "timed out; nine bytes, told unknown_ca, refused; refused",
    ("alert alone", 300): "told unknown_ca; told unknown_ca, refused, refused; refused",
    ("close_notify", 300): "timed out; nine bytes, internal_error, internal_error; refused",
    ("cut off", 300): "timed out; nine bytes, unexpected_message, refused; refused",
    ("half read", 300): "nine ; timed out; bytes, internal_error, internal_error; refused",
    ("goes on", 300): "timed out; nine bytes, more, internal_error, internal_error; refused",
}
ANSWERING = {
    ("one reply", -1): "a, b, c; x, y; d; z; 1 for 3",
    ("reply before the end", -1): "a; end; 2",
    ("reply and request", -1): "a; x; b; 4 and 4",
}


class TestBlockedPeer(LimitsTestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        copy = Path(shutil.copytree(ROOT / "stdlib" / "Net", cls.tmp / "Net", ignore=shutil.ignore_patterns("build")))
        (copy / "Main.btrc").write_text(PROGRAM)
        made = build(copy, cls.tmp / "store", jobs=4)
        if made.diagnostics:
            raise AssertionError(made.diagnostics)
        cls.program = made.executable

    def outcomes(self, cases: dict[tuple[str, int], str], buffer: str) -> None:
        for (what, limit), wanted in cases.items():
            with self.subTest(what, limit=limit):
                done = subprocess.run([self.program, what, buffer, str(limit)], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
                self.assertEqual((done.returncode, done.stderr, done.stdout.strip()), (0, "", wanted))

    # Today "not ready; nine bytes, timed out, timed out".
    @unittest.expectedFailure
    def test_a_limit_of_zero_takes_what_is_there(self) -> None:
        self.outcomes({("already there", -1): "ready; nine bytes, more, timed out"}, "empty")

    def test_reads_never_wait_for_the_peer_to_read(self) -> None:
        self.outcomes(READING, "full")

    def test_what_came_before_a_failed_write_can_be_read(self) -> None:
        self.outcomes(WRITING, "full")

    def test_requests_for_new_keys_are_answered_with_the_next_write(self) -> None:
        self.outcomes(ANSWERING, "empty")


if __name__ == "__main__":
    unittest.main()
