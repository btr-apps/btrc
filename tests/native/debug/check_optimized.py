"""Linux acceptance proof. Run with python3 -m tests.native.debug.check_optimized."""

import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from src.tools.debug.backend.symbols import LinuxTrace, MethodSymbol
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import default_toolchain
from tests.unit.python.test_debug_cached_locations import FIXTURES, _assert_locations, _build


class OptimizedTrace:
    """Capture the caller PCs of an out-of-line C call from two btrc modules."""

    def __init__(self, root: Path):
        toolchain = default_toolchain()
        assert toolchain is not None, "a C and C++ compiler are required"
        self.cc, self.cxx = toolchain
        self.root = root
        self.binary = root / "program"
        self.probe = root / "probe.o"
        self.main = root / "Main.btrc"
        self.leaf = root / "TracePoint.btrc"
        for path in (self.main, self.leaf):
            shutil.copyfile(FIXTURES / path.name, path)
        subprocess.run(
            [
                self.cc,
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-g",
                "-O2",
                "-c",
                str(FIXTURES / "TraceProbe.c"),
                "-o",
                str(self.probe),
            ],
            check=True,
            timeout=60,
        )

    def capture(self, expected: tuple[int, int, int], *, replay: bool = False):
        compiler = [sys.executable, "-m", "src.compiler.python.main"]
        units, timing = _build(self.root, compiler, self.root / "cache")
        _assert_locations(self.root, units, *expected)
        assert ("artifact-hit=" in timing) == replay, timing
        build = NativePlanBuilder().build(
            plan_path=self.root / "program.json",
            generated_c=self.root / "program.c",
            output=self.binary,
            cc=self.cc,
            cxx=self.cxx,
            jobs=1,
            optimization=2,
            debug_info=True,
            object_cache=self.root / "objects",
            link_flags=(str(self.probe),),
        )
        assert (build.as_dict()["compiled_units"] == 0) == replay, build
        symbols = subprocess.check_output(["llvm-nm", "--defined-only", self.binary], text=True, timeout=15)
        anchor = next(int(s.split()[0], 16) for s in symbols.splitlines() if s.endswith(" T captureTrace"))
        addresses = subprocess.check_output([self.binary], text=True, timeout=15)
        loaded, *pcs = [int(address, 16) for address in addresses.splitlines()]
        frames = LinuxTrace.resolve(self.binary, pcs, load_bias=loaded - anchor, return_addresses=True)
        for frame in frames:
            print(frame)
        frames = [frame for frame in frames if frame.path.endswith(".btrc")]
        assert [(MethodSymbol.display(f.symbol, f.path, f.line), Path(f.path), f.line) for f in frames] == [
            ("Trace_Point.read_value", self.leaf, expected[1]),
            ("main", self.main, 4),
        ]
        assert all(frame.column > 0 for frame in frames)
        return tuple(f.column for f in frames)

    def run(self):
        initial = (2, 5, 3)
        before = self.capture(initial)
        assert self.capture(initial, replay=True) == before
        self.main.write_text(self.main.read_text().replace("\treturn", " " * 16 + "return"))
        self.leaf.write_text(self.leaf.read_text().replace("\t\treturn", "\n" + " " * 23 + "return"))
        after = self.capture((17, 6, 24))
        # GCC and Clang may choose different tokens. The DWARF call columns
        # must move by exactly the change to each statement's indentation.
        assert after == (before[0] + 21, before[1] + 15), (before, after)
        assert self.capture((17, 6, 24), replay=True) == after


if __name__ == "__main__":
    if sys.platform != "linux" or not all(shutil.which(tool) for tool in ("llvm-nm", "llvm-symbolizer")):
        raise SystemExit("requires Linux, llvm-nm and llvm-symbolizer")
    with TemporaryDirectory(prefix="btrc-trace-") as directory:
        OptimizedTrace(Path(directory).resolve()).run()
