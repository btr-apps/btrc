"""The rows that views of a filter get, compared after every step with those of a plain loop.

What the clock and the other threads decide comes from a seed here: when the time of a frame is over, in which order the threads
look at their parts, when the main thread hears of it, and which view asks first. So a wrong row comes back with its seed.

The seeds are the numbers from 1 on. Each is a program run of its own with 80 filters, which needs some seconds. BTRC_FILTER_SEEDS="87" runs
that one alone, and after a change to the filter BTRC_FILTER_SEEDS="$(seq -s ' ' 200)" is worth its time: 8 seeds were right when 2 of 200
weren't."""

import os
import re
import shutil
import subprocess

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_stdlib_ui
from btrc import manifest

SEEDS = [int(seed) for seed in os.environ.get("BTRC_FILTER_SEEDS", "1 2 3 4 5 6 7 8").split()]

# Goes to the end of FilteredRows.btrc.
STEPS = """
/// Decides by a seed what the clock and other threads decide in a program.
public class Steps {
	private static Steps all = Steps();
	public static Steps one() { return Steps.all; }
	public u64 state = 1;
	/// The longest time that passes between two looks at the clock, but for one in sixteen, which can be 2 ms later.
	public i64 longest = 150000;
	/// What happens between two frames, in any order.
	public Vector<@ui Function<void()>> later = [];
	public Vector<string> wrong = [];
	/// How often the clock was asked at each place, and how often the rows were compared.
	public Vector<i64> looks = [];
	public i64 compared = 0;
	private i64 time = 1000000000;
	/// The state that the program's filter reads.
	private i64 filterState = 0;

	public Steps() {}

	/// Called right before the program makes the state that its filter reads.
	public void beforeFilterState() { self.filterState = Writes.newState() + 1; }

	/// Now and then something else writes a state of its own, whose number ends like that of the filter's state, or more states than anybody
	/// remembers.
	public void writeOthers() {
		i64 kind = self.next(8);
		if (kind == 0) { Writes.add(self.filterState + WRITE_PLACES * (1 + self.next(8))); }
		for (i64 i = 1; i <= 5000 && kind == 1; i += 1) { Writes.add(self.filterState + i); }
	}

	/// A number from 0 up to `end`.
	public i64 next(i64 end) {
		self.state ^= self.state << 13;
		self.state ^= self.state >> 7;
		self.state ^= self.state << 17;
		return i64((self.state >> 11) % u64(end));
	}

	public i64 now(i64 place) {
		while (self.looks.length <= place) { self.looks.push(0); }
		self.looks[place] += 1;
		self.time += self.next(self.next(16) == 0 ? 2000000 : self.longest);
		return self.time;
	}

	/// What comes between two frames. Now and then the views ask again in the same one.
	public void endFrame() {
		self.writeOthers();
		self.time += self.next(8) == 0 ? 0 : 16000000;
		for (i64 i = self.next(self.next(4) == 0 ? 200 : 12); i > 0 && !self.later.isEmpty; i -= 1) {
			i64 at = self.next(self.later.length);
			@ui Function<void()> event = self.later[at];
			self.later.removeAt(at);
			event();
		}
	}
}

class LaterFrame {
	bool isBusy = false;
	private Steps steps;

	LaterFrame(Steps steps) { self.steps = steps; }

	void run(Function<bool()> _work, @ui Function<void(bool)> done) {
		self.isBusy = true;
		self.steps.writeOthers();
		self.steps.later.push(() => {
			self.isBusy = false;
			done(true);
		});
	}
}

/// Threads that look at a part whenever the seed says so.
class StepThreads<T> implements IFilterThreads<T> {
	private @ui Function<void()> hear;
	private Steps steps;
	private i64 generation = 0;

	StepThreads(Steps steps, @ui Function<void()> hear) {
		self.steps = steps;
		self.hear = hear;
	}

	public FilterWave<T> start(ItemSource<T> items, @ui @send Function<bool(T)> isShown, i64 from, i64 end, i64 above, i64 below, i64 changeCount) {
		FilterWave<T> wave = FilterWave<T>(items, isShown, from, end, above, below, changeCount);
		i64 generation = self.generation;
		for (i64 i = 0; i < wave.partsBelow + wave.partsAbove; i += 1) {
			const i64 number = i;
			self.steps.later.push(() => {
				if (generation == self.generation && wave.lookAt(number) && wave.hasToTell()) {
					self.steps.later.push(self.hear);
				}
			});
		}
		return wave;
	}

	public void stop() { self.generation += 1; }
}
"""

