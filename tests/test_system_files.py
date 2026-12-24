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
import unittest.mock
from pathlib import Path

from btrc import build
from manifests import manifest

TOOL = r"""import Library.System.Directory;
import Library.System.Error;
import Library.System.File;
import Library.System.Path;
import Library.System.ProcessMetrics;

string kindOf(DirEntry entry) {
	return entry.isDirectory ? "folder" : entry.isFile ? "file" : entry.isSymlink ? "link" : "other";
}

void run(string command, string a, string b) {
	if (command == "removeAll") {
		Directory.removeAll(a);
	} else if (command == "walk") {
		for entry in Directory.walk(a) {
			Console.print(f"{entry.path} {kindOf(entry)}");
		}
	} else if (command == "walkAll") {
		for entry in Directory.walk(a, skipUnreadable = true) {
			Console.print(f"{entry.path} {kindOf(entry)}");
		}
	} else if (command == "seek") {
		File file = File.openRead(a);
		try {
			Console.print(file.seek(b.parseI64() || 0));
		} finally {
			file.close();
		}
	} else if (command == "readTo") {
		File.writeBytes(b, File.readBytes(a));
	} else if (command == "realPath") {
		Console.print(File.realPath(a));
	} else if (command == "readBytes") {
		MemoryRange<u8> bytes = File.readBytes(a);
		u64 sum = 0;
		for byte in bytes {
			sum = (sum * 31 + u64(byte)) & 0xFFFFFFFF;
		}
		Console.print(f"{bytes.length} {sum}");
	} else if (command == "readPeak") {
		i64 before = ProcessMetrics.sample().rssBytes;
		i64 length = File.readBytes(a).length;
		Console.print(f"{length} {ProcessMetrics.sample().peakRssBytes - before}");
	} else if (command == "hardLink") {
		File.hardLink(a, b);
	} else if (command == "createAll") {
		Directory.createAll(a);
	} else if (command == "copy") {
		Console.print(File.copy(a, b));
	} else if (command == "atomicWrite") {
		File.atomicWriteText(a, b);
	} else if (command == "atomicWrite600") {
		File.atomicWriteText(a, b, 0o600);
	} else if (command == "info") {
		FileInfo info = File.info(a);
		FileId id = File.id(a);
		Console.print(f"{info.size} {info.modifiedSec} {info.modifiedNsec} {id.volume} {id.file}");
	} else if (command == "sameFile") {
		File open = File.openRead(a);
		try {
			Console.print(open.fileId() == File.id(b));
		} finally {
			open.close();
		}
	} else if (command == "freeBytes") {
		Console.print(Directory.freeBytes(a));
	} else if (command == "tempDir") {
		Console.print(Directory.tempDir());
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
		case SystemErrorKind.PermissionDenied:
			return "PermissionDenied";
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
		Console.print(f"error {kindName(e.kind)}{args[1] == "walk" ? " " + e.path : ""}");
		return 2;
	} catch (OutOfMemory e) {
		Console.print(e.message());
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
        (package / "btrc.toml").write_text(
            manifest("FileTool", "Library.Core", "Library.System"))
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

    def test_a_backslash_is_part_of_a_name(self):
        self.assertEqual(self.run_tool("names", "d/x\\y"), "d x\\y d/x\\y false d|x\\y")
        self.assertEqual(self.run_tool("names", "\\x"), ". \\x \\x false \\x")
        self.assertEqual(self.run_tool("names", "C:\\x\\..\\y"), ". C:\\x\\..\\y C:\\x\\..\\y false C:\\x\\..\\y")

    def test_join_stays_in_the_folder_for_a_name_with_a_backslash(self):
        self.assertEqual(self.run_tool("join", "d", "\\foo"), "d/\\foo")
        self.assertEqual(self.run_tool("join", "d", "x\\y"), "d/x\\y")
        self.assertEqual(self.run_tool("join", "d\\e", "f"), "d\\e/f")
        self.assertEqual(self.run_tool("join", "d", "C:\\foo"), "d/C:\\foo")

    # removeAll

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

    def test_remove_all_of_a_link_removes_the_link(self):
        keep = self.write("keep/file", "outside")
        for given in ("link", "link/"):
            (self.dir / "link").symlink_to("keep")
            self.run_tool("removeAll", f"{self.dir}/{given}")
            self.assertFalse((self.dir / "link").is_symlink(), given)
            self.assertEqual(keep.read_text(), "outside", given)

    def test_remove_all_refuses_a_path_that_names_no_entry(self):
        keep = self.write("a/b/file", "outside")
        for given in ("a/b/.", "a/b/..", "a/b/../"):
            self.assertEqual(self.run_tool("removeAll", f"{self.dir}/{given}"), "error InvalidPath", given)
            self.assertEqual(keep.read_text(), "outside", given)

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

    @unittest.skipIf(os.geteuid() == 0, "root may do everything")
    def test_remove_all_says_what_it_may_not_remove(self):
        kept = self.write("d/locked/file")
        (self.dir / "d/closed").mkdir()
        (self.dir / "d/closed").chmod(0)  # empty, so nobody has to look into it
        kept.parent.chmod(0o500)
        self.addCleanup(lambda: kept.parent.exists() and kept.parent.chmod(0o700))
        self.assertEqual(self.run_tool("removeAll", self.dir / "d"), "error PermissionDenied")
        self.assertTrue(kept.exists())
        kept.parent.chmod(0o700)
        self.assertEqual(self.run_tool("removeAll", self.dir / "d"), "")
        self.assertFalse((self.dir / "d").exists())

    # copy

    def test_copy_onto_itself_keeps_the_file(self):
        path = self.write("a", "hello")
        (self.dir / "link").symlink_to("a")
        os.link(path, self.dir / "hard")
        for to in ("a", "link", "hard", "./a"):
            self.assertEqual(self.run_tool("copy", path, f"{self.dir}/{to}"), "5", to)
            self.assertEqual(path.read_text(), "hello", to)
        self.assertTrue((self.dir / "link").is_symlink())
        self.assertEqual(path.stat().st_nlink, 2)

    def test_copy_keeps_the_mode(self):
        for mode in (0o755, 0o600, 0o444):
            source, copy = self.write(f"from{mode}", "text", mode), self.dir / f"to{mode}"
            self.assertEqual(self.run_tool("copy", source, copy), "4")
            self.assertEqual((copy.read_text(), self.mode(copy)), ("text", mode))

    def test_copy_over_a_file_keeps_that_files_mode(self):
        source, secret = self.write("a", "new"), self.write("secret", "old", 0o600)
        self.assertEqual(self.run_tool("copy", source, secret), "3")
        self.assertEqual((secret.read_text(), self.mode(secret)), ("new", 0o600))

    def test_a_copy_that_fails_keeps_the_old_file(self):
        (self.dir / "folder").mkdir()
        old = self.write("old", "important")
        self.assertEqual(self.run_tool("copy", self.dir / "folder", old), "error IsDirectory")
        self.assertEqual(old.read_text(), "important")
        self.assertEqual(self.run_tool("copy", self.dir / "missing", old), "error NotFound")
        self.assertEqual(old.read_text(), "important")
        self.assertEqual(sorted(os.listdir(self.dir)), ["folder", "old"])

    @unittest.skipIf(os.geteuid() == 0, "root may do everything")
    def test_a_file_that_may_not_be_written_is_not_replaced(self):
        source, old = self.write("a", "new"), self.write("old", "important", 0o444)
        self.assertEqual(self.run_tool("copy", source, old), "error PermissionDenied")
        self.assertEqual(self.run_tool("atomicWrite", old, "new"), "error PermissionDenied")
        self.assertEqual((old.read_text(), self.mode(old)), ("important", 0o444))
        self.assertEqual(sorted(os.listdir(self.dir)), ["a", "old"])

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

    def test_atomic_write_through_a_link_to_nothing_and_a_loop(self):
        (self.dir / "sub").mkdir()
        (self.dir / "dangling").symlink_to("sub/new")
        (self.dir / "loop").symlink_to("loop")
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "dangling", "text"), "")
        self.assertTrue((self.dir / "dangling").is_symlink())
        self.assertEqual((self.dir / "sub/new").read_text(), "text")
        self.assertRegex(self.run_tool("atomicWrite", self.dir / "loop", "text"), "^error ")
        self.assertTrue((self.dir / "loop").is_symlink())

    def test_atomic_write_to_the_longest_name(self):
        path = self.dir / ("n" * 255)
        self.assertEqual(self.run_tool("atomicWrite", path, "text"), "")
        self.assertEqual(path.read_text(), "text")

    def test_atomic_write_that_fails_leaves_nothing_behind(self):
        (self.dir / "folder").mkdir()
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "folder", "text"), "error IsDirectory")
        self.assertEqual(os.listdir(self.dir), ["folder"])
        self.assertEqual(self.run_tool("atomicWrite", self.dir / "missing/file", "text"), "error NotFound")
        self.assertEqual(self.run_tool("atomicWrite", f"{self.dir}/new/", "text"), "error IsDirectory")
        self.assertEqual(os.listdir(self.dir), ["folder"])

    # createAll

    def test_create_all_reads_the_path_as_the_system_does(self):
        (self.dir / "far/inner").mkdir(parents=True)
        (self.dir / "link").symlink_to("far/inner")
        self.assertEqual(self.run_tool("createAll", f"{self.dir}/link/../new/a\\b"), "")
        self.assertTrue((self.dir / "far/new/a\\b").is_dir())
        self.assertFalse((self.dir / "new").exists())

    def test_the_temporary_folder_is_read_as_the_system_reads_it(self):
        with unittest.mock.patch.dict(os.environ, TMPDIR="link/..//"):
            self.assertEqual(self.run_tool("tempDir", ""), "link/..")

    # Reading

    def reads(self, path) -> bytes:
        """What the tool reads must be this: its length and a sum over its bytes."""
        content = Path(path).read_bytes()
        total = 0
        for byte in content:
            total = (total * 31 + byte) & 0xFFFFFFFF
        self.assertEqual(self.run_tool("readBytes", path), f"{len(content)} {total}")
        return content

    def test_read_files_of_every_size(self):
        for length in (0, 1, 16383, 16384, 16385, 100_000):
            with self.subTest(length):
                self.write("sized", os.urandom(length // 2 + 1).hex()[:length])
                self.assertEqual(len(self.reads(self.dir / "sized")), length)

    def test_reading_takes_the_memory_of_the_file_once(self):
        size = 64 * 2**20
        with (self.dir / "large").open("wb") as file:
            for _ in range(64):
                file.write(b"x" * 2**20)
        length, peak = map(int, self.run_tool("readPeak", self.dir / "large").split())
        self.assertEqual(length, size)
        self.assertGreater(peak, size // 2)
        self.assertLess(peak, size * 5 // 4)

    def test_read_what_tells_no_size(self):
        self.assertEqual(self.run_tool("readBytes", os.devnull), "0 0")
        if sys.platform == "linux":
            self.assertGreater(len(self.reads("/proc/version")), 10)
            self.assertGreater(len(self.reads("/proc/kallsyms")), 100_000)
        pipe = self.dir / "pipe"
        os.mkfifo(pipe)
        writer = threading.Thread(target=lambda: pipe.write_bytes(b"\1" * 200_000))
        writer.start()
        self.assertEqual(self.run_tool("readBytes", pipe).split()[0], "200000")
        writer.join()

    def test_read_a_file_that_grows_and_shrinks_meanwhile(self):
        path, largest, done = self.write("changing"), 8 * 2**20, threading.Event()

        def change():
            with path.open("r+b") as file:
                while not done.is_set():
                    for size in (1, largest, largest // 3, 0, largest // 2):
                        file.truncate(size)

        changing = threading.Thread(target=change)
        changing.start()
        try:
            for _ in range(20):
                self.assertLessEqual(int(self.run_tool("readBytes", path).split()[0]), 2 * largest)
        finally:
            done.set()
            changing.join()

    def test_a_file_larger_than_memory_is_an_error(self):
        path = self.write("huge")
        for exponent in range(60, 41, -1):
            try:
                os.truncate(path, 2**exponent)
                break
            except OSError:
                continue
        else:
            self.skipTest("this file system has no files of more than 2 TB")
        self.assertEqual(self.run_tool("readBytes", path), "out of memory")

    @unittest.skipUnless(sys.platform == "darwin", "one call takes any length elsewhere, and does what it can")
    def test_more_than_two_gigabytes_at_once(self):
        path = self.write("large")
        os.truncate(path, 2**31 + 5)
        self.assertEqual(self.run_tool("readTo", path, os.devnull), "")

    def test_seek_in_front_of_the_file(self):
        self.assertEqual(self.run_tool("seek", self.write("a"), "5"), "5")
        self.assertRegex(self.run_tool("seek", self.dir / "a", "-1"), "^error ")

    # Walking

    def tree(self):
        for name in ("top/a/x", "top/a/deep/y", "top/b", "top/.git/z"):
            self.write(name)
        (self.dir / "top/link").symlink_to("a")
        os.mkfifo(self.dir / "top/pipe")

    def test_walk(self):
        self.tree()
        self.assertEqual(self.run_tool("walk", "top").split("\n"), [
            "top/.git folder", "top/.git/z file", "top/a folder", "top/a/deep folder", "top/a/deep/y file",
            "top/a/x file", "top/b file", "top/link link", "top/pipe other"])
        self.assertEqual(self.run_tool("walk", "top/missing"), "error NotFound top/missing")
        self.assertEqual(self.run_tool("walk", "top/link"), "top/link/deep folder\ntop/link/deep/y file\ntop/link/x file")

    @unittest.skipIf(os.geteuid() == 0, "root may enter every folder")
    def test_walk_says_which_folder_it_may_not_enter(self):
        self.tree()
        for mode, lines in ((0o444, ["error PermissionDenied top/.git"]), (0, ["error PermissionDenied top"])):
            with self.subTest(oct(mode)):
                (self.dir / "top").chmod(mode)
                try:
                    self.assertEqual(self.run_tool("walk", "top").split("\n"), lines)
                    if mode:  # each unreadable folder is left out, but the first one is an error in any case
                        self.assertEqual(self.run_tool("walkAll", "top").split("\n"), [
                            "top/.git folder", "top/a folder", "top/b file", "top/link link", "top/pipe other"])
                finally:
                    (self.dir / "top").chmod(0o755)

    # Links

    def test_a_hard_link_to_a_link_names_the_link(self):
        self.write("file")
        (self.dir / "link").symlink_to("file")
        self.run_tool("hardLink", "link", "second")
        self.assertTrue((self.dir / "second").is_symlink())

    def test_the_real_path(self):
        self.write("a/b/file")
        (self.dir / "link").symlink_to("a/b")
        self.assertEqual(self.run_tool("realPath", "link/../b/./file"), os.path.realpath(self.dir / "a/b/file"))
        self.assertEqual(self.run_tool("realPath", "link"), os.path.realpath(self.dir / "a/b"))
        for missing in ("a/none", "", "none/.."):
            self.assertEqual(self.run_tool("realPath", missing), "error NotFound")

    @unittest.skipUnless(sys.platform == "darwin", "macOS marks what came from the internet")
    def test_a_copy_keeps_the_mark_of_the_internet(self):
        mark = "0081;65a00000;Safari;"
        source = self.write("saved", mode=0o444)
        source.chmod(0o644)
        subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", mark, source], check=True)
        source.chmod(0o444)
        self.write("there")
        for target in ("new", "there"):
            self.assertEqual(self.run_tool("copy", source, self.dir / target), "1")
            shown = subprocess.run(["/usr/bin/xattr", "-p", "com.apple.quarantine", self.dir / target], capture_output=True, text=True)
            self.assertEqual(shown.stdout.strip(), mark)

    # Facts about files

    def test_a_time_before_1970(self):
        path = self.write("old")
        os.utime(path, ns=(0, -1_500_000_000))
        self.assertEqual(self.run_tool("info", path).split()[1:3], ["-2", "500000000"])

    def test_info_has_nanoseconds_and_the_identity(self):
        path = self.write("a", "hello")
        os.utime(path, ns=(0, 1_700_000_000_123_456_789))
        facts = path.stat()
        self.assertEqual(self.run_tool("info", path), f"5 1700000000 {facts.st_mtime_ns % 10**9} {facts.st_dev} {facts.st_ino}")
        self.assertGreater(facts.st_mtime_ns % 10**9, 0)

    def test_names_of_one_file_have_one_identity(self):
        path, other = self.write("a"), self.write("b")
        os.link(path, self.dir / "hard")
        (self.dir / "link").symlink_to("hard")
        self.assertEqual(self.run_tool("sameFile", path, self.dir / "link"), "true")
        self.assertEqual(self.run_tool("sameFile", path, other), "false")

    def test_free_bytes(self):
        def free():
            volume = os.statvfs(self.dir)
            return volume.f_bavail * volume.f_frsize

        before, told, after = free(), int(self.run_tool("freeBytes", self.dir)), free()
        slack = 2**30  # others write to the disk meanwhile
        self.assertTrue(min(before, after) - slack <= told <= max(before, after) + slack, (before, told, after))
        self.assertEqual(self.run_tool("freeBytes", self.dir / "missing"), "error NotFound")


if __name__ == "__main__":
    unittest.main()
