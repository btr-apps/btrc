"""File operations of `Library.System` that write, move or delete, checked from outside by Python.

One small btrc program runs one operation per command. The tests make the files, run it, and look at
what it left. Every test works in a temporary folder of its own.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_files
"""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from btrc import build

TOOL = r"""import Library.System.Directory;
import Library.System.Error;
import Library.System.File;
import Library.System.Path;

void run(string command, string a, string b) {
	if (command == "removeAll") {
		Directory.removeAll(a);
	} else if (command == "createAll") {
		Directory.createAll(a);
	} else if (command == "copy") {
		Console.print(File.copy(a, b));
	} else if (command == "atomicWrite") {
		File.atomicWriteText(a, b);
	} else if (command == "atomicWrite600") {
		File.atomicWriteText(a, b, 0o600);
	} else if (command == "join") {
		Console.print(Path.join(a, b));
	} else if (command == "names") {
		string parts = string.join(Path.split(a), "|");
		Console.print(f"{Path.parent(a)} {Path.fileName(a)} {Path.normalize(a)} {Path.isAbsolute(a)} {parts}");
	} else {
		throw InvalidArgumentError(f"unknown command {command}");
	}
}

string kindName(SystemErrorKind kind) {
	switch (kind) {
		case SystemErrorKind.NotFound:
			return "NotFound";
		case SystemErrorKind.IsDirectory:
			return "IsDirectory";
		case SystemErrorKind.InvalidPath:
			return "InvalidPath";
		default:
			return f"of kind {i32(kind)}";
	}
}

i32 main() {
	Vector<string> args = Runtime.args();
	try {
		run(args[1], args[2], args.length > 3 ? args[3] : "");
	} catch (SystemError e) {
		Console.print(f"error {kindName(e.kind)}");
		return 2;
	}
	return 0;
}
"""


def exchange(a: Path, b: Path) -> None:
    """Swaps two names in one step, so that neither is ever missing. Does nothing if one of them is."""
    libc, names = ctypes.CDLL(None), (os.fsencode(a), os.fsencode(b))
    if sys.platform == "darwin":
        libc.renamex_np(*names, ctypes.c_uint(2))
    else:
        libc.renameat2(-100, names[0], -100, names[1], ctypes.c_uint(2))


