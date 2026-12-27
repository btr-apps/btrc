"""Chrome without a window: `chrome` draws with this computer's GPU, and `chrome-swiftshader` with SwiftShader, which is a
GPU in software. A program has threads there. In `chrome-one-thread` it has none, as in a page that the browser doesn't
isolate. Each run has a browser and a profile of its own, never the person's. A page that asks for the microphone or the
camera gets made-up ones, which beep and show a clock.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests import real_headers, web_chrome

from . import HOME, ROOT, Device, Streams, alone, script
from .page import Page

VULKAN = "--enable-features=Vulkan,DefaultANGLEVulkan,VulkanFromANGLE", "--use-angle=vulkan"
GPUS = {"chrome": VULKAN, "chrome-one-thread": VULKAN,
        "chrome-swiftshader": ("--use-webgpu-adapter=swiftshader", "--enable-unsafe-swiftshader", "--use-angle=swiftshader")}

# What Chrome calls the words of `[app.asks]`. It has none for photos, which a page gets only from a person who chooses them.
PERMISSIONS = {"microphone": "microphone", "camera": "camera", "location": "geolocation", "notifications": "notifications"}


class Web(Device):
    target, processor, shares_files = "web", "wasm32_threads", True  # the page asks its server for files
    lacks = {"Network": "a page has no sockets"}

    def __init__(self, name: str):
        super().__init__(name)
        self.processor = "wasm32" if name.endswith("-one-thread") else self.processor

    def compiler(self) -> tuple[list[str], Path | None]:
        program, headers = real_headers.zig()
        with alone(HOME / "web-headers.lock"):
            if not (HOME / "web-headers/include/stdio.h").exists():
                real_headers._together(real_headers.WASI_PARTS, headers, HOME / "web-headers")
        threads = ["-mcpu=generic+atomics+bulk_memory"] if self.processor == "wasm32_threads" else []
        return [str(program), "cc", "-target", "wasm32-wasi-musl", *threads], HOME / "web-headers"

    def bundled(self, package: Path, out: Path) -> Path:
        """The program in the folder that `btrc-build bundle` makes of a package for a web server."""
        self.home.mkdir(parents=True, exist_ok=True)
        command, headers = self.compiler()
        given = {"PYTHONPATH": str(ROOT / "engine/python"), "BTRC_CC": script(self.home / "cc", command), "SDKROOT": str(headers),
                 "ZIG_GLOBAL_CACHE_DIR": str(HOME / "zig"), "ZIG_LOCAL_CACHE_DIR": str(HOME / "zig")}
        store = os.environ.get("BTRC_DEVICES_STORE") or HOME / "store"
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "bundle", package, "--target", self.target, "--processor", self.processor,
                               "--store", store, "--out", out], env={**os.environ, **given}, capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(f"{package.name} makes no bundle for {self.name}:\n{done.stdout}{done.stderr}")
        return out / "program.wasm"


class Browser(Web):
    says_no_to = PERMISSIONS

    def missing(self) -> str:
        return "there is no Chrome" if web_chrome.find_chrome() is None else "" if real_headers.zig() else "a program for the web needs zig"

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        os.environ.setdefault("BTRC_CHROME_HOME", str(HOME))
        made_up = ["--use-fake-device-for-media-stream"] if {"microphone", "camera"} & self.asks.keys() else []
        gpu = () if GPUS[self.name] is VULKAN and sys.platform == "darwin" else GPUS[self.name]  # Metal needs no words
        with (Page(program, arguments, room, variables, memory=4 << 30) as page,
              web_chrome.Chrome(1000, 700, 1.0, timeout + 60, "--enable-unsafe-webgpu", *gpu, *made_up) as chrome):
            for word in self.asks.keys() & PERMISSIONS.keys():
                chrome.send("Browser.setPermission", permission={"name": PERMISSIONS[word]}, origin="/".join(page.url.split("/")[:3]),
                            setting="denied" if word in self.refuses else "granted")
            chrome.take_keys()
            chrome.open(page.url)
            return page.result(timeout, streams, chrome.told)


DEVICE = Browser
