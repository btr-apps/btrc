"""Check the locations a C compiler sees, including implicit line advances."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.backend.c_emitter import CEmitter
from src.compiler.python.ir.nodes import (
    CType,
    IRBlock,
    IRCase,
    IRExprStmt,
    IRFunctionDef,
    IRIf,
    IRLineMarker,
    IRLiteral,
    IRModule,
    IRSwitch,
)

ROOT = Path(__file__).resolve().parents[3]


def _locations(text, generated):
    """Yield C text, presumed filename/line and first column for each physical line."""
    file, line = generated, 1
    for content in text.splitlines():
        if content.startswith("#line "):
            number, _, name = content[6:].partition(" ")
            line = int(number)
            if name:
                file = name[1:-1]
            continue
        if content.strip():
            yield content.strip(), file, line, len(content) - len(content.lstrip()) + 1
        line += 1


def _compile_both(source, immutable_btrcc, *extra, layout="whole"):
    """Use identical filenames in both builds and check every emitted byte."""
    output = source.with_suffix(".c")
    units = ["--emit-units", str(output)] if layout != "whole" else []
    environment = {**os.environ, "BTRC_HOME": str(ROOT / "src")}
    if layout == "modules":
        units.append("--module-units")
    elif layout == "split":
        environment["BTRC_UNIT_LINES"] = "9"
    builds = []
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        result = subprocess.run(
            [*command, "--no-cache", "--debug", *extra, *units, str(source), "-o", str(output)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        paths = [output, *output.parent.glob(f"{output.name}.unit-*.c")]
        assert (len(paths) > 1) == (layout != "whole")
        builds.append({path: path.read_bytes() for path in paths})
        for path in paths:
            path.unlink()
    assert builds[0].keys() == builds[1].keys()
    for path, data in builds[0].items():
        assert data == builds[1][path], path
        yield from _locations(data.decode(), str(path))


def test_debug_nested_statements_restore_their_enclosing_location():
    def marker(line):
        return IRLineMarker(file="Program.btrc", line=line)

    def action(name):
        return IRExprStmt(IRLiteral(text=name))

    module = IRModule(debug=True, debug_cfile="program.c")
    body = IRBlock(
        [
            marker(3),
            IRIf(IRLiteral(text="1"), IRBlock([marker(4), action("inside")])),
            action("after_if"),
            marker(6),
            IRSwitch(
                IRLiteral(text="2"),
                [
                    IRCase(IRLiteral(text="1"), [marker(7), action("first")]),
                    IRCase(None, [marker(8), action("second")]),
                ],
            ),
            action("after_switch"),
        ]
    )
    module.function_defs = [
        IRFunctionDef(name="run", return_type=CType("void"), body=body, declaration_marker=marker(1)),
        IRFunctionDef(name="glue", return_type=CType("void"), body=IRBlock([action("synthetic")])),
    ]
    text = CEmitter().emit(module)
    locations = {code: (file, line) for code, file, line, _ in _locations(text, "program.c")}
    assert locations["void run(void) {"] == ("Program.btrc", 1)
    assert locations["(void)(inside);"] == ("Program.btrc", 4)
    assert locations["(void)(after_if);"] == ("Program.btrc", 3)
    assert locations["(void)(first);"] == ("Program.btrc", 7)
    assert locations["default:"] == ("Program.btrc", 6)
    assert locations["(void)(second);"] == ("Program.btrc", 8)
    assert locations["(void)(after_switch);"] == ("Program.btrc", 6)
    generated = [
        (code, file, line)
        for code, file, line, column in _locations(text, "program.c")
        if (column == 1 and code == "}") or "glue(void) {" in code or "synthetic" in code
    ]
    assert generated == [
        (line.strip(), "program.c", number)
        for number, line in enumerate(text.splitlines(), 1)
        if "glue(void) {" in line or "synthetic" in line or line == "}"
    ]


def test_debug_column_padding_is_bounded_and_does_not_leak_into_archives():
    body = IRBlock(
        [
            IRLineMarker(file="main.btrc", line=4, column=256),
            IRExprStmt(IRLiteral(text="bounded")),
            IRLineMarker(file="main.btrc", line=4, column=1000000),
            IRExprStmt(IRLiteral(text="long_line")),
        ]
    )
    module = IRModule(debug=True, debug_cfile="program.c")
    module.function_defs = [IRFunctionDef(name="run", return_type=CType("void"), body=body)]
    emitter = CEmitter()
    text = emitter.emit(module)
    mapped = [(line, column) for _, file, line, column in _locations(text, "program.c") if file == "main.btrc"]
    assert mapped == [(4, 256), (4, 5)]
    assert emitter.emit_impl(module, "archive.h") == CEmitter().emit_impl(module, "archive.h")


def test_debug_column_follows_only_a_statement_shift_in_both_compilers(tmp_path, immutable_btrcc):
    source = tmp_path.resolve() / "Shift.btrc"
    expected = CEmitter._c_line_filename(str(source))
    for column in (3, 24):
        padding = " " * (column - 1)
        source.write_text(f"int shifted() {{\n{padding}return 710;\n}}\nint main() {{ return shifted() - 710; }}\n")
        locations = [
            (file, line, first)
            for code, file, line, first in _compile_both(source, immutable_btrcc, "--no-stdlib")
            if code == "return 710;"
        ]
        assert locations == [(expected, 2, column)]


def test_debug_split_counts_source_directives_in_both_compilers(tmp_path, immutable_btrcc):
    # Two four-line functions fit together at nine lines only without their directives.
    source = tmp_path.resolve() / "Main.btrc"
    leaf = source.with_name("Leaf.btrc")
    leaf.write_text("int number() { return 707; }\n")
    source.write_text("import ./Leaf.btrc;\nint main() { return number(); }\n")
    lines = list(_compile_both(source, immutable_btrcc, "--no-stdlib", layout="split"))
    assert ("return 707;", CEmitter._c_line_filename(str(leaf)), 1, 16) in lines
    secondary = CEmitter._c_line_filename(str(source.with_suffix(".c.unit-1.c")))
    assert any(file == secondary for _, file, _, _ in lines)


@pytest.mark.parametrize("layout", ["whole", "modules"])
def test_debug_locations_match_in_both_compilers(tmp_path, immutable_btrcc, layout):
    """A literal and a path that resemble the old placeholder survive unchanged."""
    directory = tmp_path.resolve() / "é @@BTRC_CLINE@@"
    directory.mkdir()
    source = directory / "Main.btrc"
    leaf = directory / "Leaf.btrc"
    leaf.write_text("int choose(int input) {\n  if (input == 0) { return 701; }\n\treturn 702;\n}\n")
    source.write_text(
        "import ./Leaf.btrc;\n"
        "int main() {\n"
        "   var adjust = (int n) =>\n"
        "       n + 703;\n"
        '   print("@@BTRC_CLINE@@");\n'
        "   return adjust(choose(0)) - 1404;\n"
        "}\n"
    )
    lines = list(_compile_both(source, immutable_btrcc, "--no-stdlib", layout=layout))
    leaf_path = CEmitter._c_line_filename(str(leaf))
    main_path = CEmitter._c_line_filename(str(source))
    assert "é" in leaf_path
    first = leaf.read_text().splitlines()[1]
    assert ("return 701;", leaf_path, 2, first.index("return") + 1) in lines
    assert ("return 702;", leaf_path, 3, 2) in lines
    lambda_column = source.read_text().splitlines()[2].index("(") + 1
    signatures = [
        (file, line, col) for code, file, line, col in lines if " __btrc_lambda_" in code and code.endswith(") {")
    ]
    assert signatures == [(main_path, 3, lambda_column)]
    assert any("703" in code and (file, line) == (main_path, 4) for code, file, line, _ in lines)
    assert any('"@@BTRC_CLINE@@"' in code and (file, line) == (main_path, 5) for code, file, line, _ in lines)
    declarations = {(file, line) for code, file, line, _ in lines if " choose(" in code and code.endswith(") {")}
    assert declarations == {(leaf_path, 1)}


def test_debug_nested_closures_keep_their_own_signatures_and_generated_prologues(tmp_path, immutable_btrcc):
    source = tmp_path.resolve() / "Closure.btrc"
    source.write_text(
        "int main() {\n"
        "    int a = 10;\n"
        "    var outer = (int x) => {\n"
        "        int b = x + a;\n"
        "        var inner = (int y) =>\n"
        "            y + b + 740;\n"
        "        return inner(100);\n"
        "    };\n"
        "    return outer(5) - 855;\n"
        "}\n"
    )
    lines = list(_compile_both(source, immutable_btrcc, "--no-stdlib"))
    path = CEmitter._c_line_filename(str(source))
    statements = source.read_text().splitlines()
    functions = [
        (file, line, col) for code, file, line, col in lines if " __btrc_lambda_" in code and code.endswith(") {")
    ]
    assert sorted(functions) == [(path, i, statements[i - 1].index("(") + 1) for i in (3, 5)]
    assert [(file, line) for code, file, line, _ in lines if "740" in code] == [(path, 6)]
    prologues = [file for code, file, _, _ in lines if "__btrc_env" in code and "__env =" in code]
    assert prologues == [CEmitter._c_line_filename(str(source.with_suffix(".c")))] * 2


def test_debug_c_for_declarations_do_not_change_the_loop_location(tmp_path, immutable_btrcc):
    source = tmp_path.resolve() / "LoopLocations.btrc"
    source.write_text(
        "int tally() {\n"
        "    int total = 0;\n"
        "\t\tfor (int i = 0; i < 2; i++) {\n"
        "            total = total + 801;\n"
        "        }\n"
        "    for (\n"
        "          int j = 0,\n"
        "              limit = 3;\n"
        "          j < limit;\n"
        "          j++) {\n"
        "        total = total + 802;\n"
        "    }\n"
        "    return total - 4008;\n"
        "}\n"
        "int main() { return tally(); }\n"
    )
    expected = CEmitter._c_line_filename(str(source))
    mapped = [
        (code, line, column)
        for code, file, line, column in _compile_both(source, immutable_btrcc, "--no-stdlib")
        if file == expected
    ]
    assert ("int i = 0;", 3, 8) in mapped
    assert ("int j = 0;", 7, 11) in mapped
    assert ("int limit = 3;", 8, 15) in mapped
    assert [(line, col) for code, line, col in mapped if code.startswith("for (")] == [(3, 3), (6, 5)]
    # Both the loop and the enclosing declaration block close at the loop marker.
    assert [(line, col) for code, line, col in mapped if code == "}"] == [(3, 3), (3, 3), (6, 5), (6, 5)]
    assert [(line, col) for code, line, col in mapped if "801" in code or "802" in code] == [(4, 13), (11, 9)]
    assert ("return (total - 4008);", 13, 5) in mapped


def test_debug_expanded_statements_keep_the_source_of_each_operation(tmp_path, immutable_btrcc):
    source = tmp_path.resolve() / "DebugFlow.btrc"
    source.write_text(
        """class DebugBox<T> {
    public T payload;
    public DebugBox(T value) { self.payload = value; }
    public int amount(int n) {
        return n + 9123;
    }
}

int main() {
    DebugBox<int> box = DebugBox(9124);
    Vector<int> samples = [9125, 9126];
    int total = 0;
    try {
        for sample in samples {
            total = total + box.amount(sample) + 9127;
        }
    } finally {
        total = total + 9128;
    }
    print(f"mapped total {total}");
    return total - 63879;
}
"""
    )
    file = CEmitter._c_line_filename(str(source))
    locations = list(_compile_both(source, immutable_btrcc))
    mapped = [(code, line) for code, path, line, _ in locations if path == file]
    method = [
        (path, line, col)
        for code, path, line, col in locations
        if "DebugBox_int_amount(" in code and code.endswith(") {")
    ]
    assert method == [(file, 4, 5)]
    statements = source.read_text().splitlines()
    for token in ("9123", "9124", "9125", "9126", "9127", "9128", "mapped total", "63879"):
        expected = next(i for i, statement in enumerate(statements, 1) if token in statement)
        assert {line for code, line in mapped if token in code} == {expected}, token
    # Returning a scalar releases both owned locals at the return site.
    assert any("__btrc_arc_release" in code and "return total" in statements[line - 1] for code, line in mapped)
