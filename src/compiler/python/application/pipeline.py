"""The ordered six-stage compiler pipeline."""

from __future__ import annotations

import hashlib
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from src.compiler.python.analyzer.reachability import PrebuiltStdlibSource
from src.compiler.python.analyzer.types import NumericLiteralSemantics, TypeIdentity
from src.compiler.python.backend.gpu_shaders import GpuShaderEmitters, GpuTargetError
from src.compiler.python.backend.runtime_state import RuntimeUnitState
from src.compiler.python.ir.lowering.lowerer import IRLowerer
from src.compiler.python.ir.lowering.session import ModuleLoweringFacts
from src.compiler.python.ir.lowering.translation_unit import TupleShapeSelector
from src.compiler.python.ir.lowering.types import CodegenError

from ..abi.freestanding import FreestandingRuntime
from ..abi.hosted import HOSTED_ABI
from ..analyzer.analyzer import SemanticAnalyzer
from ..analyzer.exports import ExportAnalyzer
from ..frontend.protected import protected_source
from ..analyzer.unsafe import stdlib_source
from ..backend.abi_header import AbiHeader
from ..backend.c_emitter import CEmitter, FunctionBatch
from ..frontend.imports import FrontendVisibilityError
from ..frontend.native.models import NativeGeneratedSource, NativeHeaderSource
from ..frontend.packages import (
    IncludeResolutionError,
    NativeGeneratedUnit,
    NativeLinkPlan,
    PackageManifestReader,
    PackageManifestValidator,
    PackageTarget,
)
from ..frontend.sources import (
    CompilerStdlibSource,
    ConditionalEnvironment,
    PreprocessorConditionalError,
    ResolvedSource,
    SourceResolver,
    StdlibRepository,
)
from ..frontend.stage import FrontendParseResult, FrontendStage
from ..ir.bootstrap import prepare_bootstrap_provider
from ..ir.nodes import IRHelperDecl, IRInclude, IRMacroDef
from ..ir.optimization.optimizer import HostedAvailabilityError, IROptimizer, Stage5TranslationValidator
from ..ir.verifier import IRVerifier
from ..lexer.lexer import Lexer, LexerError
from ..parser.parser import ParseError, Parser
from ..runtime.catalog import RuntimeHelperCatalog
from ..runtime.primitives import runtime_provider_file
from ..syntax.ast.generated import Program
from .modular import ModularCompiler, PrebuiltStdlib
from .modules import (
    ForkedFunctionMap,
    ForkedSourceScans,
    ForkedVerificationChecks,
    ModuleUnitCompiler,
    ModuleUnitStore,
    PrebuiltMiss,
    ProgramInterface,
    StdlibArchivePartition,
)
from .parsed_imports import ParsedImports
from .results import (
    CompilerActionResult,
    CompilerDiagnostic,
    CompilerFailure,
    CompilerFailureKind,
    CompilerOptions,
    CompilerOutput,
    CompilerResult,
    FrontendResult,
)
from .summaries import GroupSummaries


class StdlibArchivePort(Protocol):
    """Persistence boundary required by the application archive workflow."""

    available: bool
    header_name: str

    def publish(
        self,
        out_dir: str,
        stdlib_source: str,
        header: str,
        implementation: str,
        metadata: dict,
        target: str,
    ) -> dict: ...

    def load(self, stdlib_dir: str, stdlib_source: str, target: str) -> dict: ...


class StdlibArchiveError(ValueError):
    """An archive port rejected or could not persist an application payload."""


class DisabledStdlibArchive:
    """Explicit non-persistent archive port used by an unconfigured library compiler."""

    available = False
    header_name = "btrc_stdlib.h"

    @staticmethod
    def publish(
        out_dir: str,
        stdlib_source: str,
        header: str,
        implementation: str,
        metadata: dict,
        target: str,
    ) -> dict:
        del out_dir, stdlib_source, header, implementation, metadata, target
        raise StdlibArchiveError("stdlib archive persistence is not configured")

    @staticmethod
    def load(stdlib_dir: str, stdlib_source: str, target: str) -> dict:
        del stdlib_dir, stdlib_source, target
        raise StdlibArchiveError("stdlib archive persistence is not configured")


