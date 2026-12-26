"""Library.Commands: one declaration of a command for menus, shortcuts, the command line and MCP, with undo."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

START = """import Library.Commands.{Command, CommandArguments, CommandJournal, CommandLine, Commands, Field, MCPServer, Parameter};
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Background, State};
import Library.Core.Text.SecretText;
import Library.Core.Time.Clock;

/// What the commands of these tests change.
class Counter {
	public i64 now = 0;
}

/// Runs `body` and returns the text of the error that it throws, or nothing.
string failure(Function<void()> body) {
	try {
		body();
	} catch (IError error) {
		return error.message();
	}
	return "";
}

/// Commands that add to `counter`, which can be undone, that reset it, which can't, and that fail after a change.
Commands sample(Counter counter, i64 undoLimit = 512) {
	Commands commands = Commands(undoLimit);
	commands.register(Command("count.add", "Add", shortcut = "Primary+A", menu = "Count", parameters = [
		CommandParameter("amount", ParameterKind.Integer, description = "How much", fallback = JSONValue.Int(1))
	]), (args) => {
		i64 before = counter.now;
		i64 after = before + args.integer("amount");
		counter.now = after;
		args.commands.record(() => { counter.now = before; }, () => { counter.now = after; });
		return JSONValue.Int(after);
	});
	commands.register(Command("count.reset", "Reset", destructive = true, needsConfirmation = true), (args) => {
		counter.now = 0;
		return JSONValue.Null;
	});
	commands.register(Command("count.fail", "Fail"), (args) => {
		args.commands.execute("count.add", {"amount": JSONValue.Int(100)});
		throw StateError("no more");
		return JSONValue.Null;
	});
	return commands;
}

