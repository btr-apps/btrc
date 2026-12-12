"""Native probes use package link plans, including when a file name is held in a constant.

An assertion about a manifest or a read of an implementation is independent
evidence. It cannot supply the list of sources used to build a probe.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import RuntimeObjects
from tests.harness.toolchains import TOOL_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]
NATIVE = ROOT / "src/stdlib/UI/Native"
SUFFIXES = {".c", ".cpp", ".m", ".mm"}
LITERAL = re.compile(r"""["']([\w./-]*?([\w-]+\.(?:c|cpp|m|mm)))["']""")
JOINED = re.compile(r"""(?i)provider\w*\s*/\s*f["'][^"'\n]*\.(?:c|cpp|m|mm)["']""")


def _provider_files(directory: Path) -> set[str]:
    return {path.name for path in directory.rglob("*") if path.suffix in SUFFIXES}


def _named(text: str, provider: set[str]) -> int:
    return sum(1 for match in LITERAL.finditer(text) if match.group(2) in provider) + len(JOINED.findall(text))


class SourceLists(ast.NodeVisitor):
    """Recognize paths in compiler arguments, source lists and parameter tables."""

    def __init__(self, names: set[str]):
        self.names = names
        self.aliases: set[str] = set()
        self.lines: set[int] = set()

    def _path(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.aliases
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.rsplit("/", 1)[-1] in self.names
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self._path(node.right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"str", "Path"}:
            return bool(node.args) and self._path(node.args[-1])
        if isinstance(node, ast.Dict):
            return any(
                isinstance(key, ast.Constant) and key.value == "path" and self._path(value)
                for key, value in zip(node.keys, node.values, strict=True)
            )
        if isinstance(node, ast.Tuple):
            return any(self._path(item) for item in node.elts)
        return False

    def visit_Assign(self, node: ast.Assign) -> None:
        if not isinstance(node.value, ast.Tuple) and self._path(node.value):
            self.aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        # Expected manifest paths must be independent of the selection being checked.
        pass

    def visit_List(self, node: ast.List | ast.Tuple | ast.Set) -> None:
        if len({ast.dump(item) for item in node.elts if self._path(item)}) > 1:
            self.lines.add(node.lineno)
        self.generic_visit(node)

    visit_Tuple = visit_List
    visit_Set = visit_List

    def visit_ListComp(self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp) -> None:
        for generator in node.generators:
            if not isinstance(generator.iter, (ast.Tuple, ast.List)) or not isinstance(generator.target, ast.Name):
                continue
            stems = {
                item.value
                for item in generator.iter.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            }
            for part in ast.walk(node.elt):
                if isinstance(part, ast.JoinedStr) and len(part.values) >= 2:
                    variable, suffix = part.values[-2:]
                    if not isinstance(variable, ast.FormattedValue):
                        continue
                    name = variable.value
                elif isinstance(part, ast.BinOp) and isinstance(part.op, ast.Add):
                    name, suffix = part.left, part.right
                else:
                    continue
                if not isinstance(name, ast.Name) or name.id != generator.target.id:
                    continue
                if isinstance(suffix, ast.Constant) and suffix.value in SUFFIXES:
                    if sum(stem + suffix.value in self.names for stem in stems) > 1:
                        self.lines.add(generator.iter.lineno)
        self.generic_visit(node)

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp


@pytest.mark.parametrize(
    "code",
    [
        'cmd = [cc, src / "Button.c", str(src / "Window.c")]',
        'files = ("UI/Button.c", "UI/Window.c")',
        'a = src / "Button.c"\nb = src / "Window.c"\nfiles = [a, b]',
        'files = [src / f"{name}.c" for name in ("Button", "Window")]',
        'files = (src / (name + ".c") for name in ("Button", "Window"))',
        'cases = [("Button.c", []), ("Window.c", ["-O1"])]',
        'units = [{"path": str(src / "Button.c")}, {"path": str(src / "Window.c")}]',
    ],
)
def test_detects_provider_lists(code: str) -> None:
    audit = SourceLists({"Button.c", "Window.c"})
    audit.visit(ast.parse(code))
    assert audit.lines


def test_a_manifest_assertion_and_a_source_read_are_not_a_build_list() -> None:
    audit = SourceLists({"Button.c", "Window.c"})
    audit.visit(ast.parse('assert sources == {"Button.c", "Window.c"}\ntext = (src / "Button.c").read_text()'))
    audit.visit(ast.parse('labels = [name.lower() for name in ("Button", "Window")]'))
    assert not audit.lines


def test_no_test_lists_provider_sources_by_hand() -> None:
    provider = _provider_files(NATIVE)
    # Core runtime fragments are embedded in generated code. Standalone
    # runtime objects come from the same catalog that the linker uses.
    all_units = _provider_files(ROOT / "src/stdlib") | _provider_files(ROOT / "src/runtime/gpu")
    all_units.update(row.source for row in RuntimeObjects.rows())
    for package in ("conformance", "shell"):
        all_units.update(_provider_files(ROOT / "tests/native/gui" / package))
    tracked = subprocess.run(
        ["git", "ls-files", "tests/*.py"], cwd=ROOT, capture_output=True, text=True, check=True, timeout=TOOL_TIMEOUT
    ).stdout.splitlines()
    found: list[str] = []
    for relative in tracked:
        if ROOT / relative == Path(__file__).resolve():
            continue
        text = (ROOT / relative).read_text(encoding="utf-8")
        audit = SourceLists(all_units)
        audit.visit(ast.parse(text, filename=relative))
        found.extend(f"{relative}:{line}" for line in sorted(audit.lines))
        count = _named(text, provider)
        if count > KNOWN.get(relative, 0):
            found.append(f"{relative} names {count} UI files")
    assert not found, "Use tests.harness.native.ProviderSources for native builds.\n" + "\n".join(found)


# Independent UI source reads and manifest checks. New tests cannot name
# additional UI files, even individually. No entry exempts a build list.
KNOWN = {
    "tests/unit/btrc/test_native_header_descriptions.py": 1,
    "tests/unit/python/native_ui_shell_fixtures.py": 2,
    "tests/unit/python/test_gpu_fused_pipeline_safety.py": 1,
    "tests/unit/python/test_linux_dmabuf_receiver.py": 1,
    "tests/unit/python/test_native_gui_runtime.py": 1,
    "tests/unit/python/test_native_ui2_macos_controls.py": 1,
    "tests/unit/python/test_native_ui2_macos_select_capture.py": 1,
    "tests/unit/python/test_native_ui_material_macos.py": 1,
    "tests/unit/python/test_native_ui_shell_windows.py": 2,
    "tests/unit/python/test_native_ui_web_sineater.py": 1,
    "tests/unit/python/test_qualification_bundle.py": 1,
    "tests/unit/python/test_shim_toolkit.py": 8,
    "tests/unit/python/test_stdlib_dependencies.py": 6,
    "tests/unit/python/test_stdlib_platform_gaps_runtime.py": 1,
    "tests/unit/python/test_ui_drawn_compile.py": 1,
    "tests/unit/python/test_ui_surface_gui.py": 1,
    "tests/unit/python/test_ui_text_input_gui.py": 1,
    "tests/unit/python/test_wasm32_web_target.py": 1,
    "tests/unit/python/test_wave_f2_displaylink_and_primitives.py": 3,
    "tests/unit/python/test_wave_g2_ui_parity.py": 6,
    "tests/unit/python/test_wayland_keyboard_layout.py": 1,
}