class StdlibArchiveAdapter:
    """Adapt compiler IR to and from plain persisted stdlib archive values."""

    HELPER_GROUPS = MappingProxyType(
        {
            "error_state": frozenset({"__btrc_tls_state"}),
            "arc_runtime": frozenset(
                {
                    "__btrc_arc_lock_state",
                    "__btrc_arc_shutdown_state",
                    "__btrc_arc_snapshot_state",
                    "__btrc_arc_snapshot_gate_state",
                    "__btrc_arc_topology_state",
                    "__btrc_suspect_state",
                    "__btrc_arc_reverse_state",
                    "__btrc_cycle_collector_state",
                    "__btrc_weak_state",
                    "__btrc_ui_destroy_state",
                }
            ),
            "string_registry": frozenset(
                {
                    "__btrc_string_registry",
                    "__btrc_string_registry_lock_state",
                    "__btrc_string_registry_lock",
                    "__btrc_string_batch_state",
                    "__btrc_string_live_count",
                }
            ),
            "allocation_counter": frozenset({"__btrc_allocation_state"}),
        }
    )
    HELPER_NAMES = frozenset().union(*HELPER_GROUPS.values())
    API_ROOTS = MappingProxyType(
        {
            "error_state": frozenset(
                {
                    "__btrc_error_raise",
                    "__btrc_error_caught",
                    "__btrc_error_unhandled",
                    "__btrc_error_guard",
                    "__btrc_arc_hook_guard",
                    "__btrc_error_reraise",
                }
            ),
            "arc_runtime": frozenset(
                {
                    "__btrc_arc_retain",
                    "__btrc_arc_retain_local",
                    "__btrc_arc_retain_edge",
                    "__btrc_arc_adopt_edge",
                    "__btrc_arc_unlink_edge",
                    "__btrc_arc_replace_edge",
                    "__btrc_arc_replace_edge_acyclic",
                    "__btrc_arc_release",
                    "__btrc_arc_release_edge",
                    "__btrc_arc_release_acyclic",
                    "__btrc_arc_release_acyclic_local",
                    "__btrc_arc_release_stack",
                    "__btrc_arc_destroy_slot",
                    "__btrc_arc_destroy_edge",
                    "__btrc_arc_abandon",
                    "__btrc_arc_abandon_acyclic",
                    "__btrc_arc_invalidate",
                    "__btrc_suspect",
                    "__btrc_collect_cycles",
                    "__btrc_poll_cycles",
                    "__btrc_flush_cycles",
                    "__btrc_arc_thread_state_cleanup",
                    "__btrc_cycle_state_cleanup",
                    "__btrc_arc_topology_begin",
                    "__btrc_arc_topology_complete",
                    "__btrc_arc_topology_cleanup",
                    "btrc_weak_retain",
                    "btrc_weak_release",
                    "btrc_weak_load",
                    "__btrc_weak_load_slot",
                    "btrc_weak_store",
                    "__btrc_weak_detach",
                    "btrc_current_thread_token",
                    "btrc_register_ui_destructor_dispatcher",
                    "btrc_clear_ui_destructor_dispatcher",
                    "btrc_destroy_on_ui_thread",
                }
            ),
            "string_registry": frozenset({"__btrc_string_retain", "__btrc_string_release", "__btrc_string_live_count"}),
            "allocation_counter": frozenset({"__btrc_allocation_count"}),
        }
    )
    ARCHIVE_API_GROUPS = MappingProxyType(
        {"thread_handle": frozenset({"__btrc_thread_spawn", "__btrc_thread_join", "__btrc_thread_free"})}
    )
    ARCHIVE_API_NAMES = frozenset().union(*ARCHIVE_API_GROUPS.values())

    def __init__(
        self,
        repository: StdlibArchivePort,
        runtime_catalog: RuntimeHelperCatalog,
        emitter: CEmitter,
    ) -> None:
        self.repository = repository
        self.runtime_catalog = runtime_catalog
        self.emitter = emitter

    def publish(self, out_dir: str, module, stdlib_source: str, target: str) -> dict:
        """Publish the archive of one target row, by its canonical label."""
        shared, declarations = self.transform_module(module)
        header = self.emitter.emit_header(module, declarations)
        implementation = self.emitter.emit_impl(module, self.repository.header_name, set(shared))
        try:
            return self.repository.publish(
                out_dir,
                stdlib_source,
                header,
                implementation,
                self.metadata(module, shared),
                target,
            )
        except StdlibArchiveError:
            raise
        except (OSError, ValueError) as error:
            raise StdlibArchiveError(str(error)) from error

    def load_partition(self, program, archive_dir: str, stdlib_source: str, target: str) -> StdlibArchivePartition:
        """Load and validate a precompiled stdlib archive for module-unit partitioning."""
        try:
            manifest = self.repository.load(archive_dir, stdlib_source, target)
        except StdlibArchiveError:
            raise
        except (OSError, ValueError) as error:
            raise StdlibArchiveError(str(error)) from error
        self.reject_user_overrides(program, manifest)
        return StdlibArchivePartition.from_manifest(manifest, self.repository.header_name)

    def consume(self, module, program, archive_dir: str, stdlib_source: str, target: str) -> None:
        """Link an archive built for ``target``, the compile's canonical row label."""
        try:
            manifest = self.repository.load(archive_dir, stdlib_source, target)
        except StdlibArchiveError:
            raise
        except (OSError, ValueError) as error:
            raise StdlibArchiveError(str(error)) from error
        self.reject_user_overrides(program, manifest)
        self.partition(module, manifest)

    def reject_user_overrides(self, program, manifest: dict) -> None:
        provided = set(manifest["types"]) | set(manifest["functions"]) | set(manifest["global_decl_names"])
        conflicts = set()
        for declaration in program.declarations:
            name = getattr(declaration, "name", None)
            if not name or name not in provided:
                continue
            source_file = getattr(declaration, "source_file", None)
            if CompilerStdlibSource.authenticated(source_file):
                continue
            conflicts.add(name)
        if conflicts:
            names = ", ".join(sorted(conflicts))
            raise StdlibArchiveError(
                f"program overrides archive-provided stdlib declarations ({names}); compile without --stdlib"
            )

    def transform_module(self, module) -> tuple[list[str], dict[str, str]]:
        module.helper_decls, archive_helpers = self.complete_helpers(module.helper_decls, module.batch_runtime)
        for header in sorted({h for helper in module.helper_decls for h in helper.required_headers}):
            declaration = IRInclude(header=header)
            if declaration not in module.preprocessor_decls:
                module.preprocessor_decls.append(declaration)
        exports = {
            function.name
            for function in module.function_defs
            if function.name.startswith("btrc_") or function.archive_export
        }
        for function in module.function_defs:
            if function.is_static and function.name in exports:
                function.is_static = False
        for declaration in module.function_decls:
            if declaration.is_static and declaration.name in exports:
                declaration.is_static = False

        shared = []
        declarations = {}
        for helper in module.helper_decls:
            if helper.name in archive_helpers:
                if helper.name in self.ARCHIVE_API_NAMES:
                    declarations[helper.name] = self.derive_archive_api_declarations(helper.c_source, helper.name)
                    helper.c_source = self.derive_archive_api_implementation(helper.c_source, helper.name)
                else:
                    declarations[helper.name] = self.derive_shared_declarations(helper.c_source)
                    helper.c_source = self.derive_shared_implementation(helper.c_source)
                shared.append(helper.name)
            else:
                declarations[helper.name] = self.inline_toplevel_functions(helper.c_source)
        return shared, declarations

    def partition(
        self,
        module,
        manifest: dict,
        header_include: str | None = None,
        *,
        include_index: int | None = None,
    ) -> int:
        try:
            StdlibArchivePartition.require_compatible(manifest)
        except CodegenError as error:
            raise StdlibArchiveError(str(error)) from error
        types = set(manifest["types"])
        functions = set(manifest["functions"])
        for ref, entry in module.archive_entry_refs or ():
            if entry in functions:
                ref.name = entry
        drop_named = types | functions
        function_declarations = set(manifest["function_declarations"])
        archive_macros = {self._macro_record_key(record) for record in manifest["macros"]}
        helpers = set(manifest.get("helpers", [])) | set(manifest["shared_helpers"])
        module.enum_defs = [
            entry
            for entry in module.enum_defs
            if (entry.name not in types)
            and not (entry.name is None and entry.values and all(value.name in types for value in entry.values))
        ]
        module.typedef_defs = [entry for entry in module.typedef_defs if entry.name not in types]
        module.tagged_union_defs = [entry for entry in module.tagged_union_defs if entry.name not in types]
        module.struct_defs = [entry for entry in module.struct_defs if entry.name not in types]
        module.function_defs = [entry for entry in module.function_defs if entry.name not in functions]
        module.struct_forwards = [entry for entry in module.struct_forwards if entry.name not in types]
        module.function_pointer_typedefs = [
            entry for entry in module.function_pointer_typedefs if entry.name not in types
        ]
        module.function_decls = [
            entry
            for entry in module.function_decls
            if entry.name not in drop_named and entry.name not in function_declarations
        ]
        module.preprocessor_decls = [
            declaration
            for declaration in module.preprocessor_decls
            if not (isinstance(declaration, IRMacroDef) and self._macro_key(declaration) in archive_macros)
        ]
        global_names = set(manifest["global_decl_names"])
        module.global_decls = [entry for entry in module.global_decls if entry.name not in global_names]
        module.helper_decls = [helper for helper in module.helper_decls if helper.name not in helpers]
        archive_include = IRInclude(
            header=header_include or self.repository.header_name,
            is_system=False,
        )
        if include_index is None:
            insert_at = next(
                (
                    index
                    for index, declaration in enumerate(module.preprocessor_decls)
                    if isinstance(declaration, IRInclude)
                ),
                len(module.preprocessor_decls),
            )
        else:
            insert_at = min(include_index, len(module.preprocessor_decls))
        module.preprocessor_decls.insert(insert_at, archive_include)
        return insert_at + 1

    def metadata(self, module, shared_helpers: list[str]) -> dict:
        return {
            "error_return": True,
            "safe_btrc": True,
            "effect_clauses": list(module.archive_error_clauses),
            "types": sorted(
                {entry.name for entry in module.enum_defs if entry.name is not None}
                | {value.name for entry in module.enum_defs if entry.name is None for value in entry.values}
                | {entry.name for entry in module.struct_forwards}
                | {entry.name for entry in module.function_pointer_typedefs}
                | {entry.name for entry in module.struct_defs}
                | {entry.name for entry in module.typedef_defs}
                | {entry.name for entry in module.tagged_union_defs}
            ),
            "functions": sorted(function.name for function in module.function_defs if not function.is_static),
            "function_declarations": sorted(
                declaration.name for declaration in module.function_decls if not declaration.is_static
            ),
            "macros": [
                self._macro_record(declaration)
                for declaration in module.preprocessor_decls
                if isinstance(declaration, IRMacroDef)
            ],
            "helpers": sorted(helper.name for helper in module.helper_decls),
            "global_decl_names": sorted(
                declaration.name for declaration in module.global_decls if not declaration.is_static
            ),
            "shared_helpers": sorted(shared_helpers),
        }

    def complete_helpers(self, helper_decls: list, batch_runtime: bool = False) -> tuple[list, frozenset[str]]:
        roots = {helper.name for helper in helper_decls}
        if not any(roots & group for group in self.HELPER_GROUPS.values()):
            return helper_decls, frozenset()
        completed = set(roots)
        while True:
            declarations = [
                IRHelperDecl.from_runtime(definition, batch_runtime)
                for definition in self.runtime_catalog.definitions_for(completed, batch_runtime=batch_runtime)
            ]
            reachable = {helper.name for helper in declarations}
            active = {name for name, group in self.HELPER_GROUPS.items() if reachable & group}
            # The archive's thread API is part of its public runtime surface
            # whenever the ARC runtime ships, even when no stdlib module spawns
            # a thread itself: consumers link workers against it.
            active_apis = set(self.ARCHIVE_API_GROUPS) if active else set()
            required: set[str] = set()
            for name in active:
                required.update(self.HELPER_GROUPS[name])
                required.update(self.API_ROOTS[name])
            for name in active_apis:
                required.update(self.ARCHIVE_API_GROUPS[name])
            if required <= completed:
                return declarations, frozenset(required & reachable)
            completed.update(required)

    def split_toplevel_units(self, source: str) -> list[str]:
        return RuntimeUnitState.split_toplevel_units(source)

    def function_definition_prototype(self, unit: str) -> str | None:
        return RuntimeUnitState.function_definition_prototype(unit)

    _INTERNAL_LINKAGE_ATTRS = (
        "__BTRC_ARC_BIAS_UNUSED ",
        "__BTRC_ARC_BIAS_COLD ",
        "__BTRC_ARC_NOINLINE ",
        "__BTRC_CYCLE_COLD ",
    )

    def externize_toplevel(self, text: str) -> str:
        output = []
        for line in text.split("\n"):
            if line.startswith("static inline "):
                line = line[len("static inline ") :]
            elif line.startswith("static "):
                line = line[len("static ") :]
            else:
                output.append(line)
                continue
            changed = True
            while changed:
                changed = False
                for prefix in self._INTERNAL_LINKAGE_ATTRS:
                    if line.startswith(prefix):
                        line = line[len(prefix) :]
                        changed = True
                        break
            output.append(line)
        return "\n".join(output)

    def inline_toplevel_functions(self, source: str) -> str:
        output = []
        for unit in self.split_toplevel_units(source):
            if self.function_definition_prototype(unit) is not None:
                lines = unit.split("\n")
                for index, line in enumerate(lines):
                    if line.startswith(
                        (
                            "static inline ",
                            "static __BTRC_ARC_BIAS_UNUSED ",
                            "static __BTRC_ARC_BIAS_COLD ",
                            "static __BTRC_ARC_NOINLINE ",
                            "static __BTRC_CYCLE_COLD ",
                            "static __BTRC_COLD_NOINLINE ",
                        )
                    ):
                        break
                    signature = line.split("{", 1)[0]
                    if "noinline" in signature:
                        break
                    if line.startswith("static ") and "(" in signature and "=" not in signature:
                        lines[index] = "static inline " + line[len("static ") :]
                        break
                unit = "\n".join(lines)
            output.append(unit)
        return "\n".join(output)

    def derive_shared_declarations(self, source: str) -> str:
        output = []
        for unit in self.split_toplevel_units(source):
            if unit.lstrip().startswith(("typedef", "#", "_Static_assert")):
                output.append(unit)
                continue
            prototype = self.function_definition_prototype(unit)
            if prototype is not None:
                output.append(self.externize_toplevel(prototype))
                continue
            declaration = self.externize_toplevel(unit).rstrip().rstrip(";")
            initializer = RuntimeUnitState.code_index(declaration, "=")
            if initializer != -1:
                declaration = declaration[:initializer].rstrip()
            if declaration.lstrip().startswith(("extern ", "extern\t")):
                output.append(f"{declaration};")
            else:
                output.append(f"extern {declaration};")
        return "\n".join(output)

    def derive_shared_implementation(self, source: str) -> str:
        return "\n".join(
            self.externize_toplevel(unit)
            for unit in self.split_toplevel_units(source)
            if not unit.lstrip().startswith("typedef")
        )

    def derive_archive_api_declarations(self, source: str, public_name: str) -> str:
        output = []
        for unit in self.split_toplevel_units(source):
            if unit.lstrip().startswith(("typedef", "#", "_Static_assert")):
                output.append(unit)
            elif self._defines_function(unit, public_name):
                prototype = self.function_definition_prototype(unit)
                assert prototype is not None
                output.append(self.externize_toplevel(prototype))
        return "\n".join(output)

    def derive_archive_api_implementation(self, source: str, public_name: str) -> str:
        output = []
        for unit in self.split_toplevel_units(source):
            if unit.lstrip().startswith("typedef"):
                continue
            output.append(self.externize_toplevel(unit) if self._defines_function(unit, public_name) else unit)
        return "\n".join(output)

    def _defines_function(self, unit: str, name: str) -> bool:
        prototype = self.function_definition_prototype(unit)
        return prototype is not None and f"{name}(" in "".join(prototype.split())

    @staticmethod
    def _macro_record(macro) -> dict:
        return {
            "name": macro.name,
            "params": None if macro.params is None else list(macro.params),
            "replacement": macro.replacement,
        }

    @staticmethod
    def _macro_key(macro) -> tuple:
        return macro.name, None if macro.params is None else tuple(macro.params), macro.replacement

    @staticmethod
    def _macro_record_key(record: dict) -> tuple:
        return record["name"], None if record["params"] is None else tuple(record["params"]), record["replacement"]


