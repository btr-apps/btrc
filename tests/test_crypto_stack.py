"""What functions with `@dataIndependentTiming` leave behind when they return: on the stack below them, and in the processor's registers.

A program is started twice with different secrets at the same addresses, does one thing, and sleeps. Whatever is different then on its
stack or in its registers comes from the secret, in whatever form it is there. It needs no list of the forms.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_stack
"""

from __future__ import annotations

import ctypes
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

SECONDS = 60
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.Core.Bytes.Hex;
import Library.Crypto.{AESGCM, BigInt, BLAKE2b, BLAKE2s, ChaCha20, ConstantTime, Digest, ECDH, Ed25519, HKDF, HMAC, KeyPair, MLKEM, NISTCurve, PBKDF2, Poly1305, SHA3, SHA512, SecretStream, X25519, X509Key};
import Library.Net.{TLSKeySchedule, TLSWireTable};
import Library.System.Terminal;

/// Reads the secret from the input, which has `length` bytes as hexadecimal digits, and leaves no copies either.
@dataIndependentTiming MemoryRange<u8> read(i64 length) {
	string text = "";
	while (text.length < 2 * length) {
		text += Stdio.readStdin(2 * length - text.length);
	}
	return Hex.decode(text);
}

/// Computes with the secret in functions that don't have the annotation, since they are for public numbers.
void careless(MemoryRange<u8> key) {
	key[0] |= 1;
	BigInt number = BigInt.fromBigEndian(key);
	number.modPow(BigInt.fromU64(65537), number + BigInt.fromU64(2)).wipe();
	SHA512.hash(key).wipe();
}

void record(TLSCipherSuite suite, MemoryRange<u8> secret, MemoryRange<u8> buffer) {
	TLSRecordCipher writer = TLSRecordCipher(suite, secret);
	try {
		MemoryRange<u8> sealed = writer.seal(TLSContentType.ApplicationData, buffer, 1000);
		TLSRecordCipher reader = TLSRecordCipher(suite, secret);
		try {
			reader.open(sealed);
		} finally {
			reader.close();
		}
	} finally {
		writer.close();
	}
}

void aes(MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	AESGCMScratch scratch = AESGCMScratch();
	AESGCMKey made = AESGCMKey(key);
	AESGCM.sealInPlace(made, nonce, text, nonce, scratch);
	AESGCM.openInPlace(made, nonce, text, nonce, scratch);
}

void chacha(MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	ChaCha20Poly1305Scratch scratch = ChaCha20Poly1305Scratch();
	ChaCha20Poly1305.sealInPlace(key, nonce, text, nonce, scratch);
	ChaCha20Poly1305.openInPlace(key, nonce, text, nonce, scratch);
}

void curve(NISTCurve curve, string what, MemoryRange<u8> key) {
	if (what == "publicKey") {
		curve.publicKey(key).wipe();
	} else if (what == "sharedSecret") {
		MemoryRange<u8> other = key.clone();
		other.fill(1);
		curve.sharedSecret(key, curve.publicKey(other)).wipe();
	} else {
		MemoryRange<u8> hash = key.clone();
		hash.fill(2);
		curve.signHash(key, hash).wipe();
	}
}

void privateKey(string what, MemoryRange<u8> text) {
	X509PrivateKey key = X509PrivateKey.parsePEMBytes(text);
	if (what == "sign") {
		key.sign(X509SignatureAlgorithm.RsaPssSha256, "message".toBytes()).wipe();
	}
}

void mlkem(string what, MemoryRange<u8> secret) {
	if (what == "keyGen") {
		MLKEM768.keyGenFromSeeds(secret.subrange(0, 32), secret.subrange(32, 32)).wipe();
		return;
	}
	MemoryRange<u8> fixed = MemoryRange.allocate<u8>(32);
	KeyPair pair = MLKEM768.keyGenFromSeeds(fixed, fixed);
	var (ciphertext, shared) = MLKEM768.encapsulateWithRandomness(pair.publicKey, secret.subrange(0, 32));
	shared.wipe();
	if (what == "decapsulate") {
		MLKEM768.decapsulate(pair.secretKey, ciphertext).wipe();
	}
	ciphertext.wipe();
}

