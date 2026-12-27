"""Text in `Library.Core`: what `string` and the `Text` and `Data` modules do with text that is unusual or wrong.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_text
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
from shared_tools import without_sanitizer  # noqa: E402


class Text(unittest.TestCase):
    def run_program(self, name: str, code: str, files: dict[str, str] | None = None) -> list[str]:
        """The lines that a package of one module prints, run in its own folder."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name) / name
        self.package.mkdir()
        files = {"Main.btrc": code, **(files or {})}
        if "[package]" not in (said := files.get("btrc.toml", "")):
            files["btrc.toml"] = f"{said}\n{manifest(name, 'Library.Core')}"
        for file, text in files.items():
            (self.package / file).write_text(text)
        result = build(self.package, Path(folder.name) / "store", jobs=2)
        self.assertEqual(result.diagnostics, [])
        self.executable = result.executable
        return self.run_again([])

    def run_again(self, args: list[str]) -> list[str]:
        done = subprocess.run([self.executable, *args], check=True, capture_output=True, text=True, cwd=self.package)
        return done.stdout.splitlines()


class TextForC(Text):
    """C ends text at its first NUL, so text with one inside would reach C cut short."""

    def test_a_file_is_not_deleted_by_a_name_with_a_nul(self):
        lines = self.run_program("NulUnlink", """
import NulUnlink.Raw;

void main() {
	try {
		unlink("a\\0b");
		Console.print("deleted");
	} catch (NULError error) {
		Console.print("refused");
	}
	unlink("c");
}
""", {"a": "kept", "c": "", "btrc.toml": '[[native.bindings]]\nmodule = "NulUnlink.Raw"\nconventions = "posix"\n'
                                         'sdk-header = ["unistd.h"]\nsymbols = ["unlink"]\n'})
        self.assertEqual((lines, (self.package / "a").exists(), (self.package / "c").exists()), (["refused"], True, False))

    def test_a_list_of_texts_with_a_nul_in_one_is_refused_and_released(self):
        without_sanitizer("it keeps freed memory for a while, and this looks at how much the program has")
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
		} catch (NULError error) {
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
