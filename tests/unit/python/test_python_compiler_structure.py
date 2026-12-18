"""Exact production inventory and class ownership for the Python compiler.

The self-hosted compiler's tree is pinned by
``tests/unit/btrc/test_compiler_structure_contract.py``; this module pins the
Python side the same way.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PYTHON_COMPILER = REPO / "src/compiler/python"
EXPECTED_FILES = frozenset(
    {
        "src/compiler/python/__init__.py",
        "src/compiler/python/abi/__init__.py",
        "src/compiler/python/abi/declarations.py",
        "src/compiler/python/abi/freestanding.py",
        "src/compiler/python/abi/generated.py",
        "src/compiler/python/abi/hosted.py",
        "src/compiler/python/abi/native_generated.py",
        "src/compiler/python/analyzer/__init__.py",
        "src/compiler/python/analyzer/aggregates.py",
        "src/compiler/python/analyzer/analyzer.py",
        "src/compiler/python/analyzer/calls.py",
        "src/compiler/python/analyzer/declarations.py",
        "src/compiler/python/analyzer/dsp.py",
        "src/compiler/python/analyzer/exports.py",
        "src/compiler/python/analyzer/expressions.py",
        "src/compiler/python/analyzer/flow.py",
        "src/compiler/python/analyzer/generated_symbols.py",
        "src/compiler/python/analyzer/generics.py",
        "src/compiler/python/analyzer/gpu.py",
        "src/compiler/python/analyzer/macros.py",
        "src/compiler/python/analyzer/ownership.py",
        "src/compiler/python/analyzer/program.py",
        "src/compiler/python/analyzer/reachability.py",
        "src/compiler/python/analyzer/realtime.py",
        "src/compiler/python/analyzer/statements.py",
        "src/compiler/python/analyzer/storage.py",
        "src/compiler/python/analyzer/types.py",
        "src/compiler/python/analyzer/value_generics.py",
        "src/compiler/python/analyzer/wasm_imports.py",
        "src/compiler/python/application/__init__.py",
        "src/compiler/python/application/compiler.py",
        "src/compiler/python/application/modular.py",
        "src/compiler/python/application/modules.py",
        "src/compiler/python/application/parsed_imports.py",
        "src/compiler/python/application/pipeline.py",
        "src/compiler/python/application/results.py",
        "src/compiler/python/application/summaries.py",
        "src/compiler/python/artifacts/__init__.py",
        "src/compiler/python/artifacts/archive.py",
        "src/compiler/python/artifacts/cache.py",
        "src/compiler/python/artifacts/package_archive.py",
        "src/compiler/python/artifacts/publication.py",
        "src/compiler/python/artifacts/selfhost.py",
        "src/compiler/python/artifacts/stdlib.py",
        "src/compiler/python/backend/__init__.py",
        "src/compiler/python/backend/c_emitter.py",
        "src/compiler/python/backend/dxbc_emitter.py",
        "src/compiler/python/backend/gpu_cpu_c_emitter.py",
        "src/compiler/python/backend/gpu_shaders.py",
        "src/compiler/python/backend/msl_emitter.py",
        "src/compiler/python/backend/ptx_emitter.py",
        "src/compiler/python/backend/runtime_state.py",
        "src/compiler/python/backend/spirv_emitter.py",
        "src/compiler/python/backend/wgsl_emitter.py",
        "src/compiler/python/cli/__init__.py",
        "src/compiler/python/cli/bundle.py",
        "src/compiler/python/cli/compiler.py",
        "src/compiler/python/frontend/__init__.py",
        "src/compiler/python/frontend/imports.py",
        "src/compiler/python/frontend/native/__init__.py",
        "src/compiler/python/frontend/native/c.py",
        "src/compiler/python/frontend/native/callbacks.py",
        "src/compiler/python/frontend/native/com.py",
        "src/compiler/python/frontend/native/cpp.py",
        "src/compiler/python/frontend/native/environment.py",
        "src/compiler/python/frontend/native/java.py",
        "src/compiler/python/frontend/native/models.py",
        "src/compiler/python/frontend/native/objc.py",
        "src/compiler/python/frontend/native/projections.py",
        "src/compiler/python/frontend/native/state.py",
        "src/compiler/python/frontend/native/types.py",
        "src/compiler/python/frontend/native_imports.py",
        "src/compiler/python/frontend/packages.py",
        "src/compiler/python/frontend/sources.py",
        "src/compiler/python/frontend/stage.py",
        "src/compiler/python/frontend/symbol_index.py",
        "src/compiler/python/gpu/__init__.py",
        "src/compiler/python/gpu/catalog.py",
        "src/compiler/python/gpu/generated.py",
        "src/compiler/python/ir/__init__.py",
        "src/compiler/python/ir/lowering/__init__.py",
        "src/compiler/python/ir/lowering/calls.py",
        "src/compiler/python/ir/lowering/classes.py",
        "src/compiler/python/ir/lowering/collections.py",
        "src/compiler/python/ir/lowering/concurrency.py",
        "src/compiler/python/ir/lowering/control_flow.py",
        "src/compiler/python/ir/lowering/declarations.py",
        "src/compiler/python/ir/lowering/exceptions.py",
        "src/compiler/python/ir/lowering/expressions.py",
        "src/compiler/python/ir/lowering/functions.py",
        "src/compiler/python/ir/lowering/generics.py",
        "src/compiler/python/ir/lowering/gpu.py",
        "src/compiler/python/ir/lowering/iteration.py",
        "src/compiler/python/ir/lowering/lowerer.py",
        "src/compiler/python/ir/lowering/native/__init__.py",
        "src/compiler/python/ir/lowering/native/boundary.py",
        "src/compiler/python/ir/lowering/native/c.py",
        "src/compiler/python/ir/lowering/native/com.py",
        "src/compiler/python/ir/lowering/native/cpp.py",
        "src/compiler/python/ir/lowering/native/java.py",
        "src/compiler/python/ir/lowering/native/objc.py",
        "src/compiler/python/ir/lowering/native/projections.py",
        "src/compiler/python/ir/lowering/ownership.py",
        "src/compiler/python/ir/lowering/session.py",
        "src/compiler/python/ir/lowering/span_helpers.py",
        "src/compiler/python/ir/lowering/statements.py",
        "src/compiler/python/ir/lowering/storage.py",
        "src/compiler/python/ir/lowering/translation_unit.py",
        "src/compiler/python/ir/lowering/types.py",
        "src/compiler/python/ir/lowering/wasm_imports.py",
        "src/compiler/python/ir/nodes.py",
        "src/compiler/python/ir/optimization/__init__.py",
        "src/compiler/python/ir/optimization/arc_elision.py",
        "src/compiler/python/ir/optimization/exceptions/__init__.py",
        "src/compiler/python/ir/optimization/exceptions/effects.py",
        "src/compiler/python/ir/optimization/exceptions/guards.py",
        "src/compiler/python/ir/optimization/loops.py",
        "src/compiler/python/ir/optimization/optimizer.py",
        "src/compiler/python/ir/verifier.py",
        "src/compiler/python/lexer/__init__.py",
        "src/compiler/python/lexer/lexer.py",
        "src/compiler/python/main.py",
        "src/compiler/python/parser/__init__.py",
        "src/compiler/python/parser/parser.py",
        "src/compiler/python/runtime/__init__.py",
        "src/compiler/python/runtime/catalog.py",
        "src/compiler/python/runtime/generated.py",
        "src/compiler/python/stdlib_seed.py",
        "src/compiler/python/syntax/__init__.py",
        "src/compiler/python/syntax/ast/__init__.py",
        "src/compiler/python/syntax/ast/binary.py",
        "src/compiler/python/syntax/ast/binary_schema.py",
        "src/compiler/python/syntax/ast/codec.py",
        "src/compiler/python/syntax/ast/generated.py",
        "src/compiler/python/syntax/ast/interface_file.py",
        "src/compiler/python/syntax/ast/summary_file.py",
        "src/compiler/python/syntax/grammar.py",
        "src/compiler/python/syntax/operators.py",
        "src/compiler/python/syntax/tokens.py",
    }
)
# Thin process and package entry points are the only module-level functions.
MODULE_LEVEL_FUNCTIONS = {
    "__init__.py": {"__getattr__"},
    "main.py": {"main"},
}


def _actual_files() -> set[str]:
    return {
        path.relative_to(REPO).as_posix() for path in PYTHON_COMPILER.rglob("*.py") if "__pycache__" not in path.parts
    }


def test_python_compiler_tree_is_the_exact_documented_inventory() -> None:
    assert _actual_files() == EXPECTED_FILES


def test_production_module_behavior_is_class_owned() -> None:
    loose: list[str] = []
    for relative in sorted(_actual_files()):
        tree = ast.parse((REPO / relative).read_text(encoding="utf-8"), filename=relative)
        allowed = MODULE_LEVEL_FUNCTIONS.get(relative.removeprefix("src/compiler/python/"), set())
        loose.extend(
            f"{relative}:{node.lineno}:{node.name}"
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in allowed
        )

    assert loose == []


def _owner_method(relative: str, owner: str, method: str) -> ast.FunctionDef:
    tree = ast.parse((PYTHON_COMPILER / relative).read_text(encoding="utf-8"), filename=relative)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    return next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == method)


def _self_calls(function: ast.FunctionDef) -> list[str]:
    """The methods ``function`` calls on ``self``, in source order."""
    calls = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "self"
    ]
    return [node.func.attr for node in sorted(calls, key=lambda node: (node.lineno, node.col_offset))]


def test_stage_five_runs_the_normative_order() -> None:
    """error-return-exceptions.md section 4.6; the self-hosted pin is in test_compiler_structure_contract.py.

    Realtime verification, the order's first step, is IRVerifier.validate_schema,
    which the pipeline runs before the optimizer.
    """
    relative = "ir/optimization/optimizer.py"
    assert _self_calls(_owner_method(relative, "IROptimizer", "optimize")) == [
        "_prune_externs",  # a module unit's early pass; step 4 prunes again
        "_prune_program_reachability",
        "_prune_gpu_entries",
        # An archive without DCE still drops what no export reaches.
        "_prune_program_reachability",
        # Step 3: error effects, then the program entries' cycle drains.
        "_apply_error_effects",
        "_delete_unneeded_program_boundaries",
        "_deduplicate_acyclic_helpers",
        "_module_is_single_threaded",
        # Step 4 reads the helpers the module would be emitted with.
        "_live_helpers",
        "_rematerialized_helpers",
        "_prune_declarations",
        "_normalize_unused_parameters",
        "_order_prototypes",
        "_renumber_adapters",
        "_renumber_temporaries",
        # Fallback ARC descriptors become file-scope constants before helpers
        # are chosen, as in Optimizer.btrc.
        "_hoist_arc_descriptors",
        "_materialize_runtime_support",
        "_remove_generated_preprocessor",
        "_refresh_hosted_runtime_headers",
    ]
    assert _self_calls(_owner_method(relative, "IROptimizer", "_prune_declarations")) == [
        "_prune_program_reachability",
        "_prune_gpu_entries",
        "_live_helpers",
        "_prune_externs",
        "_prune_types",
    ]
    assert _self_calls(_owner_method(relative, "IROptimizer", "_materialize_runtime_support")) == [
        "_rematerialized_helpers",
        "_live_helpers",
    ]
    # Cycle boundaries are installed by lowering; Stage 5 only deletes a
    # program entry's drains, and names no installer.
    optimizer = (PYTHON_COMPILER / relative).read_text(encoding="utf-8")
    assert "install_program_boundary" not in optimizer
    assert "install_batched_release_boundary" not in optimizer
    functions = (PYTHON_COMPILER / "ir/lowering/functions.py").read_text(encoding="utf-8")
    assert "CycleReturnBoundaryLowerer.install_program_boundary(function)" in functions
    assert "CycleReturnBoundaryLowerer.install_batched_release_boundary(function)" in functions
    for stage, calls in (("application/pipeline.py", "optimize"), ("application/modules.py", "optimize_unit")):
        owner = "CompilationPipeline" if stage.endswith("pipeline.py") else "ModuleUnitCompiler"
        source = ast.unparse(_owner_method(stage, owner, calls))
        assert source.index("validate_schema()") < source.index("IROptimizer(")
