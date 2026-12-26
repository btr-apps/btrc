"""Published vectors for `Library.Crypto`, and SecureChannel's handshake.

Every vector is written out here with its source. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_vectors
"""

from __future__ import annotations

import hashlib
import unittest

from rsa_oracle import rsa_key
from test_stdlib_crypto_scripting import _SharedStoreTestCase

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


if __name__ == "__main__":
    unittest.main()