void stream(MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> header = MemoryRange.allocate<u8>(24);
	MemoryRange<u8> frame = MemoryRange.allocate<u8>(0);
	SecretStreamPush push = SecretStreamPush.initWithHeader(key, header);
	try {
		frame = push.push(text, header);
		push.rekey();
	} finally {
		push.close();
	}
	SecretStreamPull pull = SecretStreamPull.init(key, header);
	try {
		var (opened, _) = pull.pull(frame, header);
		opened.wipe();
	} finally {
		pull.close();
	}
	frame.wipe();
}

void run(string what, MemoryRange<u8> secret) {
	Vector<string> words = what.split(" ");
	MemoryRange<u8> key = secret.length == 96 ? secret.subrange(0, 32) : secret;
	MemoryRange<u8> fixed = MemoryRange.allocate<u8>(32);
	MemoryRange<u8> text = MemoryRange.allocate<u8>(1040);
	if (words[0] == "nothing") {
		fixed.wipe();
	} else if (words[0] == "careless") {
		careless(key);
	} else if (words[0] == "copy") {
		text.copyRange(0, secret, 0, 96);
	} else if (words[0] == "aes") {
		aes(words[1] == "128" ? key.subrange(0, 16) : key, text);
	} else if (words[0] == "chacha") {
		chacha(key, text);
	} else if (words[0] == "xchacha") {
		XChaCha20Poly1305.seal(key, fixed.subrange(0, 24), text, fixed).wipe();
	} else if (words[0] == "poly1305") {
		Poly1305.compute(key, text).wipe();
	} else if (words[0] == "equals") {
		text.fill(ConstantTime.equals(key, key) ? 0 : 1);
	} else if (words[0] == "hmac") {
		HMAC.compute(words[1] == "256" ? HashAlgorithm.SHA256 : HashAlgorithm.SHA384, key, text).wipe();
	} else if (words[0] == "hkdf") {
		HKDF.deriveKey(HashAlgorithm.SHA256, key, fixed, fixed, 100).wipe();
	} else if (words[0] == "pbkdf2") {
		PBKDF2.deriveKey(HashAlgorithm.SHA256, key, fixed, 3, 40).wipe();
	} else if (words[0] == "blake2b") {
		BLAKE2b hash = BLAKE2b(32, key);
		hash.update(text);
		hash.finishInto(text);
	} else if (words[0] == "blake2s") {
		BLAKE2s hash = BLAKE2s(32, key);
		hash.update(text);
		hash.finishInto(text);
	} else if (words[0] == "shake") {
		SHAKE256.xof(key, 200).wipe();
	} else if (words[0] == "x25519") {
		if (words[1] == "publicKey") {
			X25519.publicKey(key).wipe();
		} else {
			fixed[0] = 9;
			X25519.scalarMult(key, fixed).wipe();
		}
	} else if (words[0] == "ed25519") {
		if (words[1] == "publicKey") {
			Ed25519.publicKeyFromSeed(key).wipe();
		} else {
			Ed25519.sign(key, fixed).wipe();
		}
	} else if (words[0] == "p256") {
		curve(NISTCurve.p256(), words[1], key);
	} else if (words[0] == "p384") {
		curve(NISTCurve.p384(), words[1], secret.subrange(0, 48));
	} else if (words[0] == "mlkem") {
		mlkem(words[1], secret);
	} else if (words[0] == "record") {
		record(words[1] == "aes" ? TLSCipherSuite.Aes128GcmSha256 : TLSCipherSuite.ChaCha20Poly1305Sha256, key, text);
	} else if (words[0] == "stream") {
		stream(key, text);
	} else if (words[0] == "ec" || words[0] == "rsa") {
		privateKey(words[1], secret);
	} else {
		throw InvalidArgumentError(what);
	}
	text.wipe();
	secret.wipe();
}

