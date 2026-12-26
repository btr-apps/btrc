"""One store for the parts of btrc that are btrc programs. Most tests have a store of their own, and without this each of
them would build the programs that it needs again. BTRC_TOOL_STORE can name one that several runs share.

And BTRC_SHARED_STORE can name one with the results of Library.Core, which shared_store.py makes. Builds read it and
never write it.
"""

import atexit
import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

if "BTRC_TOOL_STORE" not in os.environ:
    STORE = tempfile.TemporaryDirectory(prefix="btrc-tools-", ignore_cleanup_errors=True)
    atexit.register(STORE.cleanup)
    os.environ["BTRC_TOOL_STORE"] = STORE.name

# A sanitizer ends a program that asks for more memory than there is, unless this has it answer as the system does.
for name in ("ASAN_OPTIONS", "TSAN_OPTIONS"):
    os.environ[name] = f"allocator_may_return_null=1:{os.environ.get(name, '')}"


def for_one_line(arguments: list[str], together: int = 1) -> Iterator[list[str]]:
    """The arguments in parts that each fit into one command line, which has at most 32767 characters on Windows. `together` neighbours
    stay in one part."""
    part, length = [], 0
    for at in range(0, len(arguments), together):
        next_ones = arguments[at:at + together]
        size = sum(len(subprocess.list2cmdline([each])) + 1 for each in next_ones)
        if part and length + size > 32000:  # the program's own path is in the line too
            yield part
            part, length = [], 0
        part, length = part + next_ones, length + size
    yield part


def memory_of(process: subprocess.Popen) -> bytes:
    """What a program has in the memory that it can write. tests/devices/suite.py asks the device instead."""
    return memory_on_linux(process.pid)


def memory_on_linux(process: int) -> bytes:
    held = b""
    with open(f"/proc/{process}/mem", "rb") as opened:
        for line in Path(f"/proc/{process}/maps").read_text().splitlines():
            start, end = (int(address, 16) for address in line.split()[0].split("-"))
            if "rw" in line.split()[1]:
                opened.seek(start)
                with contextlib.suppress(OSError):
                    held += opened.read(end - start)
    return held


KEEP = """#include <stdlib.h>
#ifdef _WIN32
#include <malloc.h>
#endif
static inline void btrc_test_keeps(void *given) { (void)given; }
#define free btrc_test_keeps
#define _aligned_free btrc_test_keeps
// As with a sanitizer, the program has its memory from another heap than btrc's, whose own `free` has this name too.
#define btrc__heap_brought__
"""


def nothing_given_back(folder: Path):
    """Inside of `with`, builds make programs that give no memory back. So everything that such a program doesn't wipe stays in its memory
    on every system, whatever the allocator there does with what it gets back."""
    header = folder / "keep.h"
    header.write_text(KEEP)
    return mock.patch.dict(os.environ, BTRC_CC=f"{os.environ.get('BTRC_CC') or 'cc'} -include {header}")


def own_store(test: unittest.TestCase) -> None:
    """For a test of the store itself: its builds find nothing in a shared store."""
    without = mock.patch.dict(os.environ)
    without.start()
    test.addCleanup(without.stop)
    os.environ.pop("BTRC_SHARED_STORE", None)


def thread_sanitizer(test: unittest.TestCase, folder: Path):
    """Inside of `with`, builds have ThreadSanitizer. It writes a compiler for that in `folder`, and skips the test if none
    here makes a program that runs with it."""
    return _sanitizer(test, folder, "thread")


def address_sanitizer(test: unittest.TestCase, folder: Path):
    """The same with AddressSanitizer."""
    return _sanitizer(test, folder, "address")


def _sanitizer(test: unittest.TestCase, folder: Path, kind: str):
    source, probe = folder / "probe.c", folder / "probe"
    source.write_text("int main(void) { return 0; }\n")
    # Apple's own compiler looks for its SDK in these variables, which the development shell points elsewhere. It comes first,
    # since on macOS 27 a program with another one's sanitizer crashes or hangs before its `main`.
    compilers = ("env -u DEVELOPER_DIR -u SDKROOT /usr/bin/clang",) if sys.platform == "darwin" else ()
    for number, compiler in enumerate((*compilers, "cc", "clang")):
        wrapper = folder / f"{kind}-sanitizer-{number}"
        # With a sanitizer, gcc no longer sees that the end of `JSONTape.toValue` can't be reached.
        wrapper.write_text(f'#!/bin/sh\nexec {compiler} -fsanitize={kind} -g "$@" -Wno-error=return-type\n')
        wrapper.chmod(0o755)
        if not subprocess.run([wrapper, source, "-o", probe], capture_output=True).returncode and _runs(probe):
            return mock.patch.dict(os.environ, BTRC_CC=str(wrapper))
    test.skipTest(f"no compiler here makes a program that runs with -fsanitize={kind}")


def _runs(probe: Path) -> bool:
    try:
        return not subprocess.run([probe], capture_output=True, timeout=60).returncode
    except subprocess.TimeoutExpired:
        return False


def without_sanitizer(reason: str) -> None:
    """Skips a test, or a class in its setUpClass, that fails because of the sanitizer alone, if the compiler that BTRC_CC
    names adds one for addresses or threads."""
    compiler = os.environ.get("BTRC_CC")
    if not compiler:
        return
    names = " || ".join(f"defined(__SANITIZE_{name.upper()}__) || __has_feature({name}_sanitizer)" for name in ("address", "thread"))
    asked = f"#ifndef __has_feature\n#define __has_feature(name) 0\n#endif\n#if {names}\nsanitized\n#endif\n"
    said = subprocess.run([compiler, "-E", "-x", "c", "-"], input=asked, capture_output=True, text=True).stdout
    if "sanitized" in said.splitlines():
        raise unittest.SkipTest(f"a sanitizer is on: {reason}")
