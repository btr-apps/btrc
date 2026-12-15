"""Directive spans preserve source positions across nested imports and cache hits."""

import os
import subprocess
import sys
from pathlib import Path

from src.compiler.python.artifacts.cache import CompilerCache
from src.compiler.python.frontend.imports import ImportResolver
from src.compiler.python.frontend.packages import PackageUniverse
from src.compiler.python.frontend.sources import SourceDirectiveScanner
from tests.harness.toolchains import TRANSPILE_TIMEOUT

REPO = Path(__file__).resolve().parents[3]


def _nested_program(root: Path) -> Path:
    (root / "Empty.btrc").write_text("", encoding="utf-8")
    (root / "Leaf.btrc").write_text("int leaf() { return 7; }", encoding="utf-8")
    (root / "Child.btrc").write_text(
        '// child\nimport\n "./Empty.btrc";\n#include "Leaf.btrc"\nint child() { return leaf(); }\n',
        encoding="utf-8",
    )
    main = root / "Main.btrc"
    main.write_text(
        '// main\nimport "./Child.btrc";\n\nint main() { return child(); }\nimport "./Child.btrc";',
        encoding="utf-8",
    )
    return main


def test_nested_directives_preserve_positions_on_warm_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("BTRC_CACHE_DIR", str(tmp_path / "cache"))
    main = _nested_program(tmp_path)
    packages = PackageUniverse().resolve_for(str(main))
    resolver = ImportResolver(directive_scanner=SourceDirectiveScanner(CompilerCache()))
    for use_cache in (False, True, True):
        source, paths, positions, _ = resolver.resolve_mapped(
            main.read_text(encoding="utf-8"), str(main), packages, exit_on_error=False, use_cache=use_cache
        )
        assert paths == [path for path, _ in positions]
        assert [(Path(p).name, line, text) for (p, line), text in zip(positions, source.split("\n"), strict=True)] == [
            ("Main.btrc", 1, "// main"),
            ("Child.btrc", 1, "// child"),
            ("Empty.btrc", 1, ""),
            ("Leaf.btrc", 1, "int leaf() { return 7; }"),
            ("Child.btrc", 5, "int child() { return leaf(); }"),
            ("Child.btrc", 6, ""),
            ("Main.btrc", 3, ""),
            ("Main.btrc", 4, "int main() { return child(); }"),
        ]


def test_restore_requires_complete_ordered_directive_ranges():
    scanner = SourceDirectiveScanner()
    text = '// before\nimport\n "./Child.btrc";\n#include "Leaf.btrc"'
    assert scanner._restore(text, ((2, 3), (4, 4))) == scanner.scan(text)
    for ranges in (((0, 3),), ((3, 2),), ((2, 3), (3, 4)), ((2, 2),), ((4, 5),), ((5, 5),)):
        assert scanner._restore(text, ranges) is None


def test_cached_splices_match_clean_reference_after_leaf_edit(tmp_path, semantic_btrcc):
    main = _nested_program(tmp_path)
    env = {**os.environ, "BTRC_CACHE_DIR": str(tmp_path / "cache")}
    for value in ("7", "8"):
        (tmp_path / "Leaf.btrc").write_text(f"int leaf() {{ return {value}; }}", encoding="utf-8")
        for name, compiler in (
            ("selfhost", [str(semantic_btrcc)]),
            ("reference", [sys.executable, "-m", "src.compiler.python.main", "--no-cache"]),
        ):
            result = subprocess.run(
                [*compiler, "--no-stdlib", str(main), "-o", str(tmp_path / f"{name}.c")],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                timeout=TRANSPILE_TIMEOUT,
            )
            assert result.returncode == 0, result.stderr
        assert (tmp_path / "selfhost.c").read_bytes() == (tmp_path / "reference.c").read_bytes()
