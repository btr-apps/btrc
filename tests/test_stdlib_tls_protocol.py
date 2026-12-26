"""TLS 1.3 against scripted peers that keep to RFC 8446 except in one place, seen from both sides of the wire.

The programs are built inside a copy of Library.Net, so that a scripted peer can use the package's own record layer and messages.

    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls_protocol.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from btrc.build import build  # noqa: E402
from test_stdlib_tls import _find_openssl3, _generate_tls_pki  # noqa: E402

PEERS = """//! Scripted TLS peers for tests/test_stdlib_tls_protocol.py.

import Library.Core.Bytes.{Bytes, ByteWriter, Hex};
import Library.Crypto.ConstantTime;
import Library.Crypto.Errors;
import Library.Crypto.SystemRandom;
import Library.Crypto.X509Identity;
import Library.Net.{TLS, TLSConfig, TLSHandshake, TLSKeySchedule, TLSRecord, TLSServer, TLSTerms, TLSWireCodec, TLSWireTable, TLSWireTypes, Transport, TrustStore};

/// A peer that acts whenever the side under test has read everything there is.
interface IScript {
	void turn();
}

/// How fast the wire is.
class Pace {
	/// From now on every other read ends in a time-out, and the rest bring three bytes at most.
	bool dribbles = false;
}

/// The transport of the side under test.
class Turns implements ITransport {
	private MemoryTransport wire;
	private IScript script;
	private Pace pace;
	private bool pauses = false;

	Turns(MemoryTransport wire, IScript script, Pace pace = Pace()) {
		self.pace = pace;
		self.wire = wire;
		self.script = script;
	}

	public i64 read(MemoryRange<u8> buffer) {
		if (self.pace.dribbles) {
			self.pauses = !self.pauses;
			if (self.pauses) {
				throw PlatformError("Turns.read", kind = ErrorKind.TimedOut, detail = "nothing yet");
			}
			return self.wire.read(buffer.subrange(0, Math.min(buffer.length, 3)));
		}
		if (self.wire.inboundAvailable == 0) {
			self.script.turn();
		}
		return self.wire.read(buffer);
	}

	public i64? readDeadline() {
		return null;
	}

	public i64 readBefore(MemoryRange<u8> buffer, i64? deadlineNs) {
		return self.read(buffer);
	}

	public i64 write(const MemoryRange<u8> data) {
		return self.wire.write(data);
	}

	public void writeAll(const MemoryRange<u8> data) {
		self.wire.writeAll(data);
	}

	public i64? writeDeadline() {
		return null;
	}

	public void writeAllBefore(const MemoryRange<u8> data, i64? deadlineNs) {
		self.wire.writeAll(data);
	}

	public i64? readNow(MemoryRange<u8> buffer) { return self.readBefore(buffer, null); }
	public (i64, bool) writeNow(const MemoryRange<u8> data) { return self.writeUntilReadable(data, null); }
	public (i64, bool) writeUntilReadable(const MemoryRange<u8> data, i64? deadlineNs) {
		self.writeAllBefore(data, deadlineNs);
		return (data.length, true);
	}

	@realtime public bool isClosed { get => self.wire.isClosed; }

	@closes @noThrow public void close() {
		self.wire.close();
	}
}

MemoryRange<u8> joined(MemoryRange<u8> a, MemoryRange<u8> b) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(a.length + b.length);
	out.copyRange(0, a, 0, a.length);
	out.copyRange(a.length, b, 0, b.length);
	return out;
}

/// The extensions of a message, and what comes before them.
class Extensions {
	private u8 kind;
	private MemoryRange<u8> head;
	private Vector<(u16, MemoryRange<u8>)> entries;

	Extensions(MemoryRange<u8> message, i64 offset) {
		self.kind = message[0];
		self.head = message.subrange(4, offset - 4);
		self.entries = Vector<(u16, MemoryRange<u8>)>();
		i64 at = offset + 2;
		while (at < message.length) {
			i64 length = i64(Bytes.readU16BE(message, at + 2));
			self.entries.push((Bytes.readU16BE(message, at), message.subrange(at + 4, length)));
			at += 4 + length;
		}
	}

	static Extensions ofClientHello(MemoryRange<u8> message) {
		i64 at = 38 + 1 + i64(message[38]);
		at += 2 + i64(Bytes.readU16BE(message, at));
		return Extensions(message, at + 1 + i64(message[at]));
	}

	static Extensions ofServerHello(MemoryRange<u8> message) {
		return Extensions(message, 38 + 1 + i64(message[38]) + 3);
	}

	void drop(u16 kind) {
		Vector<(u16, MemoryRange<u8>)> kept = Vector<(u16, MemoryRange<u8>)>();
		for entry in self.entries {
			var (k, data) = entry;
			if (k != kind) {
				kept.push((k, data));
			}
		}
		self.entries = kept;
	}

