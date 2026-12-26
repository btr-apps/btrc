"""`Deflate.compress` in `Library.Core`: Python's zlib and `Deflate` itself read back what it writes, each block takes the fewest bytes, and
`compressOnThreads` writes the same.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_deflate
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
import Library.Core.Compression.{Deflate, Zlib};
import Library.Core.Memory.Runtime;
import Library.System.File;

/// Compresses each file into one beside it, and says whether it comes out again.
void main() {
	for name in Runtime.args().sliceFrom(1) {
		MemoryRange<u8> plain = File.readBytes(name);
		MemoryRange<u8> packed = Deflate.compress(plain);
		File.writeBytes(name + ".deflate", packed);
		var (again, used) = Deflate.decompressWithConsumed(packed);
		File.writeBytes(name + ".zlib", Zlib.compressOnThreads(plain));
		Console.print(again == plain && used == packed.length && packed == Deflate.compressOnThreads(plain) && File.readBytes(name + ".zlib") == Zlib.compress(plain));
	}
}
"""
STORED, FIXED, OWN = 0, 1, 2  # how the first block is written


class Written(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        package = cls.folder / "Written"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Written", "Library.Core", "Library.System"))
        (package / "Main.btrc").write_text(PROGRAM)
        result = build(package, cls.folder / "store", jobs=2)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        cls.executable = result.executable
        cls.source = random.Random(1951)
        words = [bytes(cls.source.randrange(97, 123) for _ in range(cls.source.randrange(2, 9))) for _ in range(300)]
        cls.text = b" ".join(cls.source.choice(words) for _ in range(40000))
        cls.noise = cls.source.randbytes(200000)

    def compress(self, texts: list[bytes]) -> list[bytes]:
        """Each one compressed, after both have read it back."""
        names = [self.folder / str(number) for number in range(len(texts))]
        for name, text in zip(names, texts):
            name.write_bytes(text)
        done = subprocess.run([self.executable, *names], check=True, capture_output=True, text=True, timeout=600)
        self.assertEqual(done.stdout.split(), ["true"] * len(texts))
        made = [Path(f"{name}.deflate").read_bytes() for name in names]
        for name, text, packed in zip(names, texts, made):
            self.assertEqual(zlib.decompress(Path(f"{name}.zlib").read_bytes()), text)
            reader = zlib.decompressobj(-15)
            self.assertEqual(reader.decompress(packed), text)
            self.assertTrue(reader.eof)
            self.assertEqual(reader.unused_data, b"")
        return made

    def test_sizes_around_those_of_the_window_and_of_a_block(self):
        texts = []
        for size in [*range(12), 32767, 32768, 32769, 65534, 65535, 65536, 131070, 131071]:
            texts += [self.text[:size], self.noise[:size], bytes(size), (b"abc" * size)[:size]]
        self.compress(texts)

    def test_sizes_around_those_of_the_parts_that_threads_compress(self):
        part, window = 1 << 20, 1 << 15
        text = (self.text * (3 * part // len(self.text) + 1))[:2 * part] + self.noise * 4 + bytes(part)
        sizes = [at + near for at in (part, 2 * part) for near in (-window, 0, window)]
        made = self.compress([text[:size + one] for size in sizes for one in (-1, 0, 1)] + [text])
        # A part begins with copies from the one before: the text comes again after its first 240 KB.
        self.assertLess(len(made[-2]), len(zlib.compress(text[:sizes[-1] + 1], 6)) * 1.05)

    def test_copies_of_every_length_and_from_as_far_as_they_go(self):
        lengths = b"".join(self.noise[:length] + self.source.randbytes(3) for length in range(1, 600))
        texts = [lengths]
        for distance in (1, 2, 3, 4, 5, 7, 8, 9, 255, 256, 257, 258, 32766, 32767, 32768, 32769):
            texts.append(self.noise[:distance] * 2 + self.noise[:min(distance, 300)])
        made = self.compress(texts)
        self.assertLess(len(made[0]), len(lengths) // 20)
        for packed in made[-4:-1]:
            self.assertLess(len(packed), 33300)
        self.assertGreater(len(made[-1]), 65000)  # one byte too far

    def test_symbols_so_rare_that_the_best_code_would_be_too_long(self):
        # Codes of up to 17 bits would be the best here, and 15 are allowed. The other symbols come too evenly for copies.
        counts = [1, 3]
        while len(counts) < 11:
            counts.append(counts[-1] + counts[-2] + 1)
        symbols = [symbol for symbol, count in enumerate(counts) for _ in range(count)]
        symbols += [self.source.randrange(50, 250) for _ in range(55000)]
        self.source.shuffle(symbols)
        packed, = self.compress([bytes(symbols)])
        self.assertEqual(packed[0] >> 1 & 3, OWN)

    def test_each_block_is_written_in_the_shortest_way(self):
        short, text, noise, zeros = self.compress([b"a short text", self.text, self.noise, bytes(1000000)])
        self.assertEqual([each[0] >> 1 & 3 for each in (short, text, noise, zeros)], [FIXED, OWN, STORED, OWN])
        self.assertLessEqual(len(noise), len(self.noise) + 5 * 4)
        self.assertLess(len(text), len(zlib.compress(self.text, 6)) * 1.05)
        self.assertLess(len(zeros), 2000)
        # What can be compressed is, beside what can't.
        mixed, = self.compress([self.noise[:65535] + self.text[:65535]])
        self.assertLess(len(mixed), 65535 + len(text) / len(self.text) * 65535 * 1.1)


if __name__ == "__main__":
    unittest.main()
