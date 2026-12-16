"""Reference/self-host parity for the bounded realtime primitive foundation."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS
from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.dual_frontend_harness import REPO, strict_c11_matrix


def _compile_pair(
    semantic_btrcc: Path,
    tmp_path: Path,
    source: str,
    *,
    stdlib: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path, subprocess.CompletedProcess[str], Path]:
    program = tmp_path / "program.btrc"
    reference_c = tmp_path / "reference.c"
    selfhost_c = tmp_path / "selfhost.c"
    program.write_text(source)
    environment = {**os.environ, "BTRC_CACHE_DIR": str(tmp_path / "cache")}
    reference = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            *([] if stdlib else ["--no-stdlib"]),
            "--no-cache",
            str(program),
            "-o",
            str(reference_c),
        ],
        cwd=REPO,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    selfhost = subprocess.run(
        [str(semantic_btrcc), *([] if stdlib else ["--no-stdlib"]), str(program)],
        cwd=REPO,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if selfhost.returncode == 0:
        selfhost_c.write_text(selfhost.stdout)
    return reference, reference_c, selfhost, selfhost_c


@pytest.mark.parametrize(
    ("source", "diagnostic"),
    (
        (
            "Span<int> escaped; int main() { return 0; }",
            "Global 'escaped' cannot store nonescaping Span<T>",
        ),
        (
            "typedef CFunction<Span<int>, void*> ReturningCallback; int main() { return 0; }",
            "Generic argument 1 of Typedef 'ReturningCallback' cannot be nonescaping Span<T>",
        ),
        (
            "void inspect(Atomic<string>* value) {} int main() { return 0; }",
            "Atomic<T> payload must be bool, int, uint, long long, unsigned long long, uint32_t, uint64_t, or a raw pointer",
        ),
        (
            "int main() { Atomic<int> value = Atomic(0); value.load(MemoryOrder.RELEASE); return 0; }",
            "Atomic.load does not accept MemoryOrder.RELEASE",
        ),
        (
            "int main() { Atomic<int> value = Atomic(0); int expected = 0; "
            "value.compareExchangeStrong(&expected, 1, MemoryOrder.RELEASE, "
            "MemoryOrder.ACQUIRE); return 0; }",
            "Atomic.compareExchangeStrong failure order MemoryOrder.ACQUIRE "
            "is not allowed with success order MemoryOrder.RELEASE",
        ),
        (
            "int main() { Atomic<int> value = Atomic(0); int expected = 0; "
            "value.compareExchangeWeak(&expected, 1, MemoryOrder.RELEASE, "
            "MemoryOrder.ACQUIRE); return 0; }",
            "Atomic.compareExchangeWeak failure order MemoryOrder.ACQUIRE "
            "is not allowed with success order MemoryOrder.RELEASE",
        ),
        (
            "int main() { Atomic<long long> position = Atomic(0LL); int expected = 0; "
            "position.compareExchangeStrong(&expected, 1LL, MemoryOrder.ACQ_REL, "
            "MemoryOrder.ACQUIRE); return 0; }",
            "Argument 1 to 'Atomic.compareExchangeStrong()' expects 'long long*' but got 'int*'",
        ),
        (
            "int main() { int* values = null; Span<int> view = Span(values); return 0; }",
            "Span(pointer) requires an explicit element count",
        ),
        (
            "int main() { Span<int> view = Span(1, 1); return 0; }",
            "Span() backing must be a fixed array, a raw pointer, or an Array<T>",
        ),
        (
            "class Thing { public int x = 0; } "
            "int main() { Thing thing = Thing(); Span<int> view = Span(thing, 1); return 0; }",
            "Span() backing must be a fixed array, a raw pointer, or an Array<T>",
        ),
        (
            'int main() { int values[1] = {1}; Span<int> view = Span(values, "one"); return 0; }',
            "Span() element count must be integral",
        ),
        (
            "int main() { int count = 4; int values[count]; Span<int> view = Span(values); return 0; }",
            "Span(array) requires a fixed constant extent",
        ),
        (
            "int main() { Atomic<int> first = Atomic(0); Atomic<int> second = first; return 0; }",
            "cannot copy an Atomic<T> owner; initialize with Atomic(value)",
        ),
        (
            "class Box<T> { public T value; public Box(T value) { self.value = value; } } "
            "int main() { int values[1] = {1}; Span<int> view = Span(values); "
            "Box<Span<int>> box = new Box<Span<int>>(view); return 0; }",
            "Variable 'box' cannot contain nonescaping Span<T> in aggregate or managed storage",
        ),
        (
            "ReadOnlySpan<int> escaped; int main() { return 0; }",
            "Global 'escaped' cannot store nonescaping Span<T>",
        ),
        (
            "ReadOnlySpan<int> leak(int* values) { return Span(values, 4); } int main() { return 0; }",
            "Return type of function 'leak' cannot be nonescaping Span<T>",
        ),
        (
            "int main() { int values[4]; ReadOnlySpan<int> view = Span(values); "
            "var count = () => { return view.length(); }; return (int)count(); }",
            "A lambda cannot capture nonescaping Span 'view'",
        ),
        (
            "int main() { int values[4]; ReadOnlySpan<int> view = Span(values); view.trySet(0, 1); return 0; }",
            "Span<const T>.trySet is not available",
        ),
        (
            "class Box<T> { public T value; } "
            "int main() { Box<ReadOnlySpan<int>> box = new Box<ReadOnlySpan<int>>(); return 0; }",
            "Variable 'box' cannot contain nonescaping Span<T> in aggregate or managed storage",
        ),
        (
            "class Box<T> { public T value; } "
            "int main() {\n    Box<const int> box = new Box<const int>();\n    return 0;\n}",
            "Generic argument 1 for 'Box' is invalid: generic arguments cannot be const-qualified",
        ),
        (
            "void fill(Span<int> values) { values.trySet(0, 1); } "
            "int main() { int values[4]; ReadOnlySpan<int> view = Span(values); fill(view); return 0; }",
            "Argument 'values' to 'fill()' expects 'Span<int>' but got 'Span<const int>'",
        ),
        (
            "int main() { int values[4]; Span<int> view = Span(values); "
            "ReadOnlySpan<int> readOnly = Span(values); var either = true ? view : readOnly; return 0; }",
            "Ternary branches have incompatible types 'Span<int>' and 'Span<const int>'",
        ),
        (
            "struct Holder { Atomic<int> value; }; int main() { Holder first; Holder second = first; return 0; }",
            "Struct field 'Holder.value' cannot embed an Atomic<T> owner in shallow copyable storage; "
            "keep Atomic<T> as a direct class field or local owner",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); v[0] = 3; return 0; }",
            "Cannot write to read-only 'Span<const T>'",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); v[0] += 1; return 0; }",
            "Cannot write to read-only 'Span<const T>'",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); v[0]++; return 0; }",
            "Cannot write to read-only 'Span<const T>'",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); v.fill(1); return 0; }",
            "Span<const T>.fill is not available",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); v.copyFrom(v); return 0; }",
            "Span<const T>.copyFrom is not available",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<const int> v = Span(a); "
            "var u = v.reinterpret<unsigned int>(); return (int)u.length; }",
            "Cannot reinterpret read-only 'Span<const int>' as mutable 'Span<unsigned int>'",
        ),
        (
            "int main() { int a[2] = {1, 2}; Span<int> v = Span(a); "
            "var u = v.reinterpret<string>(); return (int)u.length; }",
            "Span<T> element type must be realtime POD without managed ownership",
        ),
        (
            "int main() { const int a[2] = {1, 2}; Span<int> v = Span(a); return (int)v.length; }",
            "Cannot assign 'Span<const int>' to variable 'v' of type 'Span<int>'",
        ),
        (
            "@nothrow int f(Span<int> s) { return s[0]; } int main() { return 0; }",
            "@nothrow callable 'f' reaches forbidden throw operation 'Span indexing' via f",
        ),
        (
            "@nothrow size_t f(Span<int> s) { return s.slice((size_t)0, (size_t)1).length; } int main() { return 0; }",
            "@nothrow callable 'f' reaches forbidden throw operation 'Span.slice' via f",
        ),
        (
            "@nothrow size_t f(Span<int> s) { return s.reinterpret<unsigned int>().length; } int main() { return 0; }",
            "@nothrow callable 'f' reaches forbidden throw operation 'Span.reinterpret' via f",
        ),
        (
            "@nothrow size_t f(Span<int> s) { return s.asBytes().length; } int main() { return 0; }",
            "@nothrow callable 'f' reaches forbidden throw operation 'Span.asBytes' via f",
        ),
    ),
    ids=(
        "span-escape",
        "span-callback-return",
        "atomic-pointer-payload",
        "load-order",
        "cas-order",
        "cas-expected-width",
        "span-count",
        "span-invalid-backing",
        "span-class-backing",
        "span-invalid-extent",
        "span-vla",
        "atomic-copy",
        "generic-span-escape",
        "read-only-span-escape",
        "read-only-span-return",
        "read-only-span-capture",
        "read-only-span-write",
        "boxed-read-only-span",
        "const-generic-argument-position",
        "read-only-span-narrowing",
        "mixed-span-ternary",
        "aggregate-atomic-copy",
        "const-span-index-write",
        "const-span-compound-write",
        "const-span-increment",
        "const-span-fill",
        "const-span-copy-from",
        "const-span-reinterpret-mutable",
        "nonpod-span-reinterpret",
        "const-array-to-mutable-span",
        "nothrow-span-index",
        "nothrow-span-slice",
        "nothrow-span-reinterpret",
        "nothrow-span-as-bytes",
    ),
)
def test_invalid_contract_diagnostics_are_exactly_equal(
    semantic_btrcc: Path,
    tmp_path: Path,
    source: str,
    diagnostic: str,
) -> None:
    reference, _reference_c, selfhost, _selfhost_c = _compile_pair(
        semantic_btrcc,
        tmp_path,
        source,
    )

    assert reference.returncode == 1
    assert selfhost.returncode == 1
    reference_identity = diagnostic_identity(reference.stderr)
    selfhost_identity = diagnostic_identity(selfhost.stderr)
    assert diagnostic in reference_identity[0]
    assert selfhost_identity == reference_identity


@pytest.mark.parametrize(
    ("payload", "proof"),
    [
        ("unsigned long long", "ATOMIC_LLONG_LOCK_FREE == 2"),
        ("uint32_t", "_Generic((uint32_t)0"),
        ("uint64_t", "_Generic((uint64_t)0"),
    ],
)
def test_unsigned_atomic_uses_target_proof_and_weak_retry(semantic_btrcc, tmp_path, payload, proof):
    reference, reference_c, selfhost, selfhost_c = _compile_pair(
        semantic_btrcc,
        tmp_path,
        """
        int main() {
            Atomic<PAYLOAD> counter = Atomic((PAYLOAD)0);
            PAYLOAD expected = (PAYLOAD)0;
            while (!counter.compareExchangeWeak(&expected, (PAYLOAD)1,
                    MemoryOrder.ACQ_REL, MemoryOrder.ACQUIRE)) {}
            return counter.load(MemoryOrder.ACQUIRE) == (PAYLOAD)1 ? 0 : 1;
        }
        """.replace("PAYLOAD", payload),
    )
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference_c.read_bytes() == selfhost_c.read_bytes()
    emitted = reference_c.read_text()
    assert proof in emitted
    assert "atomic_compare_exchange_weak_explicit" in emitted
    strict_c11_matrix(("unsigned_counter", reference_c), tmp_path)


def test_signed_frame_atomic_proves_the_alias_and_rejects_conditional_lock_freedom(
    semantic_btrcc: Path, tmp_path: Path
) -> None:
    reference, reference_c, selfhost, selfhost_c = _compile_pair(
        semantic_btrcc,
        tmp_path,
        """
        typedef long long Frame;
        @realtime long long advance(Atomic<Frame>* cells) {
            Frame expected = -4294967297LL;
            if (!cells[0].compareExchangeStrong(
                    &expected, 4294967297LL, MemoryOrder.ACQ_REL, MemoryOrder.ACQUIRE)) { return -1LL; }
            return cells[0].load(MemoryOrder.ACQUIRE);
        }
        int main() {
            Atomic<Frame> position = Atomic(0LL);
            position.store(-4294967297LL, MemoryOrder.RELEASE);
            return advance(&position) == 4294967297LL ? 0 : 1;
        }
        """,
    )
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference_c.read_bytes() == selfhost_c.read_bytes()
    generated = reference_c.read_text()
    assert "_Atomic(Frame)* cells" in generated
    assert generated.count("ATOMIC_LLONG_LOCK_FREE == 2") == 1
    assert "ATOMIC_INT_LOCK_FREE" not in generated
    strict_c11_matrix(("frame", reference_c), tmp_path)

    # Substitute the C11 value for a target where this type is only sometimes lock-free.
    unsupported = tmp_path / "conditional.c"
    unsupported.write_text(generated.replace("ATOMIC_LLONG_LOCK_FREE == 2", "1 == 2"))
    for compiler in HOST_C_COMPILERS:
        rejected = subprocess.run(
            [compiler, "-std=c11", "-pedantic-errors", "-fsyntax-only", str(unsupported)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert rejected.returncode != 0, compiler


@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda compiler: Path(compiler).name)
def test_valid_primitives_have_strict_c11_runtime_parity(
    semantic_btrcc: Path,
    tmp_path: Path,
    c_compiler: str,
) -> None:
    reference, reference_c, selfhost, selfhost_c = _compile_pair(
        semantic_btrcc,
        tmp_path,
        """
        typedef CFunction<int, Span<const int>> BorrowingCallback;
        long long unusedPosition(Atomic<long long>* position) {
            return position->load(MemoryOrder.ACQUIRE);
        }
        int sumSpan(Span<const int> values) {
            int first = 0;
            int second = 0;
            int third = 0;
            if (!values.tryGet(0, &first) || !values.tryGet(1, &second) ||
                    !values.tryGet(2, &third)) { return -1; }
            return first + second + third;
        }
        uint readAtomic(Atomic<uint>* value) {
            return value->load(MemoryOrder.ACQUIRE);
        }
        bool advanceAtomic(Atomic<uint>* value) {
            uint expected = 1u;
            return value->compareExchangeStrong(
                &expected, 2u, MemoryOrder.ACQ_REL, MemoryOrder.ACQUIRE);
        }
        int main() {
            int values[3] = {11, 13, 17};
            Span<int> view = Span(values);
            int output = -1;
            if (!view.tryGet(1, &output) || output != 13) { return 1; }
            if (view.tryGet(4, &output) || output != 13) { return 2; }
            if (view.trySet(4, 99) || values[2] != 17) { return 3; }
            int sum = 0;
            for value in view { sum += value; }
            if (sum != 41) { return 4; }
            BorrowingCallback callback = sumSpan;
            if (callback(Span((const int*)values, (size_t)3)) != 41) { return 7; }
            Atomic<uint> state = Atomic(1u);
            if (readAtomic(&state) != 1u || !advanceAtomic(&state)) { return 5; }
            return state.load(MemoryOrder.ACQUIRE) == 2u ? 0 : 6;
        }
        """,
    )
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr

    for frontend, generated in (("reference", reference_c), ("selfhost", selfhost_c)):
        emitted = generated.read_text()
        assert "ATOMIC_INT_LOCK_FREE == 2" in emitted
        assert "ATOMIC_LLONG_LOCK_FREE" not in emitted
        executable = tmp_path / f"{frontend}-{Path(c_compiler).name}"
        built = subprocess.run(
            [
                c_compiler,
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                str(generated),
                "-o",
                str(executable),
                "-lm",
                "-lpthread",
            ],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert built.returncode == 0, built.stderr
        executed = subprocess.run(
            [str(executable)],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert executed.returncode == 0, executed.stderr


READ_ONLY_SPAN = """
int total(ReadOnlySpan<int> values) {
    int sum = 0;
    for value in values { sum += value; }
    return sum;
}
int main() {
    int values[3] = {11, 13, 17};
    ReadOnlySpan<int> view = Span(values);
    int first = 0;
    if (!view.tryGet(0, &first) || first != 11) { return 1; }
    return total(view) == 41 && (int)view.length() == 3 ? 0 : 2;
}
"""


def test_read_only_span_is_the_spelling_of_a_span_of_const(semantic_btrcc: Path, tmp_path: Path) -> None:
    spelled = tmp_path / "spelled"
    spelled.mkdir()
    reference, reference_c, selfhost, selfhost_c = _compile_pair(semantic_btrcc, spelled, READ_ONLY_SPAN)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert selfhost_c.read_text() == reference_c.read_text()
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    rewritten = READ_ONLY_SPAN.replace("ReadOnlySpan<int>", "Span<const int>")
    same, same_c, _, _ = _compile_pair(semantic_btrcc, canonical, rewritten)
    assert same.returncode == 0, same.stderr
    assert same_c.read_text() == reference_c.read_text()
    if not HOST_C_COMPILERS:
        pytest.skip("needs a C compiler")
    executable = tmp_path / "read-only-span"
    built = subprocess.run(
        [
            HOST_C_COMPILERS[0],
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            str(reference_c),
            "-o",
            str(executable),
            "-lm",
            "-lpthread",
        ],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert built.returncode == 0, built.stderr
    assert subprocess.run([str(executable)], check=False, timeout=30).returncode == 0


ARRAY_SPAN = """
int total(ReadOnlySpan<int> values) {
    int sum = 0;
    for value in values { sum += value; }
    return sum;
}
void scale(Span<int> values, int factor) {
    for (size_t index = 0; index < values.length(); index++) {
        int value = 0;
        if (values.tryGet(index, &value)) { values.trySet(index, value * factor); }
    }
}
int fromParameter(Array<int> values) {
    ReadOnlySpan<int> view = Span(values);
    return total(view);
}
int main() {
    Array<int> values = Array(4);
    for (int index = 0; index < values.length; index++) { values[index] = index + 1; }
    Span<int> view = Span(values);
    scale(view, 2);
    ReadOnlySpan<int> readOnly = Span(values);
    if (total(readOnly) != 20 || total(view) != 20) { return 1; }
    if (total(Span(values)) != 20 || fromParameter(values) != 20) { return 2; }
    var count = () => {
        Span<int> captured = Span(values);
        return (int)captured.length();
    };
    ReadOnlySpan<int> either = count() > 2 ? view : Span(values);
    ReadOnlySpan<int> other = count() > 2 ? readOnly : Span(values);
    if (count() != 4 || total(either) != 20 || total(other) != 20) { return 3; }
    return values[3] == 8 ? 0 : 4;
}
"""


def test_a_span_over_an_array_borrows_its_slots(semantic_btrcc: Path, tmp_path: Path) -> None:
    reference, reference_c, selfhost, selfhost_c = _compile_pair(semantic_btrcc, tmp_path, ARRAY_SPAN, stdlib=True)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert selfhost_c.read_text() == reference_c.read_text()
    if not HOST_C_COMPILERS:
        pytest.skip("needs a C compiler")
    executable = tmp_path / "array-span"
    built = subprocess.run(
        [
            HOST_C_COMPILERS[0],
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            str(reference_c),
            "-o",
            str(executable),
            "-lm",
            "-lpthread",
        ],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert built.returncode == 0, built.stderr
    assert subprocess.run([str(executable)], check=False, timeout=30).returncode == 0


@pytest.mark.parametrize(
    ("source", "diagnostic"),
    (
        (
            "int main() { Array<int> values = Array(4); Span<int> view = Span(values); "
            "values.free(); return (int)view.length(); }",
            "Cannot free borrowed owner 'values' while 'view' still borrows it",
        ),
        (
            "int main() { Array<int> values = Array(4); Span<int> view = Span(values); "
            "values = Array(2); return (int)view.length(); }",
            "Cannot reassign borrowed owner 'values' while 'view' still borrows it",
        ),
        (
            "int main() { Array<int> values = Array(4); Span<int> view = Span(values, 2); return (int)view.length(); }",
            "Span(Array<T>) takes its length from the array",
        ),
        (
            "class Holder { public Array<int> values = Array(4); } "
            "int main() { Holder holder = Holder(); Span<int> view = Span(holder.values); "
            "return (int)view.length(); }",
            "Span(Array<T>) backing must be a local or parameter name",
        ),
        (
            "Array<int> make() { return Array(4); } "
            "int main() { Span<int> view = Span(make()); return (int)view.length(); }",
            "Span(Array<T>) backing must be a local or parameter name",
        ),
        (
            "int main() { Array<int>? values = Array(4); Span<int> view = Span(values); return (int)view.length(); }",
            "Span(Array<T>) backing cannot be nullable",
        ),
        (
            "int main() { Array<string> names = Array(2); var view = Span(names); return (int)view.length(); }",
            "Span<T> element type must be realtime POD without managed ownership",
        ),
        (
            "import Library.Core.Bytes.Bytes;\n"
            "int main() { Bytes data = Bytes(); var view = Span(data); return (int)view.length(); }",
            "Span() backing must be a fixed array, a raw pointer, or an Array<T>",
        ),
        (
            "import Library.Core.Bytes;\nint main() { var view = Bytes.zeros(4).asSpan(); return (int)view.length; }",
            "Borrowed Span<T> local cannot borrow from a temporary managed owner; bind the owner to a local first",
        ),
        (
            "import Library.Core.Bytes;\n"
            "int main() { Bytes data = Bytes.zeros(4); var view = data.asSpan(); "
            "data = Bytes.zeros(2); return (int)view.length; }",
            "Cannot reassign borrowed owner 'data' while 'view' still borrows it",
        ),
        (
            "import Library.Media.Realtime.OwnedBuffer;\n"
            "int main() { OwnedBuffer<int> buf = OwnedBuffer((size_t)4); var view = buf.asSpan(); "
            "buf.close(); return (int)view.length; }",
            "Cannot close borrowed owner 'buf' while 'view' still borrows it",
        ),
    ),
    ids=(
        "free-while-borrowed",
        "reassign-while-borrowed",
        "explicit-length",
        "field-backing",
        "temporary-backing",
        "nullable-backing",
        "managed-element",
        "bytes-backing",
        "bytes-temporary-span",
        "bytes-reassign-while-borrowed",
        "owned-buffer-close-while-borrowed",
    ),
)
def test_array_span_refusals_are_exactly_equal(
    semantic_btrcc: Path, tmp_path: Path, source: str, diagnostic: str
) -> None:
    reference, _reference_c, selfhost, _selfhost_c = _compile_pair(semantic_btrcc, tmp_path, source, stdlib=True)
    assert reference.returncode == 1
    assert selfhost.returncode == 1
    reference_identity = diagnostic_identity(reference.stderr)
    assert diagnostic in reference_identity[0]
    assert diagnostic_identity(selfhost.stderr) == reference_identity


@pytest.mark.parametrize("misses", [1, 3, 4])
def test_bank_switch_rechecks_a_reopened_bank(semantic_btrcc: Path, tmp_path: Path, misses: int) -> None:
    """A delayed reader remembers bank 0 while the writer publishes 1 and starts reopening 0."""
    if not HOST_C_COMPILERS:
        pytest.skip("needs a C compiler")
    source = (REPO / "src/stdlib/Media/Realtime/BankSwitch.btrc").read_text(encoding="utf-8")
    # Supply only the remembered selector. The real pin, recheck, rollback and retry run unmodified.
    selection = "int bank = (int)banks->cells[BANK_SWITCH_PUBLISHED].load(MemoryOrder.ACQUIRE);"
    assert source.count(selection) == 1
    source = source.replace(selection, selection + f"\n\t\t\tif (attempt < {misses}) {{ bank = 0; }}")
    source += """
