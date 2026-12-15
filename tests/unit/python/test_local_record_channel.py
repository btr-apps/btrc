"""A stdlib endpoint and an independent implementation of both local wire formats."""

import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_local_application_channel_runtime import ROOT, _compile, _transpile

SOURCE = ROOT / "tests" / "native" / "local_record_channel" / "RecordPeer.btrc"


def _frame(text: bytes, stream: bool) -> bytes:
    return struct.pack(">I", len(text)) + text if stream else text


def _expect(peer: socket.socket, text: bytes, stream: bool) -> None:
    expected = _frame(text, stream)
    actual = peer.recv(len(expected) if stream else 65537)
    if stream:
        while len(actual) < len(expected):
            chunk = peer.recv(len(expected) - len(actual))
            assert chunk
            actual += chunk
    assert actual == expected


def _exchange(program: Path, directory: Path, stream: bool) -> None:
    kind = socket.SOCK_STREAM if stream else socket.SOCK_SEQPACKET
    mode = "stream" if stream and sys.platform.startswith("linux") else "native"
    endpoint = directory / "run" / "peer"

    def run(role: str) -> None:
        subprocess.run([program, role, endpoint, mode], stdin=subprocess.DEVNULL, check=True, timeout=10)

    def start(role: str) -> subprocess.Popen:
        return subprocess.Popen([program, role, endpoint, mode], stdin=subprocess.DEVNULL)

    run("exercise")
    assert stat.S_IMODE(endpoint.parent.stat().st_mode) == 0o700
    assert not endpoint.exists()
    endpoint.parent.chmod(0o755)
    subprocess.run([program, "prepare", endpoint.parent, mode], check=True, timeout=10)
    assert stat.S_IMODE(endpoint.parent.stat().st_mode) == 0o700
    endpoint.parent.chmod(0o755)
    run("exercise")
    assert stat.S_IMODE(endpoint.parent.stat().st_mode) == 0o700
    endpoint.write_text("ordinary file")
    run("reject")
    assert endpoint.read_text() == "ordinary file"
    endpoint.unlink()
    link = directory / "link"
    link.symlink_to(endpoint.parent)
    endpoint.parent.chmod(0o755)
    subprocess.run([program, "reject", link / "peer", mode], check=True, timeout=10)
    assert subprocess.run([program, "prepare", link, mode], timeout=10).returncode == 31
    assert stat.S_IMODE(endpoint.parent.stat().st_mode) == 0o755
    link.unlink()

    # A stale socket can be reclaimed. An unrelated replacement must survive close.
    with socket.socket(socket.AF_UNIX, kind) as stale:
        stale.bind(str(endpoint))
    with start("listen") as process:
        deadline = time.monotonic() + 5
        with socket.socket(socket.AF_UNIX, kind) as old:
            old.settimeout(3)
            while True:
                try:
                    old.connect(str(endpoint))
                    break
                except FileNotFoundError, ConnectionRefusedError:
                    assert process.poll() is None and time.monotonic() < deadline
                    time.sleep(0.01)
            assert stat.S_IMODE(endpoint.stat().st_mode) == 0o600
            endpoint.unlink()
            endpoint.write_text("replacement")
            old.sendall(_frame(b"old client", stream))
            _expect(old, b"new service", stream)
        assert process.wait(timeout=5) == 0
    assert endpoint.read_text() == "replacement"
    endpoint.unlink()

    with socket.socket(socket.AF_UNIX, kind) as listener:
        listener.settimeout(4)
        listener.bind(str(endpoint))
        listener.listen(1)
        endpoint.chmod(0o666)
        run("refuse")
        endpoint.chmod(0o600)
        message = "é".encode() * 32768
        with start("split" if stream else "record") as process:
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(4)
                _expect(peer, b"hello 1", stream)
                frame = _frame(message, stream)
                if stream:
                    peer.sendall(frame[:2])
                    _expect(peer, b"prefix", True)
                    peer.sendall(frame[2:37])
                    _expect(peer, b"body", True)
                    frame = frame[37:]
                peer.sendall(frame)
                _expect(peer, message, stream)
                peer.sendall(_frame(b"next", stream))
            assert process.wait(timeout=5) == 0

        malformed = [_frame(b"\x00", stream), _frame(b"\xff", stream)]
        if stream:
            malformed += [b"\x00\x00", b"\x00\x00\x00\x05xx", struct.pack(">I", 0), struct.pack(">I", 65537)]
        else:
            malformed.append(b"x" * 65537)
        for data in malformed:
            with start("malformed") as process:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(4)
                    _expect(peer, b"hello 1", stream)
                    peer.sendall(data)
                    peer.shutdown(socket.SHUT_WR)
                assert process.wait(timeout=5) == 0
    endpoint.unlink()


def _foreign_peer(generated: Path, directory: Path) -> None:
    """Simulate another account without privileges or changes to the host's users."""
    include = ROOT / "src/stdlib/Net/IPC"
    header = generated.with_suffix(".h")
    # Both identity queries still go to the kernel. Change just the returned
    # user ID, leaving socket ownership, mode and filesystem checks intact.
    header.write_text(
        r"""
#include <stdio.h>
#if defined(__APPLE__)
#include "Apple/PeerCredentials.h"
#else
#include "LinuxKernel/PeerCredentials.h"
/* This forced header comes before the generated feature prelude. glibc
 * has already selected its features and defined _DEFAULT_SOURCE as 1. */
#undef _DEFAULT_SOURCE
#endif
static inline int foreignPeer(int fd, unsigned long long *user) {
    int result = btrcIpcPeerUser(fd, user);
    if (result == 0) {
        *user ^= 1ULL;
        fputs("foreign\n", stderr);
    }
    return result;
}
#define btrcIpcPeerUser foreignPeer
"""
    )
    executable = generated.with_name("foreign")
    NativePlanBuilder().build(
        plan_path=generated.with_suffix(".json"),
        generated_c=generated,
        output=executable,
        cc="clang",
        optimization=0,
        compile_flags=[
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            "-D_GNU_SOURCE=1",
            f"-I{include}",
            "-include",
            str(header),
        ],
    )
    result = subprocess.run(
        [executable, "foreign", directory / "foreign", "native"], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == ["foreign", "foreign"]


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="requires Unix peer credentials")
def test_local_record_wire_and_lifetime(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    generated = tmp_path / "record.c"
    program = tmp_path / "record"
    _transpile(compiler, generated, request, SOURCE)
    _compile("clang", generated, program)
    with tempfile.TemporaryDirectory(prefix="btrc-record-", dir="/tmp") as directory:
        if sys.platform.startswith("linux"):
            _exchange(program, Path(directory), False)
        _exchange(program, Path(directory), True)
        _foreign_peer(generated, Path(directory))