class TestSystemFiles(unittest.TestCase):
    """Each test has its own `self.dir`. `run_tool` returns the program's output, or `error <kind>`."""

    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory(prefix="btrc-files-")
        cls.addClassCleanup(cls.shared.cleanup)
        package = Path(cls.shared.name) / "FileTool"
        package.mkdir()
        (package / "package.btrd").write_text(
            "package FileTool;\ndependency Library.Core;\ndependency Library.System;\n")
        (package / "Main.btrc").write_text(TOOL)
        result = build.build(package, Path(cls.shared.name) / "store", jobs=4)
        if result.diagnostics:
            raise AssertionError("\n".join(map(str, result.diagnostics)))
        cls.tool = result.executable

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-files-", dir=self.shared.name)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def run_tool(self, *args) -> str:
        done = subprocess.run([self.tool, *map(str, args)], cwd=self.dir, capture_output=True, text=True, timeout=60)
        self.assertIn(done.returncode, (0, 2), done.stderr)
        return done.stdout.removesuffix("\n")

    def write(self, name: str, text: str = "x", mode: int = 0o644) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return path

    def mode(self, path: Path) -> int:
        return stat.S_IMODE(path.lstat().st_mode)

    # Paths

    @unittest.expectedFailure  # `\` separates names on every system, so the parent of `d/x\y` is `d/x`
    def test_a_backslash_is_part_of_a_name(self):
        self.assertEqual(self.run_tool("names", "d/x\\y"), "d x\\y d/x\\y false d|x\\y")
        self.assertEqual(self.run_tool("names", "\\x"), ". \\x \\x false \\x")
        self.assertEqual(self.run_tool("names", "C:\\x\\..\\y"), ". C:\\x\\..\\y C:\\x\\..\\y false C:\\x\\..\\y")

    @unittest.expectedFailure  # returns `\foo`, `C:` and a joined path with `\` in it
    def test_join_stays_in_the_folder_for_a_name_with_a_backslash(self):
        self.assertEqual(self.run_tool("join", "d", "\\foo"), "d/\\foo")
        self.assertEqual(self.run_tool("join", "d", "x\\y"), "d/x\\y")
        self.assertEqual(self.run_tool("join", "d\\e", "f"), "d\\e/f")
        self.assertEqual(self.run_tool("join", "d", "C:\\foo"), "d/C:\\foo")

    # removeAll

    @unittest.expectedFailure  # deletes the file `d\x\y` beside the folder, and keeps `x\y` inside it
    def test_remove_all_stays_in_its_folder_for_any_name(self):
        outside = [self.write("d\\x\\y", "outside"), self.write("sub", "outside"), self.write("foo", "outside")]
        for name in ("x\\y", "..\\sub", "\\foo", "new\nline", " ", "...", "-rf", "*", "é", "C:\\foo"):
            self.write(f"d/{name}")
            self.write(f"d/dir {name}/{name}")
        self.assertEqual(self.run_tool("removeAll", self.dir / "d"), "")
        self.assertFalse((self.dir / "d").exists())
        for path in outside:
            self.assertEqual(path.read_text(), "outside", path)

    def test_remove_all_removes_links_and_not_what_they_name(self):
        keep = self.write("keep/file", "outside")
        (self.dir / "d/sub").mkdir(parents=True)
        for number, target in enumerate(("../keep", str(keep), "../keep/file", "missing", ".", "..")):
            (self.dir / f"d/link{number}").symlink_to(target)
            (self.dir / f"d/sub/link{number}").symlink_to(target)
        self.assertEqual(self.run_tool("removeAll", self.dir / "d"), "")
        self.assertFalse((self.dir / "d").exists())
        self.assertEqual(keep.read_text(), "outside")

    @unittest.expectedFailure  # with a `/` at the end, the link's folder is emptied
    def test_remove_all_of_a_link_removes_the_link(self):
        keep = self.write("keep/file", "outside")
        for given in ("link", "link/"):
            (self.dir / "link").symlink_to("keep")
            self.run_tool("removeAll", f"{self.dir}/{given}")
            self.assertFalse((self.dir / "link").is_symlink(), given)
            self.assertEqual(keep.read_text(), "outside", given)

    @unittest.expectedFailure  # empties the folder that `.` or `..` names, then fails to remove it
    def test_remove_all_refuses_a_path_that_names_no_entry(self):
        keep = self.write("a/b/file", "outside")
        for given in ("a/b/.", "a/b/..", "a/b/../"):
            self.assertEqual(self.run_tool("removeAll", self.dir / given if given[-1] == "." else f"{self.dir}/{given}"),
                             "error InvalidPath", given)
            self.assertEqual(keep.read_text(), "outside", given)

    @unittest.expectedFailure  # follows the link that took the folder's place, and deletes what is behind it
    def test_remove_all_does_not_follow_a_folder_that_is_swapped_for_a_link(self):
        names = [f"f{number}" for number in range(200)]
        for name in names:
            self.write(f"outside/{name}", "outside")
        link = self.dir / "link"

        def swap(done: threading.Event):
            while not done.is_set():
                exchange(self.dir / "d/sub", link)

        for _ in range(10):
            link.symlink_to(self.dir / "outside")
            for name in names:
                self.write(f"d/sub/{name}")
            done = threading.Event()
            swapper = threading.Thread(target=swap, args=(done,))
            swapper.start()
            try:
                self.run_tool("removeAll", self.dir / "d")
            finally:
                done.set()
                swapper.join()
            self.assertEqual(sorted(os.listdir(self.dir / "outside")), sorted(names))
            for left in (self.dir / "d", link):
                if left.is_symlink():
                    left.unlink()
                else:
                    shutil.rmtree(left, ignore_errors=True)

    @unittest.expectedFailure  # fails, because the path of the innermost folder is too long
    def test_remove_all_of_a_deep_tree(self):
        here = os.open(self.dir, os.O_RDONLY)
        for _ in range(600):  # deeper than the longest path, and than the open files a process may have
            os.mkdir("deep", dir_fd=here)
            inner = os.open("deep", os.O_RDONLY, dir_fd=here)
            os.close(here)
            here = inner
        os.close(here)
        self.assertEqual(self.run_tool("removeAll", self.dir / "deep"), "")
        self.assertFalse((self.dir / "deep").exists())

    def test_remove_all_of_a_missing_path_says_so(self):
        self.assertEqual(self.run_tool("removeAll", self.dir / "missing"), "error NotFound")

    # copy

    @unittest.expectedFailure  # the file is empty afterwards
    def test_copy_onto_itself_keeps_the_file(self):
        path = self.write("a", "hello")
        (self.dir / "link").symlink_to("a")
        os.link(path, self.dir / "hard")
        for to in ("a", "link", "hard", "./a"):
            self.assertEqual(self.run_tool("copy", path, f"{self.dir}/{to}"), "5", to)
            self.assertEqual(path.read_text(), "hello", to)
        self.assertTrue((self.dir / "link").is_symlink())
        self.assertEqual(path.stat().st_nlink, 2)

    @unittest.expectedFailure  # the copy of a 0755 file is 0644
    def test_copy_keeps_the_mode(self):
        for mode in (0o755, 0o600, 0o444):
            source, copy = self.write(f"from{mode}", "text", mode), self.dir / f"to{mode}"
            self.assertEqual(self.run_tool("copy", source, copy), "4")
            self.assertEqual((copy.read_text(), self.mode(copy)), ("text", mode))

    def test_copy_over_a_file_keeps_that_files_mode(self):
        source, secret = self.write("a", "new"), self.write("secret", "old", 0o600)
        self.assertEqual(self.run_tool("copy", source, secret), "3")
        self.assertEqual((secret.read_text(), self.mode(secret)), ("new", 0o600))

    @unittest.expectedFailure  # the old content is gone, though nothing was copied
    def test_a_copy_that_fails_keeps_the_old_file(self):
        (self.dir / "folder").mkdir()
        old = self.write("old", "important")
        self.assertEqual(self.run_tool("copy", self.dir / "folder", old), "error IsDirectory")
        self.assertEqual(old.read_text(), "important")
        self.assertEqual(sorted(os.listdir(self.dir)), ["folder", "old"])

    def test_copy_writes_through_a_link(self):
        source, target = self.write("a", "new"), self.write("sub/target", "old")
        (self.dir / "link").symlink_to("sub/target")
        self.assertEqual(self.run_tool("copy", source, self.dir / "link"), "3")
        self.assertTrue((self.dir / "link").is_symlink())
        self.assertEqual(target.read_text(), "new")

    def test_copy_to_a_device_leaves_the_device(self):
        source = self.write("a", "text")
        self.assertEqual(self.run_tool("copy", source, "/dev/null"), "4")
        self.assertTrue(stat.S_ISCHR(os.stat("/dev/null").st_mode))

    # atomicWrite

    @unittest.expectedFailure  # a 0600 file becomes 0644, so others can read the secret
    def test_atomic_write_keeps_the_mode(self):
        for mode in (0o600, 0o640, 0o755):
            path = self.write(f"file{mode}", "old", mode)
            self.assertEqual(self.run_tool("atomicWrite", path, "new"), "")
            self.assertEqual((path.read_text(), self.mode(path)), ("new", mode))

    def test_atomic_write_uses_the_umask_for_a_new_file_and_a_given_mode_as_it_is(self):
        plain, new, secret = self.write("plain", mode=0o666), self.dir / "new", self.write("secret", mode=0o644)
        self.run_tool("atomicWrite", new, "text")
        umask = os.umask(0)
        os.umask(umask)
        self.assertEqual(self.mode(new), 0o666 & ~umask)
        self.run_tool("atomicWrite600", secret, "text")
        self.assertEqual((self.mode(secret), self.mode(plain)), (0o600, 0o666))

    @unittest.expectedFailure  # the link becomes a file, and the file it named keeps the old text
    def test_atomic_write_writes_through_links(self):
        target = self.write("sub/target", "old", 0o600)
        (self.dir / "sub/inner").symlink_to("target")
        (self.dir / "link").symlink_to("sub/inner")
        (self.dir / "absolute").symlink_to(target)
        for number, name in enumerate(("link", "absolute")):
            self.assertEqual(self.run_tool("atomicWrite", self.dir / name, f"new{number}"), "")
            self.assertTrue((self.dir / name).is_symlink())
            self.assertEqual((target.read_text(), self.mode(target)), (f"new{number}", 0o600))
        self.assertTrue((self.dir / "sub/inner").is_symlink())

    @unittest.expectedFailure  # the links become files
    def test_atomic_write_through_a_link_to_nothing_and_a_loop(self):
        (self.dir / "sub").mkdir()
        (self.dir / "dangling").symlink_to("sub/new")
        (self.dir / "loop").symlink_to("loop")
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "dangling", "text"), "")
        self.assertTrue((self.dir / "dangling").is_symlink())
        self.assertEqual((self.dir / "sub/new").read_text(), "text")
        self.assertRegex(self.run_tool("atomicWrite", self.dir / "loop", "text"), "^error ")
        self.assertTrue((self.dir / "loop").is_symlink())

    @unittest.expectedFailure  # the temporary file's name is longer than a name may be
    def test_atomic_write_to_the_longest_name(self):
        path = self.dir / ("n" * 255)
        self.assertEqual(self.run_tool("atomicWrite", path, "text"), "")
        self.assertEqual(path.read_text(), "text")

    def test_atomic_write_that_fails_leaves_nothing_behind(self):
        (self.dir / "folder").mkdir()
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "folder", "text"), "error IsDirectory")
        self.assertEqual(os.listdir(self.dir), ["folder"])
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "missing/file", "text"), "error NotFound")

    # createAll

    @unittest.expectedFailure  # makes `new` beside the link, not in the folder that `link/..` names
    def test_create_all_reads_the_path_as_the_system_does(self):
        (self.dir / "far/inner").mkdir(parents=True)
        (self.dir / "link").symlink_to("far/inner")
        self.assertEqual(self.run_tool("createAll", f"{self.dir}/link/../new/a\\b"), "")
        self.assertTrue((self.dir / "far/new/a\\b").is_dir())
        self.assertFalse((self.dir / "new").exists())


if __name__ == "__main__":
    unittest.main()
