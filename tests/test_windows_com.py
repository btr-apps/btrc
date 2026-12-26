"""An object of a btrc program with several COM interfaces, `tests/windows_com_object`, asked as C asks it."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

SECONDS = 120
PRINTED = """\
2 references: the program's, and this one
6 with both parts, asked 2 times
the same from everywhere: true, in 3 places, 18 references
pattern 10014, focused 1, 6 references
no such interface: -2147467262
3 after the program has let go
nobody is there any more: -2147220991
still the same: true, 4 and 3
1 at the end
"""


class TestWindowsCom(unittest.TestCase):
    def test_one_object_with_three_interfaces(self) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-com-", ignore_cleanup_errors=True) as root:
            folder = Path(root, "ComObject")
            shutil.copytree(Path(__file__).parent / "windows_com_object", folder, ignore=shutil.ignore_patterns("build"))
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    result = build.build(folder, Path(root, "store"), target="windows", processor=sdk.processor, jobs=4)
                self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
                sources = result.outputs or sorted(map(str, (folder / "build").rglob("*.c")))
                program = sdk.link(sources, Path(root), "object.exe")
            done = real_headers.run_windows(self, program, Path(root), SECONDS)
            if done is not None:
                self.assertEqual((done.stdout.replace("\r\n", "\n"), done.returncode), (PRINTED, 0), done.stderr)


if __name__ == "__main__":
    unittest.main()
