"""What a program that goes on says first. A server of a test prints the port that it listens on, which also arrives from a phone at once."""

import os
import select
import subprocess
import time


def first_line(process: subprocess.Popen, seconds: float = 300) -> str:
    """The first line that `process` prints. What comes after it stays for `communicate`. A program that ends without a line, or that says
    nothing for so long, is an error with its messages."""
    said, end = b"", time.monotonic() + seconds
    while not said.endswith(b"\n"):
        if select.select([process.stdout], [], [], max(0, end - time.monotonic()))[0]:
            each = os.read(process.stdout.fileno(), 1)
            if each:
                said += each
                continue
        process.kill()
        raise AssertionError(f"the program said {said!r} and no whole line: {process.communicate()[1]!r}")
    return said.decode().strip()
