"""An app that `UI.run` starts: the display drives its pictures, and it rests when nothing changes. test_gtk.py runs it on GTK, and macOS has
it as `anAppShowsAPictureForEachRefreshAndRests` in tests/packages/UI."""

APP = """import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Reactive.{State, StateList};
import Library.Core.Time.Clock;
import Library.Testing.Measure;
import Library.UI.Items.ItemLayout;
import Library.UI.View.{UI, View, Window};

/// What the bindings of the window have seen.
class Seen {
	i64 pictures = 0;
	i64 counts = 0;
	i64 firstAt = 0;
	i64 lastAt = 0;
	i64 late = 0;
	i64 allocations = 0;
	i64 before = 0;

	Seen() {}

	string count(i64 number) {
		self.counts += 1;
		return f"{number}";
	}

	/// How full the bar is in the picture that is seen at `at`.
	f64 share(i64 at) {
		i64 now = Measure.allocations();
		self.allocations += self.pictures > 10 ? now - self.before : 0;
		self.before = now;
		self.pictures += 1;
		self.firstAt = self.firstAt == 0 ? at : self.firstAt;
		self.late += at < Clock.monotonicNanos() ? 1 : 0;
		self.lastAt = at;
		return f64(at / 10000000 % 100) / 100.0;
	}
}

/// Does the steps one after the other, half a second apart. Another thread sends them, so each has to wake the window.
class Steps {
	private const MainQueue<i64> numbers;

	Steps(i64 count, @ui Function<void(i64)> take) {
		MainQueue<i64> numbers = MainQueue<i64>(take);
		MainSender<i64> sender = numbers.sender;
		self.numbers = numbers;
		VoidTask sending = spawn(() => {
			for (i64 i = 0; i < count; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
	}
}

void main() {
	State<i64> number = State(0);
	State<bool> isMoving = State(false);
	Vector<string> names = [];
	for (i64 i = 0; i < 100000; i += 1) { names.push(f"Song {i}"); }
	StateList<string> songs = StateList<string>(names);
	Seen seen = Seen();
	i64 rested = 0;
	Steps? steps = null;
	UI.run((_commands) => {
		Window window = UI.window("Songs", 480.0, 320.0);
		window.body(UI.column([
			UI.label(seen.count(number.value)),
			UI.progress(isMoving.value ? seen.share(window.display.seenAt) : 0.0),
			UI.items<string>(songs, (song) => UI.label(song.value), ItemLayout.Rows(24.0)).grow()
		]));
		steps = Steps(6, (step) => {
			switch (step) {
				case 0:
					rested = window.display.seenAt;
				case 1:
					Console.print(f"rests: {window.display.seenAt == rested}, read {seen.counts} times");
					number.value = 1;
				case 2:
					Console.print(f"read {seen.counts} times, in a new picture: {window.display.seenAt > rested}");
					isMoving.value = true;
				case 3:
					isMoving.value = false;
					f64 rate = f64(seen.pictures - 1) * 1000000000.0 / f64(seen.lastAt - seen.firstAt);
					bool isFull = rate > window.display.refreshHz * 0.95 && rate < window.display.refreshHz * 1.05;
					Console.printError(f"{seen.pictures} pictures, {rate} a second on a display of {window.display.refreshHz}, late {seen.late}, allocations {seen.allocations}");
					Console.print(f"a picture for each refresh: {isFull}, allocations: {seen.allocations}");
				case 4:
					rested = window.display.seenAt;
				default:
					Console.print(f"rests again: {window.display.seenAt == rested}");
					window.close();
			}
		});
		return [window];
	}, () => { Console.print("ends"); });
	Console.print("returned");
}
"""