"""


class Commands(unittest.TestCase):
    def lines(self, code: str, code_of_exit: int = 0) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-commands-") as raw:
            package = Path(raw) / "CommandTest"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("CommandTest", "Library.Core", "Library.Commands"))
            (package / "Main.btrc").write_text(START + code)
            made = build(package, Path(raw) / "store", jobs=2)
            self.assertEqual(made.diagnostics, [])
            ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, code_of_exit, ran.stderr)
            self.errors = ran.stderr.splitlines()
            return ran.stdout.splitlines()

    def test_running_and_undo(self):
        self.assertEqual(self.lines("""void main() {
	Counter counter = Counter();
	Commands commands = sample(counter, 2);
	commands.execute("count.add");
	commands.execute("count.add", {"amount": JSONValue.Int(10)});
	Console.print(f"{counter.now} {commands.undoCount} {commands.undoLabel || "none"} {commands.redoLabel || "none"}");
	Console.print(f"{commands.undo()} {counter.now} {commands.redoLabel || "none"} {commands.redo()} {counter.now} {commands.redo()}");
	// Only the last two steps are kept.
	commands.execute("count.add", {"amount": JSONValue.Int(5)});
	Console.print(f"{commands.undo()} {commands.undo()} {commands.undo()} {counter.now} {commands.redoCount}");
	// Something new ends what could be redone.
	commands.execute("count.add");
	Console.print(f"{commands.redoCount} {commands.redo()} {counter.now}");
	// A command that fails is taken back, with what it ran.
	Console.print(f"{failure(() => { commands.execute("count.fail"); })} {counter.now} {commands.undoCount}");
	// Nobody agreed, so nothing ran. Then nothing can be undone any more.
	Console.print(f"{failure(() => { commands.execute("count.reset"); })} {counter.now}");
	commands.execute("count.reset", confirmed = true);
	Console.print(f"{counter.now} {commands.undo()} {commands.undoCount}");
	Console.print(failure(() => { commands.execute("count.none"); }));
	Console.print(failure(() => { commands.record(() => {}, () => {}); }));
	Vector<string> journal = [];
	for (i64 i = 0; i < commands.journal.length; i += 1) {
		JournalEntry entry = commands.journal[i];
		journal.push(f"{entry.number}{entry.kind == JournalKind.Run ? "+" : entry.kind == JournalKind.Undo ? "u" : entry.kind == JournalKind.Redo ? "r" : "!"}");
	}
	Console.print(f"{string.join(journal, " ")} {commands.journal[1].arguments} {commands.revision}");
	Console.print(JSON.stringify(commands.journal[2].toJSONValue(), sortKeys = true));
	Console.print((JSON.asArray(commands.journal.toJSONValue()) || Vector<JSONValue>()).length);
	Console.print(string.join(commands.all().map((each) => f"{each.name}:{each.shortcut}"), ", "));
	Console.print(failure(() => { Commands(0); }));
}
"""), ["11 2 Add none", "true 1 Add true 11 false", "true true false 1 2", "0 false 2", "no more 2 1",
       "'count.reset' needs a confirmation 2", "0 false 0", "there is no command 'count.none'",
       "only a command that is running can record a step", "1+ 2+ 3u 4r 5+ 6u 7u 8+ 9! {\"amount\": 10} 9",
       '{"arguments": "{}", "command": "count.add", "kind": "undo", "number": 3}', "9",
       "count.add:Primary+A, count.reset:, count.fail:",
       "a history keeps one step or more"])

    def test_a_click_a_menu_and_a_shortcut(self):
        self.assertEqual(self.lines("""void main() {
	Counter counter = Counter();
	Commands commands = sample(counter);
	State<bool> hasSelection = State(false);
	commands.action("photo.trash", "Move to Trash", () => { counter.now -= 1; }, "Primary+Delete", "Photo", "delete", () => hasSelection.value);
	Flag grid = commands.flag("view.grid", "Show Grid", menu = "View", shortcut = "Primary+G");
	Computed<string> shown = Computed(() => string.join(commands.all().map((each) => {
		bool? isOn = commands.isOn(each.name);
		return f"{each.name}{commands.isEnabled(each.name) ? "" : " off"}{isOn == true ? " marked" : ""}";
	}), ", "));
	Console.print(shown.value);
	Console.print(f"{commands.press("photo.trash")} {counter.now} {failure(() => { commands.execute("photo.trash"); })}");
	hasSelection.value = true;
	Console.print(f"{commands.press("photo.trash")} {counter.now} {commands.press("view.grid")} {grid.value} {commands.undoLabel || "none"}");
	Console.print(shown.value);
	Console.print(f"{commands.press("view.grid")} {grid.value} {commands.undo()} {grid.value}");
	// Nobody asks, and then somebody who agrees.
	Console.print(f"{failure(() => { commands.press("count.reset"); })} {counter.now}");
	commands.askFirst = (command, run) => {
		Console.print(command.label);
		run();
	};
	Console.print(f"{commands.press("count.reset")} {counter.now}");
	// A command that is gone, and one that no menu could run.
	i64 before = commands.listRevision;
	Console.print(f"{commands.unregister("photo.trash")} {commands.unregister("photo.trash")} {commands.listRevision - before} {commands.isEnabled("photo.trash")}");
	Console.print(shown.value);
	Console.print(failure(() => { commands.press("photo.trash"); }));
	Console.print(failure(() => { commands.register(Command("a", "A", menu = "File", parameters = [CommandParameter("b")]), (args) => JSONValue.Null); }));
}
"""), ["count.add, count.reset, count.fail, photo.trash off, view.grid", "false 0 'photo.trash' can't run now",
       "true -1 true true Show Grid", "count.add, count.reset, count.fail, photo.trash, view.grid marked", "true false true true",
       "'count.reset' needs a confirmation -1", "Reset", "true 0", "true false 1 false",
       "count.add, count.reset, count.fail, view.grid marked", "there is no command 'photo.trash'",
       "'a' needs 'b', which a menu and a shortcut can't give"])

    def test_commands_end_with_the_last_that_uses_them(self):
        self.assertEqual(self.lines("""class Seen { @weak public Commands? commands = null; }

void use(Counter counter, Seen seen) {
	Commands commands = sample(counter);
	seen.commands = commands;
	commands.execute("count.add");
	commands.execute("count.add");
	commands.undo();
	Console.print(f"{counter.now} {seen.commands == null}");
}

