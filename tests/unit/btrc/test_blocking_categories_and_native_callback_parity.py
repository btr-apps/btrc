"""Multi-category @blocking(...) and [native.bindings.callbacks] blocking parity.

Covers btr-apps/btrc#287 and btr-apps/btrc#289 across both the Python reference
compiler and self-hosted ``btrcc``:
- ``@blocking(cat1, cat2, ...)`` parses and enforces multi-category blocking on
  functions, methods, and interface signatures, including ``Library.Testing.QA``
  SAM callbacks (``IQAAction``, ``IQAStateCheck``, ``IQAInvariantCheck``).
- ``[native.bindings.callbacks."..."]`` accepts ``blocking = "io"`` or
  ``blocking = ["io", "spawn"]`` and attaches the declared categories to the
  synthesized callback interface, while rejecting invalid, empty, duplicate, or
  realtime-callback ``blocking`` declarations.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import cross_target_environment
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT, host_c_compiler
from tests.unit.btrc.selfhost_snippet_harness import compile_reference_source, compile_source
from tests.unit.btrc.test_native_packages import REPO, _environment, _host_target, _manifest

pytestmark = pytest.mark.skipif(host_c_compiler() is None, reason="needs a C compiler")

PRELUDE = """
@blocking(io) void readDisk() { }
@blocking(gpuWait) void waitGpu() { }
@blocking(threadWait) void waitPeer() { }
@blocking(compute) void crunchData() { }
@blocking(spawn) void runChild() { }
"""

MULTI_BLOCKING_VALID = """
interface IAnyWork {
    @blocking(io, gpuWait, threadWait, compute, spawn)
    void run();
}

class IoWork implements IAnyWork {
    public IoWork() {}
    public void run() { readDisk(); }
}

class WaitWork implements IAnyWork {
    public WaitWork() {}
    public void run() { waitPeer(); }
}

class SpawnWork implements IAnyWork {
    public SpawnWork() {}
    public void run() { runChild(); }
}

class GpuWork implements IAnyWork {
    public GpuWork() {}
    public void run() { waitGpu(); }
}

class ComputeWork implements IAnyWork {
    public ComputeWork() {}
    public void run() { crunchData(); }
}

class PureWork implements IAnyWork {
    public PureWork() {}
    public void run() { }
}

class MultiDeclaredWork implements IAnyWork {
    public MultiDeclaredWork() {}
    @blocking(io, spawn)
    public void run() { readDisk(); }
}

void dispatch(IAnyWork work) { work.run(); }

