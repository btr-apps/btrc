"""Whom a write to a state is told.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_core_extra.py
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str, args: list[str] | None = None, no_rings: bool = False) -> list[str]:
    """What a program prints. With `no_rings` it is an error if it leaves objects that keep each other."""
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CoreExtraTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("CoreExtraTest", "Library.Core"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=4, profile="debug" if no_rings else "")
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable, *(args or [])], capture_output=True, text=True)
        if proc.returncode != 0 or no_rings and proc.stderr:
            raise AssertionError(f"exit {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc.stdout.splitlines()


class TestStdlibCoreExtra(unittest.TestCase):
    def test_a_watcher_hears_of_the_next_write_whatever_was_written_before(self):
        lines = _run_prog("""
import Library.Core.Concurrency.WriteWatchers;
import Library.Core.Reactive.{Bindings, State};

class Listener implements IWriteWatcher {
	i64 heard = 0;
	@noThrow public void onStateWritten() { self.heard += 1; }
}

void main() {
	State<i64> a = State(1);
	a.value = 2; // Before anybody watches, and no Bindings has looked at it.
	Listener listener = Listener();
	Bindings bindings = Bindings();
	i64 shown = 0;
	bindings.add(() => { shown = a.value; });
	bindings.watchWrites(listener);
	a.value = 3;
	a.value = 4;
	i64 first = listener.heard;
	bindings.runChanged();
	a.value = 5;
	Console.print(f"{first} {shown} {listener.heard}");
}
""")
        self.assertEqual(lines, ["1 4 2"])


if __name__ == "__main__":
    unittest.main()