int main() {
    struct BankSwitchStorage* raw = null;
    if (!BankSwitches.tryOpen(&raw)) { return 1; }
    BankSwitches.publish(raw, 0);
    BankSwitches.publish(raw, 1);
    // The first step of publish(raw, 0), paused before updating BANK_SWITCH_PUBLISHED.
    raw->cells[BANK_SWITCH_BANK_ZERO].fetchOr(1u, MemoryOrder.ACQ_REL);
    int bank = BankSwitches.enter(raw);
    uint reopened = raw->cells[BANK_SWITCH_BANK_ZERO].load(MemoryOrder.ACQUIRE);
    uint selected = raw->cells[BANK_SWITCH_BANK_ONE].load(MemoryOrder.ACQUIRE);
    if (bank >= 0) { BankSwitches.leave(raw, bank); }
    BankSwitches.close(&raw);
    if (bank != EXPECTED_BANK) { return 2; }
    if (reopened != 1u) { return 3; }
    if (selected != (bank == 1 ? 3u : 1u)) { return 4; }
    return 0;
}
""".replace("EXPECTED_BANK", "1" if misses < 4 else "-1")
    reference, reference_c, selfhost, selfhost_c = _compile_pair(semantic_btrcc, tmp_path, source, stdlib=True)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference_c.read_bytes() == selfhost_c.read_bytes()
    strict_c11_matrix(("reference", reference_c), tmp_path)
    strict_c11_matrix(("selfhost", selfhost_c), tmp_path)


def test_span_nothrow_and_realtime_operations_have_strict_c11_parity(semantic_btrcc: Path, tmp_path: Path) -> None:
    if not HOST_C_COMPILERS:
        pytest.skip("needs a C compiler")
    source = """
