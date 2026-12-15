"""Windows record channels and an independent registry notification source."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.unit.python.test_windows_http import REPO, STRICT, transpile_native

SOURCE = REPO / "tests/native/local_record_channel/WindowsRecordPeer.btrc"


@pytest.mark.parametrize("frontend", ["reference", "selfhost"])
def test_windows_record_channel(frontend, request, tmp_path):
    if shutil.which("zig") is None:
        pytest.skip("requires zig for Windows cross-compilation")
    artifact = transpile_native(frontend, SOURCE, "windows-x86_64", tmp_path, request)
    executable = tmp_path / "records.exe"
    report = artifact.build(executable, compile_flags=STRICT)
    sources = {Path(unit.source).name for unit in report.units}
    assert {"RecordSocket.c", "Win32Sockets.c"} <= sources
    assert report.link_command.count("-lws2_32") == 1
    assert report.link_command.count("-ladvapi32") == 1
    assert executable.read_bytes()[:2] == b"MZ"
    if sys.platform == "win32":
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "run"
            endpoint = directory / "door.sock"
            for path in (str(endpoint), endpoint.as_posix()):
                subprocess.run([executable, directory, path], check=True, timeout=15)
                assert not endpoint.exists()
