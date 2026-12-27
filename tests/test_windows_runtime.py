"""Classes of the Windows Runtime through the package that `btrc-build bind` makes of Windows' own metadata: texts, factories,
handlers of events, lists, arrays, and objects of the program around one of Windows. The programs are `tests/windows_runtime_*`.

It needs Windows itself, for Wine lacks most of these classes: the `bin` folder of a guest first on PATH, and BTRC_WINDOWS_LIVE.
"""

from __future__ import annotations

import functools
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

HERE = Path(__file__).parent
SECONDS = 120
CLASSES = """\
Windows.Data.Json.JsonObject Gr\u00fc\u00dfe 42.5 {"name":"Gr\u00fc\u00dfe","count":42.5,"more":"set here"}
example.com 8443
refused with -2147024809
a CollectionChange.ItemInserted true, a CollectionChange.ItemChanged true, replaced true, 2
PropertyType.Rect 1 2 3.5 4
0 objects for 10 texts, 11 changes, Gr\u00fc\u00dfe \U0001f600
de-DE en-US ja-JP (1, true) (0, false)
2 2.5 [1.5,2.5]
[3, 1, 4, 1, 5] ["eins", "", "drei"]
left
"""
OUTER = """\
Slider true -6 dB false 40 ["-3 dB"]
true
Windows.UI.Xaml.Controls.ContentControl two
of the object that was added
1 two
["nothing to one", "one to two"]
left
"""
WINDOW = """\
few rows are made: true
1 clicks, slider at 7
in the middle: true, true
after a row was added: 100001, true
Windows.UI.Xaml.Application
left
"""


@functools.cache
def metadata() -> dict[str, bytes]:
    """Windows' own files with the metadata that the programs' manifests name. One command of the guest gives all of them."""
    names = sorted({name for path in HERE.glob("windows_runtime_*/btrc.toml")
                    for each in tomllib.loads(path.read_text())["native"]["bindings"] for name in each.get("idl", ())})
    if sys.platform == "win32":
        return {name: Path(os.environ["windir"], "System32", "WinMetadata", name).read_bytes() for name in names}
    command = (f"tar -cf all.tar -C \"$env:windir\\System32\\WinMetadata\" {' '.join(names)}; "
               "$all = [IO.File]::ReadAllBytes(\"$pwd\\all.tar\"); [Console]::OpenStandardOutput().Write($all, 0, $all.Length)")
    with tempfile.TemporaryDirectory(prefix="btrc-nothing-") as nothing:
        for left in (2, 1, 0):  # Windows leaves a session hanging now and then, and takes three seconds otherwise
            try:
                said = subprocess.run(["bash", os.environ["BTRC_WINDOWS_LIVE"], "once", nothing, "40", command], check=True,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=80).stdout
                break
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
                print(f"copying the metadata: {error}", file=sys.stderr)
                if not left:
                    raise
    with tarfile.open(fileobj=io.BytesIO(said)) as pack:
        return {name: pack.extractfile(name).read() for name in names}


@unittest.skipUnless(real_headers.REAL_WINDOWS, "needs Windows, which a `wine` first on PATH stands for")
class TestWindowsRuntime(unittest.TestCase):
    def run_program(self, name: str, printed: str) -> str:
        """Binds, builds and runs one of the programs, compares what it prints, and returns the classes that `bind` wrote."""
        with tempfile.TemporaryDirectory(prefix="btrc-winrt-", ignore_cleanup_errors=True) as root:
            folder, store, place = Path(root, "Checks"), Path(root, "store"), Path(root, "run")
            shutil.copytree(HERE / name, folder, ignore=shutil.ignore_patterns("build", "Classes"))
            for path, text in metadata().items():
                (folder / path).write_bytes(text)
            place.mkdir()
            with real_headers.system("windows", self) as sdk:
                compiler = native_sdks._script(Path(root, "cc"), sdk.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                    bound = subprocess.run([sys.executable, "-B", "-m", "btrc", "bind", folder, "--target", "windows", "--store", store],
                                           capture_output=True, text=True)
                    self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
                    result = build.build(folder, store, target="windows", processor=sdk.processor, jobs=4)
                self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
                sources = result.outputs or sorted(map(str, (folder / "build").rglob("*.c")))
                sdk.libraries += ("-lapi-ms-win-core-winrt-l1-1-0", "-lapi-ms-win-core-winrt-string-l1-1-0", "-lole32", "-luser32")
                program = sdk.link(sources, place, "runtime.exe")
            for each in folder.glob("*.manifest"):  # Windows reads it beside a program that has none inside
                shutil.copy(each, place / f"{program.name}.manifest")
            done = real_headers.run_windows(self, program, place, SECONDS)
            if done is not None:
                self.assertEqual((done.stdout, done.returncode), (printed, 0), done.stderr)
            return Path(folder, "Classes", "Classes.btrc").read_text()

    def test_windows_own_classes(self) -> None:
        classes = self.run_program("windows_runtime_classes", CLASSES)
        # The numbers that Microsoft's rule gives for the interfaces of a list with texts.
        self.assertIn("98b9acc1-4b56-532e-ac73-03d5291cca90", classes)
        self.assertIn("e2fcc7c1-3bfc-5a0b-b2b0-72e769d1cb7e", classes)

    def test_an_object_around_one_of_windows(self) -> None:
        self.run_program("windows_runtime_outer", OUTER)

    def test_a_window_with_a_list_that_changes(self) -> None:
        self.run_program("windows_runtime_window", WINDOW)


if __name__ == "__main__":
    unittest.main()
