"""Strict imports for target-selected package providers (btrc#390)."""

import subprocess
import sys
from pathlib import Path

import pytest


def _compile(root: Path, command: list[str], stem: str) -> tuple[bytes, bytes]:
    output = root / f"{stem}.c"
    plan = root / f"{stem}.json"
    result = subprocess.run(
        [
            *command,
            "--strict-imports",
            "--target",
            "windows-x86_64",
            "--no-cache",
            "--emit-link-plan",
            str(plan),
            str(root / "Main.btrc"),
            "-o",
            str(output),
        ],
        cwd=Path(__file__).resolve().parents[3],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr
    return output.read_bytes(), plan.read_bytes()


@pytest.fixture(scope="module")
def provider_project(tmp_path_factory):
    root = tmp_path_factory.mktemp("provider-prelude")
    (root / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "demo"\nexports = ["Entry"]\n'
        '[[package.providers]]\nmodule = "Entry"\nimplementation = "Other"\nos = ["linux"]\n'
        '[[package.providers]]\nmodule = "Entry"\nimplementation = "Host"\nos = ["windows"]\n'
    )
    (root / "Main.btrc").write_text("import ./Entry.btrc;\nint main() { return Entry.run(); }\n")
    (root / "Entry.btrc").write_text("class Entry { class int run() { return Host.run(); } }\n")
    (root / "Other.btrc").write_text("class Strings {}\n")
    (root / "Host.btrc").write_text(
        "import ./Helper.btrc;\n"
        "class Host {\n"
        "    class int run() { return Strings.isDigit('7') ? Helper.value() : 1; }\n"
        "    class DateTime date() { return DateTime.fromUnix(0LL); }\n"
        "}\n"
    )
    (root / "Helper.btrc").write_text(
        "class Helper {\n"
        "    class int value() { return Strings.isDigit('0') ? 0 : 1; }\n"
        "    class JSONValue node() { return JSONValue.makeArray(); }\n"
        "}\n"
    )
    return root, _compile(root, [sys.executable, "-m", "src.compiler.python.main"], "reference")


def test_provider_and_its_dependency_receive_core_imports(provider_project):
    _, (emitted, _) = provider_project
    assert b"Strings_isDigit" in emitted
    assert b"Helper_value" in emitted


def test_selected_provider_matches_reference_c_and_plan(provider_project, immutable_btrcc):
    root, reference = provider_project
    assert _compile(root, [str(immutable_btrcc)], "selfhost") == reference
