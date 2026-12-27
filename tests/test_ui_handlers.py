"""What a handler of Library.UI and a command can't do: wait. The library says it, and the app writes nothing for it.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_handlers.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

HEAD = """import Library.Commands.{Command, CommandLine, Commands};
import Library.Core.Concurrency.{MainQueue, Mutex};
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Background, State, StateList};
import Library.Core.Time.Clock;
import Library.System.File;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.{ControlHost, Session};
import Library.UI.View.{Canvas, UI, View, Window};

"""

WAITS = {
    "a click": """UISession session = UISession.headless(300, 200, 120.0);
    try {
        View view = UI.label("Open");
        UI.window("Notes", 300, 200).body(view).mount(session.host);
        session.host.onClick(view.handle, (_at) => { note.value = File.readText(path); });
    } finally { session.close(); }""",
    "a value in a view": "View view = UI.label(File.readText(path));",
    "a cell": "View view = UI.items<string>(names, (name) => UI.label(File.readText(name.value)), ItemLayout.Rows(24.0));",
    "a drawing": "View view = UI.canvas((_canvas) => { note.value = File.readText(path); });",
    "a lock": "View view = UI.label(held.lock().value);",
}

COMMANDS = {
    "a command": 'commands.register(Command("note.open"), (_args) => JSONValue.Text(File.readText(path)));',
    "whether a command is enabled": 'commands.action("open", "Open", () => {}, isEnabled = () => File.exists(path));',
    "an event loop wake": "MainThread.wakeWith(() => { Clock.sleepMillis(1); });",
    "an undo": "commands.record(() => { File.remove(path); }, () => {});",
    "a value of a document": 'commands.text("note.text", "Text", read = () => File.readText(path));',
}


class Handlers(test_stdlib_ui.UiProgram):
    def refused(self, body: str) -> str:
        """The one error of a program with `body` in its main."""
        td, made = self._build_ui_prog(HEAD + f"""void main() {{
	string path = "lakes.txt";
	State<string> note = State("");
	Commands commands = Commands();
	Mutex<string> held = Mutex<string>("");
	StateList<string> names = StateList<string>(["lakes.txt"]);
	{body}
}}
""", check_only=True)
        td.cleanup()
        self.assertEqual(len(made.diagnostics), 1, "\n".join(made.diagnostics))
        return made.diagnostics[0]

    def test_a_file_or_a_lock_in_a_view_is_refused(self):
        for name, body in WAITS.items():
            with self.subTest(name):
                error = self.refused(body)
                self.assertIn("E0136", error)
                self.assertIn("Background", error)

    def test_a_command_that_waits_is_refused(self):
        for name, line in COMMANDS.items():
            with self.subTest(name):
                error = self.refused(line)
                self.assertIn("E0136", error)
                self.assertIn("Background", error)


if __name__ == "__main__":
    unittest.main()
