"""Windows of Library.UI in Chrome without a window, used as a person does: with a mouse, a finger, a pen, keys and an input method."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests import web_chrome  # noqa: E402
from tests.test_web_page import CANNOT_SUSPEND, PageTest  # noqa: E402

SETTINGS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.UI.View.{UI, View, Window};

View sliderWithValue(Parameter value) {
	return UI.row([UI.slider(value).grow(), UI.label(value.text).width(48).id("volume")]).labeled(value.label);
}

void main() {
	UI.run((commands) => {
		Choice device = commands.choice("sound.device", "Output Device", ["Built-in Speakers", "Headphones", "HDMI"]);
		Parameter volume = commands.number("sound.volume", "Volume", 0.8, unit = Unit.Percent);
		Field<bool> muted = commands.flag("sound.muted", "Start Muted");
		Command reset = commands.action("sound.reset", "Reset Sound", () => {
			volume.reset();
			muted.reset();
		}, shortcut = "Primary+R");
		return [UI.window("Sound", 420, 300).body(UI.form([
			UI.section("Output", [UI.picker(device), sliderWithValue(volume)]), UI.toggle(muted), UI.section("", [UI.button(reset)]),
		]))];
	});
}
"""

ROWS = """import Library.Commands.{Command, Commands};
import Library.Core.Reactive.{Selection, StateList};
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.View.{UI, View};

View row(Item<i64> item) {
	return UI.row([UI.label(f"Row {item.value}").grow(), UI.label(f"{item.value * 7919 % 100003}").width(80)]);
}

Vector<i64> numbersTo(i64 count) {
	Vector<i64> numbers = [];
	for (i64 i = 0; i < count; i += 1) {
		numbers.push(i);
	}
	return numbers;
}

void main() {
	UI.run((commands) => {
		StateList<i64> rows = StateList<i64>(numbersTo(100));
		Selection chosen = Selection();
		Command more = commands.action("more", "Ten Times More", () => { rows.setAll(numbersTo(rows.length * 10)); });
		return [UI.window("Rows", 400, 600).body(UI.column([
			UI.row([UI.label(f"{chosen.length} of {rows.length} are selected").grow(), UI.button(more)]),
			UI.items(rows, row, ItemLayout.Rows(24), chosen),
		]))];
	});
}
"""

# The same with a button that writes how many objects the program has made so far.
COUNTED = ROWS.replace("import Library.UI.Items", "import Library.Testing.Measure;\nimport Library.UI.Items").replace(
    "\t\treturn [UI.window", "\t\tCommand count = commands.action(\"count\", \"Count\", () => { Console.print(f\"{Measure.allocations()}\"); });\n\t\treturn [UI.window").replace(
    "UI.button(more)]", "UI.button(more), UI.button(count)]")

KINDS = """import Library.Commands.{Command, Commands};
import Library.Core.Data.JSON;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.State;
import Library.System.PickedFile;
import Library.UI.Services.{Clipboard, FilePicker};
import Library.UI.View.{UI, View, Window};

View all(Commands commands, Window window) {
	State<string> name = State("");
	State<bool> isOpen = State(false);
	State<string> said = State("nothing");
	Command hello = commands.action("hello", "Say Hello", () => { said.value = "hello"; }, shortcut = "Primary+H");
	Command copy = commands.action("copy", "Copy Name", () => {
		Clipboard.writeText(name.value).whenDone((run) => { said.value = f"copied {run.error}"; });
	});
	Command open = commands.action("open", "Open File", () => {
		FilePicker.open(FilePickerOptions(allowedExtensions = ["txt"]), (files) => {
			files[0].read((part) => { Console.print(f"{part.length} bytes"); }, () => { said.value = f"read {files[0].name}"; });
		}).whenDone((run) => {
			if (run.isCanceled) { said.value = "canceled"; }
		});
	});
	Command ask = commands.action("ask", "Ask", () => { isOpen.value = true; });
	Command yes = commands.action("yes", "Yes", () => {
		said.value = "yes";
		isOpen.value = false;
		Console.print(Runtime.canWait() ? "can wait" : "can't wait");
	});
	Command tab = commands.action("tab", "One More", () => { commands.execute("window.new"); });
	Command never = commands.action("never", "Never", () => {}, isEnabled = () => false);
	Command wipe = Command("wipe", "Wipe", shortcut = "Primary+N", destructive = true);
	commands.register(wipe, (_args) => { said.value = "wiped"; return JSONValue.Null; });
	return UI.column([
		UI.label(f"active: {window.isActive}, said: {said.value}, name: {name.value}"),
		UI.textField(name, "Name"),
		UI.row([UI.button(hello), UI.button(open), UI.button(ask), UI.button(tab), UI.button(wipe)]),
		UI.label("Here is a menu.").menu([hello, copy, never, wipe]).id("menu"),
		UI.dialog(UI.column([UI.label("Really?"), UI.button(yes)]).pad(20.0), isOpen),
	]).pad(12.0);
}

void main() {
	UI.run((commands) => {
		Window window = UI.window("Kinds", 500, 400);
		return [window.body(all(commands, window))];
	}, newWindow = (commands) => UI.window("Another", 500, 400));
}
"""

SHEET = """import Library.Commands.{Command, Commands};
import Library.Core.Reactive.{Outline, Selection, State, StateList};
import Library.UI.Items.ItemLayout;
import Library.UI.View.{UI, View};

void main() {
	State<bool> isOpen = State(false);
	StateList<i64> numbers = StateList<i64>([1, 2, 11, 12]);
	Outline<i64> tree = numbers.outline((number) => number, (number) => number > 10 ? 1 : 0, Selection());
	UI.run((commands) => {
		Command open = commands.action("open", "Open", () => { isOpen.value = true; });
		Command inside = commands.action("inside", "Inside", () => {});
		return [UI.window("Sheet", 400, 600).body(UI.column([
			UI.row([UI.button(open), UI.popover(UI.column([UI.label("More of it"), UI.button(inside)]), isOpen)]),
			UI.label(isOpen.value ? "a sheet is open" : "no sheet is open"),
			UI.items<i64>(tree, (number) => UI.branch<i64>(tree, number, UI.label(f"Folder {number.value}")), selection = Selection()),
			UI.scroll(UI.column([UI.label("A long text")]).height(400)).height(100),
			UI.scroll(UI.column([UI.label("A short text")]).height(40)).height(100),
		]))];
	});
}
"""

