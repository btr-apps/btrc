"""Cohesive translation unit IR lowering owner."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
from heapq import merge
from typing import TYPE_CHECKING

from src.compiler.python.analyzer.exports import ExportAnalyzer
from src.compiler.python.analyzer.reachability import StdlibReachability
from src.compiler.python.analyzer.types import TypeIdentity, TypeSystem
from src.compiler.python.frontend.native.models import NativeHeaderSource
from src.compiler.python.frontend.sources import CompilationGroups, SourceConditionals, SourceMacroRules
from src.compiler.python.ir.nodes import (
    CType,
    IRBlock,
    IRCall,
    IRFunctionDecl,
    IRFunctionDef,
    IRFunctionRef,
    IRGlobalDecl,
    IRHelperDecl,
    IRInclude,
    IRLiteral,
    IRMacroDef,
    IRMacroUndef,
    IRModule,
    IRNode,
    IRParam,
    IRStructDef,
    IRStructField,
    IRStructForward,
    IRTypedefDef,
)
from src.compiler.python.syntax.ast.generated import (
    BraceInitializer,
    ClassDecl,
    EnumDecl,
    FieldDecl,
    FunctionDecl,
    ImportDecl,
    InterfaceDecl,
    ListLiteral,
    MethodDecl,
    PreprocessorDirective,
    PropertyDecl,
    RichEnumDecl,
    StringConcat,
    StringLiteral,
    StructDecl,
    TypedefDecl,
    TypeExpr,
    VarDeclStmt,
)

from .calls import CallableProvenance, CallableSignatureLowerer
from .session import ProgramLoweringFacts, ProgramSourceIndex
from .types import CodegenError, CTypeLowerer

if TYPE_CHECKING:
    from src.compiler.python.analyzer.program import AnalyzedProgram

    from .calls import CallableStorageBoundary
    from .classes import ClassLowerer
    from .collections import CollectionLowerer
    from .declarations import DeclarationLowerer
    from .exceptions import ExceptionLowerer
    from .expressions import ExpressionLowerer
    from .functions import FunctionLowerer
    from .generics import GenericSpecializer, SpecializedDeclarationView
    from .gpu import GpuLowerer
    from .native.c import CNativeLowerer
    from .native.cpp import CppNativeLowerer
    from .native.java import JavaNativeLowerer
    from .native.objc import ObjcNativeLowerer
    from .ownership import TypedSlotAdapters
    from .session import LoweringSession, ProgramLoweringFacts
_STANDARD_FEATURE_MACROS = ("_DEFAULT_SOURCE", "_DARWIN_C_SOURCE")
_STANDARD_INCLUDES = [
    "stdio.h",
    "stdlib.h",
    "string.h",
    "stdbool.h",
    "stdint.h",
    "ctype.h",
    "math.h",
    "assert.h",
    "limits.h",
]
_PUSH = re.compile("^#pragma\\s+pack\\s*\\(\\s*push\\s*(?:,\\s*(\\d+)\\s*)?\\)\\s*$")
_POP = re.compile("^#pragma\\s+pack\\s*\\(\\s*pop\\s*\\)\\s*$")
_DIRECTIVE = re.compile("^#\\s*([A-Za-z_][A-Za-z0-9_]*)(.*)$")
_DEFINE_NAME = re.compile("^\\s+([A-Za-z_][A-Za-z0-9_]*)(.*)$")
_IDENTIFIER = re.compile("^[A-Za-z_][A-Za-z0-9_]*$")
_INCLUDE = re.compile('^\\s*(?:<([^>\\r\\n]+)>|"([^"\\r\\n]+)")\\s*$')
_C11_TRIGRAPH = re.compile("\\?\\?[=/'()!<>-]")
_UNDEF = re.compile("[ \\t]+([A-Za-z_][A-Za-z0-9_]*)[ \\t]*")


type TupleShapeSelector = Callable[[int, Callable[[int], bool]], Sequence[int] | None]


class _LayoutRequired(Exception):
    """Stop discovery at the first structural type. Registration needs the original nodes."""


class TranslationUnitLowerer:
    """Own translation unit lowering for one run."""

    def __init__(
        self,
        session: LoweringSession,
        analyzed: AnalyzedProgram,
        types: CTypeLowerer,
        signatures: CallableSignatureLowerer,
        type_identity: TypeIdentity,
        expressions: ExpressionLowerer,
        collections: CollectionLowerer,
        declarations: DeclarationLowerer,
        classes: ClassLowerer,
        functions: FunctionLowerer,
        native_c: CNativeLowerer,
        native_cpp: CppNativeLowerer,
        native_java: JavaNativeLowerer,
        native_objc: ObjcNativeLowerer,
        specializer: GenericSpecializer,
        gpu: GpuLowerer,
        exceptions: ExceptionLowerer,
        callable_boundaries: CallableStorageBoundary,
        slot_adapters: TypedSlotAdapters,
        prune_stdlib: bool = False,
        groups: CompilationGroups | None = None,
        program_facts: ProgramLoweringFacts | None = None,
        native_defines: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self._session = session
        self._native_defines = native_defines
        self._groups = groups
        self._facts = program_facts if program_facts is not None else ProgramLoweringFacts()
        self._analyzed = analyzed
        self._prune_stdlib = prune_stdlib
        self._types = types
        self._signatures = signatures
        self._type_identity = type_identity
        self._expressions = expressions
        self._collections = collections
        self._declarations = declarations
        self._classes = classes
        self._functions = functions
        self._native_c = native_c
        self._native_cpp = native_cpp
        self._native_java = native_java
        self._native_objc = native_objc
        self._specializer = specializer
        self._gpu = gpu
        self._exceptions = exceptions
        self._callable_boundaries = callable_boundaries
        self._slot_adapters = slot_adapters
        self._preprocessor_prefix_end = 0
        self._span_types: dict[str, TypeExpr] = {}

    def prepare_program_facts(self) -> ProgramLoweringFacts:
        """Populate ProgramLoweringFacts (views, stdlib reachability, error definitions) without lowering declarations."""
        if self._facts.class_views is None or self._facts.method_views is None:
            self._facts.class_views = tuple(self._specializer.class_views())
            self._facts.method_views = tuple(self._specializer.method_views())
            self._facts.class_view_by_symbol = {view.symbol: view for view in self._facts.class_views}
            self._facts.method_view_by_symbol = {view.symbol: view for view in self._facts.method_views}
        class_views = self._facts.class_views
        method_views = self._facts.method_views
        if not self._facts.stdlib_reachability_computed:
            self._facts.stdlib_reachability = (
                StdlibReachability(
                    self._analyzed.program.declarations,
                    [view.declaration for view in (*class_views, *method_views)],
                    [view.owner_name for view in method_views],
                    [argument for view in (*class_views, *method_views) for argument in view.type_arguments],
                ).plan
                if self._prune_stdlib
                else None
            )
            if self._analyzed.unreached_stdlib_bodies:
                plan = self._facts.stdlib_reachability
                if plan is None or not self._analyzed.unreached_stdlib_bodies.issubset(
                    plan.unreached_bodies(self._analyzed.program.declarations)
                ):
                    raise CodegenError("Stdlib lowering selected a body that semantic analysis did not check")
            self._facts.stdlib_reachability_computed = True
        self._session.stdlib_reachability = self._facts.stdlib_reachability
        if not self._facts.error_definitions:
            self._facts.error_definitions = self._collect_program_error_definitions(class_views, method_views)
        self._source_index()
        self._configure_pack_alignments()
        if self._session.modular_headers and self._session.stdlib_reachability is not None:
            self._gpu_referenced_type_names()
        return self._facts

    def _source_index(self) -> ProgramSourceIndex:
        """Build before shard dispatch. Keep the original program order in each list."""
        if self._facts.source_index is not None:
            return self._facts.source_index
        index = ProgramSourceIndex()
        for ordinal, decl in enumerate(self._analyzed.program.declarations):
            if isinstance(decl, PreprocessorDirective):
                index.directives.append(ordinal)
                continue
            if self._groups is not None:
                index.by_group.setdefault(self._group_of_declaration(decl), []).append(ordinal)
            if isinstance(decl, VarDeclStmt):
                index.globals_by_name.setdefault(decl.name, []).append(decl)
            source = getattr(decl, "source_file", None)
            if isinstance(source, NativeHeaderSource):
                index.native_declarations.append(ordinal)
                if isinstance(decl, InterfaceDecl):
                    index.native_interfaces.add(decl.name)
                if source.language in ("c", "java"):
                    index.native_headers[source.header] = None
        if self._groups is not None or self._session.declarations_elsewhere or self._session.owned_group is not None:
            # Linkage covers all interface prototypes. Only reachable concrete
            # interfaces have dispatch bodies, published in registration order.
            reachability = self._session.stdlib_reachability
            for name, info in self._analyzed.interface_table.items():
                emits = not info.generic_params and (reachability is None or reachability.reaches_name(name))
                if emits and info.methods:
                    index.active_interfaces[name] = None
                for method in info.methods:
                    symbol = f"{name}_{method}"
                    index.dispatcher_symbols.add(symbol)
                    if emits:
                        index.dispatcher_owners.setdefault(symbol, []).append(name)
        if self._groups is not None:
            for ordinal, view in enumerate(self._facts.class_views or ()):
                index.class_indices.setdefault(self._group_of_declaration(view.declaration), []).append(ordinal)
            for ordinal, view in enumerate(self._facts.method_views or ()):
                index.method_indices.setdefault(self._group_of_declaration(view.declaration), []).append(ordinal)
        self._facts.source_index = index
        return index

    def _declarations_for_unit(self, grouped: bool, *, directives: bool = False) -> Iterator:
        declarations = self._analyzed.program.declarations
        if not grouped or self._groups is None or self._session.owned_group is None:
            yield from declarations
            return
        index = self._source_index()
        owned = index.by_group.get(self._session.owned_group, ())
        # Directives belong to every group, interleaved at their original positions.
        for ordinal in merge(owned, index.directives) if directives and index.directives else owned:
            yield declarations[ordinal]

    def _configure_pack_alignments(self) -> None:
        if self._facts.pack_alignments is None:
            self._facts.pack_alignments = self.declaration_pack_alignments(self._analyzed.program)
        self._classes.configure_pack_alignments(self._facts.pack_alignments)

    def collect_visitor_names(self) -> set[str]:
        """Compute the set of `__btrc_arc_visit_<Class>` symbols without a declarations session."""
        visitors: set[str] = set()
        for decl in self._analyzed.program.declarations:
            if isinstance(getattr(decl, "source_file", None), NativeHeaderSource):
                continue
            if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                if symbol := self._classes.visitor_for_class(decl.name):
                    visitors.add(symbol)
        return visitors

    def lower_native_sidecars(self) -> tuple[dict[str, IRModule], dict[str, IRFunctionDef]]:
        """Lower only native-binding declarations to collect ObjC/C++ sidecar units and native error definitions."""
        reachability = self._session.stdlib_reachability
        natives = self._source_index().native_declarations
        if not natives:
            return {}, {}
        self._configure_pack_alignments()
        emitted_globals: set[str] = set()
        native_adapters: set[str] = set()
        for ordinal in natives:
            decl = self._analyzed.program.declarations[ordinal]
            source = decl.source_file
            if (
                reachability is not None
                and isinstance(decl, (ClassDecl, FunctionDecl, StructDecl, RichEnumDecl, TypedefDecl, VarDeclStmt))
                and not reachability.reaches(decl)
            ):
                continue
            before = len(self._session.module.function_defs)
            if (
                isinstance(decl, VarDeclStmt)
                and (source.language in {"objective-c", "c++"} or decl.name in self._analyzed.native_owned_globals)
                and decl.name not in emitted_globals
            ):
                if decl.initializer is None:
                    self._native_objc.emit_native_global(decl)
                emitted_globals.add(decl.name)
            if isinstance(decl, ClassDecl):
                if source.invocation:
                    continue
                elif source.language == "c++":
                    self._native_cpp.emit_cxx_class(decl)
                elif source.language == "java":
                    self._native_java.emit_java_class(decl)
                elif source.resource is not None:
                    self._native_c.emit_resource_lifetime(decl)
                else:
                    self._native_objc.emit_objective_c_adapters(decl)
            if isinstance(decl, FunctionDecl) and decl.name not in native_adapters:
                self._session.module.native_external_names.add(decl.name)
                self._native_c.emit_native_adapter(decl)
                native_adapters.add(decl.name)
            for adapter in self._session.module.function_defs[before:]:
                adapter.role = "native_adapter"
        native_defs = {fn.name: fn for fn in self._session.module.function_defs}
        return dict(self._session.module.native_units), native_defs

    def _class_method_is_realtime(self, class_info, method_name: str) -> bool:
        cur = class_info
        while cur is not None:
            method = cur.methods.get(method_name)
            if method is not None:
                return bool(method.is_realtime)
            cur = self._analyzed.class_table.get(cur.parent) if cur.parent else None
        return False

    def _collect_program_error_definitions(
        self,
        class_views: Sequence[SpecializedDeclarationView[ClassDecl]],
        method_views: Sequence[SpecializedDeclarationView[MethodDecl]],
    ) -> dict[str, IRFunctionDef]:
        """Collect program-wide BTRC callable signatures for error-frame foreign-call pairing."""
        defs: dict[str, IRFunctionDef] = {}
        reachability = self._session.stdlib_reachability

        def _add(name: str, return_type: CType, params: list[IRParam], *, is_realtime: bool = False) -> None:
            if name not in defs:
                defs[name] = IRFunctionDef(
                    name=name,
                    return_type=return_type,
                    params=params,
                    body=IRBlock(stmts=[]),
                    is_realtime=is_realtime,
                )

        def _add_class(decl: ClassDecl, class_info, selected=None) -> None:
            cname = decl.name
            _add(f"{cname}_destroy", CType(text="void"), [IRParam(c_type=CType(text="void*"), name="object")])
            if "__del__" in class_info.methods:
                _add(f"{cname}___del__", CType(text="void"), [IRParam(c_type=CType(text=f"{cname}*"), name="self")])
            _add(
                f"__btrc_arc_visit_{cname}",
                CType(text="void"),
                [
                    IRParam(c_type=CType(text="void*"), name="object"),
                    IRParam(c_type=CType(text="__btrc_cycle_visit_fn"), name="visit"),
                    IRParam(c_type=CType(text="void*"), name="ctx"),
                ],
            )
            prefix = f"{cname}_"
            for proto in self._classes.class_callable_declarations(decl, class_info, selected):
                mname = proto.name[len(prefix) :] if proto.name.startswith(prefix) else ""
                is_rt = self._class_method_is_realtime(class_info, mname) if mname else False
                _add(proto.name, proto.return_type, proto.params, is_realtime=is_rt)

        for decl in self._analyzed.program.declarations:
            if isinstance(getattr(decl, "source_file", None), NativeHeaderSource):
                continue
            if reachability is not None and not isinstance(decl, StructDecl) and not reachability.reaches(decl):
                continue
            if isinstance(decl, FunctionDecl) and decl.body is not None and decl.gpu is None:
                cname = decl.name if decl.name == "main" else self._signatures.source_function_c_name(decl.name)
                _add(
                    cname,
                    CType(text=self._types.render(decl.return_type)),
                    [self._signatures.lower_source_param(p) for p in decl.params],
                    is_realtime=bool(decl.is_realtime),
                )
            elif isinstance(decl, EnumDecl) and decl.name:
                proto = TranslationUnitLowerer._enum_to_string_decl(decl.name)
                _add(proto.name, proto.return_type, proto.params)
            elif isinstance(decl, RichEnumDecl):
                for variant in decl.variants:
                    _add(
                        f"{decl.name}_{variant.name}",
                        CType(text=decl.name),
                        [self._signatures.lower_source_param(p) for p in variant.params],
                    )
                proto = TranslationUnitLowerer._enum_to_string_decl(decl.name)
                _add(proto.name, proto.return_type, proto.params)
            elif isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                class_info = self._analyzed.class_table.get(decl.name)
                if class_info is not None:
                    _add_class(decl, class_info)

        for view in class_views:
            class_info = self._analyzed.class_table.get(view.base_name)
            if class_info is None:
                continue
            with self._session.specialization(view):
                selected = self._classes.selected_callables(view.declaration, class_info, view.selected_callables)
                specialized = replace(view.declaration, name=view.symbol, generic_params=[])
                _add_class(specialized, class_info, selected)

        for view in method_views:
            with self._session.specialization(view):
                method = view.declaration
                params = []
                if method.access != "class":
                    params.append(IRParam(c_type=CType(text=f"{view.owner_symbol}*"), name="self"))
                params.extend(self._signatures.lower_source_param(p) for p in method.params)
                _add(
                    view.symbol,
                    CType(text=self._types.render(method.return_type)),
                    params,
                    is_realtime=bool(method.is_realtime),
                )

        return defs

    def lower(self, shape_selector: TupleShapeSelector | None = None):
        """Run the ordered translation-unit phase cascade."""
        # With dead-code elimination on, stdlib callables no program name reaches
        # never enter the lowerer; the IR-level elimination stays the check.
        if self._facts.class_views is None or self._facts.method_views is None:
            self._facts.class_views = tuple(self._specializer.class_views())
            self._facts.method_views = tuple(self._specializer.method_views())
            self._facts.class_view_by_symbol = {view.symbol: view for view in self._facts.class_views}
            self._facts.method_view_by_symbol = {view.symbol: view for view in self._facts.method_views}
        class_views: tuple[SpecializedDeclarationView[ClassDecl], ...] = self._facts.class_views
        method_views: tuple[SpecializedDeclarationView[MethodDecl], ...] = self._facts.method_views
        if not self._facts.stdlib_reachability_computed:
            self._facts.stdlib_reachability = (
                StdlibReachability(
                    self._analyzed.program.declarations,
                    [view.declaration for view in (*class_views, *method_views)],
                    [view.owner_name for view in method_views],
                    [argument for view in (*class_views, *method_views) for argument in view.type_arguments],
                ).plan
                if self._prune_stdlib
                else None
            )
            if self._analyzed.unreached_stdlib_bodies:
                plan = self._facts.stdlib_reachability
                if plan is None or not self._analyzed.unreached_stdlib_bodies.issubset(
                    plan.unreached_bodies(self._analyzed.program.declarations)
                ):
                    raise CodegenError("Stdlib lowering selected a body that semantic analysis did not check")
            self._facts.stdlib_reachability_computed = True
        self._session.stdlib_reachability = self._facts.stdlib_reachability
        self._configure_pack_alignments()
        # A module unit whose declarations come from the shared program
        # declarations lowers only what its own group defines, plus every
        # group's directives.
        shared = self._session.declarations_elsewhere
        modular = self._session.modular_headers
        frag_kind = self._session.fragment_kind
        frag_symbol = self._session.fragment_symbol
        if shared:
            if frag_kind == "base":
                class_views = ()
                method_views = ()
            elif frag_kind == "class":
                view = (self._facts.class_view_by_symbol or {}).get(frag_symbol)
                class_views = (view,) if view is not None and not self._foreign(view.declaration) else ()
                method_views = ()
            elif frag_kind == "method":
                view = (self._facts.method_view_by_symbol or {}).get(frag_symbol)
                class_views = ()
                method_views = (view,) if view is not None and not self._foreign(view.declaration) else ()
            else:
                owner = self._session.owned_group
                if self._groups is not None and owner is not None:
                    index = self._source_index()
                    class_views = tuple(class_views[i] for i in index.class_indices.get(owner, ()))
                    method_views = tuple(method_views[i] for i in index.method_indices.get(owner, ()))
                if self._session.shard_count > 1:
                    shard_idx = self._session.shard_index
                    shard_cnt = self._session.shard_count
                    class_views = tuple(
                        v for v in class_views if ProgramLoweringFacts.instance_shard(v.symbol, shard_cnt) == shard_idx
                    )
                    method_views = tuple(
                        v for v in method_views if ProgramLoweringFacts.instance_shard(v.symbol, shard_cnt) == shard_idx
                    )
        self._emit_includes()
        if not shared:
            self._emit_forward_decls()
            self._emit_tuple_structs(class_views, method_views, shape_selector)
        elif modular:
            if frag_kind not in ("class", "method") and self._session.shard_index == 0:
                self._emit_forward_decls()
            elif frag_kind == "class":
                for view in class_views:
                    forward = IRStructForward(name=view.symbol)
                    if forward not in self._session.module.struct_forwards:
                        self._session.module.struct_forwards.append(forward)
            self._emit_tuple_structs(class_views, method_views)
        span_forward_pos = len(self._session.module.struct_forwards)
        span_layout_pos = len(self._session.module.struct_defs)
        self._emit_fn_ptr_typedefs()
        if not shared or (modular and frag_kind not in ("class", "method") and self._session.shard_index == 0):
            self._emit_structs()
        if frag_kind not in ("class", "method"):
            self._session.module.gpu_module = self._gpu.lower_module(groups=self._groups)
        for view in class_views:
            with self._session.specialization(view):
                self._classes.declare_specialization(view)
        for view in method_views:
            with self._session.specialization(view):
                self._functions.declare_specialization(view)
        for view in class_views:
            with self._session.specialization(view), self._stamping_sources(view.declaration):
                self._classes.lower_specialization(view)
        for view in method_views:
            with self._session.specialization(view), self._stamping_sources(view.declaration):
                self._functions.lower_specialization(view)
        if frag_kind not in ("class", "method"):
            self._emit_enums()
        self._emit_declarations()
        self._functions.materialize_deferred_closure(
            self._session.deferred_specializations,
        )
        if self._session.declarations_elsewhere:
            self._emit_referenced_interfaces()
        self._emit_fn_ptr_typedefs()
        if not shared or modular:
            self._emit_span_types(span_forward_pos, span_layout_pos)
        self._types.span_helpers.emit_into(self._session.module)
        self._session.module.enum_defs = self._types.atomic_lock_free_proofs() + self._session.module.enum_defs
        self._slot_adapters.finalize()
        if self._session.owned_group is not None:
            if not self._session.declarations_elsewhere:
                self._facts.error_definitions = {
                    f.name: f for f in self._session.module.function_defs if f.name in self._session.definition_owners
                }
            self._session.module.error_definitions = frozenset(self._facts.error_definitions)
        self._exceptions.finish_error_frames(self._session.module, self._facts.error_definitions)
        if self._session.owned_group is not None:
            self._partition_module_unit()
        self._gpu.finish_module()
        self._emit_helpers()
        self._materialize_runtime_headers()
        return self._session.module

    def _partition_module_unit(self) -> None:
        """Keep this group's definitions and declare every other group's.

        A definition created while lowering a declaration has a program-wide
        name, so its owner defines it with external linkage and every other
        unit sees a prototype or an extern global. Anything created outside a
        declaration (lambdas, cleanup adapters, default helpers, interface
        dispatchers) is session-local and stays `static`.
        """
        module = self._session.module
        owners = self._session.definition_owners
        owned = self._session.owned_group
        definitions = []
        foreign: list[IRFunctionDecl] = []
        for function in module.function_defs:
            owner = owners.get(function.name)
            if owner is None:
                definitions.append(function)
                continue
            if owner == owned:
                function.is_static = False
                definitions.append(function)
                continue
            foreign.append(
                IRFunctionDecl(
                    name=function.name,
                    return_type=function.return_type,
                    params=function.params,
                    is_static=False,
                    c_linkage=function.c_linkage,
                )
            )
        declared = {declaration.name for declaration in module.function_decls}
        for declaration in module.function_decls:
            if declaration.name in owners or (
                self._session.modular_headers
                and self._session.shard_index == 0
                and self._session.fragment_kind not in ("class", "method")
                and not declaration.name.startswith(("__btrc_",))
                and declaration.name not in self._source_index().dispatcher_symbols
            ):
                declaration.is_static = False
        module.function_decls.extend(declaration for declaration in foreign if declaration.name not in declared)
        module.function_defs = definitions
        for declaration in module.global_decls:
            owner = owners.get(declaration.name)
            if owner is None or declaration.is_extern:
                continue
            declaration.is_static = False
            if owner != owned:
                declaration.is_extern = True
                declaration.c_export = False
                declaration.init = None

    def require_runtime_include(self, header: str) -> IRInclude | None:
        """Record a dependency on a hosted-libc header or runtime seam."""
        if self._session.freestanding:
            return None
        else:
            include = IRInclude(header=header)
            if include not in self._session.module.preprocessor_decls:
                self._session.module.preprocessor_decls.insert(self._preprocessor_prefix_end, include)
                self._preprocessor_prefix_end += 1
                return include
        return None

    def _materialize_runtime_headers(self) -> None:
        """Install domain-declared headers as tracked structured IR."""
        generated = [
            include
            for header in self._session.consume_runtime_headers()
            if (include := self.require_runtime_include(header)) is not None
        ]
        self._session.module.record_generated_runtime_preprocessor(generated)

    def _emit_includes(self):
        native_names = {name for name, _value in self._native_defines}
        if not self._session.freestanding:
            self._session.module.preprocessor_decls.extend(
                IRMacroDef(name=name) for name in _STANDARD_FEATURE_MACROS if name not in native_names
            )
        # Package feature macros must precede system headers, just as they do
        # in the native reader and the link plan's compiler arguments.
        for name, value in self._native_defines:
            if any(character in value for character in "\r\n\0") or value.rstrip().endswith("\\"):
                raise CodegenError(f"native define {name!r} must fit one preprocessor line")
            self._session.module.preprocessor_decls.append(IRMacroDef(name=name, replacement=value))
        if not self._session.freestanding:
            self._session.module.preprocessor_decls.extend(IRInclude(header=header) for header in _STANDARD_INCLUDES)
        self._preprocessor_prefix_end = len(self._session.module.preprocessor_decls)
        headers = self._source_index().native_headers
        self._session.module.preprocessor_decls.extend(IRInclude(header=header, is_system=False) for header in headers)

    def _gpu_referenced_type_names(self) -> frozenset[str]:
        cached = self._facts.gpu_types
        if cached is not None:
            return cached
        names: set[str] = set()
        pending: list[str] = []

        def _visit_type(t: TypeExpr | None) -> None:
            if t is None:
                return
            if t.base and t.base not in names:
                names.add(t.base)
                pending.append(t.base)
            for arg in t.generic_args:
                _visit_type(arg)

        for decl in self._analyzed.program.declarations:
            if isinstance(decl, FunctionDecl) and decl.gpu is not None:
                _visit_type(decl.return_type)
                for p in decl.params:
                    _visit_type(p.type)
        while pending:
            tname = pending.pop()
            sd = self._analyzed.struct_table.get(tname)
            if sd is not None:
                for field in sd.fields:
                    _visit_type(field.type)
            td = self._analyzed.typedef_table.get(tname)
            if td is not None:
                _visit_type(td)
        result = frozenset(names)
        self._facts.gpu_types = result
        return result

    def _emit_forward_decls(self):
        """Collect typed type and callable declarations."""
        function_decls: list[IRFunctionDecl] = []
        reachability = self._session.stdlib_reachability
        if self._session.declarations_elsewhere and self._session.shard_index != 0:
            return
        modular = self._session.modular_headers
        gpu_types = self._gpu_referenced_type_names() if (modular and reachability is not None) else frozenset()
        forwarded = {(record.name, record.is_union) for record in self._session.module.struct_forwards}
        for decl in self._declarations_for_unit(modular):
            if isinstance(getattr(decl, "source_file", None), NativeHeaderSource) and not isinstance(
                decl, InterfaceDecl
            ):
                continue
            if (
                reachability is not None
                and (modular or not isinstance(decl, StructDecl))
                and not reachability.reaches(decl)
                and not (modular and isinstance(decl, (StructDecl, EnumDecl)) and decl.name in gpu_types)
            ):
                # An unreached stdlib declaration gets no forward or prototype either.
                continue
            if isinstance(decl, EnumDecl) and decl.name:
                function_decls.append(TranslationUnitLowerer._enum_to_string_decl(decl.name))
            elif (isinstance(decl, ClassDecl) and (not decl.generic_params) and (not decl.is_aspect)) or isinstance(
                decl, StructDecl
            ):
                is_union = isinstance(decl, StructDecl) and decl.is_union
                if (decl.name, is_union) not in forwarded:
                    forwarded.add((decl.name, is_union))
                    self._session.module.struct_forwards.append(IRStructForward(name=decl.name, is_union=is_union))
                if isinstance(decl, ClassDecl) and (not decl.generic_params):
                    class_info = self._analyzed.class_table[decl.name]
                    function_decls.append(
                        IRFunctionDecl(
                            name=f"{decl.name}_destroy",
                            return_type=CType(text="void"),
                            params=[IRParam(c_type=CType(text="void*"), name="object")],
                        )
                    )
                    function_decls.extend(
                        self._classes.class_callable_declarations(
                            decl,
                            class_info,
                        )
                    )
            elif isinstance(decl, InterfaceDecl) and not decl.generic_params:
                self._session.module.struct_forwards.append(IRStructForward(name=decl.name))
                forwarded.add((decl.name, False))
            elif isinstance(decl, RichEnumDecl):
                self._session.module.struct_forwards.append(IRStructForward(name=decl.name))
                forwarded.add((decl.name, False))
                for variant in decl.variants:
                    function_decls.append(
                        IRFunctionDecl(
                            name=f"{decl.name}_{variant.name}",
                            return_type=CType(text=decl.name),
                            params=[self._signatures.lower_source_param(param) for param in variant.params],
                            is_static=True,
                        )
                    )
                function_decls.append(TranslationUnitLowerer._enum_to_string_decl(decl.name))
            elif (
                isinstance(decl, FunctionDecl) and decl.body and (not (decl.gpu is not None)) and (decl.name != "main")
            ):
                function_decls.append(
                    IRFunctionDecl(
                        name=self._signatures.source_function_c_name(decl.name),
                        return_type=CType(text=self._types.render(decl.return_type)),
                        params=[self._signatures.lower_source_param(param) for param in decl.params],
                        is_static=bool(decl.return_type.is_static) and not modular,
                    )
                )
        if not modular:
            builtin_generics = {"Atomic", "Mutex", "Span", "Thread"}
            seen = set()
            for base_name, instances in self._analyzed.generic_instances.items():
                if base_name in builtin_generics:
                    continue
                for args in instances:
                    mangled = self._type_identity.specialization_symbol(base_name, args)
                    seen.add(mangled)
            for mangled in sorted(seen):
                self._session.module.struct_forwards.append(IRStructForward(name=mangled))
        self._session.module.function_decls.extend(function_decls)

    def _emit_structs(self):
        modular = self._session.modular_headers
        reachability = self._session.stdlib_reachability
        gpu_types = self._gpu_referenced_type_names() if (modular and reachability is not None) else frozenset()
        for decl in self._declarations_for_unit(modular):
            if isinstance(decl, StructDecl) and not isinstance(decl.source_file, NativeHeaderSource):
                if (
                    modular
                    and reachability is not None
                    and not reachability.reaches(decl)
                    and decl.name not in gpu_types
                ):
                    continue
                self._classes.emit_struct_decl(
                    decl,
                )

    def _emit_enums(self):
        """Emit this group's enums; the shared unit supplies foreign declarations.

        The owning group defines `_toString` and rich-enum functions once
        with external linkage because their names are program-wide.
        """
        reachability = self._session.stdlib_reachability
        if self._session.declarations_elsewhere and self._session.shard_index != 0:
            return
        modular = self._session.modular_headers
        gpu_types = self._gpu_referenced_type_names() if (modular and reachability is not None) else frozenset()
        for decl in self._declarations_for_unit(self._session.declarations_elsewhere):
            if isinstance(decl, EnumDecl | RichEnumDecl):
                if (
                    reachability is not None
                    and not reachability.reaches(decl)
                    and not (modular and isinstance(decl, EnumDecl) and decl.name in gpu_types)
                ):
                    continue
                with self._owning(decl):
                    self._declarations.emit_enum_decl(decl)

    def _group_of_declaration(self, declaration) -> str:
        source_file = getattr(declaration, "source_file", None)
        if isinstance(source_file, NativeHeaderSource):
            module = str(source_file)
            return self._groups.group_of(module) if module else CompilationGroups.PROGRAM
        return self._groups.group_of(source_file)

    def _foreign(self, declaration) -> bool:
        """Whether module-unit lowering assigns `declaration` to another group."""
        return (
            self._groups is not None
            and self._session.owned_group is not None
            and self._group_of_declaration(declaration) != self._session.owned_group
        )

    @contextmanager
    def _owning(self, declaration) -> Iterator[None]:
        """In module-unit lowering, functions and globals appended while
        lowering `declaration` belong to its group, and a declaration another
        group owns is lowered without bodies. Elsewhere it does nothing."""
        functions = self._session.module.function_defs
        globals_ = self._session.module.global_decls
        before = len(functions)
        globals_before = len(globals_)
        owner = None
        previous_foreign = self._session.foreign_body
        if self._groups is not None and self._session.owned_group is not None:
            owner = self._group_of_declaration(declaration)
            self._session.foreign_body = owner != self._session.owned_group
        try:
            yield
        finally:
            self._session.foreign_body = previous_foreign
            if owner is not None:
                for function in functions[before:]:
                    if function.name in self._session.local_definitions:
                        continue
                    self._session.definition_owners.setdefault(function.name, owner)
                    if self._session.active_specialization is not None and self._session.unit_facts is not None:
                        self._session.unit_facts.instance_functions.add(function.name)
                for global_declaration in globals_[globals_before:]:
                    self._session.definition_owners.setdefault(global_declaration.name, owner)

    @contextmanager
    def _stamping_sources(self, declaration) -> Iterator[None]:
        """Functions appended while lowering `declaration` came from its .btrc
        module; the emitter packs translation units along those boundaries.
        In module-unit lowering they also belong to the declaration's group
        (`_owning`)."""
        functions = self._session.module.function_defs
        before = len(functions)
        try:
            with self._owning(declaration):
                yield
        finally:
            line = getattr(declaration, "line", 0)
            mapped = self._session.source_map.combined(line) if self._session.source_map and line else None
            if mapped is not None:
                for function in functions[before:]:
                    if not function.source_file:
                        function.source_file = mapped[0]

    def _emit_referenced_interfaces(self) -> None:
        """Emit the dispatchers of every interface this module unit calls."""
        index = self._source_index()
        if not index.active_interfaces:
            return
        selected: set[str] = set()
        # Adapters defer their guarded bodies until after this phase. Their
        # native interfaces must already have error frames in the program unit.
        if self._session.owned_group == CompilationGroups.PROGRAM and self._session.shard_index == 0:
            selected.update(index.native_interfaces.intersection(index.active_interfaces))
        if len(selected) < len(index.active_interfaces):
            module = self._session.module
            roots = (
                module.function_defs,
                module.global_decls,
                module.objective_c_classes,
                self._exceptions.pending_native_handler_bodies(),
            )
            for node in IRNode.walk_value(roots):
                if isinstance(node, IRCall) and isinstance(node.callee, str):
                    symbol = node.callee
                elif isinstance(node, IRFunctionRef):
                    symbol = node.name
                else:
                    continue
                if owners := index.dispatcher_owners.get(symbol):
                    selected.update(owners)
                    if len(selected) == len(index.active_interfaces):
                        break
        if not selected:
            return
        for name in index.active_interfaces:
            if name not in selected:
                continue
            if self._session.modular_headers:
                self._classes.emit_interface_dispatchers(name)
            else:
                self._classes.emit_interface(name)

    def _emit_declarations(self):
        """Emit executable and non-executable top-level declarations."""
        self._classes.reset_shard_loads(self._facts.method_shards)
        emitted_globals = set()
        native_adapters = set()
        declarations = self._analyzed.program.declarations
        reachability = self._session.stdlib_reachability
        shared = self._session.declarations_elsewhere
        if self._session.fragment_kind in ("class", "method"):
            for ordinal in self._source_index().directives:
                decl = declarations[ordinal]
                with self._stamping_sources(decl):
                    self.lower_preprocessor(decl)
            return
        owned_func_ordinal = 0
        # A module unit emits the dispatchers its own IR calls once its bodies
        # are lowered (_emit_referenced_interfaces); the tables come with the
        # shared declarations.
        if not shared:
            for name in self._analyzed.interface_table:
                if reachability is None or reachability.reaches_name(name):
                    self._classes.emit_interface(name)
        elif self._session.modular_headers and self._session.shard_index == 0:
            for decl in self._declarations_for_unit(shared):
                if isinstance(decl, InterfaceDecl) and not decl.generic_params:
                    if reachability is None or reachability.reaches_name(decl.name):
                        self._classes.emit_interface_table(decl.name)
        for decl in self._declarations_for_unit(shared, directives=True):
            # Only reachable function bodies consume shard ordinals. This is
            # the same declaration stream as btrcc's per-group lowering index.
            if (
                reachability is not None
                and (
                    isinstance(decl, (ClassDecl, FunctionDecl, StructDecl, RichEnumDecl, TypedefDecl))
                    or (
                        isinstance(decl, VarDeclStmt)
                        and isinstance(getattr(decl, "source_file", None), NativeHeaderSource)
                    )
                )
                and not reachability.reaches(decl)
            ):
                continue
            if (
                shared
                and self._session.shard_index != 0
                and not isinstance(decl, (ClassDecl, FunctionDecl, PreprocessorDirective))
            ):
                continue
            if (
                shared
                and isinstance(decl, FunctionDecl)
                and not isinstance(getattr(decl, "source_file", None), NativeHeaderSource)
            ):
                if decl.body is not None and decl.gpu is None and self._session.shard_count > 1:
                    emit_fn = (owned_func_ordinal % self._session.shard_count) == self._session.shard_index
                    owned_func_ordinal += 1
                    if not emit_fn:
                        if self._session.modular_headers and self._session.shard_index == 0:
                            with self._stamping_sources(decl):
                                self._functions.emit_function_decl(replace(decl, body=None))
                        continue
                elif self._session.shard_index != 0:
                    continue
            if (
                shared
                and self._session.shard_index != 0
                and isinstance(getattr(decl, "source_file", None), NativeHeaderSource)
            ):
                continue
            with self._stamping_sources(decl):
                if isinstance(getattr(decl, "source_file", None), NativeHeaderSource):
                    before = len(self._session.module.function_defs)
                    if (
                        isinstance(decl, VarDeclStmt)
                        and (
                            decl.source_file.language in {"objective-c", "c++"}
                            or decl.name in self._analyzed.native_owned_globals
                        )
                        and decl.name not in emitted_globals
                    ):
                        # An integer constant carries an initializer; its references
                        # fold to the value, so nothing is declared under its name.
                        if decl.initializer is None:
                            self._native_objc.emit_native_global(decl)
                        emitted_globals.add(decl.name)
                    if isinstance(decl, ClassDecl):
                        if decl.source_file.invocation:
                            continue
                        elif decl.source_file.language == "c++":
                            self._native_cpp.emit_cxx_class(decl)
                        elif decl.source_file.language == "java":
                            self._native_java.emit_java_class(decl)
                        elif decl.source_file.resource is not None:
                            self._native_c.emit_resource_lifetime(decl)
                        else:
                            self._native_objc.emit_objective_c_adapters(decl)
                    if isinstance(decl, FunctionDecl) and decl.name not in native_adapters:
                        self._session.module.native_external_names.add(decl.name)
                        self._native_c.emit_native_adapter(decl)
                        native_adapters.add(decl.name)
                    for adapter in self._session.module.function_defs[before:]:
                        adapter.role = "native_adapter"
                    continue
                if isinstance(decl, ImportDecl):
                    continue
                if isinstance(decl, ClassDecl):
                    if not decl.generic_params and not decl.is_aspect:
                        self._classes.emit_class_decl(
                            decl,
                        )
                elif isinstance(decl, FunctionDecl):
                    self._functions.emit_function_decl(
                        decl,
                    )
                elif isinstance(decl, TypedefDecl):
                    if TypeSystem.is_identity_typedef(decl, self._analyzed.struct_table, self._analyzed.enum_table):
                        continue
                    if decl.original.is_array and decl.original.array_size is not None:
                        provenance = CallableProvenance(
                            self._analyzed, self._session, self._types, self._signatures, self._expressions
                        )
                        element_type = TypeSystem.strip_outer_storage(decl.original, array=True)
                        self._session.module.typedef_defs.append(
                            IRTypedefDef(
                                target_type=CType(text=self._types.render(element_type)),
                                name=decl.alias,
                                is_volatile=self._types.volatile_qualifies_object(decl.original),
                                array_size=self._expressions.lower_array_bound(decl.original.array_size, provenance),
                            )
                        )
                    else:
                        self._session.module.typedef_defs.append(
                            IRTypedefDef(
                                target_type=CType(text=self._types.render(decl.original)),
                                name=decl.alias,
                                is_volatile=self._types.volatile_qualifies_object(decl.original),
                            )
                        )
                elif isinstance(decl, VarDeclStmt):
                    if decl.name in emitted_globals:
                        continue
                    emitted_globals.add(decl.name)
                    group = self._source_index().globals_by_name[decl.name]
                    definition = next(
                        (
                            candidate
                            for candidate in group
                            if not (candidate.type and candidate.type.is_extern and (candidate.initializer is None))
                        ),
                        None,
                    )
                    chosen = definition or group[0]
                    paired_extern = definition is not None and any(
                        candidate.type and candidate.type.is_extern for candidate in group
                    )
                    self._emit_global_var(chosen, force_external=paired_extern)
                elif isinstance(decl, PreprocessorDirective):
                    self.lower_preprocessor(decl)

    def _emit_global_var(self, decl: VarDeclStmt, *, force_external=False):
        self.emit_global_var(decl, force_external=force_external)

    def _emit_fn_ptr_typedefs(self):
        """Emit function-pointer typedefs accumulated during lowering."""
        self._session.module.function_pointer_typedefs.extend(self._types.consume_function_pointer_typedefs())

    def _emit_helpers(self):
        for definition in self._session.runtime_helpers.definitions(batch_runtime=self._session.module.batch_runtime):
            declaration = IRHelperDecl.from_runtime(definition, self._session.module.batch_runtime)
            for header in declaration.required_headers:
                self._session.require_runtime_header(header)
            self._session.module.helper_decls.append(declaration)

    def _emit_tuple_structs(
        self,
        class_views: Sequence[SpecializedDeclarationView[ClassDecl]],
        method_views: Sequence[SpecializedDeclarationView[MethodDecl]],
        shape_selector: TupleShapeSelector | None = None,
    ) -> None:
        """Declare every concrete tuple shape before specialized bodies lower."""
        if self._session.modular_headers:
            seen = self._collect_unit_tuple_types(class_views, method_views)
        else:
            seen = self._facts.tuple_types
            if seen is None:
                seen = self._facts.tuple_types = self._collect_program_tuple_types(
                    class_views, method_views, shape_selector
                )
        if not seen:
            return
        forwarded = {record.name for record in self._session.module.struct_forwards if not record.is_union}
        for mangled, arguments in seen.items():
            self._session.module.struct_defs.append(
                IRStructDef(
                    name=mangled,
                    fields=[
                        IRStructField(
                            c_type=CType(text=self._types.render(argument)),
                            name=f"_{index}",
                            is_volatile=self._types.volatile_qualifies_object(argument),
                            effective_is_volatile=self._types.effective_outer_volatile(argument),
                        )
                        for index, argument in enumerate(arguments)
                    ],
                    is_structural=True,
                )
            )
            if mangled not in forwarded:
                self._session.module.struct_forwards.append(IRStructForward(name=mangled))

    def _collect_unit_tuple_types(
        self,
        class_views: Sequence[SpecializedDeclarationView[ClassDecl]],
        method_views: Sequence[SpecializedDeclarationView[MethodDecl]],
    ) -> dict[str, list[TypeExpr]]:
        """Walk only this unit's owned declarations and active specializations for tuple/span shapes."""
        seen: dict[str, list[TypeExpr]] = {}
        reachability = self._session.stdlib_reachability
        if self._session.fragment_kind not in ("class", "method"):
            for declaration in self._declarations_for_unit(True):
                if isinstance(declaration, ClassDecl) and declaration.generic_params:
                    continue
                if reachability is not None and not reachability.reaches(declaration):
                    continue
                self._collect_declaration_tuple_types(
                    declaration,
                    seen,
                    skip_generic_methods=isinstance(declaration, ClassDecl),
                )
        for view in class_views:
            with self._session.specialization(view):
                self._collect_declaration_tuple_types(
                    view.declaration,
                    seen,
                    skip_generic_methods=True,
                )
        for view in method_views:
            with self._session.specialization(view):
                self._collect_declaration_tuple_types(
                    view.declaration,
                    seen,
                    skip_generic_methods=False,
                )
        ordered: dict[str, list[TypeExpr]] = {}
        for symbol in sorted(seen):
            self._order_tuple_shape(symbol, seen, ordered)
        return ordered

    def _collect_program_tuple_types(
        self,
        class_views: Sequence[SpecializedDeclarationView[ClassDecl]],
        method_views: Sequence[SpecializedDeclarationView[MethodDecl]],
        shape_selector: TupleShapeSelector | None = None,
    ) -> dict[str, list[TypeExpr]]:
        """Discover layout owners in parallel. Register shapes in declaration and specialization order."""
        seen: dict[str, list[TypeExpr]] = {}
        reachability = self._session.stdlib_reachability
        declarations = self._analyzed.program.declarations
        count = len(declarations) + len(class_views) + len(method_views)

        def collect(index: int, shapes: dict[str, list[TypeExpr]] | None) -> None:
            if index < len(declarations):
                declaration = declarations[index]
                if isinstance(declaration, ClassDecl) and declaration.generic_params:
                    return
                if reachability is not None and not reachability.reaches(declaration):
                    return
                self._collect_declaration_tuple_types(
                    declaration, shapes, skip_generic_methods=isinstance(declaration, ClassDecl)
                )
                return
            instance = index - len(declarations)
            is_class = instance < len(class_views)
            view = class_views[instance] if is_class else method_views[instance - len(class_views)]
            with self._session.specialization(view):
                self._collect_declaration_tuple_types(view.declaration, shapes, skip_generic_methods=is_class)

        def needs_layout(index: int) -> bool:
            try:
                collect(index, None)
            except _LayoutRequired:
                return True
            return False

        selected = shape_selector(count, needs_layout) if shape_selector is not None and count > 1 else None
        owners = range(count) if selected is None else selected
        for index in owners:
            collect(index, seen)
        ordered: dict[str, list[TypeExpr]] = {}
        for symbol in sorted(seen):
            self._order_tuple_shape(symbol, seen, ordered)
        return ordered

    def _order_tuple_shape(
        self,
        symbol: str,
        shapes: dict[str, list[TypeExpr]],
        ordered: dict[str, list[TypeExpr]],
    ) -> None:
        """Canonical roots with concrete nested dependencies before their owner.

        Discovery is complete: this view does not re-resolve types or change the
        span/atomic catalogs populated by the original collection walk.
        """
        if symbol in ordered:
            return
        pending = list(reversed(shapes[symbol]))
        while pending:
            argument = pending.pop()
            if argument.base == "Tuple" and argument.generic_args:
                dependency = self._type_identity.generic_symbol("Tuple", argument.generic_args)
                self._order_tuple_shape(dependency, shapes, ordered)
            else:
                pending.extend(reversed(argument.generic_args))
        ordered[symbol] = shapes[symbol]

    def _collect_declaration_tuple_types(
        self,
        declaration,
        seen: dict[str, list[TypeExpr]] | None,
        *,
        skip_generic_methods: bool,
    ) -> None:
        """Collect explicit and inferred types owned by one declaration view.

        A generic interface's parameters, and a generic method's own parameters
        outside its specialization, stay unbound: a shape naming one is never a
        concrete tuple, so it is not recorded.
        """
        unbound = frozenset(declaration.generic_params) if isinstance(declaration, InterfaceDecl) else frozenset()
        for type_expr, parameters in TranslationUnitLowerer._declaration_types(declaration):
            self._collect_tuple_types(type_expr, seen, unbound | parameters)
        self._collect_ast_tuple_types(
            declaration,
            seen,
            set(),
            skip_generic_methods=skip_generic_methods,
            unbound=unbound,
        )

    def _collect_ast_tuple_types(
        self,
        value,
        seen: dict[str, list[TypeExpr]] | None,
        visited: set[int],
        *,
        skip_generic_methods: bool,
        unbound: frozenset[str] = frozenset(),
    ) -> None:
        """Walk one AST-owned value without crossing into another generic view."""
        pending = [value]
        while pending:
            current = pending.pop()
            if current is None or isinstance(current, (str, bytes, int, float, bool)):
                continue
            if skip_generic_methods and isinstance(current, MethodDecl) and current.generic_params:
                continue
            identity = id(current)
            if identity in visited:
                continue
            visited.add(identity)
            if isinstance(current, TypeExpr):
                self._collect_tuple_types(current, seen, unbound)
                if current.array_size is not None:
                    pending.append(current.array_size)
            elif is_dataclass(current):
                self._collect_tuple_types(self._session.type_of(current), seen, unbound)
                pending.extend(getattr(current, field.name) for field in reversed(fields(current)))
            elif isinstance(current, dict):
                pending.extend(reversed(current.values()))
                pending.extend(reversed(current.keys()))
            elif isinstance(current, (list, tuple, set, frozenset)):
                pending.extend(reversed(tuple(current)))

    @staticmethod
    def _enum_to_string_decl(name: str) -> IRFunctionDecl:
        """Typed declaration shared by plain and rich enum stringification."""
        return IRFunctionDecl(
            name=f"{name}_toString",
            return_type=CType(text="const char*"),
            params=[IRParam(c_type=CType(text=name), name="val")],
            is_static=True,
        )

    def emit_global_var(self, declaration, *, force_external=False) -> None:
        provenance = CallableProvenance(self._analyzed, self._session, self._types, self._signatures, self._expressions)
        if declaration.initializer is not None:
            self._callable_boundaries.reject_persistent_escape(
                declaration.type,
                declaration.initializer,
                "global storage",
                provenance,
            )
        if getattr(declaration, "is_weak", False):
            self._session.module.global_decls.append(
                IRGlobalDecl(
                    c_type=CType(text="void*"),
                    name=declaration.name,
                    init=IRLiteral(text="NULL"),
                    is_static=not force_external,
                )
            )
            return
        if TranslationUnitLowerer._materialized_array(declaration):
            self._emit_array_global(declaration, force_external, provenance)
            return
        type_expr = declaration.type
        is_extern = bool(type_expr and type_expr.is_extern and (not force_external))
        exported = bool(ExportAnalyzer.symbol(declaration))
        self._session.module.global_decls.append(
            IRGlobalDecl(
                c_type=CType(text=self._types.render(type_expr) if type_expr else "int"),
                name=declaration.name,
                init=self._expressions.lower_static_initializer(
                    declaration.initializer,
                    provenance,
                )
                if declaration.initializer and (not is_extern)
                else None,
                is_static=not (is_extern or force_external or exported),
                c_export=exported,
                is_extern=is_extern,
                is_volatile=self._types.volatile_qualifies_object(type_expr),
                effective_is_volatile=self._types.effective_outer_volatile(type_expr),
            )
        )

    @staticmethod
    def _materialized_array(declaration) -> bool:
        type_expr = declaration.type
        return bool(
            type_expr
            and type_expr.is_array
            and (
                type_expr.array_size is not None
                or isinstance(declaration.initializer, (BraceInitializer, ListLiteral, StringLiteral, StringConcat))
                or type_expr.is_extern
            )
        )

    def _emit_array_global(
        self,
        declaration,
        force_external,
        provenance: CallableProvenance,
    ) -> None:
        from src.compiler.python.analyzer.types import TypeSystem

        type_expr = declaration.type
        element_type = TypeSystem.strip_outer_storage(type_expr, array=True)
        is_extern = bool(type_expr.is_extern and (not force_external))
        initializer = declaration.initializer
        init = self._expressions.lower_static_initializer(initializer, provenance) if initializer else None
        if type_expr.array_size is not None:
            array_size = self._expressions.lower_array_bound(type_expr.array_size, provenance)
        elif isinstance(initializer, (BraceInitializer, ListLiteral)):
            array_size = self._expressions.array_initializer_extent(type_expr, initializer)
        else:
            array_size = self._expressions.string_array_extent(initializer)
        self._session.module.global_decls.append(
            IRGlobalDecl(
                c_type=CType(text=self._types.render(element_type)),
                name=declaration.name,
                init=init,
                array_size=array_size,
                # Only an extern declaration without an initializer keeps an
                # empty bound; every other array has a complete type.
                is_unsized_array=array_size is None,
                is_static=not (is_extern or force_external),
                is_extern=is_extern,
                is_volatile=self._types.volatile_qualifies_object(type_expr),
                effective_is_volatile=self._types.effective_outer_volatile(type_expr),
            )
        )

    @staticmethod
    def declaration_pack_alignments(program) -> dict[int, int]:
        """Map packed class/struct declarations to their active alignment."""
        stack: list[int | None] = []
        current: int | None = None
        result: dict[int, int] = {}
        for declaration in program.declarations:
            if isinstance(declaration, PreprocessorDirective):
                text = declaration.text.strip()
                push = _PUSH.fullmatch(text)
                if push:
                    stack.append(current)
                    if push.group(1) is not None:
                        alignment = int(push.group(1))
                        if alignment not in {1, 2, 4, 8, 16}:
                            raise CodegenError(f"unsupported #pragma pack alignment {alignment}")
                        current = alignment
                    continue
                if _POP.fullmatch(text):
                    if not stack:
                        raise CodegenError("#pragma pack(pop) has no matching push")
                    current = stack.pop()
                    continue
            if current is not None and isinstance(declaration, (ClassDecl, StructDecl)):
                result[id(declaration)] = current
        if stack:
            raise CodegenError("#pragma pack(push) has no matching pop")
        return result

    @staticmethod
    def is_pack_pragma(text: str) -> bool:
        """Whether a source directive is represented by struct IR metadata."""
        stripped = text.strip()
        return bool(_PUSH.fullmatch(stripped) or _POP.fullmatch(stripped))

    def lower_preprocessor(self, declaration: PreprocessorDirective) -> None:
        """Lower one directive or reject it before C emission."""
        if _C11_TRIGRAPH.search(declaration.text):
            raise CodegenError("C11 trigraphs in preprocessor directives are unsupported")
        if "\n" in declaration.text or "\r" in declaration.text:
            raise CodegenError("multi-line preprocessor directives are unsupported")
        text = declaration.text.strip()
        if text.endswith("\\"):
            raise CodegenError("multi-line preprocessor directives are unsupported")
        if SourceConditionals.directive_whitespace(text) is not None:
            raise CodegenError("only spaces and tabs may separate tokens in a preprocessor directive (C11 6.10p5)")
        if SourceConditionals.unclosed_comment(text) is not None:
            raise CodegenError("a comment in a preprocessor directive must close on the same line")
        if self.is_pack_pragma(text):
            return
        match = _DIRECTIVE.fullmatch(text)
        if match is None:
            raise CodegenError(f"malformed preprocessor directive: {text!r}")
        directive, payload = match.groups()
        if directive == "include":
            include = self._parse_include(payload, text)
            if (
                self._session.foreign_body
                or (
                    self._session.declarations_elsewhere
                    and (self._session.shard_index > 0 or self._session.fragment_kind in ("class", "method"))
                )
            ) and include.header.endswith(".c"):
                # An imported C source defines symbols: only its importing
                # group's unit includes it, and others call its declarations.
                return
            # Includes are deduplicated at production, as in the self-hosted
            # lowerer, so a source include of a standard header is not repeated.
            if include not in self._session.module.preprocessor_decls:
                self._session.module.preprocessor_decls.append(include)
        elif directive == "define":
            self._session.module.preprocessor_decls.append(self._parse_define(payload, text))
        elif directive == "undef":
            match = _UNDEF.fullmatch(SourceMacroRules.without_comments(payload))
            if match is None:
                raise CodegenError(f"malformed #undef directive: {text}")
            self._session.module.preprocessor_decls.append(IRMacroUndef(name=match.group(1)))
        elif directive == "pragma":
            raise CodegenError(f"unsupported #pragma directive: {text}")
        else:
            raise CodegenError(f"unsupported preprocessor directive '#{directive}'")

    @staticmethod
    def _parse_include(payload: str, source: str) -> IRInclude:
        match = _INCLUDE.fullmatch(payload)
        if match is None:
            raise CodegenError(f"malformed #include directive: {source}")
        system_header, local_header = match.groups()
        header = system_header or local_header
        if not header:
            raise CodegenError(f"malformed #include directive: {source}")
        try:
            return IRInclude(header=header, is_system=system_header is not None)
        except (TypeError, ValueError) as error:
            raise CodegenError(f"malformed #include directive: {source}") from error

    @staticmethod
    def _parse_define(payload: str, source: str) -> IRMacroDef:
        match = _DEFINE_NAME.fullmatch(payload)
        if match is None:
            raise CodegenError(f"malformed #define directive: {source}")
        name, suffix = match.groups()
        if not suffix.startswith("("):
            try:
                return IRMacroDef(name=name, replacement=suffix.lstrip())
            except (TypeError, ValueError) as error:
                raise CodegenError(f"malformed #define directive: {source}") from error
        close = suffix.find(")")
        if close < 0:
            raise CodegenError(f"malformed function-like #define: {source}")
        parameter_text = suffix[1:close].strip()
        params = [] if not parameter_text else [parameter.strip() for parameter in parameter_text.split(",")]
        if any(
            (
                not _IDENTIFIER.fullmatch(parameter) and (not (parameter == "..." and index == len(params) - 1))
                for index, parameter in enumerate(params)
            )
        ):
            raise CodegenError(f"invalid function-like macro parameters: {source}")
        if len(params) != len(set(params)):
            raise CodegenError(f"duplicate function-like macro parameter: {source}")
        try:
            return IRMacroDef(name=name, params=params, replacement=suffix[close + 1 :].lstrip())
        except (TypeError, ValueError) as error:
            raise CodegenError(f"malformed #define directive: {source}") from error

    @staticmethod
    def _declaration_types(declaration):
        """Yield each signature type with the method type parameters it may name."""
        unbound: frozenset[str] = frozenset()
        if isinstance(declaration, FunctionDecl):
            yield declaration.return_type, unbound
            yield from ((parameter.type, unbound) for parameter in declaration.params)
        elif isinstance(declaration, ClassDecl) and not declaration.is_aspect:
            for member in declaration.members:
                if isinstance(member, (FieldDecl, PropertyDecl)):
                    yield member.type, unbound
                elif isinstance(member, MethodDecl):
                    parameters = frozenset(member.generic_params)
                    yield member.return_type, parameters
                    yield from ((parameter.type, parameters) for parameter in member.params)
        elif isinstance(declaration, InterfaceDecl):
            for method in declaration.methods:
                yield method.return_type, unbound
                yield from ((parameter.type, unbound) for parameter in method.params)
        elif isinstance(declaration, StructDecl):
            yield from ((field.type, unbound) for field in TypeSystem.record_fields(declaration))
        elif isinstance(declaration, RichEnumDecl):
            for variant in declaration.variants:
                yield from ((parameter.type, unbound) for parameter in variant.params)
        elif isinstance(declaration, TypedefDecl):
            yield declaration.original, unbound
        elif isinstance(declaration, VarDeclStmt) and declaration.type is not None:
            yield declaration.type, unbound

    @staticmethod
    def _names_type_parameter(type_expr: TypeExpr, parameters: frozenset[str]) -> bool:
        if type_expr.base in parameters:
            return True
        return any(
            TranslationUnitLowerer._names_type_parameter(argument, parameters) for argument in type_expr.generic_args
        )

    def _collect_tuple_types(
        self,
        type_expr,
        seen: dict[str, list[TypeExpr]] | None,
        unbound: frozenset[str] = frozenset(),
    ) -> None:
        if type_expr is None:
            return
        type_expr = self._types.resolve_active_type(type_expr)
        if type_expr is None:
            return
        if seen is None and type_expr.base in ("Tuple", "Span"):
            raise _LayoutRequired
        for argument in type_expr.generic_args:
            self._collect_tuple_types(argument, seen, unbound)
        if type_expr.base == "Span" and len(type_expr.generic_args) == 1:
            symbol = self._type_identity.generic_symbol("Span", type_expr.generic_args)
            self._span_types.setdefault(symbol, type_expr.generic_args[0])
        if (
            seen is not None
            and type_expr.base == "Tuple"
            and type_expr.generic_args
            and not (unbound and TranslationUnitLowerer._names_type_parameter(type_expr, unbound))
        ):
            seen.setdefault(
                self._type_identity.generic_symbol("Tuple", type_expr.generic_args), list(type_expr.generic_args)
            )

    def _emit_span_types(self, forward_pos: int, layout_pos: int) -> None:
        """Emit concrete borrowed-view layouts."""
        for symbol, element in self._span_types.items():
            self._types.register_span_type(symbol, element)
        self._types.emit_span_types(self._session.module, forward_pos, layout_pos)
