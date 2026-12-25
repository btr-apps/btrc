"""One store for the parts of btrc that are btrc programs. Most tests have a store of their own, and without this each of
them would build the programs that it needs again. BTRC_TOOL_STORE can name one that several runs share.

And BTRC_SHARED_STORE can name one with the results of Library.Core, which shared_store.py makes. Builds read it and
never write it.
"""

import atexit
import os
import tempfile
import unittest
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
