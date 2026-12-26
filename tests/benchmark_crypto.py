"""Builds a release program and prints how long Crypto and TLS take in it: records of TLS, the ciphers, small messages, and keys.

From the repository root, with nothing else running; the options are those of benchmark_runtime.py:
    nix develop -c env PYTHONPATH=tests python3 tests/benchmark_crypto.py --items 16384 --rounds 20000 --against ../other-worktree

For the ciphers and the digest an item is a byte of the text, so 0.25 nanoseconds for an item are 4 GB a second. For a key's work the
text doesn't matter: with --items 1 the number is the time of one signature, one shared secret or one handshake.
"""

import os
import subprocess
import tempfile
from pathlib import Path

import benchmark_runtime
from test_stdlib_tls import _find_openssl3

benchmark_runtime.PROGRAM = """import Library.Core.Concurrency.{Atomic, Task};
import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.Crypto.{AESGCM, ASN1, ChaCha20, Digest, Ed25519, HKDF, HMAC, KeyPair, MLKEM, NISTCurve, PBKDF2, RSA, SystemRandom, X25519, X509Key};
import Library.Net.{IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSKeySchedule, TLSServer, TLSWireTable, TrustStore};
import Library.System.{Env, File};

/// A file that the script has made for this run.
string pathOf(string name) {
	return f"{Env.get("BTRC_BENCHMARK_KEYS") || "."}/{name}";
}

string made(string name) {
	return File.readText(pathOf(name));
}

i64 records(TLSCipherSuite suite, bool opens, i64 length, i64 rounds) {
	MemoryRange<u8> secret = MemoryRange.allocate<u8>(suite == TLSCipherSuite.Aes256GcmSha384 ? 48 : 32);
	TLSRecordCipher writer = TLSRecordCipher(suite, secret);
	try {
		TLSRecordCipher reader = TLSRecordCipher(suite, secret);
		try {
			MemoryRange<u8> buffer = MemoryRange.allocate<u8>(length + 64);
			i64 sum = 0;
			for (i64 round = 0; round < rounds; round += 1) {
				MemoryRange<u8> record = writer.seal(TLSContentType.ApplicationData, buffer, length);
				sum += i64(record[5]);
				if (opens) {
					reader.open(record);
				}
			}
			return sum;
		} finally {
			reader.close();
		}
	} finally {
		writer.close();
	}
}

i64 handshakes(i64 rounds) {
	Atomic<i64> port = Atomic<i64>(0);
	string certificate = pathOf("cert.pem");
	string key = pathOf("key.pem");
	Task<i64> serving = spawn(() => {
		TLSServer server = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), TLSServerConfig.fromPEMFiles(certificate, key));
		try {
			port.set(i64(server.localAddr().port));
			i64 sum = 0;
			for (i64 round = 0; round < rounds; round += 1) {
				TLSStream? stream = server.acceptAndHandshake();
				if (stream == null) {
					throw StateError("no client");
				}
				try {
					sum += stream.read(MemoryRange.allocate<u8>(1));
				} finally {
					stream.close();
				}
			}
			return sum;
		} finally {
			server.close();
		}
	});
	while (port.get() == 0) {
		Clock.sleepMillis(1);
	}
	for (i64 round = 0; round < rounds; round += 1) {
		TLSConfig config = TLSConfig("localhost");
		config.verifyCertificates = false;
		TLSStream stream = TLSStream.clientOverTransport(TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), u16(port.get()))), config, "localhost");
		try {
			stream.writeText("!");
		} finally {
			stream.close();
		}
	}
	return serving.join();
}

i64 run(string name, i64 items, i64 rounds) {
	if (name == "handshake") {
		return handshakes(rounds);
	}
	if (name.startsWith("TLS")) {
		TLSCipherSuite suite = name.contains("AES") ? TLSCipherSuite.Aes256GcmSha384 : TLSCipherSuite.ChaCha20Poly1305Sha256;
		return records(suite, name.endsWith("opened"), items, rounds);
	}
	MemoryRange<u8> text = MemoryRange.allocate<u8>(items + 16);
	MemoryRange<u8> key = SystemRandom.bytes(32);
	key[0] = 1;
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	AESGCM aes = AESGCM(key);
	ChaCha20Poly1305 chacha = ChaCha20Poly1305(key);
	KeyPair kem = MLKEM768.keyGenFromSeeds(key, key);
	NISTCurve p256 = NISTCurve.p256();
	X509PrivateKey? rsa = name.startsWith("RSA") ? X509PrivateKey.parsePEM(File.readBytes(pathOf(name.endsWith("2048") ? "rsa2048.pem" : "rsa3072.pem"))) : null;
	string roots = name.contains("roots") ? made("roots.pem") : made("root.pem");
	bool checks = name.startsWith("chain");
	TrustStore store = checks ? TrustStore.fromPEM(roots) : TrustStore();
	Vector<const MemoryRange<u8>> chain = [];
	if (checks) {
		chain.push(ASN1.decodePEMBlocks(made("leaf.pem"))[0].der);
	}
	HMAC mac = HMAC(HashAlgorithm.SHA256, key);
	MemoryRange<u8> curveKey = X25519.publicKey(key);
	MemoryRange<u8> edKey = Ed25519.publicKeyFromSeed(key);
	MemoryRange<u8> edSignature = Ed25519.sign(key, key);
	MemoryRange<u8> p256Key = p256.publicKey(key);
	MemoryRange<u8> p256Signature = p256.signHash(key, key);
	i64 sum = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		nonce[0] = u8(round & 255);
		if (name == "AES-256-GCM") {
			aes.sealInPlace(nonce, text, nonce);
		} else if (name == "ChaCha20-Poly1305") {
			chacha.sealInPlace(nonce, text, nonce);
		} else if (name == "HMAC-SHA-256") {
			mac.reset();
			mac.update(text);
			sum += i64(mac.finish()[0]);
		} else if (name == "HKDF-SHA-256") {
			sum += i64(HKDF.expand(HashAlgorithm.SHA256, key, nonce, 32)[0]);
		} else if (name == "150 roots") {
			sum += TrustStore.fromPEM(roots).length;
		} else if (checks) {
			sum += store.verifyPeerChain(chain, "localhost").version;
		} else if (name == "X25519") {
			sum += i64(X25519.scalarMult(key, curveKey)[0]);
		} else if (name == "Ed25519 sign") {
			sum += i64(Ed25519.sign(key, nonce)[0]);
		} else if (name == "Ed25519 verify") {
			sum += Ed25519.verify(edKey, key, edSignature) ? 1 : 0;
		} else if (name == "P-256 sign") {
			sum += i64(p256.signHash(key, key)[0]);
		} else if (name == "P-256 verify") {
			sum += p256.verifyHash(p256Key, key, p256Signature) ? 1 : 0;
		} else if (name == "PBKDF2 of 1,000") {
			sum += i64(PBKDF2.deriveKey(HashAlgorithm.SHA256, key, nonce, 1000, 32)[0]);
		} else if (name == "ML-KEM-768") {
			var (ciphertext, shared) = MLKEM768.encapsulateWithRandomness(kem.publicKey, key);
			sum += i64(MLKEM768.decapsulate(kem.secretKey, ciphertext)[0]) + i64(shared[0]);
		} else if (rsa != null) {
			sum += i64(rsa.sign(X509SignatureAlgorithm.RsaPssSha256, key)[0]);
		}
		sum += i64(text[0]);
	}
	return sum;
}

void main() {
	Vector<string> args = Runtime.args();
	Console.print(run(args[1], args[2].parseI64() || 1, args[3].parseI64() || 1));
}
"""
benchmark_runtime.CASES = ("TLS AES sealed", "TLS AES opened", "TLS ChaCha20 sealed", "TLS ChaCha20 opened", "AES-256-GCM", "ChaCha20-Poly1305", "HMAC-SHA-256",
                           "HKDF-SHA-256", "PBKDF2 of 1,000", "150 roots", "chain, 1 root", "chain, 150 roots", "X25519", "Ed25519 sign",
                           "Ed25519 verify", "P-256 sign", "P-256 verify", "ML-KEM-768", "RSA 2048", "RSA 3072", "handshake")
