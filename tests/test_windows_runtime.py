"""Classes of the Windows Runtime through the package that `btrc-build bind` makes of Windows' own metadata: texts, factories,
handlers of events, lists and arrays. The program is `tests/windows_runtime`.

It needs Windows itself, for Wine lacks most of these classes: the `bin` folder of a guest first on PATH, and BTRC_WINDOWS_LIVE.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

PROGRAM = Path(__file__).parent / "windows_runtime"
METADATA = ("Windows.Foundation.winmd", "Windows.Data.winmd", "Windows.Globalization.winmd")
FOLDER = "$env:windir\\System32\\WinMetadata"
SECONDS = 120
PRINTED = """\
Windows.Data.Json.JsonObject Gr\u00fc\u00dfe 42.5 {"name":"Gr\u00fc\u00dfe","count":42.5,"more":"set here"}
example.com 8443
refused with -2147024809
a CollectionChange.ItemInserted true, a CollectionChange.ItemChanged true, replaced true, 2
PropertyType.Rect 1 2 3.5 4
de-DE en-US ja-JP (1, true) (0, false)
2 2.5 [1.5,2.5]
[3, 1, 4, 1, 5] ["eins", "", "drei"]
left
"""


def metadata(folder: Path) -> None:
    """Copies Windows' own files with metadata into the folder."""
    if sys.platform == "win32":
        for name in METADATA:
            shutil.copy(Path(os.environ["windir"], "System32", "WinMetadata", name), folder)
        return
    with tempfile.TemporaryDirectory(prefix="btrc-nothing-") as nothing:
        for name in METADATA:
            command = f"[Convert]::ToBase64String([IO.File]::ReadAllBytes(\"{FOLDER}\\{name}\"))"
            said = subprocess.run(["bash", os.environ["BTRC_WINDOWS_LIVE"], "once", nothing, str(SECONDS), command],
                                  capture_output=True, check=True, timeout=2 * SECONDS).stdout
            (folder / name).write_bytes(base64.b64decode(said))


@unittest.skipUnless(real_headers.REAL_WINDOWS, "needs Windows, which a `wine` first on PATH stands for")
class TestWindowsRuntime(unittest.TestCase):
    def test_windows_own_classes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-winrt-", ignore_cleanup_errors=True) as root:
            folder, store = Path(root, "RuntimeChecks"), Path(root, "store")
            shutil.copytree(PROGRAM, folder, ignore=shutil.ignore_patterns("build", "Classes"))
            metadata(folder)
            with real_headers.system("windows", self) as sdk:
                compiler = native_sdks._script(Path(root, "cc"), sdk.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                    bound = subprocess.run([sys.executable, "-B", "-m", "btrc", "bind", folder, "--target", "windows", "--store", store],
                                           capture_output=True, text=True)
                    self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
                    # The numbers that Microsoft's rule gives for the interfaces of a list with texts.
                    classes = Path(folder, "Classes", "Classes.btrc").read_text()
                    self.assertIn("98b9acc1-4b56-532e-ac73-03d5291cca90", classes)
                    self.assertIn("e2fcc7c1-3bfc-5a0b-b2b0-72e769d1cb7e", classes)
                    result = build.build(folder, store, target="windows", processor=sdk.processor, jobs=4)
                self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
                sources = result.outputs or sorted(map(str, (folder / "build").rglob("*.c")))
                sdk.libraries += ("-lapi-ms-win-core-winrt-l1-1-0", "-lapi-ms-win-core-winrt-string-l1-1-0", "-lole32")
                program = sdk.link(sources, Path(root), "runtime.exe")
            done = real_headers.run_windows(self, program, Path(root), SECONDS)
        if done is not None:
            self.assertEqual((done.stdout, done.returncode), (PRINTED, 0), done.stderr)


if __name__ == "__main__":
    unittest.main()