	void add(u16 kind, string hex) {
		self.entries.push((kind, Hex.decode(hex)));
	}

	void repeatFirst() {
		self.entries.push(self.entries[0]);
	}

	MemoryRange<u8> message() {
		ByteWriter list = ByteWriter(512);
		for entry in self.entries {
			var (k, data) = entry;
			list.writeU16BE(k);
			list.writeU16BE(u16(data.length));
			list.writeBytes(data);
		}
		ByteWriter body = ByteWriter(512);
		body.writeBytes(self.head);
		body.writeU16BE(u16(list.toMemoryRange().length));
		body.writeBytes(list.toMemoryRange());
		MemoryRange<u8> bytes = body.toMemoryRange();
		return joined(headed(self.kind, bytes.length), bytes);
	}
}

MemoryRange<u8> headed(u8 kind, i64 length) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(4);
	out[0] = kind;
	out[2] = u8((length >> 8) & 0xFF);
	out[3] = u8(length & 0xFF);
	return out;
}

/// What both scripted peers share: a way to write raw bytes, and what the other side has said at the end.
class Peer extends TLSHandshake {
	string twist;
	MemoryTransport raw;
	MemoryRange<u8> otherAppSecret;
	bool keysChanged = false;
	bool finished = false;
	string saw = "nothing";

	Peer(MemoryTransport other, bool isServer, string twist) {
		super(TLSRecordEngine(other.makePeer(), isServer), TLSCipherSuite.ChaCha20Poly1305Sha256);
		self.twist = twist;
		self.raw = other.makePeer();
		self.otherAppSecret = MemoryRange.allocate<u8>(0);
	}

	void rawHex(string hex) {
		self.raw.writeAll(Hex.decode(hex));
	}

	void finishedWith(MemoryRange<u8> secret) {
		if (self.twist == "tampered Finished") {
			MemoryRange<u8> verifyData = TLSKeySchedule.computeFinishedVerifyData(self.hashAlgo, secret, self.transcriptHash());
			verifyData[5] ^= 1;
			self.send(TLSWireCodec.frameHandshake(TLSHandshakeType.Finished, verifyData));
			return;
		}
		self.sendFinished(secret);
	}

	/// Sends `text` in a record of which one bit was changed on the way.
	void sendChanged(MemoryRange<u8> secret, string text) {
		TLSRecordCipher cipher = TLSRecordCipher(self.suite, secret);
		try {
			MemoryRange<u8> record = MemoryRange.allocate<u8>(5 + text.length + 17);
			record.copyRange(5, text.toBytes(), 0, text.length);
			MemoryRange<u8> sealed = cipher.seal(TLSContentType.ApplicationData, record, text.length);
			sealed[6] ^= 1;
			self.raw.writeAll(sealed);
		} finally {
			cipher.close();
		}
	}

	/// Reads the rest of what the other side has sent, down to its alert. The script acts first if it hasn't had its last turn.
	void readToEnd(IScript? script = null) {
		try {
			script?.turn();
			while (!self.finished) {
				var (kind, _, _) = self.stream.readNextHandshakeMessage();
				if (kind == u8(TLSHandshakeType.Finished)) {
					self.finished = true;
					self.stream.changeReadKey(self.otherAppSecret);
				}
			}
			MemoryRange<u8> data = MemoryRange.allocate<u8>(64);
			while (self.stream.read(data) > 0) {}
			self.saw = "close_notify";
		} catch (TLSAlertError e) {
			self.saw = tlsAlertName(e.wireAlertCode);
		} catch (IError e) {
			self.saw = "no alert";
		}
	}
}

class ScriptedServer extends Peer implements IScript {
	private X509Identity identity;
	private bool answered = false;

	ScriptedServer(MemoryTransport other, X509Identity identity, string twist) {
		super(other, true, twist);
		self.identity = identity;
	}

	public void turn() {
		if (self.answered) {
			return;
		}
		var (kind, message, body) = self.stream.readNextHandshakeMessage();
		self.stream.expectChangeCipherSpec();
		ParsedClientHello hello = TLSWireCodec.parseClientHello(body);
		if (self.twist == "second retry") {
			MemoryRange<u8> retry = TLSWireCodec.buildServerHello(TLSWireCodec.hrrSentinelRandom(), hello.legacySessionId, self.suite, null, null, Hex.decode("0102"));
			self.stream.sendPlaintextRecord(TLSContentType.Handshake, retry);
			return;
		}
		self.answered = true;
		self.transcript.update(message);
		self.answer(hello);
	}

