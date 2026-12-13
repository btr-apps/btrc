"""Exercise the Android bridge with a local NDK test library and compile WIC."""

import os
import subprocess
import sys
from pathlib import Path

from tests.harness.native import ProviderSources
from tests.unit.python.test_stdlib_platform_gaps_runtime import STRICT_C11, _zig_path

ROOT = Path(__file__).resolve().parents[3]
IMAGE = ROOT / "src" / "stdlib" / "Media" / "Image"
PROBE = ROOT / "tests" / "native" / "image" / "AndroidDecodeProbe.c"


def test_windows_wic_target(tmp_path: Path) -> None:
    sources = ProviderSources.of("windows-x86_64", "Media/Image/Windows/SystemImageDecoderProvider.btrc").sources
    assert sources
    for index, source in enumerate(sources):
        command = [_zig_path(), "cc", "-target", "x86_64-windows-gnu", *STRICT_C11, "-c", str(source)]
        subprocess.run([*command, "-o", str(tmp_path / f"wic-{index}.o")], check=True, timeout=180)


def test_android_decoder_target_and_ownership(tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")
    flags = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG"]
    shared = "-dynamiclib" if sys.platform == "darwin" else "-shared"
    library = tmp_path / "libjnigraphics.so"
    api = [*flags, shared, "-fPIC", "-DTEST_IMAGE_NDK", str(PROBE), "-o", str(library)]
    subprocess.run(api, check=True, timeout=90)
    android = IMAGE / "Android"
    sources = ProviderSources.of("android-arm64", "Media/Image/Android/SystemImageDecoderProvider.btrc").sources
    assert sources
    executable = tmp_path / "android-probe"
    command = [
        *flags,
        "-D__ANDROID__",
        f"-I{android}",
        *(str(source) for source in sources),
        str(PROBE),
        "-ldl",
        "-o",
        str(executable),
    ]
    subprocess.run(command, check=True, timeout=90)
    search = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
    subprocess.run([str(executable)], env={**os.environ, search: str(tmp_path)}, check=True, timeout=30)
