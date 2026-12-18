"""Check a runtime provider's actual dependencies after all Stage 5 rewrites."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from ..runtime.catalog import RuntimeHelperCatalog
from .lowering.types import CodegenError
from .nodes import IRCall, IRFunctionRef, IRInclude, IRModule, IRUnaryOp, IRVar, IRVarDecl

_SPAN_OPERATIONS = {"memmove": "Span.copyFrom", "memset": "Span.fill", "memcmp": "Span.compare"}
_DEPENDENCY = "--bootstrap-runtime requires self-contained functions without helpers, externals or indirect calls"


_HEADER_VIEWS = frozenset({"ObjectRef.strong", "ObjectRef.edges", "ObjectRef.flags"})


def _thread_local(declaration) -> bool:
    # ThreadLocal<T> is the only file-scope storage a provider can declare.
    return declaration.c_type.text.startswith("_Thread_local ") and not declaration.is_extern


def _header_view(call: IRCall) -> bool:
    """An ARC header count is an int, lock-free wherever the runtime builds."""
    address = call.args[0] if call.args else None
    return (
        isinstance(address, IRUnaryOp)
        and address.op == "&"
        and isinstance(address.operand, IRCall)
        and address.operand.realtime_provenance in _HEADER_VIEWS
    )


def prepare_bootstrap_provider(
    module: IRModule, imports: tuple[str, ...] = (), *, runtime_provider: bool = False
) -> None:
    """A leaf has no imports. Higher layers name their complete lower ABI.

    Every operation outside a direct call needs a typed certificate. Both
    compilers apply one rule set: there is no generator switch. A source in
    the SDK runtime tree (``runtime_provider``) may also call through a
    ``CallbackRef``, name its own functions as callbacks and declare
    ``ThreadLocal`` storage. The analyzer has already rejected raw pointers,
    pointer casts and CFunction spellings there.
    """
    defined = {function.name for function in module.function_defs}
    required = {decl.name for decl in module.function_decls} - defined
    if required != set(imports) or len(required) != len(imports):
        raise CodegenError("--runtime-import must match the provider's declared dependencies exactly")
    if (
        not defined
        or module.preprocessor_decls
        or module.helper_decls
        or module.runtime_roots
        or any(not (runtime_provider and _thread_local(declaration)) for declaration in module.global_decls)
        or module.native_units
        or module.gpu_module is not None
        or (module.function_pointer_typedefs and not runtime_provider)
    ):
        raise CodegenError(_DEPENDENCY)
    constants = {item.name for enum in module.enum_defs for item in enum.values}
    constants.update(declaration.name for declaration in module.global_decls)
    # Typed operations are compiler intrinsics. A C function with a matching
    # name has no lowering certificate and remains an ordinary dependency.
    # Initialization is allowed before publication, never in realtime code;
    # the catalog keeps it out of the realtime allowlist.
    certificates = RuntimeHelperCatalog().intrinsic_certificates()
    constants.update(
        (
            "memory_order_relaxed",
            "memory_order_acquire",
            "memory_order_release",
            "memory_order_acq_rel",
            "memory_order_seq_cst",
        )
    )
    allowed = defined | required
    calls = TopologicalSorter()
    uses_memory = False
    # A user Atomic<T> needs the lock-free proof its type lowering emitted.
    atomic_types = any(enum.atomic_payload for enum in module.enum_defs)
    uses_atomics = atomic_types
    for function in module.function_defs:
        local = {parameter.name for parameter in function.params}
        references: set[str] = set()
        targets: set[str] = set()
        for node in function.body.walk():
            if isinstance(node, IRCall):
                # A provider calls a CallbackRef value directly. Its type was
                # checked to carry safe arguments and results only.
                if runtime_provider and not isinstance(node.callee, str) and not node.helper_ref:
                    continue
                if not isinstance(node.callee, str) or node.helper_ref:
                    raise CodegenError(_DEPENDENCY)
                provenance = node.realtime_provenance
                if provenance and certificates.get(node.callee) == provenance:
                    if provenance.startswith("Atomic."):
                        if not atomic_types and not (runtime_provider and _header_view(node)):
                            raise CodegenError(_DEPENDENCY)
                        uses_atomics = True
                    elif provenance in _SPAN_OPERATIONS.values():
                        uses_memory = True
                    elif not runtime_provider:
                        # Runtime primitives exist only in the hosted catalog.
                        raise CodegenError(_DEPENDENCY)
                    continue
                # The compiler emits this terminal instruction for a failed
                # realtime span bound. It has no host or runtime dependency.
                if (
                    node.callee == "__builtin_trap"
                    and node.never_returns
                    and not node.args
                    and node.callee in module.realtime_safe_externals
                ):
                    continue
                if node.callee not in allowed:
                    raise CodegenError(_DEPENDENCY)
                targets.add(node.callee)
            elif isinstance(node, IRFunctionRef):
                # A callback may name a function this provider defines.
                if not runtime_provider or node.name not in defined:
                    raise CodegenError(_DEPENDENCY)
            elif isinstance(node, IRVarDecl):
                if node.is_extern or node.is_static:
                    raise CodegenError(_DEPENDENCY)
                local.add(node.name)
            elif isinstance(node, IRVar):
                references.add(node.name)
        if references - local - constants:
            raise CodegenError(_DEPENDENCY)
        calls.add(function.name, *targets)
    try:
        calls.prepare()
    except CycleError as error:
        raise CodegenError("--bootstrap-runtime forbids recursive provider calls") from error

    # Compiler-supplied, freestanding declarations only. Never use btrc_rt.h
    # here, since that seam refers to the providers being compiled.
    for header in ("stddef.h", "stdint.h", "stdbool.h", "limits.h"):
        module.preprocessor_decls.append(IRInclude(header))
    if uses_atomics:
        module.preprocessor_decls.append(IRInclude("stdatomic.h"))
    if uses_memory:
        module.preprocessor_decls.append(IRInclude("string.h"))
