"""What a test does when it finds no GPU of its kind. It is skipped, and it fails on a computer that is known to have one.

BTRC_EXPECT_GPUS names the GPUs that a run has to reach, for example `cuda,vulkan,lavapipe,d3d12`, or `metal` on a Mac:
`lavapipe` is Mesa's Vulkan driver for the CPU, and `d3d12` is Direct3D 12 on Windows or in Wine. Without it, a driver that
doesn't start only skips its tests, and the run still ends with OK.
"""

from __future__ import annotations

import os
import subprocess
import unittest
from typing import NoReturn

GPUS = ("metal", "cuda", "vulkan", "lavapipe", "d3d12")
# How each backend's own error for a computer without its GPU begins, and what may have been missing.
ERRORS = {"CUDA found no GPU": ("cuda",), "Vulkan found no GPU": ("vulkan", "lavapipe"), "Direct3D 12 found no GPU": ("d3d12",)}


def is_expected(gpu: str) -> bool:
    names = [name.strip() for name in os.environ.get("BTRC_EXPECT_GPUS", "").split(",") if name.strip()]
    if unknown := sorted({gpu, *names} - {*GPUS}):
        raise ValueError(f"BTRC_EXPECT_GPUS can name {', '.join(GPUS)}, not {', '.join(unknown)}")
    return gpu in names


def goes_without(gpu: str, why: str) -> None:
    """For a test that can do its other parts without `gpu`, or without a tool to build its program for it."""
    if is_expected(gpu):
        raise AssertionError(f"BTRC_EXPECT_GPUS names {gpu}, and this test didn't reach it: {why}")


def no_gpu(gpu: str, why: str) -> NoReturn:
    """Ends a test that can do nothing without `gpu`, or without a tool to build its program for it."""
    goes_without(gpu, why)
    raise unittest.SkipTest(why)


def needs_gpu(ran: subprocess.CompletedProcess[str]) -> None:
    """Ends the test if the program `ran` found no GPU. `ran.driver_log` can have what the driver wrote meanwhile."""
    for error, gpus in ERRORS.items():
        if error in ran.stderr:
            no_gpu(next(filter(is_expected, gpus), gpus[0]), "\n".join(filter(None, (ran.stderr.strip(), getattr(ran, "driver_log", "")))))
