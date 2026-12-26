"""Chrome without a window: `chrome` draws with this computer's GPU, and `chrome-swiftshader` with SwiftShader, which is a
GPU in software. Each run has a browser and a profile of its own, never the person's.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from tests import real_headers, web_chrome

from . import HOME, Device, Streams, alone
from .page import Page

GPUS = {"chrome": ("--enable-features=Vulkan,DefaultANGLEVulkan,VulkanFromANGLE", "--use-angle=vulkan"),
        "chrome-swiftshader": ("--use-webgpu-adapter=swiftshader", "--enable-unsafe-swiftshader", "--use-angle=swiftshader")}


class Web(Device):
    target, has_files = "web", False

    def compiler(self) -> tuple[list[str], Path | None]:
        program, headers = real_headers.zig()
        with alone(HOME / "web-headers.lock"):
            if not (HOME / "web-headers/include/stdio.h").exists():
                real_headers._together(("wasm-wasi-musl", "generic-musl"), headers, HOME / "web-headers")
        return [str(program), "cc", "-target", "wasm32-wasi-musl"], HOME / "web-headers"


class Browser(Web):
    def missing(self) -> str:
        return "there is no Chrome" if web_chrome.find_chrome() is None else "" if real_headers.zig() else "a program for the web needs zig"

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        os.environ.setdefault("BTRC_CHROME_HOME", str(HOME))
        gpu = () if self.name == "chrome" and sys.platform == "darwin" else GPUS[self.name]  # Metal needs no words
        with (Page(program, arguments) as page,
              web_chrome.Chrome(1000, 700, 1.0, timeout + 60, "--enable-unsafe-webgpu", *gpu) as chrome):
            chrome.open(page.url)
            return page.result(timeout, streams, chrome.told)


DEVICE = Browser