void main() {
	Counter counter = Counter();
	Seen seen = Seen();
	use(counter, seen);
	Console.print(f"{counter.now} {seen.commands == null}");
	Console.print(failure(() => { CommandArguments().commands.undo(); }));
}
"""), ["1 false", "1 true", "these arguments aren't those of a command that runs"])

    def test_transactions_and_commands_in_commands(self):
        self.assertEqual(self.lines("""void main() {
	Counter counter = Counter();
	Commands commands = sample(counter);
	commands.transaction("Twice", () => {
		commands.execute("count.add");
		commands.execute("count.add");
		Console.print(f"{commands.revision} {commands.journal.length} {commands.isRunning}");
	});
	Console.print(f"{counter.now} {commands.undoCount} {commands.undoLabel || "none"} {commands.journal.length} {commands.revision} {commands.isRunning}");
	Console.print(f"{failure(() => { commands.transaction("Fails", () => { commands.execute("count.add"); throw StateError("stop"); }); })} {counter.now} {commands.journal.length} {commands.revision}");
	// What can't be undone can't be a part of what can.
	Console.print(f"{failure(() => { commands.transaction("Resets", () => { commands.execute("count.add"); commands.execute("count.reset", confirmed = true); }); })} {counter.now}");
	commands.transaction("Nothing", () => {});
	Console.print(f"{commands.undoCount} {commands.revision}");
	// A command that ran another one and went on after its error keeps the rest.
	commands.register(Command("count.tries"), (args) => {
		args.commands.execute("count.add");
		Console.print(failure(() => { args.commands.execute("count.fail"); }));
		return JSONValue.Null;
	});
	commands.execute("count.tries");
	Console.print(f"{counter.now} {commands.undoCount} {commands.journal.length} {commands.undo()} {counter.now} {commands.undo()} {counter.now}");
	Console.print(f"{failure(() => { commands.transaction("Undoes", () => { commands.undo(); }); })}");
}
"""), ["0 0 true", "2 1 Twice 2 1 false", "stop 2 2 1",
       "'count.reset' can't be undone, so it can't run inside something that can 2", "1 1", "no more", "3 2 3 true 2 true 0",
       "nothing can be undone or redone while a command runs"])

    def test_an_edit_that_ends_where_it_began_is_no_step(self):
        self.assertEqual(self.lines("""void main() {
	Commands commands = Commands();
	Text name = commands.text("name", "Name", "Track 1");
	Parameter volume = commands.number("volume", "Volume", 0.5);
	name.preview("Track 12");
	name.preview("Track 1");
	name.commit();
	volume.preview(0.8);
	volume.preview(0.5);
	volume.commit();
	Console.print(f"{commands.undoCount} steps, {commands.revision} changes, {name.value} at {volume.value}");
	volume.preview(0.8);
	volume.commit();
	name.preview("Track 12");
	name.preview("Track 1");
	Console.print(f"{commands.undoLabel || "nothing"}, {commands.undoCount} step");
	// The open edit changes nothing, so this undoes the step before it.
	commands.undo();
	Console.print(f"{commands.undoCount} steps, {name.value} at {volume.value}, open {name.isPreviewed}");
}
"""), ["0 steps, 0 changes, Track 1 at 0.5", "Volume, 1 step", "0 steps, Track 1 at 0.5, open false"])

    def test_previews(self):
        self.assertEqual(self.lines("""void main() {
	Counter counter = Counter();
	Commands commands = sample(counter);
	Vector<i64> runs = [];
	Function<void(i64)> drag = (to) => {
		commands.preview("count.add", () => {
			i64 before = counter.now;
			if (runs.isEmpty || runs[runs.length - 1] != commands.runNumber) {
				commands.record(() => { counter.now = before; }, () => { counter.now = to; });
				runs.push(commands.runNumber);
			}
			counter.now = to;
		});
	};
	drag(3);
	drag(4);
	drag(7);
	Console.print(f"{counter.now} {runs.length} {commands.isRunning} {commands.undoCount} {commands.journal.length}");
	commands.keepPreview("count.add", {"amount": JSONValue.Int(7)});
	Console.print(f"{counter.now} {commands.undoCount} {commands.journal.length} {commands.journal[0].arguments} {commands.undo()} {counter.now}");
	drag(5);
	commands.dropPreview("other");
	Console.print(f"{counter.now}");
	commands.dropPreview("count.add");
	commands.keepPreview("count.add");
	Console.print(f"{counter.now} {commands.undoCount} {commands.revision}");
	// A command keeps each preview that is open as a step before its own, and says so. So does undo.
	i64 kept = 0;
	commands.previewsKept = () => { kept += 1; };
	drag(50);
	commands.execute("count.add");
	Console.print(f"{counter.now} {commands.undoCount} {kept}");
	commands.undo();
	i64 first = counter.now;
	commands.undo();
	Console.print(f"{first} {counter.now}");
	drag(20);
	Console.print(f"{commands.undo()} {counter.now} {commands.redo()} {counter.now} {kept}");
	// Two can be open, as for two fingers, and each ends by itself.
	Parameter size = commands.number("size", "Size", 0.5);
	size.preview(0.6);
	drag(30);
	size.preview(0.75);
	commands.keepPreview("count.add");
	Console.print(f"{commands.undoCount} {size.isPreviewed} {kept}");
	drag(40);
	commands.execute("count.add");
	Console.print(f"{commands.undoCount} {counter.now} {commands.journal[commands.journal.length - 3].arguments} {kept}");
	while (commands.undoCount > 1) { commands.undo(); }
	Console.print(f"{size.value} {counter.now}");
	drag(60);
	Console.print(f"{failure(() => { commands.preview("count.add", () => { throw StateError("lost"); }); })} {counter.now} {commands.undoCount}");
	Console.print(failure(() => { commands.preview("count.reset", () => {}); }));
	Console.print(failure(() => { commands.preview("count.add", () => { commands.preview("count.add", () => {}); }); }));
}
"""), ["7 1 false 0 0", "7 1 1 {\"amount\": 7} true 0", "5", "0 0 2", "51 2 1", "50 0", "true 0 true 20 2",
       "2 true 2", "5 41 {\"value\": 0.75} 3", "0.5 20", "lost 20 1",
       "'count.reset' can't be undone, so it has no preview", "a preview can't run while a command runs"])

    def test_steps_that_fail(self):
        self.assertEqual(self.lines("""void main() {
	Counter counter = Counter();
	Counter allowed = Counter();
	Commands commands = Commands();
	@ui Function<void()> takeBack = () => {
		if (allowed.now == 0) {
			throw StateError("stuck");
		}
		counter.now -= 1;
	};
	commands.register(Command("both"), (args) => {
		counter.now += 11;
		args.commands.record(takeBack, () => { counter.now += 1; });
		args.commands.record(() => { counter.now -= 10; }, () => { counter.now += 10; });
		if (args.has("fail")) {
			throw StateError("failed");
		}
		return JSONValue.Null;
	});
	commands.execute("both");
	// The step that was undone before the one that failed is there again, and undo can be tried once more.
	Console.print(f"{failure(() => { commands.undo(); })} {counter.now} {commands.undoCount} {commands.redoCount}");
	allowed.now = 1;
	Console.print(f"{commands.undo()} {counter.now} {commands.redo()} {counter.now}");
	allowed.now = 0;
	commands.register(Command("both", parameters = [CommandParameter("fail", ParameterKind.Flag, required = false)]), (args) => {
		args.commands.record(takeBack, () => {});
		args.commands.record(() => { counter.now -= 10; }, () => {});
		counter.now += 11;
		throw StateError("failed");
		return JSONValue.Null;
	});
	Console.print(f"{failure(() => { commands.execute("both"); })} {counter.now} {commands.undoCount} {commands.all().length}");
	// A function that takes a step back can't run commands or record.
	commands.register(Command("wrong"), (args) => {
		args.commands.record(() => { args.commands.execute("both"); }, () => {});
		return JSONValue.Null;
	});
	commands.execute("wrong");
	Console.print(failure(() => { commands.undo(); }));
}
"""), ["stuck 11 1 0", "true 0 true 11", "failed; and what it had changed couldn't all be taken back: stuck 12 1 1",
       "a function that undoes or redoes a step can't run a command"])

    IN_THE_BACKGROUND = """void main() {
	Counter counter = Counter();
	Commands commands = sample(counter);
	Background<i64> sum = Background(0);
	Background<i64> slow = Background(0);
	CommandParameter last = CommandParameter("last", ParameterKind.Integer);
	commands.registerBackground(Command("sum.make", "Add Them", parameters = [last]), (args) => {
		i64 end = args.integer("last");
		return sum.run(() => {
			if (end < 0) { throw StateError("too few"); }
			return end * (end + 1) / 2;
		}, (made) => {
			args.commands.execute("count.add", {"amount": JSONValue.Int(made)});
			args.answer(JSONValue.Int(made));
		});
	});
	commands.registerBackground(Command("sum.wait", "Wait"), (args) => slow.run(() => { Clock.sleepMillis(50); return 1; }));

	CommandRun run = commands.start("sum.make", {"last": JSONValue.Int(100)});
	Console.print(f"{run.isDone} {counter.now}");
	Console.print(commands.waitForRuns());
	Console.print(f"{run.isDone} '{run.error}' {JSON.stringify(run.answer)} {counter.now} {commands.undoCount} {commands.undoLabel || "none"}");
	commands.undo();
	Console.print(counter.now);
	CommandRun failed = commands.start("sum.make", {"last": JSONValue.Int(-1)});
	commands.waitForRuns();
	Console.print(f"'{failed.error}' {commands.undoCount} {commands.redoCount}");
	Console.print(failure(() => { commands.transaction("Both", () => { commands.execute("sum.wait"); }); }));

	commands.showError = (command, error) => { Console.print(f"{command.label}: {error}"); };
	commands.action("bad", "Bad", () => { throw StateError("at once"); });
	Console.print(commands.press("bad"));
	commands.press("sum.wait");
	commands.press("sum.wait");
	Console.print(commands.waitForRuns(1000000));
	Console.print(commands.waitForRuns());

	MCPServer server = MCPServer([commands], "Counter");
	Function<string(string, i64)> asked = (tool, id) => "{\\"jsonrpc\\":\\"2.0\\",\\"id\\":" + f"{id}" + ",\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"" + tool + "\\"}}";
	@ui Function<void(string)> said = (reply) => { Console.print(f"answer {JSON.stringify((JSON.asObject(JSON.parse(reply)) || Map<string, JSONValue>())["id"] || JSONValue.Null)}"); };
	server.answer(asked("sum.wait", 1), said);
	server.answer(asked("count.add", 2), said);
	commands.waitForRuns();
}
"""

    def test_commands_that_work_in_the_background(self):
        self.assertEqual(self.lines(self.IN_THE_BACKGROUND), [
            "false 0", "true", "true '' 5050 5050 1 Add Them", "0", "'too few' 0 1",
            "'sum.wait' works in the background, so it can't run inside another command",
            "Bad: at once", "true", "false", "true", "answer 2", "answer 1"])

    def test_arguments(self):
        self.assertEqual(self.lines("""void main() {
	Commands commands = Commands();
	commands.register(Command("typed", parameters = [
		CommandParameter("path"),
		CommandParameter("count", ParameterKind.Integer),
		CommandParameter("gain", ParameterKind.Number, required = false),
		CommandParameter("flag", ParameterKind.Flag, required = false),
		CommandParameter("meta", ParameterKind.Object, required = false),
		CommandParameter("tags", ParameterKind.List, required = false)
	]), (args) => {
		Console.print(f"{args.text("path")} {args.integer("count")} {args.number("gain", 0.5)} {args.flag("flag", false)} {args.has("meta")} {args.has("tags") ? args.texts("tags").length : 0}");
		return JSONValue.Null;
	});
	Function<string(string)> given = (text) => failure(() => { commands.execute("typed", JSON.asObject(JSON.parse(text))); });
	given("{\\"path\\": \\"a\\", \\"count\\": 3, \\"gain\\": 4, \\"flag\\": true, \\"meta\\": {}, \\"tags\\": [\\"x\\", \\"y\\"]}");
	given("{\\"path\\": \\"a\\", \\"count\\": 2, \\"gain\\": null}");
	Console.print(given("{\\"path\\": 99, \\"count\\": 1}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1.5}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1, \\"gain\\": \\"hi\\"}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1, \\"flag\\": 1}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1, \\"meta\\": []}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1, \\"tags\\": {}}"));
	Console.print(given("{\\"path\\": \\"a\\"}"));
	Console.print(given("{\\"path\\": \\"a\\", \\"count\\": 1, \\"cuont\\": 1}"));
	Console.print(failure(() => { Command("twice", parameters = [CommandParameter("a"), CommandParameter("a")]); }));
	Console.print(failure(() => { Command(" x"); }));
	CommandArguments values = CommandArguments({"n": JSONValue.Text("t")});
	Console.print(f"{failure(() => { values.number("n", 1.0); })}, {failure(() => { values.text("m"); })}, {values.integer("m", 3)}");
}
"""), ["a 3 4 true true 2", "a 2 0.5 false false 0", "'path' must be of type string", "'count' must be of type integer",
       "'gain' must be of type number", "'flag' must be of type boolean", "'meta' must be of type object",
       "'tags' must be of type array", "'typed' needs 'count'", "'typed' has no parameter 'cuont'",
       "'twice' has two parameters 'a'", "' x' can't be the name of a command",
       "'n' must be of type number, 'm' is missing, 3"])

    LINE = """CommandLine drive() {
	Commands commands = Commands();
	@ui Function<JSONValue(CommandArguments)> tell = (args) => JSONValue.Object(args.values);
	commands.register(Command("diff", description = "Compares two files", parameters = [
		CommandParameter("maxChanged", ParameterKind.Integer, description = "Pixels that may differ", fallback = JSONValue.Int(0), letter = "m"),
		CommandParameter("exact", ParameterKind.Flag, required = false, letter = "e"),
		CommandParameter("ignore", ParameterKind.List, required = false, letter = "i"),
		CommandParameter("one", ParameterKind.Flag, required = false, letter = "1"),
		CommandParameter("before", positional = true),
		CommandParameter("after", positional = true)
	]), tell);
	commands.register(Command("remote", "Lists the remotes"), tell);
	commands.register(Command("remote.add", "Adds a remote", parameters = [CommandParameter("names", ParameterKind.List, positional = true)]), tell);
	commands.register(Command("scroll", parameters = [CommandParameter("by", ParameterKind.Number, positional = true)]), tell);
	commands.register(Command("wipe", needsConfirmation = true), (args) => JSONValue.Text("wiped"));
	commands.register(Command("breaks"), (args) => {
		throw StateError("it broke");
		return JSONValue.Null;
	});
	return CommandLine("drive", commands, "Drives an app.", "2.0", [
		CommandParameter("sock", description = "The socket", required = false, letter = "s"),
		CommandParameter("verbose", ParameterKind.Flag, required = false, letter = "v")
	]);
}
"""

    def test_command_line(self):
        self.assertEqual(self.lines(self.LINE + """void main() {
	CommandLine line = drive();
	Vector<Vector<string>> all = [
		["diff", "a.png", "b.png"],
		["-v", "--sock", "/tmp/s", "diff", "--max-changed", "3", "a", "b", "--exact"],
		["diff", "--maxChanged=-3", "-e", "a", "--", "--b"],
		["diff", "-em4", "-ix", "-i", "y", "--ignore=z", "a", "b"],
		["diff", "-1", "a", "b", "--exact=no", "-s", "end"],
		["remote"], ["remote", "add", "origin", "https://ex"], ["remote.add", "x"],
		["scroll", "-120"], ["scroll", "-.5", "-v"], ["wipe", "--yes"]
	];
	for words in all {
		i32 code = line.run(words);
		Console.print(f"{code} {line.options.text("sock", "none")} {line.options.flag("verbose", false)}");
	}
}
"""), ['{"after": "b.png", "before": "a.png", "maxChanged": 0}', "0 none false",
       '{"after": "b", "before": "a", "exact": true, "maxChanged": 3}', "0 /tmp/s true",
       '{"after": "--b", "before": "a", "exact": true, "maxChanged": -3}', "0 none false",
       '{"after": "b", "before": "a", "exact": true, "ignore": ["x", "y", "z"], "maxChanged": 4}', "0 none false",
       '{"after": "b", "before": "a", "exact": false, "maxChanged": 0, "one": true}', "0 end false",
       "{}", "0 none false", '{"names": ["origin", "https://ex"]}', "0 none false", '{"names": ["x"]}', "0 none false",
       '{"by": -120.0}', "0 none false", '{"by": -0.5}', "0 none true", "wiped", "0 none false"])


if __name__ == "__main__":
    unittest.main()