	private void answer(ParsedClientHello hello) {
		if (self.twist == "ChangeCipherSpec first") {
			self.rawHex("140303000101");
		} else if (self.twist == "32 ChangeCipherSpec" || self.twist == "33 ChangeCipherSpec") {
			for (i64 i = 0; i < (self.twist == "32 ChangeCipherSpec" ? 32 : 33); i += 1) {
				self.rawHex("140303000101");
			}
		} else if (self.twist == "ChangeCipherSpec of 2") {
			self.rawHex("140303000102");
		} else if (self.twist == "long plaintext record") {
			self.rawHex("1603034001");
			self.raw.writeAll(MemoryRange.allocate<u8>(16385));
		} else if (self.twist == "HTTP") {
			self.raw.writeAll("HTTP/1.1 400 Bad Request".toBytes());
		} else if (self.twist == "refused") {
			self.rawHex("15030300020246");
		}
		ECDHEKeyExchange kex = ECDHEKeyExchange.generate(TLSNamedGroup.X25519);
		try {
			var (group, share) = hello.keyShares[0];
			MemoryRange<u8> sharedSecret = kex.decapsulate(share);
			MemoryRange<u8> sid = hello.legacySessionId.clone();
			if (self.twist == "other session id") {
				sid[0] ^= 1;
			}
			Extensions parts = Extensions.ofServerHello(TLSWireCodec.buildServerHello(SystemRandom.bytes(32), sid, self.suite, group, kex.publicKey(), null));
			if (self.twist == "TLS 1.2") {
				parts.drop(43);
				parts.drop(51);
			} else if (self.twist == "version that wasn't offered") {
				parts.drop(43);
				parts.add(43, "0305");
			} else if (self.twist == "cookie in ServerHello") {
				parts.add(44, "00020102");
			} else if (self.twist == "extension twice") {
				parts.repeatFirst();
			}
			MemoryRange<u8> message = parts.message();
			self.transcript.update(message);
			self.stream.sendPlaintextRecord(TLSContentType.Handshake, message, self.twist == "other record version" ? 0x0301 : 0x0303);
			TLSKeySchedule ks = TLSKeySchedule(self.suite);
			try {
				var (clientSecret, serverSecret) = ks.deriveHandshakeSecrets(sharedSecret, self.transcriptHash());
				self.stream.setNegotiated(self.suite, group);
				self.stream.changeReadKey(clientSecret);
				self.stream.changeWriteKey(serverSecret);
				self.keysChanged = true;
				self.flight(serverSecret);
				var (clientAppSecret, serverAppSecret, _) = ks.deriveApplicationSecretsWithExporter(self.transcriptHash());
				self.otherAppSecret = clientAppSecret;
				self.stream.changeWriteKey(serverAppSecret);
				self.data(serverAppSecret);
			} finally {
				ks.close();
			}
		} finally {
			kex.close();
		}
	}

	private void flight(MemoryRange<u8> serverSecret) {
		Extensions parts = Extensions(TLSWireCodec.buildEncryptedExtensions(""), 4);
		if (self.twist == "key_share in EncryptedExtensions") {
			parts.add(51, "001d");
		} else if (self.twist == "unknown extension") {
			parts.add(0x1234, "");
		}
		MemoryRange<u8> extensions = parts.message();
		if (self.twist == "ChangeCipherSpec inside a message") {
			self.stream.sendProtectedRecord(TLSContentType.Handshake, extensions.subrange(0, 3));
			self.rawHex("140303000101");
			self.stream.sendProtectedRecord(TLSContentType.Handshake, extensions.sliceFrom(3));
			self.transcript.update(extensions);
		} else if (self.twist == "message in small records") {
			for (i64 i = 0; i < extensions.length; i += 1) {
				self.stream.sendProtectedRecord(TLSContentType.Handshake, extensions.subrange(i, 1));
			}
			self.transcript.update(extensions);
		} else {
			self.send(extensions);
		}
		if (self.twist == "empty handshake record") {
			self.stream.sendProtectedRecord(TLSContentType.Handshake, MemoryRange.allocate<u8>(0));
		} else if (self.twist == "context in CertificateRequest") {
			self.send(TLSWireCodec.buildCertificateRequest(Hex.decode("01")));
		} else if (self.twist == "asks for a certificate") {
			self.send(TLSWireCodec.buildCertificateRequest(MemoryRange.allocate<u8>(0)));
		}
		self.send(TLSWireCodec.buildCertificate(MemoryRange.allocate<u8>(0), self.identity.chainDER));
		TLSSignatureScheme scheme = TLSSignatureScheme.EcdsaSecp256r1Sha256;
		if (self.twist == "signature for the other side") {
			self.sendCertificateVerify(TLSServerTerms(TLSServerConfig(self.identity)), scheme, false);
		} else {
			self.sendCertificateVerify(TLSServerTerms(TLSServerConfig(self.identity)), scheme, true);
		}
		self.finishedWith(serverSecret);
	}

