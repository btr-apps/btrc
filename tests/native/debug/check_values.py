"""Inspect real btrc collection, enum and nullable values at an LLDB breakpoint."""

import os
import subprocess
import sys
from pathlib import Path

from src.tools.debug.toolchain.build import NATIVE_PLAN_MODULE, REFERENCE_COMPILER_MODULE, ProgramBuilder


class ValueProof:
    ROOT = Path(__file__).resolve().parents[3]
    SOURCE = Path(__file__).resolve().with_name("Values.btrc")

    @classmethod
    def run(cls):
        builder = ProgramBuilder(
            [sys.executable, "-m", REFERENCE_COMPILER_MODULE],
            native_plan_command=[sys.executable, "-m", NATIVE_PLAN_MODULE],
            cwd=cls.ROOT,
        )
        line = next(i for i, source in enumerate(cls.SOURCE.read_text().splitlines(), 1) if "if (missing" in source)
        artifact = builder.build(cls.SOURCE)
        try:
            subprocess.run([artifact.executable], check=True, timeout=15)
            result = subprocess.run(
                [
                    "lldb",
                    "--no-lldbinit",
                    "--batch",
                    "-o",
                    f"script import sys; sys.path.insert(0, {str(cls.ROOT)!r}); import src.tools.debug.backend.values",
                    "-o",
                    "command script add -c src.tools.debug.backend.values.LldbLocals btrc-locals",
                    "-o",
                    f"breakpoint set --file Values.btrc --line {line}",
                    "-o",
                    "run",
                    "-o",
                    "btrc-locals",
                    "-o",
                    "continue",
                    artifact.executable,
                ],
                cwd=artifact.directory,
                env={**os.environ, "DEBUGINFOD_URLS": "", "LC_ALL": "C"},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=60,
            )
            print(result.stdout)
            assert result.returncode == 0
            for expected in (
                "payload = Bytes[00 ff]  (len=2)",
                'key = "ok"',
                "points = [5, 8]  (len=2)",
                'scores = {"ok": 7}  (len=1)',
                "missing = null",
                "reading = Reading.Count(amount=42)",
                "empty = Reading.Empty",
            ):
                assert expected in result.stdout.splitlines(), expected
        finally:
            artifact.cleanup()


if __name__ == "__main__":
    ValueProof.run()
