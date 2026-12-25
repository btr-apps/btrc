"""`Inflater` in `Library.Core`: a Deflate or Zlib stream read a part at a time, and all at once through `Deflate` and `Zlib`.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_inflater
"""

import random
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

PROGRAM = """
import Library.Core.Bytes.{Bytes, CRC32};
import Library.Core.Compression.{CompressionError, Deflate, Inflater, Zlib};
import Library.Core.Memory.Runtime;
import Library.System.File;

/// Reads the whole stream, `step` bytes at a time.
string readBy(MemoryRange<u8> packed, bool isZlib, i64 step, Vector<i64> cuts) {
	Vector<const MemoryRange<u8>> parts = [];
	i64 from = 0;
	for cut in cuts {
		parts.push(packed.subrange(from, cut - from));
		from = cut;
	}
	parts.push(packed.sliceFrom(from));
	MemoryRange<u8> into = MemoryRange.allocate<u8>(step + 2);
	CRC32 sum = CRC32();
	i64 total = 0;
	try {
		Inflater stream = isZlib ? Inflater.zlib(parts) : Inflater.raw(parts);
		i64 before = Runtime.allocationCount();
		MemoryRange<u8> output = into.subrange(1, step);
		while (true) {
			i64 count = stream.read(output);
			for (i64 i = 1; i <= count; i += 1) {
				sum.updateByte(into[i]);
			}
			total += count;
			if (count < step) {
				break;
			}
		}
		i64 allocated = Runtime.allocationCount() - before;
		if (into[0] != 0 || into[step + 1] != 0) {
			return "wrote beside the range";
		}
		return f"{total} {sum.finish()} finished={stream.isFinished} used={stream.inputUsed} allocated={allocated}";
	} catch (CompressionError error) {
		return f"error after {total}: {error.message()}";
	}
}

string whole(MemoryRange<u8> packed, bool isZlib, i64? most) {
	try {
		if (isZlib) {
			MemoryRange<u8> plain = Zlib.decompress(packed, most);
			return f"{plain.length} {CRC32.compute(plain)}";
		}
		var (plain, used) = Deflate.decompressWithConsumed(packed, most);
		return f"{plain.length} {CRC32.compute(plain)} used={used}";
	} catch (CompressionError error) {
		return f"error: {error.message()}";
	}
}

i32 main(Vector<string> args) {
	string what = args[1];
	bool isZlib = args[2] == "zlib";
	for (i64 at = 3; at < args.length; at += 1) {
		MemoryRange<u8> packed = File.readBytes(args[at]);
		if (what == "whole") {
			Console.print(whole(packed, isZlib, null));
		} else if (what == "limits") {
			i64 length = Zlib.decompress(packed).length;
			Vector<i64> limits = [0, length - 1, length, length + 1];
			for limit in limits {
				Console.print(whole(packed, true, limit));
			}
		} else if (what == "steps") {
			Vector<i64> steps = [1, 7, 32769, 1000000];
			for step in steps {
				Console.print(readBy(packed, isZlib, step, []));
			}
		} else if (what == "cuts") {
			for (i64 cut = 0; cut <= packed.length; cut += 1) {
				Console.print(readBy(packed, isZlib, 1000, [cut]));
			}
			Vector<i64> everywhere = [];
			for (i64 cut = 0; cut <= packed.length; cut += 1) {
				everywhere.push(cut);
				everywhere.push(cut);
			}
			Console.print(readBy(packed, isZlib, 1000, everywhere));
		} else if (what == "short") {
			for (i64 length = 0; length < packed.length; length += 1) {
				Console.print(readBy(packed.subrange(0, length), isZlib, 7, []));
				Console.print(whole(packed.subrange(0, length), isZlib, null));
			}
		} else {
			Inflater stream = Inflater.zlib([packed]);
			MemoryRange<u8> into = MemoryRange.allocate<u8>(100);
			for (i64 again = 0; again < 3; again += 1) {
				try {
					Console.print(stream.read(into));
				} catch (CompressionError error) {
					Console.print(error.message());
				}
			}
		}
	}
	return 0;
}
"""


