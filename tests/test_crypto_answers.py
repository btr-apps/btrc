"""Published answers for the curves, HKDF and the ciphers, the inputs that have to be refused, and many lengths against a plain model.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_answers
"""

from __future__ import annotations

import functools
import hashlib
import hmac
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

# RFC 5903 section 8.2: the private keys, the public keys and the shared secret on P-384.
P384_I = "099f3c7034d4a2c699884d73a375a67f7624ef7c6b3c0f160647b67414dce655e35b538041e649ee3faef896783ab194"
P384_GI = ("04667842d7d180ac2cde6f74f37551f55755c7645c20ef73e31634fe72b4c55ee6de3ac808acb4bdb4c88732aee95f41aa"
           "9482ed1fc0eeb9cafc4984625ccfc23f65032149e0e144ada024181535a0f38eeb9fcff3c2c947dae69b4c634573a81c")
P384_R = "41cb0779b4bdb85d47846725fbec3c9430fab46cc8dc5060855cc9bda0aa2942e0308312916b8ed2960e4bd55a7448fc"
P384_GR = ("04e558dbef53eecde3d3fccfc1aea08a89a987475d12fd950d83cfa41732bc509d0d1ac43a0336def96fda41d0774a3571"
           "dcfbec7aacf3196472169e838430367f66eebe3c6e70c416dd5f0c68759dd1fff83fa40142209dff5eaad96db9e6386c")
P384_SHARED = "11187331c279962d93d604243fd592cb9d0a926f422e47187521287e7156c5c4d603135569b9e9d09cf5d4a270f59746"
P384_PRIME = 2**384 - 2**128 - 2**96 + 2**32 - 1

# RFC 6979 section A.2.6 (P-384) and A.2.5 (P-256): the private key, the public key, and r || s for two messages.
P384_ORDER = "ffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973"
P384_X = "6b9d3dad2e1b8c1c05b19875b6659f4de23c3b667bf297ba9aa47740787137d896d5724e4c70a825f872c9ea60d2edf5"
P384_U = ("04ec3a4e415b4e19a4568618029f427fa5da9a8bc4ae92e02e06aae5286b300c64def8f0ea9055866064a254515480bc13"
          "8015d9b72d7d57244ea8ef9ac0c621896708a59367f9dfb9f54ca84b3f1c9db1288b231c3ae0d4fe7344fd2533264720")
P384_SAMPLE = ("94edbb92a5ecb8aad4736e56c691916b3f88140666ce9fa73d64c4ea95ad133c81a648152e44acf96e36dd1e80fabe46"
               "99ef4aeb15f178cea1fe40db2603138f130e740a19624526203b6351d0a3a94fa329c145786e679e7b82c71a38628ac8")
P384_TEST = ("8203b63d3c853e8d77227fb377bcf7b7b772e97892a80f36ab775d509d7a5feb0542a7f0812998da8f1dd3ca3cf023db"
             "ddd0760448d42d8a43af45af836fce4de8be06b485e9b61b827c2f13173923e06a739f040649a667bf3b828246baa5a5")
P256_X = "c9afa9d845ba75166b5c215767b1d6934e50c3db36e89b127b8a622b120f6721"
P256_ORDER = "ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551"
P256_TEST = "f1abb023518351cd71d881567b1ea663ed3efcf6c5132b354f28d3b0b7d38367" "019f4113742a2b14bd25926b49c649155f267e60d3814b4c0cc84250e46f0083"

# RFC 7748 section 5.2: the scalar after so many rounds of k, u = X25519(k, u), k.
X25519_ROUNDS = {1: "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079",
                 1000: "684cf59ba83309552800ef566f2f4d3c1c3887c49360e3875f2eb94d99532c51"}

