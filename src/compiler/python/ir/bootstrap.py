"""Check a runtime provider's actual dependencies after all Stage 5 rewrites."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from .lowering.types import CodegenError
from .nodes import IRCall, IRFunctionRef, IRInclude, IRModule, IRVar, IRVarDecl

_DEPENDENCY = "--bootstrap-runtime requires self-contained functions without helpers, externals or indirect calls"


def prepare_bootstrap_provider(module: IRModule, imports: tuple[str, ...] = ()) -> None:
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
        or module.function_pointer_typedefs
    ):
        raise CodegenError(_DEPENDENCY)
    allowed = defined | required
    calls = TopologicalSorter()
    for function in module.function_defs:
        local = {parameter.name for parameter in function.params}
        references: set[str] = set()
        targets: set[str] = set()
        for node in function.body.walk():
            if isinstance(node, IRCall):
                if not isinstance(node.callee, str) or node.helper_ref or node.callee not in allowed:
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
        if references - local:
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
