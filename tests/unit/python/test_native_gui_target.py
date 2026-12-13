"""The focused GUI gate must select a driver for every GUI/tray fixture.

This is static wiring coverage, not evidence that a fixture executed. Literal
filenames/stems, named fixture subdirectories and constrained f-strings count;
a generic GUI root or a wholly variable filename cannot cover future fixtures.
"""

from __future__ import annotations

import ast
import fnmatch
import importlib.util
import tomllib
from pathlib import Path, PurePosixPath

import pytest

REPO = Path(__file__).resolve().parents[3]
FIXTURE_ROOTS = ("tests/native/gui", "tests/native/tray")


def _load_tasks_module():
    path = REPO / ".github/ci/tasks.py"
    spec = importlib.util.spec_from_file_location("btrc_ci_tasks", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _selected_modules(static_tests: tuple[str, ...], globs: tuple[str, ...], available: set[str]) -> set[str]:
    """Expand the static module list and globs used by `test-native-gui`."""
    selected = set(static_tests)
    for pattern in globs:
        assert "*" in pattern and not pattern.startswith("/"), f"Unrecognized NATIVE_GUI_TESTS pattern: {pattern}"
        selected.update(path for path in available if fnmatch.fnmatchcase(path, pattern))
    assert selected <= available, f"Selected GUI drivers do not exist: {sorted(selected - available)}"
    return selected


def _driver_patterns(source: str) -> set[str]:
    tree = ast.parse(source)
    patterns: set[str] = set()
    # Do not interpret an f-string's individual constant pieces as literal paths.
    fragments = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in fragments:
            patterns.add(node.value)
        elif isinstance(node, ast.JoinedStr):
            pattern = "".join(part.value if isinstance(part, ast.Constant) else "*" for part in node.values)
            name = PurePosixPath(pattern).name
            # Require a literal basename prefix/suffix beyond the extension.
            if name.endswith(".btrc") and name.removesuffix(".btrc").replace("*", ""):
                patterns.add(pattern)
    return patterns


def _covered(fixture: str, patterns: set[str]) -> bool:
    path = PurePosixPath(fixture)
    for pattern in patterns:
        value = pattern.rstrip("/")
        if value in {str(path), path.name, path.stem}:
            return True
        for root in FIXTURE_ROOTS:
            if path.is_relative_to(root):
                relative = path.relative_to(root)
                if value in {str(relative), str(relative.with_suffix(""))}:
                    return True
        # A full named subtree drives its descendants. Bare platform labels
        # such as "linux" are not directory references.
        if any(value.startswith(root + "/") for root in FIXTURE_ROOTS) and fixture.startswith(value + "/"):
            return True
        if "*" in value and value.endswith(".btrc") and PurePosixPath(value).stem.replace("*", ""):
            candidate = str(path) if "/" in value else path.name
            if fnmatch.fnmatchcase(candidate, value):
                return True
    return False


def _imported_helpers(source: str) -> set[str]:
    """Return local non-test helper modules under tests/unit/python imported by a driver."""
    tree = ast.parse(source)
    helpers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("tests.unit.python."):
                name = node.module.removeprefix("tests.unit.python.").split(".", 1)[0]
                if not name.startswith("test_"):
                    helpers.add(f"tests/unit/python/{name}.py")
            elif node.module == "tests.unit.python":
                for alias in node.names:
                    if not alias.name.startswith("test_"):
                        helpers.add(f"tests/unit/python/{alias.name}.py")
    return helpers


def _uncovered(fixtures: set[str], drivers: dict[str, str], selected: set[str]) -> set[str]:
    patterns = set().union(*(_driver_patterns(drivers[module]) for module in selected))
    return {fixture for fixture in fixtures if not _covered(fixture, patterns)}


def test_native_gui_target_drives_every_fixture() -> None:
    tasks = _load_tasks_module()
    manifest = tomllib.loads((REPO / "btrc.toml").read_text(encoding="utf-8"))
    assert ".github/ci/tasks.py" in manifest["task"]["test-native-gui"]["cmd"]
    available = {path.relative_to(REPO).as_posix() for path in (REPO / "tests/unit/python").glob("test_*.py")}
    selected = _selected_modules(tasks._STATIC_NATIVE_GUI_TESTS, tasks._NATIVE_GUI_GLOBS, available)
    fixtures = {path.relative_to(REPO).as_posix() for root in FIXTURE_ROOTS for path in (REPO / root).rglob("*.btrc")}
    drivers = {module: (REPO / module).read_text() for module in selected}
    helpers = {
        helper for source in drivers.values() for helper in _imported_helpers(source) if (REPO / helper).is_file()
    }
    for helper in helpers:
        drivers[helper] = (REPO / helper).read_text()
    assert fixtures, "GUI/tray fixture roots are empty"
    assert not (missing := _uncovered(fixtures, drivers, selected | helpers)), (
        f"Fixtures missing from focused GUI gate: {sorted(missing)}"
    )


def test_target_expands_literals_and_the_future_ui_glob() -> None:
    available = {
        "tests/unit/python/test_native_gui.py",
        "tests/unit/python/test_native_ui_new.py",
        "tests/unit/python/test_other.py",
    }
    assert _selected_modules(
        ("tests/unit/python/test_native_gui.py",),
        ("tests/unit/python/test_native_ui_*.py",),
        available,
    ) == available - {"tests/unit/python/test_other.py"}


def test_unselected_driver_does_not_hide_a_missing_fixture() -> None:
    fixture = "tests/native/gui/NewControl.btrc"
    drivers = {"selected.py": 'name = "KnownControl"', "other.py": 'name = "NewControl"'}
    assert _uncovered({fixture}, drivers, {"selected.py"}) == {fixture}


@pytest.mark.parametrize(
    "reference", ['"NativeKeyboard"', '"NativeKeyboard.btrc"', '"tests/native/gui/NativeKeyboard.btrc"']
)
def test_literal_names_count(reference: str) -> None:
    assert _covered("tests/native/gui/NativeKeyboard.btrc", _driver_patterns(f"source = {reference}"))


@pytest.mark.parametrize("reference", ['"controls/macos/ButtonAlignment"', '"controls/macos/ButtonAlignment.btrc"'])
def test_root_relative_names_cover_only_the_exact_fixture(reference: str) -> None:
    fixture = "tests/native/gui/controls/macos/ButtonAlignment.btrc"
    others = {
        "tests/native/gui/controls/macos/OtherControl.btrc",
        "tests/native/gui/other/ButtonAlignment.btrc",
    }
    drivers = {"selected.py": f"name = {reference}"}
    assert _uncovered({fixture, *others}, drivers, {"selected.py"}) == others
    assert _uncovered({fixture}, drivers, set()) == {fixture}


def test_named_subtree_and_constrained_filename_template_count() -> None:
    patterns = _driver_patterns('directory = "tests/native/gui/gpu_child"\nname = f"MacOS{control}Conformance.btrc"')
    assert _covered("tests/native/gui/gpu_child/Consumer.btrc", patterns)
    assert _covered("tests/native/gui/MacOSScrollConformance.btrc", patterns)
    assert not _covered("tests/native/gui/Unrelated.btrc", patterns)


@pytest.mark.parametrize(
    "source",
    [
        'root = "tests/native/gui"',
        'root = "tests/native/tray"',
        'name = f"tests/native/gui/{fixture}.btrc"',
        'name = f"{fixture}.btrc"',
        'platform = "linux"',
        'name = "*.btrc"',
        'name = "tests/native/gui/*.btrc"',
    ],
)
def test_generic_anchors_do_not_claim_fixture_coverage(source: str) -> None:
    patterns = _driver_patterns(source)
    assert not _covered("tests/native/gui/linux/NewControl.btrc", patterns)
    assert not _covered("tests/native/tray/NewTray.btrc", patterns)


def test_unknown_glob_syntax_fails_loudly() -> None:
    with pytest.raises(AssertionError, match="Unrecognized"):
        _selected_modules((), ("/abs/path/*.py",), set())