# Goes into FilteredRows itself.
COMPARE = """
	/// Compares the rows of all items that were looked at with what the filter says of each.
	private void compare(string after) {
		FilterTest<T>? test = self.test;
		if (test == null) { return; }
		for place in self.places {
			i64 from = self.items.find(place.first);
			i64 end = self.items.find(place.last) + 1;
			if (from < 0 || end <= 0) { continue; }
			self.steps.compared += 1;
			i64 row = self.rowsBefore(from);
			for (i64 at = from; at < end; at += 1) {
				Handle<T> key = self.items.at(at);
				bool isRow = row < self.rows.length && self.rows.at(row) == key;
				if (isRow != test.onMain(self.items.valueOf(key))) {
					self.steps.wrong.push(f"after {after}, item {at} of {from} to {end} {isRow ? "is a row" : "is no row"}");
					return;
				}
				row += isRow ? 1 : 0;
			}
			if (row != self.rowsBefore(end)) { self.steps.wrong.push(f"after {after}, a row between {from} and {end} is none of these items"); }
		}
	}

	/// Also, the filter goes on around a view that lacks rows, and not around one that has them.
	void compareShown(FilterPlace<T> shown) {
		self.compare("showing");
		if (self.isPassing && !(shown === self.lead) && !self.hasFilled(shown) && self.hasFilled(self.lead)) {
			self.steps.wrong.push("the filter goes on around another view");
		}
	}
"""

