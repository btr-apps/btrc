"""Both compilers write the same interface file for every group (modular compilation, stage M0).

The file is stored next to each group's validation interface as an
``interface-file-v1`` record holding base64 bytes. Nothing reads it yet; this
checks the two writers agree byte for byte and that the file is well formed.
"""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.syntax.ast.binary import AstBinaryReader
from tests.harness.toolchains import TOOL_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]

SOURCES = {
    "Shapes.btrc": """
import ./Units.btrc;

/// A thing with an area.
interface IShape {
    double area();
}

enum Corner { TOP_LEFT, TOP_RIGHT = 4, BOTTOM };

class Box<T> {
    public T value;
    public Box(T value) { self.value = value; }
    public U echo<U>(U value) { return value; }
    public T get() { return self.echo<T>(self.value); }
}

class Rect implements IShape {
    private double width = 1.5;
    private double height;
    public Rect(double width, double height = 2.0) { self.width = width; self.height = height; }
    public double area() { return self.width * self.height * Units.scale(); }
    public double perimeter { get { return 2.0 * (self.width + self.height); } }
    class Rect square(double side) { return new Rect(side, side); }
}

class Square extends Rect {
    public Square(double side) { super(side, side); }
}
""",
    "Units.btrc": """
#define UNIT_COUNT 3

typedef struct { int numerator; int denominator; } Ratio;

struct UnitApi { CFunction<int, int> convert; };
@noThrow int convertUnits(int value) { return value; }
@export("unit_api") const struct UnitApi unit_api = {convertUnits};

class Units {
    class double scale() { return 1.0; }
    class string label(int index) { return index == 0 ? "mm" : "cm \\u00e9"; }
}

int unitTotal(int first, int second = 0x10) { return first + second + 1000; }
""",
    "Main.btrc": """
import ./Shapes.btrc;
import ./Units.btrc;

int main() {
    Rect r = new Rect(3.0);
    Box<int> b = new Box<int>(7);
    var s = new Square(2.0);
    return (int)(r.area() + s.perimeter) + b.get() + unitTotal(1) - 33;
}
""",
}


def _command(compiler: str, request) -> list[str]:
    if compiler == "python":
        return [sys.executable, "-m", "src.compiler.python.main"]
    return [str(request.getfixturevalue("immutable_btrcc"))]


def _interface_files(cache: Path) -> list[bytes]:
    files = []
    for record in sorted(cache.glob("modules-v1/*/record.txt")):
        lines = record.read_text().split("\n", 3)
        if len(lines) == 4 and lines[3] == "interface-file-v1":
            files.append(base64.b64decode((record.parent / "unit.c").read_text(), validate=True))
    return sorted(files)


def _build(compiler: str, request, tmp_path: Path) -> list[bytes]:
    source = tmp_path / compiler / "src"
    source.mkdir(parents=True)
    for name, text in SOURCES.items():
        (source / name).write_text(text)
    cache = tmp_path / compiler / "cache"
    output = tmp_path / compiler / "out"
    output.mkdir()
    completed = subprocess.run(
        [
            *_command(compiler, request),
            "Main.btrc",
            "-o",
            str(output / "p.c"),
            "--emit-units",
            str(output / "p"),
            "--module-units",
            "--jobs",
            "1",
        ],
        cwd=source,
        env={
            **os.environ,
            "BTRC_HOME": str(ROOT / "src"),
            "PYTHONPATH": str(ROOT),
            "BTRC_CACHE_DIR": str(cache),
        },
        capture_output=True,
        text=True,
        timeout=max(TOOL_TIMEOUT, 300.0),
    )
    assert completed.returncode == 0, completed.stderr
    return _interface_files(cache)


def _varint(data: bytes, at: list[int]) -> int:
    value = shift = 0
    while True:
        byte = data[at[0]]
        at[0] += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
        shift += 7


def _sections(data: bytes) -> dict[int, bytes]:
    assert data[:4] == b"BTRI"
    at = [4]
    assert _varint(data, at) == 3
    table = []
    for _ in range(_varint(data, at)):
        kind, offset, length = _varint(data, at), _varint(data, at), _varint(data, at)
        digest = data[at[0] : at[0] + 64].decode("ascii")
        at[0] += 64
        table.append((kind, offset, length, digest))
    sections = {}
    for kind, offset, length, digest in table:
        section = data[at[0] + offset : at[0] + offset + length]
        assert len(section) == length and hashlib.sha256(section).hexdigest() == digest
        sections[kind] = section
    assert sorted(sections) == [1, 2, 3, 4]
    return sections


def test_reference_interface_files_are_well_formed(tmp_path, request):
    files = _build("python", request, tmp_path)
    assert len(files) >= 3
    for data in files:
        sections = _sections(data)
        names = sections[2]
        at = [0]
        count = _varint(names, at)
        keys = []
        for _ in range(count):
            kind, name, ordinal, node_offset, node_length, position_offset = (_varint(names, at) for _ in range(6))
            keys.append((kind, name, ordinal))
            reader = AstBinaryReader(
                sections[1],
                sections[3][node_offset : node_offset + node_length],
                sections[4][position_offset:],
            )
            assert reader.decode() is not None and reader.at_end()
        assert at[0] == len(names)
        assert count > 0


@pytest.mark.usefixtures("immutable_btrcc")
def test_both_compilers_write_the_same_interface_files(tmp_path, request):
    reference = _build("python", request, tmp_path)
    selfhost = _build("btrcc", request, tmp_path)
    assert reference
    assert [hashlib.sha256(data).hexdigest() for data in selfhost] == [
        hashlib.sha256(data).hexdigest() for data in reference
    ]
