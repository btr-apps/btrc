"""One store for several checkouts of btrc and several copies of a package. What a build keeps names
files by their absolute paths, so it counts only where it was made.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_build import ROOT, build
from btrc.build import executable_on_path

BUILD = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom btrc.build import build\n"
         "result = build(sys.argv[2], sys.argv[3])\nprint(*result.diagnostics, sep='\\n', end='')\n"
         "print(result.executable, end='')\n")


class SharedStore(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.store = self.root / "store"
        self.package = self.root / "Hello"
        self.package.mkdir()
        (self.package / "package.btrd").write_text("package Hello;\n\ndependency Library.Core;\n")
        self.says("hello")

    def says(self, word: str, package: Path | None = None) -> None:
        (Path(package or self.package) / "Program.btrc").write_text(f'void main() {{\n\tConsole.print("{word}");\n}}\n')

    def prints(self, package: Path | None = None) -> str:
        """Builds a package, and returns what the program in its own folder prints."""
        result = build(package or self.package, self.store)
        self.assertEqual(result.diagnostics, [])
        self.assertTrue(Path(result.executable).is_relative_to(package or self.package), result.executable)
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=10, check=True)
        return done.stdout.strip()

    def checkout(self, *folders: str) -> Path:
        """A copy of btrc in a folder of its own."""
        made = self.root.joinpath(*folders)
        for part in ("engine", "spec", "stdlib/Core"):
            shutil.copytree(ROOT / part, made / part, ignore=shutil.ignore_patterns("build", "__pycache__"))
        return made

    def built_by(self, checkout: Path) -> str:
        """What the build of a checkout reports: its diagnostics, then its program."""
        done = subprocess.run([sys.executable, "-B", "-c", BUILD, str(checkout / "engine" / "python"),
                               str(self.package), str(self.store)], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.stderr, "")
        return done.stdout

    def compiler(self, folder: Path, inner: str) -> dict:
        """A C compiler in a folder that runs a second program, as one of a downloaded toolchain does. `inner` is
        that program's folder, in the shell's words. Returns the environment that finds it."""
        real = executable_on_path("cc")
        folder.mkdir()
        (folder / "inner").write_text(f'#!/bin/sh\nexec "{real}" "$@"\n')
        (folder / "cc").write_text(f'#!/bin/sh\ntools={inner}\ncase " $* " in *" -### "*)\n'
                                   '\tprintf \' "%s"\' "$tools/inner" >&2\n\tfor each; do\n'
                                   '\t\t[ "$each" = "-###" ] || printf \' "%s"\' "$each" >&2\n\tdone\n'
                                   '\techo >&2\n\texit 0;;\nesac\nexec "$tools/inner" "$@"\n')
        for each in folder.iterdir():
            os.chmod(each, 0o755)
        return self.finds(folder)

    @staticmethod
    def finds(folder: Path) -> dict:
        return {"PATH": os.pathsep.join((str(folder), os.environ["PATH"])), "BTRC_CC": ""}

    # Today the second checkout ends with a ValueError: the package's saved graph has the first one's stdlib.
    @unittest.expectedFailure
    def test_two_checkouts_of_btrc_build_one_package(self):
        first, second = self.checkout("first"), self.checkout("deeper", "second")
        built = [self.built_by(each) for each in (first, second, first)]
        self.assertEqual(built, [str(next((self.package / "build" / "bin").glob("*/Hello")))] * 3)

    # Today the build looks for the stdlib package where it was.
    @unittest.expectedFailure
    def test_a_package_of_the_stdlib_moves_to_another_folder(self):
        checkout = self.checkout("btrc")
        built = self.built_by(checkout)
        (checkout / "stdlib" / "Base").mkdir()
        (checkout / "stdlib" / "Core").rename(checkout / "stdlib" / "Base" / "Core")
        self.assertEqual(self.built_by(checkout), built)

    # Today the second package gets the object file of the first one, with the first one's folder in it.
    @unittest.expectedFailure
    def test_a_header_of_the_package_knows_its_folder(self):
        (self.package / "place.h").write_text(
            "static inline int place_length(void) {\n\treturn (int)sizeof __FILE__ - 1;\n}\n")
        (self.package / "btrc.toml").write_text('[[native.bindings]]\nmodule = "Hello.Place"\nconventions = "c"\n'
                                                'header = ["place.h"]\nsymbols = ["place_length"]\n')
        (self.package / "Program.btrc").write_text(
            "import Hello.Place;\n\nvoid main() {\n\tConsole.print(place_length());\n}\n")
        other = self.root / "A folder with a longer name"
        shutil.copytree(self.package, other)
        for package in (self.package, other):
            self.assertEqual(self.prints(package), str(len(str(package / "place.h"))))

    # Today the copy's build gives the program in the first folder, and never sees the edit.
    @unittest.expectedFailure
    def test_a_copy_of_a_package_is_a_package_of_its_own(self):
        self.assertEqual(self.prints(), "hello")
        copy = self.root / "Copy"
        shutil.copytree(self.package, copy)
        self.assertEqual(self.prints(copy), "hello")
        self.says("copy", copy)
        self.assertEqual(self.prints(copy), "copy")
        self.assertEqual(self.prints(), "hello")

    # Today the build looks for the package's files in the folder that is gone.
    @unittest.expectedFailure
    def test_a_package_that_was_moved(self):
        self.assertEqual(self.prints(), "hello")
        moved = self.package.rename(self.root / "Moved")
        self.assertEqual(self.prints(moved), "hello")
        self.assertEqual(sorted(each.name for each in self.root.iterdir()), ["Moved", "store"])

    # Today the build runs the program behind the compiler in the folder that is gone.
    @unittest.expectedFailure
    def test_a_compiler_that_was_moved(self):
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", '$(dirname "$0")')):
            self.assertEqual(self.prints(), "hello")
        self.says("again")
        with mock.patch.dict(os.environ, self.finds((self.root / "tools").rename(self.root / "moved"))):
            self.assertEqual(self.prints(), "again")

    # On a Mac, `cc` runs the compiler of the Xcode that is chosen, with the SDK in it. Today the build runs the old
    # one, which is gone.
    @unittest.expectedFailure
    def test_a_compiler_that_runs_another_one_now(self):
        for old, new in (("one", "two"), ("two", "three")):
            chosen = self.root / "chosen"
            chosen.write_text(str(self.root / old))
            environment = self.compiler(self.root / old, f'$(cat "{chosen}")')
            front = self.root / "front"
            front.mkdir(exist_ok=True)
            shutil.copy2(self.root / old / "cc", front / "cc")
            with mock.patch.dict(os.environ, {**environment, **self.finds(front)}):
                self.says(old)
                self.assertEqual(self.prints(), old)
                chosen.write_text(str((self.root / old).rename(self.root / f"{new}-of-{old}")))
                self.says(new)
                self.assertEqual(self.prints(), new)


if __name__ == "__main__":
    unittest.main()
