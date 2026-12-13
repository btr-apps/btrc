"""Member access on uncalled method references and function values fails in Stage 3.

Covers btr-apps/btrc#274 and its sibling cases in both the Python reference
compiler and the self-hosted ``btrcc``: accessing ``.length`` or any member on
an uncalled instance method, static method, free function, callable variable,
or built-in handle method must report the same first diagnostic (message, line,
column) in both compilers, while valid called forms emit byte-identical C.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.unit.btrc.diagnostic_harness import REFERENCE_DIAGNOSTIC, SELFHOST_DIAGNOSTIC, GpuDiagnostic

REPO = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="requires the POSIX self-host driver")


@dataclass(frozen=True)
class MethodMemberProbe:
    name: str
    source: str
    diagnostic: GpuDiagnostic | None = None


COLLECTIONS = (
    "class Vector<T> {\n"
    "\tpublic int len;\n"
    "\tpublic Vector() { self.len = 0; }\n"
    "\tpublic void push(T value) { self.len = self.len + 1; }\n"
    "}\n"
)

INVALID_PROBES: tuple[MethodMemberProbe, ...] = (
    MethodMemberProbe(
        "instance-method-length",
        COLLECTIONS + "class Node {\n"
        "\tpublic Node() {}\n"
        "\tpublic Vector<int> genericValueParams() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\tNode declaration = new Node();\n"
        "\treturn declaration.genericValueParams.length;\n"
        "}\n",
        GpuDiagnostic("Instance method 'Node.genericValueParams' cannot be used as a value without a call", 12, 9),
    ),
    MethodMemberProbe(
        "instance-method-chained-call",
        COLLECTIONS + "class Node {\n"
        "\tpublic Node() {}\n"
        "\tpublic Vector<int> genericValueParams() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\tNode declaration = new Node();\n"
        "\tdeclaration.genericValueParams.push(1);\n"
        "\treturn 0;\n"
        "}\n",
        GpuDiagnostic("Instance method 'Node.genericValueParams' cannot be used as a value without a call", 12, 2),
    ),
    MethodMemberProbe(
        "instance-method-as-value",
        "class Counter {\n"
        "\tpublic Counter() {}\n"
        "\tpublic int value() { return 1; }\n"
        "}\n"
        "int main() {\n"
        "\tCounter c = new Counter();\n"
        "\tvar fn = c.value;\n"
        "\treturn 0;\n"
        "}\n",
        GpuDiagnostic("Instance method 'Counter.value' cannot be used as a value without a call", 7, 11),
    ),
    MethodMemberProbe(
        "inherited-instance-method-length",
        COLLECTIONS + "class Base {\n"
        "\tpublic Base() {}\n"
        "\tpublic Vector<int> items() { return new Vector<int>(); }\n"
        "}\n"
        "class Child extends Base {\n"
        "\tpublic Child() {}\n"
        "}\n"
        "int main() {\n"
        "\tChild child = new Child();\n"
        "\treturn child.items.length;\n"
        "}\n",
        GpuDiagnostic("Instance method 'Child.items' cannot be used as a value without a call", 15, 9),
    ),
    MethodMemberProbe(
        "generic-instance-method-length",
        COLLECTIONS + "class Holder<T> {\n"
        "\tpublic Holder() {}\n"
        "\tpublic Vector<T> items() { return new Vector<T>(); }\n"
        "}\n"
        "int main() {\n"
        "\tHolder<int> holder = new Holder<int>();\n"
        "\treturn holder.items.length;\n"
        "}\n",
        GpuDiagnostic("Instance method 'Holder.items' cannot be used as a value without a call", 12, 9),
    ),
    MethodMemberProbe(
        "private-instance-method-access-precedes-uncalled",
        COLLECTIONS + "class Secret {\n"
        "\tpublic Secret() {}\n"
        "\tprivate Vector<int> hidden() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\tSecret s = new Secret();\n"
        "\treturn s.hidden.length;\n"
        "}\n",
        GpuDiagnostic("Cannot access private method 'hidden' of class 'Secret'", 12, 9),
    ),
    MethodMemberProbe(
        "class-method-on-instance-access-precedes-uncalled",
        COLLECTIONS + "class Shared {\n"
        "\tpublic Shared() {}\n"
        "\tclass Vector<int> items() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\tShared s = new Shared();\n"
        "\treturn s.items.length;\n"
        "}\n",
        GpuDiagnostic("Class method 'items' must be accessed on 'Shared', not on an instance", 12, 9),
    ),
    MethodMemberProbe(
        "static-method-member-length",
        COLLECTIONS + "class Registry {\n"
        "\tclass Vector<int> items() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\treturn Registry.items.length;\n"
        "}\n",
        GpuDiagnostic("'CFunction<Vector<int>*>' has no member 'length'", 10, 9),
    ),
    MethodMemberProbe(
        "static-method-member-call",
        COLLECTIONS + "class Registry {\n"
        "\tclass Vector<int> items() { return new Vector<int>(); }\n"
        "}\n"
        "int main() {\n"
        "\tRegistry.items.push(1);\n"
        "\treturn 0;\n"
        "}\n",
        GpuDiagnostic("'CFunction<Vector<int>*>' has no member 'push'", 10, 2),
    ),
    MethodMemberProbe(
        "free-function-member-length",
        COLLECTIONS + "Vector<int> items() { return new Vector<int>(); }\nint main() {\n\treturn items.length;\n}\n",
        GpuDiagnostic("'CFunction<Vector<int>*>' has no member 'length'", 8, 9),
    ),
    MethodMemberProbe(
        "cfunction-typedef-member-length",
        "typedef CFunction<int, int> Unary;\n"
        "int inc(int x) { return x + 1; }\n"
        "int main() {\n"
        "\tUnary fn = inc;\n"
        "\treturn fn.length;\n"
        "}\n",
        GpuDiagnostic("'CFunction<int, int>' has no member 'length'", 5, 9),
    ),
    MethodMemberProbe(
        "generic-static-method-member-length",
        COLLECTIONS + "class Box<T> {\n"
        "\tclass Vector<T> items() { return new Vector<T>(); }\n"
        "}\n"
        "int main() {\n"
        "\treturn Box<int>.items.length;\n"
        "}\n",
        GpuDiagnostic("'CFunction<Vector<int>*>' has no member 'length'", 10, 9),
    ),
    MethodMemberProbe(
        "nullable-cfunction-optional-member-length",
        "int inc(int x) { return x + 1; }\n"
        "int main() {\n"
        "\tCFunction<int, int>? fn = inc;\n"
        "\treturn fn?.length ?? 0;\n"
        "}\n",
        GpuDiagnostic("'CFunction<int, int>?' has no member 'length'", 4, 9),
    ),
    MethodMemberProbe(
        "realtime-function-member-length",
        "int use(RealtimeFunction<int, int> fn) {\n\treturn fn.length;\n}\nint main() { return 0; }\n",
        GpuDiagnostic("'RealtimeFunction<int, int>' has no member 'length'", 2, 9),
    ),
    MethodMemberProbe(
        "span-uncalled-method-length",
        "int main() {\n\tint values[2] = {1, 2};\n\tSpan<int> view = Span(values);\n\treturn view.isEmpty.length;\n}\n",
        GpuDiagnostic("Instance method 'Span.isEmpty' cannot be used as a value without a call", 4, 9),
    ),
    MethodMemberProbe(
        "atomic-uncalled-method-length",
        "int main() {\n\tAtomic<int> counter = Atomic(0);\n\treturn counter.load.length;\n}\n",
        GpuDiagnostic("Instance method 'Atomic.load' cannot be used as a value without a call", 3, 9),
    ),
    MethodMemberProbe(
        "mutex-uncalled-method",
        "int main() {\n\tMutex<int> gate = Mutex(1);\n\tvar fn = gate.get;\n\treturn 0;\n}\n",
        GpuDiagnostic("Instance method 'Mutex.get' cannot be used as a value without a call", 3, 11),
    ),
    MethodMemberProbe(
        "thread-uncalled-method",
        "int work() { return 1; }\n"
        "int main() {\n"
        "\tThread<int> worker = spawn(() => work());\n"
        "\tvar fn = worker.join;\n"
        "\treturn worker.join();\n"
        "}\n",
        GpuDiagnostic("Instance method 'Thread.join' cannot be used as a value without a call", 4, 11),
    ),
)

VALID_PROBES: tuple[MethodMemberProbe, ...] = (
    MethodMemberProbe(
        "called-methods-and-span-length-field",
        COLLECTIONS + "class Node {\n"
        "\tpublic Node() {}\n"
        "\tpublic Vector<int> genericValueParams() { return new Vector<int>(); }\n"
        "\tclass Vector<int> staticItems() { return new Vector<int>(); }\n"
        "}\n"
        "Vector<int> freeItems() { return new Vector<int>(); }\n"
        "int main() {\n"
        "\tNode declaration = new Node();\n"
        "\tint a = declaration.genericValueParams().length;\n"
        "\tint b = Node.staticItems().length;\n"
        "\tint c = freeItems().length;\n"
        "\tCFunction<Vector<int>> fn = Node.staticItems;\n"
        "\tint d = fn().length;\n"
        "\tint raw[3] = {1, 2, 3};\n"
        "\tSpan<int> view = Span(raw);\n"
        "\tint e = (int)view.length + (int)view.length();\n"
        "\treturn a + b + c + d + e - 6;\n"
        "}\n",
    ),
)


def _diagnostic(pattern, stderr: str) -> GpuDiagnostic:
    match = pattern.search(stderr)
    assert match is not None, stderr
    return GpuDiagnostic(match.group(1), int(match.group(2)), int(match.group(3)))


def _compile_both(btrcc: Path, tmp_path: Path, probe: MethodMemberProbe):
    case_dir = tmp_path / probe.name
    case_dir.mkdir(parents=True, exist_ok=True)
    source = case_dir / "probe.btrc"
    source.write_text(probe.source)
    generated = case_dir / "reference.c"

    reference = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--no-cache",
            "--no-stdlib",
            "-o",
            str(generated),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={**os.environ, "BTRC_CACHE_DIR": str(case_dir / "reference-cache")},
        timeout=120,
    )
    selfhost = subprocess.run(
        [str(btrcc), "--no-stdlib", str(source)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return reference, selfhost, generated


@pytest.mark.parametrize("probe", INVALID_PROBES, ids=lambda probe: probe.name)
def test_uncalled_method_member_access_rejected_identically(
    immutable_btrcc: Path, tmp_path: Path, probe: MethodMemberProbe
) -> None:
    reference, selfhost, _ = _compile_both(immutable_btrcc, tmp_path, probe)

    assert reference.returncode == 1, reference.stderr
    assert selfhost.returncode == 1, selfhost.stderr
    ref_diag = _diagnostic(REFERENCE_DIAGNOSTIC, reference.stderr)
    sh_diag = _diagnostic(SELFHOST_DIAGNOSTIC, selfhost.stderr)
    assert ref_diag == probe.diagnostic
    assert sh_diag == ref_diag


@pytest.mark.parametrize("probe", VALID_PROBES, ids=lambda probe: probe.name)
def test_called_method_member_access_emits_byte_identical_c(
    immutable_btrcc: Path, tmp_path: Path, probe: MethodMemberProbe
) -> None:
    reference, selfhost, generated = _compile_both(immutable_btrcc, tmp_path, probe)

    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert selfhost.stdout == generated.read_text()
