"""Who runs the jobs of a build: the pool, the processes that it copies, and the C compiler that gets several files.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_workers
"""

import gc
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path

from btrc import toolchain
from btrc.build import resolve_cc, stamp_of
from btrc.scheduler import Again, Job, Pool
from btrc.store import Store, digest, key
from btrc.workers import work

PROBE = "int main(void) { return 0; }\n"
ROOT = Path(__file__).resolve().parents[1]
BUILDS = """import sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from tests.test_workers import working
working(sys.argv[3], sys.argv[4])
"""


def ends(given: dict) -> bytes:
    os._exit(3)


def answers(given: dict) -> bytes:
    return given["say"]


def saves(given: dict) -> bytes:
    """Reads a file that somebody saves in the same moment."""
    found = Path(given["path"]).read_bytes()
    Path(given["path"]).write_bytes(b"something else")
    return found


def waits(given: dict) -> bytes:
    """Says that it runs, and then takes half a second."""
    Path(given["path"]).write_bytes(b"")
    time.sleep(0.5)
    return b""


def collects(given: dict) -> bytes:
    """Has files open while Python collects what the process held before it was copied."""
    files = [open(given["path"], "rb") for _ in range(40)]
    gc.collect()
    return b"".join(file.read() for file in files)


def begin(folder: str) -> None:
    """What a new process that is a worker runs."""
    work(Store(Path(folder, "store")), [waits], sys.stdin.buffer, sys.stdout.buffer)


def working(folder: str, how: str) -> None:
    """A build whose workers all have a job when somebody ends it."""
    if how == "started":
        threading.Thread(target=time.sleep, args=(1000,), daemon=True).start()
    setup = (f"import sys\nsys.path[:0] = {[str(ROOT), str(ROOT / 'tests'), str(ROOT / 'engine' / 'python')]!r}\n"
             f"from tests.test_workers import begin\nbegin({folder!r})")
    pool = Pool(Store(Path(folder, "store")), 3, setup, [waits])
    for number in range(9):
        pool.submit(Job("check", str(number), waits, {"path": str(Path(folder, f"{how}-{number}"))}))
    while pool.next(wait=True):
        pass


def compiles(jobs: list[dict]) -> list[bytes]:
    if wrong := next((job["name"] for job in jobs if job["wrong"]), None):
        raise RuntimeError(f"the C compiler rejected {wrong if len(jobs) == 1 else 'some file'}")
    return [job["name"].encode() * len(jobs) for job in jobs]


