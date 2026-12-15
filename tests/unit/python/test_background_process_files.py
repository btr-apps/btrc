"""Supervised file redirection, safe truncation and a sparse input beyond 4 GiB."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.python.test_native_shm_ring import _compile, _plain_environment
from tests.unit.python.test_network_runtime import _transpile
from tests.unit.python.test_windows_http import STRICT, transpile_native

SOURCE = Path(__file__).resolve().parents[3] / "tests/native/background_process/FileStreams.btrc"


def _exercise(executable: Path, directory: Path) -> None:
    source = directory / "input"
    with source.open("wb") as stream:
        if os.name == "nt":
            import ctypes
            import msvcrt

            # Mark the file sparse before growing it on NTFS.
            returned = ctypes.c_uint32()
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
            sparse = ctypes.windll.kernel32.DeviceIoControl(
                handle, 0x900C4, None, 0, None, 0, ctypes.byref(returned), None
            )
            assert sparse
        stream.seek((1 << 32) + 17)
        stream.write(b"resumed")
    os.link(source, directory / "index")
    victim = directory / "victim"
    victim.write_text("preserved")
    os.link(victim, directory / "output-link")
    if os.name != "nt":
        (directory / "symlink").symlink_to(victim)
        os.mkfifo(directory / "fifo")
    result = subprocess.run(
        [executable, sys.executable], cwd=directory, env=_plain_environment(), capture_output=True, timeout=30
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == result.stderr == b""
    assert victim.read_bytes() == b"preserved"
    for filename, expected in (("status", b"resumed"), ("errors", b"done"), ("unused", b"")):
        path = directory / filename
        assert path.read_bytes() == expected
        if os.name != "nt":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_background_file_streams(compiler, request, tmp_path):
    generated = tmp_path / "background.c"
    _transpile(compiler, SOURCE, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        _transpile("python", SOURCE, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
    executable = tmp_path / ("background.exe" if os.name == "nt" else "background")
    _compile("clang", generated, executable, sanitized=False)
    _exercise(executable, tmp_path)


@pytest.mark.parametrize("frontend", ["reference", "selfhost"])
def test_windows_background_file_streams(frontend, request, tmp_path):
    artifact = transpile_native(frontend, SOURCE, "windows-x86_64", tmp_path, request)
    executable = tmp_path / "background.exe"
    artifact.build(executable, compile_flags=STRICT)
    assert executable.read_bytes()[:2] == b"MZ"
    if sys.platform == "win32":
        _exercise(executable, tmp_path)