benchmark_runtime.PACKAGES = ("Library.Core", "Library.Crypto", "Library.Net", "Library.System")


def openssl(folder: Path, *arguments: str) -> None:
    subprocess.run([_find_openssl3(), *arguments], cwd=folder, check=True, capture_output=True, timeout=120)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="btrc-bench-keys-") as keys:
        for bits in (2048, 3072):
            openssl(Path(keys), "genpkey", "-algorithm", "RSA", "-pkeyopt", f"rsa_keygen_bits:{bits}", "-out", f"rsa{bits}.pem")
        openssl(Path(keys), "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2", "-subj",
                "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", "key.pem", "-out", "cert.pem")
        roots = []
        for at in range(150):
            openssl(Path(keys), "req", "-x509", "-key", "key.pem", "-days", "2", "-subj", f"/CN=Root {at}", "-out", "root.pem")
            roots.append((Path(keys) / "root.pem").read_text())
        (Path(keys) / "roots.pem").write_text("".join(roots))
        openssl(Path(keys), "req", "-x509", "-key", "key.pem", "-CA", "root.pem", "-CAkey", "key.pem", "-days", "2",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                "-addext", "basicConstraints=critical,CA:FALSE", "-out", "leaf.pem")
        os.environ["BTRC_BENCHMARK_KEYS"] = keys
        benchmark_runtime.main()