# RFC 5869 sections A.2 and A.3: input, salt, info, then the pseudorandom key and the output.
HKDF_RFC5869 = [
    (bytes(range(0x00, 0x50)).hex(), bytes(range(0x60, 0xb0)).hex(), bytes(range(0xb0, 0x100)).hex(),
     "06a6b88c5853361a06104c9ceb35b45cef760014904671014a193f40c15fc244",
     "b11e398dc80327a1c8e7f78c596a49344f012eda2d4efad8a050cc4c19afa97c59045a99cac7827271cb41c65e590e09"
     "da3275600c2f09b8367793a9aca3db71cc30c58179ec3e87c14c01d5c1f3434f1d87"),
    ("0b" * 22, "", "", "19ef24a32c717b167f33a91d6f648bdf96596776afdb6377ac434c1c293ccb04",
     "8da4e775a563c18f715f802a063c5a31b8a11f5c5ee1879ec3454e5f3c738d2d9d201395faa4b61a96c8"),
]

# "The Galois/Counter Mode of Operation (GCM)" by McGrew and Viega, appendix B, test cases 5, 6, 17 and 18: nonces of 8 and 60 bytes.
GCM_KEY = "feffe9928665731c6d6a8f9467308308"
GCM_PLAIN = ("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525"
             "b16aedf5aa0de657ba637b39")
GCM_AAD = "feedfacedeadbeeffeedfacedeadbeefabaddad2"
GCM_LONG = ("9313225df88406e555909c5aff5269aa6a7a9538534f7da1e4c303d2a318a728c3c0c95156809539fcf0e2429a6b5254"
            "16aedbf5a0de6a57a637b39b")
GCM_NONCES = [
    (GCM_KEY, "cafebabefacedbad",
     "61353b4c2806934a777ff51fa22a4755699b2a714fcdc6f83766e5f97b6c742373806900e49f24b22b097544d4896b42"
     "4989b5e1ebac0f07c23f4598" "3612d2e79e3b0785561be14aaca2fccb"),
    (GCM_KEY, GCM_LONG,
     "8ce24998625615b603a033aca13fb894be9112a5c3a211a8ba262a3cca7e2ca701e4a9a4fba43c90ccdcb281d48c7c6f"
     "d62875d2aca417034c34aee5" "619cc5aefffe0bfa462af43c1699d050"),
    (GCM_KEY * 2, "cafebabefacedbad",
     "c3762df1ca787d32ae47c13bf19844cbaf1ae14d0b976afac52ff7d79bba9de0feb582d33934a4f0954cc2363bc73f78"
     "62ac430e64abe499f47c9b1f" "3a337dbf46a792c45e454913fe2ea8f2"),
    (GCM_KEY * 2, GCM_LONG,
     "5a8def2f0c9e53f1f75d7853659e2a20eeb2b22aafde6419a058ab4f6f746bf40fc0c3b780f244452da3ebf1c5d82cde"
     "a2418997200ef82e44ae7e3f" "a44a8266ee1c8eb0c8b5d4cf5ae9f19a"),
]

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Crypto.{AEAD, AESGCM, ASN1, BLAKE2b, BLAKE2s, ChaCha20, ConstantTime, Digest, Errors, HKDF, HMAC, KeyPair, Legacy, NISTCurve, SHA256, SHA3, SHA512, X25519};
import Library.System.Terminal;

MemoryRange<u8> bytes(i64 index) {
	return Hex.decode(Runtime.arg(index));
}

/// Encrypts and decrypts `length` bytes of a pattern as `cipher`, in place and into another buffer, and shows the result.
AEAD cipherWith(bool aes, MemoryRange<u8> key) {
	if (aes) {
		return AESGCM(key);
	}
	return ChaCha20Poly1305(key);
}

void seal(string cipher, i64 length, i64 aadLength, MemoryRange<u8> key, MemoryRange<u8> nonce) {
	MemoryRange<u8> plain = MemoryRange.allocate<u8>(length);
	for (i64 i = 0; i < length; i += 1) {
		plain[i] = u8((i * 7 + (i >> 8)) & 0xff);
	}
	MemoryRange<u8> aad = MemoryRange.allocate<u8>(aadLength);
	aad.fill(0xa5);
	MemoryRange<u8> work = MemoryRange.allocate<u8>(length + 16);
	work.copyRange(0, plain, 0, length);
	MemoryRange<u8> apart = MemoryRange.allocate<u8>(length + 16);
	MemoryRange<u8> back = MemoryRange.allocate<u8>(length);
	AEAD made = cipherWith(cipher != "chacha", key);
	made.sealInto(nonce, plain, aad, apart);
	made.sealInto(nonce, work.subrange(0, length), aad, work);
	made.openInto(nonce, apart, aad, back);
	bool alike = ConstantTime.equals(work, apart);
	made.openInto(nonce, work, aad, work.subrange(0, length));
	alike = alike && ConstantTime.equals(back, plain) && ConstantTime.equals(work.subrange(0, length), plain);
	Stdio.writeStdout(f"{alike} {Hex.encode(apart)}\\n");
}

