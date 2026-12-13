"""Stop, inspect and step through one private btrc executable in both debuggers."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import default_toolchain
from tests.unit.python.test_debug_cached_locations import FIXTURES, ROOT, _build


class DebuggerProof:
    def __init__(self, root: Path):
        self.root = root
        self.program = root / "program"
        self.bootstrap = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import src.tools.debug.backend.frames"
        shutil.copyfile(FIXTURES / "TraceStep.btrc", root / "TraceStep.btrc")
        main = (FIXTURES / "Main.btrc").read_text()
        (root / "Main.btrc").write_text(main.replace("TracePoint.btrc", "TraceStep.btrc"))

    def build(self):
        toolchain = default_toolchain()
        assert toolchain is not None, "a C and C++ compiler are required"
        _build(self.root, [sys.executable, "-m", "src.compiler.python.main"], self.root / "cache")
        NativePlanBuilder().build(
            plan_path=self.root / "program.json",
            generated_c=self.root / "program.c",
            output=self.program,
            cc=toolchain[0],
            cxx=toolchain[1],
            jobs=1,
            optimization=0,
            debug_info=True,
        )
        subprocess.run([self.program], check=True, timeout=15)

    def check(self, debugger: str, options: list[str], flag: str, commands: list[str]):
        args = [piece for command in commands for piece in (flag, command)]
        result = subprocess.run(
            [debugger, *options, *args, str(self.program)],
            cwd=self.root,
            env={**os.environ, "DEBUGINFOD_URLS": "", "LC_ALL": "C"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
        print(result.stdout)
        assert result.returncode == 0
        frames = re.findall(r"^#0\b.*Trace_Point\.read_value\b.*TraceStep\.btrc:(\d+)", result.stdout, re.M)
        assert frames == ["4", "5"], frames
        callers = re.findall(r"^#1\b.*\bmain\b.*Main\.btrc:(\d+)", result.stdout, re.M)
        assert callers == ["4", "4"], callers
        locals_seen = re.findall(r"^(?:\$\d+|\(int\) subtotal) = (\d+)$", result.stdout, re.M)
        assert locals_seen == ["42", "41"], locals_seen

    def run(self):
        self.build()
        self.check(
            "gdb",
            ["--nx", "--batch", "-iex", "set auto-load off"],
            "-ex",
            [
                f"python {self.bootstrap}; src.tools.debug.backend.frames.GdbMethodFilter.install()",
                "break TraceStep.btrc:4",
                "run",
                "bt 2",
                "print subtotal",
                "next",
                "bt 2",
                "print subtotal",
                "continue",
            ],
        )
        self.check(
            "lldb",
            ["--no-lldbinit", "--batch"],
            "-o",
            [
                f"script {self.bootstrap}",
                "command script add -c src.tools.debug.backend.frames.LldbBacktrace btrc-bt",
                "breakpoint set --file TraceStep.btrc --line 4",
                "run",
                "btrc-bt",
                "frame variable subtotal",
                "next",
                "btrc-bt",
                "frame variable subtotal",
                "continue",
            ],
        )


if __name__ == "__main__":
    with TemporaryDirectory(prefix="btrc-debuggers-") as directory:
        DebuggerProof(Path(directory).resolve()).run()
