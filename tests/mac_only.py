"""Names the tests that run only on a Mac, if something changed that they cover and that no test on Linux does.

    python3 -B tests/mac_only.py [<commit>]

With a commit it says nothing unless spec/, engine/ or stdlib/System has changed since then, here or in a later commit. A run on
Linux ends without a word about these tests but their skips, and what broke only for macOS or iOS would land.

It reads the tests and runs none, so it says the same on each computer: a test is a Mac's if a decorator of it or of its class says so, and
it is one in part if it goes over Apple's systems only there.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COVERED = ("spec", "engine", "stdlib/System")  # what each program for Apple's systems has in it
MARKED = re.compile(r"""^(?:\w+\.)?live_(?:macos|session|metal)$|skipUnless\((?:sys\.platform == ['"]darwin['"]|MAC\b)""")
IN_PART = re.compile(r"""['"]ios['"][^\n]*sys\.platform == ['"]darwin['"]|sys\.platform == ['"]darwin['"] and (?:bool\()?os\.environ\.get\(['"]SDKROOT|"""
                     r"""sys\.platform != ['"]darwin['"][^\n]*:\s+(?:self\.skipTest|raise )""")
NEEDS = re.compile(r"@test[^\n]*void (\w+)\(\)[^\n]*\{\n\tTest\.needs\(TestNeed\.(?:MacOS|IPhone)\)")


def tests_of(file: Path) -> tuple[list[str], list[str]]:
    """The tests of a file that only a Mac runs, and those of which it runs more than others."""
    text, whole, part = file.read_text(), [], []
    if "darwin" not in text and "live_m" not in text and "live_session" not in text:
        return whole, part
    for kind in ast.parse(text).body:
        if not isinstance(kind, ast.ClassDef):
            continue
        for each in kind.body:
            if isinstance(each, ast.FunctionDef) and each.name.startswith("test"):
                name = f"tests.{file.stem}.{kind.name}.{each.name}"
                if any(MARKED.search(ast.unparse(mark)) for mark in (*kind.decorator_list, *each.decorator_list)):
                    whole.append(name)
                elif IN_PART.search(ast.get_source_segment(text, each) or ""):
                    part.append(name)
    return whole, part


def main(since: str = "") -> int:
    if since:
        changed = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", since, "--", *COVERED], capture_output=True, text=True, check=True)
        if not changed.stdout:
            return 0
    found = [tests_of(file) for file in sorted((ROOT / "tests").glob("test_*.py"))]
    whole, part = ([name for each in found for name in each[at]] for at in (0, 1))
    moved = [f"{file.relative_to(ROOT / 'tests/packages').parts[0]} {name}" for file in sorted((ROOT / "tests/packages").rglob("*.btrc"))
             if "build" not in file.parts for name in NEEDS.findall(file.read_text())]
    print(f"These run only on a Mac, {len(whole) + len(moved)} tests:", *whole, *moved, sep="\n  ")
    print(f"These cover Apple's systems only on a Mac, {len(part)} tests:", *part, sep="\n  ")
    print("There: nix develop -c env PYTHONPATH=.:tests:engine/python BTRC_GUI_BACKGROUND=1 python3 -B -m unittest <name> ...")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
