"""Published vectors for `Library.Crypto`, and SecureChannel's handshake.

Every vector is written out here with its source. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_vectors
"""

from __future__ import annotations

import hashlib
import unittest

from rsa_oracle import rsa_key
from test_stdlib_crypto_scripting import _SharedStoreTestCase

CRYPTO = ["Library.Core", "Library.Crypto"]

# ed25519-speccheck (Chalkias, Garillot and Nikolaenko, "Taming the many EdDSAs"), cases 0 to 11: message, key, signature, and whether it
# may verify. 0 and 1 have a small-order key, 2 a small-order R; 3 mixes orders but satisfies the equation; 4 and 5 satisfy it only
# times the cofactor; 6 and 7 have S >= L; 8 and 9 have a small-order R and 10 and 11 a small-order key, in a second spelling.
SPECCHECK = [
    ("8c93255d71dcab10e8f379c26200f3c7bd5f09d9bc3068d3ef4edeb4853022b6", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
     "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a0000000000000000000000000000000000000000000000000000000000000000", False),
    ("9bd9f44f4dcc75bd531b56b2cd280b0bb38fc1cd6d1230e14861d861de092e79", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
     "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43a5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
    ("aebf3f2601a0c8c5d39cc7d8911642f740b78168218da8471772b35f9d35b9ab", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa8c4bd45aecaca5b24fb97bc10ac27ac8751a7dfe1baff8b953ec9f5833ca260e", False),
    ("9bd9f44f4dcc75bd531b56b2cd280b0bb38fc1cd6d1230e14861d861de092e79", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "9046a64750444938de19f227bb80485e92b83fdb4b6506c160484c016cc1852f87909e14428a7a1d62e9f22f3d3ad7802db02eb2e688b6c52fcd6648a98bd009", True),
    ("e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec4011eaccd55b53f56c", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "160a1cb0dc9c0258cd0a7d23e94d8fa878bcb1925f2c64246b2dee1796bed5125ec6bc982a269b723e0668e540911a9a6a58921d6925e434ab10aa7940551a09", False),
    ("e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec4011eaccd55b53f56c", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "21122a84e0b5fca4052f5b1235c80a537878b38f3142356b2c2384ebad4668b7e40bc836dac0f71076f9abe3a53f9c03c1ceeeddb658d0030494ace586687405", False),
    ("85e241a07d148b41e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec40", "442aad9f089ad9e14647b1ef9099a1ff4798d78589e66f28eca69c11f582a623",
     "e96f66be976d82e60150baecff9906684aebb1ef181f67a7189ac78ea23b6c0e547f7690a0e2ddcd04d87dbc3490dc19b3b3052f7ff0538cb68afb369ba3a514", False),
    ("85e241a07d148b41e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec40", "442aad9f089ad9e14647b1ef9099a1ff4798d78589e66f28eca69c11f582a623",
     "8ce5b96c8f26d0ab6c47958c9e68b937104cd36e13c33566acd2fe8d38aa19427e71f98a473474f2f13f06f97c20d58cc3f54b8bd0d272f42b695dd7e89a8c22", False),
    ("9bedc267423725d473888631ebf45988bad3db83851ee85c85e241a07d148b41", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff03be9678ac102edcd92b0210bb34d7428d12ffc5df5f37e359941266a4e35f0f", False),
    ("9bedc267423725d473888631ebf45988bad3db83851ee85c85e241a07d148b41", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffca8c5b64cd208982aa38d4936621a4775aa233aa0505711d8fdcfdaa943d4908", False),
    ("e96b7021eb39c1a163b6da4e3093dcd3f21387da4cc4572be588fafae23c155b", "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
     "a9d55260f765261eb9b84e106f665e00b867287a761990d7135963ee0a7d59dca5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
    ("39a591f5321bbe07fd5a23dc2f39d025d74526615746727ceefd6e82ae65c06f", "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
     "a9d55260f765261eb9b84e106f665e00b867287a761990d7135963ee0a7d59dca5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
]

# Every encoding of a point whose order divides 8, without the sign bit: 0, 1, the two of order 8, then p - 1, p and p + 1.
SMALL_ORDER = [
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0100000000000000000000000000000000000000000000000000000000000000",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
    "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
]

# Wycheproof ed25519_test.json, one key: R of 0 or 1 with S of 0, 1, L - 1 and L (tcId 10 to 13, 15 to 18), "R==0" (60), and the valid
# signature's S plus L, 2L, 2^253 and 2^255 (63, 64, 67, 69). None may verify.
WYCHEPROOF_ED25519_KEY = "7d4d0e7f6153a69b6242b522abbee685fda4420f8834b108c3bdae369ef549fa"
WYCHEPROOF_ED25519 = [("3f", r + s) for r in SMALL_ORDER[:2] for s in (
    "00" * 32, "01" + "00" * 31,
    "ecd3f55c1a631258d69cf7a2def9de1400000000000000000000000000000010",
    "edd3f55c1a631258d69cf7a2def9de1400000000000000000000000000000010",
)] + [
    ("313233343030", "00" * 32 + "e0b8e7770d51c7a36375d006c5bffd6af43ff54aaf47e4330dc118c71d61ec02"),
] + [("54657374", "7c38e026f29e14aabd059a0f2db8b0cd783040609a8be684db12f82a27774ab0" + s) for s in (
    "67654bce3832c2d76f8f6f5dafc08d9339d4eef676573336a5c51eb6f946b31d",
    "5439412b5395d42f462c67008eba6ca839d4eef676573336a5c51eb6f946b32d",
    "7a9155711ecfaf7f99f277bad0c6ae7e39d4eef676573336a5c51eb6f946b32d",
    "7a9155711ecfaf7f99f277bad0c6ae7e39d4eef676573336a5c51eb6f946b38d",
)]

# The same file's non-canonical keys that give a usable secret (tcId 87, 90, 91 and 99): RFC 7748 reduces them and ignores the top bit.
X25519_NON_CANONICAL = [
    ("ef" + "ff" * 30 + "7f", "0016b62af5cabde8c40938ebf2108e05d27fa0533ed85d70015ad4ad39762d54",
     "b4d10e832714972f96bd3382e4d082a21a8333a16315b3ffb536061d2482360d"),
    ("ff" * 31 + "7f", "98c2b08cbac14e15953154e3b558d42bb1268a365b0ef2f22725129d8ac5cb7f",
     "9c034fcd8d3bf69964958c0105161fcb5d1ea5b8f8abb371491e42a7684c2322"),
    ("02" + "00" * 30 + "80", "c0697b6f05e0f3433b44ea352f20508eb0623098a7770853af5ca09727340c4e",
     "ed18b06da512cab63f22d2d51d77d99facd3c4502e4abf4e97b094c20a9ddf10"),
    ("ff" * 32, "c85f08e60c845f82099141a66dc4583d2b1040462c544d33d0453b20b1a6377e",
     "e9db74bc88d0d9bf046ddd13f943bccbe6dbb47d49323f8dfeedc4a694991a3c"),
]

# RFC 5903, section 8.1: the private keys i and r, their public points, and the shared secret's x.
ECDH_I, ECDH_R = "c88f01f510d9ac3f70a292daa2316de544e9aab8afe84049c62a9c57862d1433", "c6ef9c5d78ae012a011164acb397ce2088685d8f06bf9be0b283ab46476bee53"
ECDH_GR = "04d12dfb5289c8d4f81208b70270398c342296970a0bccb74c736fc7554494bf6356fbf3ca366cc23e8157854c13c58d6aac23f046ada30f8353e74f33039872ab"

# The base point of P-384 (SEC 2), as a peer's key.
P384_G = (
    "04aa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7"
    "3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f")


class TestPublishedVectors(_SharedStoreTestCase):
    def test_ed25519_small_order_and_non_canonical_points(self):
        cases = [(key, msg, sig, ok) for msg, key, sig, ok in SPECCHECK]
        cases += [(WYCHEPROOF_ED25519_KEY, msg, sig, False) for msg, sig in WYCHEPROOF_ED25519]
        for point in SMALL_ORDER:
            for encoded in (point, point[:62] + f"{int(point[62:], 16) | 0x80:02x}"):
                cases += [(encoded, msg, SMALL_ORDER[1] + "00" * 32, False) for msg in ("", "706179203130")]
        calls = "\n".join(f'\tConsole.print(Ed25519.verify(Hex.decode("{key}"), Hex.decode("{msg}"), Hex.decode("{sig}")));'
                          for key, msg, sig, _ in cases)
        keys = "\n".join(f'\tConsole.print(isKey("{key}"));' for key in [*SMALL_ORDER, "02" + "00" * 31, "f0" + "ff" * 31, WYCHEPROOF_ED25519_KEY])
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Ed25519, Ed25519Keys, Errors}};

bool isKey(string hex) {{
	try {{
		return Ed25519PublicKey.fromHex(hex).toHex() == hex;
	}} catch (InvalidKeyError e) {{
		return false;
	}}
}}

void main() {{
{calls}
{keys}
}}
""")
        self.assertEqual(lines[len(cases):], ["false"] * (len(SMALL_ORDER) + 2) + ["true"])
        lines = lines[:len(cases)]
        wrong = [(key, msg, sig) for (key, msg, sig, ok), line in zip(cases, lines, strict=True) if line != str(ok).lower()]
        self.assertEqual(wrong, [])


# What the SecureChannel tests share: two sides, the messages between them, and what one side says about a frame.
CHANNEL_HELPERS = """import Library.Core.Bytes.Hex;
import Library.Crypto.{Channel, Digest, Ed25519, Ed25519Keys, Errors};

/// Both sides of one handshake and every message they sent, the first of them the initiator's.
class Session {
	Ed25519SigningKey alice = Ed25519SigningKey.generate();
	Ed25519SigningKey bob = Ed25519SigningKey.generate();
	Vector<MemoryRange<u8>> wire = Vector<MemoryRange<u8>>();

	TrustedKeys keys() {
		TrustedKeys both = TrustedKeys();
		both.add("alice", self.alice.publicKey());
		both.add("bob", self.bob.publicKey());
		return both;
	}

	ChannelHandshake calls() {
		return ChannelHandshake.initiator(self.alice, self.keys());
	}

	ChannelHandshake answers() {
		return ChannelHandshake.responder(self.bob, self.keys());
	}

	/// Runs the handshake. Message `changed` arrives with the top bit of byte `at` flipped.
	void run(ChannelHandshake a, ChannelHandshake b, i64 changed = -1, i64 at = 0) {
		MemoryRange<u8> message = a.start();
		for (i64 i = 0; i < 4; i += 1) {
			if (i == changed) {
				message[at] = message[at] ^ 0x80;
			}
			self.wire.push(message);
			message = i % 2 == 0 ? b.receive(message) : a.receive(message);
		}
	}
}

/// One side after its handshake. It closes the channel when it goes.
class End {
	SecureChannel channel;

	End(ChannelHandshake done) {
		self.channel = done.finish();
	}

	~End() {
		self.channel.close();
	}
}

string say(SecureChannel channel, MemoryRange<u8> frame) {
	try {
		switch (channel.receive(frame)) {
			case ChannelReceive.Message(p): return string.fromBytes(p, p.length);
			case ChannelReceive.Rekeyed: return "rekeyed";
			case ChannelReceive.Closed: return "closed";
		}
	} catch (AuthenticationError e) {
		return "refused";
	} catch (StateError e) {
		return "over";
	}
}
"""


class TestSecureChannel(_SharedStoreTestCase):
    def channel(self, main: str) -> list[str]:
        return self._run(CRYPTO, CHANNEL_HELPERS + "\nvoid main() {\n" + main + "}\n")

    def test_both_sides_know_each_other_and_share_a_pairing_code(self) -> None:
        lines = self.channel("""	Session s = Session();
	ChannelHandshake a = ChannelPairing(s.alice).initiator();
	ChannelHandshake b = ChannelPairing(s.bob).responder();
	s.run(a, b);
	End atAlice = End(a);
	End atBob = End(b);
	Console.print(atAlice.channel.peer == s.bob.publicKey() && atBob.channel.peer == s.alice.publicKey());
	Console.print(atAlice.channel.pairingCode);
	Console.print(atBob.channel.pairingCode);
	for message in s.wire {
		Console.print(Hex.encode(message));
	}
	Console.print(s.alice.publicKey().toHex());
	Console.print(s.bob.publicKey().toHex());
""")
        self.assertEqual(lines[0], "true")
        first, second, third, fourth, alice, bob = (bytes.fromhex(line) for line in lines[3:])
        # The parts of the protocol that a reader of the wire can compute, as the module's comment states them.
        self.assertEqual([len(first), len(second), len(third), len(fourth)], [40, 32, 145, 113])
        self.assertEqual(first, b"BTRCSC02" + hashlib.sha256(b"BTRCSC02 commitment" + third[:32]).digest())
        digest = hashlib.sha256(b"BTRCSC02 pairing" + third[:32] + second).digest()
        code = f"{int.from_bytes(digest[:8], 'big') % 1000000:06d}"
        self.assertEqual(lines[1:3], [code, code])
        for identity in (alice, bob):
            self.assertNotIn(identity, first + second + third + fourth)

    def test_the_next_attempt_has_new_keys_and_another_code(self) -> None:
        lines = self.channel("""	Session s = Session();
	for (i64 i = 0; i < 3; i += 1) {
		ChannelHandshake a = ChannelPairing(s.alice).initiator();
		ChannelHandshake b = ChannelPairing(s.bob).responder();
		s.wire.clear();
		s.run(a, b);
		End atAlice = End(a);
		End atBob = End(b);
		Console.print(f"{Hex.encode(s.wire[2].subrange(0, 32))} {Hex.encode(s.wire[1])} {atAlice.channel.pairingCode} {atBob.channel.pairingCode}");
	}
""")
        attempts = [line.split() for line in lines]
        self.assertEqual(len({key for attempt in attempts for key in attempt[:2]}), 6)
        self.assertTrue(all(ours == theirs for *_, ours, theirs in attempts))
        # Two of three codes are the same by chance once in 330,000 runs, all three once in a million million.
        self.assertGreater(len({attempt[2] for attempt in attempts}), 1)

    def test_a_handshake_needs_trusted_keys_or_an_attempt_to_pair(self) -> None:
        for call in ("ChannelHandshake.initiator(Ed25519SigningKey.generate())", "ChannelHandshake.responder(Ed25519SigningKey.generate())",
                     "ChannelHandshake.forPairing(true, Ed25519SigningKey.generate())"):
            code = f"import Library.Crypto.{{Channel, Ed25519Keys}};\nvoid main() {{ ChannelHandshake h = {call}; Console.print(h.isDone); }}\n"
            self.assertNotEqual(self._build_diagnostics(CRYPTO, code), [], call)


class TestInternalArithmetic(_SharedStoreTestCase):
    def test_no_other_package_can_use_it(self) -> None:
        # Calling a constructor shows that the class is still there: a name that doesn't exist gives E0101, and as a type both give E0102.
        for module, name, arguments, code in (("NISTCurve", "NISTCurve", "", "E0115"), ("ShortWeierstrass", "ShortWeierstrass", "", "E0115"), ("ShortWeierstrass", "CurvePoint<4>", "", "E0115"), ("PrimeField", "LimbArray<4>", "", "E0115"),
                                              ("Edwards25519", "EdPoint", "", "E0115"), ("Field25519", "Field25519", "", "E0115"),
                                              ("Limbs", "Limbs", "", "E0115"), ("Limbs", "Missing", "", "E0101")):
            found = self._build_diagnostics(CRYPTO, f"import Library.Crypto.{module};\nvoid main() {{ {name}({arguments}); }}\n")
            self.assertTrue(any(code in d and name.partition("<")[0] in d for d in found), (name, found))


if __name__ == "__main__":
    unittest.main()