@nothrow bool nothrowSpanOps(
    Span<unsigned int> dst, Span<const unsigned int> src, Span<const unsigned char> raw
) {
    bool ok = false;
    Span<unsigned int> sub = dst.trySlice((size_t)0, src.length, &ok);
    if (!ok) { return false; }
    sub.copyFrom(src);
    Span<unsigned int> tail = dst.trySliceFrom(src.length, &ok);
    if (!ok) { return false; }
    tail.fill(42u);
    Span<const unsigned int> words = raw.tryReinterpret<const unsigned int>(&ok);
    if (!ok || words.length != dst.length) { return false; }
    return sub.equals(src) && sub.compare(src) == 0;
}

@realtime size_t realtimeScale(Span<float> dst, Span<const float> src, float gain) {
    for (size_t i = 0; i < dst.length; i++) { dst[i] = dst[i] * gain + src[i]; }
    return dst.asBytes().length;
}

int main() {
    unsigned int dst[4] = {0u, 0u, 0u, 0u};
    const unsigned int src[2] = {10u, 20u};
    if (!nothrowSpanOps(Span(dst), Span(src), Span(dst).asBytes())) { return 1; }
    if (dst[0] != 10u || dst[1] != 20u || dst[2] != 42u || dst[3] != 42u) { return 2; }
    float a[4] = {1.0f, 2.0f, 3.0f, 4.0f};
    const float b[4] = {0.5f, 0.5f, 0.5f, 0.5f};
    if (realtimeScale(Span(a), Span(b), 2.0f) != (size_t)16) { return 3; }
    if (a[0] != 2.5f || a[3] != 8.5f) { return 4; }
    return 0;
}
"""
    reference, reference_c, selfhost, selfhost_c = _compile_pair(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference_c.read_bytes() == selfhost_c.read_bytes()
    strict_c11_matrix(("reference", reference_c), tmp_path)
    strict_c11_matrix(("selfhost", selfhost_c), tmp_path)
