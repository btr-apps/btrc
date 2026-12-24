"""Builds a release program and prints how long one thread takes to publish and to read a `BankSwitch` that nobody else uses.

From the repository root, with nothing else running; the options are those of benchmark_runtime.py:
    nix develop -c python3 tests/benchmark_banks.py --items 1000 --rounds 20000 --against ../other-worktree
"""

import benchmark_runtime

benchmark_runtime.PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Concurrency.BankSwitch;

class Settings {
	i64 number;

	Settings(i64 number) {
		self.number = number;
	}
}

i64 run(string name, i64 items, i64 rounds) {
	i64 sum = 0;
	Vector<Settings> made = [Settings(1), Settings(2)];
	BankSwitch<Settings> banks = BankSwitch<Settings>([made[0], made[1], made[0]]);
	for (i64 i = 0; i < items * rounds; i += 1) {
		if (name == "publish") {
			i64? spare = banks.tryStage();
			if (spare != null) {
				banks.setStagingBank(spare, made[i & 1]);
				banks.publish(spare);
				sum += spare;
			}
		} else {
			i64? pin = banks.enter();
			if (pin != null) {
				Settings? seen = banks.bank(pin);
				if (seen != null) {
					sum += seen.number;
				}
				banks.leave(pin);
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

if __name__ == "__main__":
    benchmark_runtime.main()
