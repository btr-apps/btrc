"""``@wasmImport`` and ``@wasmHandle``: web imports in both compilers.

A standard-library module compiled for target web imports a WebAssembly
function with ``@wasmImport("module", "name")`` on a bodyless declaration.
Both compilers emit one import prototype with clang's ``import_module`` and
``import_name`` attributes and an adapter under the btrc function's C name,
byte for byte the same, and reject the same misuses with the same first
diagnostic.

The probes must live in the standard library, so each test builds a data root
whose ``stdlib`` directory links every real entry and adds the probe module.
btrcc reads that root from ``BTRC_HOME``; the reference compiler runs in
process with its default stdlib directory pointed at the same place.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from src.compiler.python import Compiler
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.frontend import sources
from tests.unit.btrc.diagnostic_harness import diagnostic_identity

REPO = Path(__file__).resolve().parents[3]
TIMEOUT = 300
WEB = "web-wasm32"

HANDLE = "@wasmHandle struct DomNode { int id; };\n"
IMPORTS = (
    '@wasmImport("btrc_dom", "create") DomNode domCreate(string tag, Span<const float> values, bool visible);\n'
    '@wasmImport("btrc_dom", "remove") void domRemove(DomNode node);\n'
    '@wasmImport("btrc_dom", "count") int domCount(Span<DomNode> nodes, double scale);\n'
)
MAIN = (
    "int main() {\n"
    "    const float values[2] = {1.0f, 2.0f};\n"
    '    DomNode node = domCreate("div", Span(values), true);\n'
    "    DomNode nodes[1] = {node};\n"
    "    int count = domCount(Span(nodes), 1.5);\n"
    "    domRemove(node);\n"
    "    return count;\n"
    "}\n"
)
PROTOTYPES = (
    "int32_t __btrc_wasm_domCreate(const char* tag, int32_t tag_length, const float* values, "
    'int32_t values_count, bool visible) __attribute__((import_module("btrc_dom"), import_name("create")));',
    'void __btrc_wasm_domRemove(int32_t node) __attribute__((import_module("btrc_dom"), import_name("remove")));',
    "int __btrc_wasm_domCount(int32_t* nodes, int32_t nodes_count, double scale) "
    '__attribute__((import_module("btrc_dom"), import_name("count")));',
)


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A btrc data root whose stdlib holds every real module plus ``WasmProbe/``."""
    home = tmp_path / "home"
    stdlib = home / "stdlib"
    stdlib.mkdir(parents=True)
    for entry in (REPO / "src").iterdir():
        if entry.name != "stdlib":
            (home / entry.name).symlink_to(entry)
    for entry in (REPO / "src" / "stdlib").iterdir():
        (stdlib / entry.name).symlink_to(entry)
    (stdlib / "WasmProbe").mkdir()
    monkeypatch.setattr(sources, "_DEFAULT_STDLIB_DIRECTORY", str(stdlib))
    return home


def _probe(home: Path, source: str) -> Path:
    path = home / "stdlib" / "WasmProbe" / "Probe.btrc"
    path.write_text(source, encoding="utf-8")
    return path


def _reference(path: Path, target: str):
    source = path.read_text(encoding="utf-8")
    return Compiler().compile(
        source, str(path), CompilerOptions(include_stdlib=False, use_cache=False, target=target)
    )


