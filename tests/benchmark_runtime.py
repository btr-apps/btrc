"""Builds a release program and prints how long allocations and container writes take in it.

From the repository root, with nothing else running:
    nix develop -c python3 tests/benchmark_runtime.py --items 1000 --rounds 20000
    nix develop -c python3 tests/benchmark_runtime.py --items 1000 --rounds 20000 --against ../other-worktree

--against builds the same program with another tree's compiler and library too, runs the two in turn, and prints
both times. Every number is the fastest of --repeat runs. The sizes are inputs, never constants here.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from manifests import manifest

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Collections.Array;
import Library.Core.Collections.Deque;
import Library.Core.Collections.FlatIntMap;
import Library.Core.Collections.Handle;
import Library.Core.Bytes.Bytes;
import Library.Core.Concurrency.{Atomic, BlockingQueue, JobQueue, SPSCRing};
import Library.Core.Memory.SlotPool;

class Node {
	public i64 id;
	public Node? next = null;
	public Node(i64 id) { self.id = id; }
}

/// Gives `items` jobs and takes them back, `rounds` times. One job sleeps meanwhile, and no other can run beside it.
i64 turnJobs(i64 items, i64 rounds) {
	BlockingQueue<i64> gate = BlockingQueue<i64>();
	JobGroup group = JobGroup(1);
	JobQueue<i64> jobs = JobQueue<i64>(group, items + 1, (i64 number, RunningJob _job) => { gate.pop(); });
	jobs.add(-1);
	while (group.waitingCount > 0) {}
	Vector<Handle<i64>> given = [];
	given.resize(items, Handle<i64>());
	i64 sum = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		for (i64 i = 0; i < items; i += 1) { given[i] = jobs.add(i); }
		for (i64 i = 0; i < items; i += 1) { sum += jobs.cancel(given[i]) ? 1 : 0; }
	}
	gate.close();
	return sum;
}

/// Gives `items` jobs and does them, with the help of the pool's threads, `rounds` times.
i64 runJobs(i64 items, i64 rounds) {
	Atomic<i64> sum = Atomic<i64>(0);
	JobGroup group = JobGroup();
	JobQueue<i64> jobs = JobQueue<i64>(group, items, (i64 number, RunningJob _job) => { sum.add(number); });
	for (i64 round = 1; round <= rounds; round += 1) {
		for (i64 i = 0; i < items; i += 1) { jobs.add(i); }
		while (group.doneCount < round * items) { runNextJob(); }
	}
	return sum.get();
}

/// Runs one case over `items` items `rounds` times. The result depends on all of its work.
i64 run(string name, i64 items, i64 rounds) {
	if (name == "job turn") {
		return turnJobs(items, rounds);
	}
	if (name == "job run") {
		return runJobs(items, rounds);
	}
	i64 sum = 0;
	Vector<Node> nodes = Vector<Node>(items);
	Vector<string> words = Vector<string>(items);
	for (i64 i = 0; i < items; i += 1) {
		nodes.push(Node(i));
		words.push(f"word {i}");
	}
	Vector<i64> numbers = Vector<i64>();
	numbers.resize(items, 0);
	Vector<Node> places = nodes.clone();
	Vector<string> texts = words.clone();
	Array<i64> array = Array<i64>(items, 0);
	Map<string, i64> counts = Map<string, i64>();
	for word in words { counts[word] = 0; }
	FlatIntMap flat = FlatIntMap();
	Deque<i64> queue = Deque<i64>();
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(items * 64);
	MemoryRange<u8> others = MemoryRange.allocate<u8>(items * 64);
	bytes.fill(17);
	SPSCRing<i64> ring = SPSCRing<i64>(items);
	SPSCWriter<i64> writer = ring.takeWriter();
	SPSCReader<i64> reader = ring.takeReader();
	SlotPool<Node> pool = SlotPool<Node>(items);
	for (i64 round = 0; round < rounds; round += 1) {
		if (name == "new object") {
			for (i64 i = 0; i < items; i += 1) { sum += Node(i + round).id; }
		} else if (name == "new chain") {
			Node? chain = null;
			for (i64 i = 0; i < items; i += 1) {
				Node link = Node(i);
				link.next = chain;
				chain = link;
			}
			while (chain != null) {
				sum += chain.id;
				chain = chain.next;
			}
		} else if (name == "new vector") {
			for (i64 i = 0; i < items; i += 1) {
				Vector<i64> made = Vector<i64>(4);
				made.push(i);
				sum += made[0];
			}
		} else if (name == "Vector push") {
			Vector<i64> grown = Vector<i64>();
			for (i64 i = 0; i < items; i += 1) { grown.push(i); }
			sum += grown[grown.length - 1];
		} else if (name == "Vector set number") {
			for (i64 i = 0; i < numbers.length; i += 1) { numbers[i] = i + round; }
			sum += numbers[round % items];
		} else if (name == "Vector set object") {
			for (i64 i = 0; i < places.length; i += 1) { places[i] = nodes[(i + round) % items]; }
			sum += places[round % items].id;
		} else if (name == "Vector set string") {
			for (i64 i = 0; i < texts.length; i += 1) { texts[i] = words[(i + round) % items]; }
			sum += texts[round % items].length;
		} else if (name == "Array set number") {
			for (i64 i = 0; i < array.length; i += 1) { array[i] = i ^ round; }
			sum += array[round % items];
		} else if (name == "Map set") {
			for word in words { counts[word] = round; }
			sum += counts.length;
		} else if (name == "Map get") {
			for word in words { sum += counts[word] || 1; }
		} else if (name == "new map") {
			for (i64 i = 0; i < items; i += 1) {
				Map<i64, i64> made = {};
				made[i] = round;
				sum += made.length;
			}
		} else if (name == "f-string") {
			for (i64 i = 0; i < items; i += 1) { sum += f"item {i} of {items}".length; }
		} else if (name == "text + text") {
			for word in words { sum += (word + " more").length; }
		} else if (name == "find text") {
			sum += words.indexOf(words[items - 1]);
		} else if (name == "FlatIntMap set") {
			for (i64 i = 0; i < items; i += 1) { flat[i] = round; }
			sum += flat[round % items] || 0;
		} else if (name == "Deque turn") {
			for (i64 i = 0; i < items; i += 1) { queue.pushBack(i); }
			for (i64 i = 0; i < items; i += 1) { sum += queue.popFront() || 0; }
		} else if (name == "ring turn") {
			for (i64 i = 0; i < items; i += 1) { writer.tryPush(i); }
			for (i64 i = 0; i < items; i += 1) { sum += reader.tryPop() || 0; }
		} else if (name == "pool turn") {
			for (i64 i = 0; i < items; i += 1) {
				var (slot, generation) = pool.acquireSlot(i);
				pool.commit(slot, generation, nodes[i]);
			}
			for (i64 i = 0; i < items; i += 1) {
				i64 slot = pool.findSlot(i);
				Node? held = pool.payloadOf(slot);
				if (held != null) {
					sum += held.id;
				}
				pool.releaseSlot(slot);
			}
		} else if (name == "sort") {
			for (i64 i = 0; i < items; i += 1) { numbers[i] = ((i + round) * 7919) % 10007; }
			numbers.sort();
			sum += numbers[0];
		} else if (name == "xor 64 bytes") {
			for (i64 i = 0; i < items * 64; i += 8) {
				Bytes.writeU64LE(others, i, Bytes.readU64LE(others, i) ^ Bytes.readU64LE(bytes, i));
			}
			sum += i64(others[round % items]);
		} else if (name == "add 16 u32 BE") {
			u32 total = 0;
			for (i64 i = 0; i < items * 64; i += 4) { total += Bytes.readU32BE(bytes, i); }
			sum += i64(total);
		} else if (name == "add 21 u24 LE") {
			u32 total = 0;
			for (i64 i = 0; i + 3 <= items * 64; i += 3) { total += Bytes.readU24LE(bytes, i); }
			sum += i64(total);
		} else if (name == "copy 64 bytes") {
			others.tryCopyRange(0, bytes, 0, items * 64);
			sum += i64(others[round % items]);
		} else if (name == "slice a range") {
			for (i64 i = 0; i < items; i += 1) {
				MemoryRange<u8> part = others.subrange(i * 64, 64);
				sum += i64(part[round & 63]);
			}
		} else if (name == "multiply 128 bits") {
			u64 mixed = u64(round);
			for (i64 i = 0; i < items; i += 1) {
				var (high, low) = Math.mulU64Wide(mixed + u64(i), 0x9E3779B97F4A7C15);
				mixed = high ^ low;
			}
			sum += i64(mixed & 1);
		} else if (name == "round to whole") {
			f64 total = 0.0;
			for (i64 i = 0; i < items; i += 1) { total += Math.round(f64(i) * 0.37 + f64(round)); }
			sum += i64(total);
		}
	}
	return sum;
}

void main() {
	Vector<string> args = Runtime.args();
	Console.print(run(args[1], args[2].parseI64() || 1, args[3].parseI64() || 1));
}
"""
CASES = ("new object", "new chain", "new vector", "Vector push", "Vector set number", "Vector set object",
         "Vector set string", "Array set number", "Map set", "Map get", "new map", "f-string", "text + text", "find text",
         "FlatIntMap set", "Deque turn", "ring turn", "pool turn", "job turn", "job run", "sort", "xor 64 bytes", "add 16 u32 BE", "add 21 u24 LE", "copy 64 bytes",
         "slice a range", "multiply 128 bits", "round to whole")
