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

SCREEN = HEAD + """
public class Notes {
	public State<string> path = State("lakes.txt");
	public Background<string> text = Background("");
	public StateList<i64> sizes = StateList<i64>([3, 1, 2]);
	public i64 most = 0;
	public Map<string, i64> opened = {};
	public Notes() {}

	/// All that a click may do: change states and maps, sort, print, and begin work in the background.
	public void open() {
		string path = self.path.value;
		self.opened[path] = (self.opened[path] || 0) + 1;
		Vector<i64> values = [3, 1, 2];
		Vector<i64> sorted = values.map<i64>((each) => each * 2).filter((each) => each > 2);
		sorted.sortBy((a, b) => b - a);
		self.most = sorted[0];
		Console.print(f"opens {path}, {sorted}");
		self.text.run(() => {
			File.writeText(path, "Lakes and rivers");
			string read = File.readText(path);
			File.remove(path);
			return read;
		});
	}

	/// A click can also make what works in the background, and a command can answer with it.
	public Run count() {
		Background<i64> pages = Background<i64>(0);
		pages.run(() => i64(File.exists("lakes.txt") ? 1 : 0));
		return Run.start<string>(() => File.exists("/") ? "a folder" : "nothing", (found) => { Console.print(f"counts {found}"); });
	}
}

void main() {
	UISession session = UISession.headless(300, 200, 120.0);
	try {
		Notes notes = Notes();
		@ui Function<bool()> isIdle = () => !notes.text.isRunning;
		Command open = session.commands.action("note.open", "Open", () => { notes.open(); }, isEnabled = isIdle);
		Run counting = Run();
		Command count = session.commands.action("note.count", "Count", () => { counting = notes.count(); });
		View button = UI.button(open);
		View second = UI.button(count);
		State<bool> hasPrinter = State(false);
		View printer = UI.button(session.commands.action("note.print", "Print", () => { Console.print("prints"); }, isEnabled = () => hasPrinter.value));
		View text = UI.label(notes.text.value);
		View list = UI.items<i64>(notes.sizes, (size) => UI.label(f"{size.value} pages"), ItemLayout.Rows(24.0));
		UI.window("Notes", 300, 200).body(UI.column([button, second, printer, text, list.grow()])).mount(session.host);
		session.sync();
		session.host.dispatchClick(button.handle);
		Console.print(f"at once: {notes.most} '{notes.text.peek()}' {notes.text.isRunning}");
		while (notes.text.isRunning) { MainThread.waitForValues(1000000000); }
		session.sync();
		Console.print(f"then: {session.tree.textOf(text.handle)} {notes.text.error}");
		session.host.dispatchClick(second.handle);
		while (!counting.isDone) { MainThread.waitForValues(1000000000); }
		// A button can be used while its command can run.
		for isReady in [false, true] {
			hasPrinter.value = isReady;
			session.sync();
			Console.print(f"enabled {session.tree.isEnabled(printer.handle)}");
			session.host.dispatchClick(printer.handle);
		}
	} finally { session.close(); }
}
"""

TOOL = HEAD + """
i32 main() {
	CommandLine line = CommandLine("notes");
	line.register(Command("write"), (_args) => {
		File.writeText("tool.txt", "from a tool");
		string read = File.readText("tool.txt");
		File.remove("tool.txt");
		return JSONValue.Text(read);
	});
	return line.run(["write"]);
}
"""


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

    def test_a_click_changes_states_and_begins_work(self):
        self.assertEqual(self._run_ui_prog(SCREEN), [
            "opens lakes.txt, [6, 4]", "at once: 6 '' true", "then: Lakes and rivers ", "counts a folder",
            "enabled false", "enabled true", "prints"])

    def test_a_command_of_a_program_without_a_window_may_wait(self):
        self.assertEqual(self._run_ui_prog(TOOL), ["from a tool"])


if __name__ == "__main__":
    unittest.main()
