"""Published answers for the curves, HKDF and the ciphers, the inputs that have to be refused, and many lengths against a plain model.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_answers
"""

from __future__ import annotations

import random
import shutil
import socket
import ssl
import subprocess
import threading
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase, peer

ROOT = Path(__file__).resolve().parents[1]

# Runs with a copy of `Library.Crypto` whose source of random numbers always fails.
BROKEN_SOURCE = """import Library.Core.Memory.Runtime;
import Library.Crypto.{BigInt, Digest, Ed25519, Errors, NISTCurve, RSA, SecretStream, SystemRandom, X25519};
import Library.Net.{IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSServer};

string make(string what) {
	try {
		if (what == "bytes") {
			SystemRandom.bytes(1);
		} else if (what == "number") {
			SystemRandom.nextU64();
		} else if (what == "X25519") {
			X25519.generateKeyPair();
		} else if (what == "P-256") {
			NISTCurve.p256().generateKeyPair();
		} else if (what == "P-384") {
			NISTCurve.p384().generateKeyPair();
		} else if (what == "Ed25519") {
			Ed25519.generateKeyPair();
		} else if (what == "SecretStream") {
			SecretStreamPush.init(MemoryRange.allocate<u8>(32)).close();
		} else {
			SocketAddr there = SocketAddr.v4(IPv4Addr.localhost(), u16(Runtime.arg(1).parseI64() || 0));
			if (what == "client") {
				TLSConfig config = TLSConfig("localhost");
				config.verifyCertificates = false;
				TLSStream.clientOverTransport(TCPStream.connect(there), config, "localhost").close();
			} else {
				TLSServerConfig config = TLSServerConfig.fromPEMFiles(Runtime.arg(2), Runtime.arg(3));
				TLSStream.serverOverTransport(TCPStream.connect(there), config).close();
			}
		}
		return "made";
	} catch (RandomSourceError e) {
		return "no random numbers";
	} catch (IError e) {
		return e.message();
	}
}

void main() {
	for (i64 i = 4; i < Runtime.args().length; i += 1) {
		string what = Runtime.arg(i);
		Console.print(f"{what}: {make(what)}");
	}
}
"""


NO_SOURCE = """import Library.Crypto.Errors;

void fillPlatformRandom(MemoryRange<u8> out) {
	throw RandomSourceError("broken for a test");
}
"""
# Says how much it is asked for, and fills it with the numbers that the program's argument lists, one for each call.
LISTED_SOURCE = """import Library.Core.Memory.Runtime;

class Calls {
	static i64 made = 0;
}

void fillPlatformRandom(MemoryRange<u8> out) {
	Calls.made += 1;
	Console.print(out.length);
	out.fill(u8(Runtime.arg(Calls.made).parseI64() || 0));
}
"""
DRAWS_TWICE = """import Library.Crypto.{Errors, SystemRandom};

void main() {
	for (i64 i = 0; i < 2; i += 1) {
		try {
			Console.print(f"made {SystemRandom.bytes(8)[7]}");
		} catch (RandomSourceError e) {
			Console.print("refused");
		}
	}
}
"""


class TestBrokenRandomSource(LimitsTestCase):
    def test_a_source_that_gives_no_random_numbers_is_refused(self) -> None:
        crypto = Path(shutil.copytree(ROOT / "stdlib" / "Crypto", self.tmp / "Listed" / "Crypto", ignore=shutil.ignore_patterns("build")))
        for system in ("Apple", "Linux", "Web", "Windows"):
            (crypto / f"Random{system}.btrc").write_text(LISTED_SOURCE)
        program = self.build("DrawsTwice", DRAWS_TWICE, {"Library.Crypto": crypto}, uses="Core")
        # A process looks at its source once, and again only after it was refused.
        for numbers, expected in (("1 2 3 4", "32 32 8 made 3 8 made 4"), ("0 1 1 0", "32 32 refused 32 32 refused"),
                                  ("5 5 6 7 8", "32 32 refused 32 32 8 made 8"), ("0 0 0 0", "32 32 refused 32 32 refused")):
            done = subprocess.run([program, *numbers.split()], capture_output=True, text=True, timeout=KILL_AFTER, check=True)
            self.assertEqual(done.stdout.split(), expected.split(), numbers)

    def test_nothing_goes_on_without_random_numbers(self) -> None:
        copies = {}
        for name in ("Crypto", "Net"):
            copies[f"Library.{name}"] = Path(shutil.copytree(ROOT / "stdlib" / name, self.tmp / name, ignore=shutil.ignore_patterns("build")))
        for system in ("Apple", "Linux", "Web", "Windows"):
            (self.tmp / f"Crypto/Random{system}.btrc").write_text(NO_SOURCE)
        text = (self.tmp / "Net/btrc.toml").read_text()
        self.assertEqual(text.count('"Library.Crypto", '), 1)
        (self.tmp / "Net/btrc.toml").write_text(text.replace('"Library.Crypto", ', ""))
        with (self.tmp / "Net" / "btrc.toml").open("a") as file:
            file.write(f'\n[dependencies]\n"Library.Crypto" = {{ path = "{copies["Library.Crypto"]}" }}\n')
        executable = self.build("Broken", BROKEN_SOURCE, copies)
        certificate, key = self.certificate()
        sent: list[object] = []

        def reads(conn: socket.socket, done: threading.Event) -> None:
            sent.append(conn.recv(65536))

        def shakes_hands(conn: socket.socket, done: threading.Event) -> None:
            context = ssl.create_default_context(cafile=str(certificate))
            try:
                context.wrap_socket(conn, server_hostname="localhost").close()
            except ssl.SSLError as error:
                sent.append(error.reason)

        def run(port: int, *steps: str) -> list[str]:
            done = subprocess.run([executable, str(port), certificate, key, *steps], capture_output=True, text=True, timeout=KILL_AFTER, check=True)
            return done.stdout.splitlines()

        steps = ["bytes", "number", "X25519", "P-256", "P-384", "Ed25519", "SecretStream"]
        self.assertEqual(run(0, *steps), [f"{step}: no random numbers" for step in steps])
        with peer(reads) as port:
            self.assertEqual(run(port, "client"), ["client: TLS client handshake: broken for a test"])
        with peer(shakes_hands) as port:
            self.assertEqual(run(port, "server"), ["server: TLS server handshake: broken for a test"])
        self.assertEqual(sent, [bytes.fromhex("15030300020250"), "TLSV1_ALERT_INTERNAL_ERROR"])
