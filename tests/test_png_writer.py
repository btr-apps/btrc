"""`PNGCodec`'s encoder in `Library.Image`: Python reads each file, whose rows are compressed in parts, and `encodeOnThreads` and
`writeOnThreads` write the same one.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_png_writer
"""

import random
import struct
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
from shared_tools import thread_sanitizer  # noqa: E402

PROGRAM = """
import Library.Core.Bytes.ByteStream;
import Library.Core.Concurrency.{Atomic, Progress};
import Library.Core.Memory.Runtime;
import Library.Image.{Image, PixelFormat, PNGCodec};
import Library.System.File;

/// Writes each image as a PNG in all three ways, and says whether the files are the same and the progress only grew.
void main() {
	Vector<string> args = Runtime.args();
	for (i64 at = 1; at + 3 < args.length; at += 4) {
		i64 width = args[at + 1].parseI64() || 0;
		i64 height = args[at + 2].parseI64() || 0;
		PixelFormat format = args[at + 3] == "1" ? PixelFormat.Gray8 : (args[at + 3] == "3" ? PixelFormat.RGB8 : (args[at + 3] == "4" ? PixelFormat.RGBA8 : PixelFormat.RGBA16));
		Image image = Image.allocate(width, height, format);
		image.bytes.copyFrom(File.readBytes(args[at]));
		MemoryRange<u8> file = PNGCodec.encode(image);
		Atomic<f64> last = Atomic<f64>(0.0);
		Atomic<bool> grew = Atomic<bool>(true);
		bool same = file == PNGCodec.encodeOnThreads(image, progress = Progress((share) => {
			grew.set(grew.get() && share > last.get());
			last.set(share);
		}));
		File stream = File.openWrite(args[at] + ".png");
		try {
			PNGCodec.writeOnThreads(image, stream);
		} finally {
			stream.close();
		}
		Console.print(f"{same} {file == File.readBytes(args[at] + ".png")} {grew.get() && last.get() == 1.0}");
	}
}
"""


def rows_of(file: bytes, step: int) -> tuple[list[int], bytes]:
    """How many bytes each IDAT chunk has, and the image's bytes. Raises an error for a file that isn't right."""
    assert file[:8] == b"\x89PNG\r\n\x1a\n"
    at, names, sizes, packed = 8, [], [], b""
    while at < len(file):
        size, name = struct.unpack(">I4s", file[at:at + 8])
        content = file[at + 8:at + 8 + size]
        assert struct.unpack(">I", file[at + 8 + size:at + 12 + size])[0] == zlib.crc32(name + content)
        at += 12 + size
        names.append(name)
        if name == b"IHDR":
            width, height = struct.unpack(">II", content[:8])
        elif name == b"IDAT":
            sizes.append(size)
            packed += content
    assert names[0] == b"IHDR" and names[-1] == b"IEND" and names.count(b"IEND") == 1
    lines, stride, above, out = zlib.decompress(packed), width * step, bytes(width * step), []
    assert len(lines) == height * (stride + 1)
    for y in range(height):
        kind, row = lines[y * (stride + 1)], bytearray(lines[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if kind == 2:
            row = bytearray((a + b) & 255 for a, b in zip(row, above))
        elif kind:
            for i in range(stride):
                left, up, corner = row[i - step] if i >= step else 0, above[i], above[i - step] if i >= step else 0
                guess = left + up - corner
                row[i] = (row[i] + (left if kind == 1 else (left + up) // 2 if kind == 3 else min(
                    (left, up, corner), key=lambda each: abs(guess - each)))) & 255
        above = bytes(row)
        out.append(above)
    return sizes, b"".join(out)


class PNGWriter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.executable = cls.built("Written")
        cls.source = random.Random(2083)

    @classmethod
    def built(cls, name: str) -> str:
        """The program, in a folder of its own."""
        package = cls.folder / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core", "Library.Image", "Library.System"))
        (package / "Main.btrc").write_text(PROGRAM)
        result = build(package, cls.folder / f"store-{name}", jobs=2)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        return result.executable

    def write(self, shapes: list[tuple[int, int, int]], executable: str = "") -> list[list[int]]:
        """The sizes of the parts of each file, after Python has read the image back from it. A shape is a width, a height and how many
        bytes a pixel has."""
        given, images = [], []
        for number, (width, height, step) in enumerate(shapes):
            stride = width * step
            noise = self.source.randbytes(stride + height)
            rows = [bytes(stride) if y % 7 == 0 else noise[y:y + stride] if y % 7 < 3 else bytes(
                (noise[0] + y) & 255 for _ in range(1)) * stride for y in range(height)]
            images.append(b"".join(rows))
            name = self.folder / str(number)
            name.write_bytes(images[-1])
            given += [name, str(width), str(height), str(step)]
        done = subprocess.run([executable or self.executable, *given], capture_output=True, text=True, timeout=600)
        self.assertEqual((done.stdout.splitlines(), done.stderr), (["true true true"] * len(shapes), ""))
        sizes = []
        for number, ((_, _, step), image) in enumerate(zip(shapes, images)):
            found, pixels = rows_of(Path(f"{self.folder / str(number)}.png").read_bytes(), step)
            swapped = bytearray(pixels)
            if step == 8:
                swapped[::2], swapped[1::2] = pixels[1::2], pixels[::2]
            self.assertTrue(swapped == image, f"image {number}")
            sizes.append(found)
        return sizes

    def test_heights_around_those_of_the_parts(self):
        # A row of 1,023 pixels has 1,024 bytes in the file, so a part has 1,024 rows, and 32 rows are the window of Deflate.
        heights = [1, 31, 32, 33, 1023, 1024, 1025, 1055, 1056, 1057, 2047, 2048, 2049]
        sizes = self.write([(1023, height, 1) for height in heights])
        self.assertEqual([len(each) for each in sizes], [(height + 1023) // 1024 for height in heights])

    def test_every_format_and_rows_longer_than_the_window(self):
        self.write([(700, 800, 3), (640, 900, 4), (300, 900, 8), (12000, 60, 3), (20000, 14, 8), (30000, 4, 4), (1, 5, 1)])

    def test_the_thread_sanitizer_finds_nothing_while_threads_make_the_parts(self):
        with tempfile.TemporaryDirectory() as folder, thread_sanitizer(self, Path(folder)):
            self.write([(1023, 6000, 1), (2000, 1600, 4), (300, 2000, 8)] * 3, self.built("Sanitized"))


if __name__ == "__main__":
    unittest.main()
