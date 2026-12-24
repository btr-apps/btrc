"""The names that `ServiceCatalog` has for the services of each system.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_ui_services.py
"""

from __future__ import annotations

import test_stdlib_ui

PROGRAM = """import Library.UI.ControlCatalog;
import Library.UI.ServiceCatalog;

void main() {
	Console.print(UI_SERVICE_COUNT);
	Console.print(serviceNativeApi(UiServiceKind.FilePicker, UiBackendKind.Gtk4Adw).length > 0);
	Console.print(serviceNativeApi(UiServiceKind.Menu, UiBackendKind.Qt6));
}
"""


class TestServices(test_stdlib_ui.UiProgram):
    def test_a_service_has_a_name_on_each_system(self):
        self.assertEqual(self._run_ui_prog(PROGRAM), ["4", "true", "QMenuBar/QMenu"])
        for target in ("windows", "web"):
            with self.subTest(target=target):
                td, res = self._build_ui_prog(PROGRAM, target=target, check_only=True)
                td.cleanup()
                self.assertEqual(res.diagnostics, [])

    def test_a_switch_that_forgets_a_service_is_refused(self):
        td, res = self._build_ui_prog("""import Library.UI.ServiceCatalog;

i64 one(UiServiceKind kind) {
	switch (kind) {
		case UiServiceKind.Menu: return 1;
		case UiServiceKind.FilePicker: return 1;
		case UiServiceKind.Clipboard: return 1;
	}
}

void main() { Console.print(one(UiServiceKind.Menu)); }
""")
        td.cleanup()
        self.assertIn("E0135: missing: 'UiServiceKind.TrayItem'", "\n".join(res.diagnostics))