/// Hashes and signs the first `n` bytes of `text` for every `n`, with the same objects throughout and in pieces of 1, 2, 3 and more bytes.
void digest(HashAlgorithm algo, MemoryRange<u8> key, MemoryRange<u8> text) {
	IDigest hash = createDigest(algo);
	HMAC mac = HMAC(algo, key);
	for (i64 n = 0; n <= text.length; n += 1) {
		// What was taken in before a reset must not count.
		hash.update(key);
		hash.reset();
		if (n % 3 != 0) {
			mac.update(key);
			mac.reset();
		}
		i64 at = 0;
		for (i64 piece = 1; at < n; piece += 1) {
			i64 length = Math.min(piece, n - at);
			hash.update(text.subrange(at, length));
			mac.update(text.subrange(at, length));
			at += length;
		}
		Console.print(f"{Hex.encode(hash.finish())} {Hex.encode(mac.finish())}");
	}
}

IDigest digestNamed(string name) {
	switch (name) {
		case "sha1": return SHA1();
		case "md5": return MD5();
		case "blake2s": return BLAKE2s();
		case "sha256": return SHA256();
		case "sha384": return SHA384();
		case "sha512": return SHA512();
		case "blake2b": return BLAKE2b(64);
		case "sha3_256": return SHA3_256();
		default: return SHA3_512();
	}
}

/// Has a digest remember its state after two blocks, and hashes texts of several lengths behind them.
void remember(IDigest hash, MemoryRange<u8> text) {
	i64 block = hash.blockSize;
	hash.update(text.subrange(0, 2 * block));
	hash.rememberState();
	for each in [0, 1, block - 1, block, block + 1, 3 * block] {
		hash.update(text.subrange(2 * block, each));
		Console.print(Hex.encode(hash.finish()));
	}
	hash.update(text);
	hash.reset();
	Console.print(Hex.encode(hash.finish()));
	hash.update(text.subrange(0, 1));
	try {
		hash.rememberState();
		hash.update(text.subrange(1, 1));
		Console.print(Hex.encode(hash.finish()));
	} catch (StateError e) {
		Console.print("refused");
	}
}

/// Uses every operation of one kept curve twice, and says what each gave.
void useAll(NISTCurve curve, MemoryRange<u8> text) {
	MemoryRange<u8> hash = hashWith(curve.hashAlgorithm, text);
	for (i64 round = 0; round < 2; round += 1) {
		KeyPair a = curve.generateKeyPair();
		KeyPair b = curve.generateKeyPair();
		MemoryRange<u8> shared = curve.sharedSecret(a.secretKey, b.publicKey);
		MemoryRange<u8> signature = curve.sign(a.secretKey, text);
		MemoryRange<u8> longer = MemoryRange.allocate<u8>(hash.length + 1);
		longer.copyRange(0, hash, 0, hash.length);
		Console.print(string.join([
			f"{curve.bytes} {hash.length} {a.publicKey.length} {a.secretKey.length} {shared.length} {signature.length}",
			f"{curve.isValidPublicKey(a.publicKey)} {ConstantTime.equals(curve.publicKey(a.secretKey), a.publicKey)}",
			f"{ConstantTime.equals(curve.sharedSecret(b.secretKey, a.publicKey), shared)} {ConstantTime.equals(curve.signHash(a.secretKey, hash), signature)}",
			f"{curve.verify(a.publicKey, text, signature)} {curve.verifyHash(a.publicKey, hash, signature)} {curve.verifyDigest(a.publicKey, longer, signature)}",
			f"{curve.verify(b.publicKey, text, signature)} {curve.verifyHash(a.publicKey, longer, signature)}"
		], " "));
	}
}