PACKAGES = ("Library.Core",)  # what the program uses, each in the folder of its name
BUILD = """import json, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], jobs=int(sys.argv[3]), profile="release")
print(json.dumps([str(made.executable), [str(each) for each in made.diagnostics]]))
"""


def executable(tree: Path, folder: Path, jobs: int) -> str:
    """The benchmark program, built by a tree's own compiler with its own library."""
    package = folder / "Benchmark"
    package.mkdir(parents=True)
    (package / "btrc.toml").write_text(
        manifest("Benchmark", folders={each: tree / "stdlib" / each.removeprefix("Library.") for each in PACKAGES}))
    (package / "Main.btrc").write_text(PROGRAM)
    ran = subprocess.run([sys.executable, "-B", "-c", BUILD, str(package), str(folder / "store"), str(jobs)],
                         capture_output=True, text=True, cwd=tree, env=os.environ | {"PYTHONPATH": "engine/python"})
    if ran.returncode:
        sys.exit(ran.stderr)
    built, diagnostics = json.loads(ran.stdout)
    if diagnostics:
        sys.exit("\n".join(diagnostics))
    return built


def nanoseconds(program: str, case: str, items: int, rounds: int) -> float:
    """The processor time of one run, for each item of each round."""
    before = os.times()
    subprocess.run([program, case, str(items), str(rounds)], check=True, capture_output=True)
    after = os.times()
    spent = after.children_user + after.children_system - before.children_user - before.children_system
    return spent * 1e9 / (items * rounds)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, required=True, help="items in each container")
    parser.add_argument("--rounds", type=int, required=True, help="times each case goes over them")
    parser.add_argument("--repeat", type=int, default=5, help="runs of each case, of which the fastest counts")
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--cases", nargs="+", default=CASES, choices=CASES)
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    trees = [each.resolve() for each in (options.against, ROOT) if each]
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        programs = [executable(tree, Path(directory) / str(n), options.jobs) for n, tree in enumerate(trees)]
        print(f"{options.items} items, {options.rounds} rounds, fastest of {options.repeat}, "
              f"load {os.getloadavg()[0]:.1f}")
        print(f"{'nanoseconds for each item':<26}" + "".join(f"{tree.name:>20}" for tree in trees))
        for case in options.cases:
            runs = [[nanoseconds(program, case, options.items, options.rounds) for program in programs]
                    for _ in range(options.repeat)]
            fastest = [min(each) for each in zip(*runs)]
            change = f"{(fastest[1] / fastest[0] - 1) * 100:+9.1f}%" if len(fastest) > 1 else ""
            print(f"{case:<26}" + "".join(f"{each:20.2f}" for each in fastest) + change)


if __name__ == "__main__":
    main()