THEMED = """import Library.Commands.{Command, Commands, Parameter};
import Library.Core.Reactive.State;
import Library.Image.Color;
import Library.UI.{Theme, ThemeCatalog};
import Library.UI.View.{UI, View};

Theme warm() {
	return Theme().accent(light = Color.hex(0xB4430EFF), dark = Color.hex(0xFF9D5CFF)).color(Ink.Canvas, Color.hex(0xFFF8F0FF), Color.hex(0x201810FF))
		.corner(Corner.Medium, 14.0).family("Warm \\"Sans\\"").font(Font.LargeTitle, TextFont(34.0, FontWeight.Bold, "Warm Serif"));
}

void main() {
	State<bool> isWarm = State(true);
	State<f64> loud = State(0.5);
	State<string> name = State("name");
	UI.run((commands) => {
		Command other = commands.action("other", "Other Look", () => { isWarm.value = !isWarm.value; });
		Choice kind = commands.choice("kind", "Kind", ["One", "Two"]);
		return [UI.window("Themed", 420, 420).body(UI.column([
			UI.label("Title").font(Font.LargeTitle), UI.label("plain"), UI.label("a link").color(Ink.Accent), UI.button(other),
			UI.picker(kind, PickerStyle.Segments), UI.slider(loud, 0.0, 1.0), UI.textField(name, "Name"),
			UI.canvas((canvas) => { canvas.fill(canvas.bounds, Ink.Accent); }).size(40.0, 40.0),
		]))];
	}, theme = isWarm.value ? warm() : null);
}
"""

SONGS = """import Library.Commands.Commands;
import Library.Core.Reactive.State;
import Library.UI.View.{UI, View};

void main() {
	Vector<View> songs = [];
	for (i64 i = 0; i < 60; i += 1) {
		songs.push(UI.label(f"Song {i}"));
	}
	State<string> title = State("All Songs");
	UI.run((commands) => {
		songs.push(UI.button(commands.action("rename", "Rename", () => { title.value = ""; })));
		return [UI.window(title.value, 400, 600).body(UI.scroll(UI.column(songs)))];
	});
}
"""

ASKS = """import Library.Commands.Command;
import Library.Core.Data.JSON;
import Library.Core.Reactive.State;
import Library.UI.Question;
import Library.UI.View.{UI, Window};

void main() {
	State<string> said = State("nothing");
	State<string> name = State("Song");
	UI.run((commands) => {
		Window window = UI.window("Lied", 420, 300);
		Command keep = Command("keep", "Fragen", shortcut = "Primary+J");
		commands.register(keep, (_args) => {
			window.ask(Question("Änderungen sichern?", "Sonst gehen sie verloren.",
				[Answer("Nicht sichern", AnswerRole.Destroys), Answer("Abbrechen", AnswerRole.Cancel), Answer("Sichern")], (place) => { said.value = f"answer {place}"; }));
			return JSONValue.Null;
		});
		Command wipe = Command("wipe", "Alles leeren", "Alle Spuren gehen verloren.", destructive = true, needsConfirmation = true);
		commands.register(wipe, (_args) => { said.value = "wiped"; return JSONValue.Null; });
		Command must = commands.action("must", "Welche", () => {
			window.ask(Question("Welche Spur?", "", [Answer("Erste"), Answer("Zweite")], (place) => { said.value = f"track {place}"; }));
		});
		return [window.body(UI.column([
			UI.label(f"said: {said.value}"), UI.textField(name, "Name"), UI.row([UI.button(keep), UI.button(wipe), UI.button(must)]),
		]).pad(12.0))];
	});
}
"""

READ = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Outline, Selection, State, StateList};
import Library.Image.Color;
import Library.UI.{IconCatalog, Theme, ThemeCatalog};
import Library.UI.View.{UI, View};

/// The two looks of an app's own that the programs for the other systems have.
Theme? lookOf(i64 number) {
	switch (number) {
		case 1:
			return Theme().accent(light = Color.hex(0x8A3A0BFF), dark = Color.hex(0xFF9D5CFF)).color(Ink.Canvas, light = Color.hex(0xFBF3E6FF), dark = Color.hex(0x241C14FF))
				.color(Ink.Elevated, light = Color.hex(0xFFFDF8FF), dark = Color.hex(0x33291FFF)).corner(Corner.Medium, 3.0).family("Georgia");
		case 2:
			return Theme().accent(light = Color.hex(0x006B5EFF), dark = Color.hex(0x5FD9C6FF)).color(Ink.TextPrimary, light = Color.hex(0x10302CFF), dark = Color.hex(0xD6F5EFFF))
				.color(Ink.Canvas, light = Color.hex(0xE9F5F3FF), dark = Color.hex(0x0E1F1CFF)).corner(Corner.Medium, 14.0);
		default:
			return null;
	}
}

void main() {
	State<i64> look = State(0);
	State<bool> isAsked = State(false);
	State<f64> loud = State(0.4);
	State<string> name = State("In a field");
	StateList<i64> rows = StateList<i64>([1, 2, 3]);
	Selection chosen = Selection();
	UI.run((commands) => {
		Command next = commands.action("next", "Next Look", () => { look.value = (look.value + 1) % 3; });
		Command ask = commands.action("ask", "Ask", () => { isAsked.value = true; });
		Command yes = commands.action("yes", "Yes", () => { isAsked.value = false; });
		Command remove = Command("remove", "Remove", destructive = true);
		commands.register(remove, (args) => JSONValue.Null);
		Command choose = commands.action("choose", "Choose", () => { chosen.set(rows.keyAt(1)); });
		Field<bool> isOn = commands.flag("on", "Is On", true);
		Choice kind = commands.choice("kind", "Kind", ["First Kind", "Second Kind"]);
		return [UI.window("Read", 700, 620).body(UI.column([
			UI.row([UI.button(next), UI.button(ask).icon(IconKind.Info), UI.button(remove), UI.button(choose), UI.picker(kind, PickerStyle.Segments)]),
			UI.row([UI.label("A title").font(Font.LargeTitle), UI.label("Less important").color(Ink.TextSecondary), UI.label("A link").color(Ink.Accent), UI.label(f"Look {look.value}").font(Font.Caption)]),
			UI.row([UI.label("On a selection").pad().background(Ink.Selection), UI.surface(UI.label("On a surface").pad())]),
			UI.items<i64>(rows, (row) => UI.row([UI.label(f"Row {row.value}").grow(), UI.label(f"beside {row.value}").color(Ink.TextSecondary)]), selection = chosen).height(110.0),
			UI.form([UI.section("Heading", [UI.slider(loud, 0.0, 1.0).labeled("Level"), UI.toggle(isOn), UI.textField(name, "Name")])]).height(200.0),
			UI.dialog(UI.column([UI.label("Really?"), UI.button(yes)]), isAsked),
		]).pad())];
	}, theme = lookOf(look.value));
}
"""


# Jobs that take long, while the page shows pictures and hears of clicks.
# For what only a browser from outside can change. tests/packages/UI/WebJobsTest.btrc and WebMotionTest.btrc have the rest of jobs and movement.
WORK = """import Library.Commands.Commands;
import Library.Core.Concurrency.{JobQueue, Thread};
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.UI.Motion.Spring;
import Library.UI.View.UI;

