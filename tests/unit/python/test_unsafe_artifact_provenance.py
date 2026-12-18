"""An `--unsafe` build neither writes nor reuses compiled artifacts.

An opted-in build must not publish archives, must not read or warm the AST,
result or module caches, and must not take prebuilt stdlib interfaces, so a
later safe build can never reuse what it produced. Both compilers refuse the
archive commands with the same words.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.application.results import CompilerOptions

REPO = Path(__file__).resolve().parents[3]
REFUSAL = "--unsafe cannot be used to build archives"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO)
    env["BTRC_HOME"] = str(REPO / "src")
    return env


def _btrcpy(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "src.compiler.python.main", *args],
        cwd=cwd,
        env=_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _btrcc() -> Path | None:
    configured = os.environ.get("BTRC_TEST_BTRCC")
    if configured:
        return Path(configured)
    built = REPO / "bin" / "btrcc"
    return built if built.is_file() else None


def test_unsafe_options_turn_every_cache_off() -> None:
    options = CompilerOptions(unsafe=True)
    assert not options.use_cache
    assert not options.use_ast_cache
    assert not options.cacheable
    module_units = CompilerOptions(unsafe=True, module_units=True, units_prefix="out/app")
    assert not module_units.use_cache and not module_units.cacheable
    safe = CompilerOptions()
    assert safe.use_cache and safe.use_ast_cache


@pytest.mark.parametrize("command", [["--build-stdlib", "out"], ["--build-package", "pkg", "-o", "out"]])
def test_reference_compiler_refuses_unsafe_archives(tmp_path: Path, command: list[str]) -> None:
    (tmp_path / "pkg").mkdir()
    result = _btrcpy(["--unsafe", *command], tmp_path)
    assert result.returncode != 0
    assert REFUSAL in result.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", [["--build-stdlib", "out"], ["--build-package", "pkg", "-o", "out"]])
def test_selfhost_compiler_refuses_unsafe_archives_alike(tmp_path: Path, command: list[str]) -> None:
    btrcc = _btrcc()
    if btrcc is None:
        pytest.skip("btrcc is not built")
    (tmp_path / "pkg").mkdir()
    result = subprocess.run(
        [str(btrcc), "--unsafe", *command],
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode != 0
    assert REFUSAL in result.stderr
    assert not (tmp_path / "out").exists()


def test_unsafe_compile_leaves_warmed_caches_untouched(tmp_path: Path) -> None:
    """A safe compile warms the cache; an unsafe one of the same file adds nothing to it."""

    source = tmp_path / "Main.btrc"
    source.write_text("int main() { return 0; }\n", encoding="utf-8")
    cache = tmp_path / "cache"
    env = {**_env(), "BTRC_CACHE_DIR": str(cache)}

    def compile_with(*flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "src.compiler.python.main", *flags, str(source), "-o", str(tmp_path / "out.c")],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

    warmed = compile_with()
    assert warmed.returncode == 0, warmed.stderr
    before = sorted(str(path.relative_to(cache)) for path in cache.rglob("*") if path.is_file())
    opted_in = compile_with("--unsafe")
    after = sorted(str(path.relative_to(cache)) for path in cache.rglob("*") if path.is_file())
    assert after == before, opted_in.stderr