PROGRAM = """
import Library.Core.Collections.Handle;
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, FilteredRows, Selection, State, StateList, ViewPlace};

const i64 ROOM = 40;

/// Shows rows as UI.items does.
class View {
	public Vector<Handle<i64>> keys = [];
	public const ViewPlace place;
	private State<i64> scrolls = State(0);
	private bool hasScrolled;
	/// Whether it's the first one of a new filter and starts at another row than the first.
	private bool isNew;
	/// Whether the view was at the first of all rows, and whether it could know that.
	private bool isAtStart;
	private bool isSure = true;
	/// The item after the first row that the list still has, if that row goes now. A new filter can have it, and the views can know that
	/// before the row goes.
	private Handle<i64> follower = Handle<i64>();
	private i64 lastParts = 1;

	public View(i64 first) {
		self.place = ViewPlace(first, ROOM);
		self.hasScrolled = first > 0;
		self.isNew = first > 0;
		self.isAtStart = first == 0;
	}

	public void scrollTo(i64 first) {
		self.place.first = first;
		self.hasScrolled = true;
		self.scrolls.value += 1;
	}

	/// Called before some items of the list go.
	public void beforeRemoval(StateList<i64> list, Selection some) {
		i64 at = self.keys.isEmpty ? list.length : list.placeOf(self.keys[0]);
		while (at < list.length && some.has(list.keyAt(at))) { at += 1; }
		self.follower = at < list.length ? list.keyAt(at) : Handle<i64>();
	}

	/// The place of the first item from `from` on that the filter picks, or the length.
	private i64 nextRow(StateList<i64> list, i64 parts, i64 from) {
		i64 at = from;
		while (at < list.length && list[at] % parts != 0) { at += 1; }
		return at;
	}

	/// Returns what is wrong with the rows that it shows.
	public string show(StateList<i64> list, Filtered<i64> all, i64 parts) {
		i64 _scrolls = self.scrolls.value;
		// The first row stays, also when it's moved. If it's gone, the view starts at the next one that is left, once that is found.
		i64 top = -1;
		for (i64 i = 0; i < self.keys.length && top < 0; i += 1) { top = list.placeOf(self.keys[i]); }
		i64 asked = self.place.first;
		IItems<i64> items = all.soFar(self.place);
		i64 first = self.place.first;
		i64 length = items.length;
		bool isFilled = self.isFull(items);
		string wrong = "";
		if (!self.hasScrolled && !self.isAtStart && top >= 0) {
			i64 next = self.nextRow(list, parts, top);
			i64 got = first < length ? list.placeOf(items.keyAt(first)) : -1;
			bool isRight = next == list.length ? first == length : (got == next || first == length && next != top && !isFilled);
			if (!isRight && parts != self.lastParts && !self.follower.isNone) { isRight = got == self.nextRow(list, parts, list.placeOf(self.follower)); }
			if (!isRight) { wrong = f"the first row was at {top}, the next one is at {next}, and the view got {got}"; }
		} else if (!self.hasScrolled && self.isAtStart && self.isSure && first != 0) {
			wrong = "the view doesn't stay at the start";
		} else if (self.isNew && first != Math.clamp(length - 1, 0, asked)) {
			wrong = "the first view of a filter has another row";
		}
		self.isNew = false;
		self.follower = Handle<i64>();
		self.lastParts = parts;
		self.place.first = Math.clamp(first, 0, Math.max(0, length - ROOM));
		self.keys.clear();
		for (i64 i = self.place.first; i < Math.min(length, self.place.first + ROOM); i += 1) { self.keys.push(items.keyAt(i)); }
		wrong = wrong == "" ? self.wrongRows(list, parts) : wrong;
		self.isAtStart = self.keys.isEmpty ? self.isAtStart : self.place.first == 0 && self.nextRow(list, parts, 0) == list.placeOf(self.keys[0]);
		self.isSure = !all.isRunning;
		self.hasScrolled = false;
		string what = f"{wrong}, asked for {asked}, got {first} of {length}";
		return wrong == "" ? "" : what;
	}

	private bool isFull(IItems<i64> items) {
		IFilteredItems<i64>? rows = items as IFilteredItems<i64>?;
		return rows != null && rows.isFilled;
	}

	/// Whether a row isn't of the filter, or one is missing between two of them.
	private string wrongRows(StateList<i64> list, i64 parts) {
		i64 before = -1;
		for key in self.keys {
			i64 place = list.placeOf(key);
			if (place <= before) { return f"{place} is behind {before}"; }
			if (list[place] % parts != 0) { return f"{place} isn't of the filter"; }
			if (before >= 0 && self.nextRow(list, parts, before + 1) != place) { return f"a row is missing between {before} and {place}"; }
			before = place;
		}
		return "";
	}
}

/// Changes the list once, at or beside what the view shows.
string change(Steps steps, StateList<i64> list, View view, Vector<View> views) {
	Selection some = Selection();
	i64 kind = steps.next(5);
	for (i64 i = steps.next(3); i >= 0; i -= 1) { some.add(view.keys[Math.min(kind == 3 ? i : steps.next(ROOM), view.keys.length - 1)]); }
	i64 place = steps.next(list.length + 1);
	if (kind == 0) { list.move(some, place); return f"move to {place}"; }
	if (kind == 1) { list.insert(Math.max(0, list.placeOf(view.keys[0])), 0); return "insert"; }
	if (kind == 2) { list.change(some, (each) => each + 1); return "change"; }
	for each in views { each.beforeRemoval(list, some); }
	list.remove(some);
	return f"remove {some.length}";
}

void main() {
	i64 seed = Runtime.arg(1).parseI64() || 1;
	bool isLoud = Runtime.args().length > 2;
	Steps steps = Steps.one();
	steps.state = u64(seed) * 0x9E3779B97F4A7C15 + 1;
	StateList<i64> list = StateList<i64>();
	Vector<i64> many = [];
	for (i64 i = 0; i < ROWS; i += 1) { many.push(steps.next(1000000)); }
	list.addAll(many);
	steps.beforeFilterState();
	State<i64> parts = State(1);
	Filtered<i64> plain = list.filtered((each) => each % parts.value == 0);
	Filtered<i64> threads = list.filteredBy(() => {
		i64 now = parts.value;
		return (each) => each % now == 0;
	});
	Vector<i64> filters = [2, 3, 1, 500, 7, 100, 1, 999983, 3, 2000, 1000001, 2, 1];
	i64 partial = 0;
	for shown in [plain, threads] {
		Vector<View> views = [View(steps.next(ROWS)), View(0), View(0)];
		Vector<Bindings> bindings = [];
		for each in views {
			const View view = each;
			Bindings own = Bindings();
			own.add(() => {
				string what = view.show(list, shown, parts.value);
				if (what != "") { steps.wrong.push(what); }
			});
			bindings.push(own);
		}
		for (i64 turn = 0; turn < 40 && steps.wrong.isEmpty; turn += 1) {
			parts.value = filters[steps.next(filters.length)];
			steps.writeOthers();
			steps.longest = [20000, 150000, 1000000][steps.next(3)];
			i64 settled = 0;
			for (i64 frame = 0; settled < 2 && steps.wrong.isEmpty; frame += 1) {
				if (frame > 3000) { steps.wrong.push("this never ends"); }
				string did = "";
				if (frame < 20 && steps.next(6) == 0) {
					i64 number = steps.next(views.length);
					View view = views[number];
					i64 length = shown.soFar(view.place).length;
					i64 kind = steps.next(5);
					view.scrollTo(kind == 0 ? 0 : (kind == 1 ? length : steps.next(length + 1)));
					did = f"scroll {number} to {view.place.first}";
				}
				// Also when a view has just asked for the rows of a new filter.
				if (frame < 20 && steps.next(6) == 0) {
					i64 number = steps.next(views.length);
					if (!views[number].keys.isEmpty) { did = f"{did} {number}: {change(steps, list, views[number], views)}"; }
				}
				i64 first = steps.next(views.length);
				i64 ran = 0;
				string firsts = "";
				for (i64 i = 0; i < views.length; i += 1) {
					i64 number = (first + i) % views.length;
					ran += bindings[number].runChanged();
					firsts = f"{firsts} {number}:{views[number].place.first}";
					if (!steps.wrong.isEmpty) { break; }
				}
				if (isLoud || !steps.wrong.isEmpty) { Console.print(f"turn {turn}, frame {frame}, filter {parts.value}, {did},{firsts}"); }
				partial += shown.isRunning ? 1 : 0;
				settled = shown.isRunning || ran > 0 ? 0 : settled + 1;
				steps.endFrame();
			}
			// Asking whether the filter runs can bring it to its end. The views hear of that, so it's settled once none of them asks again.
			for view in views {
				if (steps.wrong.isEmpty && view.keys.length != Math.min(shown.length, ROOM)) { steps.wrong.push(f"in the end it shows {view.keys.length} of {shown.length}"); }
			}
		}
	}
	for each in steps.wrong { Console.print(each); }
	i64 least = steps.compared;
	for (i64 i = 1; i < steps.looks.length; i += 1) { least = Math.min(least, steps.looks[i]); }
	Console.print(f"{steps.wrong.length} wrong, partial {partial > 50}, compared {steps.compared > 1000}, {steps.looks.length - 1} places of the clock {least > 0}");
}
"""


