"""The tests of `HTTPServer` over HTTP/1.1 and HTTP/2 again, with the same program built for Windows. It runs in Wine, and the other side is
this machine.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_server_windows
"""

from __future__ import annotations

import os
import subprocess
import unittest
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from unittest import mock

import test_net_http2_server
import test_net_http_server
from btrc.build import build
from tests import native_sdks, real_headers

START_SECONDS = 600


class OnWindows:
    """What makes the tests of a server run on Windows."""
    # Wine follows a link of this machine by itself, and tells no program that there is one.
    sees_links = False

    @classmethod
    def build(cls, name: str, main: str, copies: Mapping[str, Path] = MappingProxyType({}), profile: str = "") -> Path:
        """A script that runs the program in Wine."""
        test = cls()
        runner = real_headers.wine()
        if runner is None or real_headers.REAL_WINDOWS:
            real_headers.not_tested(f"{cls.__name__}: it needs Wine, whose programs can be reached from here")
            raise unittest.SkipTest("needs Wine")
        package = cls.package(name, main, copies)
        with real_headers.system("windows", test) as sdk:
            compiler = native_sdks._script(cls.tmp / "cc", sdk.compiler)
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                result = build(package, cls.tmp / "store", target="windows", jobs=4, profile=profile)
            if result.diagnostics:
                raise AssertionError("\n".join(map(str, result.diagnostics)))
            sources = result.outputs or sorted(map(str, (package / "build").rglob("*.c")))
            sdk.libraries += ("-lws2_32", "-lcrypt32")
            program = sdk.link(sources, cls.tmp, f"{name}.exe")
        environment = real_headers.wine_home(cls.tmp)
        cls.addClassCleanup(real_headers.end_wine, runner, environment)
        # The first run makes Wine's home, which takes a while.
        subprocess.run([Path(runner).with_name("wineboot"), "-i"], env=environment, timeout=START_SECONDS, check=True, capture_output=True)
        words = [f"{key}={value}" for key, value in environment.items()]
        return Path(native_sdks._script(cls.tmp / name / "run", ["env", *words, runner, str(program)]))


class TestHTTPServerOnWindows(OnWindows, test_net_http_server.TestHTTPServer):
    pass


class TestHTTP2ServerOnWindows(OnWindows, test_net_http2_server.TestHTTP2Server):
    pass


if __name__ == "__main__":
    unittest.main()
