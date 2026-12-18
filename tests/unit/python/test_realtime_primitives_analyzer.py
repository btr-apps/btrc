"""Direct semantic contracts for borrowed spans and typed C11 atomics."""

from __future__ import annotations

import pytest

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser


def _errors(source: str, *, unsafe: bool = False) -> list[str]:
    program = Parser(Lexer(source, "<realtime-primitives>").tokenize()).parse()
    return SemanticAnalyzer().analyze(program, unsafe=unsafe).errors


def test_raw_pointers_and_calls_require_a_marked_caller() -> None:
    function = "int read(int* p) { return *p; }"
    assert any("Raw pointer use requires @unsafe" in e for e in _errors(function + " int main() { return 0; }"))
    caller = "int main() { int value = 42; return read(&value); }"
    marked = "@unsafe " + function + " @unsafe " + caller
    assert any("@unsafe requires --unsafe" in e for e in _errors(marked))
    assert _errors(marked, unsafe=True) == []
    assert any("Raw pointer use requires @unsafe" in e for e in _errors(function + caller, unsafe=True))
    errors = _errors("@unsafe int load() { return 42; } int main() { return load(); }", unsafe=True)
    assert any("Use of an @unsafe callable requires @unsafe" in e for e in errors)


def test_runtime_provider_does_not_authorize_unsafe_calls() -> None:
    source = "@unsafe int load() { return 42; } int main() { return load(); }"
    program = Parser(Lexer(source, "<provider>").tokenize()).parse()
    errors = SemanticAnalyzer().analyze(program, unsafe=True, runtime_primitives=True).errors
    assert any("@unsafe is forbidden in protected code" in error for error in errors)
    assert any("Use of an @unsafe callable requires @unsafe" in error for error in errors)


def test_standard_library_cannot_mark_a_function_unsafe(tmp_path) -> None:
    path = str(tmp_path / "Pointer.btrc")
    source = "@unsafe int load() { return 42; } int main() { return 0; }"
    program = Parser(Lexer(source, path).tokenize()).parse()
    for decl in program.declarations:
        decl.source_file = path
    errors = SemanticAnalyzer().analyze(program, stdlib_root=str(tmp_path), unsafe=True).errors
    assert any("@unsafe is forbidden in the standard library" in e for e in errors)


@pytest.mark.parametrize("owner", [
    '[package]\nname = "btrc"',
    '[package]\nname = "btrc_stdlib_runtime"',
    '[bin.editor]\nentry = "Main.btrc"',
    '[bundle]\nname = "Editor"',
    '[checks]\nbtrc_only = true',
    '[checks]\npure_btrc = true',
    '[checks]\nnative_source_hash = "pin"',
])
def test_nested_package_cannot_override_safe_owner(tmp_path, owner) -> None:
    app = tmp_path / "project"
    nested = app / "packages" / "nested"
    nested.mkdir(parents=True)
    (app / "btrc.toml").write_text(owner)
    (nested / "btrc.toml").write_text('[package]\nname = "nested"\n')
    file = nested / "Entry.btrc"
    source = "@unsafe int main() { return 0; }"
    file.write_text(source)
    program = Parser(Lexer(source, str(file)).tokenize()).parse()
    for declaration in program.declarations:
        declaration.source_file = str(file)
    errors = SemanticAnalyzer().analyze(program, unsafe=True).errors
    assert any("@unsafe is forbidden in protected code" in e for e in errors)


def test_valid_atomic_and_span_surface_is_accepted() -> None:
    errors = _errors(
        """
        void inspect(Span<int> values) {
            assert(values.length() == (size_t)4);
            Span<int> middle = values.sliceOrEmpty(1, 2);
            assert(middle.getOr(1, -1) == 5);
            assert(middle.sliceFromOrEmpty(3).isEmpty());
        }
        int main() {
            int values[4] = {2, 3, 5, 7};
            Span<int> view = Span(values);
            inspect(view);
            Atomic<uint> cursor = Atomic(0u);
            cursor.store(1u, MemoryOrder.RELEASE);
            return cursor.load(MemoryOrder.ACQUIRE) == 1u ? 0 : 1;
        }
        """
    )
    assert errors == []


def test_span_can_borrow_a_plain_record_with_gpu_values() -> None:
    source = """
        struct Vertex { Float4 color; Float2 uv; };
        void submit(Span<const struct Vertex> vertices) {}
        int main() { return 0; }
    """
    assert _errors(source) == []