class Workers(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder / "store")

    def pool(self, jobs: int) -> Pool:
        pool = Pool(self.store, jobs, "", [ends, answers, saves, collects])
        self.addCleanup(pool.stop)
        return pool

    def finished(self, pool: Pool, *jobs: Job) -> dict[str, bytes]:
        for job in jobs:
            pool.submit(job)
        found = {}
        while done := pool.next(wait=True):
            found[done[0].label] = done[1]
        return found

    def test_a_worker_that_ends_is_an_error(self) -> None:
        with self.assertRaisesRegex(RuntimeError, r"check \d: its worker has ended"):
            self.finished(self.pool(2), *(Job("check", str(n), ends, {}) for n in range(8)))

    def test_a_build_that_somebody_ends_leaves_no_process(self) -> None:
        for how in ("copied", "started"):
            with self.subTest(how=how):
                # A worker has the build's standard error, so its other side ends when the last of them is gone.
                build = subprocess.Popen([sys.executable, "-B", "-c", BUILDS, str(ROOT), str(ROOT / "engine" / "python"),
                                          str(self.folder), how], stderr=subprocess.PIPE)
                late = time.monotonic() + 60
                while len([*self.folder.glob(f"{how}-*")]) < 3 and time.monotonic() < late:
                    time.sleep(0.01)
                build.kill()
                self.assertNotIn(b"Traceback", build.communicate(timeout=30)[1])
                self.assertGreaterEqual(len([*self.folder.glob(f"{how}-*")]), 3)

    def test_what_the_copied_process_held_closes_no_file_of_a_worker(self) -> None:
        given = self.folder / "given"
        given.write_bytes(b"x")
        self.addCleanup(gc.enable)
        gc.disable()
        for _ in range(30):  # only the list itself holds the list, so its file is closed by whoever collects it
            held: list = [open(os.devnull, "rb")]
            held.append(held)
        del held
        with warnings.catch_warnings(action="ignore", category=ResourceWarning):
            made = self.finished(self.pool(2), *(Job("check", str(n), collects, {"path": str(given)}) for n in range(8)))
        self.assertEqual(made, {str(n): b"x" * 40 for n in range(8)})

    def test_workers_write_what_they_make(self) -> None:
        for jobs in (1, 4):
            with self.subTest(jobs=jobs):
                say = {f"{jobs} {n}": b"%d" % n * (n * 9000) for n in range(20)}  # some are too large for a pipe at once
                made = self.finished(self.pool(jobs), *(Job("check", name, answers, {"say": each}, key(name))
                                                        for name, each in say.items()))
                self.assertEqual(made, say)
                self.assertEqual({name: self.store.find(key(name)) for name in say}, say)

    def test_the_output_of_a_file_that_somebody_saved_is_not_kept(self) -> None:
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                read = []
                for n in range(4):
                    path = self.folder / f"{jobs}-{n}"
                    path.write_bytes(b"first")
                    os.utime(path, (1, 1))
                    read.append(Job("parse", path.name, saves, {"path": str(path)}, key(path.name),
                                    reads={str(path): [*stamp_of(path), digest(b"first")]}))
                with self.assertRaises(Again):
                    self.finished(self.pool(jobs), *read)
                self.assertEqual([each.label for each in read if self.store.find(each.key)], [])

    def test_the_c_compiler_gets_several_files_at_once(self) -> None:
        def jobs(*wrong: str) -> list[Job]:
            return [Job("compile", name, lambda given: compiles([given])[0], {"name": name, "wrong": name in wrong},
                        key(name, wrong), process=True, several=compiles) for name in "abcdefgh"]

        made = self.finished(self.pool(2), *(all := jobs()))
        self.assertEqual(sorted(made), [*"abcdefgh"])
        self.assertTrue(any(len(each) > 1 for each in made.values()), made)
        self.assertEqual([self.store.find(each.key) for each in all], [made[each.label] for each in all])
        # A start that goes wrong is done again for each file alone, so the error names the file.
        with self.assertRaisesRegex(RuntimeError, "^compile e: the C compiler rejected e$"):
            self.finished(self.pool(2), *jobs("e"))

    def test_several_files_give_the_objects_that_each_gives_alone(self) -> None:
        if (cc := resolve_cc()) is None:
            self.skipTest("there's no C compiler")
        said = subprocess.run([*cc, "--version"], capture_output=True, text=True).stdout
        for flags in (["-O1"], ["-g", "-fdebug-prefix-map={directory}=."]):  # a debug build names files and folders
            with self.subTest(flags=flags):
                found = json.loads(toolchain.probe({"cc": cc, "flags": flags, "link_flags": [], "program": PROBE}))
                self.assertTrue(found["ok"], found["why"])
                jobs = [{"module": name, "text": f"int {name}(int n) {{ return n + {n}; }}\n", "cc": cc,
                         "flags": flags, "command": found["compile"]} for n, name in enumerate(("one", "two", "three"))]
                alone = [toolchain.compile_c([job])[0] for job in jobs]
                self.assertEqual(alone, [toolchain.compile_c([{**job, "command": None}])[0] for job in jobs])
                if "clang version" in said:  # gcc starts a compiler and an assembler, so its driver gets each file
                    self.assertEqual(toolchain.compile_c(jobs), alone)

    def test_the_c_file_in_an_object_has_its_name_from_the_module(self) -> None:
        """Apple's linker takes two files of one name for one file. And an object with the name of a parameter in it, or
        of its text, would be another one after each change of a name, so the program would be linked again."""
        if (cc := resolve_cc()) is None:
            self.skipTest("there's no C compiler")

        def made(module: str, text: str, *flags: str) -> bytes:
            return toolchain.compile_c([{"module": module, "text": text, "cc": cc, "flags": flags, "command": None}])[0]

        text = "int twice(int x) { return x + x; }\n"
        self.assertEqual(made("Left.Tools", text, "-O1"), made("Left.Tools", text.replace("x", "side"), "-O1"))
        both = [made(module, text, "-g", "-fdebug-prefix-map={directory}=.") for module in ("Left.Tools", "Right.Tools")]
        self.assertNotEqual(*both)
        self.assertFalse(any(toolchain.UNIT.encode() in each for each in both))


if __name__ == "__main__":
    unittest.main()