class PackageArchivePort(Protocol):
    """Persistence boundary required by the precompiled package archive workflow."""

    available: bool

    def publish(
        self,
        out_dir: str,
        package_name: str,
        package_root: str,
        source_entries: dict[str, str],
        header: str,
        implementation: str,
        link_plan_json: str,
        metadata: dict,
        target: str,
    ) -> dict: ...

    def load(self, archive_dir: str, target: str) -> dict: ...


class DisabledPackageArchive:
    """Explicit non-persistent package archive port used by an unconfigured library compiler."""

    available = False

    @staticmethod
    def publish(
        out_dir: str,
        package_name: str,
        package_root: str,
        source_entries: dict[str, str],
        header: str,
        implementation: str,
        link_plan_json: str,
        metadata: dict,
        target: str,
    ) -> dict:
        del out_dir, package_name, package_root, source_entries, header, implementation, link_plan_json, metadata
        del target
        raise StdlibArchiveError("package archive persistence is not configured")

    @staticmethod
    def load(archive_dir: str, target: str) -> dict:
        del archive_dir, target
        raise StdlibArchiveError("package archive persistence is not configured")


class PackageArchiveAdapter:
    """Adapt compiler IR to and from persisted user-package archive payloads."""

    def __init__(
        self,
        repository: PackageArchivePort,
        stdlib_adapter: StdlibArchiveAdapter,
        freestanding_runtime: FreestandingRuntime,
        emitter: CEmitter,
    ) -> None:
        self.repository = repository
        self.stdlib_adapter = stdlib_adapter
        self.freestanding_runtime = freestanding_runtime
        self.emitter = emitter

    def publish(
        self,
        out_dir: str,
        package_name: str,
        package_root: str,
        exports: list[str],
        source_entries: dict[str, str],
        module,
        native_plan: NativeLinkPlan,
        target: str,
        *,
        blocking_effects: Mapping[str, str] | None = None,
    ) -> dict:
        """Transform, emit, and publish one precompiled user-package archive."""
        shared, declarations = self.transform_module(module)
        header_name = f"{package_name}.h"
        guard_name = f"BTRC_PKG_{package_name.upper()}_H"
        header = self.emitter.emit_header(
            module,
            declarations,
            guard_name=guard_name,
            export_all_globals=True,
            include_def_prototypes=True,
        )
        implementation = self.emitter.emit_impl(
            module,
            header_name,
            set(shared),
            export_kernels=True,
        )
        plan_dict = native_plan.as_dict()
        metadata = {
            **self.stdlib_adapter.metadata(module, shared),
            "blocking_effects": sorted(f"{label}\t{category}" for label, category in (blocking_effects or {}).items()),
            "exports": sorted(exports),
            "gpu_kernels": sorted(entry.c_name for entry in module.gpu_module.entries) if module.gpu_module else [],
            "native_units": sorted({os.path.realpath(unit["path"]) for unit in plan_dict["units"]}),
            "generated_units": sorted(unit.name for unit in native_plan.generated_units),
        }
        try:
            return self.repository.publish(
                out_dir,
                package_name,
                package_root,
                source_entries,
                header,
                implementation,
                native_plan.canonical_json(),
                metadata,
                target,
            )
        except StdlibArchiveError:
            raise
        except (OSError, ValueError) as error:
            raise StdlibArchiveError(str(error)) from error

    def consume(
        self,
        module,
        program,
        archive_dir: str,
        target: str,
        *,
        include_index: int | None = None,
    ) -> int:
        """Partition ``module`` against one verified precompiled package archive."""
        try:
            manifest = self.repository.load(archive_dir, target)
        except StdlibArchiveError:
            raise
        except (OSError, ValueError) as error:
            raise StdlibArchiveError(str(error)) from error
        self.reject_user_overrides(program, manifest)
        next_index = self.stdlib_adapter.partition(
            module,
            manifest,
            header_include=manifest["header_name"],
            include_index=include_index,
        )
        # The archive defines the descriptors of its own entry points; this
        # unit declares them.
        module.external_gpu_entries.update(manifest["gpu_kernels"])
        return next_index

    def load_blocking_effects(self, archive_dirs: tuple[str, ...], target: str) -> dict[str, str]:
        """Collect inferred blocking effect summaries exported by precompiled package archives."""
        effects: dict[str, str] = {}
        for archive_dir in archive_dirs:
            try:
                manifest = self.repository.load(archive_dir, target)
                StdlibArchivePartition.require_compatible(manifest)
            except CodegenError, OSError, ValueError:
                continue
            for entry in manifest.get("blocking_effects", ()):
                label, sep, category = entry.partition("\t")
                if sep and label and category:
                    effects[label] = category
        return effects

    def reject_user_overrides(self, program, manifest: dict) -> None:
        provided = set(manifest["types"]) | set(manifest["functions"]) | set(manifest["global_decl_names"])
        package_root = os.path.realpath(manifest["package_root"])
        archive_sources = {os.path.normcase(os.path.realpath(path)) for path in manifest["source_files"]}
        conflicts = set()
        for declaration in program.declarations:
            name = getattr(declaration, "name", None)
            if not name or name not in provided:
                continue
            source_file = getattr(declaration, "source_file", None)
            if CompilerStdlibSource.authenticated(source_file) or isinstance(source_file, NativeHeaderSource):
                continue
            if isinstance(source_file, str):
                canonical = os.path.realpath(source_file)
                if os.path.normcase(canonical) in archive_sources:
                    continue
                try:
                    if os.path.commonpath((package_root, canonical)) == package_root:
                        continue
                except ValueError:
                    pass
            conflicts.add(name)
        if conflicts:
            names = ", ".join(sorted(conflicts))
            package_name = manifest["package"]
            raise StdlibArchiveError(
                f"program overrides archive-provided '{package_name}' declarations ({names}); "
                "compile without --package-archive or rename the conflicting symbols"
            )

    def transform_module(self, module) -> tuple[list[str], dict[str, str]]:
        if any(function.name == "main" for function in module.function_defs):
            raise StdlibArchiveError(
                "package archive cannot define 'main'; exclude executable entrypoints from package.exports"
            )
        module.helper_decls, archive_helpers = self.stdlib_adapter.complete_helpers(
            module.helper_decls, module.batch_runtime
        )
        IROptimizer.materialize_runtime_dependencies(module, self.freestanding_runtime)
        exports = {
            function.name
            for function in module.function_defs
            if function.archive_export or not IROptimizer.is_unit_local_adapter(function.name)
        }
        for function in module.function_defs:
            if function.is_static and function.name in exports:
                function.is_static = False
        for declaration in module.function_decls:
            if declaration.is_static and declaration.name in exports:
                declaration.is_static = False
        for declaration in module.global_decls:
            if declaration.is_static and not declaration.is_extern and not declaration.name.endswith("_arc_type_stack"):
                declaration.is_static = False

        shared = []
        declarations = {}
        for helper in module.helper_decls:
            if helper.name in archive_helpers:
                if helper.name in self.stdlib_adapter.ARCHIVE_API_NAMES:
                    declarations[helper.name] = self.stdlib_adapter.derive_archive_api_declarations(
                        helper.c_source, helper.name
                    )
                    helper.c_source = self.stdlib_adapter.derive_archive_api_implementation(
                        helper.c_source, helper.name
                    )
                else:
                    declarations[helper.name] = self.stdlib_adapter.derive_shared_declarations(helper.c_source)
                    helper.c_source = self.stdlib_adapter.derive_shared_implementation(helper.c_source)
                shared.append(helper.name)
            else:
                declarations[helper.name] = self.stdlib_adapter.inline_toplevel_functions(helper.c_source)
        return shared, declarations


