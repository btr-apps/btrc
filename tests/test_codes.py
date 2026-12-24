"""A code or a name that is read back gives the value it was written for, for every value of the enum.

The compiler checks that a `switch` over an enum names every value. It can't check a `switch` over a number or a text
that comes from a file, so a value that's missing there shows up here. The values are read from the source of the enum.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_codes.py
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

STDLIB = ROOT / "stdlib"


def _values(file: str, enum: str) -> list[str]:
    found = re.search(rf"enum {enum} : \w+ \{{(.*?)\}}", (STDLIB / file).read_text(), re.S)
    return re.findall(r"(\w+) = \d+", found[1])


class TestCodes(unittest.TestCase):
    def _run(self, packages: list[str], code: str) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-codes-") as raw:
            app = Path(raw) / "Codes"
            app.mkdir()
            (app / "btrc.toml").write_text(manifest("Codes", *packages))
            (app / "Main.btrc").write_text(code)
            result = build(app, Path(raw) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.splitlines()

    def test_every_value_comes_back(self):
        dtypes = _values("ML/DTypeTables.btrc", "DType")
        gguf = _values("ML/DTypeTables.btrc", "GgufValueType")
        phases = _values("Testing/QaTables.btrc", "QaPhase")
        self.assertEqual((len(dtypes), len(gguf), len(phases)), (8, 13, 7))
        checks = [(f"{v} GGUF", f"dtypeFromGgufType(dtypeGgufType(DType.{v})) == DType.{v}") for v in dtypes]
        # A quantized type has no name in Safetensors, and no name gives no type.
        checks += [(f"{v} Safetensors",
                    f"dtypeIsQuantized(DType.{v}) ? dtypeSafetensorsName(DType.{v}).isEmpty"
                    f" : dtypeFromSafetensorsName(dtypeSafetensorsName(DType.{v})) == DType.{v}") for v in dtypes]
        checks += [("no name", 'dtypeFromSafetensorsName("") == null')]
        checks += [(f"{v} metadata", f"ggufValueTypeFromCode(u32(GgufValueType.{v})) == GgufValueType.{v}")
                   for v in gguf]
        checks += [(f"{v} number", f"qaPhaseFromId(i32(QaPhase.{v})) == QaPhase.{v}") for v in phases]
        checks += [(f"{v} name", f"qaPhaseFromName(qaPhaseName(QaPhase.{v})) == QaPhase.{v}") for v in phases]
        body = "".join(f'\tConsole.print(f"{what} {{{test}}}");\n' for what, test in checks)
        lines = self._run(["Library.Core", "Library.System", "Library.ML", "Library.Testing"],
                          "import Library.ML.DTypeTables;\nimport Library.Testing.QaTables;\n\n"
                          f"void main() {{\n{body}}}\n")
        self.assertEqual(lines, [f"{what} true" for what, _ in checks])

    def test_every_keyword_of_the_scripting_language_is_read_as_one(self):
        # A name follows a `.`, so each keyword is refused there, by its own label.
        source = (STDLIB / "Scripting" / "TokenTable.btrc").read_text()
        keywords = [v for v in _values("Scripting/TokenTable.btrc", "ScriptTokenKind") if v.startswith("Kw")]
        labels = [re.search(rf'case ScriptTokenKind\.{v}:\s+return "(\w+)";', source)[1] for v in keywords]
        self.assertEqual(len(labels), 17)
        words = ", ".join(f'"{word}"' for word in [*labels, "name"])
        lines = self._run(["Library.Core", "Library.Scripting"], f"""import Library.Scripting.{{Engine, Error}};

void main() {{
	ScriptEngine engine = ScriptEngine();
	for word in [{words}] {{
		try {{
			engine.compile(f"let x = 1; x.{{word}};");
			Console.print(f"{{word}} is a name");
		}} catch (ScriptCompileError e) {{
			Console.print(e.message());
		}}
	}}
}}
""")
        for label, line in zip(labels, lines):
            self.assertIn(f"(got '{label}')", line)
        self.assertEqual(lines[len(labels):], ["name is a name"])


if __name__ == "__main__":
    unittest.main()
