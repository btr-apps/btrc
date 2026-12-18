"""Runtime primitives belong to compiler runtime providers, and raw pointers to nobody.

A runtime provider is a ``--bootstrap-runtime`` source under the SDK runtime
root. It may name ObjectRef, TypeRef, FieldSlot, NativeBlock, CallbackRef and
ThreadLocal. Every other source gets a diagnostic, and no source gets raw
pointers without ``--unsafe`` plus ``@unsafe``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.ir.bootstrap import prepare_bootstrap_provider
from src.compiler.python.ir.lowering.types import CodegenError
from src.compiler.python.ir.nodes import (
    CType,
    IRBlock,
    IRCall,
    IRFunctionDef,
    IRGlobalDecl,
    IRInclude,
    IRModule,
    IRParam,
    IRReturn,
    IRUnaryOp,
    IRVar,
)
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from src.compiler.python.runtime import primitives

DEPENDENCY = "--bootstrap-runtime requires self-contained functions without helpers, externals or indirect calls"

PROVIDER = """
struct Header { int count; };
ThreadLocal<int> depth;

@noThrow
int retained(ObjectRef object) { return object.strong().load(MemoryOrder.ACQUIRE); }

@noThrow
uintptr_t slot(FieldSlot field, ObjectRef owner) { return field.identity() + field.offset(owner); }

@noThrow
bool leaf(TypeRef type) { return type.isLeaf() || !type.traces(); }

@noThrow
int first(NativeBlock block) { return block.view<Header>().count; }

@noThrow
int enter() {
    depth.set(depth.get() + 1);
    return depth.get();
}

