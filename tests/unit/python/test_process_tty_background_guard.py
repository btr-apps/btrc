"""Process.shell(foreground=false) and BackgroundProcess.start never hang on SIGTTIN.

When a caller runs on a controlling pseudo-terminal, background-group children
that inherit controlling-TTY stdin are stopped by SIGTTIN on any read.
Process.shell(foreground=false) and BackgroundProcess.start must substitute
/dev/null for a controlling-TTY stdin, while Process.shell(foreground=true)
adopts the foreground terminal and piped stdin still flows when stdin is not a
controlling terminal.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.harness.toolchains import host_c_compiler

ROOT = Path(__file__).resolve().parents[3]
C_COMPILER = host_c_compiler()

TTY_PROGRAM = r"""
    import Library.System.Process;

    int main() {
        ExecResult bgShell = Process.shell("read line; printf 'bgshell:%s' \"$line\"", timeoutMilliseconds=3000);
        print(f"BGSHELL|{bgShell.code}|{bgShell.stdout()}");

        BackgroundProcess bgProc = BackgroundProcess.start(
            "/bin/sh",
            ["-c", "if read line; then exit 42; else exit 0; fi"],
            stdout=COMMAND_OUTPUT_SUPPRESS,
            stderr=COMMAND_OUTPUT_SUPPRESS
        );
        int bgCode = bgProc.wait();
        print(f"BGPROC|{bgCode}");

        ExecResult fgShell = Process.shell("read line; printf 'fgshell:%s' \"$line\"", foreground=true, timeoutMilliseconds=20000);
        print(f"FGSHELL|{fgShell.code}|{fgShell.stdout()}");
        return 0;
    }
"""

PIPE_PROGRAM = r"""
    import Library.System.Process;

    int main() {
        ExecResult piped = Process.shell("cat", timeoutMilliseconds=3000);
        print(f"PIPED|{piped.code}|{piped.stdout()}");
        return piped.ok() ? 0 : 1;
    }
"""


def _build(tmp_path: Path, name: str, source_text: str) -> Path:
    source = tmp_path / f"{name}.btrc"
    generated = tmp_path / f"{name}.c"
    executable = tmp_path / name
    source.write_text(textwrap.dedent(source_text), encoding="utf-8")
    environment = {
        **os.environ,
        "BTRC_HOME": str(ROOT / "src"),
        "BTRC_CACHE_DIR": str(tmp_path / f"cache-{name}"),
        "PYTHONPATH": str(ROOT),
    }
    transpile = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--no-cache",
            str(source),
            "-o",
            str(generated),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert transpile.returncode == 0, transpile.stderr
    build = subprocess.run(
        [
            *C_COMPILER,
            "-std=c11",
            "-O1",
            f"-I{ROOT / 'src' / 'stdlib'}",
            str(generated),
            "-pthread",
            "-lm",
            "-o",
            str(executable),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert build.returncode == 0, build.stderr
    return executable


def _run_on_pty(executable: Path, payload: bytes) -> tuple[int, str]:
    import pty

    pid, master = pty.fork()
    if pid == 0:
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, set())
            signal.signal(signal.SIGTTIN, signal.SIG_DFL)
            signal.signal(signal.SIGTTOU, signal.SIG_DFL)
            os.execv(str(executable), [str(executable)])
        finally:
            os._exit(127)
    os.write(master, payload)
    output = bytearray()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.5)
        if not ready:
            continue
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        output.extend(chunk)
    else:
        os.kill(pid, 9)
    _, status = os.waitpid(pid, 0)
    os.close(master)
    return os.waitstatus_to_exitcode(status), output.decode("utf-8", "replace")


@pytest.mark.skipif(
    not sys.platform.startswith(("linux", "darwin")),
    reason="requires POSIX pseudo-terminals",
)
@pytest.mark.skipif(C_COMPILER is None, reason="requires a hosted C11 compiler")
def test_background_shell_and_process_avoid_sigttin_on_controlling_tty(
    tmp_path: Path,
) -> None:
    tty_exe = _build(tmp_path, "tty_guard", TTY_PROGRAM)
    code, output = _run_on_pty(tty_exe, b"interactive-line\n")
    lines = [line.strip() for line in output.splitlines()]

    assert code == 0, output
    assert "BGSHELL|0|bgshell:" in lines, output
    assert "BGPROC|0" in lines, output
    assert "FGSHELL|0|fgshell:interactive-line" in lines, output


@pytest.mark.skipif(not sys.platform.startswith(("linux", "darwin")), reason="requires POSIX shell")
@pytest.mark.skipif(C_COMPILER is None, reason="requires a hosted C11 compiler")
def test_shell_still_inherits_non_tty_piped_stdin(tmp_path: Path) -> None:
    pipe_exe = _build(tmp_path, "pipe_inherit", PIPE_PROGRAM)
    ran = subprocess.run(
        [str(pipe_exe)],
        input="piped-stdin-payload",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.strip() == "PIPED|0|piped-stdin-payload"
