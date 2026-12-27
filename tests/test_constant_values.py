"""What a constant can be, and where a program can use one as a number."""

import os
import subprocess
import sys

from test_fixed_arrays import ROOT, Programs, build


class Values(Programs):
    def test_a_struct_is_data_too_when_the_store_has_all_else(self):
        # Such a build writes no C before it looks at the constant, so it has loaded none of the target's templates.
        source = "struct Way { public i32 to; public i32? cost = null; }\n%svoid main() {}\n"
        self.assertEqual(build(self.package(source % ""), self.folder / "store").diagnostics, [])
        (self.folder / "Arrays1/Main.btrc").write_text(source % "const Way HOME = Way(3);\n")
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "build", self.folder / "Arrays1", "--store", self.folder / "store"],
                              capture_output=True, text=True, env=os.environ | {"PYTHONPATH": str(ROOT / "engine/python")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
