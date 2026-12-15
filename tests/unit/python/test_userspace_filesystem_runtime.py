"""Library.FileSystem.Userspace, through both frontends.

Mounting a filesystem needs root, so the program that serves the in-memory,
forwarding and held-answer filesystems is only built here; the flake's
userspace-filesystem check runs it in a VM. What can run anywhere does: a
mount without privilege is refused with a reason.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.harness.native import ProviderSources
from tests.unit.python.test_network_runtime import _compile, _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "userspace"
RUN_TIMEOUT = 60
COMPILE_TIMEOUT = 240


def _require_linux() -> None:
    if sys.platform != "linux":
        pytest.skip("requires Linux: Library.FileSystem.Userspace speaks the Linux kernel's FUSE protocol")


def test_mount_program_builds_and_plans_alike(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Both frontends build the three filesystems and plan the program identically."""
    _require_linux()
    generated = tmp_path / f"mounts-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "UserspaceMounts.btrc", generated, request)
    _compile("clang", generated, tmp_path / f"mounts-{compiler}")
    if compiler == "btrc":
        reference_plan = _transpile(
            "python", FIXTURE / "UserspaceMounts.btrc", tmp_path / "mounts-reference.c", request
        )
        assert plan.read_bytes() == reference_plan.read_bytes()


def test_a_mount_without_privilege_is_refused_with_a_reason(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Without the right to mount, mounting throws why and leaves nothing behind."""
    _require_linux()
    generated = tmp_path / f"refused-{compiler}.c"
    _transpile(compiler, FIXTURE / "UserspaceMounts.btrc", generated, request)
    _compile("clang", generated, tmp_path / f"refused-{compiler}")
    # A suite run as root could mount, so the program runs as nobody there,
    # from a place nobody can reach.
    unprivileged = {"user": 65534, "group": 65534, "extra_groups": []} if os.geteuid() == 0 else {}
    with tempfile.TemporaryDirectory() as shared:
        os.chmod(shared, 0o755)
        executable = Path(shared) / "userspace-mounts"
        shutil.copy(tmp_path / f"refused-{compiler}", executable)
        executable.chmod(0o755)
        directory = Path(shared) / "mounted"
        directory.mkdir()
        ran = subprocess.run(
            [str(executable), "memory", str(directory)],
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT,
            **unprivileged,
        )
        assert ran.returncode == 1, ran.stdout
        assert ran.stdout.startswith(("FAIL: Cannot mount a filesystem at ", "FAIL: Cannot open /dev/fuse: ")), (
            ran.stdout
        )
        assert ran.stderr == ""
        assert list(directory.iterdir()) == []
        assert str(directory) not in Path("/proc/mounts").read_text()


def test_native_queue_keeps_deferred_replies_and_cancels_on_close(tmp_path):
    if sys.platform == "win32":
        pytest.skip("the POSIX queue harness uses poll and pthreads")
    # This portable POSIX queue test supplies the platform backend itself.
    provider = ProviderSources.of("macos-aarch64", "System/FUSE/Native/UserspaceProvider.btrc")
    executable = tmp_path / "request-queue"
    subprocess.run(
        [
            "clang",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            "-pthread",
            *provider.in_directory(ROOT / "src/stdlib/System/FUSE/Native"),
            FIXTURE / "RequestQueue.c",
            "-o",
            executable,
        ],
        check=True,
        timeout=COMPILE_TIMEOUT,
    )
    subprocess.run([executable], check=True, timeout=RUN_TIMEOUT)


def test_forwarding_preserves_held_nodes_without_a_mount(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    if sys.platform not in ("darwin", "linux"):
        pytest.skip("requires Linux or Darwin backing descriptors")
    source = tmp_path / "source"
    (source / "catalog").mkdir(parents=True)
    for name in ("a", "b", "c"):
        (source / "catalog" / name).touch()
    (source / "left").write_text("original left")
    (source / "right").write_text("original right")
    (tmp_path / "outside").write_text("untouched")
    (source / "link").symlink_to("../outside")
    generated = tmp_path / f"forwarding-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "Forwarding.btrc", generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        expected = _transpile("python", FIXTURE / "Forwarding.btrc", reference, request)
        assert plan.read_bytes() == expected.read_bytes()
        assert generated.read_bytes() == reference.read_bytes()
    executable = tmp_path / "forwarding"
    _compile("clang", generated, executable)
    ran = subprocess.run([executable], cwd=tmp_path, capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert (source / "left").read_text() == "orig"
    assert int((source / "left").stat().st_mtime) == 123456789
    assert (source / "fresh").read_text() == "saved"
    assert (tmp_path / "outside").read_text() == "untouched"


def test_native_provider_falls_back_to_file_callbacks(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    if sys.platform != "darwin":
        pytest.skip("requires the native provider and Darwin forwarding together")
    generated = tmp_path / f"native-forwarding-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "UserspaceMounts.btrc", generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        expected = _transpile("python", FIXTURE / "UserspaceMounts.btrc", reference, request)
        assert plan.read_bytes() == expected.read_bytes()
        assert generated.read_bytes() == reference.read_bytes()
    provider = ProviderSources.of("macos-aarch64", "System/FUSE/Native/UserspaceProvider.btrc")
    executable = tmp_path / "native-forwarding"
    subprocess.run(
        [
            "clang",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            "-pthread",
            generated,
            *provider.in_directory(ROOT / "src/stdlib/System/FUSE/Native"),
            FIXTURE / "NativeForwarding.c",
            "-o",
            executable,
        ],
        check=True,
        timeout=COMPILE_TIMEOUT,
    )
    source = tmp_path / "source"
    source.mkdir()
    ran = subprocess.run(
        [executable, "forward", source, "unused", "passthrough"],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "forward: passthrough 0, reads 1, writes 1" in ran.stdout
    assert (source / "draft").read_bytes() == b"saved"
