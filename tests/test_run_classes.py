"""How `run_classes.py` runs classes side by side: in a small repository, and on Linux in a control group with little memory.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_run_classes
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).with_name("run_classes.py")
# Each says when it begins and when it ends, so that the notes show which ran side by side.
CLASS = """import os
import subprocess
import time
import unittest
{first}

class Test(unittest.TestCase):
    def test_one(self):
        with open(os.environ["NOTES"], "a") as notes:
            notes.write("begins {name}\\n")
        {body}
        with open(os.environ["NOTES"], "a") as notes:
            notes.write("ends {name}\\n")
"""
PHONE = "try:\n    from tests.devices import android\nexcept ImportError:\n    pass\n"


class Runs(unittest.TestCase):
    def runs(self, bodies: dict[str, str], jobs: int = 4, *start: str, first: str = "", stops: bool = False) -> tuple[list[str], list[str]]:
        """The lines of the summary, without the times, and the notes."""
        with tempfile.TemporaryDirectory(prefix="btrc-runs-") as directory:
            root = Path(directory).resolve()
            for name in ("tests", "engine", "spec", "stdlib", "tools", "out", "tmp"):
                (root / name).mkdir()
            (root / "tests/__init__.py").touch()
            for name, body in bodies.items():
                (root / f"tests/test_{name}.py").write_text(CLASS.format(name=name, body=body, first=PHONE * name.startswith("phone")))
            (root / "out/classes").write_text("".join(f"test_{name}.Test 1\n" for name in bodies))
            (root / "out/first").write_text(first)
            if stops:
                (root / "out/stop").touch()
            environment = {**os.environ, "BTRC_KEPT_ROOT": str(root), "BTRC_KEPT_CLASSES": str(root / "kept"), "NOTES": str(root / "notes"),
                           "TMPDIR": str(root / "tmp"), "PYTHONPATH": str(root)}
            for each in ("BTRC_KEPT_STATE", "BTRC_SUITE_PHONES", "BTRC_SUITE_MEMORY"):
                environment.pop(each, None)
            done = subprocess.run([*start, sys.executable, "-B", RUNNER, root / "out", str(jobs), root / "out/first"], env=environment,
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual([*(root / "tmp").iterdir()], [], "the files of a class are left")
            notes = root / "notes"
            lines = (root / "out/summary").read_text().splitlines()
            return sorted(f"{line.split()[0]} {line.split()[1]} {line.split()[-1]}" for line in lines), notes.read_text().splitlines() if notes.exists() else []

    def test_every_class_runs_and_each_has_its_line(self):
        summary, notes = self.runs({"good": "pass", "bad": "self.fail('always')", "early": "os._exit(3)"})
        self.assertEqual(summary, ["0 test_good.Test OK", "1 test_bad.Test (failures=1)", "3 test_early.Test test_early.Test"])
        self.assertEqual(sorted(notes), ["begins bad", "begins early", "begins good", "ends good"])

    def test_some_go_first(self):
        self.assertEqual(self.runs({"a": "pass", "b": "pass", "c": "pass"}, 1, first="test_c.Test")[1][0], "begins c")

    def test_two_classes_with_a_phone_are_never_side_by_side(self):
        _, notes = self.runs({"phone_a": "time.sleep(1)", "phone_b": "time.sleep(1)", "other": "time.sleep(1)"})
        phones = [line for line in notes if "phone" in line]
        self.assertEqual([line.split()[0] for line in phones], ["begins", "ends", "begins", "ends"])
        self.assertNotEqual([line.split()[0] for line in notes], ["begins", "ends"] * 3)  # but another one is beside them

    def test_nothing_starts_after_a_stop(self):
        self.assertEqual(self.runs({"a": "pass"}, stops=True), ([], []))

    @unittest.skipUnless(sys.platform == "linux", "only Linux has control groups")
    def test_a_limit_on_memory(self):
        """Two classes that need most of it each: both begin, the system ends one, and that one runs again alone. A program that a class
        leaves behind ends with it, though it has a session of its own."""
        limit = ("systemd-run", "--user", "--scope", "-q", "-p", "Delegate=yes", "-p", "MemoryMax=3500M", "-p", "MemorySwapMax=0")
        if subprocess.run([*limit, "true"], capture_output=True).returncode:
            self.skipTest("this user can't have a control group here")
        big = "time.sleep(1); x = bytearray(2400 << 20); time.sleep(2)"
        left = "print('left', subprocess.Popen(['sleep', '987'], start_new_session=True).pid)"
        summary, notes = self.runs({"a": big, "b": big, "leaves": left}, 4, *limit)
        self.assertEqual(summary, ["0 test_a.Test OK", "0 test_b.Test OK", "0 test_leaves.Test OK"])
        self.assertEqual([len([line for line in notes if line == f"ends {name}"]) for name in "ab"], [1, 1])
        self.assertGreater(len([line for line in notes if line.startswith("begins")]), 3)
        self.assertNotIn("sleep 987", subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
