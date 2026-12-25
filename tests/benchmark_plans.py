"""Builds a release program and prints how long one thread takes to publish a plan with a `PlanSwitch`, and to take a plan and
put it back, while no other thread uses the switch.

From the repository root, with nothing else running; the options are those of benchmark_runtime.py:
    nix develop -c python3 tests/benchmark_plans.py --items 1000 --rounds 20000 --against ../other-worktree
"""

import benchmark_runtime

benchmark_runtime.PROGRAM = """import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Memory.Runtime;

class Settings {
	const i64 number;

	Settings(i64 number) {
		self.number = number;
	}
}

i64 run(string name, i64 items, i64 rounds) {
	i64 sum = 0;
	PlanSwitch<Settings> plans = PlanSwitch<Settings>();
	PlanReader<Settings> reader = plans.takeReader();
	plans.publish(Settings(1));
	for (i64 i = 0; i < items * rounds; i += 1) {
		if (name == "publish") {
			plans.publish(Settings(i));
			sum += 1;
		} else {
			Settings? plan = reader.take();
			if (plan != null) {
				sum += plan.number;
				reader.put(plan);
			}
		}
	}
	return sum;
}

void main() {
	Vector<string> args = Runtime.args();
	Console.print(run(args[1], args[2].parseI64() || 1, args[3].parseI64() || 1));
}
"""
benchmark_runtime.CASES = ("publish", "read")
benchmark_runtime.PACKAGES = ("Library.Core", "Library.Audio")

if __name__ == "__main__":
    benchmark_runtime.main()