int main() {
    dispatch(IoWork());
    dispatch(WaitWork());
    dispatch(SpawnWork());
    dispatch(GpuWork());
    dispatch(ComputeWork());
    dispatch(PureWork());
    dispatch(MultiDeclaredWork());
    IAnyWork lambdaWork = () => {
        waitPeer();
        readDisk();
    };
    dispatch(lambdaWork);
    return 0;
}
"""

MULTI_BLOCKING_REFUSED: dict[str, tuple[str, str]] = {
    "duplicate-same-spelling": (
        "interface IJob { @blocking(io, io) void run(); }\nint main() { return 0; }\n",
        "Duplicate '@blocking' category 'io'",
    ),
    "duplicate-legacy-alias": (
        "interface IJob { @blocking(io, blocking_io) void run(); }\nint main() { return 0; }\n",
        "Duplicate '@blocking' category 'blocking_io'",
    ),
    "uncovered-spawn-category": (
        PRELUDE
        + "interface IJob { @blocking(io, threadWait) void run(); }\n"
        + "class SpawnJob implements IJob { public SpawnJob() {} public void run() { runChild(); } }\n"
        + "int main() { return 0; }\n",
        "declare `@blocking(spawn)` on `IJob.run`, which `SpawnJob.run` requires",
    ),
    "declared-second-category-uncovered": (
        "interface IJob { @blocking(io) void run(); }\n"
        "class BothJob implements IJob { public BothJob() {} @blocking(io, spawn) public void run() { } }\n"
        "int main() { return 0; }\n",
        "declare `@blocking(spawn)` on `IJob.run`, which `BothJob.run` requires",
    ),
    "ui-calls-multi-blocking-interface": (
        "interface IJob { @blocking(io, threadWait) void run(); }\n"
        "@ui void paint(IJob job) { job.run(); }\n"
        "int main() { return 0; }\n",
        "@ui callable 'paint' reaches forbidden blocking_io operation 'IJob.run()'",
    ),
    "custom-forbids-second-blocking-category": (
        "@effect(forbids=[@blocking(threadWait)]) annotation @noWait;\n"
        "interface IJob { @blocking(io, threadWait) void run(); }\n"
        "@noWait void step(IJob job) { job.run(); }\n"
        "int main() { return 0; }\n",
        "@noWait callable 'step' reaches forbidden @blocking(thread_wait) operation 'IJob.run()'",
    ),
    "ui-allow-blocking-rejects-multi-blocking": (
        "@ui(allowBlocking) @blocking(threadWait, io) void tick() { }\nint main() { return 0; }\n",
        "@ui(allowBlocking) can only be combined with @blocking(threadWait)",
    ),
}


def test_multi_blocking_categories_emit_byte_identical_c(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = PRELUDE + MULTI_BLOCKING_VALID
    ref_dir = tmp_path / "reference"
    sh_dir = tmp_path / "selfhost"
    ref_dir.mkdir()
    sh_dir.mkdir()
    reference, ref_c = compile_reference_source(ref_dir, source)
    selfhost, sh_c = compile_source(semantic_btrcc, sh_dir, source)

    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert sh_c.read_text(encoding="utf-8") == ref_c.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", sorted(MULTI_BLOCKING_REFUSED))
def test_multi_blocking_categories_refused_identically(semantic_btrcc: Path, tmp_path: Path, name: str) -> None:
    source, expected = MULTI_BLOCKING_REFUSED[name]
    ref_dir = tmp_path / f"{name}_ref"
    sh_dir = tmp_path / f"{name}_sh"
    ref_dir.mkdir()
    sh_dir.mkdir()
    reference, _ = compile_reference_source(ref_dir, source)
    selfhost, _ = compile_source(semantic_btrcc, sh_dir, source)

    assert reference.returncode != 0, reference.stdout
    assert selfhost.returncode != 0, selfhost.stdout
    assert expected in reference.stderr, reference.stderr
    assert expected in selfhost.stderr, selfhost.stderr


def test_qa_suite_interfaces_allow_blocking_lambdas(semantic_btrcc: Path, tmp_path: Path) -> None:
    source_path = tmp_path / "qa_blocking.btrc"
    source_path.write_text(
        "import Library.Testing.QA;\n"
        "@blocking(io) void touchFile() {}\n"
        "@blocking(threadWait) void drainWork() {}\n"
        "@blocking(spawn) void runTool() {}\n"
        "@blocking(compute) void hashBytes() {}\n"
        "@blocking(gpuWait) void syncGpu() {}\n"
        "int main() {\n"
        "    IQAAction a1 = () => { drainWork(); };\n"
        "    IQAAction a2 = () => { touchFile(); };\n"
        "    IQAAction a3 = () => { runTool(); };\n"
        "    IQAAction a4 = () => { hashBytes(); };\n"
        "    IQAAction a5 = () => { syncGpu(); };\n"
        "    IQAStateCheck check = () => { drainWork(); return true; };\n"
        "    IQAInvariantCheck inv = () => { touchFile(); return true; };\n"
        "    a1.run(); a2.run(); a3.run(); a4.run(); a5.run();\n"
        "    return (check.matches() && inv.holds()) ? 0 : 1;\n"
        "}\n",
        encoding="utf-8",
    )
    ref_out = tmp_path / "qa_ref.c"
    sh_out = tmp_path / "qa_sh.c"
    reference = subprocess.run(
        [sys.executable, "-m", "src.compiler.python.main", "--no-cache", str(source_path), "-o", str(ref_out)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    selfhost = subprocess.run(
        [str(semantic_btrcc), "--no-cache", str(source_path), "-o", str(sh_out)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert sh_out.read_text(encoding="utf-8") == ref_out.read_text(encoding="utf-8")


def _build_native_callback_project(
    root: Path, *, blocking_line: str, handler_body: str, extra_callback_lines: str = ""
) -> Path:
    _manifest(
        root,
        "icdCallback",
        native=(
            '\n[[native.bindings]]\nmodule = "IcdApi"\nheader = "IcdApi.h"\n'
            'language = "c"\nstandard = "c11"\nsymbols = ["DispatchIcd"]\n'
            '[native.bindings.callbacks."DispatchIcd.handler"]\ncontext = "context"\ncontext-index = 1\n'
            'interface = "IIcdHandler"\nlifetime = "call"\nfailure = "abort"\nexecutor = "caller"\n'
            + blocking_line
            + extra_callback_lines
        ),
    )
    (root / "IcdApi.h").write_text(
        "static inline int DispatchIcd(int code, int (*handler)(int, void*), void* context) {\n"
        "    return handler(code, context);\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src/IcdApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./IcdApi.btrc;\n"
        "@blocking(io) void readDevice() {}\n"
        "@blocking(spawn) void launchHelper() {}\n"
        "class Handler implements IIcdHandler {\n"
        f"    public int invoke(int code) {{ {handler_body} }}\n"
        "}\n"
        "int main() {\n"
        "    var handler = Handler();\n"
        "    return DispatchIcd(7, handler) == 7 ? 0 : 1;\n"
        "}\n",
        encoding="utf-8",
    )
    return source


def _compile_native_pair(semantic_btrcc: Path, tmp_path: Path, source: Path):
    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    results = {}
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        plan = tmp_path / f"{name}.json"
        generated = tmp_path / f"{name}.c"
        completed = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                "--emit-link-plan",
                str(plan),
                str(source),
                "-o",
                str(generated),
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
        results[name] = (completed, plan, generated)
    return results["reference"], results["selfhost"]


@pytest.mark.parametrize(
    ("name", "blocking_line", "handler_body"),
    [
        ("single-io", 'blocking = "io"\n', "readDevice(); return code;"),
        ("list-io-spawn", 'blocking = ["io", "spawn"]\n', "launchHelper(); return code;"),
    ],
)
def test_native_callback_blocking_emits_byte_identical_c_and_runs(
    semantic_btrcc: Path, tmp_path: Path, name: str, blocking_line: str, handler_body: str
) -> None:
    case_dir = tmp_path / name
    source = _build_native_callback_project(
        case_dir / "project", blocking_line=blocking_line, handler_body=handler_body
    )
    (ref_proc, ref_plan, ref_c), (sh_proc, sh_plan, sh_c) = _compile_native_pair(semantic_btrcc, case_dir, source)

    assert ref_proc.returncode == 0, ref_proc.stderr
    assert sh_proc.returncode == 0, sh_proc.stderr
    assert sh_plan.read_bytes() == ref_plan.read_bytes()
    assert sh_c.read_bytes() == ref_c.read_bytes()

    executable = case_dir / "icd_run"
    NativePlanBuilder().build(plan_path=sh_plan, generated_c=sh_c, output=executable)
    run = subprocess.run([str(executable)], capture_output=True, timeout=RUN_TIMEOUT)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize(
    ("name", "blocking_line", "handler_body", "expected"),
    [
        (
            "missing-blocking-on-callback",
            "",
            "readDevice(); return code;",
            "declare `@blocking(io)` on `IIcdHandler.invoke`, which `Handler.invoke` requires",
        ),
        (
            "wrong-blocking-category-on-callback",
            'blocking = "io"\n',
            "launchHelper(); return code;",
            "declare `@blocking(spawn)` on `IIcdHandler.invoke`, which `Handler.invoke` requires",
        ),
        (
            "invalid-manifest-category",
            'blocking = "bogus"\n',
            "return code;",
            "requires one or more of: io, gpuWait, threadWait, compute, spawn",
        ),
        (
            "empty-manifest-list",
            "blocking = []\n",
            "return code;",
            "requires one or more of: io, gpuWait, threadWait, compute, spawn",
        ),
        (
            "duplicate-manifest-category",
            'blocking = ["io", "blocking_io"]\n',
            "return code;",
            "contains a duplicate category",
        ),
    ],
)
def test_native_callback_blocking_refusals_match(
    semantic_btrcc: Path, tmp_path: Path, name: str, blocking_line: str, handler_body: str, expected: str
) -> None:
    case_dir = tmp_path / name
    source = _build_native_callback_project(
        case_dir / "project", blocking_line=blocking_line, handler_body=handler_body
    )
    (ref_proc, _, _), (sh_proc, _, _) = _compile_native_pair(semantic_btrcc, case_dir, source)

    assert ref_proc.returncode != 0, ref_proc.stdout
    assert sh_proc.returncode != 0, sh_proc.stdout
    assert expected in ref_proc.stderr, ref_proc.stderr
    assert expected in sh_proc.stderr, sh_proc.stderr


def test_realtime_callback_rejects_blocking_field(semantic_btrcc: Path, tmp_path: Path) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "rtCallback",
        native=(
            '\n[[native.bindings]]\nmodule = "RtApi"\nheader = "RtApi.h"\n'
            'language = "c"\nstandard = "c11"\nsymbols = ["RtReg", "RtUnreg", "RtRec"]\n'
            '[native.bindings.callbacks."RtReg.cfg"]\n'
            'field = "cb"\ncontext = "ctx"\ncontext-index = 0\n'
            'interface = "IRtCb"\nlifetime = "stored"\nfailure = "abort"\nexecutor = "realtime"\n'
            'unregister = "RtUnreg"\nactivation-failure = "abort"\ncancellation = "entry-barrier"\n'
            'name = "RtHandle"\nrecord = "RtRec"\nsize = "size"\nowner = "owner"\ninvocation = "RtInv"\n'
            'blocking = "io"\n'
            '[native.bindings.callbacks."RtReg.cfg".operations]\n'
            'start = "RtReg.cfg"\n'
        ),
    )
    (root / "RtApi.h").write_text(
        "typedef struct RtRec { void (*cb)(void*); void* ctx; } RtRec;\n"
        "static inline void RtReg(RtRec cfg) { (void)cfg; }\n"
        "static inline void RtUnreg(void) {}\n",
        encoding="utf-8",
    )
    (root / "src/RtApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text("import ./RtApi.btrc;\nint main() { return 0; }\n", encoding="utf-8")

    (ref_proc, _, _), (sh_proc, _, _) = _compile_native_pair(semantic_btrcc, tmp_path, source)
    assert ref_proc.returncode != 0
    assert sh_proc.returncode != 0
    assert "realtime" in ref_proc.stderr.lower()
    assert "realtime" in sh_proc.stderr.lower()