@noThrow
void visit(CallbackRef<void, ObjectRef> visitor, ObjectRef object) { visitor(object); }
"""


def _errors(source: str, *, provider: bool = False, unsafe: bool = False) -> list[str]:
    program = Parser(Lexer(source, "<runtime-primitives>").tokenize()).parse()
    return SemanticAnalyzer().analyze(program, runtime_primitives=provider, unsafe=unsafe).errors


def test_runtime_provider_accepts_every_typed_primitive() -> None:
    assert _errors(PROVIDER, provider=True) == []


@pytest.mark.parametrize(
    ("source", "name"),
    (
        ("void probe(ObjectRef object) {} int main() { return 0; }", "ObjectRef"),
        ("void probe(TypeRef type) {} int main() { return 0; }", "TypeRef"),
        ("void probe(FieldSlot slot) {} int main() { return 0; }", "FieldSlot"),
        ("void probe(NativeBlock? block) {} int main() { return 0; }", "NativeBlock"),
        ("ThreadLocal<int> depth; int main() { return 0; }", "ThreadLocal"),
        ("void probe(CallbackRef<void, int> callback) {} int main() { return 0; }", "CallbackRef"),
        ("int main() { NativeBlock.allocate(64, 16); return 0; }", "NativeBlock"),
    ),
)
def test_app_code_cannot_name_a_runtime_primitive(source: str, name: str) -> None:
    expected = primitives.PRIVILEGE.format(name=name)
    assert any(expected in error for error in _errors(source))
    # --unsafe and @unsafe never widen to the runtime primitives.
    assert any(expected in error for error in _errors(source, unsafe=True))


def test_a_program_type_keeps_its_own_meaning() -> None:
    source = "class ObjectRef { public int id; } int main() { ObjectRef o = ObjectRef(); return o.id; }"
    assert _errors(source) == []


@pytest.mark.parametrize(
    "body",
    (
        "int* p = null; return 0;",
        "int value = 0; long word = (long)(&value); return 0;",
        "char* bytes = (char*)0; return 0;",
        "free(null); return 0;",
        "calloc(1, 8); return 0;",
        "int a = 0; int b = 0; memcpy(&a, &b, 4); return 0;",
        "int a = 0; memset(&a, 0, 4); return 0;",
    ),
)
def test_runtime_provider_has_no_raw_pointer_privilege(body: str) -> None:
    source = "@noThrow int probe() { " + body + " }"
    assert any("Raw pointer use requires @unsafe" in error for error in _errors(source, provider=True))


def test_runtime_provider_spells_callbacks_as_callback_ref() -> None:
    source = "@noThrow void visit(CFunction<void, int> callback) { callback(1); }"
    assert any(primitives.CALLBACK_SPELLING in error for error in _errors(source, provider=True))


def test_runtime_provider_cannot_redeclare_a_primitive() -> None:
    errors = _errors("class ObjectRef { public int id; }", provider=True)
    assert any(primitives.REDECLARED.format(name="ObjectRef") in error for error in errors)


@pytest.mark.parametrize(
    ("source", "message"),
    (
        ("@noThrow int probe() { ThreadLocal<int> local; return 0; }", primitives.THREAD_LOCAL_PLACEMENT),
        ("@noThrow int probe(ThreadLocal<int> value) { return 0; }", primitives.THREAD_LOCAL_PLACEMENT),
        ("ThreadLocal<string> name;", primitives.THREAD_LOCAL_PAYLOAD),
        ("struct Pair { int a; int b; }; ThreadLocal<struct Pair> pair;", primitives.THREAD_LOCAL_PAYLOAD),
    ),
)
def test_thread_local_is_scalar_file_scope_storage(source: str, message: str) -> None:
    assert any(message in error for error in _errors(source, provider=True))


@pytest.mark.parametrize(
    "call",
    ("block.view()", "block.view<int>()", "block.view<Header, Header>()", "block.view<Header*>()"),
)
def test_native_block_view_names_one_record(call: str) -> None:
    source = "struct Header { int count; }; @noThrow void probe(NativeBlock block) { " + call + "; }"
    assert any(primitives.VIEW_GENERIC in error for error in _errors(source, provider=True))


def test_primitive_members_are_operations_not_values() -> None:
    source = "@noThrow void probe(ObjectRef object) { var count = object.strong; }"
    errors = _errors(source, provider=True)
    assert any("Runtime primitive method 'ObjectRef.strong' cannot be used as a value without a call" in e for e in errors)


def test_unknown_primitive_member_is_rejected() -> None:
    errors = _errors("@noThrow void probe(ObjectRef object) { object.weak(); }", provider=True)
    assert any("ObjectRef has no method 'weak'" in error for error in errors)


def _sdk(tmp_path: Path) -> tuple[Path, Path]:
    stdlib = tmp_path / "sdk" / "stdlib"
    runtime = tmp_path / "sdk" / "runtime"
    stdlib.mkdir(parents=True)
    (runtime / "core").mkdir(parents=True)
    return stdlib, runtime


def test_only_a_file_inside_the_runtime_root_is_a_provider(tmp_path: Path) -> None:
    stdlib, runtime = _sdk(tmp_path)
    inside = runtime / "core" / "Probe.btrc"
    inside.write_text("")
    outside = tmp_path / "Probe.btrc"
    outside.write_text("")
    assert primitives.runtime_provider_file(str(inside), str(stdlib))
    assert not primitives.runtime_provider_file(str(outside), str(stdlib))
    assert not primitives.runtime_provider_file("<string>", str(stdlib))
    assert not primitives.runtime_provider_file(str(runtime / ".." / "Probe.btrc"), str(stdlib))
    # A link in either direction never gains the privilege.
    escape = runtime / "core" / "Escape.btrc"
    os.symlink(outside, escape)
    assert not primitives.runtime_provider_file(str(escape), str(stdlib))
    alias = tmp_path / "Alias.btrc"
    os.symlink(inside, alias)
    assert not primitives.runtime_provider_file(str(alias), str(stdlib))


def test_bootstrap_privilege_follows_the_path_not_an_option(tmp_path: Path, monkeypatch) -> None:
    _stdlib, runtime = _sdk(tmp_path)
    monkeypatch.setattr(primitives, "runtime_root", lambda _stdlib_root: str(runtime))
    source = "@noThrow\nuintptr_t identify(ObjectRef object) { return object.identity(); }\n"
    provider = runtime / "core" / "Identity.btrc"
    provider.write_text(source)
    accepted = Compiler().compile(source, str(provider), CompilerOptions(bootstrap_runtime=True))
    assert accepted.successful, accepted.failure
    assert "__btrc_rt_object_identity(" in accepted.c_source
    forged = tmp_path / "Identity.btrc"
    forged.write_text(source)
    rejected = Compiler().compile(source, str(forged), CompilerOptions(bootstrap_runtime=True))
    assert not rejected.successful
    assert primitives.PRIVILEGE.format(name="ObjectRef") in str(rejected.failure)
    # Without --bootstrap-runtime even the runtime tree is ordinary code.
    hosted = Compiler().compile(source, str(provider), CompilerOptions())
    assert not hosted.successful


def _module(call, *, globals_=()) -> IRModule:
    function = IRFunctionDef(
        name="probe",
        return_type=CType(text="uintptr_t"),
        params=[IRParam(c_type=CType(text="void*"), name="object")],
        body=IRBlock(stmts=[IRReturn(value=call)]),
    )
    return IRModule(function_defs=[function], global_decls=list(globals_))


def _identity(provenance: str = "ObjectRef.identity") -> IRCall:
    return IRCall(callee="__btrc_rt_object_identity", args=[IRVar(name="object")], realtime_provenance=provenance)


def test_certified_primitive_is_a_runtime_provider_operation() -> None:
    prepare_bootstrap_provider(_module(_identity()), runtime_provider=True)
    with pytest.raises(CodegenError, match=DEPENDENCY):
        prepare_bootstrap_provider(_module(_identity()))


@pytest.mark.parametrize(
    "call",
    (
        _identity(""),
        _identity("Atomic.load"),
        IRCall(callee="free", args=[IRVar(name="object")]),
        IRCall(callee="memcpy", args=[IRVar(name="object")], realtime_provenance="Span.copyFrom"),
    ),
)
def test_forged_calls_have_no_certificate(call: IRCall) -> None:
    with pytest.raises(CodegenError, match=DEPENDENCY):
        prepare_bootstrap_provider(_module(call), runtime_provider=True)


def test_header_atomics_need_the_typed_header_view() -> None:
    header = IRCall(callee="__btrc_rt_object_strong", args=[IRVar(name="object")], realtime_provenance="ObjectRef.strong")
    load = IRCall(
        callee="atomic_load_explicit",
        args=[IRUnaryOp(op="&", operand=header), IRVar(name="memory_order_acquire")],
        realtime_provenance="Atomic.load",
    )
    module = _module(load)
    prepare_bootstrap_provider(module, runtime_provider=True)
    assert IRInclude("stdatomic.h") in module.preprocessor_decls
    unproven = IRCall(
        callee="atomic_load_explicit",
        args=[IRVar(name="object"), IRVar(name="memory_order_acquire")],
        realtime_provenance="Atomic.load",
    )
    with pytest.raises(CodegenError, match=DEPENDENCY):
        prepare_bootstrap_provider(_module(unproven), runtime_provider=True)


def test_thread_local_storage_is_the_only_provider_global() -> None:
    depth = IRGlobalDecl(c_type=CType(text="_Thread_local int"), name="depth")
    prepare_bootstrap_provider(_module(_identity(), globals_=[depth]), runtime_provider=True)
    with pytest.raises(CodegenError, match=DEPENDENCY):
        prepare_bootstrap_provider(_module(IRVar(name="depth"), globals_=[depth]))
    shared = IRGlobalDecl(c_type=CType(text="int"), name="shared")
    with pytest.raises(CodegenError, match=DEPENDENCY):
        prepare_bootstrap_provider(_module(_identity(), globals_=[shared]), runtime_provider=True)
