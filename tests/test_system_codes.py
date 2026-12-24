"""The numbers of errors and signals that `Library.System` knows, against this machine and the headers of other systems.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_codes
"""

from __future__ import annotations

import sys
import unittest

from test_stdlib_system_net import _run_prog


class TestSystemCodes(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "these are numbers of Apple's systems")
    def test_an_error_of_apple_has_its_name(self):
        self.assertEqual(_run_prog("""import Library.System.Error;

void main() {
	Console.print(SystemError.fromErrno("connect", 39).message());
	Console.print(SystemError.kindFromErrno(39) == SystemErrorKind.InvalidPath);
	Console.print(SystemError.fromErrno("send", 40).message());
}
"""), ["connect: destination address required (code 39)", "true", "send: message too long (code 40)"])


if __name__ == "__main__":
    unittest.main()