def test_projected_slice_preserves_the_lifetime_of_the_argument() -> None:
    source = """
        class Views {
            class Span<int> tail(Span<int> input) {
                return input.sliceFromOrEmpty(1);
            }
            public Span<int> forward(Span<int> input) {
                BODY
            }
        }
        int main() { return 0; }
    """
    assert _errors(source.replace("BODY", "return Views.tail(input);")) == []
    escaping = "int scratch[4]; var result = Views.tail(Span(scratch)); return result;"
    errors = _errors(source.replace("BODY", escaping))
    assert any("Cannot return Span<T> borrowing local stack storage" in error for error in errors)


def test_class_span_projects_only_an_external_record_buffer() -> None:
    template = """
        struct Samples { FIELD size_t count; };
        class Views {
            class Span<float> borrow(struct Samples plane) {
                BODY
            }
        }
        int main() { return 0; }
    """
    body = "return Span(plane.values, plane.count);"
    pointer = template.replace("FIELD", "float* values;")
    # A projected borrow cannot make a raw field safe for ordinary code.
    assert any("Raw pointer use requires @unsafe" in error for error in _errors(pointer.replace("BODY", body)))
    projection = pointer.replace("BODY", body)
    program = Parser(Lexer(projection, "<abi-record>").tokenize()).parse()
    # A runtime provider has typed primitives, not a raw pointer privilege.
    errors = SemanticAnalyzer().analyze(program, runtime_primitives=True).errors
    assert any("Raw pointer use requires @unsafe" in error for error in errors)
    for invalid in (
        template.replace("FIELD", "float values[4];").replace("BODY", body),
        pointer.replace("BODY", "float local[4]; return Span(local, 4);"),
        pointer.replace("BODY", "float local[4]; plane.values = local; " + body),
    ):
        assert any("cannot be nonescaping Span" in error for error in _errors(invalid))


def test_cfunction_may_borrow_span_parameters_without_storing_them() -> None:
    errors = _errors(
        """
        typedef CFunction<int, Span<const int>> BorrowingCallback;
        int sum(Span<const int> values) { return values.length() == (size_t)2 ? 3 : -1; }
        class CallbackHolder {
            public BorrowingCallback callback;
            public CallbackHolder(BorrowingCallback callback) { self.callback = callback; }
        }
        int main() {
            CallbackHolder holder = new CallbackHolder(sum);
            return holder.callback == null ? 1 : 0;
        }
        """
    )
    assert errors == []


def test_atomic_owner_can_be_used_through_an_explicit_pointer() -> None:
    errors = _errors(
        """
        @unsafe uint readAtomic(Atomic<uint>* value) {
            return value->load(MemoryOrder.ACQUIRE);
        }
        @unsafe bool advanceAtomic(Atomic<uint>* value) {
            uint expected = 1u;
            return value->compareExchangeStrong(
                &expected, 2u, MemoryOrder.ACQ_REL, MemoryOrder.ACQUIRE);
        }
        @unsafe int main() {
            Atomic<uint> value = Atomic(1u);
            return readAtomic(&value) == 1u && advanceAtomic(&value) ? 0 : 1;
        }
        """,
        unsafe=True,
    )
    assert errors == []


def test_atomic_raw_pointer_payload_may_point_to_const_data() -> None:
    assert (
        _errors(
            """
            @unsafe int main() {
                int value = 7;
                Atomic<const int*> pointer = Atomic((const int*)&value);
                pointer.store((const int*)&value, MemoryOrder.RELEASE);
                return *pointer.load(MemoryOrder.ACQUIRE) == 7 ? 0 : 1;
            }
            """,
            unsafe=True,
        )
        == []
    )


def test_direct_atomic_class_field_is_stable_storage() -> None:
    assert (
        _errors(
            """
            class CallbackGate {
                private Atomic<uint> state;
                public CallbackGate() { self.state.init(0u); }
                public uint load() {
                    return self.state.load(MemoryOrder.ACQUIRE);
                }
            }
            int main() {
                CallbackGate gate = new CallbackGate();
                return gate.load() == 0u ? 0 : 1;
            }
            """
        )
        == []
    )


def test_atomic_pointer_inside_generic_storage_is_not_an_owner_copy() -> None:
    assert (
        _errors(
            """
            class Box<T> {
                public T value;
                public Box(T value) { self.value = value; }
            }
            @unsafe int main() {
                Atomic<int> value = Atomic(0);
                Box<Atomic<int>*> box = new Box<Atomic<int>*>(&value);
                return box.value->load(MemoryOrder.RELAXED);
            }
            """,
            unsafe=True,
        )
        == []
    )


