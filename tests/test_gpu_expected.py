"""BTRC_EXPECT_GPUS turns the skip of a test that finds no GPU into a failure that says what the driver wrote."""

from __future__ import annotations

import os
import subprocess
import unittest
from unittest import mock

from gpu_expected import needs_gpu, no_gpu
from test_stdlib_gpu_faults import vulkan_drivers

NOT_FOUND = "StateError: Direct3D 12 found no GPU that supports feature level 11.0\n"


def ended(errors: str, log: str = "") -> subprocess.CompletedProcess[str]:
    ran = subprocess.CompletedProcess([], 1, "", errors)
    ran.driver_log = log
    return ran


class ExpectedGpus(unittest.TestCase):
    def expect(self, names: str):
        return mock.patch.dict(os.environ, {"BTRC_EXPECT_GPUS": names})

    def test_a_missing_gpu_skips_a_test(self):
        for names in ("", "cuda, vulkan"):
            with self.expect(names), self.assertRaisesRegex(unittest.SkipTest, "^StateError: Direct3D 12 found no GPU"):
                needs_gpu(ended(NOT_FOUND))

    def test_a_missing_gpu_that_is_expected_fails_a_test(self):
        with self.expect("cuda, d3d12"), self.assertRaisesRegex(AssertionError, "names d3d12.*feature level 11.0\nerr:vkd3d: no device$"):
            needs_gpu(ended(NOT_FOUND, "err:vkd3d: no device"))
        with self.expect("lavapipe"), self.assertRaisesRegex(AssertionError, "names lavapipe"):
            needs_gpu(ended("StateError: Vulkan found no GPU\n"))

    def test_lavapipe_is_not_left_out_where_it_is_expected(self):
        with mock.patch("test_stdlib_gpu_faults.find_lavapipe", return_value=None):
            with self.expect("vulkan"):
                self.assertEqual(vulkan_drivers(), [None])
            with self.expect("vulkan,lavapipe"), self.assertRaisesRegex(AssertionError, "names lavapipe"):
                vulkan_drivers()

    def test_other_errors_are_left_to_the_test(self):
        with self.expect("d3d12"):
            needs_gpu(ended("StateError: the device is lost\n"))

    def test_a_name_that_no_test_knows_is_an_error(self):
        with self.expect("cuda,direct3d"), self.assertRaisesRegex(ValueError, "not direct3d$"):
            no_gpu("cuda", "found no NVIDIA driver with CUDA")


if __name__ == "__main__":
    unittest.main()