void main() {
	JobQueue<i64> jobs = JobQueue<i64>(JobGroup(8, 2), 8, (i64 parts, RunningJob _running) => {
		Console.print("the job begins");
		for (i64 i = 0; i < parts; i += 1) {
			i64 end = Clock.monotonicNanos() + 200000;
			while (Clock.monotonicNanos() < end) {}
			Thread.giveWay();
		}
		Console.print("the job is done");
	});
	State<bool> isOpen = State(true);
	UI.run((commands) => [UI.window("Work", 420, 300).body(UI.column([
		UI.button(commands.action("work", "Work", () => { jobs.add(5000, JobPriority.Background); })),
		UI.button(commands.action("more", "More", () => { isOpen.value = !isOpen.value; })),
		UI.label("It goes").height(100).visible(isOpen.value),
		UI.label("It moves"),
	]).animate(Spring(1.0, 0.0)))]);
}
"""

# Notes how long the page shows no new picture.
PICTURES = """window.pictures = []; { let last = 0; const next = (time) => { pictures.push(last ? time - last : 0); last = time; requestAnimationFrame(next); };
    requestAnimationFrame(next); }"""


# The controls that aren't as large as the browser makes them, or don't lie in the box of a section.
OUTSIDE = """(() => { const boxes = [...document.querySelectorAll('#n0 .section')].map((each) => each.getBoundingClientRect());
    return [...document.querySelectorAll('#n0 :is(input, select, button)')].filter((each) => { const { left, top, right, bottom } = each.getBoundingClientRect();
        return right - left < 20 || bottom - top < 12 || !boxes.some((box) => box.left < left && right < box.right && box.top < top && bottom < box.bottom); }).map((each) => each.outerHTML); })()"""

# The labels, buttons and segments whose words need more room than they have. Safari's `scrollWidth` doesn't tell that of a button.
CUT = """[...document.querySelectorAll('#n0 :is(.label, button, .segments span)')].filter((each) => { const range = document.createRange(), style = getComputedStyle(each);
    range.selectNodeContents(each); return each.checkVisibility() && range.getBoundingClientRect().width + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) > each.clientWidth + 0.5; })
    .map((each) => each.innerText)"""

# How well a chosen thing and a link can be read in the colors that a person has forced, which the page can't choose.
PAIRS = """(() => { const probe = document.body.appendChild(document.createElement('i')); probe.style.forcedColorAdjust = 'none';
    const part = (value) => value <= 10 ? value / 255 / 12.92 : ((value / 255 + 0.055) / 1.055) ** 2.4;
    const light = (name) => { probe.style.color = name; const [red, green, blue] = getComputedStyle(probe).color.match(/[\\d.]+/g).map(Number);
        return 0.2126 * part(red) + 0.7152 * part(green) + 0.0722 * part(blue) + 0.05; };
    const contrast = (one, other) => Math.max(light(one), light(other)) / Math.min(light(one), light(other));
    const found = [contrast('HighlightText', 'Highlight'), contrast('Highlight', 'Canvas')]; probe.remove(); return found; })()"""


class WindowTest(PageTest):
    """Opens windows of Library.UI, and looks for their words and presses them."""

    def window(self, title: str, source: str, *libraries: str, script: str = "") -> web_chrome.Browser:
        browser = self.open(self.program(title, source, "Library.Commands", "Library.UI", *libraries), script=script)
        self.text = lambda: browser.ask("document.querySelector('#n0').innerText.replace(/\\s+/g, ' ').trim()")
        browser.wait_for("document.querySelectorAll('#n0 button').length > 0", 120)
        return browser

    def shows(self, browser: web_chrome.Browser, expression: str, wanted) -> None:
        """Waits until JavaScript in the page gives `wanted`. The program shows what came of an event with its next picture."""
        found = None
        for _ in range(200):
            if (found := browser.ask(expression)) == wanted:
                return
            browser.wait(0.05)
        self.fail(f"{expression} is {found!r} and not {wanted!r}. {browser.told()}")

    def says(self, browser: web_chrome.Browser, words: str) -> None:
        self.shows(browser, f"document.querySelector('#n0').innerText.includes({words!r})", True)

    def press(self, browser: web_chrome.Browser, words: str, kind: str = "mouse") -> None:
        """Presses the button with these words."""
        at = browser.middle(f"[...document.querySelectorAll('button')].find((one) => one.innerText.startsWith({words!r}) && "
                           "one.checkVisibility({ visibilityProperty: true }))", f"the button {words!r}")
        if kind == "touch":
            browser.touch(at)
        else:
            browser.click(*at, by=kind)

    def read_out(self, browser: web_chrome.Browser) -> set[tuple[str, str]]:
        """The role and the name of what a screen reader finds."""
        return {(role, name) for role, name, _ in browser.readings()}

    def options(self, browser: web_chrome.Browser) -> list[tuple[str, object]]:
        """The name of each row that a screen reader finds, in its order, and what the browser calls the thing itself."""
        return [(name, thing) for role, name, thing in browser.readings() if role == "option"]


class UIWebTest(WindowTest):
    def test_the_window_of_settings(self):
        browser = self.window("Settings", SETTINGS)
        found = self.read_out(browser)
        for each in (("combobox", "Output Device"), ("slider", "Volume"), ("switch", "Start Muted"), ("button", "Reset Sound")):
            self.assertIn(each, found)
        self.assertEqual(browser.ask("document.title"), "Sound")
        self.says(browser, "80")
        # The values end at one line, and a lone button begins where the labels do.
        words = ("(() => { const range = document.createRange(); range.selectNodeContents([...document.querySelectorAll('#n0 .label')]"
                 ".find((each) => each.textContent == '%s')); return range; })()")
        ends = browser.ask(f"[document.querySelector('#n0 select'), document.querySelector('#n0 input.switch'), {words % '80%'}]"
                          ".map((each) => Math.round(each.getBoundingClientRect().right))")
        self.assertEqual(len(set(ends)), 1, ends)
        begins = browser.ask(f"[document.querySelector('#n0 button'), {words % 'Volume'}, {words % 'Start Muted'}].map((each) => Math.round(each.getBoundingClientRect().left))")
        self.assertEqual(len(set(begins)), 1, begins)
        self.assertEqual(browser.ask("[...document.querySelectorAll('#n0 .section')].map((each) => getComputedStyle(each).outlineStyle)"),
                         ["solid", "solid", "none"])  # a button that is alone has no card
        switch, slider = "#n0 input.switch", "#n0 input[type=range]"
        self.assertEqual(browser.ask(OUTSIDE), [])
        browser.click(*browser.center(switch))
        self.shows(browser, f"document.querySelector({switch!r}).checked", True)
        browser.ask(f"document.querySelector({slider!r}).focus()")
        for key, number, part in (("PageUp", 33, "90"), ("PageDown", 34, "80"), ("ArrowLeft", 37, "79")):
            browser.key(key, number=number)
            self.says(browser, part)
        self.shows(browser, f"document.querySelector({slider!r}).ariaValueText.startsWith('79')", True)
        # Of two keys before the next picture the second one finds what the first one has done.
        self.assertAlmostEqual(browser.ask(f"""(() => {{ const slider = document.querySelector({slider!r});
            for (const key of [{{ key: 'r', code: 'KeyR', ctrlKey: true }}, {{ key: 'ArrowLeft' }}]) slider.dispatchEvent(new KeyboardEvent('keydown', {{ ...key, bubbles: true, cancelable: true }}));
            return slider.valueAsNumber; }})()"""), 0.79)
        browser.key("r", "KeyR", 82, modifiers=2)  # a browser that got it would load the page again
        self.says(browser, "80")
        self.shows(browser, f"document.querySelector({switch!r}).checked", False)
        browser.prefer(forced_colors="active")
        self.assertEqual(browser.ask("getComputedStyle(document.querySelector('#n0 button')).forcedColorAdjust"), "auto")
        self.assertEqual(browser.errors, [])

    def test_a_finger_and_keys_choose_rows_of_a_long_list(self):
        """tests/packages/UI/WebListTest.btrc has which elements the list makes."""
        browser = self.window("Rows", ROWS)
        first = "[...document.querySelectorAll('[role=option]')].filter((each) => each.checkVisibility() && each.getBoundingClientRect().bottom > " \
                "document.querySelector('.scroll').getBoundingClientRect().top + 1).sort((a, b) => a.ariaPosInSet - b.ariaPosInSet)[0]"
        place = f"Number({first}?.ariaPosInSet)"
        self.shows(browser, place, 1)
        size = 100
        for _ in range(3):
            size *= 10
            self.press(browser, "Ten Times More")
            self.says(browser, f"0 of {size} are selected")
        # The rows that the list has above what it shows lie behind the button, and take none of its presses.
        browser.ask("document.querySelector('.scroll').scrollTop = 1e6")
        browser.wait_for(f"{place} > 1000")
        self.press(browser, "Ten Times More")
        size *= 10
        self.says(browser, f"0 of {size} are selected")
        browser.ask("document.querySelector('.scroll').scrollTop = 0")
        self.shows(browser, place, 1)
        # A finger scrolls and chooses, and keys go on from there.
        browser.take_fingers()
        browser.touch(*((200, 500 - step * 20) for step in range(16)))
        browser.wait_for("document.querySelector('.scroll').scrollTop > 200")
        # The list rolls on, and a finger would only stop it then.
        browser.wait_for("(async () => { const list = document.querySelector('.scroll'), place = list.scrollTop; await new Promise((done) => setTimeout(done, 300)); "
                         "return list.scrollTop === place; })()")
        browser.touch((200, 300))
        self.says(browser, f"1 of {size} are selected")
        browser.key("End", number=35)
        self.shows(browser, "Number(document.querySelector('[aria-selected=true]')?.ariaPosInSet)", size)
        self.shows(browser, "document.querySelector('.scroll').ariaActiveDescendantElement?.ariaPosInSet", str(size))
        browser.key("Home", number=36)
        self.shows(browser, "document.querySelector('.scroll').ariaActiveDescendantElement?.ariaPosInSet", "1")
        self.assertEqual(browser.errors, [])

    def test_a_sheet_on_a_phone_the_branches_of_a_tree_and_where_tab_stops(self):
        browser = self.window("Sheet", SHEET)
        browser.be_phone(390, 700, 2)
        browser.wait(0.5)
        sheet = "document.querySelector('.sheet:popover-open')"
        place = f"(() => {{ const at = {sheet}?.getBoundingClientRect(); return at ? [at.left, at.right, at.bottom] : null; }})()"
        self.press(browser, "Open", "touch")
        self.shows(browser, place, [0, 390, 700])
        self.shows(browser, f"document.querySelector('#n0').innerText.includes('a sheet is open') && {sheet}.getAnimations().length", 0)
        self.press(browser, "Inside", "touch")
        self.says(browser, "a sheet is open")
        # A finger that goes back leaves it there, one that goes down or presses beside it closes it.
        top = browser.ask(f"{sheet}.getBoundingClientRect().top")
        browser.touch((200, top + 8), (200, top + 30), (200, top + 32))
        browser.wait(0.5)
        self.shows(browser, place, [0, 390, 700])
        browser.touch(*((200, top + 8 + step * 12) for step in range(12)))
        self.says(browser, "no sheet is open")
        self.shows(browser, place, None)
        browser.wait(0.5)  # Chrome takes a tap right after a fast swipe for the end of the swipe
        self.press(browser, "Open", "touch")
        self.shows(browser, place, [0, 390, 700])
        # What is behind the sheet doesn't get the press that closes it, so this touches the button though the sheet's ground lies over it.
        at = browser.ask("(() => { const at = document.querySelector('#n0 button').getBoundingClientRect(); return [at.x + at.width / 2, at.y + at.height / 2]; })()")
        browser.touch(at)
        self.says(browser, "no sheet is open")
        browser.wait(0.5)
        self.says(browser, "no sheet is open")
        # The button of a branch has the name of the branch, and says whether that is open.
        opener = "document.querySelector('.disclosure:not([style*=hidden])')"
        self.assertIn(("treeitem", "Folder 1"), self.read_out(browser))
        self.assertIn(("button", "Folder 1"), self.read_out(browser))
        self.shows(browser, f"{opener}.ariaExpanded", "false")
        browser.click(*browser.middle(opener, "the arrow of the row"))
        self.shows(browser, f"{opener}.ariaExpanded", "true")
        self.says(browser, "Folder 11")
        self.assertEqual(browser.ask("[...document.querySelectorAll('.scroll')].map((each) => each.tabIndex)"), [0, 0, -1])
        self.assertEqual(browser.errors, [])

    def test_a_phone_shows_the_title_in_a_bar_that_gets_lower(self):
        browser = self.window("Songs", SONGS)
        bar = "Math.round(document.querySelector('header.title').getBoundingClientRect().height)"
        self.assertEqual(browser.ask(bar), 0)
        browser.be_phone(390, 700, 2)
        browser.wait_for(f"{bar} > 0")
        tall = browser.ask(bar)
        self.assertIn(("heading", "All Songs"), self.read_out(browser))
        first = "document.querySelector('#n0 .label').getBoundingClientRect().top"
        self.shows(browser, f"{first} >= {tall} && {first} < {tall + 40}", True)
        browser.touch(*((200, 500 - step * 20) for step in range(16)))
        # The content goes on under the bar, up to the edge of the window.
        browser.wait_for(f"{first} < 0")
        self.shows(browser, bar, 44)
        self.shows(browser, "document.querySelector('.scroll').getBoundingClientRect().top", 0)
        # Let the fling settle before scrolling back to the top, or Chrome's momentum overrides scrollTop.
        browser.wait_for("(async () => { const list = document.querySelector('.scroll'), place = list.scrollTop; await new Promise((done) => setTimeout(done, 300)); "
                         "return list.scrollTop === place; })()")
        browser.ask("document.querySelector('.scroll').scrollTop = 0")
        self.shows(browser, bar, tall)
        # A window without a title has no bar.
        browser.ask("document.querySelector('.scroll').scrollTop = 100000")
        browser.wait(0.5)
        self.press(browser, "Rename", "touch")
        self.shows(browser, bar, 0)
        browser.ask("document.querySelector('.scroll').scrollTop = 0")
        self.shows(browser, f"{first} < 40", True)
        self.assertEqual(browser.errors, [])

    def test_the_look_of_an_app_s_own(self):
        """Its colors in light and in dark, its corners and its fonts, on what the page paints and on the browser's controls. A person
        who has forced the colors of all pages has those."""
        browser = self.window("Themed", THEMED, "Library.Image")
        found = lambda words: f"getComputedStyle([...document.querySelectorAll('label')].find((each) => each.innerText == '{words}'))"
        style = lambda path: f"getComputedStyle(document.querySelector('{path}'))"
        look = ("[" + ", ".join([
            "getComputedStyle(document.documentElement).backgroundColor", found("a link") + ".color", style("input[type=range]") + ".accentColor",
            style("input[type=text]") + ".caretColor", style(".segments label") + ".backgroundColor",
            "[...document.querySelector('canvas').getContext('2d').getImageData(20, 20, 1, 1).data].slice(0, 3).join()"]) + "]")
        light, dark = "rgb(180, 67, 14)", "rgb(255, 157, 92)"
        browser.prefer(prefers_color_scheme="light")
        self.shows(browser, look, ["rgb(255, 248, 240)", light, light, light, light, "180,67,14"])
        title, size, plain = browser.ask(f"[{found('Title')}.fontFamily, {found('Title')}.fontSize, {found('plain')}.fontFamily]")
        # Firefox writes a name of plain words without quotes.
        self.assertIn(title, ('"Warm Serif", system-ui, sans-serif', "Warm Serif, system-ui, sans-serif"))
        self.assertEqual((size, plain), ("34px", '"Warm \\"Sans\\"", system-ui, sans-serif'))
        browser.prefer(prefers_color_scheme="dark")
        self.shows(browser, look, ["rgb(32, 24, 16)", dark, dark, dark, dark, "255,157,92"])
        browser.prefer(prefers_color_scheme="dark", forced_colors="active")
        system = browser.ask("(() => { const probe = document.body.appendChild(document.createElement('i')); probe.style.color = 'Highlight'; "
                            "const color = getComputedStyle(probe).color; probe.remove(); return color; })()")
        # Firefox says `auto` for its own.
        accent = style("input[type=range]") + ".accentColor"
        self.shows(browser, f"['auto', {system!r}].includes({accent})", True)
        browser.prefer(prefers_color_scheme="light")
        self.press(browser, "Other Look")
        self.shows(browser, f"{found('Title')}.fontFamily.includes('Warm')", False)
        self.assertNotIn(light, browser.ask(look))
        self.assertEqual(browser.errors, [])

    def test_every_text_can_be_read(self):
        """In light, in dark, with more contrast and in the colors that a person has forced, with the page's own look and with two of an app."""
        browser = self.window("Read", READ, "Library.Image")
        browser.resize(1000, 700, 2.0)
        self.press(browser, "Choose")
        self.assertEqual(browser.ask(CUT), [])
        hard = []
        for look in range(3):
            self.says(browser, f"Look {look}")
            for least, features in ((4.5, {"prefers_color_scheme": "light"}), (4.5, {"prefers_color_scheme": "dark"}),
                                    (7.0, {"prefers_color_scheme": "light", "prefers_contrast": "more"}), (7.0, {"prefers_color_scheme": "dark", "prefers_contrast": "more"}),
                                    (7.0, {"prefers_color_scheme": "light", "forced_colors": "active"}), (7.0, {"prefers_color_scheme": "dark", "forced_colors": "active"})):
                browser.prefer(**features)
                # What is chosen or a link has the person's own pair of colors then, however well that can be read.
                own = dict(zip(("First Kind", "A link"), browser.ask(PAIRS))) if "forced_colors" in features else {}
                for asks in (False, True):
                    if asks:
                        self.press(browser, "Ask")
                        self.shows(browser, "document.querySelector('dialog').open", True)
                    browser.wait(0.3)
                    found = browser.contrasts()
                    self.assertTrue({"Really?", "Yes"} <= set(found) if asks else {"A title", "Row 2", "beside 2", "Heading", "Second Kind", "Remove"} <= set(found), found)
                    if look == 0 or "prefers_contrast" in features:
                        found.pop("A link", None)  # the accent color is the person's own, unless the app has one
                    hard += [f"look {look}, {' '.join(features.values())}: '{text}' {contrast:.1f}" for text, contrast in found.items()
                             if contrast < min(least, own.get(text, 21) - 0.1) and (not asks or text in ("Really?", "Yes"))]
                self.press(browser, "Yes")
                self.shows(browser, "document.querySelector('dialog').open", False)
            self.press(browser, "Next Look")
        self.assertEqual(hard, [], "\n".join(hard))
        self.assertEqual(browser.errors, [])

    def test_a_list_that_scrolls_makes_nothing_but_the_answers_of_the_browser(self):
        browser = self.window("Counted", COUNTED, "Library.Testing")
        for _ in range(3):
            self.press(browser, "Ten Times More")
        self.says(browser, "of 100000 are")
        browser.ask("""window.measured = 0;
            const measure = CanvasRenderingContext2D.prototype.measureText;
            CanvasRenderingContext2D.prototype.measureText = function (text) { measured += 1; return measure.call(this, text); };
            window.scrollAlong = (step) => new Promise((done) => {
                const list = document.querySelector('.scroll'), count = [...document.querySelectorAll('button')].find((one) => one.innerText == 'Count');
                const seen = []; let frame = 0;
                const next = () => {
                    if (frame == 50 || frame == 60 || frame == 61 || frame == 162) { count.click(); seen.push(measured); }
                    if (frame++ == 170) { done(seen); return; }
                    list.scrollTop += step;
                    requestAnimationFrame(next);
                };
                requestAnimationFrame(next);
            })""")
        # The wheel, a fling and the bar. The first frames after a rest make new elements, so that a screen reader finds new rows.
        for step, rows in ((24, 100), (240, 1000), (5000, 2000)):
            before = len(browser.lines)
            asked = browser.ask(f"scrollAlong({step})")
            for _ in range(200):
                if len(browser.lines) >= before + 4:
                    break
                browser.wait(0.05)
            made = [int(line) for line in browser.lines[before:]]
            self.assertEqual(len(made), 4, browser.told())
            # The last two stretches have the same but for a hundred frames.
            answers = (asked[3] - asked[2]) - (asked[2] - asked[1])
            self.assertGreaterEqual(answers, 2 * rows - 80, step)
            self.assertEqual((made[3] - made[2]) - (made[2] - made[1]), answers, step)
        self.assertEqual(browser.errors, [])

    def test_a_row_is_another_thing_for_a_screen_reader_when_it_shows_another_item(self):
        browser = self.window("Items", ROWS)
        top = lambda row: browser.ask(f"document.querySelector('.scroll').scrollTop = {row * 24}")
        self.shows(browser, "document.querySelector('[role=option]')?.ariaPosInSet", "1")
        first = self.options(browser)
        self.assertEqual([name.split()[1] for name, _ in first], [str(at) for at in range(len(first))])
        top(10)
        self.shows(browser, "[...document.querySelectorAll('[role=option]')].some((each) => each.innerText.startsWith('Row 30'))", True)
        browser.wait(0.3)
        later = self.options(browser)
        numbers = [int(name.split()[1]) for name, _ in later]
        self.assertEqual(numbers, sorted(numbers))
        before = dict(first)
        same = {name for name, thing in later if name in before}
        self.assertGreater(len(same), 5)
        self.assertEqual({name for name, thing in later if thing == before.get(name)}, same)
        self.assertFalse({thing for name, thing in later if name not in same} & set(before.values()))
        top(0)
        self.shows(browser, "[...document.querySelectorAll('[role=option]')].some((each) => each.innerText.startsWith('Row 0'))", True)
        browser.wait(0.3)
        back = self.options(browser)
        self.assertEqual([name for name, _ in back], [name for name, _ in first])
        self.assertFalse({thing for name, thing in back if name not in same} & {thing for _, thing in first + later})
        self.assertEqual(browser.errors, [])

    def test_what_a_person_does_with_keys_a_mouse_a_finger_and_a_pen(self):
        browser = self.window("Kinds", KINDS, "Library.System")
        browser.take_keys()
        browser.ask("window.dispatchEvent(new Event('focus')); 1")
        self.says(browser, "active: true")
        browser.ask("document.hasFocus = () => false; window.dispatchEvent(new Event('blur')); 1")
        self.says(browser, "active: false")
        browser.ask("delete document.hasFocus; window.dispatchEvent(new Event('focus')); 1")
        self.says(browser, "active: true")
        browser.click(*browser.center("#n0 input"))
        browser.type("Zoé")
        browser.compose("にほ")
        browser.wait(0.3)
        self.assertIn("name: Zoé", self.text())
        self.assertNotIn("にほ", self.text())
        browser.commit("日本")
        self.says(browser, "name: Zoé日本")
        # The keyboards of Android mark each word until it's done, so there the app gets it at once.
        browser.reload_as("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/140.0.0.0 Mobile Safari/537.36")
        browser.wait(0.5)
        browser.wait_for("document.querySelectorAll('#n0 button').length > 0", 120)
        browser.click(*browser.center("#n0 input"))
        for word in ("Z", "Zo", "Zoé"):
            browser.compose(word)
            self.shows(browser, "document.querySelector('#n0 label').innerText.endsWith(" + repr(f"name: {word}") + ")", True)
        self.press(browser, "Say Hello", "touch")
        self.says(browser, "said: hello")

        self.press(browser, "Wipe")
        self.says(browser, "said: wiped")
        color = "getComputedStyle([...document.querySelectorAll('button')].find((each) => each.innerText.startsWith({!r}))).color"
        self.assertNotEqual(browser.ask(color.format("Wipe")), browser.ask(color.format("Ask")))

        self.press(browser, "Ask", "pen")
        self.shows(browser, "document.querySelector('dialog').matches(':modal')", True)
        self.press(browser, "Yes")
        self.says(browser, "said: yes")
        self.shows(browser, "document.querySelector('dialog').open", False)
        browser.key("h", "KeyH", 72, modifiers=2)
        self.says(browser, "said: hello")

        x, y = browser.ask("(() => { const place = [...document.querySelectorAll('#n0 label')].find((each) => each.innerText.startsWith('Here')).getBoundingClientRect(); "
                          "return [place.x + 20, place.y + place.height / 2]; })()")
        # The right button elsewhere moves the menu. A press beside it, Escape, and going to another window close it. The keys go back to
        # where they were.
        browser.ask("document.querySelector('#n0 input').focus()")
        for closes in (lambda: browser.click(x + 700, y), lambda: browser.key("Escape", number=27),
                       lambda: browser.ask("window.dispatchEvent(new Event('blur')); 1")):
            for place in (x, x + 300):
                browser.click(place, y, button="right")
                self.shows(browser, "[...document.querySelectorAll('.menu')].map((each) => [Math.round(each.getBoundingClientRect().x), "
                                    "each.contains(document.activeElement)])", [[round(place), True]])
            closes()
            self.shows(browser, "[document.querySelectorAll('.menu').length, document.activeElement.localName]", [0, "input"])
        browser.click(x, y, button="right")
        browser.wait_for("document.querySelectorAll('.menu button').length === 4")
        self.assertEqual(browser.ask("[...document.querySelectorAll('.menu button')].map((each) => each.disabled)"), [False, False, True, False])
        # The browser keeps Ctrl+N for itself, so nothing here says that it does something in the app.
        self.assertEqual(browser.ask("[...document.querySelectorAll('.menu button')].map((each) => each.querySelector('kbd')?.innerText ?? '')"), ["Ctrl+H", "", "", ""])
        self.assertNotEqual(*browser.ask("[...document.querySelectorAll('.menu button')].slice(2).map((each) => { each.disabled = false; return getComputedStyle(each).color; })"))
        browser.key("ArrowDown", number=40)
        browser.key("Enter", number=13, text="\r")
        self.says(browser, "said: copied")
        self.shows(browser, "document.querySelectorAll('.menu').length", 0)
        # A press that ends on another row chooses that one, and so does the press that has opened the menu.
        browser.click(x, y, button="right")
        browser.wait_for("document.querySelectorAll('.menu button').length === 4")
        first, second, _, last = browser.ask("[...document.querySelectorAll('.menu button')].map((each) => { const place = each.getBoundingClientRect(); "
                                             "return [place.x + place.width / 2, place.y + place.height / 2]; })")
        browser.drag(*second, *first)
        self.says(browser, "said: hello")
        self.shows(browser, "document.querySelectorAll('.menu').length", 0)
        browser.drag(x, y, *last, button="right")
        self.says(browser, "said: wiped")
        self.shows(browser, "document.querySelectorAll('.menu').length", 0)

        # A text that does nothing with a press can be selected, until the next press elsewhere. One with a menu can't.
        left, middle = browser.ask("(() => { const place = document.querySelector('#n0 label').getBoundingClientRect(); return [place.x + 2, place.y + place.height / 2]; })()")
        browser.drag(left, middle, left + 60, middle)
        self.assertIn(browser.ask("getSelection().toString()") or "nothing", self.text())
        self.assertNotEqual(browser.ask("document.activeElement.localName"), "input")
        browser.click(x + 700, y)
        self.shows(browser, "getSelection().toString()", "")
        browser.drag(x, y, x + 60, y)
        self.assertEqual(browser.ask("getSelection().toString()"), "")

        file = self.folder / "Small.txt"
        file.write_bytes(b"small")
        browser.with_chooser(lambda: self.press(browser, "Open File"), file)
        self.says(browser, "said: read Small.txt")
        self.assertEqual(browser.lines, ["can't wait", "5 bytes"])  # what handles a click can never wait
        browser.with_chooser(lambda: self.press(browser, "Open File"), None)
        self.says(browser, "said: canceled")
        self.press(browser, "One More")
        for _ in range(100):
            tabs = browser.pages()
            if len(tabs) == 2 and tabs[0] == tabs[1]:
                break
            browser.wait(0.05)
        self.assertEqual(tabs, [browser.ask("location.href")] * 2)
        self.assertEqual(browser.errors, [])

        # A call of the browser that fails is told, and the program goes on. Behind the new tab this one would have no frames.
        browser.show()
        browser.ask("HTMLDialogElement.prototype.showModal = () => { throw new Error('refused here'); }; 1")
        self.press(browser, "Ask")
        browser.wait(0.5)
        self.assertIn("refused here", " ".join(browser.errors))
        browser.key("Escape", number=27)  # a command behind a dialog has no keys
        browser.wait(0.5)
        browser.key("h", "KeyH", 72, modifiers=2)
        self.says(browser, "said: hello")

    def lines_with(self, browser: web_chrome.Browser, count: int) -> list[str]:
        browser.wait_lines(count)
        lines = list(browser.lines)
        browser.lines.clear()
        return lines

    def test_a_question_and_the_keys_that_answer_it(self):
        """tests/packages/UI/WebQuestionsTest.btrc presses its buttons."""
        browser = self.window("Lied", ASKS)
        asks = "document.querySelector('dialog.question:modal h2')?.textContent ?? ''"
        self.press(browser, "Fragen")
        self.shows(browser, asks, "Änderungen sichern?")
        self.assertIn(("alertdialog", "Änderungen sichern?"), self.read_out(browser))
        browser.key("Enter", "Enter", 13, "\r")
        self.says(browser, "said: answer 2")
        self.shows(browser, asks, "")
        # A field has the keys again after a question that a key has asked.
        browser.click(*browser.middle("document.querySelector('#n0 input')", "the field"))
        browser.key("j", "KeyJ", 74, modifiers=2)
        self.shows(browser, asks, "Änderungen sichern?")
        browser.key("Escape", number=27)
        self.says(browser, "said: answer 1")
        self.shows(browser, "document.activeElement === document.querySelector('#n0 input')", True)
        # Return destroys nothing, and neither does the key that is still down from before.
        self.press(browser, "Alles leeren")
        self.shows(browser, asks, "Alles leeren?")
        self.assertFalse(browser.ask("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true }))"))
        self.shows(browser, asks, "Alles leeren?")
        browser.key("Enter", "Enter", 13, "\r")
        self.shows(browser, asks, "")
        self.says(browser, "said: answer 1")
        # A question that nobody can leave stays, also after the second Escape, with which Chrome closes any other dialog.
        self.press(browser, "Welche")
        for _ in range(3):
            browser.key("Escape", number=27)
            browser.wait(0.2)
        self.shows(browser, asks, "Welche Spur?")
        self.press(browser, "Erste")
        self.says(browser, "said: track 0")
        browser.be_phone(390, 700, 2)
        browser.wait_for("(() => { const bar = document.querySelector('header.title').getBoundingClientRect(), "
                         "button = document.querySelector('#n0 button').getBoundingClientRect(); "
                         "return bar.height > 0 && button.top >= bar.bottom && button.height >= 40; })()")
        self.press(browser, "Fragen", "touch")
        self.shows(browser, asks, "Änderungen sichern?")
        self.assertEqual(browser.ask("[...document.querySelectorAll('.answers button')].sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)"
                                    ".map((each) => each.textContent)"), ["Sichern", "Abbrechen", "Nicht sichern"])
        self.press(browser, "Nicht sichern", "touch")
        self.says(browser, "said: answer 0")
        self.assertEqual(browser.errors, [])

    def test_a_browser_that_cannot_suspend_a_job_runs_it_to_its_end_first(self):
        browser = self.window("Work", WORK, script=PICTURES + CANNOT_SUSPEND)
        browser.ask("pictures.length = 0")
        self.press(browser, "Work")
        self.assertEqual(self.lines_with(browser, 2), ["the job begins", "the job is done"], browser.told())
        browser.wait_for("Math.max(...pictures) > 900")
        self.press(browser, "Work")
        self.assertEqual(self.lines_with(browser, 2), ["the job begins", "the job is done"], browser.told())
        self.assertEqual(browser.errors, [])

    def test_a_person_who_wants_less_motion_sees_the_end_at_once(self):
        browser = self.window("Work", WORK)
        browser.prefer(prefers_reduced_motion="reduce")
        browser.wait(0.5)
        browser.ask("(() => { const moving = [...document.querySelectorAll('label')].find((each) => each.textContent == 'It moves'); window.tops = new Set(); "
                    "const look = () => { tops.add(moving.getBoundingClientRect().top); requestAnimationFrame(look); }; look(); })()")
        self.press(browser, "More")
        browser.wait(1)
        first, last = browser.ask("[...tops]")
        self.assertLess(last, first - 100)
        self.assertEqual(browser.errors, [])

    def test_web_craft_controls_glass_announcements_and_cursors(self):
        """Verifies native Web form inputs, circular icon buttons, frosted glass + reduced transparency,
        dialog aria-modal + backdrop dismissal, Notice live status, UI.announce, and CSS cursors."""
        craft = """import Library.Commands.{Command, Commands};
import Library.Core.Reactive.State;
import Library.Core.Time.DateTime;
import Library.Image.Color;
import Library.UI.{IconCatalog, MaterialCatalog};
import Library.UI.Input.Cursor;
import Library.UI.View.{UI, View, Window};

void main() {
	State<f64> qty = State(12.0);
	State<DateTime> day = State(DateTime(2026, 12, 27));
	State<Color> tint = State(Color.hex(0x3366CCFF));
	State<bool> isOpen = State(false);
	State<i64> clicks = State(0);
	UI.run((commands) => {
		Window win = UI.window("Craft", 640, 420);
		Command back = commands.action("nav.back", "Back", () => { clicks.value = clicks.value + 1; });
		Command openDlg = commands.action("dlg.open", "Open", () => { isOpen.value = true; });
		Command tell = commands.action("notice.tell", "Tell", () => {
			win.tells("Saved changes");
			UI.announce("Saved changes");
		});
		View card = UI.surface(UI.column([
			UI.label(f"clicks:{clicks.value} qty:{i64(qty.value)} day:{day.value.year}-{day.value.month}-{day.value.day} color:{tint.value.r},{tint.value.g},{tint.value.b} open:{isOpen.value}"),
			UI.row([UI.number(qty, 0.0, 100.0, 1.0), UI.date(day), UI.color(tint)], gap = 8.0),
			UI.row([UI.button(openDlg), UI.button(tell), UI.label("Link").cursor(Cursor.Pointer).id("hot")], gap = 8.0),
		], gap = 10.0).pad(12.0), MaterialKind.HUD).id("glass");
		return [win.toolbar([UI.iconButton(back, IconKind.ChevronLeft)]).body(UI.layers([
			card.pad(16.0),
			UI.dialog(UI.label("Details").size(200.0, 80.0), isOpen),
		]))];
	});
}
"""
        browser = self.window("Craft", craft, "Library.Image")
        # Circular 36x36 icon-only button with SVG glyph and tooltip title.
        icon_info = browser.ask("""(() => {
            const b = document.querySelector('button.n.icon-only');
            const r = b.getBoundingClientRect();
            const cs = getComputedStyle(b);
            return { w: Math.round(r.width), h: Math.round(r.height), radius: cs.borderRadius, title: b.getAttribute('title'), hasSvg: !!b.querySelector('svg') };
        })()""")
        self.assertEqual(icon_info["w"], 36)
        self.assertEqual(icon_info["h"], 36)
        self.assertEqual(icon_info["radius"], "9999px")
        self.assertEqual(icon_info["title"], "Back")
        self.assertTrue(icon_info["hasSvg"])
        browser.click(*browser.middle("document.querySelector('button.n.icon-only')", "icon button"))
        self.says(browser, "clicks:1 ")

        # Native number, date, and color inputs sync and emit changes.
        self.assertEqual(browser.ask("document.querySelector('input[type=number]').value"), "12")
        self.assertEqual(browser.ask("document.querySelector('input[type=date]').value"), "2026-12-27")
        self.assertEqual(browser.ask("document.querySelector('input[type=color]').value"), "#3366cc")
        browser.ask("""(() => {
            const c = document.querySelector('input[type=color]');
            c.value = '#ff0000';
            c.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        self.says(browser, "color:255,0,0")

        # Frosted glass uses backdrop-filter blur + saturate and disables it under prefers-reduced-transparency.
        self.assertIn("blur(", browser.ask("getComputedStyle(document.querySelector('[data-material]')).backdropFilter"))
        browser.prefer(prefers_reduced_transparency="reduce")
        browser.wait(0.2)
        self.assertEqual(browser.ask("getComputedStyle(document.querySelector('[data-material]')).backdropFilter"), "none")
        browser.prefer(prefers_reduced_transparency="no-preference")

        # CSS cursor mapping on views with explicit Cursor.
        self.assertEqual(browser.ask("getComputedStyle([...document.querySelectorAll('.label')].find((e) => e.textContent === 'Link')).cursor"), "pointer")

        # Dialog has role="dialog" aria-modal="true" and closes on Escape.
        self.press(browser, "Open")
        self.says(browser, "open:true")
        self.assertEqual(browser.ask("document.querySelector('dialog.n').getAttribute('aria-modal')"), "true")
        browser.key("Escape", number=27)
        self.says(browser, "open:false")

        # Notice has role="status" aria-live="polite" and UI.announce writes to .sr-only live region.
        self.press(browser, "Tell")
        self.shows(browser, "!!document.querySelector('.notice[role=status][aria-live=polite]')", True)
        self.shows(browser, "document.querySelector('.sr-only[aria-live=polite]').textContent", "Saved changes")
        self.assertEqual(browser.errors, [])


if __name__ == "__main__":
    unittest.main()
