"""What tools/declaration-readers finds in files that a test writes."""

import os
import tempfile
from dataclasses import replace
from pathlib import Path

import shared_tools  # noqa: F401
from btrc import bind_gen
from btrc.conventions import Convention
from declared import RawUnit, Rows


def found(conv: Convention, files: dict[str, str | bytes], names: tuple[str, ...] = ()) -> RawUnit:
    """The declarations in `files`, read as a binding with these names has them read."""
    with tempfile.TemporaryDirectory(prefix="btrc-test-") as folder:
        for name, content in files.items():
            (Path(folder) / name).write_bytes(content.encode() if isinstance(content, str) else content)
        paths = [str(Path(folder) / name) for name in files]
        parts = bind_gen.read_foreign(replace(conv, store=os.environ["BTRC_TOOL_STORE"]), list(names), paths)
    return RawUnit(*map(Rows, parts), parts=tuple(parts))
