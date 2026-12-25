"""One store for the parts of btrc that are btrc programs. Most tests have a store of their own, and without this each of
them would build the programs that it needs again. BTRC_TOOL_STORE can name one that several runs share.
"""

import atexit
import os
import tempfile

if "BTRC_TOOL_STORE" not in os.environ:
    STORE = tempfile.TemporaryDirectory(prefix="btrc-tools-", ignore_cleanup_errors=True)
    atexit.register(STORE.cleanup)
    os.environ["BTRC_TOOL_STORE"] = STORE.name
