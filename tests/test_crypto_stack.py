"""What functions with `@dataIndependentTiming` leave behind when they return: on the stack below them, in the processor's registers, and in
memory that they have given back.

A program is started twice with different secrets at the same addresses, does one thing, and sleeps. Whatever is different then on its
stack, in its registers or in the rest of its memory comes from the secret, in whatever form it is there. It needs no list of the forms. A
signature and a public key come from the secret too, and may stay.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_stack
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import random
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import real_headers
from shared_tools import address_sanitizer
from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3

SECONDS = 60
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.Core.Bytes.{Bytes, Hex};
import Library.Crypto.{AESGCM, BigInt, BLAKE2b, BLAKE2s, ChaCha20, ConstantTime, Digest, ECDH, Ed25519, Errors, HKDF, HMAC, KeyPair, MLKEM, NISTCurve, PBKDF2, Poly1305, SHA3, SHA512, SecretStream, X25519, X509Key};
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
	bool _odd = number.modPow(BigInt.fromU64(65537), number + BigInt.fromU64(2)).isOdd;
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
	AESGCM cipher = AESGCM(key);
	cipher.sealInPlace(nonce, text, nonce);
	cipher.openInPlace(nonce, text, nonce);
}

void chacha(MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	ChaCha20Poly1305 cipher = ChaCha20Poly1305(key);
	cipher.sealInPlace(nonce, text, nonce);
	cipher.openInPlace(nonce, text, nonce);
}

/// Has four words of the secret in the variables of its caller.
@inline void mix(const MemoryRange<u8> key, MemoryRange<u64> out) {
	u64[4] parts = [Bytes.readU64LE(key, 0), Bytes.readU64LE(key, 8), Bytes.readU64LE(key, 16), Bytes.readU64LE(key, 24)];
	for (i64 round = 0; round < 40; round += 1) {
		parts[round & 3] = parts[round + 1 & 3] * 31 + (parts[round & 3] ^ parts[round + 2 & 3]);
		out[0] = parts[out.length & 3];
	}
	out.wipe();
}

class Made {
	@dataIndependentTiming Made(MemoryRange<u8> key, MemoryRange<u64> out) { mix(key, out); }
}

class Ended {
	private MemoryRange<u8> key;
	private MemoryRange<u64> out;
	Ended(MemoryRange<u8> key, MemoryRange<u64> out) {
		self.key = key;
		self.out = out;
	}
	@dataIndependentTiming ~Ended() {
		try {
			mix(self.key, self.out);
		} catch (IError error) {
			self.out.wipe();
		}
	}
}

class Asked {
	private MemoryRange<u8> key;
	private MemoryRange<u64> out;
	Asked(MemoryRange<u8> key, MemoryRange<u64> out) {
		self.key = key;
		self.out = out;
	}
	@dataIndependentTiming void method() { mix(self.key, self.out); }
	@dataIndependentTiming bool getter {
		get {
			mix(self.key, self.out);
			return true;
		}
	}
	@dataIndependentTiming static void function(MemoryRange<u8> key, MemoryRange<u64> out) { mix(key, out); }
}

/// Two numbers and four, which are all that these functions have on the stack. The results are always the same.
@dataIndependentTiming i64 two(u64 secret, i64 index) {
	u64[2] parts = [secret ^ 0x1111111111111111, secret ^ 0x2222222222222222];
	parts[index & 1] += 1;
	return parts[(index + 1) & 1] == 0 ? 2 : 1;
}

@dataIndependentTiming i64 four(u64 secret, i64 index) {
	u64[4] parts = [secret ^ 0x1111111111111111, secret ^ 0x2222222222222222, secret ^ 0x3333333333333333, secret ^ 0x4444444444444444];
	parts[index & 3] += 1;
	return parts[(index + 1) & 3] == 0 ? 2 : 1;
}

/// Copies the secret, which leaves it in registers, and then calls a function of the C library that nothing has called before. A loader that
/// looks for the function only now puts these registers on the stack first, deeper than what is cleared.
class FirstCall {
	private u64[4] secret = [0; 4];
	private u64[4] copy = [0; 4];
	private u64[2000] one = [0; 2000];
	private u64[2000] two = [0; 2000];
	@dataIndependentTiming FirstCall(MemoryRange<u8> key) {
		for (i64 i = 0; i < 4; i += 1) {
			self.secret[i] = Bytes.readU64LE(key, i * 8);
		}
	}
	@dataIndependentTiming void run() {
		self.copy = self.secret;
		self.one = self.two;
		@wipe(self.copy);
		@wipe(self.secret);
	}
}

/// Runs code in each place that can have the annotation, `levels` calls down, where nothing that runs later writes.
i64 place(i64 levels, string what, MemoryRange<u8> key, MemoryRange<u64> out) {
	if (levels > 0) {
		i64 below = place(levels - 1, what, key, out);
		return below ^ (below >> 3) ^ levels;
	}
	if (what == "constructor") {
		Made(key, out);
	} else if (what == "destructor") {
		Ended(key, out);
	} else if (what == "method") {
		Asked(key, out).method();
	} else if (what == "getter") {
		out[0] = Asked(key, out).getter ? 0 : 1;
	} else if (what == "function") {
		Asked.function(key, out);
	} else if (what == "two") {
		return two(Bytes.readU64LE(key, 0), levels + 1);
	} else {
		return four(Bytes.readU64LE(key, 0), levels + 1);
	}
	return 1;
}

/// Opens what nobody has sealed, so an error leaves the functions.
void refused(string what, MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	try {
		if (what == "aes") {
			AESGCM(key).openInPlace(nonce, text, nonce);
		} else {
			ChaCha20Poly1305(key).openInPlace(nonce, text, nonce);
		}
		throw StateError("it was opened");
	} catch (AuthenticationError error) {
		nonce.wipe();
	}
}

/// Gives the signature, if there is one.
MemoryRange<u8> curve(NISTCurve curve, string what, MemoryRange<u8> key) {
	if (what == "publicKey") {
		curve.publicKey(key).wipe();
	} else if (what == "sharedSecret") {
		MemoryRange<u8> other = key.clone();
		other.fill(1);
		curve.sharedSecret(key, curve.publicKey(other)).wipe();
	} else {
		MemoryRange<u8> hash = key.clone();
		hash.fill(2);
		return curve.signHash(key, hash);
	}
	return MemoryRange.allocate<u8>(0);
}

void privateKey(string what, MemoryRange<u8> text) {
	X509PrivateKey key = X509PrivateKey.parsePEM(text);
	if (what == "sign") {
		key.sign(X509SignatureAlgorithm.RsaPssSha256, "message".toBytes()).wipe();
	}
}

/// Gives the public key that belongs to a secret one.
MemoryRange<u8> mlkem(string what, MemoryRange<u8> secret) {
	if (what == "keyGen") {
		KeyPair made = MLKEM768.keyGenFromSeeds(secret.subrange(0, 32), secret.subrange(32, 32));
		made.wipe();
		return made.publicKey;
	}
	MemoryRange<u8> fixed = MemoryRange.allocate<u8>(32);
	KeyPair pair = MLKEM768.keyGenFromSeeds(fixed, fixed);
	var (ciphertext, shared) = MLKEM768.encapsulateWithRandomness(pair.publicKey, secret.subrange(0, 32));
	shared.wipe();
	if (what == "decapsulate") {
		MLKEM768.decapsulate(pair.secretKey, ciphertext).wipe();
	}
	ciphertext.wipe();
	return MemoryRange.allocate<u8>(0);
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

/// Gives what isn't secret in the result: a signature or a public key.
MemoryRange<u8> run(string what, MemoryRange<u8> secret) {
	MemoryRange<u8> shown = MemoryRange.allocate<u8>(0);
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
	} else if (words[0] == "firstCall") {
		FirstCall(key).run();
	} else if (words[0] == "aes") {
		aes(words[1] == "128" ? key.subrange(0, 16) : key, text);
	} else if (words[0] == "chacha") {
		chacha(key, text);
	} else if (words[0] == "place") {
		MemoryRange<u64> out = MemoryRange.allocate<u64>(1);
		fixed[0] = u8(place(300, words[1], key, out) & 255);
		out.wipe();
	} else if (words[0] == "refused") {
		refused(words[1], key, text);
	} else if (words[0] == "xchacha") {
		XChaCha20Poly1305(key).seal(fixed.subrange(0, 24), text, fixed).wipe();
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
		hash.reset();
	} else if (words[0] == "blake2s") {
		BLAKE2s hash = BLAKE2s(32, key);
		hash.update(text);
		hash.finishInto(text);
		hash.reset();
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
			shown = Ed25519.publicKeyFromSeed(key);
		} else {
			shown = Ed25519.sign(key, fixed);
		}
	} else if (words[0] == "p256") {
		shown = curve(NISTCurve.p256(), words[1], key);
	} else if (words[0] == "p384") {
		shown = curve(NISTCurve.p384(), words[1], secret.subrange(0, 48));
	} else if (words[0] == "mlkem") {
		shown = mlkem(words[1], secret);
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
	return shown;
}

void main() {
	MemoryRange<u8> shown = run(Runtime.arg(1).trim(), read(Runtime.arg(2).parseI64() || 0));
	if (Runtime.arg(3) == "show") {
		Console.print(Hex.encode(shown));
	} else {
		Clock.sleepMillis(SECONDS000);
	}
}
""".replace("SECONDS", str(SECONDS))
OPERATIONS = (
    "nothing", "place constructor", "place destructor", "place method", "place getter", "place function", "place two", "place four",
    "firstCall", "aes 128", "aes 256", "chacha", "refused aes", "refused chacha", "xchacha", "poly1305", "equals", "hmac 256", "hmac 384", "hkdf",
    "pbkdf2", "blake2b", "blake2s", "shake", "stream", "record aes", "record chacha", "x25519 publicKey", "x25519 sharedSecret",
    "ed25519 publicKey", "ed25519 sign", "p256 publicKey",
    "p256 sharedSecret", "p256 sign", "p384 publicKey", "p384 sharedSecret", "p384 sign", "mlkem keyGen", "mlkem encapsulate", "mlkem decapsulate",
    "ec parse", "rsa parse", "rsa sign")
