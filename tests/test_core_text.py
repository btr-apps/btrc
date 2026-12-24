"""Text in `Library.Core`: what `string` and the `Text` and `Data` modules do with text that is unusual or wrong.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_text
"""

import gzip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


class Text(unittest.TestCase):
    def run_program(self, name: str, code: str, files: dict[str, str] | None = None) -> list[str]:
        """The lines that a package of one module prints, run in its own folder."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name) / name
        self.package.mkdir()
        manifest = {"package.btrd": f"package {name};\ndependency Library.Core;\n", "Main.btrc": code}
        for file, text in (manifest | (files or {})).items():
            (self.package / file).write_text(text)
        result = build(self.package, Path(folder.name) / "store", jobs=2)
        self.assertEqual(result.diagnostics, [])
        done = subprocess.run([result.executable], check=True, capture_output=True, text=True, cwd=self.package)
        return done.stdout.splitlines()


class TextForC(Text):
    """C ends text at its first NUL, so text with one inside would reach C cut short."""

    def test_text_with_a_nul_is_refused_where_c_would_cut_it(self):
        self.assertEqual(self.run_program("NulText", """
import Library.Core.Text.UTF8;

void main() {
	Console.print("abc".toNullTerminatedBytes().length);
	Console.print("".toNullTerminatedBytes().length);
	Console.print(UTF8.encodeUTF16UnitsNullTerminated("abc").length);
	for text in ["a\\0b", "\\0", "né\\0"] {
		try {
			Console.print(text.toNullTerminatedBytes().length);
		} catch (NulError error) {
			Console.print(error.message());
		}
		try {
			Console.print(UTF8.encodeUTF16UnitsNullTerminated(text).length);
		} catch (NulError error) {
			Console.print(error.message());
		}
	}
}
"""), ["4", "1", "4", *(line for at in (1, 0, 3) for line in [f"C would end this text at the NUL in byte {at}"] * 2)])

    def test_a_file_is_not_deleted_by_a_name_with_a_nul(self):
        lines = self.run_program("NulUnlink", """
import NulUnlink.Raw;

void main() {
	try {
		unlink("a\\0b");
		Console.print("deleted");
	} catch (NulError error) {
		Console.print("refused");
	}
	unlink("c");
}
""", {"a": "kept", "c": "", "btrc.toml": '[[native.bindings]]\nmodule = "NulUnlink.Raw"\nconventions = "posix"\n'
                                         'sdk-header = ["unistd.h"]\nsymbols = ["unlink"]\n'})
        self.assertEqual((lines, (self.package / "a").exists(), (self.package / "c").exists()), (["refused"], True, False))

    def test_a_list_of_texts_with_a_nul_in_one_is_refused_and_released(self):
        lines = self.run_program("NulList", """
import NulList.Raw;

void main() {
	Console.print(count(["a", "b"]));
	// Each round allocates a list of 32 KB and a buffer for each text before it meets the NUL.
	Vector<string> texts = [];
	for (i64 index = 0; index < 4000; index += 1) {
		texts.push("");
	}
	texts.push("a\\0b");
	i64 refused = 0;
	i64 early = 0;
	for (i64 round = 0; round < 1500; round += 1) {
		try {
			count(texts);
		} catch (NulError error) {
			refused += 1;
		}
		if (round == 20) {
			early = peak();
		}
	}
	Console.print(refused);
	Console.print(peak() - early < 20000000);
}
""", {"t.h": "#include <stdint.h>\n#include <sys/resource.h>\n"
             "static inline int64_t count(const char *const texts[]) {\n"
             "\tint64_t n = 0;\n\twhile (texts[n]) { n++; }\n\treturn n;\n}\n"
             "static inline int64_t peak(void) {\n\tstruct rusage used;\n\tgetrusage(RUSAGE_SELF, &used);\n"
             "#ifdef __APPLE__\n\treturn used.ru_maxrss;\n#else\n\treturn used.ru_maxrss * 1024;\n#endif\n}\n",
      "btrc.toml": '[[native.bindings]]\nmodule = "NulList.Raw"\nconventions = "posix"\nheader = ["t.h"]\n'
                   'symbols = ["count", "peak"]\n'})
        self.assertEqual(lines, ["2", "1500", "true"])


class Compressed(Text):
    @unittest.expectedFailure  # Only the first member comes out, and what follows it is ignored.
    def test_every_member_of_a_joined_gzip_file_comes_out(self):
        first, second = gzip.compress(b"first,"), gzip.compress(b"second")
        damaged = second[:-8] + bytes([second[-8] ^ 1]) + second[-7:]
        streams = {"one": first, "joined": first + second, "empty": gzip.compress(b"") + second + gzip.compress(b""),
                   "padded": first + b"\0" * 3 + second + b"\0" * 512, "junk": first + b"junk",
                   "damaged": first + damaged, "cut": first + second[:-1], "marker": first + second[:1]}
        calls = "".join(f'\tshow("{name}", "{data.hex()}", null);\n' for name, data in streams.items())
        calls += "".join(f'\tshow("at most {most}", "{(first + second).hex()}", {most});\n' for most in (12, 11, 6, 5))
        lines = self.run_program("Joined", f"""
import Library.Core.Bytes.Bytes;
import Library.Core.Compression.{{CompressionError, Gzip}};

void show(string name, string hex, i64? most) {{
	try {{
		Console.print(f"{{name}}: {{string.fromBytes(Gzip.decompress(Bytes.hexDecode(hex), most))}}");
	}} catch (CompressionError error) {{
		Console.print(f"{{name}}: error, {{error.message()}}");
	}}
}}

void main() {{
{calls}}}
""")
        large = "error, Deflate output exceeds maximum allowed size"
        self.assertEqual(lines, [
            "one: first,", "joined: first,second", "empty: second", "padded: first,second",
            f"junk: error, byte {len(first)} after the last Gzip member is no padding",
            "damaged: error, Gzip CRC-32 checksum mismatch", "cut: error, truncated Gzip CRC32/ISIZE trailer",
            "marker: error, truncated Gzip stream", "at most 12: first,second", *[f"at most {most}: {large}" for most in (11, 6, 5)]])


if __name__ == "__main__":
    unittest.main()
