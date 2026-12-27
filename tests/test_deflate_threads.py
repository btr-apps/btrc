"""`Deflate.compressOnThreads` and `Zlib.compressOnThreads` with ThreadSanitizer. What they write is tested in tests/packages/Core.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_deflate_threads
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from shared_tools import thread_sanitizer  # noqa: E402

PROGRAM = """
import Library.Core.Compression.{Deflate, Zlib};
import Library.Core.Concurrency.{Atomic, Progress};
import Library.Core.Error;
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;

/// For each number of bytes: whether threads write the same as one alone, and whether work that is canceled half way ends with that error.
void main() {
	Random source = Random(1951);
	for text in Runtime.args().sliceFrom(1) {
		MemoryRange<u8> plain = MemoryRange.allocate<u8>(text.parseI64() || 0);
		for (i64 i = 0; i < plain.length; i += 1) {
			// Runs that repeat earlier ones, with noise between them.
			plain[i] = i > 700 && i / 500 % 3 != 0 ? plain[i - 700] : u8(97 + source.nextRange(0, 16));
		}
		bool isSame = Deflate.compressOnThreads(plain) == Deflate.compress(plain) && Zlib.compressOnThreads(plain) == Zlib.compress(plain);
		Atomic<bool> isHalf = Atomic<bool>(false);
		Progress progress = Progress((share) => { isHalf.set(share >= 0.5); });
		string end = "whole";
		try {
			Deflate.compressOnThreads(plain, Progress((share) => {
				progress.report(share);
				if (isHalf.get()) {
					progress.cancel();
				}
			}));
		} catch (CanceledError canceled) {
			end = "canceled";
		}
		Console.print(f"{isSame} {end}");
	}
}
"""


class DeflateThreads(unittest.TestCase):
    def test_the_thread_sanitizer_finds_nothing_while_threads_make_the_parts(self):
        with tempfile.TemporaryDirectory() as folder, thread_sanitizer(self, Path(folder)):
            package = Path(folder, "Deflated")
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Deflated", "Library.Core"))
            (package / "Main.btrc").write_text(PROGRAM)
            result = build(package, Path(folder, "store"), jobs=2)
            self.assertEqual(result.diagnostics, [])
            # A part is a megabyte: less than one, some whole ones, and more than there are processors.
            sizes = ["70000", str(8 << 20), str((40 << 20) + 12345)]
            done = subprocess.run([result.executable, *sizes], capture_output=True, text=True, timeout=900)
        self.assertEqual((done.stdout.splitlines(), done.stderr[:3000]), (["true whole", "true canceled", "true canceled"], ""))


if __name__ == "__main__":
    unittest.main()
