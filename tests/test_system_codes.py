"""The numbers of errors and signals that `Library.System` knows, against this machine and the headers of other systems.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_codes
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import real_headers
from tests.test_stdlib_system_net import _run_prog

SYSTEM = Path(__file__).parents[1] / "stdlib" / "System"
HERE = "darwin" if sys.platform == "darwin" else "linux"


class TestSystemCodes(unittest.TestCase):
    def agrees(self, system: str, header: str, numbers: dict[str, int]) -> None:
        """Compiles a file that says which number each name in `header` has, for this machine or for another system."""
        self.assertGreater(len(numbers), 15)
        with self.subTest(system=system, header=header), tempfile.TemporaryDirectory(prefix="btrc-codes-") as folder:
            source = Path(folder) / "codes.c"
            source.write_text(f"#include <{header}>\n" + "".join(
                f'_Static_assert({name} == {number}, "{name}");\n' for name, number in numbers.items()))
            if system == "here":
                done = subprocess.run([os.environ.get("BTRC_CC", "cc"), "-c", source, "-o", source.with_suffix(".o")],
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
            else:
                for processor in real_headers.PROCESSORS:
                    with real_headers.system(system, self, processor) as headers:
                        headers.compile([str(source)], Path(folder))

    def test_an_errno_has_the_number_that_the_headers_give_it(self):
        *rows, last = _run_prog("""import Library.Core.Errors.ErrorCodes;
import Library.Core.Errors.HostErrors;

@realtime i64 wrongKinds(ErrorPlatform here) {
	i64 wrong = 0;
	for (i32 code = 0; code < 4096; code += 1) {
		wrong += hostErrorFacts(code).kind == errorFacts(here, code).kind ? 0 : 1;
	}
	return wrong;
}

void main() {
	for (i32 code = 0; code < 4096; code += 1) {
		Console.print(f"posix {errorFacts(ErrorPlatform.Posix, code).symbol} {code}");
		Console.print(f"linux {errorFacts(ErrorPlatform.Linux, code).symbol} {code}");
		Console.print(f"darwin {errorFacts(ErrorPlatform.Apple, code).symbol} {code}");
	}
	Console.print(f"{wrongKinds(ErrorPlatform.HERE)} wrong");
}
""".replace("HERE", HERE.title()))
        self.assertEqual(last, "0 wrong")
        numbers = {"posix": {}, "linux": {}, "darwin": {}}
        for platform, symbol, code in map(str.split, rows):
            if symbol != "UNKNOWN":
                self.assertNotIn(symbol, numbers[platform])
                numbers[platform][symbol] = int(code)
        self.agrees("here", "errno.h", numbers[HERE])
        self.agrees("linux", "errno.h", numbers["linux"])
        self.agrees("android", "errno.h", numbers["linux"])
        self.agrees("windows", "errno.h", numbers["posix"])

    def test_a_signal_has_the_number_that_the_headers_give_it(self):
        signals = [name for name in re.findall(r"SIG[A-Z0-9]+(?= = )", (SYSTEM / "Signal.btrc").read_text())]
        lines = _run_prog(f"""import Library.System.TargetOS;
import Library.System.Process;
import Library.System.Signal;

void main() {{
	for sig in [{", ".join(f"Signal.{name}" for name in signals)}] {{
		Console.print(f"{{Process.signalName(sig)}} {{Process.signalNumber(sig)}} {{Process.signalNumberForOS(TargetOS.Linux, sig)}} {{Process.signalNumberForOS(TargetOS.MacOS, sig)}}");
	}}
}}
""")
        self.assertEqual([line.split()[0] for line in lines], signals)
        here, linux, apple = ({line.split()[0]: int(line.split()[column]) for line in lines} for column in (1, 2, 3))
        self.assertEqual(here, apple if HERE == "darwin" else linux)
        self.agrees("here", "signal.h", here)
        self.agrees("linux", "signal.h", linux)
        self.agrees("android", "signal.h", linux)

    @unittest.skipUnless(sys.platform == "darwin", "these are numbers of Apple's systems")
    def test_an_error_of_apple_has_its_name(self):
        self.assertEqual(_run_prog("""import Library.Core.Errors.ErrorCodes;
import Library.Core.Errors.HostErrors;

void main() {
	Console.print(PlatformError("connect", 39).message());
	Console.print(hostErrorFacts(39).kind == ErrorKind.InvalidPath);
	Console.print(PlatformError("send", 40).message());
}
"""), ["connect: destination address required (code 39)", "true", "send: message too long (code 40)"])


if __name__ == "__main__":
    unittest.main()