	private void ticket() {
		self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("0400000f00000e100000000001010001aa0000"));
	}

	private void data(MemoryRange<u8> secret) {
		if (self.twist == "ChangeCipherSpec after Finished") {
			self.rawHex("140303000101");
		} else if (self.twist == "33 tickets") {
			for (i64 i = 0; i < 33; i += 1) {
				self.ticket();
			}
		} else if (self.twist == "40 tickets with data between them") {
			for (i64 i = 0; i < 40; i += 1) {
				self.ticket();
				self.stream.writeAll(".".toBytes());
			}
		} else if (self.twist == "changed record") {
			self.sendChanged(secret, "hello");
			return;
		} else if (self.twist == "long record") {
			self.rawHex("1703034101");
			self.raw.writeAll(MemoryRange.allocate<u8>(16641));
		} else if (self.twist == "KeyUpdate of 2") {
			self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("1800000102"));
		} else if (self.twist == "8 KeyUpdates" || self.twist == "9 KeyUpdates") {
			for (i64 i = 0; i < (self.twist == "8 KeyUpdates" ? 8 : 9); i += 1) {
				self.stream.requestKeyUpdate(false);
			}
		} else if (self.twist == "close_notify") {
			self.stream.closeWrite();
			return;
		} else if (self.twist == "plaintext alert after Finished") {
			self.rawHex("1503030002022f");
			return;
		} else if (self.twist == "fragmented bogus post-handshake") {
			self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("01"));
			self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("00"));
			self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("01"));
			self.stream.sendProtectedRecord(TLSContentType.Handshake, Hex.decode("00"));
			return;
		} else if (self.twist == "cut off") {
			return;
		} else if (self.twist == "refuses the certificate") {
			self.stream.sendProtectedRecord(TLSContentType.Alert, Hex.decode("0230"));
			return;
		}
		self.stream.writeAll("hello".toBytes());
	}
}

class ScriptedClient extends Peer implements IScript {
	private ECDHEKeyExchange kex;
	private TLSNamedGroup group = TLSNamedGroup.X25519;
	private MemoryRange<u8> sessionId;
	private Optional<const MemoryRange<u8>> cookie = null;
	private i64 turns = 0;
	bool retried = false;
	string asked = "";

	ScriptedClient(MemoryTransport other, string twist) {
		super(other, false, twist);
		self.kex = ECDHEKeyExchange.generate(TLSNamedGroup.X25519);
		self.sessionId = SystemRandom.bytes(32);
	}

	public void turn() {
		self.turns += 1;
		if (self.turns == 1) {
			if (self.twist == "ChangeCipherSpec before ClientHello") {
				self.rawHex("140303000101");
			}
			self.hello();
			self.stream.expectChangeCipherSpec();
			if (self.twist.startsWith("early data")) {
				self.rawHex("1703030014000102030405060708090a0b0c0d0e0f10111213");
				self.rawHex("1703030014000102030405060708090a0b0c0d0e0f10111213");
			}
			if (self.twist == "early data over the limit") {
				for (i64 i = 0; i < 2; i += 1) {
					self.rawHex("1703032001");
					self.raw.writeAll(MemoryRange.allocate<u8>(8193));
				}
			}
		} else if (!self.keysChanged) {
			self.answer();
		}
	}

	/// A key share for `group`, as hexadecimal digits.
	private static string shareOf(TLSNamedGroup group, MemoryRange<u8> key) {
		ByteWriter out = ByteWriter(4 + key.length);
		out.writeU16BE(u16(group));
		out.writeU16BE(u16(key.length));
		out.writeBytes(key);
		return Hex.encode(out.toMemoryRange());
	}

