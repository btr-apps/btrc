"""The names that `ControlCatalog` has for the class of each control on each system.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_ui_class_names.py
"""

from __future__ import annotations

import test_stdlib_ui


class TestClassNames(test_stdlib_ui.UiProgram):
    def test_a_control_has_a_class_on_each_system(self):
        lines = self._run_ui_prog("""import Library.UI.ControlCatalog;

void main() {
	Console.print(backendPeerName(ControlKind.Switch, UiBackendKind.AppKit));
	Console.print(backendPeerName(ControlKind.Viewport, UiBackendKind.AppKit));
}
""")
        self.assertEqual(lines, ["NSSwitch", "NSScrollView"])
