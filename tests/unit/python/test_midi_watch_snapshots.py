"""Control a MIDI service from the test process without requiring a sequencer."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/native/midi"
HOOKS = ("Start", "Stop", "Changes", "Enumerate", "OutputOpen", "OutputClose")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses the Linux linker's --wrap option")
def test_midi_watcher_snapshots(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = FIXTURES / "WatchSnapshots.btrc"
    generated = tmp_path / f"snapshot-{compiler}.c"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()
    hooks = tmp_path / "hooks.o"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            "-pthread",
            "-I",
            ROOT / "src/stdlib/Media/MIDI/Native",
            "-c",
            FIXTURES / "WatchSource.c",
            "-o",
            hooks,
        ],
        check=True,
        timeout=60,
    )
    executable = tmp_path / "watch"
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        link_flags=(str(hooks), *(f"-Wl,--wrap=btrcPlatformMidi{hook}" for hook in HOOKS)),
    )
    ran = subprocess.run([executable], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stdout, ran.stderr)
    assert ran.stdout == "PASS\n"