@pytest.mark.parametrize(
    "source, diagnostic",
    [
        (
            "Span<int> escaped; int main() { return 0; }",
            "Global 'escaped' cannot store nonescaping Span<T>",
        ),
        (
            "Span<int> leak(Span<int> value) { return value; }",
            "Return type of function 'leak' cannot be nonescaping Span<T>",
        ),
        (
            "typedef CFunction<Span<int>, void*> ReturningCallback; int main() { return 0; }",
            "Generic argument 1 of Typedef 'ReturningCallback' cannot be nonescaping Span<T>",
        ),
        (
            "class Holder { public Span<int> value; } int main() { return 0; }",
            "Field 'Holder.value' cannot store nonescaping Span<T>",
        ),
        (
            "int main() { Atomic<string> value; return 0; }",
            "Atomic<T> payload must be bool, int, uint, long long, unsigned long long, uint32_t, uint64_t, or a raw pointer",
        ),
        (
            "int main() { Atomic<const int> value; return 0; }",
            "Atomic<T> payload must be bool, int, uint, long long, unsigned long long, uint32_t, uint64_t, or a raw pointer",
        ),
        (
            "int main() { Atomic<volatile unsigned long long> value; return 0; }",
            "Atomic<T> payload must be bool, int, uint, long long, unsigned long long, uint32_t, uint64_t, or a raw pointer",
        ),
        (
            "int main() { Atomic<const long long> value; return 0; }",
            "Atomic<T> payload must be bool, int, uint, long long, unsigned long long, uint32_t, uint64_t, or a raw pointer",
        ),
        (
            "Atomic<int> copy(Atomic<int> value) { return value; }",
            "Atomic<T> owner cannot be passed by value",
        ),
        (
            "int main() { const int values[1] = {1}; Span<const int> view = Span(values); "
            "view.trySet(0, 2); return 0; }",
            "Span<const T>.trySet is not available",
        ),
        (
            "int main() { int count = 4; int values[count]; Span<int> view = Span(values); return 0; }",
            "Span(array) requires a fixed constant extent",
        ),
        (
            "class Box<T> { public T value; public Box(T value) { self.value = value; } } "
            "int main() { int values[1] = {1}; Span<int> view = Span(values); "
            "Box<Span<int>> box = new Box<Span<int>>(view); return 0; }",
            "cannot contain nonescaping Span<T> in aggregate or managed storage",
        ),
        (
            "struct Holder { Atomic<int> value; }; int main() { Holder first; Holder second = first; return 0; }",
            "cannot embed an Atomic<T> owner in shallow copyable storage",
        ),
    ],
)
def test_storage_domains_fail_closed(source: str, diagnostic: str) -> None:
    assert any(diagnostic in error for error in _errors(source))


@pytest.mark.parametrize(
    "operation, order, diagnostic",
    [
        ("value.load", "MemoryOrder.RELEASE", "Atomic.load does not accept MemoryOrder.RELEASE"),
        ("value.store", "MemoryOrder.ACQUIRE", "Atomic.store does not accept MemoryOrder.ACQUIRE"),
        ("value.load", "order", "Atomic.load requires a literal MemoryOrder member"),
    ],
)
def test_atomic_order_domains_are_exact(operation: str, order: str, diagnostic: str) -> None:
    prelude = "MemoryOrder order = MemoryOrder.RELAXED;" if order == "order" else ""
    argument = f"0, {order}" if operation.endswith("store") else order
    source = f"int main() {{ Atomic<int> value = Atomic(0); {prelude} {operation}({argument}); return 0; }}"
    assert any(diagnostic in error for error in _errors(source))


@pytest.mark.parametrize(
    "success, failure, accepted",
    [
        ("RELAXED", "RELAXED", True),
        ("RELEASE", "RELAXED", True),
        ("ACQUIRE", "ACQUIRE", True),
        ("ACQ_REL", "ACQUIRE", True),
        ("SEQ_CST", "SEQ_CST", True),
        ("RELAXED", "ACQUIRE", False),
        ("RELEASE", "ACQUIRE", False),
        ("ACQUIRE", "SEQ_CST", False),
        ("ACQ_REL", "SEQ_CST", False),
    ],
)
def test_compare_exchange_failure_order_is_not_stronger(
    success: str,
    failure: str,
    accepted: bool,
) -> None:
    errors = _errors(
        f"""
        int main() {{
            Atomic<int> value = Atomic(0);
            int expected = 0;
            value.compareExchangeStrong(
                &expected, 1, MemoryOrder.{success}, MemoryOrder.{failure});
            return 0;
        }}
        """
    )
    matching = [error for error in errors if "failure order" in error]
    assert bool(matching) is (not accepted)