void main() {
	run(Runtime.arg(1).trim(), read(Runtime.arg(2).parseI64() || 0));
	Clock.sleepMillis(SECONDS000);
}
""".replace("SECONDS", str(SECONDS))
OPERATIONS = (
    "nothing", "aes 128", "aes 256", "chacha", "xchacha", "poly1305", "equals", "hmac 256", "hmac 384", "hkdf", "pbkdf2", "blake2b", "blake2s", "shake", "stream",
    "record aes", "record chacha", "x25519 publicKey", "x25519 sharedSecret", "ed25519 publicKey", "ed25519 sign", "p256 publicKey", "p256 sharedSecret",
    "p256 sign", "p384 publicKey", "p384 sharedSecret", "p384 sign", "mlkem keyGen", "mlkem encapsulate", "mlkem decapsulate", "ec parse", "rsa parse",
    "rsa sign")
ADDR_NO_RANDOMIZE, FUTEX = 0x0040000, 202
FS_BASE, GUARD = 21 * 8, 0x28  # where the register is in the kernel's list, and the C library's random number behind its address
PTRACE_ATTACH, PTRACE_DETACH, PTRACE_GETREGSET = 16, 17, 0x4204
NT_PRSTATUS, NT_X86_XSTATE = 1, 0x202
WORD = 8


class IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("length", ctypes.c_size_t)]


def fixed_addresses() -> None:
    ctypes.CDLL(None).personality(ADDR_NO_RANDOMIZE)


def words(data: bytes, guard: bytes) -> list[bytes]:
    """The words of `data`, with nothing for the C library's own random number, and for a time of the clock, in seconds or in nanoseconds."""
    now, found = time.monotonic(), [data[at:at + WORD] for at in range(0, len(data) - WORD + 1, WORD)]
    return [b"" if each == guard or any(abs(int.from_bytes(each, "little") / unit - now) < KILL_AFTER + SECONDS for unit in (1, 1e9)) else each
            for each in found]