	private void hello() {
		bool again = self.retried;
		Vector<TLSNamedGroup> groups = [TLSNamedGroup.X25519, TLSNamedGroup.Secp384r1];
		var (built, _) = TLSWireCodec.buildClientHello(SystemRandom.bytes(32), self.sessionId, "localhost", [self.suite], groups, Vector<string>(), self.group, self.kex.publicKey(), self.cookie, false);
		Extensions parts = Extensions.ofClientHello(built);
		string t = self.twist;
		if (t == "no key_share") {
			parts.drop(51);
		} else if (t == "no supported_groups") {
			parts.drop(10);
		} else if (t == "no signature_algorithms") {
			parts.drop(13);
		} else if (t == "TLS 1.2 only") {
			parts.drop(43);
		} else if (t == "extension twice") {
			parts.repeatFirst();
		} else if (t == "oid_filters in ClientHello") {
			parts.add(48, "0000");
		} else if (t == "pre-shared key") {
			parts.add(41, "0000");
		} else if (t == "pre-shared key isn't last") {
			parts.drop(45);
			parts.add(41, "0000");
			parts.add(45, "0101");
		} else if (t == "pre-shared key without modes") {
			parts.drop(45);
			parts.add(41, "0000");
		} else if (t == "reserved protocol names") {
			parts.add(16, "0006" + "02fafa" + "026832");
		} else if (t == "other protocol names") {
			parts.add(16, "0004" + "03666f6f");
		} else if (t == "server name that isn't ASCII") {
			parts.drop(0);
			parts.add(0, "0005" + "000002" + "c3a9");
		} else if (t == "share of zero") {
			parts.drop(51);
			parts.add(51, "0024" + "001d0020" + "00".repeat(32));
		} else if (t == "two shares" || (t == "keeps its share" && again)) {
			TLSNamedGroup second = self.group == TLSNamedGroup.X25519 ? TLSNamedGroup.Secp384r1 : TLSNamedGroup.X25519;
			ECDHEKeyExchange other = ECDHEKeyExchange.generate(second);
			try {
				string shares = ScriptedClient.shareOf(self.group, self.kex.publicKey()) + ScriptedClient.shareOf(second, other.publicKey());
				parts.drop(51);
				parts.add(51, "0089" + shares);
			} finally {
				other.close();
			}
		} else if (t == "changed cookie" && again) {
			parts.drop(44);
			parts.add(44, "00020102");
		}
		if ((t.startsWith("early data") && !again && t != "early data unannounced") || t == "early data in both") {
			parts.add(42, "");
		}
		MemoryRange<u8> message = parts.message();
		if (t == "legacy version 0x0304") {
			message[5] = 4;
		} else if (t == "SSL 3.0") {
			message[5] = 0;
		} else if (t == "no extensions") {
			message = built.subrange(0, 4 + 2 + 32 + 33 + 4 + 2);
			message[3] = u8(message.length - 4);
			message[2] = 0;
		}
		self.transcript.update(message);
		self.stream.sendPlaintextRecord(TLSContentType.Handshake, message);
	}

	private void answer() {
		var (kind, message, body) = self.stream.readNextHandshakeMessage();
		ParsedServerHello hello = TLSWireCodec.parseServerHello(body);
		if (hello.isHelloRetryRequest) {
			self.retried = true;
			self.transcript.replaceWithMessageHash(self.hashAlgo);
			self.transcript.update(message);
			self.cookie = hello.cookie;
			TLSNamedGroup? asked = hello.selectedGroup;
			self.asked = asked == null ? "only a cookie" : "a share";
			if (asked != null) {
				self.group = asked;
				self.kex.close();
				self.kex = ECDHEKeyExchange.generate(asked);
			}
			self.hello();
			return;
		}
		self.transcript.update(message);
		const MemoryRange<u8>? share = hello.peerKeyShare;
		if (share == null) {
			throw StateError("no share");
		}
		TLSKeySchedule ks = TLSKeySchedule(self.suite);
		try {
			var (clientSecret, serverSecret) = ks.deriveHandshakeSecrets(self.kex.decapsulate(share), self.transcriptHash());
			self.stream.setNegotiated(self.suite, self.group);
			self.stream.changeReadKey(serverSecret);
			self.stream.changeWriteKey(clientSecret);
			bool asked = false;
			u8 next = 0;
			while (next != u8(TLSHandshakeType.Finished)) {
				var (k, m, _) = self.stream.readNextHandshakeMessage();
				self.transcript.update(m);
				asked = asked || k == u8(TLSHandshakeType.CertificateRequest);
				next = k;
			}
			var (clientAppSecret, serverAppSecret, _) = ks.deriveApplicationSecretsWithExporter(self.transcriptHash());
			// The server has sent its Finished, so everything it says from here on, alerts included, is under its application key.
			self.stream.changeReadKey(serverAppSecret);
			self.keysChanged = true;
			self.finished = true;
			self.rawHex("140303000101");
			if (asked) {
				self.send(TLSWireCodec.buildCertificate(MemoryRange.allocate<u8>(0), Vector<const MemoryRange<u8>>()));
			}
			self.finishedWith(clientSecret);
			self.stream.changeWriteKey(clientAppSecret);
			self.stream.writeAll("hello".toBytes());
		} finally {
			ks.close();
		}
	}
}

string outcomeOf(TLSStream stream) {
	MemoryRange<u8> data = MemoryRange.allocate<u8>(64);
	string text = "";
	while (text.length < 5) {
		i64 n = stream.read(data);
		if (n == 0) {
			return text + "end";
		}
		string part = string.fromBytes(data.subrange(0, n));
		if (part != ".") {
			text += part;
		}
	}
	return text;
}