void run(string what) {
	if (what == "curves") {
		useAll(NISTCurve.p256(), Runtime.arg(2).toBytes());
		useAll(NISTCurve.p384(), Runtime.arg(2).toBytes());
	} else if (what == "p384-key") {
		Console.print(Hex.encode(NISTCurve.p384().publicKey(bytes(2))));
	} else if (what == "p384-shared") {
		Console.print(Hex.encode(NISTCurve.p384().sharedSecret(bytes(2), bytes(3))));
	} else if (what == "p384-sign") {
		Console.print(Hex.encode(NISTCurve.p384().sign(bytes(2), Runtime.arg(3).toBytes())));
	} else if (what == "p256-sign") {
		Console.print(Hex.encode(NISTCurve.p256().sign(bytes(2), Runtime.arg(3).toBytes())));
	} else if (what == "p384-verify") {
		for (i64 i = 4; i < Runtime.args().length; i += 1) {
			Console.print(NISTCurve.p384().verify(bytes(2), Runtime.arg(3).toBytes(), bytes(i)));
		}
	} else if (what == "p256-verify") {
		for (i64 i = 4; i < Runtime.args().length; i += 1) {
			Console.print(NISTCurve.p256().verify(bytes(2), Runtime.arg(3).toBytes(), bytes(i)));
		}
	} else if (what == "x25519-rounds") {
		MemoryRange<u8> k = MemoryRange.allocate<u8>(32);
		k[0] = 9;
		MemoryRange<u8> u = MemoryRange.allocate<u8>(32);
		u[0] = 9;
		i64 rounds = Runtime.arg(2).parseI64() || 0;
		for (i64 i = 0; i < rounds; i += 1) {
			MemoryRange<u8> next = X25519.scalarMult(k, u);
			u = k;
			k = next;
		}
		Console.print(Hex.encode(k));
	} else if (what == "hkdf") {
		MemoryRange<u8> key = HKDF.extract(HashAlgorithm.SHA256, bytes(2), bytes(3));
		Console.print(Hex.encode(key));
		Console.print(Hex.encode(HKDF.expand(HashAlgorithm.SHA256, key, bytes(4), Runtime.arg(5).parseI64() || 0)));
	} else if (what == "digest") {
		HashAlgorithm algo = Runtime.arg(2) == "sha256" ? HashAlgorithm.SHA256 : Runtime.arg(2) == "sha384" ? HashAlgorithm.SHA384 : HashAlgorithm.SHA512;
		digest(algo, bytes(3), bytes(4));
	} else if (what == "remember") {
		remember(digestNamed(Runtime.arg(2)), bytes(3));
	} else if (what == "mac") {
		for each in [HashAlgorithm.SHA256, HashAlgorithm.SHA384, HashAlgorithm.SHA512, HashAlgorithm.BLAKE2b256, HashAlgorithm.BLAKE2b512, HashAlgorithm.SHA3_256, HashAlgorithm.SHA3_512] {
			HMAC mac = HMAC(each, bytes(2));
			for (i64 round = 0; round < 2; round += 1) {
				mac.update(bytes(3));
				Console.print(Hex.encode(mac.finish()));
			}
		}
	} else if (what == "gcm") {
		MemoryRange<u8> sealed = AESGCM(bytes(2)).seal(bytes(3), bytes(4), bytes(5));
		Console.print(Hex.encode(sealed));
		Console.print(Hex.encode(AESGCM(bytes(2)).open(bytes(3), sealed, bytes(5))));
	} else if (what == "der") {
		for (i64 i = 2; i < Runtime.args().length; i += 1) {
			try {
				Console.print(Hex.encode(ASN1.decodeECDSASignature(bytes(i), 32)));
			} catch (FormatError e) {
				Console.print("refused");
			}
		}
	} else if (what == "chacha-stream") {
		u32 counter = u32(Runtime.arg(4).parseI64() || 0);
		MemoryRange<u8> data = MemoryRange.allocate<u8>(Runtime.arg(5).parseI64() || 0);
		Console.print(Hex.encode(ChaCha20.xorKeystream(bytes(2), counter, bytes(3), data)));
	} else {
		for (i64 i = 4; i + 1 < Runtime.args().length; i += 2) {
			seal(what, Runtime.arg(i).parseI64() || 0, Runtime.arg(i + 1).parseI64() || 0, bytes(2), bytes(3));
		}
	}
}

