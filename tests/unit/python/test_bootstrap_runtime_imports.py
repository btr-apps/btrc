"""Explicit lower-layer prototypes take precedence only in isolated providers."""

import sys

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from tests.unit.python.test_bootstrap_runtime import _compile


def test_only_listed_provider_prototypes_use_the_source_abi():
    # Distinguish a declaration in the provider from an implicit hosted call
    # without ever emitting this synthetic signature as C.
    source = "@noThrow int memcpy(int value); int relay() { return memcpy(42); }"

    def analyze(imports, text=source):
        program = Parser(Lexer(text, "<provider>").tokenize()).parse()
        return SemanticAnalyzer().analyze(program, bootstrap_runtime_imports=imports)

    explicit = analyze(("memcpy",))
    assert not explicit.errors
    assert not explicit.hosted_call_ids
    for imports in ((), ("memmove",)):
        assert any("memcpy" in error for error in analyze(imports).errors)
    assert analyze(("memcpy",), source.replace("memcpy(42)", "memcpy()")).errors
    assert analyze(("memcpy",), source.replace("int relay()", "int memcpy; int relay()")).errors


def test_bootstrap_import_names_do_not_bypass_dependency_checks(immutable_btrcc, tmp_path):
    provider = tmp_path / "Provider.btrc"
    provider.write_text(
        "@noThrow void* memcpy(void* destination, const void* source, size_t count);\n"
        "@noThrow void* memmove(void* destination, const void* source, size_t count);\n"
        "@noThrow size_t strlen(const char* text);\n"
        "@noThrow void copyText(char* output, char* scratch, const char* input) {\n"
        "    size_t count = strlen(input);\n"
        "    memcpy(scratch, input, count);\n"
        "    memmove(output, scratch, count);\n"
        "}\n"
    )
    imports = ("memcpy", "memmove", "strlen")
    flags = [flag for name in imports for flag in ("--runtime-import", name)]
    expected = None
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / "provider.c"
        result = _compile(command, provider, output, "--no-stdlib", *flags)
        assert result.returncode == 0, result.stderr
        emitted = output.read_bytes()
        if expected is None:
            expected = emitted
        assert emitted == expected
        for symbol in imports:
            assert symbol.encode() in emitted
            assert f"__btrc_source_{symbol}".encode() not in emitted
        extra = _compile(command, provider, tmp_path / "extra.c", "--no-stdlib", *flags, "--runtime-import", "strcmp")
        assert extra.returncode != 0
        assert "--runtime-import must match" in extra.stderr
