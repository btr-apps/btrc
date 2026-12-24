"""Marks tests that need macOS: `@live_macos` binds and runs its frameworks, `@live_session` also needs a logged-in
user's services, and `@live_metal` needs the GPU.

A test that can't run here says so on the last lines of the output, after unittest's own `OK`, so a suite
that ran only on Linux never reads as if macOS had been tested. On a Mac a missing SDK is a failure, because
`nix develop` supplies one.
"""

from __future__ import annotations

import atexit
import functools
import os
import sys
import unittest

NOT_RUN: list[str] = []


def report() -> None:
    """Names each live macOS test that did not run, and why, on stderr."""
    print(f"\nNOT TESTED: {len(NOT_RUN)} live macOS test(s) did not run here:", *NOT_RUN,
          "Run them on a Mac: nix develop -c env PYTHONPATH=.:tests:engine/python BTRC_GUI_BACKGROUND=1 "
          "python3 -B -m unittest <name>", sep="\n  ", file=sys.stderr)


def _marked(test, beyond_nix: str = ""):
    @functools.wraps(test)
    def run(self):
        in_nix_build = bool(os.environ.get("NIX_BUILD_TOP")) and not os.environ.get("IN_NIX_SHELL")
        why = (f"needs macOS, not {sys.platform}" if sys.platform != "darwin"
               else f"needs {beyond_nix}, which a Nix build has not" if beyond_nix and in_nix_build else "")
        if why:
            if not NOT_RUN:
                atexit.register(report)
            NOT_RUN.append(f"{self.id()}: {why}")
            raise unittest.SkipTest(why)
        if not os.environ.get("SDKROOT"):
            self.fail("SDKROOT is not set, so macOS's frameworks can't be bound: run the tests through `nix develop`")
        test(self)
    return run


def live_macos(test):
    """A test that binds macOS's own headers and runs what they declare."""
    return _marked(test)


def live_session(test):
    """A test that also uses the services of a logged-in user, such as the pasteboard and the status bar."""
    return _marked(test, "a user's session")


def live_metal(test):
    """A test that runs on the Mac's GPU."""
    return _marked(test, "the GPU")
