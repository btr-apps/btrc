"""Build the Windows compatibility probe for the native job and its CRT variants."""

import shutil
import subprocess
import sys
from pathlib import Path

from tests.harness.native import ProviderSources
from tests.harness.toolchains import ZIG_CROSS_COMPILE_TIMEOUT


def build(zig: str, output: Path, declarations: list[str]) -> None:
    package = Path(__file__).resolve().parent
    include = package.parents[2] / "src/runtime/windows-posix"
    plan = ProviderSources.fixture(package, "windows-x86_64", "WinCompat.btrc")
    subprocess.run(
        [
            zig,
            "cc",
            "-target",
            "x86_64-windows-gnu",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-I",
            str(include),
            *declarations,
            "-include",
            str(include / "btrc_win_compat.h"),
            *map(str, plan.sources),
            "-o",
            str(output),
        ],
        check=True,
        timeout=ZIG_CROSS_COMPILE_TIMEOUT,
    )


if __name__ == "__main__":
    build(shutil.which("zig") or "zig", Path(sys.argv[1]), [])
