"""Both compilers' binary AST codecs write the same bytes and round-trip.

The codec is generated from src/language/ast.asdl for both compilers
(src/compiler/codegen/ast_binary.py). Interface files are built from it, and
both compilers must write them byte for byte alike.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from src.compiler.python.syntax.ast.binary import AstBinaryReader, AstBinaryWriter
from src.compiler.python.syntax.ast.codec import AstCanonicalRenderer

ROOT = Path(__file__).resolve().parents[3]
GRAMMAR = ROOT / "src/language/grammar.ebnf"

# Real code of every kind: compiler passes, stdlib collections, UI and native bindings.
SAMPLES = (
    *sorted((ROOT / "src/stdlib/Core/Collections").glob("*.btrc")),
    *sorted((ROOT / "src/compiler/btrc/syntax").glob("*.btrc")),
    ROOT / "src/compiler/btrc/pipeline/ModuleUnits.btrc",
    ROOT / "src/compiler/btrc/analyzer/Generics.btrc",
    ROOT / "tests/unit/btrc/fixtures/AstBinaryDriver.btrc",
)


def _parse(path: Path):
    text = path.read_text(encoding="utf-8")
    lexer = Lexer(text, str(path))
    tokens = lexer.tokenize()
    return Parser(tokens, lexer.doc_comments).parse()


def _encode(program, *, elide: bool) -> tuple[bytes, bytes, bytes]:
    writer = AstBinaryWriter(callable_body=(lambda _node: "defined") if elide else None)
    writer.encode(program)
    return writer.string_table(), bytes(writer.nodes), bytes(writer.positions)


def _row(path: Path, elide: bool) -> str:
    try:
        program = _parse(path)
    except Exception:
        return f"{path} parse-error"
    table, nodes, positions = _encode(program, elide=elide)
    reader = AstBinaryReader(table, nodes, positions)
    decoded = reader.decode()
    ok = reader.at_end()
    if ok and not elide:
        again = _encode(decoded, elide=False)
        renderer = AstCanonicalRenderer.position_free_renderer()
        ok = again[1:] == (nodes, positions) and renderer.render(
            decoded
        ) == renderer.render(program)
    digests = " ".join(
        hashlib.sha256(part).hexdigest() for part in (table, nodes, positions)
    )
    size = len(table) + len(nodes) + len(positions)
    return f"{path} {digests} {size} roundtrip={'ok' if ok else 'FAIL'}"


def test_noreturn_round_trips_and_is_part_of_the_interface():
    source = (
        "@noreturn void die(string message) { throw message; }\n"
        "class C {\n"
        "    @noreturn public void fail(string message) { throw message; }\n"
        "    public void log(string message) { }\n"
        "}\n"
    )
    program = Parser(Lexer(source, "<noreturn>").tokenize()).parse()
    table, nodes, positions = _encode(program, elide=False)
    decoded = AstBinaryReader(table, nodes, positions).decode()
    function, cls = decoded.declarations
    assert function.is_noreturn
    assert [member.is_noreturn for member in cls.members] == [True, False]
    interface = AstCanonicalRenderer.interface_renderer(lambda _node: "defined")
    rendered = interface.render(decoded)
    assert rendered == interface.render(program)
    assert rendered.count("is_noreturn=true") == 2
    assert "is_noreturn=false" not in rendered


def test_interface_method_effects_round_trip_and_are_part_of_the_interface():
    source = (
        "interface IJob {\n"
        "    @blocking(io) @nothrow void load();\n"
        "    @alloc(none) int size();\n"
        "    @alloc(arena) void fill();\n"
        "    void plain();\n"
        "}\n"
    )
    program = Parser(Lexer(source, "<effects>").tokenize()).parse()
    table, nodes, positions = _encode(program, elide=False)
    decoded = AstBinaryReader(table, nodes, positions).decode()
    (interface_decl,) = decoded.declarations
    rows = [
        (sig.ui_effect, sig.is_nothrow, sig.is_noalloc, sig.is_alloc_arena)
        for sig in interface_decl.methods
    ]
    assert rows == [
        ("blocking_io", True, False, False),
        ("", False, True, False),
        ("", False, False, True),
        ("", False, False, False),
    ]
    interface = AstCanonicalRenderer.interface_renderer(lambda _node: "defined")
    rendered = interface.render(decoded)
    assert rendered == interface.render(program)
    # Unset effects render nothing, so an interface without them keeps its identity.
    for field in ("ui_effect", "is_nothrow", "is_noalloc", "is_alloc_arena"):
        assert rendered.count(f"{field}=") == 1


@pytest.mark.parametrize("elide", [False, True], ids=["full", "elided"])
def test_reference_codec_round_trips(elide):
    rows = [_row(path, elide) for path in SAMPLES]
    assert not [row for row in rows if row.endswith("roundtrip=FAIL")]
    assert sum(not row.endswith("parse-error") for row in rows) >= len(SAMPLES) - 2


@pytest.fixture(scope="module")
def ast_binary_driver(selfhost_driver):
    return selfhost_driver(ROOT / "tests/unit/btrc/fixtures/AstBinaryDriver.btrc")


@pytest.mark.parametrize("elide", [False, True], ids=["full", "elided"])
def test_both_compilers_write_identical_streams(ast_binary_driver, elide):
    arguments = [
        str(ast_binary_driver),
        str(GRAMMAR),
        "encode",
        *(["--elide"] if elide else []),
        *map(str, SAMPLES),
    ]
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr
    selfhost = result.stdout.splitlines()
    reference = [_row(path, elide) for path in SAMPLES]
    assert selfhost == reference
