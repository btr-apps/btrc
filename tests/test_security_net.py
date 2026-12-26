"""Security hardening regression tests for `Library.Net` (URL, DNS, RPC, HTTP chunked, ChannelStream).

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_security_net.py
"""

from __future__ import annotations

import unittest

from test_stdlib_system_net import _run_prog


class TestNetSecurityHardening(unittest.TestCase):
    def test_net_security_hardening_url_dns_rpc_http_and_channel(self):
        lines = _run_prog("""import Library.Core.Concurrency.Task;
import Library.Crypto.{Channel, Ed25519Keys, Errors};
import Library.Net.{ChannelStream, DNS, HTTP, HTTPClient, HTTPFraming, IPAddr, RPCReader, SocketAddr, TCP, Transport, URL};

bool urlFails(string s) {
	try { URL.parse(s); return false; } catch (FormatError e) { return true; }
}

Ed25519SigningKey chanKey(u8 b) {
	MemoryRange<u8> seed = MemoryRange.allocate<u8>(32);
	seed.fill(b);
	return Ed25519SigningKey.fromSeed(seed);
}

void main() {
	// 1. URL authority hardening: reject backslash, multiple '@', invalid host chars, and HTTP port 0.
	bool urlBad = urlFails("https://good.com\\\\@evil.com/secret")
		&& urlFails("https://a@b@evil.com/")
		&& urlFails("https://bad<host>/")
		&& urlFails("https://bad%ZZhost/")
		&& URL.tryParse("https://sub.example-1.com:8443/ok") != null
		&& URL.tryParse("http://[::1]:8080/ok") != null;
	bool portZeroRejected = false;
	MemoryTransport mt = MemoryTransport.create();
	try {
		HTTPClient.sendOverTransport(mt, HTTPMethod.Get, "http://example.com:0/");
	} catch (FormatError e) {
		portZeroRejected = true;
	} finally {
		mt.close();
	}
	Console.print(urlBad && portZeroRejected);

	// 2. DNS compression pointer validation: reject header (<12), forward, and loop pointers.
	MemoryRange<u8> q = DNS.encodeQuery("example.com", 0x2222, 1);
	MemoryRange<u8> ans = MemoryRange.allocate<u8>(q.length + 16);
	for (i64 i = 0; i < q.length; i += 1) { ans[i] = q[i]; }
	ans[2] = 0x81; ans[3] = 0x80; ans[7] = 1;
	i64 o = q.length;
	ans[o + 2] = 0; ans[o + 3] = 1; ans[o + 4] = 0; ans[o + 5] = 1; ans[o + 10] = 0; ans[o + 11] = 4;
	ans[o + 12] = 1; ans[o + 13] = 2; ans[o + 14] = 3; ans[o + 15] = 4;
	ans[o] = 0xC0; ans[o + 1] = 0;
	bool ptrHeaderRej = DNS.decodeARecords(ans, u16(0x2222)).length == 0;
	ans[o] = 0xC0; ans[o + 1] = u8(o);
	bool ptrSelfRej = DNS.decodeARecords(ans, u16(0x2222)).length == 0;
	ans[o] = 0xC0; ans[o + 1] = 12;
	bool ptrValidOk = DNS.decodeARecords(ans, u16(0x2222)).length == 1;
	Console.print(ptrHeaderRej && ptrSelfRej && ptrValidOk);

	// 3. RPC framing hardening: raw first-line header limit, strict empty terminator, and no CR/LF in line framing.
	RPCDecoder d1 = RPCDecoder();
	string hugeHeader = " ".repeat(20000) + "Content-Length: 2\\r\\n\\r\\n{}";
	MemoryRange<u8> hBytes = hugeHeader.toBytes();
	d1.room().copyFrom(hBytes);
	d1.add(hBytes.length);
	bool rpcHugeRej = false;
	try { d1.next(); } catch (FormatError e) { rpcHugeRej = true; }

	RPCDecoder d2 = RPCDecoder();
	MemoryRange<u8> wsTerm = "Content-Length: 2\\r\\n   \\r\\n{}".toBytes();
	d2.room().copyFrom(wsTerm);
	d2.add(wsTerm.length);
	bool rpcWsTermRej = false;
	try { d2.next(); } catch (FormatError e) { rpcWsTermRej = true; }

	bool rpcNewlineRej = false;
	try { RPCReader.framed("{\\"a\\":1}\\n{\\"b\\":2}", false); } catch (InvalidArgumentError e) { rpcNewlineRej = true; }
	Console.print(rpcHugeRej && rpcWsTermRej && rpcNewlineRej);

	// 4. HTTP cumulative chunk extension cap enforced across chunks.
	MemoryTransport ht = MemoryTransport.create();
	try {
		string chunk = "1;" + "a".repeat(80) + "\\r\\nx\\r\\n";
		string resp = "HTTP/1.1 200 OK\\r\\nTransfer-Encoding: chunked\\r\\n\\r\\n" + chunk.repeat(4) + "0\\r\\n\\r\\n";
		ht.injectIncoming(resp.toBytes());
		HTTPClientConfig cfg = HTTPClientConfig();
		cfg.maxTrailerBytes = 200;
		bool extRej = false;
		try {
			HTTPClient.sendOverTransport(ht, HTTPMethod.Get, "http://example.com/", config = cfg);
		} catch (FormatError e) {
			extRej = true;
		}
		Console.print(extRej);
	} finally {
		ht.close();
	}

	// 5. ChannelStream caps consecutive Rekeyed frames without data.
	TCPListener chanListen = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
	bool rekeyLimitHit = false;
	try {
		u16 port = chanListen.localAddr().port;
		VoidTask cliTask = spawn(() => {
			Ed25519SigningKey ck = chanKey(1);
			Ed25519SigningKey sk = chanKey(2);
			TrustedKeys ct = TrustedKeys();
			ct.add("srv", sk.publicKey());
			TCPStream rawCli = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), 5000);
			ChannelStream cc = ChannelStream.client(rawCli, ck, ct, 5000);
			try {
				for (i64 r = 0; r < 10; r += 1) {
					cc.rekey();
				}
			} catch (IError ignored) {} finally {
				cc.close();
			}
		});
		try {
			Ed25519SigningKey ck = chanKey(1);
			Ed25519SigningKey sk = chanKey(2);
			TrustedKeys st = TrustedKeys();
			st.add("cli", ck.publicKey());
			TCPStream? rawSrv = chanListen.accept();
			if (rawSrv == null) {
				throw StateError("no client");
			}
			ChannelStream cs = ChannelStream.server(rawSrv, sk, st, 5000);
			try {
				cs.receive();
			} catch (AuthenticationError e) {
				rekeyLimitHit = cs.isClosed;
			} finally {
				cs.close();
			}
		} finally {
			cliTask.join();
		}
	} finally {
		chanListen.close();
	}
	Console.print(rekeyLimitHit);
}
""", deps=("Library.Core", "Library.Crypto", "Library.System", "Library.Net"))
        self.assertEqual(lines, ["true"] * 5)


if __name__ == "__main__":
    unittest.main()
