"""Check a runtime provider's actual dependencies after all Stage 5 rewrites."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from .lowering.types import CodegenError
from .nodes import IRCall, IRFieldAccess, IRFunctionRef, IRInclude, IRModule, IRVar, IRVarDecl

_SPAN_OPERATIONS = {"memmove": "Span.copyFrom", "memset": "Span.fill", "memcmp": "Span.compare"}
_DEPENDENCY = "--bootstrap-runtime requires self-contained functions without helpers, externals or indirect calls"


def prepare_bootstrap_provider(module: IRModule, imports: tuple[str, ...] = (), *, provider_abi: bool = False) -> None:
    """A leaf has no imports. Higher layers name their complete lower ABI."""
    defined = {function.name for function in module.function_defs}
    required = {decl.name for decl in module.function_decls} - defined
    if required != set(imports) or len(required) != len(imports):
        raise CodegenError("--runtime-import must match the provider's declared dependencies exactly")
    if (
        not defined
        or module.preprocessor_decls
        or module.helper_decls
        or module.runtime_roots
        or module.global_decls
        or module.native_units
        or module.gpu_module is not None
        or (module.function_pointer_typedefs and not provider_abi)
    ):
        raise CodegenError(_DEPENDENCY)
    constants = {item.name for enum in module.enum_defs for item in enum.values}
    # Typed atomics are compiler intrinsics. A C function with a matching
    # name has no lowering certificate and remains an ordinary dependency.
    atomic_types = any(enum.atomic_payload for enum in module.enum_defs)
    atomic_targets = {}
    if atomic_types:
        # Initialization is allowed before publication, never in realtime code.
        # Keep the compiler's realtime allowlist unchanged.
        atomic_targets.update(module.realtime_intrinsic_targets)
        atomic_targets["atomic_init"] = "Atomic.init"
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
    for function in module.function_defs:
        local = {parameter.name for parameter in function.params}
        references: set[str] = set()
        targets: set[str] = set()
        for node in function.body.walk():
            if isinstance(node, IRCall):
                # Only private ABI generation may dispatch through a typed
                # field. An ordinary bootstrap input still needs direct calls.
                if provider_abi and isinstance(node.callee, IRFieldAccess) and not node.helper_ref:
                    continue
                if not isinstance(node.callee, str) or node.helper_ref:
                    raise CodegenError(_DEPENDENCY)
                if (
                    atomic_types
                    and node.realtime_provenance.startswith("Atomic.")
                    and atomic_targets.get(node.callee) == node.realtime_provenance
                ):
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
                # Only compiler-lowered bounded operations can depend on
                # string.h here. User calls still require declared imports.
                if (
                    provider_abi
                    and function.name.startswith("__btrc_span_")
                    and node.callee in _SPAN_OPERATIONS
                    and node.realtime_provenance == _SPAN_OPERATIONS[node.callee]
                ):
                    uses_memory = True
                    continue
                if node.callee not in allowed:
                    raise CodegenError(_DEPENDENCY)
                targets.add(node.callee)
            elif isinstance(node, IRFunctionRef):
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
    if atomic_types:
        module.preprocessor_decls.append(IRInclude("stdatomic.h"))
    if uses_memory:
        module.preprocessor_decls.append(IRInclude("string.h"))
