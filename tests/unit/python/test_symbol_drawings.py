"""SymbolDrawings.c carries IconSymbols.btrc's bundled drawings, unchanged, for the providers that draw symbols.

Android and the web have no system symbol set an application can read, so their composite views
(toolbars, navigation lists, tables, tabs) draw the bundled SVG drawings of Library.UI.Icons. Those
views are C, below BTRC, so the drawings reach them as a C table generated from IconSymbols.btrc.
This test holds the table to the source, and writes it:

    python3 -m tests.unit.python.test_symbol_drawings --write
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ICONS = ROOT / "src/stdlib/UI/Icons/IconSymbols.btrc"
TABLE = ROOT / "src/stdlib/UI/Native/SymbolDrawings.c"
HEADER = ROOT / "src/stdlib/UI/Native/SymbolDrawings.h"
ENTRY = re.compile(
    r'symbols\.push\(IconSymbol\("([^"]*)", "([^"]*)", "([^"]*)", (0x[0-9A-Fa-f]+|\d+), "([^"]*)", "([^"]*)"\)\);'
)
STRICT = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic"]


def entries():
    """(name, Apple name, Material name, SVG) for every icon, in table order."""
    found = [(match[1], match[2], match[5], match[6]) for match in ENTRY.finditer(ICONS.read_text(encoding="utf-8"))]
    assert len(found) >= 60, "IconSymbols.btrc's entries no longer match the pattern this generator reads"
    return found


def literal(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def generate():
    lines = [
        "/* Generated from src/stdlib/UI/Icons/IconSymbols.btrc by",
        " * tests/unit/python/test_symbol_drawings.py --write; do not edit. */",
        '#include "SymbolDrawings.h"',
        "",
        "#include <stddef.h>",
        "#include <string.h>",
        "",
        "typedef struct BtrcSymbolDrawing {",
        "\tconst char* name;",
        "\tconst char* appleName;",
        "\tconst char* materialName;",
        "\tconst char* svg;",
        "} BtrcSymbolDrawing;",
        "",
        "static const BtrcSymbolDrawing btrcSymbolDrawings[] = {",
    ]
    for name, apple, material, svg in entries():
        lines.append(f"\t{{{literal(name)}, {literal(apple)}, {literal(material)},")
        lines.append(f"\t\t{literal(svg)}}},")
    lines += [
        "};",
        "",
        "const char* btrcSymbolDrawing(const char* name) {",
        "\tif (name == NULL || name[0] == '\\0') { return NULL; }",
        "\tfor (size_t index = 0; index < sizeof btrcSymbolDrawings / sizeof btrcSymbolDrawings[0]; index++) {",
        "\t\tconst BtrcSymbolDrawing* drawing = &btrcSymbolDrawings[index];",
        "\t\tif (strcmp(drawing->name, name) == 0 || strcmp(drawing->appleName, name) == 0 || strcmp(drawing->materialName, name) == 0) { return drawing->svg; }",
        "\t}",
        "\treturn NULL;",
        "}",
        "",
    ]
    return "\n".join(lines)


def test_the_table_is_generated_from_icon_symbols():
    assert TABLE.read_text(encoding="utf-8") == generate(), (
        "run: python3 -m tests.unit.python.test_symbol_drawings --write"
    )


def test_the_table_finds_a_drawing_by_any_of_its_names(tmp_path):
    probe = tmp_path / "probe.c"
    probe.write_text(
        '#include "SymbolDrawings.h"\n#include <string.h>\n'
        "int main(void) {\n"
        '\tconst char* byName = btrcSymbolDrawing("search");\n'
        '\tif (byName == NULL || strstr(byName, "<svg") != byName) { return 1; }\n'
        '\tif (btrcSymbolDrawing("magnifyingglass") != byName || btrcSymbolDrawing("play.fill") != btrcSymbolDrawing("play")) { return 2; }\n'
        '\tif (btrcSymbolDrawing("no-such-symbol") != NULL || btrcSymbolDrawing("") != NULL || btrcSymbolDrawing(NULL) != NULL) { return 3; }\n'
        "\treturn 0;\n}\n",
        encoding="utf-8",
    )
    program = tmp_path / "probe"
    subprocess.run(["cc", *STRICT, "-I", HEADER.parent, probe, TABLE, "-o", program], check=True, timeout=120)
    assert subprocess.run([program], timeout=30).returncode == 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        TABLE.write_text(generate(), encoding="utf-8")
    else:
        sys.exit("usage: python3 -m tests.unit.python.test_symbol_drawings --write")
