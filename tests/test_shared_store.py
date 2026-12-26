"""One store for several checkouts of btrc and several copies of a package. What a build keeps names
files by their absolute paths, so it counts only where it was made.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import contextlib
import errno
import io
import marshal
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_build import ROOT, build
from btrc import bind_gen, toolchain
from btrc.build import alone, executable_on_path
from btrc.run import Run
from btrc.store import Store
from manifests import manifest, tables
from shared_tools import own_store

BUILD = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom btrc.build import build\n"
         "result = build(sys.argv[2], sys.argv[3])\nprint(*result.diagnostics, sep='\\n', end='')\n"
         "print(result.executable, end='')\n")
HOLD = ("import sys, time\nsys.path.insert(0, sys.argv[1])\nfrom btrc.build import alone, build\n"
        "lock = alone(sys.argv[2])\nprint('alone', flush=True)\n")
WORK = "btrc.program.Program"  # what a build loads only if it has work to do


class SharedStore(unittest.TestCase):
    def setUp(self):
        own_store(self)
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.store = self.root / "store"
        self.package = self.root / "Hello"
        self.waits = f"waiting for another build of {self.package}\n"
        self.package.mkdir()
        (self.package / "btrc.toml").write_text(manifest("Hello", "Library.Core"))
        self.says("hello")

    def says(self, word: str, package: Path | None = None) -> None:
        (Path(package or self.package) / "Program.btrc").write_text(f'void main() {{\n\tConsole.print("{word}");\n}}\n')

    def prints(self, package: Path | None = None, **options) -> str:
        """Builds a package, and returns what the program in its own folder prints."""
        result = build(package or self.package, self.store, **options)
        self.assertEqual(result.diagnostics, [])
        self.assertTrue(Path(result.executable).is_relative_to(package or self.package), result.executable)
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=10, check=True)
        return done.stdout.strip()

    def checkout(self, *folders: str) -> Path:
        """A copy of btrc in a folder of its own."""
        made = self.root.joinpath(*folders)
        for part in ("engine", "spec", "tools", "stdlib/Core"):
            shutil.copytree(ROOT / part, made / part, ignore=shutil.ignore_patterns("build", "__pycache__"))
        return made

    def built_by(self, checkout: Path) -> str:
        """What the build of a checkout reports: its diagnostics, then its program."""
        done = subprocess.run([sys.executable, "-B", "-c", BUILD, str(checkout / "engine" / "python"),
                               str(self.package), str(self.store)], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.stderr, "")
        return done.stdout

    def compiler(self, folder: Path, inner: str, more: str = "", before: str = "", asked: str = "") -> dict:
        """A C compiler in a folder that runs a second program, as one of a downloaded toolchain does. `inner` is
        that program's folder, in the shell's words, and `more` an argument that it adds. `before` is what it does
        before it compiles, and `asked` before it says what it would run. Returns the environment that finds it."""
        real = executable_on_path("cc")
        folder.mkdir()
        (folder / "inner").write_text(f'#!/bin/sh\n{before}\nexec "{real}" "$@" {more}\n')
        (folder / "cc").write_text(f'#!/bin/sh\ntools={inner}\ncase " $* " in *" -### "*)\n{asked}\n'
                                   '\tprintf \' "%s"\' "$tools/inner" >&2\n\tfor each; do\n'
                                   '\t\t[ "$each" = "-###" ] || printf \' "%s"\' "$each" >&2\n\tdone\n'
                                   '\techo >&2\n\texit 0;;\nesac\nexec "$tools/inner" "$@"\n')
        for each in folder.iterdir():
            os.chmod(each, 0o755)
        return self.finds(folder)

    @staticmethod
    def finds(folder: Path) -> dict:
        return {"PATH": os.pathsep.join((str(folder), os.environ["PATH"])), "BTRC_CC": ""}

    def counts(self, number: int, package: Path | None = None) -> None:
        """Makes the package one that prints a number. It uses nothing of Core, so a build has a few jobs."""
        package = package or self.package
        (package / "btrc.toml").write_text(manifest("Hello"))
        (package / "Program.btrc").write_text(f"void main() {{\n\tConsole.print(i64({number}));\n}}\n")

    def made_by(self, checkout: Path) -> list[str]:
        """The kinds of jobs that the build of a checkout runs."""
        times = self.root / "times"
        times.write_text("")
        with mock.patch.dict(os.environ, {"BTRC_JOB_TIMES": str(times)}):
            self.built_by(checkout)
        return [line.split("\t")[0] for line in times.read_text().splitlines()]

    def test_an_empty_file_that_the_compiler_writes_when_it_is_asked_is_no_part_of_it(self):
        # zig writes one with a new time for each question, and a build that saw another compiler in that began again.
        folder = self.root / "writes"
        self.compiler(folder, str(folder), asked=': > "$tools/input"; printf \' "%s"\\n\' "$tools/input" >&2')
        _, paths = toolchain.ask([str(folder / "cc")], Store(self.store), None)
        self.assertTrue((folder / "input").exists())
        self.assertIn(str(folder / "inner"), paths)
        self.assertNotIn(str(folder / "input"), paths)

    def test_a_change_of_the_engine_compiles_no_c_again(self):
        checkout = self.checkout("btrc")
        self.counts(1)
        self.assertEqual(self.made_by(checkout), ["probe", "parse", "check", "compile", "link"])
        for file, expected in (("types.py", ["parse", "check"]),
                               ("toolchain.py", ["probe", "parse", "check", "compile", "link"])):
            with (checkout / "engine" / "python" / "btrc" / file).open("a") as code:
                code.write("\n# An edit.\n")
            self.assertEqual(self.made_by(checkout), expected, file)

    def test_a_store_that_builds_read_and_never_write(self):
        shared, copy = self.root / "shared", self.root / "Copy"
        self.counts(1)
        shutil.copytree(self.package, copy)
        self.assertEqual(build(self.package, shared).diagnostics, [])
        left = {path: path.stat().st_mtime_ns for path in shared.rglob("*")}
        with mock.patch.dict(os.environ, {"BTRC_SHARED_STORE": str(shared)}):
            self.assertEqual(build(copy, self.store).ran(), [])
            self.counts(2, copy)
            self.assertEqual(build(copy, self.store, keep_days=0).ran(), [
                "parse Hello.Program", "check Hello.Program.main", "compile Hello.Program", "link Hello"])
            self.assertEqual(self.prints(copy), "2")
            self.assertEqual({path: path.stat().st_mtime_ns for path in shared.rglob("*")}, left)
            self.assertLess(sum(path.is_file() for path in self.store.rglob("*")), 12)
            for path in left:  # what is damaged there counts as not there
                if path.is_file():
                    path.write_bytes(b"something else")
            shutil.rmtree(copy / "build")
            self.assertEqual(self.prints(copy), "2")
            shutil.rmtree(copy / "build")
            self.assertEqual(build(copy, self.store).ran(), [])

    # The package's saved graph has the first one's stdlib.
    def test_two_checkouts_of_btrc_build_one_package(self):
        first, second = self.checkout("first"), self.checkout("deeper", "second")
        built = [self.built_by(each) for each in (first, second, first)]
        self.assertEqual(built, [str(next((self.package / "build" / "bin").glob("*/Hello")))] * 3)

    # The package's saved graph has the folder where it was.
    def test_a_package_of_the_stdlib_moves_to_another_folder(self):
        checkout = self.checkout("btrc")
        built = self.built_by(checkout)
        (checkout / "stdlib" / "Base").mkdir()
        (checkout / "stdlib" / "Core").rename(checkout / "stdlib" / "Base" / "Core")
        self.assertEqual(self.built_by(checkout), built)

    # The object file of one is the object file of the other, so it has a path that is right for both.
    def test_a_header_has_its_path_in_the_package(self):
        (self.package / "place.h").write_text(
            "static inline int place_length(void) {\n\treturn (int)sizeof __FILE__ - 1;\n}\n")
        tables(self.package, '[[native.bindings]]\nmodule = "Hello.Place"\nconventions = "c"\n'
                             'header = ["place.h"]\nsymbols = ["place_length"]\n')
        (self.package / "Program.btrc").write_text(
            "import Hello.Place;\n\nvoid main() {\n\tConsole.print(place_length());\n}\n")
        other = self.root / "A folder with a longer name"
        shutil.copytree(self.package, other)
        for package in (self.package, other):
            self.assertIn(self.prints(package), (str(len("place.h")), str(len("./place.h"))))  # clang, gcc

    # The copy has the first folder's build folder, with the first folder's paths.
    def test_a_copy_of_a_package_is_a_package_of_its_own(self):
        self.assertEqual(self.prints(), "hello")
        copy = self.root / "Copy"
        shutil.copytree(self.package, copy)
        self.assertEqual(self.prints(copy), "hello")
        self.says("copy", copy)
        self.assertEqual(self.prints(copy), "copy")
        self.assertEqual(self.prints(), "hello")

    # What the last build saved has the paths of a folder that is gone.
    def test_a_package_that_was_moved(self):
        self.assertEqual(self.prints(), "hello")
        moved = self.package.rename(self.root / "Moved")
        self.assertEqual(self.prints(moved), "hello")
        self.assertEqual(sorted(each.name for each in self.root.iterdir()), ["Moved", "store"])

    # The last build asked `cc` which program it runs, and that one is in a folder that is gone.
    def test_a_compiler_that_was_moved(self):
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", '$(dirname "$0")')):
            self.assertEqual(self.prints(), "hello")
        self.says("again")
        with mock.patch.dict(os.environ, self.finds((self.root / "tools").rename(self.root / "moved"))):
            self.assertEqual(self.prints(), "again")

    # On a Mac, `cc` runs the compiler of the Xcode that is chosen, with the SDK in it. Here the
    # old one is gone.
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

    def header(self, text: str) -> None:
        """Gives the package a header with a function `which`, and a program that prints its answer."""
        (self.package / "which.h").write_text(text)
        tables(self.package, '[[native.bindings]]\nmodule = "Hello.Which"\nconventions = "c"\n'
                             'header = ["which.h"]\nsymbols = ["which"]\n')
        (self.package / "Program.btrc").write_text(
            "import Hello.Which;\n\nvoid main() {\n\tConsole.print(which());\n}\n")

    def compiled(self, package: Path | None = None, profile: str = "") -> list[str]:
        """Builds a package, and returns what the C compiler compiled for it."""
        result = build(package or self.package, self.store, profile=profile)
        self.assertEqual(result.diagnostics, [])
        return [step.name for step in result.steps if step.ran and step.stage == "compile"]

    # The path as written is what tells: the folder that the link led to is as it was.
    def test_a_link_to_a_package_leads_to_another_one(self):
        for name, value in (("first", 1), ("second", 2)):
            made = self.root / name
            made.mkdir()
            (made / "btrc.toml").write_text(manifest("Shapes"))
            (made / "Sides.btrc").write_text(f"public i64 sides() {{\n\treturn {value};\n}}\n")
        (self.package / "btrc.toml").write_text(
            manifest("Hello", "Library.Core", folders={"Shapes": "../shapes"}))
        (self.package / "Program.btrc").write_text(
            "import Shapes.Sides;\n\nvoid main() {\n\tConsole.print(sides());\n}\n")
        link = self.root / "shapes"
        link.symlink_to("first")
        self.assertEqual(self.prints(), "1")
        link.unlink()
        link.symlink_to("second")
        self.assertEqual(self.prints(), "2")

    # A package that was built before sees what a new one does.
    def test_another_folder_of_the_stdlib_takes_a_name(self):
        checkout = self.checkout("btrc")
        (self.package / "btrc.toml").write_text(
            manifest("Hello", "Library.Core", "Library.Shapes"))
        (self.package / "Program.btrc").write_text(
            "import Library.Shapes.Sides;\n\nvoid main() {\n\tConsole.print(sides());\n}\n")
        said = []
        for folder, value in (("Shapes", 1), ("Shapes2", 2)):
            made = checkout / "stdlib" / folder
            made.mkdir()
            (made / "btrc.toml").write_text(manifest("Library.Shapes"))
            (made / "Sides.btrc").write_text(f"public i64 sides() {{\n\treturn {value};\n}}\n")
            said.append(subprocess.run([self.built_by(checkout)], capture_output=True, text=True, timeout=10).stdout)
        self.assertEqual(said, ["1\n", "2\n"])

    # Only `cc` can say so: every file of the old compiler is as it was.
    def test_a_compiler_that_runs_another_one_while_the_old_one_is_there(self):
        self.header("static inline int which(void) {\n\treturn WHICH;\n}\n")
        chosen = self.root / "chosen"
        for each in ("1", "2"):
            environment = self.compiler(self.root / each, f'$(cat "{chosen}")', f"-DWHICH={each}")
        with mock.patch.dict(os.environ, environment):
            for each in ("1", "2", "1"):
                chosen.write_text(str(self.root / each))
                program = self.package / "Program.btrc"
                program.write_text(program.read_text() + "\n// An edit.\n")
                self.assertEqual(self.prints(), each)
                copy = self.root / f"Copy{len(program.read_text())}"
                shutil.copytree(self.package, copy, ignore=shutil.ignore_patterns("build"))
                self.assertEqual(self.prints(copy), each)

    # A key has what the compiler is and not where.
    def test_one_compiler_in_two_folders_compiles_once(self):
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", str(self.root / "tools"))):
            self.assertIn("Hello.Program", self.compiled())
        front = self.root / "front"
        front.mkdir()
        shutil.copy2(self.root / "tools" / "cc", front / "cc")
        with mock.patch.dict(os.environ, self.finds(front)):
            self.assertEqual(self.compiled(), [])

    # zig gives each file that it would write another name each time, also behind an option.
    def test_a_compiler_that_makes_up_names_is_the_same_one(self):
        folder = self.root / "tools"
        with mock.patch.dict(os.environ, self.compiler(
                folder, str(folder), asked="echo \" -object-file-name=/no/such/folder/$$.obj /no/such/folder/$$.obj\" >&2")):
            self.assertIn("Hello.Program", self.compiled())
            shutil.rmtree(self.package / "build")
            self.assertEqual(self.compiled(), [])

    # A C compiler looks for headers in folders that these variables name.
    def test_the_environment_says_where_a_header_is(self):
        self.header("#include <depth.h>\n\nstatic inline int which(void) {\n\treturn DEPTH;\n}\n")
        for name in ("CPATH", "C_INCLUDE_PATH"):
            for each in ("1", "2"):
                folder = self.root / f"{name}-{each}"
                folder.mkdir()
                (folder / "depth.h").write_text(f"#define DEPTH {each}\n")
                with self.subTest(name, value=each), mock.patch.dict(os.environ, {name: str(folder)}):
                    self.assertEqual(self.prints(), each)

    # The graph and the record that a build saves are always of the same build.
    def test_builds_of_one_package_at_the_same_moment(self):
        checkouts = [ROOT, self.checkout("other")]
        for turn in range(4):
            self.says(f"turn {turn}")
            running = [subprocess.Popen([sys.executable, "-B", "-c", BUILD, str(checkouts[n % 2] / "engine" / "python"),
                                         str(self.package), str(self.store)], stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True) for n in range(4)]
            said = [each.communicate(timeout=300) for each in running]
            self.assertEqual([(out, error.replace(self.waits, "")) for out, error in said],
                             [(str(next((self.package / "build" / "bin").glob("*/Hello"))), "")] * 4)
            self.assertEqual(self.prints(), f"turn {turn}")

    # The other build is a process here that only takes the package's build folder, and then it dies.
    def test_a_build_waits_for_another_one_and_not_for_a_dead_one(self):
        engine = str(ROOT / "engine" / "python")
        with subprocess.Popen([sys.executable, "-B", "-c", HOLD + "time.sleep(600)\n", engine,
                               str(self.package)], stdout=subprocess.PIPE, text=True) as other:
            self.assertEqual(other.stdout.readline(), "alone\n")
            waits = subprocess.Popen([sys.executable, "-B", "-c", BUILD, engine, str(self.package), str(self.store)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.assertEqual(waits.stderr.readline(), self.waits)
            self.assertIsNone(waits.poll())
            other.kill()
        said, errors = waits.communicate(timeout=300)
        self.assertEqual((said, errors), (str(next((self.package / "build" / "bin").glob("*/Hello"))), ""))

    # `cc` stands for a person who saves the header while the build runs: it does so before it compiles.
    def test_a_header_that_is_saved_while_the_compiler_runs(self):
        self.header("static inline int which(void) {\n\treturn 1;\n}\n")
        header, saved = self.package / "which.h", self.root / "saved.h"
        first = header.read_text()
        saved.write_text(first.replace("1", "2"))
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", str(self.root / "tools"), before=(
                f'case " $* " in *" -iquote "*) [ -e "{saved}" ] && mv "{saved}" "{header}";; esac'))):
            self.assertEqual(self.prints(), "2")
            header.write_text(first)
            self.assertEqual(self.prints(), "1")
            other = self.root / "Copy"
            shutil.copytree(self.package, other, ignore=shutil.ignore_patterns("build"))
            self.assertEqual(self.prints(other), "1")

    # Another language parses each source again, and reads those late that are as the last build left them.
    def test_a_source_that_is_saved_after_the_build_hashed_it(self):
        self.assertEqual(self.prints(), "hello")
        spec, starts = self.checkout("btrc") / "spec", Run.start
        host = spec / "language" / "bindings.btrd"
        host.write_text(host.read_text().replace('leftOut = "null"', 'leftOut = "nothing"'))

        def saved(run: Run) -> None:
            self.says("late")
            starts(run)

        with mock.patch.object(Run, "start", saved):
            self.assertEqual(self.prints(language=spec), "late")
        self.says("hello")
        self.assertEqual(self.prints(language=spec), "hello")

    # The binder reads the header too, before the compiler does. A parameter stands for what it takes from there.
    def test_a_header_that_is_saved_while_the_binder_reads_it(self):
        first = "static inline int which(void) {\n\treturn 1;\n}\n"
        self.header('#include "inner.h"\n')
        header = self.package / "inner.h"
        header.write_text(first.replace("1", "2"))
        self.assertEqual(self.prints(), "2")
        # A cache miss on the original header makes the binder read it as the edit lands.
        header.write_text(first)
        reads, saves = bind_gen.run_bind_job, [first.replace("which(void)", "which(int more)")]

        def saved(job: dict) -> bytes:
            if saves:
                header.write_text(saves.pop())
            return reads(job)

        with mock.patch.object(bind_gen, "run_bind_job", saved):
            self.assertIn("'which' takes 1 argument, not 0", "\n".join(build(self.package, self.store).diagnostics))
        self.assertEqual(saves, [])
        header.write_text(first)
        self.assertEqual(self.prints(), "1")

    # What the system refuses once isn't an answer about these headers: the next build asks again.
    def test_an_error_of_the_system_is_not_kept(self):
        self.header("static inline int which(void) {\n\treturn 1;\n}\n")
        with mock.patch.object(bind_gen, "read_unit", side_effect=OSError(66, "Directory not empty", "/somewhere")):
            self.assertIn("Directory not empty", "\n".join(build(self.package, self.store).diagnostics))
        self.assertEqual(self.prints(), "1")

    # A header that is another one each time can't be compiled, and the build says so.
    def test_a_header_that_the_compiler_writes(self):
        self.header("static inline int which(void) {\n\treturn 1;\n}\n")
        header = self.package / "which.h"
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", str(self.root / "tools"), before=(
                f'case " $* " in *" -iquote "*) echo "// more" >> "{header}";; esac'))):
            [said] = build(self.package, self.store).diagnostics
        self.assertEqual(said, f"error E0900: {header} changed each time the build read it")

    # What a build folder and a store can have from an older btrc, or after a full disk or a power cut.
    DAMAGE = {"nothing": lambda data: b"", "half of it": lambda data: data[:len(data) // 2],
              "zeros": lambda data: bytes(len(data)), "text": lambda data: b"something else\n" * 9,
              "another version": lambda data: marshal.dumps(({"key": [1, 2, 3]}, []))}

    def test_a_file_that_this_btrc_did_not_write_counts_as_not_there(self):
        other = self.root / "Other"
        shutil.copytree(self.package, other)
        self.assertEqual([self.prints(), self.prints(other)], ["hello"] * 2)
        kept = {path: path.read_bytes() for folder in (self.store, other / "build") for path in folder.rglob("*")
                if path.is_file() and (path.is_relative_to(self.store) or path.name.startswith("state"))}
        self.assertGreater(len(kept), 9)
        for name, damage in self.DAMAGE.items():
            for path, data in kept.items():
                path.write_bytes(damage(data))
            with self.subTest(name):
                self.says(name)
                self.assertEqual(build(self.package, self.store, keep_days=0).diagnostics, [])  # it sweeps the store
                self.assertEqual([self.prints(), self.prints(other)], [name, "hello"])
                shutil.rmtree(other / "build")
                self.assertEqual(self.compiled(other), [])  # and the store has it again

    # A lock of the system isn't on every drive. Then a build goes on, and says so once.
    def test_a_drive_without_locks(self):
        for number in (errno.ENOLCK, errno.EOPNOTSUPP):
            said = io.StringIO()
            package = self.root / f"Hello{number}"
            shutil.copytree(self.package, package)
            with mock.patch.object(os, "lockf", side_effect=OSError(number, "no locks")), \
                    contextlib.redirect_stderr(said):
                self.assertEqual(self.prints(package), "hello")
                self.says("again", package)
                self.assertEqual(self.prints(package), "again")
            self.assertEqual(said.getvalue(),
                             f"no locks: nothing keeps another build of {package} apart from this one\n")

    # POSIX allows both numbers for a lock that another process has.
    def test_a_lock_that_another_build_has_is_waited_for(self):
        for error in (BlockingIOError, PermissionError):
            with mock.patch.object(os, "lockf", side_effect=[error] * 300 + [None]), \
                    mock.patch("btrc.build.time.sleep"), contextlib.redirect_stderr(io.StringIO()) as said:
                os.close(alone(str(self.package)))
            self.assertEqual(said.getvalue(), self.waits)

    # It isn't an error of btrc, so there's no traceback.
    def test_a_build_that_is_stopped_while_it_waits(self):
        engine = str(ROOT / "engine" / "python")
        # A background suite can ignore SIGINT. Start the CLI with the disposition it gets from a terminal.
        launch = ("import os, signal, sys\nsignal.signal(signal.SIGINT, signal.SIG_DFL)\n"
                  "os.execv(sys.executable, [sys.executable, '-B', '-m', *sys.argv[1:]])\n")
        with subprocess.Popen([sys.executable, "-B", "-c", HOLD + "sys.stdin.read()\n", engine, str(self.package)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
            self.assertEqual(other.stdout.readline(), "alone\n")
            for module in ("btrc", "btrc.cli"):
                with subprocess.Popen([sys.executable, "-B", "-c", launch, module, "build", str(self.package), "--store",
                                       str(self.store)], stderr=subprocess.PIPE, text=True,
                                      env={**os.environ, "PYTHONPATH": engine}) as waits:
                    try:
                        self.assertEqual(waits.stderr.readline(), self.waits)
                        waits.send_signal(signal.SIGINT)
                        self.assertEqual((waits.communicate(timeout=60)[1], waits.returncode), ("", 130), module)
                    finally:
                        waits.kill()

    # As zig does.
    def test_a_compiler_that_names_a_temporary_file(self):
        temporary = r"""printf ' "%s" "-c" "-o" "%s"\n' "$tools/inner" "$tools/made-$$.o" >&2"""
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", str(self.root / "tools"), asked=temporary)):
            self.assertIn("Hello.Program", self.compiled())
            self.says("again")
            self.assertEqual(self.compiled(), ["Hello.Program"])

    # zig reads all of its input when it's asked what it would run, and a terminal has no end.
    def test_a_compiler_that_reads_its_input(self):
        read = self.root / "read"
        takes = f'cat >> "{read}"'
        with mock.patch.dict(os.environ, self.compiler(self.root / "tools", str(self.root / "tools"), asked=takes,
                                                       before=f'case " $* " in *" - "*) ;; *) {takes};; esac')):
            done = subprocess.run([sys.executable, "-B", "-c", BUILD, str(ROOT / "engine" / "python"),
                                   str(self.package), str(self.store)], input="typed\n", capture_output=True, text=True,
                                  timeout=300)
        self.assertEqual((done.stderr, read.read_text()), ("", ""))

    # It has the size of the old one, and is as it was in its first megabyte.
    def test_a_compiler_that_is_replaced_in_place(self):
        self.header("static inline int which(void) {\n\treturn WHICH;\n}\n")
        tools = self.root / "tools"
        with mock.patch.dict(os.environ, self.compiler(tools, str(tools), "-DWHICH=1", before="#" * (1 << 20))):
            self.assertEqual(self.prints(), "1")
            (tools / "inner").write_text((tools / "inner").read_text().replace("WHICH=1", "WHICH=2"))
            self.assertEqual(self.prints(), "2")

    # As `xcode-select` does. Every file of the old compiler is as it was, and before the first choice there's no link.
    def test_a_link_that_says_which_compiler_runs(self):
        self.header("static inline int which(void) {\n\treturn WHICH;\n}\n")
        checkout, link = self.checkout("btrc"), self.root / "chosen"
        host = checkout / "spec" / "language" / "bindings.btrd"
        host.write_text(host.read_text().replace("/var/db/xcode_select_link", str(link)))
        for each in ("2", "1"):
            environment = self.compiler(self.root / each, f'$(readlink "{link}" || echo "{self.root / "1"}")',
                                        f"-DWHICH={each}")
        said = []
        with mock.patch.dict(os.environ, environment):
            for each in ("", "2", "1"):
                if each:
                    link.unlink(missing_ok=True)
                    link.symlink_to(self.root / each)
                said.append(subprocess.run([self.built_by(checkout)], capture_output=True, text=True).stdout)
        self.assertEqual(said, ["1\n", "2\n", "1\n"])

    # An editor's file in the folder isn't one of the package's, and the package depends on nothing else there.
    def test_a_file_beside_the_sources_of_a_dependency(self):
        shapes = self.root / "Shapes"
        shapes.mkdir()
        (shapes / "btrc.toml").write_text(manifest("Shapes"))
        with (self.package / "btrc.toml").open("a") as file:
            file.write('Shapes = { path = "../Shapes" }\n')
        self.assertEqual(self.prints(), "hello")
        (shapes / ".Sides.btrc.swp").write_text("")
        with mock.patch(WORK, side_effect=AssertionError("it isn't as it was")):
            self.assertEqual(self.prints(), "hello")

    def test_a_build_that_waited_takes_what_the_other_one_made(self):
        with subprocess.Popen([sys.executable, "-B", "-c", HOLD + "build(sys.argv[2], sys.argv[3])\n",
                               str(ROOT / "engine" / "python"), str(self.package), str(self.store)],
                              stdout=subprocess.PIPE, text=True) as other, \
                mock.patch(WORK, side_effect=AssertionError("it did the work again")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(other.stdout.readline(), "alone\n")
            self.assertEqual(self.prints(), "hello")

    # Neither the folder of the package's headers nor the temporary one that the compiler ran in.
    def test_a_program_has_no_folder_of_this_computer_in_it(self):
        self.header("static inline int which(void) {\n\treturn (int)sizeof __FILE__;\n}\n")
        other = self.root / "A folder with a longer name"
        shutil.copytree(self.package, other)
        for profile in ("release", "debug", "live"):
            with self.subTest(profile):
                self.compiled(self.package, profile)
                self.assertEqual(self.compiled(other, profile), [])
                objects = [each.read_bytes() for each in (other / "build" / "objects").glob(f"*-{profile}/*.o")]
                self.assertTrue(objects)
                self.assertFalse([each for each in objects if str(self.root).encode() in each or b"/btrc-" in each])

    # What the last build made has other paths now.
    def test_a_moved_package_keeps_nothing_of_a_deleted_file(self):
        (self.package / "Extra.btrc").write_text("public i64 extra() {\n\treturn 1;\n}\n")
        self.assertEqual(self.prints(), "hello")
        moved = self.package.rename(self.root / "Moved")
        self.assertTrue(list((moved / "build").rglob("Hello.Extra.*")))
        (moved / "Extra.btrc").unlink()
        self.assertEqual(self.prints(moved), "hello")
        self.assertEqual(list((moved / "build").rglob("Hello.Extra.*")), [])


if __name__ == "__main__":
    unittest.main()