void main() {
	try {
		run(Runtime.arg(1));
	} catch (IError e) {
		Console.print(f"refused: {e.message()}");
	}
}
"""

# Runs with a copy of `Library.Crypto` whose source of random numbers always fails.
BROKEN_SOURCE = """import Library.Core.Memory.Runtime;
import Library.Crypto.{BigInt, Digest, Ed25519, Errors, NISTCurve, RSA, SecretStream, SystemRandom, X25519};
import Library.Net.{IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSServer};
import Library.System.File;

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
				TLSServerConfig config = TLSServerConfig.fromPEM(File.readText(Runtime.arg(2)), File.readText(Runtime.arg(3)));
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


def chacha_blocks(key: bytes, counter: int, nonce: bytes, blocks: int) -> bytes:
    """RFC 8439 section 2.3, as plainly as it is written."""
    out = bytearray()
    for number in range(blocks):
        start = [0x61707865, 0x3320646e, 0x79622d32, 0x6b206574, *(int.from_bytes(key[i:i + 4], "little") for i in range(0, 32, 4)),
                 counter + number, *(int.from_bytes(nonce[i:i + 4], "little") for i in range(0, 12, 4))]
        state = list(start)

        def quarter(a: int, b: int, c: int, d: int, state: list[int] = state) -> None:
            for x, y, z, turn in ((a, b, d, 16), (c, d, b, 12), (a, b, d, 8), (c, d, b, 7)):
                state[x] = (state[x] + state[y]) & 0xffffffff
                mixed = state[z] ^ state[x]
                state[z] = (mixed << turn | mixed >> (32 - turn)) & 0xffffffff
        for _ in range(10):
            for column in range(4):
                quarter(column, 4 + column, 8 + column, 12 + column)
            for column in range(4):
                quarter(column, 4 + (column + 1) % 4, 8 + (column + 2) % 4, 12 + (column + 3) % 4)
        for a, b in zip(state, start, strict=True):
            out += ((a + b) & 0xffffffff).to_bytes(4, "little")
    return bytes(out)


def xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=False))


def padded(data: bytes) -> bytes:
    return data + bytes(-len(data) % 16)


