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
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.Crypto.{AESGCM, BLAKE2b, BLAKE2s, ChaCha20, ConstantTime, Digest, ECDH, Ed25519, HKDF, HMAC, KeyPair, MLKEM, NISTCurve, PBKDF2, Poly1305, RSA, SHA3, SecretStream, X25519, X509Key};
import Library.System.File;

/// Reads the secret, 96 bytes or the text of a key.
MemoryRange<u8> read(string path) {
	MemoryRange<u8> text = MemoryRange.allocate<u8>(File.info(path).size);
	File file = File.openRead(path);
	try {
		i64 filled = 0;
		while (filled < text.length) {
			filled += file.read(text.sliceFrom(filled));
		}
	} finally {
		file.close();
	}
	return text;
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
		key.sign(key.kind == X509PublicKeyKind.RSA ? X509SignatureAlgorithm.RsaPssSha256 : X509SignatureAlgorithm.EcdsaSha256, "message".toBytes()).wipe();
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
	} else if (words[0] == "stream") {
		stream(key, text);
	} else if (words[0] == "key") {
		privateKey(words[1], secret);
	} else {
		throw InvalidArgumentError(what);
	}
	text.wipe();
	secret.wipe();
}

void main() {
	run(Runtime.arg(1), read(Runtime.arg(2)));
	Clock.sleepMillis(60000);
}
"""
OPERATIONS = ("nothing", "copy", "aes 128", "aes 256", "chacha", "xchacha", "poly1305", "equals", "hmac 256", "hmac 384", "hkdf", "pbkdf2", "blake2b", "blake2s",
              "shake", "x25519 publicKey", "x25519 sharedSecret", "ed25519 publicKey", "ed25519 sign", "p256 publicKey", "p256 sharedSecret", "p256 sign",
              "p384 publicKey", "p384 sharedSecret", "p384 sign", "mlkem keyGen", "mlkem encapsulate", "mlkem decapsulate", "stream",
              "key parse", "key sign", "rsa parse", "rsa sign")
ADDR_NO_RANDOMIZE, FUTEX = 0x0040000, 202
PTRACE_ATTACH, PTRACE_DETACH, PTRACE_GETREGSET = 16, 17, 0x4204
NT_PRSTATUS, NT_X86_XSTATE = 1, 0x202
WORD = 8


class IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("length", ctypes.c_size_t)]


def fixed_addresses() -> None:
    ctypes.CDLL(None).personality(ADDR_NO_RANDOMIZE)


def words(data: bytes) -> list[bytes]:
    return [data[at:at + WORD] for at in range(0, len(data) - WORD + 1, WORD)]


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


def left(program: Path, operation: str, secret: Path) -> tuple[int, bytes, bytes]:
    """The stack pointer of the program while it sleeps, its stack, and its registers."""
    same = secret.with_name("secret")  # the name is on the stack too
    shutil.copyfile(secret, same)
    child = subprocess.Popen([program, operation.replace("rsa ", "key "), same], preexec_fn=fixed_addresses, env={}, stderr=subprocess.PIPE)
    try:
        end = time.monotonic() + KILL_AFTER
        while (call := Path(f"/proc/{child.pid}/syscall").read_text().split())[0] != str(FUTEX):
            if child.poll() is not None or time.monotonic() > end:
                raise AssertionError(f"{operation}: {child.stderr.read()}")
            time.sleep(0.002)
        [line] = [line for line in Path(f"/proc/{child.pid}/maps").read_text().splitlines() if line.endswith("[stack]")]
        start, stop = (int(address, 16) for address in line.split()[0].split("-"))
        with open(f"/proc/{child.pid}/mem", "rb") as opened:
            opened.seek(start)
            stack = opened.read(stop - start)
        return int(call[-2], 16) - stop, stack, registers(child.pid)
    finally:
        child.kill()
        child.wait()
        child.stderr.close()


def compiler(folder: Path, name: str, options: str) -> dict[str, str]:
    script = folder / re.sub(r"\W", "", f"{name}{options}.sh")
    script.write_text(f'#!/bin/sh\nexec {name} "$@" {options}\n')
    script.chmod(0o755)
    return {"BTRC_CC": str(script)}


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64", "reads another process's registers with ptrace")
class TestNothingIsLeftBehind(LimitsTestCase):
    maxDiff = None

    def secrets(self) -> dict[str, tuple[Path, Path]]:
        made = {}
        for kind in ("bytes", "key", "rsa"):
            pair = made[kind] = (self.tmp / f"{kind}.1", self.tmp / f"{kind}.2")
            for number, file in enumerate(pair):
                if kind == "bytes":
                    # The first byte is small, so that the first 48 are a number below the order of P-384.
                    file.write_bytes(b"\7" + random.Random(number).randbytes(95))
                else:
                    options = ("RSA", "-pkeyopt", "rsa_keygen_bits:2048") if kind == "rsa" else ("EC", "-pkeyopt", "ec_paramgen_curve:P-256")
                    subprocess.run([_find_openssl3(), "genpkey", "-algorithm", *options, "-out", file], check=True, capture_output=True, timeout=60)
        return made

    @staticmethod
    def measure(program: Path, operation: str, secrets: dict[str, tuple[Path, Path]], title: str) -> tuple[list[int], list[int]]:
        one, other = secrets.get(operation.split()[0], secrets["bytes"])
        runs = [left(program, operation, file) for file in (one, one, other)]
        sp, stack, held = runs[0]
        assert {len(run[1]) for run in runs} == {len(stack)} and {run[0] for run in runs} == {sp}, [(run[0], len(run[1])) for run in runs]

        def differ(part: int) -> list[int]:
            first, again, changed = (words(run[part]) for run in runs)
            return [at * WORD for at, (a, b, c) in enumerate(zip(first, again, changed, strict=True)) if a == b != c]
        found = [at - len(stack) - sp for at in differ(1)]
        print(f"{title} {operation}: stack {len(found)} from {min(found, default=0)} to {max(found, default=0)}, registers {differ(2)[:12]}", flush=True)
        return found, differ(2)

    def test_measure(self) -> None:
        secrets = self.secrets()
        for name, options in (("gcc", "-O2"), ("gcc", "-O3"), ("clang", "-O2"), ("clang", "-O3"), ("gcc", "-O0")):
            if shutil.which(name) is None:
                print("no", name)
                continue
            with mock.patch.dict(os.environ, compiler(self.tmp, name, options)):
                program = self.build(re.sub(r"\W", "", f"Left{name}{options}"), PROGRAM, profile="release")
            for operation in OPERATIONS:
                self.measure(program, operation, secrets, f"{name} {options}")


if __name__ == "__main__":
    unittest.main()