def _selfhost(btrcc: Path, home: Path, path: Path, target: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(btrcc), "--no-stdlib", "--no-cache", "--target", target, str(path)],
        cwd=path.parent,
        env={**os.environ, "BTRC_HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def _first_error(result) -> tuple[str, int, int]:
    errors = [diagnostic for diagnostic in result.diagnostics if diagnostic.severity == "error"]
    assert errors, "the reference compiler accepted the probe"
    return errors[0].message, errors[0].line, errors[0].col


def test_both_compilers_emit_the_same_imports_and_adapters(immutable_btrcc: Path, data_root: Path) -> None:
    path = _probe(data_root, HANDLE + IMPORTS + MAIN)
    result = _reference(path, WEB)
    assert result.successful, [diagnostic.message for diagnostic in result.diagnostics]
    for prototype in PROTOTYPES:
        assert prototype in result.c_source
    assert "if (values.length > (size_t)2147483647)" in result.c_source
    assert "__btrc_wasm_result.id = __btrc_wasm_domCreate(tag, __btrc_string_length(tag), values.data, " in (
        result.c_source
    )
    assert "__btrc_wasm_domRemove(node.id);" in result.c_source
    assert "return __btrc_wasm_domCount((int32_t*)nodes.data, (int32_t)nodes.length, scale);" in result.c_source
    compiled = _selfhost(immutable_btrcc, data_root, path, WEB)
    assert compiled.returncode == 0, compiled.stderr
    assert compiled.stdout == result.c_source


REJECTIONS = {
    "non_web_target": (
        HANDLE + '@wasmImport("btrc_dom", "remove") void domRemove(DomNode node);\n',
        "linux-x86_64",
        "@wasmImport requires target web",
    ),
    "bad_argument_count": (
        '@wasmImport("btrc_dom") void domRemove(int node);\n',
        WEB,
        "@wasmImport takes two string literals: the import module and the import name",
    ),
    "non_string_argument": (
        '@wasmImport("btrc_dom", 3) void domRemove(int node);\n',
        WEB,
        "@wasmImport takes two string literals: the import module and the import name",
    ),
    "concatenated_argument": (
        '@wasmImport("btrc" "_dom", "remove") void domRemove(int node);\n',
        WEB,
        "@wasmImport module must be one string literal, not a concatenation",
    ),
    "invalid_import_name": (
        '@wasmImport("btrc_dom", "re move") void domRemove(int node);\n',
        WEB,
        '@wasmImport name "re move" is not a valid import name',
    ),
    "class_parameter": (
        "class Widget { public int id; }\n"
        '@wasmImport("btrc_dom", "show") void domShow(Widget widget);\n',
        WEB,
        "@wasmImport function 'domShow': parameter 'widget' has no wasm type",
    ),
    "string_result": (
        '@wasmImport("btrc_dom", "title") string domTitle();\n',
        WEB,
        "@wasmImport function 'domTitle': its return type has no wasm type",
    ),
    "two_field_handle": (
        "@wasmHandle struct DomPair { int first; int second; };\n",
        WEB,
        "@wasmHandle struct 'DomPair' must have exactly one int or int32_t field",
    ),
    "function_with_body": (
        '@wasmImport("btrc_dom", "remove") void domRemove(int node) { }\n',
        WEB,
        "@wasmImport function 'domRemove' must be bodyless",
    ),
    "duplicate_import": (
        '@wasmImport("btrc_dom", "remove") void domRemove(int node);\n'
        '@wasmImport("btrc_dom", "remove") void domDrop(int node);\n',
        WEB,
        "@wasmImport \"btrc_dom\" \"remove\" is already imported by function 'domRemove'",
    ),
}


@pytest.mark.parametrize("case", sorted(REJECTIONS))
def test_both_compilers_reject_the_same_misuse(case: str, immutable_btrcc: Path, data_root: Path) -> None:
    declarations, target, message = REJECTIONS[case]
    path = _probe(data_root, declarations + "int main() { return 0; }\n")
    expected = _first_error(_reference(path, target))
    assert expected[0] == message
    compiled = _selfhost(immutable_btrcc, data_root, path, target)
    assert compiled.returncode != 0
    assert diagnostic_identity(compiled.stderr) == expected


def test_both_compilers_reserve_imports_for_the_standard_library(
    immutable_btrcc: Path, data_root: Path, tmp_path: Path
) -> None:
    path = tmp_path / "Main.btrc"
    path.write_text(
        '@wasmImport("btrc_dom", "remove") void domRemove(int node);\nint main() { return 0; }\n', encoding="utf-8"
    )
    expected = _first_error(_reference(path, WEB))
    assert expected[0] == "@wasmImport is reserved for the standard library"
    compiled = _selfhost(immutable_btrcc, data_root, path, WEB)
    assert compiled.returncode != 0
    assert diagnostic_identity(compiled.stderr) == expected
