"""Exercise the production callback table through a fake Windows API, with no live sync root."""

import os
import subprocess
import sys
from pathlib import Path

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import NativeBindingPackage, ProviderSources
from tests.harness.runner import TargetEnvironment, TargetRows
from tests.harness.toolchains import configured_c_compiler
from tests.unit.python.windows_evidence_fixtures import windows_toolchain

ROOT = Path(__file__).resolve().parents[3]
PROVIDER = ROOT / "src/stdlib/System/CloudFiles/Windows"
PROBE = ROOT / "tests/native/cloud_files"


def test_cloud_callbacks(tmp_path):
    driver = ["/usr/bin/clang"] if sys.platform == "darwin" else configured_c_compiler()
    binary = tmp_path / "callbacks"
    # The local fixture supplies the OS adapter. Keep the rest of the
    # provider's translation units in sync with the compiler's link plan.
    units = ProviderSources.of("windows-x86_64", "System/CloudFiles/Windows/CloudFileProvider.btrc")
    portable = [source for source in units.sources if source.name != "Win32.c"]
    subprocess.run(
        [
            *driver,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pthread",
            "-I",
            PROVIDER,
            PROBE / "Callbacks.c",
            *portable,
            "-o",
            binary,
        ],
        check=True,
        timeout=60,
    )
    subprocess.run([binary], check=True, timeout=10)


def test_cloud_files_contract(immutable_btrcc, tmp_path):
    NativeBindingPackage.require_reader()
    label = "windows-x86_64"
    toolchain = windows_toolchain(label)
    with TargetEnvironment(TargetRows.row(label), toolchain, tmp_path / "target").applied():
        outputs = []
        for frontend, command in (
            ("selfhost", [immutable_btrcc]),
            ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ):
            generated, plan = tmp_path / f"{frontend}.c", tmp_path / f"{frontend}.json"
            subprocess.run(
                [
                    *command,
                    "--strict-imports",
                    "--target",
                    label,
                    "--no-cache",
                    "--emit-link-plan",
                    plan,
                    PROBE / "Contract.btrc",
                    "-o",
                    generated,
                ],
                cwd=ROOT,
                env=os.environ,
                check=True,
                timeout=120,
            )
            outputs.append(generated.read_bytes())
        assert outputs[0] == outputs[1]
        NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=tmp_path / "cloud.exe")
