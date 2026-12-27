"""Firefox without a window. A program has threads there, and in `firefox-one-thread` it has none, as in a page that the browser doesn't
isolate. Each run has a browser and a profile of its own, never the person's.
"""

from __future__ import annotations

import os
from pathlib import Path

from tests import real_headers, web_firefox

from . import HOME, Streams
from .chrome import Web
from .page import Page


class Firefox(Web):
    def missing(self) -> str:
        return "there is no Firefox" if web_firefox.find_firefox() is None else "" if real_headers.zig() else "a program for the web needs zig"

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        os.environ.setdefault("BTRC_CHROME_HOME", str(HOME))
        with Page(program, arguments, room, variables, memory=4 << 30) as page, web_firefox.Firefox(1000, 700, 1.0, timeout + 60) as firefox:
            firefox.take_keys()
            firefox.open(page.url)
            return page.result(timeout, streams, firefox.told)


DEVICE = Firefox