ADDR_NO_RANDOMIZE, FUTEX = 0x0040000, 202
FS_BASE, GUARD = 21 * 8, 0x28  # where the register is in the kernel's list, and the C library's random number behind its address
PTRACE_ATTACH, PTRACE_DETACH, PTRACE_GETREGSET = 16, 17, 0x4204
NT_PRSTATUS, NT_X86_XSTATE = 1, 0x202
WORD, PAGE = 8, 4096
DIGITS = re.compile(rb"[0-9a-f\0]{8}")  # of the program's own input


class IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("length", ctypes.c_size_t)]


def fixed_addresses() -> None:
    ctypes.CDLL(None).personality(ADDR_NO_RANDOMIZE)


def words(data: bytes, guard: bytes) -> list[bytes]:
    """The words of `data`, with nothing for the C library's own random number, and for a time of the clock, in seconds, in nanoseconds, or in
    seconds with the nanoseconds in the next word."""
    now, found = time.monotonic(), [data[at:at + WORD] for at in range(0, len(data) - WORD + 1, WORD)]
    number = [int.from_bytes(each, "little") for each in found]
    seconds, nanoseconds = ([abs(each / unit - now) < KILL_AFTER + SECONDS for each in number] for unit in (1, 1e9))
    rest = [before and each < 10 ** 9 for before, each in zip([False, *seconds], number)]
    return [b"" if each == guard or any(time) else each for each, *time in zip(found, seconds, nanoseconds, rest, strict=True)]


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


