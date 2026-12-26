"""States that are written, read and looked at in random orders by several windows: a window that has looked shows what the states have, and one
that shows something else has heard of a write. A fault in `Bindings`, in `State` or in the table of who shows what is a window that stays as
it was.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_state_orders.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

ORDERS = """import Library.Core.Collections.Handle;
import Library.Core.Concurrency.WriteWatchers;
import Library.Core.Math.Random;
import Library.Core.Reactive.{Bindings, State, StateList};

const i64 STATES = 10;
const i64 WINDOWS = 4;
const i64 MOST_VIEWS = 7;

/// What the app has: numbers, a number that is in another state's object, sums and a list.
class Model {
	Vector<State<i64>> numbers = [];
	State<State<i64>?> taken = State(null);
	Vector<Computed<i64>> sums = [];
	StateList<i64> list = StateList<i64>();
	i64 listed = 0;
	Handle<i64> first = Handle();

	Model() {
		for (i64 i = 0; i < STATES; i += 1) { self.numbers.push(State(0)); }
		for (i64 i = 0; i < 3; i += 1) {
			State<i64> first = self.numbers[i];
			State<i64> second = self.numbers[i + 3];
			State<i64> flag = self.numbers[i + 5];
			self.sums.push(Computed<i64>(() => flag.value % 2 == 0 ? first.value : first.value * 100 + second.value));
		}
	}

	i64 number(i64 at, bool follows) { return follows ? self.numbers[at].value : self.numbers[at].peek(); }

	/// What a view of this `kind` shows for the states `a`, `b` and `c`.
	string text(i64 kind, i64 a, i64 b, i64 c, bool follows) {
		switch (kind) {
			case 0:
				return f"{self.number(a, follows)}";
			case 1:
				// Other states than the last time.
				return self.number(a, follows) % 2 == 0 ? f"even {self.number(b, follows)}" : f"odd {self.number(c, follows)}";
			case 2:
				State<i64>? taken = follows ? self.taken.value : self.taken.peek();
				return taken == null ? "nothing" : f"taken {follows ? taken.value : taken.peek()}";
			case 3:
				Computed<i64> sum = self.sums[a % 3];
				return f"sum {follows ? sum.value : sum.peek()}";
			default:
				i64 length = follows ? self.list.length : self.listed;
				return f"list {length}";
		}
	}
}

/// A view: it shows a text, it can fail, it can change a state itself, and it can have another view in it for a while.
class Shown {
	const Model model;
	const Bindings bindings;
	const i64 kind;
	const i64 a;
	const i64 b;
	const i64 c;
	const bool isInner;
	/// The state that lets it fail, that says whether the inner view is there, and that it writes, or -1.
	i64 fails = -1;
	i64 opens = -1;
	i64 writes = -1;
	string text = "";
	bool hasFailed = false;
	Shown? inner = null;
	Binding? binding = null;

	Shown(Model model, Bindings bindings, Random random, bool isInner) {
		self.model = model;
		self.bindings = bindings;
		self.kind = random.nextRange(0, 5);
		self.a = random.nextRange(0, STATES);
		self.b = random.nextRange(0, STATES);
		self.c = random.nextRange(0, STATES);
		self.isInner = isInner;
		i64 more = random.nextRange(0, 6);
		if (more == 0 && !isInner) { self.fails = random.nextRange(0, STATES); }
		if (more == 1 && !isInner) { self.opens = random.nextRange(0, STATES); }
		if (more == 2) { self.writes = STATES - 1 - random.nextRange(0, 2); }
	}

	void begin(Random random) {
		Shown? inside = self.opens >= 0 ? Shown(self.model, self.bindings, random, true) : null;
		self.binding = self.bindings.add(() => { self.show(inside, random); });
	}

	private void show(Shown? inside, Random random) {
		self.text = self.model.text(self.kind, self.a, self.b, self.c, true);
		if (self.writes >= 0) {
			State<i64> made = self.model.numbers[self.writes];
			i64 wanted = self.model.number(self.a, true);
			if (made.peek() != wanted) { made.value = wanted; }
		}
		if (inside != null) {
			bool isOpen = self.model.number(self.opens, true) % 3 != 0;
			if (isOpen && self.inner == null) {
				self.inner = inside;
				inside.begin(random);
			} else if (!isOpen && self.inner != null) {
				inside.end();
				self.inner = null;
			}
		}
		self.hasFailed = self.fails >= 0 && self.model.number(self.fails, true) % 4 == 3;
		if (self.hasFailed) { throw StateError("not now"); }
	}

	void end() {
		self.binding?.close();
		self.binding = null;
	}

	/// Whether it shows what the states have now.
	bool isRight { get {
		bool fails = self.fails >= 0 && self.model.number(self.fails, false) % 4 == 3;
		if (self.text != self.model.text(self.kind, self.a, self.b, self.c, false) || fails != self.hasFailed) { return false; }
		if (self.opens >= 0 && (self.model.number(self.opens, false) % 3 != 0) != (self.inner != null)) { return false; }
		Shown? inner = self.inner;
		return inner == null || inner.isRight;
	} }
}

