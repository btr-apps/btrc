"""One store for the parts of btrc that are btrc programs. Most tests have a store of their own, and without this each of
them would build the programs that it needs again. BTRC_TOOL_STORE can name one that several runs share.

And BTRC_SHARED_STORE can name one with the results of Library.Core, which shared_store.py makes. Builds read it and
never write it.
"""

import atexit
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if "BTRC_TOOL_STORE" not in os.environ:
    STORE = tempfile.TemporaryDirectory(prefix="btrc-tools-", ignore_cleanup_errors=True)
    atexit.register(STORE.cleanup)
    os.environ["BTRC_TOOL_STORE"] = STORE.name


def own_store(test: unittest.TestCase) -> None:
    """For a test of the store itself: its builds find nothing in a shared store."""
    without = mock.patch.dict(os.environ)
    without.start()
    test.addCleanup(without.stop)
    os.environ.pop("BTRC_SHARED_STORE", None)


def thread_sanitizer(test: unittest.TestCase, folder: Path):
    """Inside of `with`, builds have ThreadSanitizer. It writes a compiler for that in `folder`, and skips the test if none
    here makes a program that runs with it."""
    source, probe = folder / "probe.c", folder / "probe"
    source.write_text("int main(void) { return 0; }\n")
    # Apple's own compiler looks for its SDK in these variables, which the development shell points elsewhere.
    for number, compiler in enumerate(("cc", "clang", "env -u DEVELOPER_DIR -u SDKROOT /usr/bin/clang")):
        wrapper = folder / f"tsan-{number}"
        # With ThreadSanitizer, gcc no longer sees that the end of `JSONTape.toValue` can't be reached.
        wrapper.write_text(f'#!/bin/sh\nexec {compiler} -fsanitize=thread -g "$@" -Wno-error=return-type\n')
        wrapper.chmod(0o755)
        if not subprocess.run([wrapper, source, "-o", probe], capture_output=True).returncode and (
                not subprocess.run([probe], capture_output=True).returncode):
            return mock.patch.dict(os.environ, BTRC_CC=str(wrapper))
    test.skipTest("no compiler here makes a program that runs with ThreadSanitizer")
