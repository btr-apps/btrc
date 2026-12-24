"""Numbers in `Library.Core`: their text checked against Python's correctly rounded `float`.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_numbers
"""

import random
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


class Program:
    """A package of one file, built once."""

    def __init__(self, case: type[unittest.TestCase], name: str, code: str, toml: str = "", profile: str = "") -> None:
        folder = tempfile.TemporaryDirectory()
        case.addClassCleanup(folder.cleanup)
        package = Path(folder.name) / name
        package.mkdir()
        (package / "package.btrd").write_text(f"package {name};\ndependency Library.Core;\n")
        (package / "btrc.toml").write_text(toml)
        (package / "Main.btrc").write_text(code)
        result = build(package, Path(folder.name) / "store", jobs=2, profile=profile)
        if result.diagnostics:
            raise AssertionError("\n".join(result.diagnostics))
        self.executable = result.executable

    def lines(self, *args: object) -> list[str]:
        done = subprocess.run([self.executable, *map(str, args)], check=True, capture_output=True, text=True)
        return done.stdout.splitlines()


def bits(value: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", value))[0]


def double(raw: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", raw))[0]


class NumberText(unittest.TestCase):
    @unittest.expectedFailure  # four in five random numbers read back as another number
    def test_random_bits_read_back_as_the_same_number_from_the_shortest_text(self):
        program = Program(self.__class__, "NumberText", """
i32 main(Vector<string> args) {
	for (i64 index = 1; index < args.length; index += 1) {
		string text = f"{Math.f64FromBits(args[index].parseU64() || 0)}";
		f64? back = text.parseF64();
		Console.print(f"{text} {back != null ? Math.f64ToBits(back) : u64(1)}");
	}
	return 0;
}
""")
        source = random.Random(1)
        numbers = [raw for raw in (source.getrandbits(64) for _ in range(6000)) if raw >> 52 & 2047 != 2047]
        for raw, line in zip(numbers, program.lines(*numbers), strict=True):
            text, back = line.split(" ")
            self.assertEqual((float(text), int(back)), (double(raw), raw))


class Locale(unittest.TestCase):
    @unittest.expectedFailure  # 3.25 is written as 3,25: snprintf follows the locale
    def test_a_german_locale_changes_no_number(self):
        program = Program(self.__class__, "Locale", """
import Locale.Raw;
import Library.Core.Data.JSON;
import Library.Core.Data.TOML;

void main() {
	string? german = setlocale(i32(LC_ALL()), "de_DE.UTF-8");
	Console.print(german != null);
	f64 value = 3.25;
	f32 small = 0.5;
	Console.print(f"{value} {small} {value * 1e200}");
	Console.print(JSON.stringify(JSONValue.Number(value)));
	Console.print(TOML.stringify({"value": TOMLValue.Float(value)}).trim());
	Console.print("3.25".parseF64() == value);
}
""", '[[native.bindings]]\nmodule = "Locale.Raw"\nconventions = "posix"\nsdk-header = ["locale.h"]\n'
                          'symbols = ["setlocale", "LC_ALL"]\n[native.bindings.overrides.setlocale]\nresult = "text"\n')
        found, *lines = program.lines()
        if found == "false":
            self.skipTest("this machine has no German locale")
        self.assertEqual(lines, ["3.25 0.5 3.25e+200", "3.25", "value = 3.25", "true"])


if __name__ == "__main__":
    unittest.main()