string nameOf(TLSError error) {
	try {
		throw error;
	} catch (TLSAlertError e) {
		return f"told {tlsAlertName(e.wireAlertCode)}";
	} catch (TLSError e) {
		return tlsAlertName(u8(e.alert));
	}
}
"""

CLIENT = """import Library.Core.Memory.Runtime;
import Library.Crypto.X509Identity;
import Library.Net.{TLS, TLSConfig, TLSHandshake, TLSKeySchedule, TlsPeers, TLSRecord, TLSServer, TLSWireCodec, TLSWireTable, TLSWireTypes, Transport, TrustStore};
import Library.System.File;

void run(string name, string twist, TLSConfig config, X509Identity identity, string serverName = "localhost") {
	MemoryTransport mine = MemoryTransport.create();
	try {
		ScriptedServer peer = ScriptedServer(mine, identity, twist);
		string outcome = "";
		try {
			TLSStream stream = TLSStream.clientOverTransport(Turns(mine, peer), config, serverName);
			try {
				outcome = outcomeOf(stream);
				outcome += stream.peerCertificate != null ? ", verified" : "";
				outcome += stream.unverifiedPeerCertificate != null ? ", unverified" : "";
			} finally {
				stream.close();
			}
		} catch (TLSError e) {
			outcome = nameOf(e);
		}
		peer.readToEnd();
		Console.print(f"{name}: {outcome}; the server sees {peer.saw}");
	} finally {
		mine.close();
	}
}

/// A server that refuses a client says so and closes, so the client's next write fails although the reason is there to be read.
void writeAfterRefusal(TLSConfig config, X509Identity identity) {
	MemoryTransport mine = MemoryTransport.create();
	try {
		ScriptedServer peer = ScriptedServer(mine, identity, "refuses the certificate");
		TLSStream stream = TLSStream.clientOverTransport(Turns(mine, peer), config, "localhost");
		try {
			mine.setFailOnWrite(true);
			stream.writeText("request");
			Console.print("write after a refusal: nothing");
		} catch (TLSError e) {
			Console.print(f"write after a refusal: {nameOf(e)}");
		} catch (IError e) {
			Console.print(f"write after a refusal: {e.message()}");
		} finally {
			stream.close();
		}
	} finally {
		mine.close();
	}
}

/// Reads that time out in the middle of a record leave the stream as it was.
void readInParts(TLSConfig config, X509Identity identity) {
	MemoryTransport mine = MemoryTransport.create();
	try {
		ScriptedServer peer = ScriptedServer(mine, identity, "waits");
		Pace pace = Pace();
		TLSStream stream = TLSStream.clientOverTransport(Turns(mine, peer, pace), config, "localhost");
		try {
			outcomeOf(stream);
			peer.stream.writeAll("in parts".toBytes());
			pace.dribbles = true;
			i64 timeOuts = 0;
			MemoryRange<u8> data = MemoryRange.allocate<u8>(64);
			while (true) {
				try {
					i64 n = stream.read(data);
					Console.print(f"read in parts: {string.fromBytes(data.subrange(0, n))} after {timeOuts} time-outs");
					break;
				} catch (PlatformError e) {
					timeOuts += 1;
				}
			}
		} finally {
			stream.close();
		}
	} finally {
		mine.close();
	}
}

void main() {
	X509Identity identity = X509Identity.fromPEM(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2)));
	TLSConfig config = TLSConfig.withPinnedRootPEM("localhost", File.readText(Runtime.arg(3)));
	Vector<string> twists = [TWISTS];
	for twist in twists {
		run(twist, twist, config, identity);
	}
	TLSConfig unchecked = TLSConfig("localhost");
	unchecked.verifyCertificates = false;
	run("nobody checks", "none", unchecked, identity);
	TLSConfig late = TLSConfig.withPinnedRootPEM("localhost", File.readText(Runtime.arg(3)));
	late.verificationTimeUnix = 4102444800;
	run("in the year 2100", "none", late, identity);
	run("another root", "none", TLSConfig.withPinnedRootPEM("localhost", File.readText(Runtime.arg(4))), identity);
	run("another name", "none", config, identity, "example.org");
	writeAfterRefusal(config, identity);
	readInParts(config, identity);
}
"""

SERVER = """import Library.Core.Memory.Runtime;
import Library.Net.{TLS, TLSConfig, TLSHandshake, TLSKeySchedule, TlsPeers, TLSRecord, TLSServer, TLSWireCodec, TLSWireTable, TLSWireTypes, Transport, TrustStore};
import Library.System.File;

