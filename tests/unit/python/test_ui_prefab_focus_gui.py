"""Themed keyboard focus and background fonts in a real AppKit window.

tests/native/gui/PrefabFocusLive.btrc loads the fonts on a background task
and checks the first themed frame is the placeholder state, then presses a
themed Toggle and Button through their surfaces: the pressed one takes
keyboard focus and draws the focus ring, which a readback of the window's
pixels shows, keys reach only the focused host, and a key a native editor
owns takes focus away. No input is injected.
"""

import subprocess

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.native_import_fixtures import REPO, apple_environment
from tests.unit.python.native_import_fixtures import native_compile as native_compile
from tests.unit.python.native_import_fixtures import native_project as native_project

EXPECTED = [
    "PASS: before the fonts arrive the themed prefab draws its placeholder state, with no text",
    "PASS: the fonts arrive from the background task and both themed prefabs redraw with text",
    "PASS: a press gives the themed toggle keyboard focus and only it draws the focus ring",
    "PASS: focus moves with the press, and keys go to the focused host only",
    "PASS: the window's pixels show the focus ring in the theme's focus colour",
    "PASS: a key a native editor owns takes focus from the themed controls and the ring goes",
]


@pytest.mark.macos_gui
def test_themed_focus_rings_key_routing_and_background_fonts(native_project, native_compile):
    source, _sdk, _triple = native_project
    root = source.parent.parent
    source.write_text((REPO / "tests/native/gui/PrefabFocusLive.btrc").read_text())
    plan = root / "Focus.link.json"
    compiled = native_compile(source, plan_path=plan)
    assert compiled.successful, (compiled.failure, compiled.diagnostics)
    generated = root / "Focus.c"
    generated.write_text(compiled.c_source)
    executable = root / "Focus"

    def runner(command, **kwargs):
        return subprocess.run(command, env=apple_environment(), **kwargs)

    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    completed = subprocess.run(
        [str(executable)],
        cwd=root,
        env=apple_environment() | {"BTRC_GUI_BACKGROUND": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert completed.stdout.splitlines() == EXPECTED
