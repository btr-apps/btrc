"""C callback adapters have the same boundary in both frontends."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import cross_target_environment
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT
from tests.unit.btrc.test_native_packages import REPO, _environment, _host_target, _manifest


def test_native_callback_emission(semantic_btrcc: Path, tmp_path: Path) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeVisitor",
        native=(
            '\n[[native.bindings]]\nmodule = "Api"\nheader = "Api.h"\n'
            'language = "c"\nstandard = "c11"\nsymbols = ["VisitNow"]\n'
            '[native.bindings.callbacks."VisitNow.callback"]\ncontext = "context"\ncontext-index = 1\n'
            'interface = "IVisitor"\nlifetime = "call"\nfailure = "abort"\nexecutor = "caller"\n'
        ),
    )
    (root / "Api.h").write_text(
        "static inline int VisitNow(int value, int (*callback)(int, void*), void* context) {\n"
        "    int first = callback(value, context);\n"
        "    return first + callback(value + 1, context);\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src/Api.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./Api.btrc;\n"
        "class Visitor implements IVisitor {\n"
        "    public int invoke(int value) { return value * 2; }\n"
        "}\n"
        "int main() {\n"
        "    var visitor = Visitor();\n"
        "    return VisitNow(10, visitor) == 42 ? 0 : 1;\n"
        "}\n",
        encoding="utf-8",
    )
    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        plan = tmp_path / f"{name}.json"
        generated = tmp_path / f"{name}.c"
        result = subprocess.run(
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
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
        assert result.returncode == 0, result.stderr
    plan = tmp_path / "selfhost.json"
    generated = tmp_path / "selfhost.c"
    assert plan.read_bytes() == (tmp_path / "reference.json").read_bytes()
    code = generated.read_bytes()
    assert b"__btrc_callback_result = IVisitor_invoke(" in code
    assert code == (tmp_path / "reference.c").read_bytes()

    executable = tmp_path / "visit"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run([str(executable)], capture_output=True, timeout=RUN_TIMEOUT)
    assert completed.returncode == 0, completed.stderr