void run(string name, string twist, TLSServerConfig config) {
	MemoryTransport mine = MemoryTransport.create();
	try {
		ScriptedClient peer = ScriptedClient(mine, twist);
		string outcome = "";
		try {
			TLSStream stream = TLSServer.handshakeOverTransport(Turns(mine, peer), config);
			try {
				outcome = outcomeOf(stream);
				outcome += stream.usedHelloRetryRequest ? f", retried for {peer.asked}" : "";
				outcome += stream.alpnProtocol.isEmpty ? "" : ", " + stream.alpnProtocol;
			} finally {
				stream.close();
			}
		} catch (TLSError e) {
			outcome = nameOf(e);
		}
		peer.readToEnd(peer);
		Console.print(f"{name}: {outcome}; the client sees {peer.saw}");
	} finally {
		mine.close();
	}
}

TLSServerConfig fresh() {
	TLSServerConfig config = TLSServerConfig.fromPEM(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2)));
	config.alpnProtocols = ["h2"];
	return config;
}

void main() {
	Vector<string> twists = [TWISTS];
	for twist in twists {
		run(twist, twist, fresh());
	}
	TLSServerConfig other = fresh();
	other.supportedGroups = [TLSNamedGroup.Secp384r1];
	run("early data before a retry", "early data", other);
	run("early data after a retry", "early data in both", other);
	run("changed cookie", "changed cookie", other);
	run("retry for the share", "none", other);
	TLSServerConfig always = fresh();
	always.alwaysRetries = true;
	run("retry without a change", "none", always);
	run("retry with two shares", "two shares", always);
	run("another share than asked for", "keeps its share", other);
	TLSServerConfig prefers = fresh();
	prefers.supportedGroups = [TLSNamedGroup.Secp384r1, TLSNamedGroup.X25519];
	run("prefers a group without a share", "none", prefers);
	TLSServerConfig mutual = fresh();
	mutual.clientTrustStore = TrustStore.fromPEM(File.readText(Runtime.arg(3)));
	mutual.requireClientCert = true;
	run("no client certificate", "none", mutual);
}
"""

# What the client under test does and what the scripted server sees, for each way in which the server leaves the standard.
AS_CLIENT = {
    "none": "hello, verified; the server sees close_notify",
    "ChangeCipherSpec first": "hello, verified; the server sees close_notify",
    "32 ChangeCipherSpec": "hello, verified; the server sees close_notify",
    "33 ChangeCipherSpec": "unexpected_message; the server sees unexpected_message",
    "ChangeCipherSpec of 2": "unexpected_message; the server sees unexpected_message",
    "ChangeCipherSpec inside a message": "unexpected_message; the server sees unexpected_message",
    "ChangeCipherSpec after Finished": "unexpected_message; the server sees unexpected_message",
    "message in small records": "hello, verified; the server sees close_notify",
    "long plaintext record": "record_overflow; the server sees record_overflow",
    "long record": "record_overflow; the server sees record_overflow",
    "HTTP": "unexpected_message; the server sees unexpected_message",
    "refused": "told protocol_version; the server sees no alert",
    "other session id": "illegal_parameter; the server sees illegal_parameter",
    "other record version": "hello, verified; the server sees close_notify",
    "TLS 1.2": "protocol_version; the server sees protocol_version",
    "version that wasn't offered": "illegal_parameter; the server sees illegal_parameter",
    "cookie in ServerHello": "illegal_parameter; the server sees illegal_parameter",
    "extension twice": "illegal_parameter; the server sees illegal_parameter",
    "second retry": "unexpected_message; the server sees unexpected_message",
    "key_share in EncryptedExtensions": "illegal_parameter; the server sees illegal_parameter",
    "unknown extension": "unsupported_extension; the server sees unsupported_extension",
    "empty handshake record": "unexpected_message; the server sees unexpected_message",
    "context in CertificateRequest": "illegal_parameter; the server sees illegal_parameter",
    "asks for a certificate": "hello, verified; the server sees close_notify",
    "signature for the other side": "decrypt_error; the server sees decrypt_error",
    "tampered Finished": "decrypt_error; the server sees decrypt_error",
    "33 tickets": "unexpected_message; the server sees unexpected_message",
    "40 tickets with data between them": "hello, verified; the server sees close_notify",
    "changed record": "bad_record_mac; the server sees bad_record_mac",
    "KeyUpdate of 2": "illegal_parameter; the server sees illegal_parameter",
    "8 KeyUpdates": "hello, verified; the server sees close_notify",
    "9 KeyUpdates": "unexpected_message; the server sees unexpected_message",
    "close_notify": "end, verified; the server sees close_notify",
    "plaintext alert after Finished": "unexpected_message; the server sees unexpected_message",
    "fragmented bogus post-handshake": "unexpected_message; the server sees unexpected_message",
    "cut off": "unexpected_message; the server sees unexpected_message",
    "refuses the certificate": "told unknown_ca; the server sees no alert",
}
AS_CLIENT_CONFIGURED = {
    "nobody checks": "hello, unverified; the server sees close_notify",
    "in the year 2100": "certificate_expired; the server sees certificate_expired",
    "another root": "unknown_ca; the server sees unknown_ca",
    "another name": "bad_certificate; the server sees bad_certificate",
    "write after a refusal": "told unknown_ca",
}

# The same for the server under test and a scripted client.
AS_SERVER = {
    "none": "hello; the client sees close_notify",
    "ChangeCipherSpec before ClientHello": "unexpected_message; the client sees unexpected_message",
    "no key_share": "missing_extension; the client sees missing_extension",
    "no supported_groups": "missing_extension; the client sees missing_extension",
    "no signature_algorithms": "missing_extension; the client sees missing_extension",
    "TLS 1.2 only": "protocol_version; the client sees protocol_version",
    "no extensions": "protocol_version; the client sees protocol_version",
    "SSL 3.0": "protocol_version; the client sees protocol_version",
    "legacy version 0x0304": "hello; the client sees close_notify",
    "extension twice": "illegal_parameter; the client sees illegal_parameter",
    "oid_filters in ClientHello": "illegal_parameter; the client sees illegal_parameter",
    "pre-shared key": "hello; the client sees close_notify",
    "pre-shared key isn't last": "illegal_parameter; the client sees illegal_parameter",
    "pre-shared key without modes": "missing_extension; the client sees missing_extension",
    "reserved protocol names": "hello, h2; the client sees close_notify",
    "other protocol names": "no_application_protocol; the client sees no_application_protocol",
    "server name that isn't ASCII": "illegal_parameter; the client sees illegal_parameter",
    "share of zero": "illegal_parameter; the client sees illegal_parameter",
    "early data": "hello; the client sees close_notify",
    "early data over the limit": "bad_record_mac; the client sees bad_record_mac",
    "early data unannounced": "bad_record_mac; the client sees bad_record_mac",
    "tampered Finished": "decrypt_error; the client sees decrypt_error",
}
AS_SERVER_CONFIGURED = {
    "early data before a retry": "hello, retried for a share; the client sees close_notify",
    "early data after a retry": "illegal_parameter; the client sees illegal_parameter",
    "changed cookie": "illegal_parameter; the client sees illegal_parameter",
    "retry for the share": "hello, retried for a share; the client sees close_notify",
    "retry without a change": "hello, retried for only a cookie; the client sees close_notify",
    "retry with two shares": "hello, retried for only a cookie; the client sees close_notify",
    "another share than asked for": "illegal_parameter; the client sees illegal_parameter",
    "prefers a group without a share": "hello; the client sees close_notify",
    "no client certificate": "certificate_required; the client sees certificate_required",
}


class TestTlsProtocol(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        openssl = _find_openssl3()
        if openssl is None:
            raise unittest.SkipTest("OpenSSL 3 binary not found")
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrc-tls-protocol-")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.root = Path(cls._tmp.name)
        cls.pki = _generate_tls_pki(openssl, cls.root / "pki")

    def outcomes(self, program: str, twists: dict[str, str], *files: str) -> dict[str, str]:
        copy = self.root / f"Net{len(list(self.root.iterdir()))}"
        shutil.copytree(ROOT / "stdlib" / "Net", copy, ignore=shutil.ignore_patterns("build"))
        (copy / "TlsPeers.btrc").write_text(PEERS)
        (copy / "Main.btrc").write_text(program.replace("TWISTS", ", ".join(f'"{each}"' for each in twists)))
        made = build(copy, self.root / "store", jobs=4)
        self.assertEqual(made.diagnostics, [])
        ran = subprocess.run([made.executable, *(str(self.pki[each]) for each in files)],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        return dict(line.split(": ", 1) for line in ran.stdout.splitlines())

    def test_client(self):
        got = self.outcomes(CLIENT, AS_CLIENT, "leaf_ec_chain", "leaf_ec_key", "root_ec", "root_p384")
        self.assertRegex(got.pop("read in parts"), r"^in parts after [1-9]\d* time-outs$")
        self.assertEqual(got, AS_CLIENT | AS_CLIENT_CONFIGURED)

    def test_server(self):
        got = self.outcomes(SERVER, AS_SERVER, "leaf_ec_chain", "leaf_ec_key", "root_ec")
        self.assertEqual(got, AS_SERVER | AS_SERVER_CONFIGURED)


if __name__ == "__main__":
    unittest.main()