# What the copy of Core has in place of its own code, by file.
CHANGES = {
    "FilteredRows.btrc": [
        ("const i64 FIRST_WAVE = 131072;", "const i64 FIRST_WAVE = 2048;"),
        ("Background<bool>(false, JobPriority.Visible)", "LaterFrame(self.steps)"),
        ("Background<bool>", "LaterFrame"),
        ("Reactive.{Background, ", "Reactive.{"),
        ("import Library.Core.Time.Clock;\n", "import Library.Core.String;\n"),
        ("	private ChangeRecord changes;\n", "	private ChangeRecord changes;\n	private const Steps steps = Steps.one();\n"),
        ("			seen += step;\n", '			self.compare("a pass");\n			seen += step;\n'),
        ("		self.takenAbove = isBelow ? self.takenAbove : end;\n",
         '		self.takenAbove = isBelow ? self.takenAbove : end;\n		self.compare("a part of a thread");\n'),
    ],
    "Filtered.btrc": [
        ("=> FilterThreads<T>(hear)", "=> StepThreads<T>(steps, hear)"),
        ("		return Filtered<T>(FilteredRows<T>(items, () => {\n",
         "		Steps steps = Steps.one();\n		return Filtered<T>(FilteredRows<T>(items, () => {\n"),
        ("		self.rows.show(shown.place, place);\n", "		self.rows.show(shown.place, place);\n		self.rows.compareShown(shown.place);\n"),
    ],
}


def with_steps(core: Path) -> int:
    """Puts the seed in place of the clock and the threads in a copy of Core. Returns how many places ask the clock."""
    places = iter(range(1, 1000))
    for name, changes in CHANGES.items():
        file = core / "Reactive" / name
        text = re.sub(r"Clock\.monotonicNanos\(\)", lambda _: f"self.steps.now({next(places)})", file.read_text())
        for old, new in changes:
            assert old in text, old
            text = text.replace(old, new)
        file.write_text(text.rstrip().removesuffix("}") + COMPARE + "}\n" + STEPS if name == "FilteredRows.btrc" else text)
    return next(places) - 1


class FilterSteps(test_stdlib_ui.UiProgram):
    def test_views_get_the_right_rows_after_every_step(self):
        packages = manifest.stdlib_packages()
        with tempfile.TemporaryDirectory() as raw:
            core = Path(raw) / "Core"
            shutil.copytree(packages["Library.Core"], core, ignore=shutil.ignore_patterns("build"))
            places = with_steps(core)
            with mock.patch.object(manifest, "stdlib_packages", lambda: {**packages, "Library.Core": str(core.resolve())}):
                folder, result = self._build_ui_prog(PROGRAM.replace("ROWS", "6000"))
            with folder:
                self.assertEqual(result.diagnostics, [])
                for seed in SEEDS:
                    with self.subTest(seed=seed):
                        ran = subprocess.run([result.executable, str(seed)], capture_output=True, text=True, timeout=120)
                        self.assertEqual((ran.stdout, ran.stderr),
                                         (f"0 wrong, partial true, compared true, {places} places of the clock true\n", ""))


if __name__ == "__main__":
    unittest.main()
