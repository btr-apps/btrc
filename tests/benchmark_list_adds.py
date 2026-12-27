"""Builds a release program that fills a list and prints what an item costs in time and in objects, for each number of items.

From the repository root, with nothing else running:
    nix develop -c env PYTHONPATH=tests python3 tests/benchmark_list_adds.py --items 1000 100000 --rounds 9 [--against ../other-worktree]

"add" puts one item after the other at the end, "insert" at a random place, and "addAll" all at once. With "undo" the list belongs to a
document, and one command does it all. The items are numbers, so every object is the list's own. Times are in nanoseconds for each item,
and the middle one of all rounds.
"""

import argparse
import os
import statistics
import subprocess
import tempfile
from pathlib import Path

import benchmark_runtime

PROGRAM = """import Library.Commands.Commands;
import Library.Core.Memory.Runtime;
import Library.Core.Math.Random;
import Library.Core.Reactive.StateList;
import Library.Core.Time.Clock;

void fill(string what, StateList<i64> list, Vector<i64> items, Vector<i64> places) {
	switch (what) {
		case "addAll":
			list.addAll(items);
		case "insert":
			for (i64 i = 0; i < items.length; i += 1) {
				list.insert(places[i], items[i]);
			}
		default:
			for item in items {
				list.add(item);
			}
	}
}

void main(Vector<string> args) {
	i64 count = args[3].parseI64() || 0;
	Random random = Random(1);
	Vector<i64> items = [];
	Vector<i64> places = [];
	for (i64 i = 0; i < count; i += 1) {
		items.push(i);
		places.push(random.nextRange(0, i + 1));
	}
	for (i64 round = args[4].parseI64() || 0; round > 0; round -= 1) {
		Commands commands = Commands();
		StateList<i64> list = args[2] == "undo" ? commands.list<i64>() : StateList<i64>();
		i64 made = Runtime.allocationCount();
		i64 began = Clock.monotonicNanos();
		if (args[2] == "undo") {
			commands.transaction("Fill", () => { fill(args[1], list, items, places); });
		} else {
			fill(args[1], list, items, places);
		}
		i64 time = Clock.monotonicNanos() - began;
		Console.print(f"{time} {Runtime.allocationCount() - made} {list.length}");
	}
}
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, nargs="+", required=True)
    parser.add_argument("--rounds", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    benchmark_runtime.PROGRAM = PROGRAM
    benchmark_runtime.PACKAGES = ("Library.Core", "Library.Commands")
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        for n, tree in enumerate(each.resolve() for each in (options.against, benchmark_runtime.ROOT) if each):
            program = benchmark_runtime.executable(tree, Path(directory) / f"{n}", options.jobs)
            print(f"{tree.name}: {options.rounds} rounds, load {os.getloadavg()[0]:.1f}")
            print(f"{'':<16}{'items':>10}{'ns an item':>12}{'objects':>12}")
            for what in ("add", "insert", "addAll"):
                for log in ("", "undo"):
                    for items in options.items:
                        ran = subprocess.run([program, what, log, str(items), str(options.rounds)], check=True, capture_output=True, text=True)
                        rows = [[int(number) for number in line.split()] for line in ran.stdout.splitlines()]
                        time, objects = (statistics.median(row[at] for row in rows) for at in (0, 1))
                        assert all(row[2] == items for row in rows), ran.stdout[-200:]
                        print(f"{f'{what} {log}':<16}{items:>10}{time / items:>12.0f}{objects:>12.0f}")


if __name__ == "__main__":
    main()
