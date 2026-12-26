"""Builds a release program that shows a part of a long list and prints what a change of the list costs, for each number of items.

From the repository root, with nothing else running:
    nix develop -c env PYTHONPATH=tests python3 tests/benchmark_list_parts.py --items 1000 100000 --rounds 500 [--against ../other-worktree]

A binding reads 40 rows of a `Filtered` or an `Outline`, as a view does. "first" is the time that it runs for after the change, and
"longest" the longest of all its runs until there is nothing left to do in the background, which "done" says after how long.
"allocated" is what the binding allocates in one round. Half of the items pass the filter, and a node of the tree has 20 others under
it, which are shown for every second one. Times are in microseconds, and the middle one of all rounds.
"""

import argparse
import os
import statistics
import subprocess
import tempfile
from pathlib import Path

import benchmark_runtime

benchmark_runtime.PROGRAM = """import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, Outline, Selection, State, StateList};
import Library.Core.Time.Clock;

struct Node {
	public i64 number;
	public i64 above;
	public string name;
	public i64 rating;
}

const i64 CHILDREN = 20;

class Watch {
	i64 first = -1;
	i64 longest = 0;
	i64 allocated = 0;
	i64 sum = 0;
	Watch() {}
	void take(i64 began, i64 allocated) {
		i64 time = Clock.monotonicNanos() - began;
		self.first = self.first < 0 ? time : self.first;
		self.longest = Math.max(self.longest, time);
		self.allocated += Runtime.allocationCount() - allocated;
	}
}

void show(IItems<Node> rows, Watch watch) {
	i64 count = Math.min(40, rows.length);
	for (i64 i = 0; i < count; i += 1) {
		watch.sum += rows.get(i).rating + rows.revisionAt(i) + rows.placeOf(rows.keyAt(i));
	}
}

bool isRunning(IItems<Node> rows) {
	RUNNING
}

i32 main(Vector<string> args) {
	string what = args[1];
	i64 count = args[2].parseI64() || 1;
	i64 rounds = args[3].parseI64() || 1;
	Vector<Node> nodes = Vector<Node>(count + 1);
	for (i64 i = 0; i < count; i += 1) {
		i64 under = i % (CHILDREN + 1);
		nodes.push(Node(i, under == 0 ? -1 : i - under, f"Node {i}", i % 10));
	}
	StateList<Node> list = StateList<Node>(nodes);
	Selection opened = Selection();
	State<i64> least = State(5);
	Vector<Handle<Node>> open = [];
	for (i64 i = 0; i < count; i += (CHILDREN + 1) * 2) {
		open.push(list.keyAt(i));
	}
	opened.setAll<Node>(open);
	IItems<Node> rows = list;
	if (what.startsWith("tree")) {
		rows = list.outline((node) => node.number, (node) => node.above, opened);
	} else if (what.startsWith("threads")) {
		rows = FILTERED_BY;
	} else {
		rows = list.filtered((node) => node.rating >= least.value);
	}
	Bindings bindings = Bindings();
	Watch watch = Watch();
	bindings.add(() => { show(SHOWN, watch); });
	for (i64 i = 0; i < 1000 && isRunning(rows); i += 1) { MainThread.waitForValues(1000000); bindings.runChanged(); }
	i64 middle = count / 2;
	Handle<Node> some = list.keyAt(middle);
	Handle<Node> branch = list.keyAt(middle - middle % ((CHILDREN + 1) * 2));
	for (i64 round = 0; round < rounds; round += 1) {
		watch.first = -1;
		watch.longest = 0;
		watch.allocated = 0;
		i64 start = Clock.monotonicNanos();
		if (what.endsWith("change")) {
			list.changeItem(some, (node) => Node(node.number, node.above, "Changed", 9 - node.rating));
		} else if (what.endsWith("insert")) {
			list.insert(middle, Node(count, middle - middle % (CHILDREN + 1), "New", 9));
		} else if (what.endsWith("open")) {
			opened.toggle<Node>(branch);
		} else {
			least.value = 3 + round % 5;
		}
		i64 done = start;
		while (true) {
			i64 allocated = Runtime.allocationCount();
			i64 began = Clock.monotonicNanos();
			bindings.runChanged();
			watch.take(began, allocated);
			done = Clock.monotonicNanos();
			if (!isRunning(rows)) {
				break;
			}
			MainThread.waitForValues(100000000);
		}
		Console.print(watch.first);
		Console.print(watch.longest);
		Console.print(done - start);
		Console.print(watch.allocated);
		if (what.endsWith("insert")) {
			list.removeItem(list.keyAt(middle));
			bindings.runChanged();
		}
	}
	return watch.sum == 1 ? 1 : 0;
}
"""
benchmark_runtime.PACKAGES = ("Library.Core",)
WHAT = ("list change", "list insert", "list filter", "threads filter", "tree change", "tree insert", "tree open")


def program_for(tree: Path) -> str:
    """The program for a tree from before `filteredBy` finds the same rows on the main thread."""
    is_new = "filteredBy" in tree.joinpath("stdlib/Core/Reactive/StateList.btrc").read_text()
    threads = "list.filteredBy(() => { i64 now = least.value; return (node) => node.rating >= now; })"
    running = "return (rows as Filtered<Node>?).isRunning == true;"
    text = benchmark_runtime.PROGRAM.replace("FILTERED_BY", threads if is_new else "list.filtered((node) => node.rating >= least.value)")
    return text.replace("RUNNING", running if is_new else "return false;").replace("SHOWN", "rows.soFar(0, 40)" if is_new else "rows")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, nargs="+", required=True)
    parser.add_argument("--rounds", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    text = benchmark_runtime.PROGRAM
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        for n, tree in enumerate(each.resolve() for each in (options.against, benchmark_runtime.ROOT) if each):
            benchmark_runtime.PROGRAM = program_for(tree)
            program = benchmark_runtime.executable(tree, Path(directory) / f"{n}", options.jobs)
            benchmark_runtime.PROGRAM = text
            print(f"{tree.name}: {options.rounds} rounds, load {os.getloadavg()[0]:.1f}, in microseconds")
            print(f"{'':<16}{'items':>10}{'first':>10}{'longest':>10}{'done':>10}{'allocated':>12}")
            for what in WHAT:
                for items in options.items:
                    ran = subprocess.run([program, what, str(items), str(options.rounds)], check=True, capture_output=True, text=True)
                    numbers = [int(line) for line in ran.stdout.split()]
                    first, longest, done = (statistics.median(numbers[at::4]) / 1000 for at in range(3))
                    print(f"{what:<16}{items:>10}{first:>10.1f}{longest:>10.1f}{done:>10.1f}{statistics.median(numbers[3::4]):>12.0f}")


if __name__ == "__main__":
    main()