def packed(data: bytes, level: int = 6, strategy: int = zlib.Z_DEFAULT_STRATEGY, wbits: int = 15, flush: int = 0) -> bytes:
    """`data` compressed by zlib, with a stored block of no bytes after every `flush` bytes."""
    maker = zlib.compressobj(level, zlib.DEFLATED, wbits, 9, strategy)
    if not flush:
        return maker.compress(data) + maker.flush()
    parts = [maker.compress(data[at:at + flush]) + maker.flush(zlib.Z_FULL_FLUSH) for at in range(0, len(data), flush)]
    return b"".join(parts) + maker.flush()


def with_copies(start: bytes, copies: list[tuple[int, int]]) -> bytes:
    """A raw stream of one block with the fixed codes: `start`, and after it copies, each as its length and distance."""
    bits: list[int] = []

    def code(value: int, count: int) -> None:
        bits.extend(value >> n & 1 for n in reversed(range(count)))

    def extra(value: int, count: int) -> None:
        bits.extend(value >> n & 1 for n in range(count))

    extra(0b011, 3)
    for byte in start:
        code(0x30 + byte, 8) if byte < 144 else code(0x190 + byte - 144, 9)
    for length, distance in copies:
        if length == 258:
            code(0b11000101, 8)
        else:
            more = max((length - 3).bit_length() - 3, 0)
            symbol = 257 + 4 * more + (length - 3 >> more)
            code(symbol - 256, 7) if symbol < 280 else code(0b11000000 + symbol - 280, 8)
            extra(length - 3 & (1 << more) - 1, more)
        more = max((distance - 1).bit_length() - 2, 0)
        code(2 * more + (distance - 1 >> more), 5)
        extra(distance - 1 & (1 << more) - 1, more)
    code(0, 7)
    bits += [0] * (-len(bits) % 8)
    return bytes(sum(bit << n for n, bit in enumerate(bits[at:at + 8])) for at in range(0, len(bits), 8))


