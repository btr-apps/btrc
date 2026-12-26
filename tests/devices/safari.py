"""Safari in the iPhone's simulator, on a Mac with Xcode. It shows a page from a small server on this Mac."""

from __future__ import annotations

from pathlib import Path

from tests import real_headers

from . import HOME, Streams, alone
from .chrome import Web
from .iphone import PHONE, Simulator, xcrun
from .page import Page


class Safari(Web):
    def __init__(self, name: str):
        super().__init__(name)
        self.phone = Simulator("iphone")

    def missing(self) -> str:
        return self.phone.missing() or ("" if real_headers.zig() else "a program for the web needs zig")

    def running(self) -> bool:
        return self.phone.running()

    def start(self) -> None:
        self.phone.start()

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        with alone(HOME / "iphone/screen"), Page(program, arguments, room, variables) as page:
            xcrun("simctl", "openurl", PHONE, page.url)
            return page.result(timeout, streams, lambda: "Safari sent no result")


DEVICE = Safari