def registers(pid: int) -> bytes:
    """The registers of a stopped process: the general ones, and then everything the kernel saves of the vector registers."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
    if libc.ptrace(PTRACE_ATTACH, pid, None, None) != 0:
        raise OSError(ctypes.get_errno(), "ptrace")
    os.waitpid(pid, 0)
    found = b""
    for note in (NT_PRSTATUS, NT_X86_XSTATE):
        room = ctypes.create_string_buffer(16384)
        vector = IOVec(ctypes.addressof(room), len(room))
        if libc.ptrace(PTRACE_GETREGSET, pid, note, ctypes.byref(vector)) != 0:
            raise OSError(ctypes.get_errno(), "PTRACE_GETREGSET")
        found += room.raw[:vector.length]
    libc.ptrace(PTRACE_DETACH, pid, None, None)
    return found


def left(program: Path, operation: str, secret: bytes) -> tuple[int, list[bytes], list[bytes]]:
    """Where the stack pointer of the program is while it sleeps, counted from the stack's end, and the words of its stack and its registers."""
    child = subprocess.Popen([program, operation.ljust(24), str(len(secret))], preexec_fn=fixed_addresses, env={}, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        child.stdin.write(secret.hex().encode())
        child.stdin.flush()
        end = time.monotonic() + KILL_AFTER
        # It sleeps on a futex. It can have waited on another one before, but not for so long.
        call, asleep = ["running"], 0
        while asleep < 10:
            time.sleep(0.005)
            before, call = call, Path(f"/proc/{child.pid}/syscall").read_text().split()
            asleep = asleep + 1 if call[0] == str(FUTEX) and call == before else 0
            if child.poll() is not None or time.monotonic() > end:
                raise AssertionError(f"{operation}: {child.stderr.read()}")
        [line] = [line for line in Path(f"/proc/{child.pid}/maps").read_text().splitlines() if line.endswith("[stack]")]
        start, stop = (int(address, 16) for address in line.split()[0].split("-"))
        with open(f"/proc/{child.pid}/mem", "rb") as opened:
            opened.seek(start)
            stack, held = opened.read(stop - start), registers(child.pid)
            # Some frames of the C library have its random number, to notice a write behind the end of an array.
            opened.seek(int.from_bytes(held[FS_BASE:FS_BASE + WORD], "little") + GUARD)
            guard = opened.read(WORD)
        return int(call[-2], 16) - stop, words(stack, guard), words(held, guard)
    finally:
        child.kill()
        child.wait()
        child.stdin.close()
        child.stderr.close()


def compiler(folder: Path, name: str, options: str) -> dict[str, str]:
    script = folder / re.sub(r"\W", "", f"{name}{options}.sh")
    # Nix has its clang add -D_FORTIFY_SOURCE, whose `open` the binder can't read.
    script.write_text(f'#!/bin/sh\nNIX_HARDENING_ENABLE= exec {name} "$@" {options}\n')
    script.chmod(0o755)
    return {"BTRC_CC": str(script)}


def changing(runs: list[tuple], part: int) -> dict[int, list[str]]:
    """The words that the last run alone has, by the byte where they are, on the stack for part 1 and in the registers for part 2. The runs before
    it had another secret. If one of those has the same word as the last, no secret made the difference: something only came at another time."""
    return {at * WORD: [word.hex() for word in each] for at, each in enumerate(zip(*(run[part] for run in runs), strict=True)) if each[-1] not in each[:-1]}


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64", "reads another process's registers with ptrace")
class TestNothingIsLeftBehind(LimitsTestCase):
    maxDiff, idle = None, {}

    def secrets(self) -> dict[str, list[bytes]]:
        """Two secrets of each kind. Their lengths are the same, and one is there twice, so that random numbers show as well."""
        # The first byte is small, so that the first 48 are a number below the order of P-384.
        made = {"": [b"\7" + random.Random(number).randbytes(95) for number in range(2)]}
        for kind, *options in (("ec", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"), ("rsa", "RSA", "-pkeyopt", "rsa_keygen_bits:2048")):
            by_size: dict[int, list[bytes]] = {}
            while not (pairs := [each for each in by_size.values() if len(each) == 2]):
                key = subprocess.run([_find_openssl3(), "genpkey", "-algorithm", *options], check=True, capture_output=True, timeout=60).stdout
                by_size.setdefault(len(key), []).append(key)
            [made[kind]] = pairs
        return {kind: [one, one, other] for kind, (one, other) in made.items()}

    def differing(self, program: Path, operation: str, secrets: list[bytes]) -> tuple[dict, dict]:
        """The words that differ between runs with these secrets: on the stack, counted from the stack pointer, and in the kernel's list of registers.
        The C library starts a program with random numbers, which are in the frames that are still in use if nothing is done, too."""
        runs, key = [left(program, operation, secret) for secret in secrets], (program, secrets[0])
        idle = self.idle[key] = self.idle.get(key) or [left(program, "nothing", secret) for secret in secrets]
        [sp], [size] = {run[0] for run in runs + idle}, {len(run[1]) for run in runs + idle}
        top = size * WORD + sp
        used = {at for at in changing(idle, 1) if at >= top}
        return {at - top: each for at, each in changing(runs, 1).items() if at not in used}, changing(runs, 2)

    def program(self, name: str, options: str) -> Path:
        with mock.patch.dict(os.environ, compiler(self.tmp, name, options)):
            return self.build(re.sub(r"\W", "", f"Left{name}{options}"), PROGRAM, profile="release")

    def test_no_secret_stays_on_the_stack_or_in_a_register(self) -> None:
        secrets = self.secrets()
        with open("/proc/cpuinfo") as processor:
            has_high = " avx512vl " in processor.read()
        # What is cleared below the last annotated function is a number in spec/targets/c/vectors.btrd, and three quarters of it have to be enough:
        # another version of a compiler, or another processor, needs a little more. If this fails, a function between that one and those with the
        # words that are left computes with a secret and needs the annotation.
        for name, options in (("gcc", "-O2"), ("gcc", "-O3"), ("gcc", "-O0"), ("clang", "-O2"), ("clang", "-O3")):
            with self.subTest(compiler=name, options=options):
                if shutil.which(name) is None:
                    self.skipTest(f"needs {name}")
                program = self.program(name, f"{options} -DBTRC_BELOW={6144 if options == '-O0' else 1536}")
                self.assertGreater(len(self.differing(program, "careless", secrets[""])[0]), 8, "the search finds nothing")
                self.assertTrue(self.differing(program, "copy", secrets[""])[1] or not has_high, "the search finds nothing in registers")
                found = {operation: self.differing(program, operation, secrets.get(operation.split()[0], secrets[""])) for operation in OPERATIONS}
                self.assertEqual({operation: each for operation, each in found.items() if each != ({}, {})}, {})


if __name__ == "__main__":
    unittest.main()