class CompilationPipeline:
    """Compose and orchestrate source, syntax, semantic, IR, and C stages."""

    def __init__(
        self,
        *,
        frontend: FrontendStage | None = None,
        resolver: SourceResolver | None = None,
        archive_repository: StdlibArchivePort | None = None,
        package_archive_repository: PackageArchivePort | None = None,
        numeric_literals: NumericLiteralSemantics | None = None,
        type_identity: TypeIdentity | None = None,
        runtime_catalog: RuntimeHelperCatalog | None = None,
        freestanding_runtime: FreestandingRuntime | None = None,
    ) -> None:
        if frontend is not None and resolver is not None and frontend.resolver is not resolver:
            raise ValueError("CompilationPipeline frontend and resolver must share one owner")
        stdlib = (
            frontend.stdlib
            if frontend is not None
            else (resolver.stdlib if resolver is not None else StdlibRepository())
        )
        self.type_identity = type_identity if type_identity is not None else TypeIdentity()
        self.runtime_catalog = runtime_catalog or RuntimeHelperCatalog()
        self.freestanding_runtime = freestanding_runtime or FreestandingRuntime()
        self.frontend = frontend or FrontendStage(
            stdlib,
            resolver=resolver,
        )
        # An injected semantics types every compile; otherwise each compile's
        # selected target row does (platform-target-contract.md §1.8).
        self.numeric_literals = numeric_literals
        self._target_literals: dict[str, NumericLiteralSemantics] = {}
        repository = archive_repository if archive_repository is not None else DisabledStdlibArchive()
        self.stdlib_archive = StdlibArchiveAdapter(
            repository,
            self.runtime_catalog,
            CEmitter(),
        )
        pkg_repository = (
            package_archive_repository if package_archive_repository is not None else DisabledPackageArchive()
        )
        self.package_archive = PackageArchiveAdapter(
            pkg_repository,
            self.stdlib_archive,
            self.freestanding_runtime,
            CEmitter(),
        )

    @staticmethod
    def _timed(profile: dict[str, float] | None, label: str, start: float) -> None:
        if profile is not None:
            profile[label] = time.perf_counter() - start

    def _literal_semantics(self, target: PackageTarget | None) -> NumericLiteralSemantics:
        if self.numeric_literals is not None:
            return self.numeric_literals
        row = target.row if target is not None else None
        key = row.label if row is not None else ""
        semantics = self._target_literals.get(key)
        if semantics is None:
            semantics = NumericLiteralSemantics.for_target(row)
            self._target_literals[key] = semantics
        return semantics

    def _new_analyzer(self, target: PackageTarget | None = None) -> SemanticAnalyzer:
        return SemanticAnalyzer(
            numeric_literals=self._literal_semantics(target),
            type_identity=self.type_identity,
            runtime_catalog=self.runtime_catalog,
            target=target.row if target is not None else None,
        )

    @staticmethod
    def _analyzer_diagnostics(analyzed) -> tuple[CompilerDiagnostic, ...]:
        diagnostics = [
            CompilerDiagnostic(
                diagnostic.message,
                diagnostic.line,
                diagnostic.col,
                diagnostic.severity,
                diagnostic.file,
            )
            for diagnostic in analyzed.diags
        ]
        diagnosed_errors = sum(diagnostic.severity == "error" for diagnostic in analyzed.diags)
        diagnosed_warnings = sum(diagnostic.severity == "warning" for diagnostic in analyzed.diags)
        diagnostics.extend(CompilerDiagnostic(message) for message in analyzed.errors[diagnosed_errors:])
        diagnostics.extend(
            CompilerDiagnostic(message, severity="warning") for message in analyzed.warnings[diagnosed_warnings:]
        )
        return tuple(diagnostics)

    @staticmethod
    def failure_for(error: Exception) -> CompilerFailure:
        if isinstance(error, (LexerError, ParseError)):
            message = str(error).removesuffix(f" at {error.line}:{error.col}")
            diagnostic = CompilerDiagnostic(message, error.line, error.col)
            return CompilerFailure(CompilerFailureKind.SYNTAX, message, (diagnostic,))
        if isinstance(error, PreprocessorConditionalError):
            diagnostic = CompilerDiagnostic(error.message, error.line, error.col, file=error.file, local=True)
            return CompilerFailure(CompilerFailureKind.SYNTAX, error.message, (diagnostic,))
        if isinstance(error, FrontendVisibilityError):
            diagnostics = tuple(CompilerDiagnostic(message, line, col) for message, line, col in error.errors)
            return CompilerFailure(CompilerFailureKind.FRONTEND, "import visibility validation failed", diagnostics)
        if isinstance(error, RecursionError):
            message = "expression or declaration nested too deeply to compile"
            return CompilerFailure(CompilerFailureKind.FRONTEND, message)
        if isinstance(error, IncludeResolutionError):
            return CompilerFailure(CompilerFailureKind.PACKAGE, str(error))
        if isinstance(error, StdlibArchiveError):
            return CompilerFailure(CompilerFailureKind.ARCHIVE, str(error))
        if isinstance(error, HostedAvailabilityError):
            return CompilerFailure(CompilerFailureKind.ANALYSIS, str(error))
        return CompilerFailure(CompilerFailureKind.CODEGEN, str(error))

    def _protected_root(self, options: CompilerOptions, *paths: str | None) -> bool:
        return options.isolated_profile != "" or any(
            protected_source(path) or stdlib_source(path, self.frontend.stdlib.directory()) for path in paths
        )

    def resolve(
        self,
        source: str,
        source_path: str,
        options: CompilerOptions,
        profile: dict[str, float] | None = None,
    ) -> ResolvedSource:
        if options.unsafe and self._protected_root(options, source_path):
            raise CodegenError("--unsafe is forbidden in protected code")
        if options.isolated_profile:
            return SourceResolver.bootstrap(source, source_path, PackageTarget.parse(options.target), options.isolated_profile)
        resolved = self.frontend.resolve(
            source,
            source_path,
            include_stdlib=options.include_stdlib,
            strict_imports=options.strict_imports,
            map_stdlib_positions=options.map_stdlib_positions,
            refresh_packages=options.refresh_packages,
            use_cache=options.use_cache,
            resolve_natives=options.parses_program,
            target=options.target,
            profile=profile,
            source_scans=ForkedSourceScans(options.module_jobs, profile) if options.module_jobs > 1 else None,
        )

        return self._project_headers(resolved)

    def _project_headers(self, resolved: ResolvedSource) -> ResolvedSource:
        """Project only imported, conditioned source from this resolution snapshot."""
        plan = resolved.native_plan
        selected = [d for d in plan.declarations if d.kind == "abi-header" and d.selected_for(plan.target)]
        if not selected:
            return resolved
        if not resolved.strict_imports:
            raise IncludeResolutionError("native.abi-headers requires strict imports")
        roots = {p.name: p.root for p in plan.packages}
        inputs = {}
        for item in selected:
            parts = item.detail.split(".")
            if parts[0] == "Library":
                path = Path(self.frontend.stdlib.directory(), *parts[1:]).with_suffix(".btrc")
            else:
                root = Path(roots[item.package])
                path = (root / "src").joinpath(*parts).with_suffix(".btrc")
                if not path.is_file():
                    path = root.joinpath(*parts).with_suffix(".btrc")
            inputs[item] = os.path.normcase(os.path.realpath(path))
        fragments = {path: [] for path in inputs.values()}
        positions = resolved.source_positions
        for text, (path, _) in zip(resolved.user_source.split("\n"), positions, strict=False):
            lines = fragments.get(os.path.normcase(path))
            if lines is not None:
                lines.append(text)
        projected = {}
        for item, path in inputs.items():
            if not fragments[path]:
                raise IncludeResolutionError(f"native ABI module '{item.detail}' must be imported")
            try:
                module = Parser(Lexer("\n".join(fragments[path]), path).tokenize()).parse()
                header = AbiHeader().emit(module.declarations, item.abi_atomics, item.abi_aliases)
            except (LexerError, ParseError, CodegenError) as error:
                raise IncludeResolutionError(f"invalid native ABI module '{item.detail}': {error}") from error
            projected[item] = replace(item, abi_source=header)
        declarations = tuple(projected.get(d, d) if d.kind == "abi-header" else d for d in plan.declarations)
        return replace(resolved, native_plan=replace(plan, declarations=declarations))

    def parse(
        self,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        profile: dict[str, float] | None = None,
        parsed_imports: ParsedImports | None = None,
        prebuilt: PrebuiltStdlib | None = None,
    ) -> FrontendParseResult:
        return self.frontend.parse(
            source,
            filename,
            isolated=bool(options.isolated_profile),
            use_ast_cache=options.use_ast_cache,
            emit_tokens=options.output is CompilerOutput.TOKENS,
            emit_ast=options.output is CompilerOutput.AST,
            debug=options.debug,
            parse=options.parses_program,
            profile=profile,
            parse_imports=parsed_imports.parse if parsed_imports is not None else None,
            prebuilt_source=prebuilt.remaining_source() if prebuilt else None,
            restore_prebuilt=prebuilt.restore if prebuilt else None,
        )

    def analyze(
        self,
        program: Program,
        profile: dict[str, float] | None = None,
        target: PackageTarget | None = None,
        *,
        prune_stdlib: bool = False,
        report_ui_escapes: bool = False,
        warn_unmarked_blocking: bool = False,
        error_unmarked_blocking: bool = False,
        exported_package_files: frozenset[str] = frozenset(),
        dsp_only_roots: tuple[tuple[str, str], ...] = (),
        collect_blocking_effects: bool = False,
        external_blocking_effects: dict[str, str] | None = None,
        warn_nullable: bool = False,
        summarize: bool = False,
        summary_group_of=None,
        summary_borrow=None,
        elided_bodies=None,
        external_realtime_witnesses=None,
        external_diverges=None,
        external_borrow_only=None,
        verification_runner: ForkedVerificationChecks | None = None,
        bootstrap_runtime_imports: tuple[str, ...] = (),
        runtime_primitives: bool = False,
        unsafe: bool = False,
    ):
        """Analyze for ``target``'s data model, the host's when unset."""
        start = time.perf_counter()
        analyzed = self._new_analyzer(target).analyze(
            program,
            bootstrap_runtime_imports=bootstrap_runtime_imports,
            runtime_primitives=runtime_primitives,
            unsafe=unsafe,
            stdlib_root=self.frontend.stdlib.directory(),
            prune_stdlib=prune_stdlib,
            report_ui_escapes=report_ui_escapes,
            warn_unmarked_blocking=warn_unmarked_blocking,
            error_unmarked_blocking=error_unmarked_blocking,
            exported_package_files=exported_package_files,
            dsp_only_roots=dsp_only_roots,
            collect_blocking_effects=collect_blocking_effects,
            external_blocking_effects=external_blocking_effects,
            warn_nullable=warn_nullable,
            summarize=summarize,
            summary_group_of=summary_group_of,
            summary_borrow=summary_borrow,
            elided_bodies=elided_bodies,
            external_realtime_witnesses=external_realtime_witnesses,
            external_diverges=external_diverges,
            external_borrow_only=external_borrow_only,
            verification_runner=verification_runner,
        )
        self._timed(profile, "analyze", start)
        return analyzed

    def lower(
        self,
        analyzed,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        *,
        split_source_spaces: bool,
        profile: dict[str, float] | None = None,
    ):
        source_map = source.source_map(
            split_spaces=split_source_spaces,
        )
        start = time.perf_counter()
        module = self._lower_session(
            analyzed,
            filename,
            options,
            source_map,
            native_defines=source.native_plan.preprocessor_definitions(),
            shape_selector=self._shape_selector(options.module_jobs, profile),
        )
        self._timed(profile, "lower", start)
        return module

    def _lower_session(self, analyzed, filename, options, source_map, *args, shape_selector=None, **kwargs):
        """Lower one session and record the native calls realtime code may make."""
        lowerer = self._lowerer(analyzed, filename, options, source_map, *args, **kwargs)
        module = lowerer.lower(shape_selector=shape_selector) if shape_selector is not None else lowerer.lower()
        self._add_native_realtime_externals(module, analyzed)
        return module

    @staticmethod
    def _shape_selector(jobs: int, profile: dict[str, float] | None) -> TupleShapeSelector | None:
        if jobs <= 1:
            return None

        def select(count: int, needs_layout: Callable[[int], bool]) -> list[int] | None:
            def discover(first: int, end: int) -> list[int]:
                return [i for i in range(first, end) if needs_layout(i)]

            try:
                owners = CompilationPipeline._ordered_ranges(count, jobs, profile, "lower-layout", discover)
                return [index for batch in owners for index in batch]
            except Exception:
                # Speculation can fail after an earlier declaration that
                # diagnoses during registration. Replay in serial order.
                return None

        return select

    def _prepare_program_facts(self, analyzed, filename, options, source_map, groups, facts, *, native_defines=()):
        """Prepare program lowering facts, cycle visitor names, and native sidecars without a declarations session."""
        lowerer = self._lowerer(
            analyzed,
            filename,
            options,
            source_map,
            groups=groups,
            owned_group="",
            program_facts=facts,
            modular_headers=True,
            native_defines=native_defines,
        )
        lowerer.prepare_program_facts()
        visitors = lowerer.collect_visitor_names()
        sidecars, native_defs = lowerer.lower_native_sidecars()
        if native_defs:
            facts.error_definitions.update(native_defs)
        return visitors, sidecars

    def _lowerer(
        self,
        analyzed,
        filename,
        options,
        source_map,
        groups=None,
        owned_group=None,
        program_facts=None,
        unit_facts: ModuleLoweringFacts | None = None,
        declarations_elsewhere=False,
        modular_headers=False,
        shard_index=0,
        shard_count=1,
        fragment_kind="",
        fragment_symbol="",
        native_defines=(),
    ) -> IRLowerer:
        return IRLowerer(
            analyzed,
            debug=options.debug,
            source_file=filename,
            freestanding=options.freestanding,
            bootstrap_runtime=options.bootstrap_runtime,
            batch_runtime=options.batch_runtime,
            source_map=source_map,
            type_identity=self.type_identity,
            runtime_catalog=self.runtime_catalog,
            realtime_safe_externals=(
                HOSTED_ABI.realtime_safe_names | self.runtime_catalog.realtime_safe_names
                if analyzed.realtime_safe_callables
                else frozenset()
            ),
            prune_stdlib=options.dce and options.stdlib_archive is None and not options.package_archives,
            groups=groups,
            owned_group=owned_group,
            program_facts=program_facts,
            unit_facts=unit_facts,
            declarations_elsewhere=declarations_elsewhere,
            modular_headers=modular_headers,
            shard_index=shard_index,
            shard_count=shard_count,
            fragment_kind=fragment_kind,
            fragment_symbol=fragment_symbol,
            native_defines=native_defines,
            gpu_unchecked=options.gpu_unchecked,
            gpu_payloads=self.gpu_payloads(options),
        )

    @staticmethod
    def gpu_payloads(options: CompilerOptions) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
        """(targets, runtime targets, metallib) of --gpu-target and --gpu-metallib for this compile."""
        platform = None if options.freestanding else PackageTarget.parse(options.target).operating_system
        try:
            targets, runtime = GpuShaderEmitters.selection(options.gpu_target, platform, options.gpu_metallib)
        except GpuTargetError as error:
            raise CodegenError(str(error)) from error
        return targets, runtime, options.gpu_metallib

    @staticmethod
    def _add_native_realtime_externals(module, analyzed) -> None:
        for declaration in analyzed.program.declarations:
            source = getattr(declaration, "source_file", None)
            contract = source.call_contract if isinstance(source, NativeHeaderSource) else None
            if contract is not None and contract.realtime_safe:
                module.realtime_safe_externals.add(declaration.name)
                if contract.adapter_symbol(declaration.name) != declaration.name:
                    module.realtime_safe_externals.add("__builtin_trap")

    def _runtime_provider(self, options: CompilerOptions, source, input_path: str | None) -> bool:
        """Only a bootstrap source in the SDK runtime tree may use runtime primitives.

        The same rule holds for the generator and a direct invocation. No
        option, manifest or generator switch can grant it to another file.
        """
        if not options.bootstrap_runtime:
            return False
        path = getattr(source, "root_source_path", None) or input_path
        return runtime_provider_file(path, self.frontend.stdlib.directory())

    def optimize(
        self,
        module,
        options: CompilerOptions,
        profile: dict[str, float] | None = None,
        target: str | None = None,
        *,
        for_archive: bool = False,
        runtime_provider: bool = False,
    ):
        """Stage five; with ``target``, the surviving code must use only names its row declares."""
        start = time.perf_counter()
        run_dce = options.dce and options.stdlib_archive is None and not options.package_archives
        if options.stdlib_archive is not None or options.package_archives:
            module.archive_entry_refs = []
        IRVerifier(module).validate_schema()
        validator = Stage5TranslationValidator() if options.verify_opt else None
        if validator is not None:
            validator.capture_before(module)
        optimizer = IROptimizer(
            module,
            dce=run_dce,
            runtime_catalog=self.runtime_catalog,
            freestanding_runtime=self.freestanding_runtime,
            for_archive=for_archive,
            function_map=ForkedFunctionMap(options.module_jobs, profile) if options.module_jobs > 1 else None,
        )
        optimized = optimizer.optimize()
        if validator is not None:
            validator.verify_after(optimized, self.runtime_catalog, for_archive=for_archive)
        if options.bootstrap_runtime:
            IROptimizer.refresh_type_declarations(optimized)
            prepare_bootstrap_provider(optimized, options.runtime_imports, runtime_provider=runtime_provider)
            IRVerifier(optimized).validate()
        else:
            self._finalize_optimized_ir(optimized)
        if target is not None:
            optimizer.refuse_unavailable_hosted(target)
        self._timed(profile, "optimize", start)
        return optimized

    def _finalize_optimized_ir(self, module, *, canonical: bool = False) -> None:
        """Materialize optimizer-derived state and validate the stage-5 result."""

        IROptimizer.refresh_type_declarations(module, canonical=canonical)
        IROptimizer.materialize_runtime_dependencies(module, self.freestanding_runtime)
        IRVerifier(module).validate()

    def _finalize_module_unit_ir(self, module) -> None:
        self._finalize_optimized_ir(module, canonical=True)

    @staticmethod
    def _ordered_ranges[Result](
        count: int, jobs: int, profile: dict[str, float] | None, phase: str, render: Callable[[int, int], Result]
    ) -> Iterator[Result]:
        # Keep several independent ranges per worker to absorb differences
        # in body size. The ordered dispatcher bounds outstanding results.
        width = 1 + (count - 1) // (jobs * 4)
        starts = tuple(str(first) for first in range(0, count, width))

        def run(start: str) -> Result:
            first = int(start)
            return render(first, min(count, first + width))

        yield from ProgramInterface.render_groups(starts, run, jobs, profile, phase)

    @staticmethod
    def _program_emitter(jobs: int, profile: dict[str, float] | None) -> CEmitter:
        if jobs <= 1:
            return CEmitter()

        def batches(count: int, render: Callable[[int, int], FunctionBatch]) -> Iterator[FunctionBatch]:
            yield from CompilationPipeline._ordered_ranges(count, jobs, profile, "emit-function", render)

        return CEmitter(function_renderer=batches)

    def emit(
        self, module, profile: dict[str, float] | None = None, *, validated: bool = False, jobs: int = 1
    ) -> str:
        start = time.perf_counter()
        c_source = self._program_emitter(jobs, profile).emit(module, validated=validated)
        self._timed(profile, "emit", start)
        return c_source

    @staticmethod
    def _enriched_native_plan(
        source: ResolvedSource,
        module,
        options: CompilerOptions,
        *,
        c_units: tuple[str, ...] = (),
        c_unit_names=None,
    ) -> NativeLinkPlan:
        native_plan = source.native_plan
        if module is not None and any(item.auxiliary is not None for item in native_plan.declarations):
            native_plan = replace(
                native_plan, retained_runtime_helpers=tuple(helper.name for helper in module.helper_decls)
            )
        if options.stdlib_archive is not None:
            native_plan = replace(native_plan, stdlib_archive=os.path.abspath(options.stdlib_archive))
        if c_units:
            native_plan = native_plan.with_emitted_units(options.units_prefix, c_unit_names or len(c_units), c_units)
        if options.output is CompilerOutput.C and module is not None and module.native_units:
            native_plan = replace(
                native_plan,
                generated_units=tuple(
                    NativeGeneratedUnit(
                        name,
                        unit.language,
                        "c++17" if unit.language == "c++" else "c11",
                        "raii" if unit.language == "c++" else "arc",
                        CEmitter().emit(unit),
                    )
                    for name, unit in sorted(module.native_units.items())
                ),
            )
        return native_plan

    @classmethod
    def _result(
        cls,
        source: ResolvedSource,
        options: CompilerOptions,
        profile: dict[str, float] | None,
        *,
        module_roots: tuple[str, ...] | None = None,
        **values,
    ) -> CompilerResult:
        native_plan = cls._enriched_native_plan(
            source,
            values.get("ir_module"),
            options,
            c_units=values.get("c_units", ()),
            c_unit_names=values.get("c_unit_names"),
        )
        analyzed = values.get("analyzed")
        if module_roots is not None:
            native_plan = replace(native_plan, module_roots=module_roots)
        if analyzed is not None:
            exports = ExportAnalyzer.program_symbols(analyzed.program.declarations)
            if exports:
                native_plan = replace(native_plan, exports=exports)
        return CompilerResult(
            options=options,
            source_bundle=source,
            native_plan=native_plan,
            profile=CompilerResult.profile_snapshot(profile),
            **values,
        )

    def compile_resolved(
        self,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        profile: dict[str, float] | None = None,
        *,
        module_store: ModuleUnitStore | None = None,
        input_path: str | None = None,
        summary_identity: str = "",
        allow_prebuilt: bool = True,
        retry_groups: frozenset[str] = frozenset(),
        retry_receipts: dict[str, str] | None = None,
        source_reachability: bool = False,
    ) -> CompilerResult:
        """Run a resolved source bundle through the requested terminal stage."""

        # Embedders may submit a resolved graph directly, without resolve().
        if options.unsafe:
            if self._protected_root(options, source.root_source_path, input_path):
                return self._result(
                    source,
                    options,
                    profile,
                    failure=CompilerFailure(CompilerFailureKind.CODEGEN, "--unsafe is forbidden in protected code"),
                )
            module_store = None
        split_source_spaces = self.frontend.uses_stdlib_ast_cache(
            source,
            use_ast_cache=options.use_ast_cache,
            emit_tokens=options.output is CompilerOutput.TOKENS,
            emit_ast=options.output is CompilerOutput.AST,
            debug=options.debug,
            parse=options.parses_program,
        )
        uses_package_archive = bool(options.package_archives)
        uses_archive = options.stdlib_archive is not None or uses_package_archive
        module_units_active = (
            options.module_units
            and options.units_prefix is not None
            and options.output is CompilerOutput.C
            and not uses_package_archive
        )
        modular: ModularCompiler | None = None
        modular_context = ""
        # Auxiliary executables are selected from retained runtime helpers
        # before the linker drops unused functions. Keep the source closure
        # for those targets, while still accepting complete syntax records.
        # Debug units require fresh line directives for the current output
        # path. Reuse whole syntax, then check and lower the reachable bodies.
        require_reachability = source_reachability or options.debug or (
            module_units_active
            and options.dce
            and not options.stdlib_strict
            and any(
                item.auxiliary is not None and item.selected_for(source.native_plan.target)
                for item in source.native_plan.declarations
            )
        )
        # A miss for --emit-summaries must validate and publish the group
        # indexes and generation receipt. An incremental C hit only restores
        # the payloads, so use the summary cache's own group reuse below.
        if (
            module_units_active
            and options.summaries_dir is None
            and options.use_cache
            and module_store is not None
            and source.strict_imports
            and not uses_archive
            and not source.stdlib_source
        ):
            modular = ModularCompiler(
                self.frontend,
                self.type_identity,
                self.runtime_catalog,
                self.analyze,
                self._lowerer,
                self._finalize_module_unit_ir,
                self._result,
                self.failure_for,
                self.gpu_payloads,
                self.freestanding_runtime,
            )
            modular_context = ModularCompiler.context_digest(
                options,
                source.native_plan.target.label,
                source.native_plan.preprocessor_definitions(),
                source.dsp_only_roots,
                "",
                require_reachability=require_reachability,
            )
            attempt = modular.try_incremental(
                module_store,
                modular_context,
                source,
                filename,
                options,
                input_path,
                profile,
            )
            if attempt.handled and attempt.result is not None:
                return attempt.result

        prebuilt = None
        prebuilt_time = 0.0
        if (
            module_units_active
            and not options.unsafe
            and source.strict_imports
            and not source.stdlib_source
            and not uses_archive
            and options.summaries_dir is None
        ):
            prebuilt = PrebuiltStdlib(
                source,
                self.frontend,
                require_reachability=require_reachability,
                scan=modular.input_scan if modular is not None else None,
                jobs=options.module_jobs,
                profile=profile,
            )
            if modular is not None and module_store is not None:
                started = time.perf_counter()
                select_seed = getattr(module_store, "with_module_seed", None)
                if select_seed is not None:
                    module_store = select_seed(self.frontend.stdlib.directory())
                # Source reachability disables checked owners, but has no
                # effect on complete syntax. Keep the SDK seed key for that
                # case. Only DSP roots outside the stdlib can be left out.
                seed_context = modular_context
                if require_reachability or source.dsp_only_roots:
                    seed_context = prebuilt.syntax_context(options)
                prebuilt.index_packages(source, seed_context if options.debug else modular_context)
                prebuilt.prepare(module_store, seed_context, input_path, allow_prebuilt, retry_groups, retry_receipts)
                prebuilt_time = time.perf_counter() - started

        original_source = source

        def retry_from_source(
            verified: frozenset[str] = frozenset(),
            *,
            reachable_only: bool = False,
            receipts: dict[str, str] | None = None,
        ) -> CompilerResult:
            return self.compile_resolved(
                original_source,
                filename,
                options,
                profile,
                module_store=module_store,
                input_path=input_path,
                summary_identity=summary_identity,
                allow_prebuilt=False,
                # At most one selective retry. Any further miss starts clean.
                retry_groups=verified if allow_prebuilt else frozenset(),
                retry_receipts=receipts if allow_prebuilt else None,
                source_reachability=reachable_only,
            )

        parsed_imports = None
        if (
            summary_identity
            and module_store is not None
            and source.strict_imports
            and not source.stdlib_source
            and not source.native_declarations
        ):
            parsed_imports = ParsedImports(source, module_store, input_path)
        try:
            parsed = self.parse(source, filename, options, profile, parsed_imports, prebuilt)
            if parsed_imports is not None and parsed_imports.reused and profile is not None:
                profile["parse"] -= parsed_imports.reuse_seconds
                profile[f"parsed-imports-reused:{parsed_imports.reused}"] = parsed_imports.reuse_seconds
        except (
            LexerError,
            ParseError,
            FrontendVisibilityError,
            PreprocessorConditionalError,
            RecursionError,
        ) as error:
            if prebuilt and (prebuilt.records or prebuilt.interfaces):
                return retry_from_source()
            return self._result(
                source,
                options,
                profile,
                failure=self.failure_for(error),
                split_source_spaces=split_source_spaces,
            )

        if options.output is CompilerOutput.TOKENS:
            return self._result(source, options, profile, tokens=parsed.tokens)
        program = parsed.program
        if program is None:
            raise AssertionError("front-end parse result unexpectedly omitted program")
        if parsed.qualified_names:
            source = replace(source, qualified_names=parsed.qualified_names)
        if options.output is CompilerOutput.AST:
            return self._result(source, options, profile, tokens=parsed.tokens, program=program)

        source_declarations = [
            decl
            for decl in program.declarations
            if not isinstance(getattr(decl, "source_file", None), (NativeHeaderSource, NativeGeneratedSource))
        ]
        prepared_modular_interfaces = (
            ModularCompiler.prepare_whole_program_interfaces(
                source, source_declarations, options.module_jobs, profile, prebuilt
            )
            if modular is not None
            else {}
        )
        if prebuilt is not None:
            prebuilt.select(source_declarations, {} if source.qualified_names else prepared_modular_interfaces)
            if prebuilt.records and (source.qualified_names or prebuilt.records.keys() - prebuilt.eligible):
                return retry_from_source()
            if prebuilt.records and source.native_declarations:
                # Analysis mutates the imported AST. A late miss must re-enter
                # with every original import, including generated declarations.
                original_source = replace(original_source, native_declarations=deepcopy(source.native_declarations))
        interface_digest = None
        interfaces = ProgramInterface()
        summaries = GroupSummaries() if options.summaries_dir is not None else None
        try:
            if module_units_active and source.strict_imports:
                start = time.perf_counter() if profile is not None else 0.0
                interface_digest = interfaces.capture(
                    program.declarations,
                    source,
                    options,
                    inline_stdlib_declarations=parsed.inline_stdlib_declarations,
                    store=module_store,
                    input_path=input_path,
                    capture_files=bool(summary_identity),
                    profile=profile,
                    inputs=prebuilt.scan.unit_inputs(source) if prebuilt is not None else None,
                )
                if summary_identity and summaries is not None and module_store is not None:
                    summaries.prepare_borrows(program, source, interfaces, interface_digest, module_store, input_path)
                if profile is not None and summary_identity:
                    encoded, reused = len(interfaces.pending_indexes), len(interfaces.interface_hashes)
                    self._timed(profile, f"group-interfaces-encoded:{encoded},reused:{reused}", start)
            archive_blocking_effects = (
                self.package_archive.load_blocking_effects(options.package_archives, source.native_plan.target.label)
                if options.package_archives
                else {}
            )
            analyzed = self.analyze(
                program,
                profile,
                source.native_plan.target,
                verification_runner=ForkedVerificationChecks(options.module_jobs, profile),
                bootstrap_runtime_imports=options.runtime_imports if options.bootstrap_runtime else (),
                runtime_primitives=self._runtime_provider(options, source, input_path),
                unsafe=options.unsafe,
                prune_stdlib=options.dce and not options.stdlib_strict and not uses_archive,
                report_ui_escapes=options.report_ui_escapes,
                warn_unmarked_blocking=options.warn_unmarked_blocking,
                error_unmarked_blocking=options.error_unmarked_blocking,
                exported_package_files=source.exported_package_files,
                dsp_only_roots=source.dsp_only_roots,
                external_blocking_effects=prebuilt.effects.blocking if prebuilt else archive_blocking_effects,
                elided_bodies=prebuilt.elided if prebuilt else None,
                external_realtime_witnesses=prebuilt.effects.realtime if prebuilt else None,
                external_diverges=prebuilt.effects.diverges if prebuilt else None,
                external_borrow_only=prebuilt.effects.borrow if prebuilt else None,
                warn_nullable=options.warn_nullable,
                summarize=options.summaries_dir is not None or modular is not None,
                summary_borrow=summaries.replay_borrow if summaries is not None and summaries.borrow_hints else None,
                # A verification tool for modular compilation (stage M1): each
                # group's facts composed from its bodies and the others'
                # summaries, checked against whole-program analysis.
                summary_group_of=(
                    source.graph.compilation_groups(source.root_source_path).group_of
                    if options.summaries_dir is not None and os.environ.get("BTRC_CHECK_SUMMARIES")
                    else None
                ),
            )
        except (CodegenError, RecursionError) as error:
            return self._result(
                source,
                options,
                profile,
                failure=self.failure_for(error),
                split_source_spaces=split_source_spaces,
            )
        common = {
            "tokens": parsed.tokens,
            "program": program,
            "analyzed": analyzed,
            "diagnostics": self._analyzer_diagnostics(analyzed),
            "split_source_spaces": split_source_spaces,
        }
        for line in analyzed.summary_check:
            sys.stderr.write(f"summary-check: {line}\n")
        if analyzed.errors or any(diagnostic.severity == "error" for diagnostic in analyzed.diags):
            # Building a complete stdlib unit can expose an error in a body
            # the application never calls. Retry under the source-closure
            # cache key so only diagnostics from the requested build escape.
            if (
                prebuilt
                and options.dce
                and not options.stdlib_strict
                and not require_reachability
                and any(isinstance(getattr(d, "source_file", None), PrebuiltStdlibSource) for d in source_declarations)
            ):
                return retry_from_source(reachable_only=True)
            if prebuilt and prebuilt.records:
                return retry_from_source()
            return self._result(source, options, profile, **common)

        if options.abi_header:
            try:
                header = AbiHeader().emit(source_declarations, options.abi_atomics, options.abi_aliases)
            except CodegenError as error:
                return self._result(source, options, profile, failure=self.failure_for(error), **common)
            return self._result(source, options, profile, c_source=header, **common)

        if prebuilt and prebuilt.records and not prebuilt.verify(analyzed, prepared_modular_interfaces):
            if profile is not None:
                profile["prebuilt-stdlib-miss=dependency"] = prebuilt_time
            return retry_from_source(prebuilt.retry_groups, receipts=prebuilt.retry_receipts)

        if module_units_active:
            if not source.strict_imports:
                failure = CompilerFailure(CompilerFailureKind.INPUT, "module units require strict imports")
                return self._result(source, options, profile, failure=failure, **common)
            try:
                stdlib_partition = (
                    self.stdlib_archive.load_partition(
                        program,
                        options.stdlib_archive,
                        self.frontend.stdlib.source("", ConditionalEnvironment(source.native_plan.target)),
                        source.native_plan.target.label,
                    )
                    if options.stdlib_archive is not None
                    else None
                )
                build = ModuleUnitCompiler(
                    self._lower_session,
                    self._finalize_module_unit_ir,
                    self.runtime_catalog,
                    self.freestanding_runtime,
                    prepare_facts=self._prepare_program_facts,
                ).compile(
                    analyzed,
                    source,
                    filename,
                    options,
                    split_source_spaces=split_source_spaces,
                    stdlib_archive=stdlib_partition,
                    store=module_store,
                    input_path=input_path,
                    interface_digest=interface_digest,
                    interfaces=interfaces,
                    prebuilt_shards=prebuilt.shards if prebuilt else None,
                    profile=profile,
                    timed=self._timed,
                )
            except PrebuiltMiss as miss:
                # Reparse every shard of a missing owner. The retry rechecks
                # the remaining records against the freshly parsed owners.
                assert prebuilt is not None
                return retry_from_source(frozenset(prebuilt.interfaces) | (frozenset(prebuilt.records) - miss.groups))
            except (CodegenError, IncludeResolutionError, StdlibArchiveError, RecursionError) as error:
                if prebuilt and prebuilt.records:
                    return retry_from_source()
                return self._result(source, options, profile, failure=self.failure_for(error), **common)
            if profile is not None and prebuilt and prebuilt.records:
                package_owners = len(prebuilt.records.keys() & prebuilt.package_keys.keys())
                stdlib_hits = len(prebuilt.records) - package_owners
                if stdlib_hits:
                    profile[f"prebuilt-stdlib={stdlib_hits}"] = prebuilt_time
                if package_owners:
                    profile[f"prebuilt-package={package_owners}"] = prebuilt_time
            if profile is not None and prebuilt and prebuilt.interfaces:
                stdlib_hits = len(prebuilt.interfaces) - prebuilt.package_hits
                if stdlib_hits:
                    profile[f"prebuilt-stdlib-interfaces={stdlib_hits}"] = prebuilt_time
                if prebuilt.package_hits:
                    profile[f"prebuilt-package-interfaces={prebuilt.package_hits}"] = prebuilt_time
            summary_files = {}
            if summaries is not None:
                groups = interfaces.inputs.groups
                start = time.perf_counter() if profile is not None else 0.0
                summary_files = summaries.files(
                    analyzed, groups, interfaces, module_store if summary_identity else None, input_path
                )
                if profile is not None and summary_identity:
                    reused = len(summaries.reused)
                    encoded = len(groups.names()) - reused
                    label = f"group-summaries-encoded:{encoded},reused:{reused},borrow-proofs:{summaries.replayed}"
                    self._timed(profile, label, start)
                if summary_identity and module_store is not None:
                    summaries.publish(
                        module_store, summary_identity, groups, summary_files, interfaces, input_path, parsed_imports
                    )
            result = self._result(
                source,
                options,
                profile,
                ir_module=build.program,
                c_source=build.primary,
                c_units=build.units,
                c_unit_names=build.unit_names,
                module_roots=build.module_roots,
                c_headers=build.headers,
                c_header_names=build.header_names,
                module_units_lowered=build.lowered,
                module_units_reused=build.reused,
                worker_profiles=build.worker_profiles,
                summary_files=summary_files,
                **common,
            )
            if modular is not None and module_store is not None:
                modular.publish_whole_program(
                    module_store,
                    modular_context,
                    source,
                    source_declarations,
                    analyzed,
                    build,
                    options,
                    input_path,
                    result.native_plan,
                    prepared_interfaces=prepared_modular_interfaces,
                    prebuilt=prebuilt,
                    profile=profile,
                )
                if profile is not None:
                    result = replace(result, profile=CompilerResult.profile_snapshot(profile))
            return result

        try:
            module = self.lower(
                analyzed,
                source,
                filename,
                options,
                split_source_spaces=split_source_spaces,
                profile=profile,
            )
            if options.output is CompilerOutput.IR:
                return self._result(source, options, profile, ir_module=module, **common)
            # An archive build keeps every archive-owned function until the archive
            # takes its own, so its program is checked after the partition.
            label = source.native_plan.target.label
            module = self.optimize(
                module,
                options,
                profile,
                None if uses_archive else label,
                runtime_provider=self._runtime_provider(options, source, input_path),
            )
            if options.output in (CompilerOutput.OPTIMIZED_IR, CompilerOutput.ERROR_EFFECTS, CompilerOutput.GPU_IR):
                return self._result(source, options, profile, ir_module=module, **common)
            if uses_archive:
                start = time.perf_counter()
                include_index: int | None = None
                if options.stdlib_archive is not None:
                    self.stdlib_archive.consume(
                        module,
                        program,
                        options.stdlib_archive,
                        self.frontend.stdlib.source("", ConditionalEnvironment(source.native_plan.target)),
                        label,
                    )
                    include_index = next(
                        (
                            index + 1
                            for index, declaration in enumerate(module.preprocessor_decls)
                            if isinstance(declaration, IRInclude)
                            and declaration.header == self.stdlib_archive.repository.header_name
                        ),
                        None,
                    )
                for archive_dir in options.package_archives:
                    include_index = self.package_archive.consume(
                        module,
                        program,
                        archive_dir,
                        label,
                        include_index=include_index,
                    )
                if options.package_archives:
                    has_entry = any(fn.name in {"main", "btrc_main"} for fn in module.function_defs)
                    IROptimizer(
                        module,
                        dce=True,
                        runtime_catalog=self.runtime_catalog,
                        freestanding_runtime=self.freestanding_runtime,
                        module_unit=not (options.dce and has_entry),
                    ).prune_post_archive()
                self._finalize_optimized_ir(module)
                IROptimizer(module, dce=False).refuse_unavailable_hosted(label)
                self._timed(profile, "archive", start)
            if options.debug and options.generated_c_path:
                module.debug_cfile = os.path.abspath(options.generated_c_path)
            c_units: tuple[str, ...] = ()
            if options.units_prefix is not None:
                start = time.perf_counter()
                units = self._program_emitter(options.module_jobs, profile).emit_units(
                    module,
                    int(os.environ.get("BTRC_UNIT_LINES", "40000")),
                    NativeLinkPlan.output_prefix(options.units_prefix),
                    validated=True,
                )
                self._timed(profile, "emit", start)
                c_source, c_units = units[0], tuple(units[1:])
            else:
                # Both routes here end in _finalize_optimized_ir, which ran the
                # complete verification the emitter would repeat.
                c_source = self.emit(module, profile, validated=True, jobs=options.module_jobs)
        except (CodegenError, IncludeResolutionError, StdlibArchiveError, RecursionError) as error:
            return self._result(source, options, profile, failure=self.failure_for(error), **common)
        return self._result(
            source,
            options,
            profile,
            ir_module=module,
            c_source=c_source,
            c_units=c_units,
            **common,
        )

    def compile_frontend(
        self,
        source: str,
        source_path: str,
        options: CompilerOptions,
        *,
        filename: str | None = None,
        profile: dict[str, float] | None = None,
    ) -> FrontendResult:
        """Run source through semantic analysis, propagating domain failures."""

        resolved = self.resolve(source, source_path, options, profile)
        parsed = self.parse(resolved, filename or os.path.basename(source_path), options, profile)
        if parsed.program is None:
            raise AssertionError("front-end parse result unexpectedly omitted program")
        analyzed = self.analyze(
            parsed.program,
            profile,
            resolved.native_plan.target,
            unsafe=options.unsafe,
            exported_package_files=resolved.exported_package_files,
            dsp_only_roots=resolved.dsp_only_roots,
            collect_blocking_effects=True,
        )
        return FrontendResult(
            source=resolved.source,
            user_source=resolved.user_source,
            stdlib_source=resolved.stdlib_source,
            tokens=parsed.tokens,
            program=parsed.program,
            analyzed=analyzed,
            source_bundle=resolved,
            user_program=parsed.user_program,
            provenance=resolved.provenance,
            source_positions=resolved.source_positions,
            graph=resolved.graph,
        )

    def build_stdlib_archive(self, out_dir: str, target: str | None = None) -> CompilerActionResult:
        """Compile and publish the canonical standard library through owned stages.

        Each stdlib file is conditioned for ``target``, the host when unset.
        """

        try:
            environment = ConditionalEnvironment(PackageTarget.coerce(target))
        except ValueError as error:
            return CompilerActionResult(failure=CompilerFailure(CompilerFailureKind.INPUT, str(error)))
        try:
            stdlib_source = self.frontend.stdlib.source("", environment)
        except PreprocessorConditionalError as error:
            return CompilerActionResult(failure=self.failure_for(error))
        if not stdlib_source.strip():
            failure = CompilerFailure(CompilerFailureKind.INPUT, "no stdlib sources found")
            return CompilerActionResult(failure=failure)
        try:
            program = Parser(Lexer(stdlib_source, "<stdlib>").tokenize()).parse()
        except (LexerError, ParseError) as error:
            return CompilerActionResult(failure=self.failure_for(error))
        for declaration in program.declarations:
            declaration.source_file = CompilerStdlibSource()
            CompilerStdlibSource.stamp_nested(declaration)
        analyzed = self.analyze(program, target=environment.target)
        diagnostics = self._analyzer_diagnostics(analyzed)
        if any(diagnostic.severity == "error" for diagnostic in diagnostics):
            return CompilerActionResult(
                failure=CompilerFailure(CompilerFailureKind.ANALYSIS, "stdlib semantic analysis failed", diagnostics)
            )
        source = ResolvedSource(
            user_source=stdlib_source,
            source=stdlib_source,
            strict_imports=False,
            root_source_path="<stdlib>",
        )
        options = CompilerOptions(
            include_stdlib=False,
            strict_imports=False,
            use_ast_cache=False,
            use_cache=False,
            dce=False,
        )
        try:
            module = self.lower(
                analyzed,
                source,
                "<stdlib>",
                options,
                split_source_spaces=False,
            )
            module = self.optimize(module, options, for_archive=True)
            self.stdlib_archive.publish(out_dir, module, stdlib_source, environment.target.label)
        except (CodegenError, StdlibArchiveError) as error:
            failure = self.failure_for(error)
            return CompilerActionResult(failure=failure)
        return CompilerActionResult.completed(f"Built stdlib archive → {out_dir}", directory=out_dir)

    @staticmethod
    def _discover_package_modules(package_root: str, excluded: set[str]) -> tuple[str, ...]:
        src_dir = os.path.join(package_root, "src")
        scan_root = src_dir if os.path.isdir(src_dir) else package_root
        discovered: list[str] = []
        for current, dirs, files in os.walk(scan_root):
            dirs[:] = sorted(
                name
                for name in dirs
                if not name.startswith(".") and not os.path.isfile(os.path.join(current, name, "btrc.toml"))
            )
            for filename in sorted(files):
                if not filename.endswith(".btrc") or filename.startswith("."):
                    continue
                canonical = os.path.realpath(os.path.join(current, filename))
                if canonical not in excluded:
                    discovered.append(canonical)
        return tuple(sorted(discovered))

    @staticmethod
    def _module_name_for_path(package_root: str, file_path: str) -> str:
        rel = os.path.relpath(file_path, package_root).replace(os.sep, "/")
        if rel.startswith("src/"):
            rel = rel[len("src/") :]
        return rel.removesuffix(".btrc").replace("/", ".")

    def build_package_archive(
        self,
        package_dir: str,
        out_dir: str,
        target: str | None = None,
    ) -> CompilerActionResult:
        """Compile and publish one BTRC package into a linkable archive."""

        try:
            target_obj = PackageTarget.coerce(target)
        except ValueError as error:
            return CompilerActionResult(failure=CompilerFailure(CompilerFailureKind.INPUT, str(error)))

        package_root = os.path.realpath(package_dir)
        manifest_path = os.path.join(package_root, "btrc.toml")
        if not os.path.isfile(manifest_path):
            return CompilerActionResult(
                failure=CompilerFailure(
                    CompilerFailureKind.PACKAGE,
                    f"package directory '{package_dir}' does not contain btrc.toml",
                )
            )
        try:
            manifest = PackageManifestReader().read(manifest_path)
            validator = PackageManifestValidator()
            package_name = validator.validate_identity(manifest, manifest_path)
            export_paths = validator.exported_modules(manifest, manifest_path)
            auxiliary = {os.path.realpath(item.value) for item in validator.auxiliary_entries(manifest, manifest_path)}
        except (OSError, ValueError) as error:
            return CompilerActionResult(failure=CompilerFailure(CompilerFailureKind.PACKAGE, str(error)))

        if export_paths is None:
            export_paths = self._discover_package_modules(package_root, auxiliary)
        if not export_paths:
            return CompilerActionResult(
                failure=CompilerFailure(
                    CompilerFailureKind.PACKAGE,
                    f"package '{package_name}' exports no modules",
                )
            )

        exports = [self._module_name_for_path(package_root, path) for path in export_paths]
        entry_lines = [
            f'import "./{os.path.relpath(path, package_root).replace(os.sep, "/")}";' for path in export_paths
        ]
        entry_source = "\n".join(entry_lines) + "\n"
        entry_path = os.path.join(package_root, ".btrc_package_entry.btrc")
        # The Core prelude applies as it does to a program build, so a package
        # module names Vector or Strings without importing it.
        options = CompilerOptions(
            include_stdlib=True,
            strict_imports=True,
            use_ast_cache=False,
            use_cache=False,
            dce=False,
            target=target_obj.label,
        )
        try:
            resolved = self.resolve(entry_source, entry_path, options)
            parsed = self.parse(resolved, os.path.basename(entry_path), options)
        except (
            IncludeResolutionError,
            LexerError,
            ParseError,
            FrontendVisibilityError,
            PreprocessorConditionalError,
            RecursionError,
        ) as error:
            return CompilerActionResult(failure=self.failure_for(error))

        program = parsed.program
        if program is None:
            raise AssertionError("front-end parse result unexpectedly omitted program")
        try:
            analyzed = self.analyze(
                program,
                target=resolved.native_plan.target,
                exported_package_files=resolved.exported_package_files,
                dsp_only_roots=resolved.dsp_only_roots,
                collect_blocking_effects=True,
            )
        except RecursionError as error:
            return CompilerActionResult(failure=self.failure_for(error))
        diagnostics = self._analyzer_diagnostics(analyzed)
        if analyzed.errors or any(diagnostic.severity == "error" for diagnostic in diagnostics):
            return CompilerActionResult(
                failure=CompilerFailure(
                    CompilerFailureKind.ANALYSIS,
                    f"package '{package_name}' semantic analysis failed",
                    diagnostics,
                )
            )
        try:
            module = self.lower(
                analyzed,
                resolved,
                os.path.basename(entry_path),
                options,
                split_source_spaces=False,
            )
            module = self.optimize(module, options, target=target_obj.label, for_archive=True)
            native_plan = self._enriched_native_plan(resolved, module, options)
            source_paths = sorted(
                {
                    os.path.realpath(path)
                    for path in (manifest_path, *resolved.provenance)
                    if path and os.path.isfile(path)
                }
            )
            source_entries = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in source_paths}
            self.package_archive.publish(
                out_dir,
                package_name,
                package_root,
                exports,
                source_entries,
                module,
                native_plan,
                target_obj.label,
                blocking_effects=analyzed.inferred_blocking_effects,
            )
        except (CodegenError, IncludeResolutionError, StdlibArchiveError, HostedAvailabilityError, OSError) as error:
            return CompilerActionResult(failure=self.failure_for(error))
        return CompilerActionResult.completed(
            f"Built package archive '{package_name}' → {out_dir}",
            package=package_name,
            directory=out_dir,
        )