def left(program: Path, operation: str, secret: bytes) -> tuple[int, list[bytes], list[bytes], dict[int, bytes]]:
    """Where the stack pointer of the program is while it sleeps, counted from the stack's end, the words of its stack and its registers, and the
    rest of the memory that it can write, by address."""
    child = subprocess.Popen([program, operation.ljust(24), str(len(secret)), "wait"], preexec_fn=fixed_addresses, env={}, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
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
        places = {}
        for line in Path(f"/proc/{child.pid}/maps").read_text().splitlines():
            if line.split()[1].startswith("rw"):
                places[tuple(int(address, 16) for address in line.split()[0].split("-"))] = line.split()[-1]
        [(start, stop)] = [place for place, name in places.items() if name == "[stack]"]
        with open(f"/proc/{child.pid}/mem", "rb") as opened:
            opened.seek(start)
            stack, held = opened.read(stop - start), registers(child.pid)
            # Some frames of the C library have its random number, to notice a write behind the end of an array.
            opened.seek(int.from_bytes(held[FS_BASE:FS_BASE + WORD], "little") + GUARD)
            guard = opened.read(WORD)
            memory = {}
            for (first, last), name in places.items():
                if name != "[stack]":
                    opened.seek(first)
                    memory[first] = opened.read(last - first)
        return int(call[-2], 16) - stop, words(stack, guard), words(held, guard), memory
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


def pieces(public: bytes) -> set[bytes]:
    """Every word that is in these bytes, in either order."""
    return {each[at:at + WORD] for each in (public, public[::-1]) for at in range(len(each) - WORD + 1)}


def kept(runs: list[tuple], public: bytes) -> dict[int, str]:
    """The words of the memory outside of the stack that the last run alone has, by their address, without those of `public` in either order of
    bytes. No secret are the lengths of a key's parts either, which are one or two small numbers or an address in a word, nor the program's input."""
    one, two, last = (run[3] for run in runs)
    known, found = pieces(public), {}
    for start, memory in last.items():
        for page in range(0, len(memory), PAGE):
            if memory[page:page + PAGE] == two[start][page:page + PAGE]:
                continue
            for at in range(page, page + PAGE, WORD):
                word = memory[at:at + WORD]
                if word == two[start][at:at + WORD] or one[start][at:at + WORD] != two[start][at:at + WORD] or word in known or DIGITS.fullmatch(word):
                    continue
                number = int.from_bytes(word, "little")
                if number & 0xffff0000ffff0000 and not any(first <= number <= first + len(each) for first, each in last.items()):
                    found[start + at] = word.hex()
    return found


class Operations(LimitsTestCase):
    """The program, and secrets for it."""

    EACH_ALONE = True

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

    def command(self, program: Path) -> list[Path]:
        return [program]

    def program(self, name: str, options: str) -> Path:
        found = real_headers.c_compiler(name)
        if found is None:
            raise real_headers.missing(self.id(), name)
        with mock.patch.dict(os.environ, compiler(self.tmp, found, options)):
            return self.build(re.sub(r"\W", "", f"Left{name}{options}"), PROGRAM, profile="release")


class TestTheAddressSanitizer(Operations):
    def test_it_finds_nothing(self) -> None:
        secrets = self.secrets()
        with address_sanitizer(self, self.tmp):
            program = self.build("Sanitized", PROGRAM, profile="release")
        for operation in OPERATIONS:
            secret = secrets.get(operation.split()[0], secrets[""])[0]
            ran = subprocess.run([program, operation, str(len(secret)), "show"], input=secret.hex().encode(), capture_output=True, timeout=KILL_AFTER,
                                 env={"ASAN_OPTIONS": "detect_leaks=0", "PATH": "/usr/bin"})
            self.assertEqual((ran.stderr.decode(), ran.returncode), ("", 0), operation)


class NothingIsLeftBehind(Operations):
    maxDiff, idle = None, {}
    left = staticmethod(left)

    def differing(self, program: Path, operation: str, secrets: list[bytes]) -> tuple[dict, dict]:
        """The words that differ between runs with these secrets and aren't public: on the stack, counted from the stack pointer, and in the kernel's
        list of registers.
        The C library starts a program with random numbers, which are in the frames that are still in use if nothing is done, too. One of their words
        has a single random byte, so that two runs can have the same by chance: a word counts as random if any two of the runs differ in it."""
        runs, key = [self.left(program, operation, secret) for secret in secrets], (program, secrets[0])
        idle = self.idle[key] = self.idle.get(key) or [self.left(program, "nothing", secret) for secret in secrets]
        [sp], [size] = {run[0] for run in runs + idle}, {len(run[1]) for run in runs + idle}
        top = size * WORD + sp
        used = {at * WORD for at, each in enumerate(zip(*(run[1] for run in idle), strict=True)) if len(set(each)) > 1 and at * WORD >= top}
        known = pieces(self.public(program, operation, secrets[-1]))
        stack, held = ({at: each for at, each in changing(runs, part).items() if bytes.fromhex(each[-1]) not in known} for part in (1, 2))
        return {at - top: each for at, each in stack.items() if at not in used}, held

    def public(self, program: Path, operation: str, secret: bytes) -> bytes:
        """What everybody may know after an operation: its result, unless that is secret, and what follows from that alone."""
        def shown(operation: str) -> bytes:
            ran = subprocess.run([*self.command(program), operation, str(len(secret)), "show"], input=secret.hex().encode(), check=True, capture_output=True, timeout=KILL_AFTER)
            return bytes.fromhex(ran.stdout.decode())
        if operation.startswith("rsa"):
            [line] = subprocess.run([_find_openssl3(), "rsa", "-noout", "-modulus"], input=secret, check=True, capture_output=True, timeout=KILL_AFTER).stdout.splitlines()
            n = int(line.removeprefix(b"Modulus="), 16)
            return n.to_bytes(256, "big") + (-pow(n, -1, 1 << 64) % (1 << 64)).to_bytes(WORD, "big")
        result = shown(operation)
        if operation == "ed25519 sign":
            key = shown("ed25519 publicKey")
            return result + key + hashlib.sha512(result[:32] + key + bytes(32)).digest()
        if operation == "mlkem keyGen":  # the matrix comes from the last 32 bytes of the public key
            return result + b"".join(hashlib.shake_128(result[-32:] + bytes([column, row])).digest(1680) for row in range(3) for column in range(3))
        return result

    def copies_stay(self) -> bool:
        """Whether the C library copies with registers that nothing uses afterwards."""
        with open("/proc/cpuinfo") as processor:
            return " avx512vl " in processor.read()

    def no_secret_stays(self, name: str, options: str) -> None:
        """On the stack or in a register."""
        secrets = self.secrets()
        # What is cleared below the last annotated function is a number in spec/targets/c/vectors.btrd, and three quarters of it have to be enough:
        # another version of a compiler, or another processor, needs a little more. If this fails, a function between that one and those with the
        # words that are left computes with a secret and needs the annotation. An argument that is a number belongs to the caller, and without
        # optimization the C compiler has it in the caller's variables, so -O0 leaves those two functions out.
        program = self.program(name, f"{options} -DBTRC_BELOW={9216 if options == '-O0' else 1536}")
        self.assertGreater(len(self.differing(program, "careless", secrets[""])[0]), 8, "the search finds nothing")
        self.assertTrue(self.differing(program, "copy", secrets[""])[1] or not self.copies_stay(), "the search finds nothing in registers")
        operations = [each for each in OPERATIONS if options != "-O0" or each not in ("place two", "place four")]
        found = {operation: self.differing(program, operation, secrets.get(operation.split()[0], secrets[""])) for operation in operations}
        self.assertEqual({operation: each for operation, each in found.items() if each != ({}, {})}, {})

    def no_secret_stays_in_memory(self) -> None:
        """In what was given back."""
        secrets, program = self.secrets(), self.program("cc", "-O2")
        found = {}
        for operation in OPERATIONS:
            own = secrets.get(operation.split()[0], secrets[""])
            runs = [self.left(program, operation, secret) for secret in own]
            if operation == "ed25519 sign":
                self.assertGreater(len(kept(runs, b"")), 8, "the search finds nothing")
            found[operation] = kept(runs, self.public(program, operation, own[-1]))
        self.assertEqual({operation: each for operation, each in found.items() if each}, {})


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64", "reads another process's registers with ptrace")
class TestNothingIsLeftBehind(NothingIsLeftBehind):
    def test_gcc(self) -> None:
        self.no_secret_stays("gcc", "-O2")

    def test_gcc_that_optimizes_more(self) -> None:
        self.no_secret_stays("gcc", "-O3")

    def test_gcc_without_optimization(self) -> None:
        self.no_secret_stays("gcc", "-O0")

    def test_clang(self) -> None:
        self.no_secret_stays("clang", "-O2")

    def test_clang_that_optimizes_more(self) -> None:
        self.no_secret_stays("clang", "-O3")

    def test_clang_without_optimization(self) -> None:
        self.no_secret_stays("clang", "-O0")

    def test_no_secret_stays_in_memory_that_was_given_back(self) -> None:
        self.no_secret_stays_in_memory()


if __name__ == "__main__":
    unittest.main()
