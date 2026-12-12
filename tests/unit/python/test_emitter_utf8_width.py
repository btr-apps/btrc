"""Both C emitters wrap expression groups after 1,000 UTF-8 bytes."""

import os
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

from src.compiler.python.backend.c_emitter import CEmitter
from src.compiler.python.ir.nodes import IRBinOp, IRCall, IRLiteral

ROOT = Path(__file__).resolve().parents[3]
CASES = list(product(("nested", "binary"), ("A", "·", "界", "🚀"), (999, 1000, 1001)))


def _example(kind, token, width):
    prefix = f"{kind}-{width}-{token}"
    template = 'outer(inner("{}"))' if kind == "nested" else '(inner("{}") + 1)'
    padding = width - len(template.format(prefix).encode("utf-8"))
    literal = prefix + "x" * padding
    expression = template.format(literal)
    assert len(expression.encode("utf-8")) == width
    return literal, expression


@pytest.mark.parametrize(("kind", "token", "width"), CASES)
def test_utf8_expression_boundary(kind, token, width):
    literal, expression = _example(kind, token, width)
    leaf = IRCall("inner", [IRLiteral(f'"{literal}"')])
    if kind == "nested":
        node = IRCall("outer", [leaf])
        wrapped = f'\nouter\n(inner("{literal}"))\n'
    else:
        node = IRBinOp(leaf, "+", IRLiteral("1"))
        wrapped = f'(\ninner("{literal}")\n+\n1\n)'
    assert CEmitter()._expr(node) == (expression if width <= 1000 else wrapped)


def test_both_compilers_wrap_the_same_source_statements(tmp_path, immutable_btrcc):
    source = tmp_path.resolve() / "Widths.btrc"
    output = source.with_suffix(".c")
    lines = [
        "int inner(const char* text) { return (int)text[0]; }",
        "int outer(int value) { return value; }",
        "int probe(int value) {",
    ]
    expected = {}
    for index, case in enumerate(CASES):
        literal, expression = _example(*case)
        lines.append(f"    if (value == {index}) {{ return {expression}; }}")
        expected[literal] = len(lines)
    lines.extend(["    return 0;", "}", "int main() { return probe(0); }"])
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    builds = []
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        result = subprocess.run(
            [*command, "--no-cache", "--no-stdlib", "--debug", str(source), "-o", str(output)],
            cwd=ROOT,
            env={**os.environ, "BTRC_HOME": str(ROOT / "src")},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        builds.append(output.read_bytes())
        output.unlink()
    assert builds[0] == builds[1]

    # Each literal must still belong to its own statement after wrapping.
    filename, line = "", 1
    mapped = {}
    for code in builds[0].decode("utf-8").splitlines():
        if code.startswith("#line "):
            number, _, path = code[6:].partition(" ")
            if path:
                filename = path[1:-1]
            line = int(number)
            continue
        for literal in expected:
            if literal in code:
                assert filename == CEmitter._c_line_filename(str(source))
                mapped[literal] = line
        line += 1
    assert mapped == expected
