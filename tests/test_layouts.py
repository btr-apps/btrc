"""How types lie in memory and in files: structs with a `@layout`, offsets of fields, and how large a value can be.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_layouts
"""

import unittest

from btrc import templates
from btrc.loader import load
from test_build import ROOT
from test_fixed_arrays import Programs


class Sizes(Programs):
    """A large array is part of an object or a constant, never on a thread's stack."""

    def test_a_thread_that_runs_out_of_stack_stops_there(self):
        language = load(ROOT / "spec")
        for system in ("c", "linux", "android", "macos", "ios"):
            self.assertIn("-fstack-clash-protection", templates.load(language, system).flags_for(""))


if __name__ == "__main__":
    unittest.main()
