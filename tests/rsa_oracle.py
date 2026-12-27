"""RSA in Python's integers, by the steps of RFC 8017, to compare `Library.Crypto.RSA` with. Its keys come from a seed and protect nothing."""

from __future__ import annotations

import functools
import hashlib
import math
import random
from typing import NamedTuple

E = 65537
SMALL = math.prod(each for each in range(3, 2000, 2) if all(each % other for other in range(3, 45, 2) if other < each))


class RSAKey(NamedTuple):
    n: int
    d: int
    p: int
    q: int
    dP: int
    dQ: int
    qInv: int

    def sign(self, em: bytes) -> str:
        return f"{pow(int.from_bytes(em, 'big'), self.d, self.n):0{len(em) * 2}x}"


def prime(pick: random.Random, bits: int) -> int:
    """A number with its two highest bits set that is prime for Fermat's test."""
    while True:
        n = pick.getrandbits(bits) | 3 << bits - 2 | 1
        if n % E != 1 and math.gcd(n, SMALL) == 1 and all(pow(base, n - 1, n) == 1 for base in (2, 3, 5)):
            return n


@functools.cache
def rsa_key(bits: int = 2048, seed: int = 8) -> RSAKey:
    pick = random.Random(seed)
    p, q = prime(pick, bits // 2), prime(pick, bits // 2)
    d = pow(E, -1, (p - 1) * (q - 1))
    return RSAKey(p * q, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p))


def pss_signature(key: RSAKey, message: bytes, salt: bytes) -> str:
    """RSASSA-PSS with SHA-256."""
    length, h = key.n.bit_length() // 8, hashlib.sha256(bytes(8) + hashlib.sha256(message).digest() + salt).digest()
    mask = b"".join(hashlib.sha256(h + i.to_bytes(4, "big")).digest() for i in range(length // 32))
    db = bytes(length - len(salt) - 32 - 2) + b"\x01" + salt
    masked = bytearray(a ^ b for a, b in zip(db, mask))
    masked[0] &= 0x7F
    return key.sign(bytes(masked) + h + b"\xbc")


def pkcs1_signature(key: RSAKey, message: bytes) -> str:
    """RSASSA-PKCS1-v1_5 with SHA-256."""
    info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message).digest()
    return key.sign(b"\0\1" + b"\xff" * (key.n.bit_length() // 8 - len(info) - 3) + b"\0" + info)