/// A window: it hears of writes, and looks for what has changed when somebody lets it.
class Pane implements IWriteWatcher {
	const Bindings bindings = Bindings();
	Vector<Shown> views = [];
	bool isTold = false;
	bool isWatching = false;

	Pane() {}

	@noThrow public void onStateWritten() { self.isTold = true; }

	void watch() {
		self.isWatching = true;
		self.isTold = true;
		self.bindings.watchWrites(self);
	}

	bool isRight { get {
		for view in self.views { if (!view.isRight) { return false; } }
		return true;
	} }

	void look() {
		self.isTold = false;
		try { self.bindings.settle(8); } catch (IError ignored) {}
		self.isTold = self.isTold || self.bindings.hasChanged;
	}
}

/// Does `steps` things in a random order, and returns what was wrong after which one.
string run(i64 seed, i64 steps) {
	Random random = Random(u64(seed));
	Model model = Model();
	Vector<Pane> panes = [];
	for (i64 i = 0; i < WINDOWS; i += 1) { panes.push(Pane()); }
	for (i64 step = 0; step < steps; step += 1) {
		Pane pane = panes[random.nextRange(0, WINDOWS)];
		i64 what = random.nextRange(0, 20);
		string did = "";
		if (what < 8) {
			State<i64> written = model.numbers[random.nextRange(0, STATES)];
			did = "writes";
			for (i64 i = 0; i <= random.nextRange(0, 3); i += 1) { written.value = random.nextRange(0, 50); }
		} else if (what < 13) {
			did = "looks";
			pane.look();
			if (!pane.isTold && !pane.isRight) { return f"seed {seed}, step {step}: a window that has looked shows something else"; }
		} else if (what == 13) {
			did = "a view more";
			if (pane.views.length < MOST_VIEWS) {
				Shown view = Shown(model, pane.bindings, random, false);
				try {
					view.begin(random);
					pane.views.push(view);
				} catch (IError ignored) {}
			}
		} else if (what == 14) {
			did = "a view less";
			if (!pane.views.isEmpty) {
				Shown view = pane.views.removeAt(random.nextRange(0, pane.views.length));
				view.inner?.end();
				view.end();
			}
		} else if (what == 15) {
			did = "a new object";
			model.taken.value = random.nextRange(0, 3) == 0 ? null : State(random.nextRange(0, 50));
		} else if (what == 16) {
			did = "a write in the object";
			State<i64>? taken = model.taken.peek();
			if (taken != null) { taken.value = random.nextRange(0, 50); }
		} else if (what == 17) {
			did = "a sum is read";
			i64 _sum = model.sums[random.nextRange(0, 3)].peek();
		} else if (what == 18) {
			did = "the list";
			if (random.nextRange(0, 3) == 0 && model.listed > 0) {
				model.list.removeItem(model.first);
				model.listed -= 1;
				if (model.listed > 0) { model.first = model.list.keyAt(0); }
			} else {
				Handle<i64> key = model.list.add(step);
				if (model.listed == 0) { model.first = key; }
				model.listed += 1;
			}
		} else if (!pane.isWatching) {
			did = "watches";
			pane.watch();
		} else if (random.nextRange(0, 6) == 0) {
			did = "another window";
			for (i64 i = 0; i < WINDOWS; i += 1) {
				if (panes[i] === pane) { panes[i] = Pane(); }
			}
			for view in pane.views { view.inner?.end(); view.end(); }
		} else {
			// More writes than are kept in order.
			did = "many writes";
			for (i64 i = 0; i < 1100; i += 1) { State<i64> other = State(0); other.value = i; }
		}
		for each in panes {
			if (each.isWatching && !each.isTold && !each.isRight) { return f"seed {seed}, step {step}, {did}: a window shows something else, and nobody has told it"; }
		}
	}
	for each in panes {
		for (i64 i = 0; i < 20 && (each.isTold || i == 0); i += 1) { each.look(); }
		if (!each.isRight) { return f"seed {seed}: a window shows something else at the end"; }
	}
	return "";
}

void main() {
	i64 wrong = 0;
	for (i64 seed = 1; seed <= SEEDS; seed += 1) {
		string what = run(seed, 400);
		if (what != "" && wrong < 5) {
			Console.print(what);
			wrong += 1;
		}
	}
	Console.print(f"wrong {wrong}");
}
"""


class StateOrders(test_stdlib_ui.UiProgram):
    def test_windows_show_what_the_states_have_after_any_order(self):
        self.assertEqual(self._run_ui_prog(ORDERS.replace("SEEDS", "150")), ["wrong 0"])


if __name__ == "__main__":
    unittest.main()
