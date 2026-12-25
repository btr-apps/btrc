"""What tools/declaration-readers finds in files that a test writes. The tool is built once for each process that runs
tests, or once for all of them in the store that BTRC_TOOL_STORE names."""

import atexit
import tempfile
from pathlib import Path

from btrc import bind_gen
from btrc.conventions import Convention, RawUnit

_store: list[str] = []


def found(conv: Convention, files: dict[str, str | bytes], names: tuple[str, ...] = ()) -> RawUnit:
    """The declarations in `files`, read as a binding with these names has them read."""
    if not _store:
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-tools-")
        atexit.register(folder.cleanup)
        _store.append(folder.name)
    with tempfile.TemporaryDirectory(prefix="btrc-test-") as folder:
        for name, content in files.items():
            (Path(folder) / name).write_bytes(content.encode() if isinstance(content, str) else content)
        return bind_gen.read_foreign(conv, _store[0], list(names), [str(Path(folder) / name) for name in files])