class Streams(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        package = cls.folder / "Streams"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Streams", "Library.Core", "Library.System"))
        (package / "Main.btrc").write_text(PROGRAM)
        result = build(package, cls.folder / "store", jobs=2)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        cls.executable = result.executable
        source = random.Random(1951)
        words = [bytes(source.randrange(97, 123) for _ in range(source.randrange(2, 9))) for _ in range(300)]
        text = b" ".join(source.choice(words) for _ in range(40000))
        noise = source.randbytes(70000)
        # Copies of every distance up to 32768, over places where a read ends too.
        far = noise[:32768] + b"".join(noise[at:at + 300] for at in range(0, 32400, 50)) + noise[:32768] * 2
        cls.plain = {"empty": b"", "one": b"x", "run": b"ab" * 100000, "text": text, "noise": noise, "far": far,
                     "high": b"\xff" * 100000}

    def run_program(self, what: str, streams: list[bytes], kind: str = "zlib") -> list[str]:
        names = []
        for number, stream in enumerate(streams):
            names.append(str(self.folder / f"{number}.z"))
            Path(names[-1]).write_bytes(stream)
        done = subprocess.run([self.executable, what, kind, *names], check=True, capture_output=True, text=True, timeout=600)
        return done.stdout.splitlines()

    def streams(self, wbits: int) -> list[tuple[bytes, bytes]]:
        """Every text in stored blocks, with codes of its own, with the fixed codes, and in many blocks."""
        made = []
        for data in self.plain.values():
            for level, strategy, flush in [(0, 0, 0), (1, 0, 0), (9, 0, 0), (6, zlib.Z_FIXED, 0), (6, zlib.Z_HUFFMAN_ONLY, 0), (6, 0, 5000)]:
                made.append((data, packed(data, level, strategy, wbits, flush)))
        return made

    def test_reads_of_every_size_give_the_whole_stream_without_an_allocation(self):
        for kind, wbits in (("zlib", 15), ("raw", -15)):
            made = self.streams(wbits)
            wants = []
            for data, stream in made:
                line = f"{len(data)} {zlib.crc32(data)} finished=true used={len(stream)} allocated=0"
                wants += [line] * 4
            # What follows a raw stream isn't part of it.
            self.assertEqual(self.run_program("steps", [stream + b"\0rest" * (kind == "raw") for _, stream in made], kind), wants)

    def test_copies_of_every_length_from_near_and_from_as_far_as_they_go(self):
        source = random.Random(32768)
        lengths = [3, 4, 5, 7, 8, 9, 10, 11, 15, 16, 17, 18, 100, 257, 258]
        streams = [with_copies(source.randbytes(distance), [(length, distance) for length in lengths]) for distance in range(1, 21)]
        streams.append(with_copies(source.randbytes(32768), [(length, distance) for length in lengths for distance in (32768, 32767, 32761, 1)]))
        streams.append(with_copies(source.randbytes(40000), [(source.randrange(3, 259), source.randrange(1, 32769)) for _ in range(3000)]))
        wants = []
        for stream in streams:
            data = zlib.decompress(stream, -15)
            wants += [f"{len(data)} {zlib.crc32(data)} finished=true used={len(stream)} allocated=0"] * 4
        self.assertEqual(self.run_program("steps", streams, "raw"), wants)
        # One byte before the first is an error.
        self.assertIn("error", self.run_program("whole", [with_copies(b"abc", [(3, 4)])], "raw")[0])

    def test_all_at_once(self):
        made = self.streams(15)
        self.assertEqual(self.run_program("whole", [stream for _, stream in made]), [f"{len(data)} {zlib.crc32(data)}" for data, _ in made])
        made = self.streams(-15)
        wants = [f"{len(data)} {zlib.crc32(data)} used={len(stream)}" for data, stream in made]
        self.assertEqual(self.run_program("whole", [stream + b"\0rest" for _, stream in made], "raw"), wants)

    def test_the_input_can_be_cut_at_every_byte(self):
        data = self.plain["text"][:3000] + self.plain["noise"][:200] + self.plain["text"][:3000]
        for stream in (packed(data, flush=1500), packed(data, 0), packed(data, strategy=zlib.Z_FIXED)):
            want = f"{len(data)} {zlib.crc32(data)} finished=true used={len(stream)} allocated=0"
            self.assertEqual(self.run_program("cuts", [stream]), [want] * (len(stream) + 2))

    def test_a_stream_that_was_cut_short_is_an_error(self):
        data = self.plain["text"][:900]
        for stream in (packed(data, flush=300), packed(data, 0), packed(data, strategy=zlib.Z_FIXED)):
            lines = self.run_program("short", [stream])
            self.assertEqual(len(lines), 2 * len(stream))
            self.assertEqual([line for line in lines if not line.startswith("error")], [])

    def test_a_wrong_checksum_is_an_error(self):
        for data in (self.plain["text"], b""):
            stream = bytearray(packed(data))
            stream[-1] ^= 1
            lines = self.run_program("steps", [bytes(stream)]) + self.run_program("whole", [bytes(stream)])
            self.assertEqual({line.split(": ")[1] for line in lines}, {"Zlib Adler-32 checksum mismatch"})

    def test_nothing_can_be_read_after_an_error(self):
        stream = bytearray(packed(self.plain["noise"][:150], 0))
        stream[-1] ^= 1
        self.assertEqual(self.run_program("again", [bytes(stream)]), ["100", "Zlib Adler-32 checksum mismatch", "the stream is damaged"])

    def test_the_limit_on_what_comes_out(self):
        for data in (self.plain["text"], self.plain["run"], self.plain["noise"], b"x"):
            right, large = f"{len(data)} {zlib.crc32(data)}", "error: Deflate output exceeds maximum allowed size"
            self.assertEqual(self.run_program("limits", [packed(data)]), [large, large, right, right])

    def test_damaged_streams_are_those_that_zlib_refuses(self):
        source = random.Random(7)
        streams, wants = [], []
        for data in (self.plain["text"][:2000], self.plain["far"][32700:34000]):
            for level, strategy in ((6, 0), (6, zlib.Z_FIXED), (0, 0)):
                good = packed(data, level, strategy, -15)
                for _ in range(60):
                    broken = bytearray(good)
                    broken[source.randrange(min(len(good), 400))] ^= 1 << source.randrange(8)
                    streams.append(bytes(broken))
                    reader = zlib.decompressobj(-15)
                    try:
                        out = reader.decompress(streams[-1])
                        wants.append(f"{len(out)} {zlib.crc32(out)} used={len(streams[-1]) - len(reader.unused_data)}" if reader.eof else "error")
                    except zlib.error:
                        wants.append("error")
        lines = [line.split(":")[0] for line in self.run_program("whole", streams, "raw")]
        self.assertEqual(lines, wants)
        self.assertGreater(wants.count("error"), 40)


if __name__ == "__main__":
    unittest.main()
