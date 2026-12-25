"""Which of the programs in races.py are accepted. In one that races, two threads use an object while one changes it."""

import os
import unittest

import races
from manifests import core_imports
from test_build import Workspace

from btrc.build import build


class Races(unittest.TestCase):
    maxDiff = None

    def refused(self, programs: dict, *kinds: str) -> dict[str, list[str]]:
        """The errors of each program of these kinds. All are files of one package, which is checked once."""
        workspace, names = Workspace(self, "Gallery"), {}
        for kind in kinds:
            for name, types, code in programs[kind]:
                file = f"Race{len(names)}"
                names[file] = name
                text = f"{programs['types']}{types}\nvoid race() {{\n{programs['begin']}{code}{programs['end']}\n}}\n"
                workspace.write(f"{file}.btrc", core_imports(text) + text)
        found = {name: [] for name in names.values()}
        self.assertEqual(len(names), len(found), "two programs have one name")
        workspace.main('Console.print("end");')
        for error in build(workspace.package, workspace.store, os.cpu_count() or 1, workspace.language,
                           check_only=True).diagnostics:
            found[names[error.partition(".btrc:")[0]]].append(error.partition(": error ")[2])
        return found

    def test_the_compiler_refuses_programs_that_race_and_accepts_the_others(self):
        for name, programs in races.SETS.items():
            with self.subTest(name):
                found = self.refused(programs, "RACES", "RIGHT", "MISSED", "TOO_STRICT")
                accepted = {each[0] for kind in ("RIGHT", "MISSED") for each in programs[kind]}
                self.assertEqual({}, {each: errors for each, errors in found.items() if each in accepted and errors})
                self.assertEqual([], [each for each, errors in found.items() if each not in accepted and not errors])
                # A closure's type, an override's promise or a constructor's rule can refuse a program too.
                self.assertEqual({}, {each: errors for each, errors in found.items() if any(
                    error[:5] not in ("E0103", "E0106", "E0116", "E0136", "E0137", "E0148") for error in errors)})


if __name__ == "__main__":
    unittest.main()
