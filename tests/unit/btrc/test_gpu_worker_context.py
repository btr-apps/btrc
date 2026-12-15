"""Upload and read a real texture between a CGL host and scheduler workers."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.gpu_library_fixtures import LIBRARY, GpuLibraryProgram


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS CGL")
def test_shared_context_upload_and_frame_readback(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    program = GpuLibraryProgram.create("WorkerContext", tmp_path, fake=False)
    shutil.copyfile(LIBRARY / "WorkerHost.c", program.root / "WorkerHost.c")
    (program.root / "src/Host.btrc").write_text("")
    (program.root / "Host.h").write_text(
        "int openWorkerHost(void);\nint uploadWorkerTexture(void);\nunsigned attachWorkerTexture(void);\n"
        "int workerStatePreserved(void);\nvoid closeWorkerHost(void);\n"
    )
    with (program.root / "btrc.toml").open("a") as manifest:
        manifest.write("""
[[native.sources]]
path = "WorkerHost.c"
language = "c"
standard = "c11"

[[native.frameworks]]
name = "OpenGL"
os = ["macos"]

[[native.bindings]]
module = "Host"
header = "Host.h"
language = "c"
standard = "c11"
symbols = ["openWorkerHost", "uploadWorkerTexture", "attachWorkerTexture", "workerStatePreserved", "closeWorkerHost"]
""")
    reference, first = program.transpile("python", request)
    generated, plan = program.transpile("btrc", request)
    assert first.read_bytes() == plan.read_bytes()
    assert reference.read_bytes() == generated.read_bytes()
    executable = program.root / "worker"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=os.environ.get("CC", "cc"))
    ran = subprocess.run(
        [str(executable)], env={**os.environ, "BTRC_GUI_BACKGROUND": "1"}, capture_output=True, text=True, timeout=20
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
