"""What live reload can patch in a running program, and what it can't.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_live_reload
"""

import time
import unittest

from btrc import live
from test_build import Workspace

COUNTED = "public class Box { public i64 n = 0; }\npublic i64 version() { Box box = Box(); return box.n + %d; }\n"


class LiveReload(unittest.TestCase):
    def edited(self, first: str, second: str, *lines: str) -> tuple[live.LiveSession, int]:
        """Starts a program with a module `LiveMod`, edits the module while it runs, and gives the process that
        it had at first."""
        ws = Workspace(self, "Gallery")
        ws.write("LiveMod.btrc", first)
        ws.main(*lines, before="import Gallery.LiveMod;\nimport Library.Core.Runtime;\n\n")
        session = live.LiveSession(ws.package, ws.store, ws.language)
        self.addCleanup(session.stop)
        self.assertEqual(session.start(), [])
        before = session.proc.pid
        time.sleep(0.2)
        ws.write("LiveMod.btrc", second)
        self.assertEqual(session.poll(), (True, []))
        return session, before

    def test_a_patch_that_makes_objects(self):
        """It counts its allocations in the program's own thread-local storage."""
        session, before = self.edited(
            COUNTED % 1, COUNTED % 2, "i64 last = 0;", "i64 before = 0;", "i64 each = 0;", "while (last != 2) {",
            "\tbefore = Runtime.allocationCount();", "\ti64 now = version();", "\teach = Runtime.allocationCount() - before;",
            "\tif (now != last) { Console.print(now); Console.print(each); }", "\tlast = now;", "}")
        self.assertEqual((session.proc.wait(timeout=20), session.proc.pid), (0, before))
        self.assertEqual(session.stop(), ("1\n1\n2\n1\n", ""))


if __name__ == "__main__":
    unittest.main()