def chacha_poly(key: bytes, nonce: bytes, plain: bytes, aad: bytes) -> bytes:
    """RFC 8439 section 2.8 with Python's long numbers."""
    one_time = chacha_blocks(key, 0, nonce, 1)
    sealed = xor(plain, chacha_blocks(key, 1, nonce, len(plain) // 64 + 1))
    r, s = int.from_bytes(one_time[:16], "little") & 0x0ffffffc0ffffffc0ffffffc0fffffff, int.from_bytes(one_time[16:32], "little")
    total = 0
    message = padded(aad) + padded(sealed) + len(aad).to_bytes(8, "little") + len(sealed).to_bytes(8, "little")
    for i in range(0, len(message), 16):
        total = (total + int.from_bytes(message[i:i + 16] + b"\1", "little")) * r % (2**130 - 5)
    return sealed + ((total + s) % 2**128).to_bytes(16, "little")


def aes_encrypter(key: bytes):
    """FIPS 197, with the S-box made from its definition."""
    def times(a: int, b: int) -> int:
        out = 0
        for _ in range(8):
            out ^= a * (b & 1)
            a, b = (a << 1) ^ (0x11b * (a >> 7)), b >> 1
        return out
    box = []
    for value in range(256):
        inverse = next((x for x in range(256) if times(value, x) == 1), 0)
        spread = inverse | inverse << 8
        box.append((inverse ^ spread >> 7 ^ spread >> 6 ^ spread >> 5 ^ spread >> 4) & 0xff ^ 0x63)
    words, count, round_constant = [list(key[i:i + 4]) for i in range(0, len(key), 4)], len(key) // 4, 1
    for i in range(count, 4 * (count + 7)):
        word = words[-1]
        if i % count == 0:
            word = [box[x] for x in word[1:] + word[:1]]
            word[0] ^= round_constant
            round_constant = times(round_constant, 2)
        elif count == 8 and i % count == 4:
            word = [box[x] for x in word]
        words.append([a ^ b for a, b in zip(words[-count], word, strict=True)])
    keys = [bytes(sum(words[i:i + 4], [])) for i in range(0, len(words), 4)]
    twice = [times(x, 2) for x in range(256)]

    def encrypt(block: bytes) -> bytes:
        state = xor(block, keys[0])
        for number, round_key in enumerate(keys[1:], 1):
            state = bytes(box[state[(i + 4 * (i % 4)) % 16]] for i in range(16))
            if number < len(keys) - 1:
                state = bytes(twice[state[i]] ^ twice[state[i - i % 4 + (i + 1) % 4]] ^ state[i - i % 4 + (i + 1) % 4]
                              ^ state[i - i % 4 + (i + 2) % 4] ^ state[i - i % 4 + (i + 3) % 4] for i in range(16))
            state = xor(state, round_key)
        return state
    return encrypt


def gcm(key: bytes, nonce: bytes, plain: bytes, aad: bytes) -> bytes:
    """NIST SP 800-38D with Python's long numbers."""
    encrypt = aes_encrypter(key)
    subkey = int.from_bytes(encrypt(bytes(16)), "big")

    def ghash(data: bytes) -> int:
        total = 0
        for i in range(0, len(data), 16):
            x, z, v = total ^ int.from_bytes(data[i:i + 16], "big"), 0, subkey
            for bit in range(127, -1, -1):
                z ^= v * (x >> bit & 1)
                v = v >> 1 ^ (0xe1 << 120) * (v & 1)
            total = z
        return total
    first = int.from_bytes(nonce + b"\0\0\0\1", "big") if len(nonce) == 12 else ghash(padded(nonce) + (8 * len(nonce)).to_bytes(16, "big"))

    def counter(number: int) -> bytes:
        return encrypt((first >> 32 << 32 | (first + number) & 0xffffffff).to_bytes(16, "big"))
    sealed = xor(plain, b"".join(counter(i + 1) for i in range(len(plain) // 16 + 1)))
    tag = ghash(padded(aad) + padded(sealed) + (8 * len(aad)).to_bytes(8, "big") + (8 * len(sealed)).to_bytes(8, "big"))
    return sealed + xor(tag.to_bytes(16, "big"), counter(0))


class TestKnownAnswers(LimitsTestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Answers", PROGRAM)

    def lines(self, *arguments: object) -> list[str]:
        done = subprocess.run([self.program, *map(str, arguments)], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_p384_agrees_as_in_rfc5903(self) -> None:
        self.assertEqual(self.lines("p384-key", P384_I), [P384_GI])
        self.assertEqual(self.lines("p384-key", P384_R), [P384_GR])
        self.assertEqual(self.lines("p384-shared", P384_I, P384_GR), [P384_SHARED])
        self.assertEqual(self.lines("p384-shared", P384_R, P384_GI), [P384_SHARED])

    def test_p384_refuses_points_and_keys_that_are_not_valid(self) -> None:
        x, y = P384_GR[2:98], P384_GR[98:]
        points = {
            "the point (0, 0)": "04" + "00" * 96, "a changed y": P384_GR[:-2] + "aa", "x and y exchanged": "04" + y + x,
            "x = p": "04" + f"{P384_PRIME:096x}" + y, "y + p, cut to its width": "04" + x + f"{(int(y, 16) + P384_PRIME) % 2**384:096x}",
            "x and y above p": "04" + "ff" * 96, "the point at infinity": "00", "a compressed point": "02" + x,
            "no form": P384_GR[2:], "a byte too many": P384_GR + "00", "nothing": "",
        }
        for what, point in points.items():
            with self.subTest(what):
                self.assertRegex(self.lines("p384-shared", P384_I, point)[0], "^refused: a P-384 public key must be")
        for what, key in {"0": "00" * 48, "the order": P384_ORDER, "above the order": "ff" * 48, "a byte short": P384_I[2:]}.items():
            with self.subTest(what):
                self.assertRegex(self.lines("p384-shared", key, P384_GR)[0], "^refused: a P-384 private key must be")

    def test_ecdsa_signs_as_in_rfc6979(self) -> None:
        self.assertEqual(self.lines("p384-key", P384_X), [P384_U])
        self.assertEqual(self.lines("p384-sign", P384_X, "sample"), [P384_SAMPLE])
        self.assertEqual(self.lines("p384-sign", P384_X, "test"), [P384_TEST])
        self.assertEqual(self.lines("p256-sign", P256_X, "test"), [P256_TEST])

    def test_ecdsa_refuses_r_and_s_out_of_range(self) -> None:
        r, s = P384_SAMPLE[:96], P384_SAMPLE[96:]
        order, zero = int(P384_ORDER, 16), "00" * 48
        negated = f"{order - int(s, 16):096x}"
        self.assertEqual(self.lines("p384-verify", P384_U, "sample", P384_SAMPLE, r + negated), ["true", "true"])
        bad = [zero + s, r + zero, zero + zero, P384_ORDER + s, r + P384_ORDER, "ff" * 48 + s, r + "ff" * 48,
               P384_SAMPLE[:-2], P384_SAMPLE + "00", "", s + r]
        self.assertEqual(self.lines("p384-verify", P384_U, "sample", *bad), ["false"] * len(bad))

    def test_ecdsa_signatures_have_one_der_form(self) -> None:
        r, s = "7f" + "11" * 31, "80" + "22" * 31
        good = f"3045 0220{r} 022100{s}".replace(" ", "")
        bad = {
            "a zero in front of r": f"30460221 00{r} 022100{s}", "s without its zero, so negative": f"3044 0220{r} 0220{s}",
            "a length in the long form": f"308145 0220{r} 022100{s}", "bytes behind the sequence": f"{good}00",
            "a third number": f"3048 0220{r} 022100{s} 020101", "one number": f"3022 0220{r}", "an empty number": f"3025 0200 022100{s}",
            "a set": f"3145 0220{r} 022100{s}", "a number that ends too late": f"3045 0221{r} 022100{s}",
            "a sequence cut short": good[:-2], "an indefinite length": f"3080 0220{r} 022100{s} 0000",
            "33 bytes of r": f"3046 022101{r} 022100{s}", "nothing": "",
        }
        self.assertEqual(self.lines("der", good, *(value.replace(" ", "") for value in bad.values())), [r + s] + ["refused"] * len(bad))

    def test_p256_and_p384_have_the_same_operations(self) -> None:
        # Of a digest that is longer than a scalar only the leftmost bytes count, but a hash has to have the length of its algorithm.
        answers = "true true true true true true true false false"
        self.assertEqual(self.lines("curves", "text"), [f"32 32 65 32 32 64 {answers}"] * 2 + [f"48 48 97 48 48 96 {answers}"] * 2)

    def test_x25519_rounds_of_rfc7748(self) -> None:
        for rounds, answer in X25519_ROUNDS.items():
            self.assertEqual(self.lines("x25519-rounds", rounds), [answer])

    def test_hkdf_rfc5869(self) -> None:
        for secret, salt, info, key, output in HKDF_RFC5869:
            self.assertEqual(self.lines("hkdf", secret, salt, info, len(output) // 2), [key, output])

    def test_hashes_and_macs_of_every_length_with_one_object(self) -> None:
        text = random.Random(180).randbytes(300)
        for name in ("sha256", "sha384", "sha512"):
            for key in (text[:7], text[:64], text[:128], text[:200]):
                wanted = [f"{hashlib.new(name, text[:n]).hexdigest()} {hmac.new(key, text[:n], name).hexdigest()}" for n in range(len(text) + 1)]
                self.assertEqual(self.lines("digest", name, key.hex(), text.hex()), wanted, (name, len(key)))

    def test_a_digest_goes_on_from_the_state_that_it_remembers(self) -> None:
        text = random.Random(2104).randbytes(800)
        for name in ("sha1", "md5", "blake2s", "sha256", "sha384", "sha512", "blake2b", "sha3_256", "sha3_512"):
            with self.subTest(name):
                block = hashlib.new(name).block_size
                lengths = [2 * block + more for more in (0, 1, block - 1, block, block + 1, 3 * block, 0)]
                wanted = [hashlib.new(name, text[:length]).hexdigest() for length in lengths]
                # A sponge can stop at any byte, but the others keep no part of a block.
                wanted.append(hashlib.new(name, text[:2 * block] + text[:2]).hexdigest() if name.startswith("sha3_") else "refused")
                self.assertEqual(self.lines("remember", name, text.hex()), wanted)

    def test_macs_with_keys_of_every_kind_of_length(self) -> None:
        pick, message = random.Random(4231), b"what is signed"
        digests = ["sha256", "sha384", "sha512", functools.partial(hashlib.blake2b, digest_size=32), hashlib.blake2b, "sha3_256", "sha3_512"]
        for length in (0, 1, 63, 64, 65, 71, 72, 73, 127, 128, 129, 135, 136, 137, 300):
            key = pick.randbytes(length)
            wanted = [hmac.new(key, message, digest).hexdigest() for digest in digests for _ in range(2)]
            self.assertEqual(self.lines("mac", key.hex(), message.hex()), wanted, length)

    def test_gcm_with_nonces_of_other_lengths(self) -> None:
        for key, nonce, sealed in GCM_NONCES:
            self.assertEqual(self.lines("gcm", key, nonce, GCM_PLAIN, GCM_AAD), [sealed, GCM_PLAIN])

    def test_chacha20_ends_with_its_counter(self) -> None:
        key, nonce = bytes(range(32)), bytes(range(12))
        last = chacha_blocks(key, 0xffffffff, nonce, 1).hex()
        self.assertEqual(self.lines("chacha-stream", key.hex(), nonce.hex(), 0xffffffff, 64), [last])
        self.assertEqual(self.lines("chacha-stream", key.hex(), nonce.hex(), 0xfffffff0, 1024),
                         [chacha_blocks(key, 0xfffffff0, nonce, 16).hex()])
        for counter, length in ((0xffffffff, 65), (0xfffffff0, 1025)):
            self.assertRegex(self.lines("chacha-stream", key.hex(), nonce.hex(), counter, length)[0], "^refused: .*counter")

    def test_every_length_seals_as_the_model_says(self) -> None:
        cases = [(length, length % 37) for length in (*range(130), *range(240, 276), *range(500, 530))]
        # A batch is 16 blocks of ChaCha20, and the first has block 0, which isn't text.
        cases += [(959, 3), (960, 0), (961, 12), (1000, 16), (1024, 0), (1025, 13), (1983, 1), (1984, 1), (1985, 1), (2047, 5)]
        cases += [(4096, 5), (16384, 5), (16385, 5)]
        pick = random.Random(8439)
        for cipher, key_bytes in (("chacha", 32), ("aes", 16), ("aes", 32)):
            key, nonce = pick.randbytes(key_bytes), pick.randbytes(12)
            chosen = cases if cipher == "chacha" else [case for case in cases if case[0] < 5000]
            model = chacha_poly if cipher == "chacha" else gcm
            answers = self.lines(cipher, key.hex(), nonce.hex(), *(number for case in chosen for number in case))
            for (length, aad), answer in zip(chosen, answers, strict=True):
                plain = bytes((i * 7 + (i >> 8)) & 0xff for i in range(length))
                self.assertEqual(answer, f"true {model(key, nonce, plain, b'\xa5' * aad).hex()}", (cipher, key_bytes, length, aad))


class TestKeysStayInside(LimitsTestCase):
    def test_no_other_package_reaches_the_ciphers_keys(self) -> None:
        key = "MemoryRange<u8> key = MemoryRange.allocate<u8>(16); "
        for number, (module, statement, says) in enumerate((
            ("AESBlocks", "Console.print(AESRoundKeys(key).rounds);", "E0115"),
            ("GHASH", "GHASHKey(key).wipe();", "E0115"),
            ("AESGCM", "Console.print(AESGCM(key).key.round.rounds);", "E0115"),
            ("AESGCM", "Console.print(AESGCM(key).key.hash.powers.length);", "E0115"),
        )):
            with self.subTest(statement), self.assertRaisesRegex(AssertionError, says):
                self.build(f"Outside{number}", f"import Library.Crypto.{module};\n\nvoid main() {{ {key}{statement} }}\n")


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
