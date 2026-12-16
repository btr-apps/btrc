"""Module-unit compilation: one C unit per source compilation group, reused by key."""

from __future__ import annotations

import base64
import contextlib
import copy
import gc
import hashlib
import json
import os
import pickle
import signal
import sys
import threading
import time
import traceback
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import islice
from multiprocessing import Pipe
from multiprocessing.connection import Connection, wait
from typing import NoReturn, Protocol, TypedDict, TypeGuard

from ..abi.hosted import HOSTED_ABI
from ..analyzer.exports import ExportAnalyzer
from ..analyzer.ownership import OwnershipAnalyzer
from ..analyzer.program import AnalysisSession
from ..analyzer.reachability import StdlibReachability
from ..analyzer.types import TypeIdentity
from ..backend.c_emitter import CEmitter, FragmentPayload
from ..frontend.native.models import NativeHeaderSource
from ..frontend.packages import NativeLinkPlan
from ..frontend.sources import (
    CompilationGroups,
    CompilerStdlibSource,
    ResolvedSource,
    SourceDependencyGraph,
    SourceDirective,
    SourceDirectiveScanner,
    StdlibRepository,
)
from ..ir.lowering.classes import ClassLowerer
from ..ir.lowering.gpu import GpuLowerer
from ..ir.lowering.ownership import CycleMetadata, ManagedValueSemantics, OwnershipLowerer
from ..ir.lowering.session import MethodShardPlan, ModuleLoweringFacts, ProgramLoweringFacts
from ..ir.lowering.types import CodegenError
from ..ir.nodes import (
    CType,
    IRCall,
    IRCast,
    IRCompoundLiteral,
    IRCxxNew,
    IRFunctionDecl,
    IRFunctionRef,
    IRHelperDecl,
    IRInclude,
    IRMacroDef,
    IRMacroUndef,
    IRModule,
    IRNode,
    IRObjectiveCBlock,
    IRSizeof,
    IRStructField,
    IRStructForward,
    IRVar,
    IRVarDecl,
)
from ..ir.optimization.exceptions.effects import ErrorClause, ErrorEffectAnalysis, ErrorEffectSolution
from ..ir.optimization.optimizer import IROptimizer
from ..ir.verifier import IRVerifier
from ..runtime.catalog import RuntimeHelperCatalog
from ..syntax.ast.codec import AstCanonicalRenderer
from ..syntax.ast.generated import (
    AnonymousMember,
    ClassDecl,
    EnumDecl,
    FieldDecl,
    FieldDef,
    FunctionDecl,
    ImportDecl,
    InterfaceDecl,
    MethodDecl,
    PreprocessorDirective,
    RichEnumDecl,
    StructDecl,
    TypedefDecl,
    TypeExpr,
    VarDeclStmt,
)
from ..syntax.ast.interface_file import InterfaceFile, InterfaceIndex
from .results import CompilerOptions

# The unit that defines every runtime helper of a module-unit program; a
# group's unit is named for its path hash and so never takes this name.
RUNTIME_UNIT_NAME = "unit-runtime"
# The worker operations a forked worker's timing report counts, in order.
_TIMED_OPERATIONS = ("lower", "realtime", "finish")
# Words of a C type spelling that name nothing a binding header declares.
_C_TYPE_WORDS = frozenset(
    {"struct", "union", "enum", "const", "volatile", "restrict", "signed", "unsigned"}
    | {"char", "short", "int", "long", "float", "double", "void", "bool", "_Bool"}
)


class PrebuiltMiss(Exception):
    """A required stdlib unit is missing after its source bodies were elided."""

    def __init__(self, groups: frozenset[str]) -> None:
        super().__init__(groups)
        self.groups = groups


class CachedModuleArtifacts(Protocol):
    """Value-only view of one verified module artifact bundle."""

    @property
    def record(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def interface_header(self) -> str: ...

    @property
    def link_plan_fragment(self) -> str: ...


class ModuleUnitStore(Protocol):
    """Persistent per-group artifacts; the store frames keys with its toolchain."""

    def load_module_unit(self, identity: str, input_path: str | None = None) -> tuple[str, str] | None: ...

    def load_module_artifacts(self, identity: str, input_path: str | None = None) -> CachedModuleArtifacts | None: ...

    def store_module_unit(
        self,
        identity: str,
        record: str,
        text: str,
        input_path: str | None = None,
        *,
        interface_header: str = "",
        link_plan_fragment: str = "",
    ) -> None: ...


class DisabledModuleUnitStore:
    """Explicit no-reuse store: every group is lowered on every build."""

    @staticmethod
    def load_module_unit(identity: str, input_path: str | None = None) -> None:
        del identity, input_path
        return None

    @staticmethod
    def load_module_artifacts(identity: str, input_path: str | None = None) -> None:
        del identity, input_path
        return None

    @staticmethod
    def store_module_unit(
        identity: str,
        record: str,
        text: str,
        input_path: str | None = None,
        *,
        interface_header: str = "",
        link_plan_fragment: str = "",
    ) -> None:
        del identity, record, text, input_path, interface_header, link_plan_fragment


@dataclass(frozen=True)
class ModuleUnitGraph:
    """Pre-optimization references and roots used to demand generic bodies."""

    edges: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    roots: tuple[str, ...] = ()
    instances: frozenset[str] = frozenset()

    @staticmethod
    def references(value: object) -> tuple[str, ...]:
        names: set[str] = set()
        for node in IRNode.walk_value(value):
            if isinstance(node, IRCall) and isinstance(node.callee, str):
                names.add(node.callee)
            elif isinstance(node, IRFunctionRef | IRVar):
                names.add(node.name)
        return tuple(sorted(names))

    @classmethod
    def from_unit(cls, unit: IRModule, facts: ModuleLoweringFacts) -> ModuleUnitGraph:
        edges = {function.name: cls.references(function.body) for function in unit.function_defs}
        instances = {
            function.name
            for function in unit.function_defs
            if not function.is_static and function.name in facts.instance_functions
        }
        roots = {
            function.name
            for function in unit.function_defs
            if function.name in {"main", "btrc_main"} or (not function.is_static and function.name not in instances)
        }
        for declaration in unit.global_decls:
            if declaration.is_extern:
                continue
            refs = cls.references(declaration.init)
            # A checked query can be the only reference to a closed class.
            # Its descriptor points to the instance's destructor and visitor.
            if (
                not declaration.is_static
                and declaration.c_type.text == "const __btrc_arc_type"
                and not instances.isdisjoint(refs)
            ):
                edges[declaration.name] = refs
                instances.add(declaration.name)
            else:
                roots.update(refs)
        for declaration in unit.objective_c_classes:
            roots.update(cls.references(declaration))
        for declaration in unit.preprocessor_decls:
            replacement = getattr(declaration, "replacement", None)
            if isinstance(replacement, str):
                roots.update(IROptimizer.identifier_tokens(replacement))
        return cls(edges, tuple(sorted(roots)), frozenset(instances))


@dataclass(frozen=True)
class ModuleUnitRecord:
    """Everything later builds need from one group's finished unit.

    The emitted text is final. The remaining fields are the program facts the
    unit contributed or consulted, so a later build can decide whether reusing
    the text is still exact without lowering the group again.
    """

    group: str
    text: str
    kept: bool
    exports: tuple[str, ...]
    releases_cyclable: bool
    defines_entry: bool
    program_release: bool
    helpers: tuple[str, ...]
    # This unit's realtime roots, and for every function of it a realtime
    # proof has checked, the calls that proof left for the program to resolve.
    realtime_roots: tuple[str, ...]
    realtime_proofs: Mapping[str, tuple[str, ...]]
    # Every other group whose declaration bodies or source positions the unit
    # copied, with that group's source digest when it was lowered: a kernel's
    # WGSL, an inherited `__del__`, a `#line`, `__LINE__` or `__FILE__`
    # position. None of them is in the program interface.
    consulted_sources: Mapping[str, str] = field(default_factory=dict)
    graph: ModuleUnitGraph = field(default_factory=ModuleUnitGraph)
    kept_instances: frozenset[str] = frozenset()
    # Public data defined by this application unit, retained at the final link.
    declaration_roots: tuple[str, ...] = ()
    # Final ordered include lists for each specialized declaration in this record.
    declaration_digest: str = ""
    # The shared prologue selected before lowering.
    declaration_table: str = ""
    has_raise: bool = False
    effect_clauses: tuple[ErrorClause, ...] = ()
    effect_reads: Mapping[str, bool] = field(default_factory=dict)
    # Modular headers emitted by this unit/shard/fragment: (name, sha256, store_key, pure).
    headers: tuple[tuple[str, str, str, bool], ...] = ()
    # Upstream pure package headers included by this unit's `.c` prologue.
    pkg_headers: tuple[str, ...] = ()
    # Whether this unit's `.c` prologue includes `unit-program.h`.
    uses_program_header: bool = False
    # Only present when neither the implementation nor its headers mention
    # a program symbol. Directives and native provider inputs remain bound.
    independent_table: str = ""

    @staticmethod
    def _name(value: str) -> str:
        if not value or any(char in value for char in "\t\n\0"):
            raise ValueError("unrepresentable module record field")
        return value

    @staticmethod
    def _number(value: str) -> int:
        if not value.isascii() or not value.isdecimal() or (len(value) > 1 and value[0] == "0"):
            raise ValueError("malformed module record number")
        number = int(value)
        if number > 2147483647:
            raise ValueError("module record number overflow")
        return number

    def to_text(self) -> str:
        """Encode the shared metadata; generated C travels separately."""
        try:
            lines = [
                "btrc-module-unit-record\t8",
                "group\t" + self._name(self.group),
            ]
            flags = (self.kept, self.releases_cyclable, self.defines_entry, self.program_release, self.has_raise)
            lines.append("flags\t" + "\t".join("1" if flag else "0" for flag in flags))
            for name, values in (
                ("exports", self.exports),
                ("helpers", self.helpers),
                ("realtime-roots", self.realtime_roots),
                ("kept-instances", sorted(self.kept_instances)),
                ("graph-roots", self.graph.roots),
                ("graph-instances", sorted(self.graph.instances)),
            ):
                lines.append("\t".join((name, *(self._name(value) for value in values))))
            sections = (
                ("realtime-proofs", self.realtime_proofs),
                ("graph-edges", self.graph.edges),
                ("consulted-sources", self.consulted_sources),
            )
            rows = sorted({clause.row() for clause in self.effect_clauses})
            for row in rows:
                ErrorClause.from_row(row)
            lines.extend((f"@effect-clauses\t{len(rows)}", *rows))
            reads = {atom: "1" if value else "0" for atom, value in self.effect_reads.items()}
            if any(atom == "1" or not ErrorClause.valid_atom(atom) for atom in reads):
                return ""
            sections = (("effect-reads", reads), *sections)
            for section, entries in sections:
                lines.append(f"@{section}\t{len(entries)}")
                for name, value in sorted(entries.items()):
                    self._name(name)
                    if isinstance(value, str):
                        self._name(value)
                        row = name + "\t" + value
                    else:
                        values = sorted(value) if section == "realtime-proofs" else value
                        row = "\t".join((name, *(self._name(item) for item in values)))
                    lines.append(row)
            lines.append("\t".join(("declaration-roots", *(self._name(name) for name in self.declaration_roots))))
            lines.append("declaration-digest\t" + self.declaration_digest)
            lines.append("declaration-table\t" + self.declaration_table)
            if self.independent_table:
                lines.append("independent-table\t" + self.independent_table)
            if self.headers or self.pkg_headers or self.uses_program_header:
                lines.append(f"@headers\t{len(self.headers)}")
                for hname, hdigest, hkey, hpure in self.headers:
                    lines.append(
                        "\t".join((self._name(hname), self._name(hdigest), self._name(hkey), "1" if hpure else "0"))
                    )
                lines.append("\t".join(("pkg-headers", *(self._name(h) for h in self.pkg_headers))))
                lines.append("program-header\t" + ("1" if self.uses_program_header else "0"))
            return "\n".join(lines)
        except ValueError:
            # A valid compile with an unrepresentable path simply forgoes reuse.
            return ""

    @classmethod
    def from_text(cls, metadata: str, text: str, group: str) -> ModuleUnitRecord | None:
        """Decode the common record, rejecting ambiguous or incomplete facts."""
        try:
            if "\0" in metadata or "\0" in text:
                return None
            cls._name(group)
            lines = metadata.split("\n")
            if len(lines) < 9 or lines[0] != "btrc-module-unit-record\t8" or lines[1] != "group\t" + group:
                return None
            flags = lines[2].split("\t")
            if len(flags) != 6 or flags[0] != "flags" or any(flag not in ("0", "1") for flag in flags[1:]):
                return None
            lists = []
            for line, name in zip(
                lines[3:9],
                ("exports", "helpers", "realtime-roots", "kept-instances", "graph-roots", "graph-instances"),
                strict=True,
            ):
                label, *values = line.split("\t")
                if label != name:
                    return None
                lists.append(tuple(cls._name(value) for value in values))
            cursor = 9
            sections = []
            label, count_text = lines[cursor].split("\t")
            count = cls._number(count_text)
            cursor += 1
            if label != "@effect-clauses" or count > len(lines) - cursor:
                return None
            rows = lines[cursor : cursor + count]
            if rows != sorted(set(rows)):
                return None
            clauses = tuple(map(ErrorClause.from_row, rows))
            cursor += count
            effect_sections = ("effect-reads",)
            for name in (*effect_sections, "realtime-proofs", "graph-edges", "consulted-sources"):
                label, count = lines[cursor].split("\t")
                count = cls._number(count)
                cursor += 1
                if label != "@" + name or count > len(lines) - cursor:
                    return None
                entries = {}
                for line in lines[cursor : cursor + count]:
                    key, *values = line.split("\t")
                    cls._name(key)
                    if key in entries:
                        return None
                    if name == "effect-reads":
                        if key == "1" or not ErrorClause.valid_atom(key) or values not in (["0"], ["1"]):
                            return None
                        entries[key] = values == ["1"]
                        continue
                    if name == "consulted-sources":
                        if len(values) != 1:
                            return None
                        value = cls._name(values[0])
                        entries[key] = value
                    else:
                        entries[key] = tuple(cls._name(value) for value in values)
                sections.append(entries)
                cursor += count
            if cursor + 3 > len(lines):
                return None
            label, *declaration_roots = lines[cursor].split("\t")
            digest_label, declaration_digest = lines[cursor + 1].split("\t")
            table_label, declaration_table = lines[cursor + 2].split("\t")
            cursor += 3
            if (
                label != "declaration-roots"
                or digest_label != "declaration-digest"
                or table_label != "declaration-table"
            ):
                return None
            declaration_roots = tuple(cls._name(name) for name in declaration_roots)
            if len(set(declaration_roots)) != len(declaration_roots):
                return None
            independent_table = ""
            if cursor < len(lines) and lines[cursor].startswith("independent-table\t"):
                independent_table = lines[cursor].split("\t", 1)[1]
                if not independent_table or not declaration_table:
                    return None
                cursor += 1
            if any(
                digest and (len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest))
                for digest in (declaration_digest, declaration_table, independent_table)
            ):
                return None
            headers_list: list[tuple[str, str, str, bool]] = []
            pkg_headers: tuple[str, ...] = ()
            uses_program_header = False
            if cursor < len(lines):
                h_label, h_count_text = lines[cursor].split("\t")
                h_count = cls._number(h_count_text)
                cursor += 1
                if h_label != "@headers" or h_count + 2 != len(lines) - cursor:
                    return None
                for hline in lines[cursor : cursor + h_count]:
                    parts = hline.split("\t")
                    if len(parts) != 4 or parts[3] not in ("0", "1"):
                        return None
                    hname = cls._name(parts[0])
                    hdigest = cls._name(parts[1])
                    hkey = cls._name(parts[2])
                    if len(hdigest) != 64 or any(c not in "0123456789abcdef" for c in hdigest):
                        return None
                    headers_list.append((hname, hdigest, hkey, parts[3] == "1"))
                cursor += h_count
                pkg_label, *pkg_vals = lines[cursor].split("\t")
                prog_label, prog_flag = lines[cursor + 1].split("\t")
                if pkg_label != "pkg-headers" or prog_label != "program-header" or prog_flag not in ("0", "1"):
                    return None
                pkg_headers = tuple(cls._name(v) for v in pkg_vals)
                uses_program_header = prog_flag == "1"
            exports, helpers, roots, kept, graph_roots, instances = lists
            reads, proofs, edges, sources = sections
            instance_set, kept_set = frozenset(instances), frozenset(kept)
            if (
                len(instance_set) != len(instances)
                or len(kept_set) != len(kept)
                or not instance_set <= edges.keys()
                or not kept_set <= instance_set
            ):
                return None
            return cls(
                group=group,
                text=text,
                kept=flags[1] == "1",
                exports=exports,
                releases_cyclable=flags[2] == "1",
                defines_entry=flags[3] == "1",
                program_release=flags[4] == "1",
                has_raise=flags[5] == "1",
                effect_clauses=clauses,
                effect_reads=reads,
                helpers=helpers,
                realtime_roots=roots,
                realtime_proofs=proofs,
                consulted_sources=sources,
                graph=ModuleUnitGraph(edges, graph_roots, instance_set),
                kept_instances=kept_set,
                declaration_roots=declaration_roots,
                declaration_digest=declaration_digest,
                declaration_table=declaration_table,
                independent_table=independent_table,
                headers=tuple(headers_list),
                pkg_headers=pkg_headers,
                uses_program_header=uses_program_header,
            )
        except ValueError, IndexError, RecursionError:
            return None


@dataclass
class ModularGenUnitRow:
    """Compact per-unit summary captured at the end of a module-unit compile for M2 incremental reuse."""

    state_name: str
    base_group: str
    unit_name: str
    unit_key: str
    text_digest: str
    kept: bool
    scoped_program_identity: str
    shard_program_digest: str = ""
    has_raise: bool = False
    clauses_digest: str = ""
    releases_cyclable: bool = False
    defines_entry: bool = False
    realtime_digest: str = ""
    instance_refs: tuple[str, ...] = ()
    helpers: tuple[str, ...] = ()
    consulted_sources: tuple[str, ...] = ()
    headers: tuple[tuple[str, str, str, bool], ...] = ()
    pkg_headers: tuple[str, ...] = ()
    uses_program_header: bool = False
    module_roots: tuple[str, ...] = ()


@dataclass
class ModularUnitSnapshot:
    """Whole-program lowering snapshot exported by ModuleUnitCompiler.compile() for M2/M4 generation persistence."""

    shared_preprocessor: tuple = ()
    unit_preprocessor: tuple = ()
    global_error_atoms: tuple[str, ...] = ()
    owned_entries: dict[str, tuple[str, ...]] = field(default_factory=dict)
    program_releases_cyclable: bool = False
    releases_cyclable_count: int = 0
    kept_instances: tuple[str, ...] = ()
    type_argument_groups: dict[str, dict[str, str]] = field(default_factory=dict)
    helper_counts: dict[str, int] = field(default_factory=dict)
    group_shards: dict[str, int] = field(default_factory=dict)
    shard_flags: tuple[str, str, str] = ("0", "0", "")
    cycle_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    native_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    reach_rows: dict[str, tuple[str, ...]] = field(default_factory=dict)
    interface_digests: dict[str, str] = field(default_factory=dict)
    native_digests: dict[str, str] = field(default_factory=dict)
    unowned_natives_digest: str = ""
    others_digest: str = ""
    unstored_unit_texts: dict[str, str] = field(default_factory=dict)
    program_native_headers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unit_rows: tuple[ModularGenUnitRow, ...] = ()
    runtime_unit_text: str = ""
    program_declaration_table: str = ""
    runtime_header_text: str = ""
    program_header_text: str = ""
    program_header_symbols: tuple[str, ...] = ()
    program_header_structs: tuple[str, ...] = ()
    package_headers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    group_packages: dict[str, str] = field(default_factory=dict)
    header_texts: dict[str, str] = field(default_factory=dict)
    program_module_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModuleUnitBuild:
    """The finished units of one module-unit compile and how they were made."""

    program: IRModule | None
    primary: str
    units: tuple[str, ...]
    unit_names: tuple[str, ...]
    lowered: tuple[str, ...]
    reused: tuple[str, ...]
    # Under profiling, each forked worker's timing report, in worker order;
    # empty when the owner was the only worker.
    worker_profiles: tuple[str, ...] = ()
    generation_snapshot: ModularUnitSnapshot | None = None
    header_names: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    module_roots: tuple[str, ...] = ()


@dataclass
class StdlibArchivePartition:
    """Partition state for module-unit compilations linked against a prebuilt stdlib archive."""

    header_name: str
    digest: str
    types: frozenset[str]
    functions: frozenset[str]
    function_declarations: frozenset[str]
    globals: frozenset[str]
    archive_helpers: frozenset[str]
    macros: frozenset[tuple[str, tuple[str, ...] | None, str]]
    effect_clauses: tuple[ErrorClause, ...]

    @staticmethod
    def require_compatible(manifest: dict) -> None:
        """Validate the safety and exception contract before using archive records."""
        if manifest.get("safe_btrc") is not True:
            raise CodegenError("precompiled archive lacks safe btrc metadata; rebuild it for this compilation")
        if manifest.get("error_return") is not True:
            raise CodegenError("precompiled archive uses a different exception ABI; rebuild it for this compilation")

    @classmethod
    def from_manifest(cls, manifest: dict, header_name: str) -> StdlibArchivePartition:
        cls.require_compatible(manifest)
        macros = frozenset(
            (
                record["name"],
                None if record.get("params") is None else tuple(record["params"]),
                record["replacement"],
            )
            for record in manifest.get("macros", ())
        )
        clauses = tuple(ErrorClause.from_row(row) for row in manifest.get("effect_clauses", ()))
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
        return cls(
            header_name=header_name,
            digest=digest,
            types=frozenset(manifest.get("types", ())),
            functions=frozenset(manifest.get("functions", ())),
            function_declarations=frozenset(manifest.get("function_declarations", ())),
            globals=frozenset(manifest.get("global_decl_names", ())),
            archive_helpers=frozenset(manifest.get("helpers", ())) | frozenset(manifest.get("shared_helpers", ())),
            macros=macros,
            effect_clauses=clauses,
        )

    def owns_function(self, name: str) -> bool:
        return name in self.functions

    @staticmethod
    def _macro_key(declaration: IRMacroDef) -> tuple[str, tuple[str, ...] | None, str]:
        return (
            declaration.name,
            None if declaration.params is None else tuple(declaration.params),
            declaration.replacement,
        )

    @staticmethod
    def prune_unused_static_globals(module: IRModule, globals_list: list) -> list:
        referenced: set[str] = set()
        for definition in module.function_defs:
            referenced.update(ModuleUnitGraph.references(definition.body))
        for declaration in module.objective_c_classes:
            referenced.update(ModuleUnitGraph.references(declaration))
        for helper in module.helper_decls:
            referenced.update(IROptimizer.identifier_tokens(helper.c_source))
        for declaration in module.preprocessor_decls:
            replacement = getattr(declaration, "replacement", None)
            if isinstance(replacement, str):
                referenced.update(IROptimizer.identifier_tokens(replacement))
        static_by_name: dict[str, list] = {}
        for entry in globals_list:
            if entry.is_static and not entry.is_extern:
                static_by_name.setdefault(entry.name, []).append(entry)
            else:
                referenced.update(ModuleUnitGraph.references(entry.init))
                referenced.update(ModuleUnitGraph.references(entry.array_size))
        if not static_by_name:
            return globals_list
        pending = list(referenced)
        expanded: set[str] = set()
        while pending:
            name = pending.pop()
            if name in expanded or name not in static_by_name:
                continue
            expanded.add(name)
            for entry in static_by_name[name]:
                for next_name in (
                    *ModuleUnitGraph.references(entry.init),
                    *ModuleUnitGraph.references(entry.array_size),
                ):
                    if next_name not in referenced:
                        referenced.add(next_name)
                        pending.append(next_name)
        return [entry for entry in globals_list if not entry.is_static or entry.is_extern or entry.name in referenced]

    def partition(self, module: IRModule, *, include_index: int | None = None) -> int:
        for ref, entry in module.archive_entry_refs or ():
            if entry in self.functions:
                ref.name = entry
        module.enum_defs = [
            entry
            for entry in module.enum_defs
            if (entry.name not in self.types)
            and not (entry.name is None and entry.values and all(value.name in self.types for value in entry.values))
        ]
        module.typedef_defs = [entry for entry in module.typedef_defs if entry.name not in self.types]
        module.tagged_union_defs = [entry for entry in module.tagged_union_defs if entry.name not in self.types]
        module.struct_defs = [entry for entry in module.struct_defs if entry.name not in self.types]
        original_function_count = len(module.function_defs)
        module.function_defs = [entry for entry in module.function_defs if entry.name not in self.functions]
        module.struct_forwards = [entry for entry in module.struct_forwards if entry.name not in self.types]
        module.function_pointer_typedefs = [
            entry for entry in module.function_pointer_typedefs if entry.name not in self.types
        ]
        drop_named = self.types | self.functions
        module.function_decls = [
            entry
            for entry in module.function_decls
            if entry.name not in drop_named and entry.name not in self.function_declarations
        ]
        global_decls = [entry for entry in module.global_decls if entry.name not in self.globals]
        if len(module.function_defs) < original_function_count and global_decls:
            global_decls = self.prune_unused_static_globals(module, global_decls)
        module.global_decls = global_decls
        module.helper_decls = [helper for helper in module.helper_decls if helper.name not in self.archive_helpers]
        kept = [
            declaration
            for declaration in module.preprocessor_decls
            if not (
                isinstance(declaration, IRInclude)
                and not declaration.is_system
                and declaration.header == self.header_name
            )
            and not (isinstance(declaration, IRMacroDef) and self._macro_key(declaration) in self.macros)
        ]
        archive_include = IRInclude(header=self.header_name, is_system=False)
        if include_index is not None:
            insert_at = min(include_index, len(kept))
        else:
            insert_at = next(
                (idx for idx, decl in enumerate(kept) if isinstance(decl, IRInclude)),
                len(kept),
            )
        kept.insert(insert_at, archive_include)
        module.preprocessor_decls = kept
        return insert_at + 1


_FRAGMENT_RECORD_PREFIX = "btrc-fragment-record\t1\n"
# Session-numbered unit-local prefixes renamed per fragment before emission so
# fragments assembled into the same shard can never collide.
_LOCAL_FN_PREFIXES = (
    "__btrc_arc_slot_access_",
    "__btrc_mutex_value_access_",
    "__btrc_store_",
    "__btrc_lambda_",
    "__btrc_realtime_context_",
    "__btrc_spawn_wrapper_",
    "__btrc_spawn_env_dispose_",
    "__btrc_spawn_capture_release_",
)
_LOCAL_STRUCT_PREFIXES = ("__btrc_lambda_", "__btrc_spawn_env_")
_LOCAL_GLOBAL_PREFIXES = ("__btrc_fb_",)


class FragmentLocalQualifier:
    """Rename session-numbered unit-local helpers, structs, and hoisted globals per fragment."""

    @staticmethod
    def _qualify_name(name: str, prefixes: tuple[str, ...], tag: str) -> str | None:
        for prefix in prefixes:
            if name.startswith(prefix):
                return f"{prefix}i_{tag}_{name[len(prefix) :]}"
        return None

    @staticmethod
    def _replace_c_identifiers(text: str, mapping: Mapping[str, str]) -> str:
        if not mapping or not text:
            return text
        length = len(text)
        index = 0
        out: list[str] = []
        changed = False
        while index < length:
            ch = text[index]
            if ch.isalpha() or ch == "_":
                start = index
                index += 1
                while index < length and (text[index].isalnum() or text[index] == "_"):
                    index += 1
                token = text[start:index]
                replacement = mapping.get(token)
                if replacement is not None:
                    out.append(replacement)
                    changed = True
                else:
                    out.append(token)
            else:
                start = index
                index += 1
                while index < length and not (text[index].isalpha() or text[index] == "_"):
                    index += 1
                out.append(text[start:index])
        return "".join(out) if changed else text

    @classmethod
    def qualify(cls, unit: IRModule, tag: str) -> None:
        """Rename session-numbered unit-local helpers, structs, and hoisted globals
        in ``unit`` with fragment ``tag`` so assembled fragments never collide."""
        fn_map: dict[str, str] = {}
        struct_map: dict[str, str] = {}
        global_map: dict[str, str] = {}
        for fn in unit.function_defs:
            if fn.is_static:
                renamed = cls._qualify_name(fn.name, _LOCAL_FN_PREFIXES, tag)
                if renamed is not None:
                    fn_map[fn.name] = renamed
        for decl in unit.function_decls:
            if decl.is_static and decl.name not in fn_map:
                renamed = cls._qualify_name(decl.name, _LOCAL_FN_PREFIXES, tag)
                if renamed is not None:
                    fn_map[decl.name] = renamed
        for fwd in unit.struct_forwards:
            renamed = cls._qualify_name(fwd.name, _LOCAL_STRUCT_PREFIXES, tag)
            if renamed is not None:
                struct_map[fwd.name] = renamed
        for sd in unit.struct_defs:
            renamed = cls._qualify_name(sd.name, _LOCAL_STRUCT_PREFIXES, tag)
            if renamed is not None:
                struct_map[sd.name] = renamed
        for gdecl in unit.global_decls:
            if gdecl.is_static and not gdecl.is_extern:
                renamed = cls._qualify_name(gdecl.name, _LOCAL_GLOBAL_PREFIXES, tag)
                if renamed is not None:
                    global_map[gdecl.name] = renamed
        if not fn_map and not struct_map and not global_map:
            return
        var_map = {**fn_map, **global_map}

        def rewrite_ctype(ct: CType) -> CType:
            if not struct_map:
                return ct
            updated = cls._replace_c_identifiers(ct.text, struct_map)
            return CType(text=updated) if updated != ct.text else ct

        def rewrite_tree(root: object) -> None:
            if root is None:
                return
            for node in IRNode.walk_value(root):
                if isinstance(node, IRCall):
                    if isinstance(node.callee, str) and node.callee in fn_map:
                        node.callee = fn_map[node.callee]
                elif isinstance(node, IRFunctionRef):
                    if node.name in fn_map:
                        node.name = fn_map[node.name]
                elif isinstance(node, IRVar):
                    if node.name in var_map:
                        node.name = var_map[node.name]
                elif struct_map:
                    if isinstance(node, IRCast):
                        node.target_type = rewrite_ctype(node.target_type)
                    elif isinstance(node, IRCompoundLiteral):
                        node.c_type = rewrite_ctype(node.c_type)
                    elif isinstance(node, IRSizeof) and isinstance(node.operand, CType):
                        node.operand = rewrite_ctype(node.operand)
                    elif isinstance(node, IRVarDecl):
                        node.c_type = rewrite_ctype(node.c_type)
                    elif isinstance(node, IRCxxNew):
                        node.value_type = cls._replace_c_identifiers(node.value_type, struct_map)
                    elif isinstance(node, IRObjectiveCBlock):
                        node.return_type = rewrite_ctype(node.return_type)
                        for param in node.params:
                            param.c_type = rewrite_ctype(param.c_type)

        def rewrite_field(fld: IRStructField) -> None:
            if struct_map:
                fld.c_type = rewrite_ctype(fld.c_type)
            rewrite_tree(fld.array_size)
            for sub in fld.record_fields or ():
                rewrite_field(sub)

        for fwd in unit.struct_forwards:
            if fwd.name in struct_map:
                fwd.name = struct_map[fwd.name]
        for sd in unit.struct_defs:
            if sd.name in struct_map:
                sd.name = struct_map[sd.name]
            for fld in sd.fields:
                rewrite_field(fld)
        if struct_map:
            for fp in unit.function_pointer_typedefs:
                fp.return_type = rewrite_ctype(fp.return_type)
                fp.param_types = [rewrite_ctype(pt) for pt in fp.param_types]
            for td in unit.typedef_defs:
                td.target_type = rewrite_ctype(td.target_type)
                rewrite_tree(td.array_size)
            for tu in unit.tagged_union_defs:
                tu.tag_type = rewrite_ctype(tu.tag_type)
                for variant in tu.variants:
                    for fld in variant.fields:
                        rewrite_field(fld)
        for ed in unit.enum_defs:
            for val in ed.values:
                rewrite_tree(val.value)
        for decl in unit.function_decls:
            if decl.name in fn_map:
                decl.name = fn_map[decl.name]
            if struct_map:
                decl.return_type = rewrite_ctype(decl.return_type)
                for param in decl.params:
                    param.c_type = rewrite_ctype(param.c_type)
        for gdecl in unit.global_decls:
            if gdecl.name in global_map:
                gdecl.name = global_map[gdecl.name]
            if struct_map:
                gdecl.c_type = rewrite_ctype(gdecl.c_type)
            rewrite_tree(gdecl.init)
            rewrite_tree(gdecl.array_size)
        for fn in unit.function_defs:
            if fn.name in fn_map:
                fn.name = fn_map[fn.name]
            if struct_map:
                fn.return_type = rewrite_ctype(fn.return_type)
                for param in fn.params:
                    param.c_type = rewrite_ctype(param.c_type)
            rewrite_tree(fn.body)
        for oc in unit.objective_c_classes:
            for fld in oc.fields:
                rewrite_field(fld)
            for method in oc.methods:
                if struct_map:
                    method.return_type = rewrite_ctype(method.return_type)
                    for param in method.params:
                        param.c_type = rewrite_ctype(param.c_type)
                rewrite_tree(method.body)


@dataclass
class _GroupState:
    """One group, shard, or template fragment during a module-unit compile.

    A stale unit lives in the worker that lowered it; the owner keeps what the
    worker reported.
    """

    name: str
    key: str
    scoped_identity: str = ""
    base_group: str = ""
    shard_index: int = 0
    shard_count: int = 1
    # Keep the serial diagnostic priority separate from the worker schedule.
    lines: int = 0
    work: int = 0
    template: ClassDecl | MethodDecl | None = None
    error_group: str = ""
    is_fragment: bool = False
    fragment_kind: str = ""
    fragment_symbol: str = ""
    fragment_tag: str = ""
    has_fragments: bool = False
    expanded: bool = False
    fragments: list[_GroupState] = field(default_factory=list)
    payload: FragmentPayload | None = None
    record: ModuleUnitRecord | None = None
    effect_clauses: tuple[ErrorClause, ...] = ()
    has_raise: bool = False
    mentions: frozenset[str] = frozenset()
    stale: bool = False
    worker: int = -1
    exports: tuple[str, ...] = ()
    releases_cyclable: bool = False
    realtime_roots: tuple[str, ...] = ()
    realtime_safe: frozenset[str] = frozenset()
    realtime_reached: frozenset[str] = frozenset()
    realtime_proofs: dict[str, list[str]] = field(default_factory=dict)
    graph: ModuleUnitGraph = field(default_factory=ModuleUnitGraph)
    kept_instances: frozenset[str] = frozenset()
    has_header: bool = False
    header_pure: bool = False


@dataclass(frozen=True)
class WorkerUsage:
    """What one worker process used over its whole life, as its reaper saw it:
    CPU time in microseconds and peak resident memory in KiB, whatever unit
    the host reports it in."""

    user_micros: int
    system_micros: int
    max_resident_kibibytes: int

    @classmethod
    def of(cls, used) -> WorkerUsage:
        """A reaped child's usage. macOS reports peak resident memory in
        bytes, linux in KiB."""
        resident = used.ru_maxrss // 1024 if sys.platform == "darwin" else used.ru_maxrss
        return cls(int(used.ru_utime * 1_000_000), int(used.ru_stime * 1_000_000), resident)


class InlineModuleUnitWorkers:
    """The owner as the only worker: each request is answered as it is sent.

    It runs the same schedule as forked workers where none can be started.
    """

    def __init__(self, handler: Callable[[dict], dict]) -> None:
        self._handler = handler
        self._answers: list[dict] = []

    @property
    def size(self) -> int:
        return 1

    def send(self, worker: int, request: dict) -> None:
        self._answers.append(self._handler(request))

    def await_reply(self) -> tuple[int, dict]:
        return 0, self._answers.pop(0)

    def poll_reply(self) -> tuple[int, dict] | None:
        return self.await_reply() if self._answers else None

    def close(self) -> None:
        self._answers.clear()

    def terminate(self) -> None:
        self._answers.clear()


class ForkedModuleUnitWorkers:
    """Worker processes forked from the owner once analysis is complete.

    Each worker starts with the owner's analyzed program and shared
    declarations, copy-on-write, and keeps the units it lowers. Requests go
    only to idle workers and every reply is read whole, so the pipes cannot
    block either side. An exception a request raises in a worker, such as a
    lowering diagnostic, is raised again in the owner; a worker that exits
    fails the compile after every worker has been terminated and reaped.
    """

    def __init__(self, workers: list[tuple[int, Connection]]) -> None:
        self._workers = workers
        self._busy = [False] * len(workers)
        # Each reaped worker's own usage, by worker index, where wait4 reports it.
        self._usage: dict[int, WorkerUsage] = {}

    @staticmethod
    def suggested_count() -> int:
        """One worker per online CPU, at most four, as btrcc's pools suggest:
        past four, measured compiles gained little and each worker adds its
        own memory."""
        try:
            online = os.sysconf("SC_NPROCESSORS_ONLN")
        except AttributeError, ValueError, OSError:
            online = os.cpu_count() or 1
        return max(1, min(online, 4))

    @staticmethod
    def other_threads_running() -> bool:
        """Whether a thread besides the caller runs in this process: one
        /proc/self/task entry per thread where the host has it, else the
        threads the interpreter started."""
        try:
            return len(os.listdir("/proc/self/task")) > 1
        except OSError:
            return threading.active_count() > 1

    @classmethod
    def start(cls, count: int, handler: Callable[[dict], dict]) -> ForkedModuleUnitWorkers | None:
        """Fork `count` workers running `handler`, or None where none can start.

        Forking is safe only from a single-threaded owner: a lock another
        thread held at the fork would stay held forever in the worker.
        """
        if count < 2 or not hasattr(os, "fork") or cls.other_threads_running():
            return None
        # Collection would otherwise touch, and so copy, every shared page.
        gc.freeze()
        sys.stdout.flush()
        sys.stderr.flush()
        workers: list[tuple[int, Connection]] = []
        for _ in range(count):
            owner, worker = Pipe()
            try:
                pid = os.fork()
            except OSError:
                owner.close()
                worker.close()
                cls(workers).terminate()
                return None
            if pid == 0:
                owner.close()
                # Earlier workers' owner ends: holding them open would keep
                # those workers from ever seeing their end of input.
                for _pid, earlier in workers:
                    earlier.close()
                cls._serve(worker, handler)
            worker.close()
            workers.append((pid, owner))
        return cls(workers)

    @staticmethod
    def _serve(connection: Connection, handler: Callable[[dict], dict]) -> NoReturn:
        status = 0
        try:
            while True:
                try:
                    request = connection.recv()
                except EOFError:
                    break
                try:
                    reply = ("reply", handler(request))
                except Exception as error:  # relayed to the owner, which raises it
                    reply = ("raised", error)
                try:
                    connection.send(reply)
                except pickle.PicklingError, TypeError, AttributeError:
                    connection.send(("raised", CodegenError(str(reply[1]))))
        except BrokenPipeError, ConnectionResetError, KeyboardInterrupt:
            # The owner is gone or the compile was interrupted: nothing to report.
            status = 130
        except BaseException:  # a worker never returns into the owner's code
            traceback.print_exc()
            status = 70
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(status)

    @property
    def size(self) -> int:
        return len(self._workers)

    def send(self, worker: int, request: dict) -> None:
        self._busy[worker] = True
        try:
            self._workers[worker][1].send(request)
        except OSError as error:
            self.terminate()
            raise CodegenError(f"module-unit worker failed: {error}") from error

    def await_reply(self) -> tuple[int, dict]:
        reply = self._receive(timeout=None)
        assert reply is not None
        return reply

    def poll_reply(self) -> tuple[int, dict] | None:
        return self._receive(timeout=0)

    def _receive(self, timeout: int | None) -> tuple[int, dict] | None:
        busy = {self._workers[index][1]: index for index, active in enumerate(self._busy) if active}
        ready = wait(list(busy), timeout)
        if not ready:
            return None
        index = busy[ready[0]]
        try:
            kind, payload = self._workers[index][1].recv()
        except EOFError, OSError:
            reason = self._exit_reason(index)
            self.terminate()
            raise CodegenError(f"module-unit worker failed: {reason}") from None
        self._busy[index] = False
        if kind == "raised":
            self.terminate()
            raise payload
        return index, payload

    def _reap(self, index: int) -> int:
        """Wait for worker `index` to exit and return its wait status.

        wait4 also reports what that worker alone used; where the host has no
        wait4 the worker is reaped without it.
        """
        pid = self._workers[index][0]
        if not hasattr(os, "wait4"):
            return os.waitpid(pid, 0)[1]
        _pid, status, used = os.wait4(pid, 0)
        self._usage[index] = WorkerUsage.of(used)
        return status

    def usage(self, worker: int) -> WorkerUsage | None:
        """What `worker` used, once close or terminate has reaped it."""
        return self._usage.get(worker)

    def _exit_reason(self, index: int) -> str:
        try:
            status = self._reap(index)
        except ChildProcessError:
            return "worker exited"
        self._workers[index] = (-1, self._workers[index][1])
        if os.WIFSIGNALED(status):
            return f"worker killed by signal {os.WTERMSIG(status)}"
        return f"worker exited with status {os.waitstatus_to_exitcode(status)}"

    def close(self) -> None:
        """Let every worker finish and reap it; an abnormal exit fails the compile."""
        failures = []
        for _pid, connection in self._workers:
            connection.close()
        for index, (pid, _connection) in enumerate(self._workers):
            if pid < 0:
                continue
            status = self._reap(index)
            if status != 0:
                failures.append(os.waitstatus_to_exitcode(status))
        self._workers = []
        if failures:
            raise CodegenError(f"module-unit worker failed: exit status {failures[0]}")

    def terminate(self) -> None:
        """Kill every worker and reap it."""
        for pid, _connection in self._workers:
            if pid > 0:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        for index, (pid, connection) in enumerate(self._workers):
            connection.close()
            if pid > 0:
                with contextlib.suppress(ChildProcessError):
                    self._reap(index)
        self._workers = []


class ForkedSourceScans:
    """Reuse one bounded pool for the sibling sets of a single import walk."""

    def __init__(self, jobs: int, profile: dict[str, float] | None) -> None:
        self.jobs = jobs
        self.profile = profile
        self.workers: ForkedModuleUnitWorkers | None = None

    def scan(
        self,
        scanner: SourceDirectiveScanner,
        stdlib: StdlibRepository,
        inputs: list[tuple[str, str | None]],
    ) -> list[tuple[list[SourceDirective], set[str]]] | None:
        def handle(request: dict) -> dict:
            text, cache_input = request["input"]
            try:
                return {"facts": (scanner.scan(text, cache_input=cache_input), stdlib.defined_names(text))}
            except Exception:
                # Replay in the owner so diagnostics follow the import walk.
                return {"facts": None}

        count = min(self.jobs, len(inputs))
        if count < 2:
            return None
        if self.workers is None:
            self.workers = ForkedModuleUnitWorkers.start(count, handle)
            if self.workers is None:
                self.jobs = 1
                return None
            if self.profile is not None:
                self.profile[f"resolve-source-workers={self.workers.size}"] = 0.0
        workers = self.workers
        try:
            requests = ((-1, {"op": "source", "input": item}) for item in inputs)
            answers = [
                reply["facts"]
                for _, reply in ModuleUnitCompiler._exchange(workers, requests, window=2 * workers.size)
            ]
            return None if any(answer is None for answer in answers) else answers
        except Exception:
            workers.terminate()
            self.workers = None
            self.jobs = 1
            return None
        except BaseException:
            workers.terminate()
            self.workers = None
            raise

    def finish(self) -> None:
        if self.workers is not None:
            self.workers.close()
            self.workers = None


class ForkedVerificationChecks:
    """Verify read-only semantic facts in the current compiler job budget."""

    def __init__(self, jobs: int, profile: dict[str, float] | None) -> None:
        self.jobs = jobs
        self.profile = profile

    def run(
        self,
        checks: Sequence[Callable[[], str | None]],
        session: AnalysisSession,
        *,
        phase: str = "semantic-check",
        results: list[str] | None = None,
    ) -> bool:
        if self.jobs < 2 or len(checks) < 2 or session.errors:
            return False

        def handle(request: dict) -> dict:
            before = len(session.diagnostics)
            try:
                value = checks[request["index"]]()
            except Exception:
                return {"ok": False}
            ok = len(session.diagnostics) == before
            return {"ok": ok, "value": value} if results is not None else {"ok": ok}

        workers = ForkedModuleUnitWorkers.start(min(self.jobs, len(checks)), handle)
        if workers is None:
            return False
        try:
            if self.profile is not None:
                self.profile[f"{phase}-workers={workers.size}"] = 0.0
            requests = ((-1, {"op": "verify", "index": index}) for index in range(len(checks)))
            pending: list[str] = []
            # Keep raw replies bounded behind a slow early check. The owner
            # still publishes semantic results only after every worker exits.
            for _, reply in ModuleUnitCompiler._exchange(workers, requests, window=2 * workers.size):
                if not reply.get("ok") or (results is not None and not isinstance(reply.get("value"), str)):
                    # Recreate diagnostics on the owner with the original
                    # source objects and exactly the serial failure order.
                    workers.terminate()
                    return False
                if results is not None:
                    pending.append(reply["value"])
            workers.close()
            if results is not None:
                results.extend(pending)
            return True
        except CodegenError:
            # A broken pipe cannot invalidate a proof made by the owner.
            workers.terminate()
            return False
        except BaseException:
            workers.terminate()
            raise


class ForkedFunctionMap:
    """Run a read-only per-function analysis on forked worker processes.

    The workers are forked from the owner as the program stands, copy-on-write,
    as the module-unit workers are. Worker ``k`` of ``n`` answers functions
    ``k, k + n, k + 2n, ...`` and sends the answers back; they are returned in
    function order, so the result is the same for every worker count. A
    failed or incomplete batch is discarded. The owner then runs the pass
    in function order so a faster worker cannot choose the diagnostic.
    With fewer than two workers' worth of functions, or where no worker can
    be forked, the analysis runs in this process.
    """

    # Below this many functions per worker, a fork costs more than it saves.
    MINIMUM_FUNCTIONS_PER_WORKER = 64

    def __init__(self, jobs: int, profile: dict[str, float] | None = None) -> None:
        self.jobs = jobs
        self.profile = profile

    def __call__(self, functions: Sequence[object], analyze: Callable[[object], object]) -> list[object]:
        def batch(request: dict) -> dict:
            return {"answers": [analyze(functions[index]) for index in request["indices"]]}

        count = min(self.jobs, len(functions) // self.MINIMUM_FUNCTIONS_PER_WORKER)
        workers = ForkedModuleUnitWorkers.start(count, batch) if count > 1 else None
        if workers is None:
            return [analyze(function) for function in functions]
        if self.profile is not None:
            self.profile[f"opt-function-workers={workers.size}"] = 0.0
        answers: list[object] = [None] * len(functions)
        try:
            for worker in range(count):
                workers.send(worker, {"indices": range(worker, len(functions), count)})
            for _ in range(count):
                worker, reply = workers.await_reply()
                answers[worker::count] = reply["answers"]
            workers.close()
        except Exception:
            workers.terminate()
            return [analyze(function) for function in functions]
        except BaseException:
            workers.terminate()
            raise
        return answers


class _LineRuns:
    """A contiguous run maps to its other coordinate space by a fixed offset."""

    def __init__(self):
        self.ends: list[int] = []
        self.offsets: list[int] = []

    @property
    def count(self) -> int:
        return self.ends[-1] if self.ends else 0

    def append(self, count: int, offset: int) -> None:
        if self.offsets and self.offsets[-1] == offset:
            self.ends[-1] += count
        else:
            self.ends.append(self.count + count)
            self.offsets.append(offset)

    def resolve(self, line: int) -> int:
        return line + self.offsets[bisect_left(self.ends, line)]


class GroupLineNumbers:
    """Map merged lines to and from one-based ordinals, retaining only run boundaries."""

    def __init__(
        self,
        source: ResolvedSource,
        groups: CompilationGroups,
        *,
        on_run: Callable[[str, int, int], None] | None = None,
    ):
        self._relative = _LineRuns()
        self._merged: dict[str, _LineRuns] = {}
        positions = source.source_positions
        start = 0
        for end in range(1, len(positions) + 1):
            path = positions[start][0]
            if end < len(positions) and positions[end][0] == path:
                continue
            if on_run is not None:
                on_run(path, start, end)
            group = groups.group_of(path)
            if group not in self._merged:
                self._merged[group] = _LineRuns()
            inverse = self._merged[group]
            offset = inverse.count - start
            self._relative.append(end - start, offset)
            inverse.append(end - start, -offset)
            start = end

    def relative(self, line: int) -> int:
        if not 0 < line <= self._relative.count:
            raise ValueError("interface file: line outside resolved source")
        return self._relative.resolve(line)

    def merged(self, group: str) -> Callable[[int], int]:
        lines = self._merged.get(group)

        def resolve(ordinal: int) -> int:
            if lines is None or not 0 < ordinal <= lines.count:
                raise ValueError("interface file: line outside group")
            return lines.resolve(ordinal)

        return resolve


class ModuleGroupClosures(Mapping[str, frozenset[str]]):
    """Resolve a transitive import row only when a group needs it."""

    def __init__(self, outgoing: Mapping[str, set[str]]):
        self._outgoing = outgoing
        self._rows: dict[str, frozenset[str]] = {}
        self._header_imports: dict[str, tuple[str, ...]] | None = None

    def __iter__(self) -> Iterator[str]:
        return iter(self._outgoing)

    def __len__(self) -> int:
        return len(self._outgoing)

    def __contains__(self, name: object) -> bool:
        return name in self._outgoing

    @property
    def resolved_count(self) -> int:
        return len(self._rows)

    def __getitem__(self, name: str) -> frozenset[str]:
        if name not in self._rows:
            reached, pending = {name}, [name]
            while pending:
                for target in self._outgoing[pending.pop()]:
                    if target not in reached:
                        reached.add(target)
                        pending.append(target)
            self._rows[name] = frozenset(reached)
        return self._rows[name]

    def materialize(self) -> dict[str, frozenset[str]]:
        for name in self._outgoing:
            self.get(name)
        return self._rows

    def header_imports(self, rank: Mapping[str, int]) -> dict[str, tuple[str, ...]]:
        """Scoped header indexes share the direct imports of this resolution."""
        if self._header_imports is None:
            self._header_imports = {
                name: tuple(sorted(targets - {name}, key=rank.__getitem__)) for name, targets in self._outgoing.items()
            }
        return self._header_imports


@dataclass(frozen=True, slots=True)
class ModuleSourceInputs:
    """One resolution's group identities, source keys and import closures."""

    groups: CompilationGroups
    digests: dict[str, str]
    line_counts: dict[str, int]
    reached: Mapping[str, frozenset[str]]
    line_numbers: GroupLineNumbers | None = None

    @staticmethod
    def reachability(outgoing: Mapping[str, set[str]]) -> dict[str, frozenset[str]]:
        return ModuleGroupClosures(outgoing).materialize()


class ProgramInterface:
    """Digest the declaration-level facts every group's lowering may read.

    Callable bodies are elided unless they belong to a generic template, whose
    instances other groups lower. What lowering reads from a foreign body is
    kept instead: whether it exists and which parameters its leading
    statements consume. Source positions are not part of the interface.
    """

    HEADER = "btrc-module-interface-v1\n"
    MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
    MAX_SNAPSHOT_GROUPS = 16384
    INDEX_INPUT = "group-interface-input-v1"

    def header(self, declarations: Iterable[object]) -> str:
        renderer = AstCanonicalRenderer.interface_renderer(self.callable_body)
        return self.HEADER + "".join(
            ModuleUnitCompiler._fact_row([renderer.render(declaration)]) for declaration in declarations
        )

    @classmethod
    def header_digest(cls, header: str) -> str | None:
        if not header.startswith(cls.HEADER) or "\0" in header:
            return None
        content = header[len(cls.HEADER) :].encode("utf-8")
        offset = 0
        digest = hashlib.sha256()
        try:
            while offset < len(content):
                colon = content.index(b":", offset)
                raw = content[offset:colon]
                if not raw or raw.startswith(b"0") or not raw.isdigit():
                    return None
                size = int(raw)
                offset = colon + 1
                if size > len(content) - offset:
                    return None
                declaration = content[offset : offset + size]
                declaration.decode("utf-8")
                digest.update(hashlib.sha256(declaration).hexdigest().encode("ascii"))
                offset += size
        except ValueError, UnicodeError:
            return None
        return digest.hexdigest()

    def digest(
        self,
        declarations: Iterable[object],
        *,
        class_digests: Mapping[int, str] | None = None,
        header: list[str] | None = None,
    ) -> str:
        """Hash fresh rows while rendering. Only persisted headers need framing validation."""
        renderer = AstCanonicalRenderer.interface_renderer(self.callable_body)
        digest = hashlib.sha256()
        for declaration in declarations:
            value = class_digests.get(id(declaration)) if class_digests and header is None else None
            if value is None:
                text = renderer.render(declaration)
                data = text.encode("utf-8")
                value = hashlib.sha256(data).hexdigest()
                if header is not None:
                    header.append(f"{len(data)}:{text}")
            digest.update(value.encode("ascii"))
        return digest.hexdigest()

    def group_header(self, group: str) -> str:
        return self.group_headers.get("group:" + group, self.HEADER)

    @staticmethod
    def callable_body(node: object) -> str:
        consumed = (
            sorted(OwnershipAnalyzer.owned_transfer_param_indices(node))
            if isinstance(node, (FunctionDecl, MethodDecl))
            else []
        )
        return "defined consumed=" + ",".join(str(index) for index in consumed)

    @staticmethod
    def context(options: CompilerOptions, target: str) -> str:
        flags = [
            "true" if value else "false"
            for value in (options.strict_imports, options.include_stdlib, options.stdlib_strict, options.unsafe)
        ]
        return (
            f"validation-record-v17;target={target};strict={flags[0]};stdlib={flags[1]}"
            f";stdlib-strict={flags[2]};unsafe={flags[3]}"
        )

    @staticmethod
    def cache_key(context: str, group: str, source: str) -> str:
        digest = hashlib.sha256(b"validation-interface-v3\n")
        for value in (context, group, source):
            ModuleUnitCompiler._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def native_group_key(context: str, owner: str, inputs: str, shape: str) -> str:
        """The record key of one owner group's native interface digest."""
        digest = hashlib.sha256(b"validation-native-group-v1\n")
        for value in (context, owner, inputs, shape):
            ModuleUnitCompiler._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def compose_natives(by_group: Mapping[str, str], unowned: str) -> str:
        """Combine the native digests of the owner groups in scope with the unowned ones."""
        digest = hashlib.sha256(b"btrc-scoped-natives-v1\n")
        for name, value in [*sorted(by_group.items()), ("<unowned>", unowned)]:
            ModuleUnitCompiler._append_key_field(digest, name)
            ModuleUnitCompiler._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def native_owner(declaration: object, groups: CompilationGroups) -> str:
        """The group of the module whose binding imported a native declaration, or ""."""
        source_file = getattr(declaration, "source_file", None)
        # A native stamp is its binding module's path; as a plain string it
        # resolves to that module's group rather than the program unit.
        module = str(source_file) if isinstance(source_file, str) else ""
        return groups.group_of(module) if module else CompilationGroups.PROGRAM

    @staticmethod
    def compose(groups: Mapping[str, str], natives: str, others: str) -> str:
        digest = hashlib.sha256(b"btrc-program-interface-v1\n")
        for name, value in [*sorted(groups.items()), ("<native>", natives), ("<other>", others)]:
            ModuleUnitCompiler._append_key_field(digest, name)
            ModuleUnitCompiler._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def _cached_digest(payload: tuple[str, str] | None, kind: str) -> str | None:
        if payload is None or payload[0] != kind:
            return None
        digest = payload[1]
        return digest if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) else None

    @classmethod
    def store_binary(cls, store: ModuleUnitStore, kind: str, group: str, data: bytes, input_path: str | None) -> str:
        """Store an immutable group file shared by generations with identical contents."""
        digest = hashlib.sha256(data).hexdigest()
        key = cls.cache_key(kind, group, digest)
        text = base64.b64encode(data).decode("ascii")
        if store.load_module_unit(key, input_path) != (kind, text):
            store.store_module_unit(key, kind, text, input_path)
        return digest

    @classmethod
    def load_binary(
        cls, store: ModuleUnitStore, kind: str, group: str, digest: str, remaining: int, input_path: str | None
    ) -> bytes:
        payload = store.load_module_unit(cls.cache_key(kind, group, digest), input_path)
        if payload is None or payload[0] != kind or len(payload[1]) > 4 * ((remaining + 2) // 3):
            raise ValueError("missing or oversized group file")
        data = base64.b64decode(payload[1], validate=True)
        if len(data) > remaining or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("invalid group file")
        if base64.b64encode(data).decode("ascii") != payload[1]:
            raise ValueError("noncanonical group file")
        return data

    @staticmethod
    def input_receipt(key: str, digest: str) -> str:
        """Bind a group file to this input, even if another valid cache entry is substituted."""
        return digest + hashlib.sha256((key + digest).encode("ascii")).hexdigest()

    @classmethod
    def cached_input(cls, store: ModuleUnitStore, key: str, kind: str, input_path: str | None) -> str | None:
        receipt = store.load_module_unit(key, input_path)
        if receipt is None or receipt[0] != kind or len(receipt[1]) != 128:
            return None
        digest = receipt[1][:64]
        return digest if receipt[1] == cls.input_receipt(key, digest) else None

    def _capture_index(
        self,
        store: ModuleUnitStore,
        input_path: str | None,
        group: str,
        key: str,
        declarations: list[object],
        numbers: GroupLineNumbers,
    ) -> None:
        """Only the interface is reusable here. Analysis still computes fresh body facts."""
        if self.remaining < 0:
            return
        try:
            digest = self.cached_input(store, key, self.INDEX_INPUT, input_path)
            if digest is not None:
                data = self.load_binary(store, "group-interface-file-v1", group, digest, self.remaining, input_path)
                InterfaceIndex(data)
                self.remaining -= len(data)
                self.interface_hashes[group] = digest
                return
        except ValueError, OSError:
            pass
        try:
            data = InterfaceFile.write(declarations, self.callable_body, line_map=numbers.relative)
        except ValueError:
            # An unresolved position cannot be represented by a group-relative line.
            self.remaining = -1
            return
        self.remaining -= len(data)
        if self.remaining >= 0:
            self.pending_indexes[group] = key, data

    def store_indexes(self, store: ModuleUnitStore, input_path: str | None) -> None:
        """Write the immutable files before the generation that refers to them."""
        for group, (_key, data) in self.pending_indexes.items():
            self.interface_hashes[group] = self.store_binary(store, "group-interface-file-v1", group, data, input_path)

    def publish_inputs(self, store: ModuleUnitStore, input_path: str | None) -> None:
        """Publish input records only after the generation receipt is verified."""
        for group, (key, _data) in self.pending_indexes.items():
            digest = self.interface_hashes[group]
            store.store_module_unit(key, self.INDEX_INPUT, self.input_receipt(key, digest), input_path)

    def _prepare_inputs(
        self,
        candidates: Mapping[str, str],
        natives: Mapping[str, list[object]],
        jobs: int,
        profile: dict[str, float] | None,
    ) -> Iterator[tuple[str, str | None, tuple[str, ...]]]:
        """Validate source-matched headers and hash merged native classes on the same budget."""
        # The task namespace is disjoint from group: and <stdlib>. Return
        # class hashes in declaration order, never object identities over IPC.
        tasks = (*candidates, *("native:" + owner for owner in natives))

        def prepare(task: str) -> tuple[str, str | None, tuple[str, ...]]:
            if task in candidates:
                return task, self.header_digest(candidates[task]), ()
            renderer = AstCanonicalRenderer.interface_renderer(self.callable_body)
            shape = hashlib.sha256()
            classes = []
            for declaration in natives[task.removeprefix("native:")]:
                row = f"{type(declaration).__name__}:{getattr(declaration, 'name', '')}\n"
                shape.update(row.encode("utf-8", errors="surrogatepass"))
                if isinstance(declaration, ClassDecl):
                    # Sibling bindings can change merged methods independently
                    # of this owner's inputs. Keep the single-row digest in the
                    # shape and reuse its inner hash in the full owner digest.
                    value = hashlib.sha256(renderer.render(declaration).encode("utf-8")).hexdigest()
                    classes.append(value)
                    shape.update((hashlib.sha256(value.encode("ascii")).hexdigest() + "\n").encode("ascii"))
            return task, shape.hexdigest(), tuple(classes)

        yield from self.render_groups(tasks, prepare, jobs, profile, "group-input")

    def _render_missing(
        self,
        missing: Mapping[str, list[object]],
        jobs: int,
        encode_files: bool,
        profile: dict[str, float] | None,
    ) -> Iterator[tuple[str, str, str, str]]:
        """Render only cache misses. The owner publishes each group in declaration order."""
        if not missing:
            return

        def render(group: str) -> tuple[str, str, str, str]:
            items = missing[group]
            rows = [self.HEADER]
            digest = self.digest(items, header=rows)
            encoded = ""
            if encode_files:
                encoded = base64.b64encode(InterfaceFile.write(items, self.callable_body)).decode("ascii")
            return group, "".join(rows), digest, encoded

        yield from self.render_groups(tuple(missing), render, jobs, profile, "group-interface")

    @staticmethod
    def render_groups[Result](
        groups: Sequence[str],
        render: Callable[[str], Result],
        jobs: int,
        profile: dict[str, float] | None,
        phase: str,
    ) -> Generator[Result]:
        """Render independent group facts, retiring in the caller's publication order."""

        def handle(request: dict) -> dict:
            try:
                return {"interface": render(request["group"])}
            except Exception as error:
                return {"ordered_failure": error}

        count = min(jobs, len(groups))
        workers = ForkedModuleUnitWorkers.start(count, handle) if count > 1 else None
        if workers is None:
            for group in groups:
                yield render(group)
            return
        try:
            if profile is not None:
                profile[f"{phase}-workers={workers.size}"] = 0.0
            requests = ((-1, {"op": "interface", "group": name}) for name in groups)
            for _, reply in ModuleUnitCompiler._exchange(workers, requests, window=2 * workers.size):
                yield reply["interface"]
            workers.close()
        except BaseException:
            workers.terminate()
            raise

    def capture(
        self,
        declarations: Iterable[object],
        source: ResolvedSource,
        options: CompilerOptions,
        *,
        inline_stdlib_declarations: Iterable[object] = (),
        store: ModuleUnitStore | None = None,
        input_path: str | None = None,
        capture_files: bool = False,
        profile: dict[str, float] | None = None,
        inputs: ModuleSourceInputs | None = None,
    ) -> str:
        """Snapshot pre-analysis interfaces, reusing only source-matched groups."""
        store = store if options.use_cache and store is not None else DisabledModuleUnitStore()
        if inputs is None:
            groups = source.graph.compilation_groups(source.root_source_path)
            digests, counts = ModuleUnitCompiler._group_sources(source, groups)
            inputs = ModuleSourceInputs(groups, digests, counts, self.dependencies(source, groups))
        self.inputs = inputs
        groups = inputs.groups
        sources = {"group:" + group: digest for group, digest in inputs.digests.items() if group}
        if source.stdlib_source:
            sources["<stdlib>"] = hashlib.sha256(
                (source.stdlib_source + source.qualified_names).encode("utf-8")
            ).hexdigest()
        context = self.context(options, source.native_plan.target.label)
        keys = {group: self.cache_key(context, group, digest) for group, digest in sources.items()}
        self.interface_hashes: dict[str, str] = {}
        self.pending_indexes: dict[str, tuple[str, bytes]] = {}
        self.summary_inputs: dict[str, tuple[str, frozenset[str]]] = {}
        self.remaining = self.MAX_SNAPSHOT_BYTES
        capture_files = (
            capture_files
            and options.use_cache
            and options.summaries_dir is not None
            and len(groups.names()) < self.MAX_SNAPSHOT_GROUPS
        )
        candidates = {}
        for group, key in keys.items():
            payload = store.load_module_unit(key, input_path)
            if payload is not None and payload[0] == "validation-interface-v3":
                candidates[group] = payload[1]
        # Partition once in program order. Keep group members available until
        # the worker has ruled out a malformed source-matched record.
        owners = {id(declaration): self.native_owner(declaration, groups) for declaration in source.native_declarations}
        inline_ids = {id(declaration) for declaration in inline_stdlib_declarations}
        buckets: dict[str, list[object]] = {}
        owned_natives: dict[str, list[object]] = {}
        unowned_natives = []
        others = []
        for declaration in declarations:
            owner = owners.get(id(declaration))
            if owner is not None:
                if not owner:
                    unowned_natives.append(declaration)
                else:
                    owned_natives.setdefault(owner, []).append(declaration)
                continue
            group = groups.group_of(getattr(declaration, "source_file", None))
            group = "<stdlib>" if id(declaration) in inline_ids else "group:" + group if group else ""
            if group not in sources:
                others.append(declaration)
            else:
                buckets.setdefault(group, []).append(declaration)
        cached = {}
        headers = {}
        native_keys = {}
        group_natives: dict[str, str] = {}
        class_digests: dict[int, str] = {}
        cache_natives = source.native_cache_identity and not isinstance(store, DisabledModuleUnitStore)
        prepared = self._prepare_inputs(candidates, owned_natives if cache_natives else {}, options.module_jobs, profile)
        with contextlib.closing(prepared) as inputs_ready:
            for task, value, hashes in inputs_ready:
                if task in candidates:
                    if value is not None:
                        cached[task] = value
                        headers[task] = candidates[task]
                    continue
                owner = task.removeprefix("native:")
                assert value is not None and source.native_cache_identity
                key = self.native_group_key(context, owner, source.native_cache_identity, value)
                native_keys[owner] = key
                found = self._cached_digest(store.load_module_unit(key, input_path), "validation-native-group-v1")
                if found is not None:
                    group_natives[owner] = found
                elif hashes:
                    classes = (id(d) for d in owned_natives[owner] if isinstance(d, ClassDecl))
                    class_digests.update(zip(classes, hashes, strict=True))
        missing = {group: items for group, items in buckets.items() if group not in cached}
        encode_files = options.summaries_dir is None and not isinstance(store, DisabledModuleUnitStore)
        with contextlib.closing(self._render_missing(missing, options.module_jobs, encode_files, profile)) as results:
            for group, header, digest, encoded in results:
                cached[group] = digest
                headers[group] = header
                if encode_files:
                    store.store_module_unit(keys[group], "validation-interface-v3", header, input_path)
                    store.store_module_unit(
                        self.cache_key(context, "bti:" + group, sources[group]),
                        "interface-file-v1",
                        encoded,
                        input_path,
                    )
        for owner, items in owned_natives.items():
            if owner in group_natives:
                continue
            group_natives[owner] = self.digest(items, class_digests=class_digests)
            if owner in native_keys:
                store.store_module_unit(
                    native_keys[owner], "validation-native-group-v1", group_natives[owner], input_path
                )
        self.group_digests = cached
        self.group_headers = headers
        self.group_natives = group_natives
        self.unowned_natives_digest = self.digest(unowned_natives)
        self.others_digest = self.digest(others)
        if capture_files:
            numbers = inputs.line_numbers or GroupLineNumbers(source, groups)
            for group, items in buckets.items():
                deps = inputs.reached[group[6:]] if group.startswith("group:") else frozenset()
                index_input = sources[group] + self.scoped_digest(deps)
                key = self.cache_key(self.INDEX_INPUT + ":" + context, group, index_input)
                if group.startswith("group:"):
                    self.summary_inputs[group[6:]] = key, deps
                self._capture_index(store, input_path, group, key, items, numbers)
        return self.compose(
            cached, self.compose_natives(group_natives, self.unowned_natives_digest), self.others_digest
        )

    def dependencies(self, source: ResolvedSource, groups: CompilationGroups) -> dict[str, frozenset[str]]:
        """Each group's transitive imports; include cycles already form one group."""
        return ModuleSourceInputs.reachability(source.graph.group_imports(groups))

    @classmethod
    def scoped_interface(
        cls,
        dependencies: Iterable[str],
        interface_digests: Mapping[str, str],
        native_digests: Mapping[str, str],
        unowned_natives_digest: str,
        others_digest: str,
        *,
        contracts: Mapping[str, str] | None = None,
    ) -> str:
        """Compose just the declarations visible to a group's import closure."""
        selected = {}
        natives = {}
        if "<stdlib>" in interface_digests:
            selected["<stdlib>"] = interface_digests["<stdlib>"]
        for owner in dependencies:
            name = "group:" + owner
            if name in interface_digests:
                selected[name] = contracts[owner] if contracts and owner in contracts else interface_digests[name]
            if owner in native_digests:
                natives[owner] = native_digests[owner]
        return cls.compose(selected, cls.compose_natives(natives, unowned_natives_digest), others_digest)

    def scoped_digest(self, dependencies: frozenset[str]) -> str:
        return self.scoped_interface(
            dependencies, self.group_digests, self.group_natives, self.unowned_natives_digest, self.others_digest
        )


_STANDARD_FEATURE_MACROS = ("_DEFAULT_SOURCE", "_DARWIN_C_SOURCE")
_STANDARD_INCLUDE_LIST = (
    "stdio.h",
    "stdlib.h",
    "string.h",
    "stdbool.h",
    "stdint.h",
    "ctype.h",
    "math.h",
    "assert.h",
    "limits.h",
)
_STANDARD_INCLUDE_SET = frozenset(_STANDARD_INCLUDE_LIST)


class ModularHeaderIndex:
    """Program-wide modular header layout, symbol index, and prologue builder (Stage M4).

    Publishes prefix-independent per-group (``unit-*.h``), per-instance (``inst-*.h``),
    runtime (``unit-runtime.h``), program (``unit-program.h``), and upstream
    pure package aggregate (``pkg-*.h``) headers.
    """

    RUNTIME_HEADER = "unit-runtime.h"
    PROGRAM_HEADER = "unit-program.h"
    HEADER_BLOB_KIND = "unit-header-v1"

    @staticmethod
    def _referenced(root: object) -> set[str]:
        names: set[str] = set()
        for node in IRNode.walk_value(root):
            if isinstance(node, CType):
                names.update(IROptimizer.identifier_tokens(node.text))
            elif isinstance(node, IRVar):
                names.add(node.name)
            elif isinstance(node, IRCall) and isinstance(node.callee, str):
                names.add(node.callee)
            elif isinstance(node, IRFunctionRef):
                names.add(node.name)
        return names

    @staticmethod
    def _preprocessor_key(declaration: IRInclude | IRMacroDef | IRMacroUndef) -> str:
        """A directive's kind, system flag, header, name and replacement as key fields."""
        if isinstance(declaration, IRInclude):
            fields = ("1", "1" if declaration.is_system else "0", declaration.header, "", "")
        elif isinstance(declaration, IRMacroDef):
            fields = ("2", "1", "", declaration.name, declaration.replacement)
        else:
            fields = ("3", "1", "", declaration.name, "")
        return ModuleUnitCompiler._fact_row(fields)

    def __init__(
        self,
        analyzed,
        source: ResolvedSource,
        groups: CompilationGroups,
        facts: ProgramLoweringFacts,
        dependencies: Mapping[str, frozenset[str]],
        native_defines: Sequence[tuple[str, str]],
        *,
        freestanding: bool,
        stdlib_archive: StdlibArchivePartition | None,
        program_unit_directives: Sequence[IRInclude | IRMacroDef | IRMacroUndef],
        seeded_native_headers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self.freestanding = freestanding
        self.strict_imports = bool(source.strict_imports)
        self.stdlib_archive = stdlib_archive
        self.native_defines = tuple(native_defines)
        self.group_order: tuple[str, ...] = groups.names()
        self.group_rank: dict[str, int] = {name: idx for idx, name in enumerate(self.group_order)}
        self.group_headers = {group: self.group_header_name(group) for group in self.group_order}
        self.group_by_header = {hdr: group for group, hdr in self.group_headers.items()}
        # A scoped edit may need only one closure. Keep the scan's shared
        # lookup instead of materializing every unrelated import row here.
        self.reached = dependencies

        if isinstance(dependencies, ModuleGroupClosures):
            graph = dependencies
        else:
            graph = ModuleGroupClosures(source.graph.group_imports(groups))
        self.direct_deps = graph.header_imports(self.group_rank)

        self.group_package: dict[str, str] = {}

        self.native_header_names: dict[str, set[str]] = {}
        if seeded_native_headers is None:
            self._configure_native_headers(analyzed.program.declarations)
        else:
            self.native_header_names = {header: set(names) for header, names in seeded_native_headers.items()}

        # Split leading feature macros, standard includes, native includes, and user directives.
        native_define_names = {name for name, _ in self.native_defines}
        self.feature_macros: list[IRMacroDef] = []
        if not freestanding:
            for macro_name in _STANDARD_FEATURE_MACROS:
                if macro_name not in native_define_names:
                    self.feature_macros.append(IRMacroDef(name=macro_name))
        for macro_name, macro_val in self.native_defines:
            self.feature_macros.append(IRMacroDef(name=macro_name, replacement=macro_val))
        std_count = 0 if freestanding else len(_STANDARD_INCLUDE_LIST)
        self._prefix_end = len(self.feature_macros) + std_count

        self.native_includes: list[IRInclude] = []
        seen_natives: set[str] = set()
        if seeded_native_headers is not None:
            # Restore whole-program include order before classifying user
            # directives. The serialized native table is sorted by header name.
            for inc in program_unit_directives:
                if self._is_native_include(inc) and inc.header not in seen_natives:
                    seen_natives.add(inc.header)
                    self.native_includes.append(inc)
        else:
            for decl in analyzed.program.declarations:
                src = getattr(decl, "source_file", None)
                if isinstance(src, NativeHeaderSource) and src.language in ("c", "java"):
                    if src.header not in seen_natives:
                        seen_natives.add(src.header)
                        self.native_includes.append(IRInclude(header=src.header, is_system=False))

        # Program user directives (everything after leading feature macros + standard includes + native includes).
        self.user_directives: list[IRInclude | IRMacroDef | IRMacroUndef] = self._extract_user_directives(
            program_unit_directives
        )
        self.user_macro_names: frozenset[str] = frozenset(
            d.name for d in self.user_directives if isinstance(d, (IRMacroDef, IRMacroUndef))
        )
        self.user_directive_keys: frozenset[str] = frozenset(self._directive_key(d) for d in self.user_directives)

        # Program header facts (populated right after extracting program_unit's header IR).
        self.has_program_header: bool = False
        self.program_header_symbols: frozenset[str] = frozenset()
        self.program_header_structs: frozenset[str] = frozenset()

        # Symbol -> owning non-generic group & generic instance headers.
        self.all_generic_classes: frozenset[str] = frozenset(view.symbol for view in (facts.class_views or ()))
        self.inst_header_by_class: dict[str, str] = {}
        self.inst_class_header_by_symbol: dict[str, str] = {}
        self.inst_method_header_by_symbol: dict[str, str] = {}
        self.inst_arg_groups: dict[str, tuple[str, ...]] = {}
        self.method_owner_generic_class: dict[str, str] = {}
        self.group_by_symbol: dict[str, str] = {}
        self.group_symbols: dict[str, set[str]] = {name: set() for name in self.group_order}
        self.stdlib_groups: set[str] = set()
        self.closed_groups: set[str] = set()
        self.class_and_interface_owner: dict[str, str] = {}
        self.native_handle_tags: set[str] = set()
        self.native_wrapper_owners: dict[str, str] = {}
        self._index_native_bindings(source, groups)
        self._index_program_symbols(analyzed, source, groups, facts)
        self.instance_layout_headers = frozenset(self.inst_header_by_class.values())
        self._prologue_digest_cache = ""
        self._external_digest = ""
        self._closed_digest = ""

    @staticmethod
    def slug_text(value: str, fallback: str, max_len: int = 32) -> str:
        slug = "".join(
            chr(byte) if 48 <= byte <= 57 or 65 <= byte <= 90 or 97 <= byte <= 122 else "-"
            for byte in value.encode("utf-8", errors="surrogatepass")
        ).strip("-")
        if len(slug) > max_len:
            slug = slug[:max_len].strip("-")
        return slug or fallback

    @staticmethod
    def guard_from_filename(filename: str) -> str:
        return "BTRC_HDR_" + "".join(ch.upper() if ch.isalnum() else "_" for ch in filename)

    @classmethod
    def group_header_name(cls, group: str) -> str:
        return f"{ModuleUnitCompiler.unit_name(group)}.h"

    @classmethod
    def instance_header_name(cls, symbol: str) -> str:
        h16 = hashlib.sha256(symbol.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
        return f"inst-{cls.slug_text(symbol, 'inst')}-{h16}.h"

    @classmethod
    def package_header_name(cls, pkg_root: str, members: Sequence[str]) -> str:
        base = pkg_root.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        digest = hashlib.sha256()
        ModuleUnitCompiler._append_key_field(digest, pkg_root)
        for header in members:
            ModuleUnitCompiler._append_key_field(digest, header)
        h16 = digest.hexdigest()[:16]
        return f"pkg-{cls.slug_text(base, 'pkg')}-{h16}.h"

    @staticmethod
    def discover_group_package(group: str, cache: dict[str, str]) -> str:
        cur = os.path.dirname(group)
        if not cur or cur == group:
            return ""
        visited: list[str] = []
        found = ""
        while cur:
            cached = cache.get(cur)
            if cached is not None:
                found = cached
                break
            visited.append(cur)
            if os.path.isfile(os.path.join(cur, "btrc.toml")):
                found = cur
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        for path in visited:
            cache[path] = found
        return found

    @staticmethod
    def _directive_key(decl: IRInclude | IRMacroDef | IRMacroUndef) -> str:
        if isinstance(decl, IRInclude):
            return ("1:" if decl.is_system else "0:") + decl.header
        if isinstance(decl, IRMacroDef):
            return "M:" + decl.name + ":" + decl.replacement
        return "U:" + decl.name

    def _is_native_include(self, decl: object) -> TypeGuard[IRInclude]:
        return isinstance(decl, IRInclude) and not decl.is_system and decl.header in self.native_header_names

    def _extract_user_directives(
        self, raw_directives: Sequence[IRInclude | IRMacroDef | IRMacroUndef]
    ) -> list[IRInclude | IRMacroDef | IRMacroUndef]:
        """Extract program user directives (and any `.c` includes) in exact source order."""
        tail = list(raw_directives[self._prefix_end :])
        # Skip the leading native-header includes emitted by `_emit_includes` before user directives.
        native_set = {inc.header for inc in self.native_includes}
        idx = 0
        while idx < len(tail):
            item = tail[idx]
            if isinstance(item, IRInclude) and not item.is_system and item.header in native_set:
                idx += 1
            else:
                break
        return [item for item in tail[idx:] if not self._is_native_include(item)]

    def _configure_native_headers(self, declarations: Iterable[object]) -> None:
        for declaration in declarations:
            source = getattr(declaration, "source_file", None)
            if not isinstance(source, NativeHeaderSource) or source.language not in ("c", "java"):
                continue
            names = self.native_header_names.setdefault(source.header, set())
            for attribute in ("name", "alias"):
                value = getattr(declaration, attribute, None)
                if isinstance(value, str) and value:
                    names.add(value)
            names.update(value.name for value in getattr(declaration, "values", None) or () if value.name)
            names.update(set(IROptimizer.identifier_tokens(source.type_spelling or "")) - _C_TYPE_WORDS)

    def export_native_headers(self) -> dict[str, tuple[str, ...]]:
        return {header: tuple(sorted(names)) for header, names in sorted(self.native_header_names.items())}

    def _index_native_bindings(self, source: ResolvedSource, groups: CompilationGroups) -> None:
        """Coalesced imports share one adapter owner, which can be outside a scoped program."""
        for decl in source.native_declarations:
            origin = getattr(decl, "source_file", None)
            if not isinstance(origin, NativeHeaderSource) or origin.coalesced:
                continue
            owner = groups.group_of(str(origin)) if origin else ""
            symbols: list[str] = []
            if isinstance(decl, ClassDecl):
                self.native_handle_tags.add(f"__btrc_native_{decl.name}")
                prefix = "__btrc_objc_" if origin.language == "objective-c" else "__btrc_native_"
                symbols.extend(f"{prefix}{decl.name}_{op}" for op in ("retain", "release", "try_cast"))
                symbols.extend(f"{decl.name}_{m.name}" for m in decl.members if isinstance(m, MethodDecl))
            elif isinstance(decl, FunctionDecl) and origin.call_contract is not None:
                adapter = origin.call_contract.adapter_symbol(decl.name)
                if adapter != decl.name:
                    symbols.append(adapter)
            elif isinstance(decl, VarDeclStmt):
                symbols.extend(f"__btrc_{op}_{decl.name}" for op in ("native_read", "objc_read", "objc_address"))
            if owner in self.group_symbols:
                for symbol in symbols:
                    self.native_wrapper_owners.setdefault(symbol, owner)
                    self.group_symbols[owner].add(symbol)

    @staticmethod
    def _has_plain_prologue(decl: object) -> bool:
        if isinstance(decl, ImportDecl):
            return True
        if isinstance(decl, (StructDecl, EnumDecl)):
            return not decl.decorators
        if isinstance(decl, FunctionDecl):
            return decl.body is not None and not (decl.decorators or decl.gpu or decl.dsp_mode or decl.is_ui)
        if not isinstance(decl, (ClassDecl, InterfaceDecl)):
            return False
        if decl.generic_value_params or decl.parent or decl.decorators:
            return False
        template_type = bool(decl.generic_params)
        if isinstance(decl, InterfaceDecl):
            return template_type
        if (not template_type and decl.interfaces) or decl.is_aspect or decl.is_ui or decl.dsp_mode:
            return False
        return not any(
            isinstance(member, MethodDecl)
            and (
                (not template_type and member.generic_params)
                or member.generic_value_params
                or member.decorators
                or member.gpu
                or member.dsp_mode
                or member.is_ui
            )
            for member in decl.members
        )

    def _index_program_symbols(
        self, analyzed, source: ResolvedSource, groups: CompilationGroups, facts: ProgramLoweringFacts
    ) -> None:
        type_owner: dict[str, str] = {}
        templates: set[str] = set()
        ambient = {
            groups.group_of(SourceDependencyGraph.canonical_file(path)) for path, _ in source.module_native_digests
        }

        def _reg(owner: str, symbol: str) -> None:
            if owner and symbol and owner in self.group_symbols:
                self.group_by_symbol.setdefault(symbol, owner)
                self.group_symbols[owner].add(symbol)

        for decl in analyzed.program.declarations:
            src = getattr(decl, "source_file", None)
            if isinstance(src, NativeHeaderSource):
                mod = str(src)
                owner = groups.group_of(mod) if mod else CompilationGroups.PROGRAM
            else:
                owner = groups.group_of(src)
            if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                if not isinstance(src, NativeHeaderSource):
                    self.class_and_interface_owner.setdefault(decl.name, owner)
            elif isinstance(decl, InterfaceDecl) and not decl.generic_params:
                self.class_and_interface_owner.setdefault(decl.name, owner)
            if not owner or owner not in self.group_symbols:
                continue
            if isinstance(src, CompilerStdlibSource):
                self.stdlib_groups.add(owner)
                if not self._has_plain_prologue(decl):
                    ambient.add(owner)
                elif isinstance(decl, (ClassDecl, InterfaceDecl)) and decl.generic_params:
                    templates.add(owner)
            else:
                ambient.add(owner)
            # A C header owns its raw declarations. The binding module only
            # emits adapters, already indexed by _index_native_bindings. A
            # transitive typedef can occur in code outside that module's scope.
            if (
                isinstance(src, NativeHeaderSource)
                and src.language == "c"
                and isinstance(decl, (TypedefDecl, StructDecl, FunctionDecl, VarDeclStmt))
            ):
                continue
            if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect:
                name = decl.name
                type_owner.setdefault(name, owner)
                _reg(owner, name)
                _reg(owner, OwnershipLowerer.descriptor_symbol(name))
                _reg(owner, f"__btrc_arc_visit_{name}")
                _reg(owner, f"{name}_new")
                _reg(owner, f"{name}_init")
                _reg(owner, f"{name}_destroy")
                _reg(owner, f"{name}___del__")
                if isinstance(src, NativeHeaderSource):
                    _reg(owner, f"__btrc_native_{name}")
                    _reg(owner, f"__btrc_objc_{name}")
                    _reg(owner, f"__btrc_view_{name}")
                    _reg(owner, f"__btrc_java_{name}")
                info = analyzed.class_table.get(name)
                cur = info
                seen_cls: set[str] = set()
                while cur is not None and cur.name not in seen_cls:
                    seen_cls.add(cur.name)
                    for mname in cur.methods:
                        _reg(owner, f"{name}_{mname}")
                    for pname in cur.properties:
                        _reg(owner, f"{name}_get_{pname}")
                        _reg(owner, f"{name}_set_{pname}")
                    for fname in cur.fields:
                        _reg(owner, f"{name}_{fname}")
                    cur = analyzed.class_table.get(cur.parent) if cur.parent else None
            elif isinstance(decl, StructDecl):
                type_owner.setdefault(decl.name, owner)
                _reg(owner, decl.name)
                if isinstance(src, NativeHeaderSource) and src.language == "objective-c":
                    _reg(owner, f"__btrc_value_{decl.name}")
            elif isinstance(decl, InterfaceDecl) and not decl.generic_params:
                type_owner.setdefault(decl.name, owner)
                _reg(owner, decl.name)
                _reg(owner, f"__btrc_interface_{len(decl.name)}_{decl.name}")
            elif isinstance(decl, EnumDecl):
                if decl.name:
                    type_owner.setdefault(decl.name, owner)
                    _reg(owner, decl.name)
                    _reg(owner, f"{decl.name}_toString")
                for v in decl.values:
                    _reg(owner, f"{decl.name}_{v.name}" if decl.name else v.name)
            elif isinstance(decl, RichEnumDecl):
                type_owner.setdefault(decl.name, owner)
                _reg(owner, decl.name)
                _reg(owner, f"{decl.name}_Tag")
                _reg(owner, f"{decl.name}_toString")
                for v in decl.variants:
                    _reg(owner, f"{decl.name}_{v.name}")
                    _reg(owner, f"{decl.name}_{v.name}_TAG")
                    if v.params:
                        _reg(owner, f"{decl.name}_{v.name}_Data")
            elif isinstance(decl, TypedefDecl) and decl.alias:
                type_owner.setdefault(decl.alias, owner)
                _reg(owner, decl.alias)
            elif isinstance(decl, FunctionDecl):
                _reg(owner, decl.name)
                if isinstance(src, NativeHeaderSource) and src.call_contract is not None:
                    _reg(owner, src.call_contract.adapter_symbol(decl.name))
                else:
                    exp = ExportAnalyzer.symbol(decl)
                    if exp:
                        _reg(owner, exp)
                    _reg(owner, HOSTED_ABI.source_function_symbol(decl.name))
            elif isinstance(decl, VarDeclStmt):
                _reg(owner, decl.name)
                if isinstance(src, NativeHeaderSource):
                    _reg(owner, f"__btrc_native_read_{decl.name}")

        # Groups are in dependency order. A mixed SCC, native binding, source
        # directive or unclassified dependency keeps the full program prologue.
        if self.strict_imports and not self.freestanding and self.stdlib_archive is None:
            # Template owners can acquire app types at instantiation. Preserve
            # their full prologue without passing unrelated app directives to
            # a concrete caller that uses only stdlib declarations.
            plain: set[str] = set()
            for group in self.group_order:
                if (
                    group in self.stdlib_groups
                    and group not in ambient
                    and all(dep in plain for dep in self.direct_deps[group])
                ):
                    plain.add(group)
                    if group not in templates:
                        self.closed_groups.add(group)

        def _collect_arg_groups(
            type_exprs: Iterable[TypeExpr], extra_type_names: Iterable[str] = ()
        ) -> tuple[str, ...]:
            arg_names: list[str] = list(extra_type_names)
            ModuleUnitCompiler._collect_type_names(type_exprs, arg_names)
            found_groups: set[str] = set()
            seen_types: set[str] = set()
            pending = list(arg_names)
            while pending:
                tname = pending.pop()
                if not tname or tname in seen_types:
                    continue
                seen_types.add(tname)
                owner_g = type_owner.get(tname)
                if owner_g and owner_g in self.group_rank:
                    found_groups.add(owner_g)
                cls_info = analyzed.class_table.get(tname)
                if cls_info is not None:
                    if cls_info.parent:
                        pending.append(cls_info.parent)
                    pending.extend(cls_info.interfaces)
            return tuple(sorted(found_groups, key=self.group_rank.__getitem__))

        for view in facts.class_views or ():
            sym = view.symbol
            hdr = self.instance_header_name(sym)
            self.inst_header_by_class[sym] = hdr
            self.inst_arg_groups[sym] = _collect_arg_groups(view.type_arguments)
            for s in (
                sym,
                OwnershipLowerer.descriptor_symbol(sym),
                f"__btrc_arc_visit_{sym}",
                f"{sym}_new",
                f"{sym}_init",
                f"{sym}_destroy",
                f"{sym}___del__",
            ):
                self.inst_class_header_by_symbol[s] = hdr
            info = analyzed.class_table.get(view.base_name)
            cur = info
            seen_cls = set()
            while cur is not None and cur.name not in seen_cls:
                seen_cls.add(cur.name)
                for mname in cur.methods:
                    self.inst_class_header_by_symbol[f"{sym}_{mname}"] = hdr
                for pname in cur.properties:
                    self.inst_class_header_by_symbol[f"{sym}_get_{pname}"] = hdr
                    self.inst_class_header_by_symbol[f"{sym}_set_{pname}"] = hdr
                for fname in cur.fields:
                    self.inst_class_header_by_symbol[f"{sym}_{fname}"] = hdr
                cur = analyzed.class_table.get(cur.parent) if cur.parent else None

        for view in facts.method_views or ():
            sym = view.symbol
            hdr = self.instance_header_name(sym)
            self.inst_method_header_by_symbol[sym] = hdr
            self.inst_arg_groups[sym] = _collect_arg_groups(view.type_arguments, (view.owner_name,))
            if view.owner_symbol in self.inst_header_by_class:
                self.method_owner_generic_class[sym] = view.owner_symbol

    def set_program_header_symbols(
        self,
        symbols: frozenset[str],
        has_header: bool,
        struct_names: frozenset[str] = frozenset(),
    ) -> None:
        self.program_header_symbols = symbols
        self.has_program_header = has_header
        self.program_header_structs = struct_names
        self._prologue_digest_cache = ""
        self._external_digest = ""
        self._closed_digest = ""

    def prepare_prologue(self, unit: IRModule, group: str) -> None:
        # Isolate before optimization. If a foreign include duplicates a
        # required runtime header, the optimizer must still generate its own.
        if group in self.closed_groups:
            unit.preprocessor_decls = [
                *unit.preprocessor_decls[: self._prefix_end],
                *unit.peek_generated_runtime_preprocessor(),
            ]

    def group_prologue_digest(self, group: str, program_digest: str = "") -> str:
        if group not in self.closed_groups:
            return program_digest or self.prologue_digest()
        if not self._closed_digest:
            self._closed_digest = self._closed_prologue_digest(self.has_program_header, self.program_header_symbols)
        return self._closed_digest

    @staticmethod
    def _closed_prologue_digest(has_header: bool, symbols: frozenset[str]) -> str:
        parts = ["btrc-m5-closed-prologue-v1\n", "1\n" if has_header else "0\n"]
        for sym in sorted(symbols):
            parts.append(ModuleUnitCompiler._fact_row((sym,)))
        return hashlib.sha256("".join(parts).encode("utf-8", errors="surrogatepass")).hexdigest()

    def external_prologue(self, group: str) -> str:
        """Inputs shared by consumers before selecting their program header."""
        if group in self.closed_groups:
            return self._closed_prologue_digest(False, frozenset())
        if not self._external_digest:
            self.prologue_digest()
        return self._external_digest

    def _independent(self, record: ModuleUnitRecord, headers: Mapping[str, str]) -> bool:
        if record.uses_program_header or record.defines_entry:
            return False
        symbols = self.program_header_symbols
        if not symbols:
            return True
        if not symbols.isdisjoint(IROptimizer.identifier_tokens(record.text)):
            return False
        return all(
            headers.get(name) and symbols.isdisjoint(IROptimizer.identifier_tokens(headers[name]))
            for name, *_ in record.headers
        )

    def bind_prologue(
        self, group: str, record: ModuleUnitRecord, headers: Mapping[str, str]
    ) -> ModuleUnitRecord:
        """Prove independence on the producer side. Consumers repeat the symbol check."""
        if not self.has_program_header and not self.program_header_symbols:
            return record
        if self._independent(record, headers):
            return replace(record, independent_table=self.external_prologue(group))
        return record

    def accepts_seed_prologue(self, group: str, record: ModuleUnitRecord, headers: Mapping[str, str]) -> bool:
        # A headerless producer already used the external digest as its exact table.
        producer = record.independent_table or record.declaration_table
        return producer == self.external_prologue(group) and self._independent(record, headers)

    def prologue_digest(self) -> str:
        """64-hex digest of program-wide prologue state (directives, native header table, program header symbols)."""
        if not self._prologue_digest_cache:
            parts = ["btrc-m4-prologue-v1\n", "1\n" if self.freestanding else "0\n"]
            for decl in self.user_directives:
                parts.append(self._preprocessor_key(decl))
            parts.append("\n")
            for header in sorted(self.native_header_names):
                names = sorted(self.native_header_names[header])
                parts.append(ModuleUnitCompiler._fact_row((header, str(len(names)), *names)))
            parts.append("\n")
            for symbol, owner in sorted(self.native_wrapper_owners.items()):
                parts.append(ModuleUnitCompiler._fact_row((symbol, owner)))
            parts.append("\n")
            # The symbol map is sorted, but C sees headers in source order.
            if self.native_includes or self.native_handle_tags:
                parts.append(ModuleUnitCompiler._fact_row([inc.header for inc in self.native_includes]))
                parts.append("\n")
                parts.append(ModuleUnitCompiler._fact_row(sorted(self.native_handle_tags)))
                parts.append("\n")
            prefix = hashlib.sha256("".join(parts).encode("utf-8", errors="surrogatepass"))
            external = prefix.copy()
            external.update(b"0\n")
            self._external_digest = external.hexdigest()
            prefix.update(b"1\n" if self.has_program_header else b"0\n")
            for sym in sorted(self.program_header_symbols):
                ModuleUnitCompiler._append_key_field(prefix, sym)
            self._prologue_digest_cache = prefix.hexdigest()
        return self._prologue_digest_cache

    @staticmethod
    def imported_declarations(unit: IRModule) -> tuple[set[str], ...]:
        """Seed the declarations supplied by imported headers, including on shards without a header."""
        provided: tuple[set[str], ...] = tuple(set() for _ in range(8))
        # Typed GPU calls lower a local copy for argument packing. Only the
        # descriptor owner publishes the block layout and its ABI checks.
        if unit.external_gpu_entries:
            imported = {f"{entry}__GpuUniforms" for entry in unit.external_gpu_entries}
            provided[5].update(sd.name for sd in unit.struct_defs if sd.is_gpu_uniform_block and sd.name in imported)
        return provided

    def extract_header_ir(
        self, unit: IRModule, group: str = ""
    ) -> tuple[IRModule, tuple[set[str], ...], frozenset[str], bool]:
        """Extract public header declarations from pre-Stage-5 owned IR without mutating `unit`."""
        private_structs = {sd.name for sd in unit.struct_defs if sd.is_private}
        header_mod = IRModule(
            freestanding=unit.freestanding,
            batch_runtime=unit.batch_runtime,
        )
        provided = self.imported_declarations(unit)

        for fwd in unit.struct_forwards:
            if fwd.name not in private_structs and fwd.name not in provided[0]:
                header_mod.struct_forwards.append(copy.copy(fwd))
                provided[0].add(fwd.name)

        for ed in unit.enum_defs:
            if ed.is_private:
                continue
            header_mod.enum_defs.append(copy.copy(ed))
            if ed.name:
                provided[1].add(ed.name)
            for val in ed.values:
                provided[1].add(val.name)

        for td in unit.typedef_defs:
            if td.name not in provided[3]:
                header_mod.typedef_defs.append(copy.copy(td))
                provided[3].add(td.name)

        for tu in unit.tagged_union_defs:
            if tu.name not in provided[4]:
                header_mod.tagged_union_defs.append(copy.copy(tu))
                provided[4].add(tu.name)
                for variant in tu.variants:
                    if variant.fields:
                        provided[4].add(f"{tu.name}_{variant.name}_Data")

        for sd in unit.struct_defs:
            if sd.is_private:
                continue
            if sd.name not in provided[5]:
                header_mod.struct_defs.append(copy.copy(sd))
                provided[5].add(sd.name)

        if unit.static_asserts:
            owned_structs = {sd.name for sd in header_mod.struct_defs}
            for check in unit.static_asserts:
                if check.record_name in owned_structs:
                    header_mod.static_asserts.append(copy.copy(check))

        for fd in unit.function_decls:
            if (
                fd.is_static
                or fd.name in ("main", "btrc_main")
                or fd.name.startswith("__btrc_entry_")
                or fd.name.startswith("__btrc_interface_impl_")
            ):
                continue
            if fd.name not in provided[6]:
                header_mod.function_decls.append(copy.copy(fd))
                provided[6].add(fd.name)

        for fn in unit.function_defs:
            if (
                fn.is_static
                or fn.name in ("main", "btrc_main")
                or fn.name.startswith("__btrc_entry_")
                or fn.name.startswith("__btrc_interface_impl_")
            ):
                continue
            if fn.name not in provided[6]:
                header_mod.function_decls.append(
                    IRFunctionDecl(
                        name=fn.name,
                        return_type=fn.return_type,
                        params=fn.params,
                        is_static=False,
                        c_linkage=fn.c_linkage,
                    )
                )
                provided[6].add(fn.name)

        for gd in unit.global_decls:
            if gd.is_static:
                continue
            if gd.name not in provided[7]:
                # Header emission reads the full declarator as extern and skips its initializer.
                header_mod.global_decls.append(gd)
                provided[7].add(gd.name)

        if unit.gpu_descriptors:
            header_mod.gpu_descriptors = list(unit.gpu_descriptors)

        # Keep only function-pointer typedefs referenced (directly or transitively) by header declarations.
        if unit.function_pointer_typedefs:
            candidate_fps = [
                fp
                for fp in unit.function_pointer_typedefs
                if not (private_structs and (self._referenced(fp) & private_structs))
            ]
            if candidate_fps:
                needed_fp_tokens = self._header_referenced_tokens(header_mod)
                kept_fp_names: set[str] = set()
                changed = True
                while changed:
                    changed = False
                    for fp in candidate_fps:
                        if fp.name in kept_fp_names or fp.name not in needed_fp_tokens:
                            continue
                        kept_fp_names.add(fp.name)
                        needed_fp_tokens.update(self._referenced(fp))
                        changed = True
                for fp in candidate_fps:
                    if fp.name in kept_fp_names and fp.name not in provided[2]:
                        header_mod.function_pointer_typedefs.append(copy.copy(fp))
                        provided[2].add(fp.name)

        # Managed classes and interfaces cross a header boundary by reference.
        # Their implementations need the layout only when dereferencing them.
        header_refs = self._header_referenced_tokens(header_mod)
        for sym in sorted(header_refs):
            if sym in provided[0]:
                continue
            needs_fwd = (
                sym in self.all_generic_classes or sym in self.program_header_structs or sym in self.native_handle_tags
            )
            if sym in self.class_and_interface_owner and self.class_and_interface_owner[sym] != group:
                needs_fwd = True
            if needs_fwd:
                header_mod.struct_forwards.append(IRStructForward(name=sym))
                provided[0].add(sym)

        header_exported = frozenset(fn.name for fn in unit.function_defs if fn.c_export and fn.name in provided[6])
        is_empty = not (
            header_mod.struct_forwards
            or header_mod.enum_defs
            or header_mod.function_pointer_typedefs
            or header_mod.typedef_defs
            or header_mod.tagged_union_defs
            or header_mod.struct_defs
            or header_mod.function_decls
            or header_mod.global_decls
            or header_mod.gpu_descriptors
        )
        return header_mod, provided, header_exported, is_empty

    @staticmethod
    def _header_referenced_tokens(header_mod: IRModule) -> set[str]:
        tokens: set[str] = set()
        for field_name in (
            "enum_defs",
            "function_pointer_typedefs",
            "typedef_defs",
            "tagged_union_defs",
            "struct_defs",
            "function_decls",
        ):
            for item in getattr(header_mod, field_name):
                tokens.update(ModularHeaderIndex._referenced(item))
        for item in header_mod.global_decls:
            # Only the extern declaration crosses the header boundary.
            tokens.update(ModularHeaderIndex._referenced((item.c_type, item.array_size)))
        return tokens

    @staticmethod
    def _needs_gpu_driver(header_mod: IRModule, tokens: set[str]) -> bool:
        """A dispatch signature can name driver records without owning a kernel."""
        return bool(header_mod.gpu_descriptors) or any(IROptimizer._spells_gpu_driver_record(tok) for tok in tokens)

    def header_is_pure(self, header_mod: IRModule, is_empty: bool, group: str) -> bool:
        """Whether a group header has no native includes, no user macros, and no unit-program.h dependency."""
        if is_empty or self.freestanding:
            return False
        tokens = self._header_referenced_tokens(header_mod)
        if self._needs_gpu_driver(header_mod, tokens):
            return False
        if self.has_program_header and (tokens & self.program_header_symbols):
            return False
        if group in self.closed_groups:
            return True
        if self.user_macro_names and (tokens & self.user_macro_names):
            return False
        for inc in self.native_includes:
            names = self.native_header_names.get(inc.header)
            if not names or (names & tokens):
                return False
        return True

    def resolve_dep_headers(self, group: str, empty_groups: frozenset[str]) -> tuple[str, ...]:
        """Direct dependency headers of `group`, walking through empty groups in topological order."""
        found: set[str] = set()
        visited: set[str] = {group}
        pending = list(self.direct_deps.get(group, ()))
        while pending:
            dep = pending.pop()
            if dep in visited:
                continue
            visited.add(dep)
            if dep not in empty_groups:
                found.add(dep)
            else:
                pending.extend(self.direct_deps.get(dep, ()))
        return tuple(self.group_headers[g] for g in sorted(found, key=self.group_rank.__getitem__))

    def _public_dependencies(self, header_name: str, dep_headers: Sequence[str], tokens: set[str]) -> Sequence[str]:
        """Keep the actual owners of public types and constants in a group header."""
        group = self.group_by_header.get(header_name)
        if group is None or not dep_headers:
            # Program and generic headers have their own dependency rules.
            return dep_headers
        reached = self.reached.get(group, ())
        owners = {
            owner
            for token in tokens
            if token not in self.class_and_interface_owner
            and token not in self.native_handle_tags
            and (owner := self.group_by_symbol.get(token))
            and owner != group
            and owner in reached
        }
        return tuple(self.group_headers[g] for g in sorted(owners, key=self.group_rank.__getitem__))

    def resolve_instance_dep_headers(
        self, kind: str, symbol: str, owner_group: str, empty_groups: frozenset[str]
    ) -> tuple[str, ...]:
        """Headers included by `inst-<symbol>-<hash>.h`: template group + arg type groups (+ generic owner class)."""
        groups_needed: set[str] = set()

        def _add_group_or_deps(grp: str) -> None:
            if grp not in self.group_rank:
                return
            if grp not in empty_groups:
                groups_needed.add(grp)
                return
            visited: set[str] = {grp}
            pending = list(self.direct_deps.get(grp, ()))
            while pending:
                dep = pending.pop()
                if dep in visited:
                    continue
                visited.add(dep)
                if dep not in empty_groups:
                    groups_needed.add(dep)
                else:
                    pending.extend(self.direct_deps.get(dep, ()))

        _add_group_or_deps(owner_group)
        for arg_grp in self.inst_arg_groups.get(symbol, ()):
            _add_group_or_deps(arg_grp)
        headers = [self.group_headers[g] for g in sorted(groups_needed, key=self.group_rank.__getitem__)]
        if kind == "method":
            owner_cls = self.method_owner_generic_class.get(symbol)
            if owner_cls and owner_cls in self.inst_header_by_class:
                hdr = self.inst_header_by_class[owner_cls]
                if hdr not in headers:
                    headers.append(hdr)
        return tuple(headers)

    def instance_inputs(self, kind: str, symbol: str, owner: str) -> tuple[str, ...]:
        """Bind the named owners in header order, before eliding empty headers."""
        return (
            self.external_prologue(owner),
            *self.resolve_instance_dep_headers(kind, symbol, owner, frozenset()),
        )

    def compute_package_headers(
        self, groups_with_header: frozenset[str], group_header_pure: Mapping[str, bool]
    ) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        """Share a PCH prefix only among consumers of the same direct package headers."""
        if not self.group_package:
            pkg_cache: dict[str, str] = {}
            self.group_package = {name: self.discover_group_package(name, pkg_cache) for name in self.group_order}
        if self.freestanding:
            return {}, {g: () for g in self.group_order}

        # Groups follow their dependencies. Carry impurity through empty
        # groups too, even though those have no header of their own.
        impure: set[str] = set()
        aggregates: dict[str, tuple[str, ...]] = {}
        upstream: dict[str, tuple[str, ...]] = {}
        for group in self.group_order:
            direct = self.direct_deps[group]
            if (group in groups_with_header and not group_header_pure.get(group)) or not impure.isdisjoint(direct):
                impure.add(group)

            # Never widen the implementation's dependencies to a sibling
            # or a private transitive import just to share a package PCH.
            by_package: dict[str, list[str]] = {}
            for dep in direct:
                package = self.group_package[dep]
                if package and package != self.group_package[group] and dep in groups_with_header and dep not in impure:
                    by_package.setdefault(package, []).append(self.group_headers[dep])

            # Emit each prefix at its last direct member in dependency order.
            chosen: list[str] = []
            for dep in direct:
                package = self.group_package[dep]
                members = by_package.get(package)
                if members and len(members) >= 2 and members[-1] == self.group_headers[dep]:
                    header = self.package_header_name(package, members)
                    aggregates[header] = tuple(members)
                    chosen.append(header)
            upstream[group] = tuple(chosen)
        return aggregates, upstream

    def emit_header(
        self,
        header_mod: IRModule,
        header_name: str,
        dep_headers: Sequence[str],
        extra_exported: frozenset[str],
        freestanding_runtime,
        *,
        allow_program_header: bool = True,
    ) -> str:
        """Finalize and emit one modular `.h` header with trimmed native binding includes."""
        IROptimizer.refresh_type_declarations(header_mod, canonical=True)
        header_mod.preprocessor_decls = []
        IROptimizer.materialize_runtime_dependencies(header_mod, freestanding_runtime)
        extra_sys = [
            d
            for d in header_mod.preprocessor_decls
            if isinstance(d, IRInclude) and d.is_system and d.header not in _STANDARD_INCLUDE_SET
        ]
        needs_rt = header_mod.freestanding and header_mod.needs_runtime

        tokens = self._header_referenced_tokens(header_mod)
        preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = []
        if not self.freestanding:
            preproc.append(IRInclude(header=self.RUNTIME_HEADER, is_system=False))
            if self._needs_gpu_driver(header_mod, tokens):
                preproc.append(IRInclude(header=GpuLowerer.DRIVER_HEADER, is_system=False))
            if tokens & {
                "pthread_t",
                "pthread_mutex_t",
                "pthread_cond_t",
                "pthread_rwlock_t",
                "pthread_once_t",
                "pthread_attr_t",
                "pthread_key_t",
            }:
                pt_inc = IRInclude(header="pthread.h", is_system=True)
                if pt_inc not in extra_sys:
                    extra_sys.append(pt_inc)
            if tokens & {"atomic_flag", "memory_order", "atomic_bool", "atomic_int", "atomic_uint", "atomic_size_t"}:
                at_inc = IRInclude(header="stdatomic.h", is_system=True)
                if at_inc not in extra_sys:
                    extra_sys.append(at_inc)
            if tokens & {"jmp_buf", "sigjmp_buf"}:
                sj_inc = IRInclude(header="setjmp.h", is_system=True)
                if sj_inc not in extra_sys:
                    extra_sys.append(sj_inc)
        elif needs_rt:
            preproc.append(IRInclude(header="btrc_rt.h", is_system=False))
        for inc in sorted(extra_sys, key=lambda d: d.header):
            if inc not in preproc:
                preproc.append(inc)
        del allow_program_header
        for hdr in self._public_dependencies(header_name, dep_headers, tokens):
            if hdr and hdr != header_name:
                inc = IRInclude(header=hdr, is_system=False)
                if inc not in preproc:
                    preproc.append(inc)

        guard = self.guard_from_filename(header_name)
        header_mod.preprocessor_decls = list(preproc)
        draft = CEmitter().emit_unit_header(header_mod, guard, extra_exported=extra_exported)
        if not self.native_includes or self.group_by_header.get(header_name, "") in self.closed_groups:
            return draft
        used = set(IROptimizer.identifier_tokens(draft))
        kept_natives = [
            inc
            for inc in self.native_includes
            if not self.native_header_names.get(inc.header) or (self.native_header_names[inc.header] & used)
        ]
        if not kept_natives:
            return draft
        header_mod.preprocessor_decls = [*preproc, *kept_natives]
        return CEmitter().emit_unit_header(header_mod, guard, extra_exported=extra_exported)

    def emit_runtime_header(self, program_unit: IRModule) -> str:
        """Emit `unit-runtime.h` declaring standard headers, optional archive header, and all program helpers."""
        if self.freestanding:
            return ""
        preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = [
            IRInclude(header=hdr, is_system=True) for hdr in _STANDARD_INCLUDE_LIST
        ]
        seen = set(_STANDARD_INCLUDE_LIST)
        for helper in program_unit.helper_decls:
            for hdr in helper.required_headers:
                if hdr not in seen:
                    seen.add(hdr)
                    preproc.append(IRInclude(header=hdr, is_system=True))
        if self.stdlib_archive is not None:
            preproc.append(IRInclude(header=self.stdlib_archive.header_name, is_system=False))
        mod = IRModule(
            preprocessor_decls=preproc,
            freestanding=False,
            batch_runtime=program_unit.batch_runtime,
            helper_decls=list(program_unit.helper_decls),
        )
        return CEmitter().emit_runtime_header(mod, self.guard_from_filename(self.RUNTIME_HEADER))

    def runtime_module(self, program_unit: IRModule) -> IRModule:
        """Build the `unit-runtime.c` module keeping source directives in exact order without native headers."""
        preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = list(self.feature_macros)
        if not self.freestanding:
            for hdr in _STANDARD_INCLUDE_LIST:
                preproc.append(IRInclude(header=hdr, is_system=True))
        for decl in self.user_directives:
            if isinstance(decl, IRInclude) and not decl.is_system and decl.header.endswith(".c"):
                continue
            preproc.append(decl)
        seen_sys = set(_STANDARD_INCLUDE_LIST) | {d.header for d in preproc if isinstance(d, IRInclude) and d.is_system}
        for helper in program_unit.helper_decls:
            for hdr in helper.required_headers:
                if hdr not in seen_sys:
                    seen_sys.add(hdr)
                    preproc.append(IRInclude(header=hdr, is_system=True))
        if self.stdlib_archive is not None:
            archive_inc = IRInclude(header=self.stdlib_archive.header_name, is_system=False)
            if archive_inc not in preproc:
                preproc.insert(len(self.feature_macros), archive_inc)
        return IRModule(
            preprocessor_decls=preproc,
            freestanding=program_unit.freestanding,
            batch_runtime=program_unit.batch_runtime,
            needs_runtime=program_unit.needs_runtime,
            helper_decls=list(program_unit.helper_decls),
        )

    @staticmethod
    def _peek_source_directives(module: IRModule) -> list[IRInclude | IRMacroDef | IRMacroUndef]:
        generated = {id(declaration) for declaration in module.peek_generated_runtime_preprocessor()}
        return [declaration for declaration in module.preprocessor_decls if id(declaration) not in generated]

    def emit_modular_unit(
        self,
        unit: IRModule,
        *,
        group: str,
        own_header: str,
        dep_headers: Sequence[str],
        pkg_headers: Sequence[str],
        empty_groups: frozenset[str],
        header_provided: Sequence[set[str] | frozenset[str]] | None,
        is_program_unit: bool = False,
        owned_inst_headers: Sequence[str] = (),
        extra_exported: frozenset[str] = frozenset(),
        body_text: str = "",
    ) -> tuple[str, bool]:
        """Attach the 10-step modular prologue to `unit` (or shard preamble) and emit C text."""
        if header_provided is None and unit.external_gpu_entries:
            header_provided = self.imported_declarations(unit)
        closed = group in self.closed_groups
        raw_preproc = list(unit.preprocessor_decls)
        # Extract this unit's own user directives (preserving `.c` includes at their exact source order).
        unit_user_directives: list[IRInclude | IRMacroDef | IRMacroUndef] = []
        extra_sys_includes: list[IRInclude] = []
        if body_text:
            unit_user_directives = list(self.user_directives)
            for item in raw_preproc:
                if (
                    isinstance(item, IRInclude)
                    and item.is_system
                    and item.header not in _STANDARD_INCLUDE_SET
                    and self._directive_key(item) not in self.user_directive_keys
                ):
                    if item not in extra_sys_includes:
                        extra_sys_includes.append(item)
                elif isinstance(item, IRInclude) and not item.is_system and item.header.endswith(".c"):
                    unit_user_directives.append(item)
        else:
            # Separate source directives vs optimizer-derived runtime headers cleanly.
            source_dirs = self._peek_source_directives(unit)
            unit_user_directives = self._extract_user_directives(source_dirs)
            unit_user_keys = {self._directive_key(d) for d in unit_user_directives}
            for item in raw_preproc:
                if (
                    isinstance(item, IRInclude)
                    and item.is_system
                    and item.header not in _STANDARD_INCLUDE_SET
                    and self._directive_key(item) not in unit_user_keys
                ):
                    if item not in extra_sys_includes:
                        extra_sys_includes.append(item)

        extra_sys_includes.sort(key=lambda d: d.header)
        needs_freestanding_rt = unit.freestanding and (
            unit.needs_runtime
            or any(isinstance(d, IRInclude) and not d.is_system and d.header == "btrc_rt.h" for d in raw_preproc)
        )

        # Build the base prologue without conditional/native headers to scan exact code tokens.
        base_preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = []
        if not unit.freestanding:
            base_preproc.extend(self.feature_macros)
            base_preproc.append(IRInclude(header=self.RUNTIME_HEADER, is_system=False))
            for ph in pkg_headers:
                base_preproc.append(IRInclude(header=ph, is_system=False))
        base_preproc.extend(unit_user_directives)
        for inc in extra_sys_includes:
            if inc not in base_preproc:
                base_preproc.append(inc)
        if needs_freestanding_rt:
            rt_inc = IRInclude(header="btrc_rt.h", is_system=False)
            if rt_inc not in base_preproc:
                base_preproc.append(rt_inc)

        unit.preprocessor_decls = list(base_preproc)
        draft_text = CEmitter().emit_module_unit(
            unit,
            extra_exported=extra_exported,
            header_provided=header_provided,
            omit_helpers=not unit.freestanding,
            header_guards=True,
        )
        members: set[str] = set()
        used = set(IROptimizer.identifier_tokens(draft_text, members=members))
        used.update(unit.required_instance_layouts)
        if body_text:
            used.update(IROptimizer.identifier_tokens(body_text, members=members))

        # Assemble final 10-step prologue in exact deterministic order.
        final_preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = []
        if not unit.freestanding:
            final_preproc.extend(self.feature_macros)
            final_preproc.append(IRInclude(header=self.RUNTIME_HEADER, is_system=False))
            for ph in pkg_headers:
                final_preproc.append(IRInclude(header=ph, is_system=False))
        final_preproc.extend(unit_user_directives)
        for inc in extra_sys_includes:
            if inc not in final_preproc:
                final_preproc.append(inc)

        # Step 6: Group headers.
        added_headers: set[str] = set()
        if is_program_unit:
            for g in self.group_order:
                if g not in empty_groups and (used & self.group_symbols.get(g, set())):
                    hdr = self.group_header_name(g)
                    if hdr not in added_headers:
                        added_headers.add(hdr)
                        final_preproc.append(IRInclude(header=hdr, is_system=False))
        else:
            # Preserve the source's direct imports in its implementation.
            # Its header no longer imports those on behalf of every consumer.
            for hdr in dep_headers:
                if hdr and hdr not in added_headers:
                    added_headers.add(hdr)
                    final_preproc.append(IRInclude(header=hdr, is_system=False))
            if own_header:
                added_headers.add(own_header)
                final_preproc.append(IRInclude(header=own_header, is_system=False))
            group_reached = self.reached.get(group, frozenset())
            extra_groups: set[str] = set()
            for tok in used:
                if not closed and tok in self.native_handle_tags:
                    continue
                if not closed and tok in self.native_wrapper_owners:
                    owner = self.native_wrapper_owners[tok]
                    if owner != group and owner not in empty_groups:
                        extra_groups.add(owner)
                    continue
                owner = self.group_by_symbol.get(tok)
                if (
                    owner
                    and owner != group
                    and owner not in empty_groups
                    and (
                        owner in group_reached
                        or not self.strict_imports
                        or (not closed and owner in self.stdlib_groups)
                    )
                ):
                    extra_groups.add(owner)
            for g in sorted(extra_groups, key=self.group_rank.__getitem__):
                hdr = self.group_headers[g]
                if hdr not in added_headers:
                    added_headers.add(hdr)
                    final_preproc.append(IRInclude(header=hdr, is_system=False))

        # Native macros may still expand a member name.
        used.update(members)
        # Step 8: Generic instance headers (class headers first, then method headers).
        class_inst_hdrs: set[str] = set()
        method_inst_hdrs: set[str] = set()
        for hdr in owned_inst_headers:
            if hdr:
                class_inst_hdrs.add(hdr)
        for tok in used:
            ch = self.inst_class_header_by_symbol.get(tok)
            if ch:
                class_inst_hdrs.add(ch)
            mh = self.inst_method_header_by_symbol.get(tok)
            if mh:
                method_inst_hdrs.add(mh)
        method_inst_hdrs -= class_inst_hdrs
        for hdr in (*sorted(class_inst_hdrs), *sorted(method_inst_hdrs)):
            if hdr not in added_headers:
                added_headers.add(hdr)
                final_preproc.append(IRInclude(header=hdr, is_system=False))

        # Step 8: Program header (above group/inst headers in the strict header DAG).
        uses_program_header = self.has_program_header and (is_program_unit or bool(used & self.program_header_symbols))
        if uses_program_header and self.PROGRAM_HEADER not in added_headers:
            added_headers.add(self.PROGRAM_HEADER)
            final_preproc.append(IRInclude(header=self.PROGRAM_HEADER, is_system=False))

        # Step 9: Trimmed native C/Java binding includes.
        for inc in () if closed else self.native_includes:
            names = self.native_header_names.get(inc.header)
            if not names or (names & used):
                if inc not in final_preproc:
                    final_preproc.append(inc)

        # Step 10: Freestanding runtime seam.
        if needs_freestanding_rt:
            rt_inc = IRInclude(header="btrc_rt.h", is_system=False)
            if rt_inc not in final_preproc:
                final_preproc.append(rt_inc)

        if final_preproc == base_preproc:
            return draft_text, uses_program_header
        unit.preprocessor_decls = final_preproc
        final_text = CEmitter().emit_module_unit(
            unit,
            extra_exported=extra_exported,
            header_provided=header_provided,
            omit_helpers=not unit.freestanding,
            header_guards=True,
        )
        return final_text, uses_program_header

    @classmethod
    def header_identity(cls, header_name: str, header_text: str) -> tuple[str, str]:
        """Return a header's digest and cache key without publishing it."""
        digest = hashlib.sha256(header_text.encode("utf-8", errors="surrogatepass")).hexdigest()
        return digest, ProgramInterface.cache_key(cls.HEADER_BLOB_KIND, header_name, digest)

    @classmethod
    def store_header_blob(
        cls, store: ModuleUnitStore, header_name: str, header_text: str, input_path: str | None
    ) -> tuple[str, str]:
        digest, key = cls.header_identity(header_name, header_text)
        loaded = store.load_module_unit(key, input_path)
        if loaded is None or loaded[0] != cls.HEADER_BLOB_KIND or loaded[1] != header_text:
            store.store_module_unit(key, cls.HEADER_BLOB_KIND, header_text, input_path)
        return digest, key

    @classmethod
    def load_cached_headers(
        cls,
        record: ModuleUnitRecord,
        store: ModuleUnitStore,
        input_path: str | None,
        out_texts: dict[str, str],
    ) -> bool:
        for hname, hdigest, hkey, _hpure in record.headers:
            if (
                hname in out_texts
                and hashlib.sha256(out_texts[hname].encode("utf-8", errors="surrogatepass")).hexdigest() == hdigest
            ):
                continue
            loaded = store.load_module_unit(hkey, input_path)
            if loaded is None or loaded[0] != cls.HEADER_BLOB_KIND:
                return False
            if hashlib.sha256(loaded[1].encode("utf-8", errors="surrogatepass")).hexdigest() != hdigest:
                return False
            out_texts[hname] = loaded[1]
        return True


@dataclass
class _TemplateScope:
    """A template's own body and the contracts visible at its definition."""

    interface: str
    sources: dict[str, str] = field(default_factory=dict)


class _ShardFacts(TypedDict):
    """Facts shared by unit keys, instance keys and the next incremental build."""

    type_groups: dict[str, str]
    cycles: dict[str, list[str]]
    natives: dict[str, list[str]]
    reach_by_group: dict[str, list[str]]
    reach_by_template: dict[tuple[str, str], list[str]]
    templates: dict[str, list[ClassDecl]]
    template_scopes: dict[str, _TemplateScope]
    active_templates: set[str]
    imported_contracts: dict[str, str]
    qualification: str
    has_base: dict[str, bool]
    shard_class_views: dict[tuple[str, int], list]
    shard_method_views: dict[tuple[str, int], list]
    class_callables_by_symbol: dict[str, list[str]]
    class_fact_by_symbol: dict[str, str]
    method_fact_by_symbol: dict[str, str]
    weak_detach_by_base: dict[str, bool]
    weak_detach_by_group: dict[str, list[str]]
    class_type_arg_rows: dict[str, list[str]]
    method_type_arg_rows: dict[str, list[str]]
    type_argument_groups: dict[str, dict[str, str]]
    shard_program_digests: dict[tuple[str, int], str]
    flags: tuple[str, str, str]


class ModuleShardWork:
    """Collect body weights once for both shard layout and worker dispatch."""

    def __init__(self) -> None:
        self.count = 0
        self.weight = 0
        self.functions: list[int] = []
        self.classes: list[tuple[ClassDecl, list[MethodDecl], list[int]]] = []
        self.generic = False

    def add(self, decl, reachability=None) -> None:
        if not isinstance(decl, (FunctionDecl, ClassDecl)):
            return
        if reachability is not None and not reachability.reaches(decl):
            return
        if getattr(decl, "generic_params", None):
            self.generic = True
        if isinstance(decl, FunctionDecl):
            if decl.body is not None and decl.gpu is None:
                cost = ClassLowerer.method_shard_weight(decl.body)
                self.functions.append(cost)
                self.count += 1
                self.weight += cost
            return
        if decl.is_aspect or decl.generic_params:
            return
        methods: list[MethodDecl] = []
        weights: list[int] = []
        for member in decl.members:
            if not isinstance(member, MethodDecl):
                continue
            if member.generic_params:
                self.generic = True
                continue
            if (
                not member.is_constructor
                and member.name != "__del__"
                and not member.is_abstract
                and member.body is not None
                and member.gpu is None
                and (reachability is None or reachability.reaches_method(decl, member))
            ):
                methods.append(member)
                weights.append(ClassLowerer.method_shard_weight(member.body))
        self.classes.append((decl, methods, weights))
        self.count += len(methods)
        self.weight += sum(weights)

    def shard_count(self, instances: int = 0) -> int:
        if self.count >= 120:
            return max(2, min(ModuleUnitCompiler.MAX_GROUP_SHARDS, self.count // 45))
        if self.count >= 8 and self.weight >= 1200:
            return min(self.count, max(2, min(6, self.weight // 650)))
        if instances >= 32:
            return max(2, min(8, instances // 16))
        return 1

    def place(self, shards: int, plans: dict[int, MethodShardPlan]) -> list[int]:
        if shards == 1:
            return [self.weight]
        loads = [0] * shards
        for decl, methods, weights in self.classes:
            plan = MethodShardPlan.place(methods, weights, loads)
            plans[id(decl)] = plan
            loads = plan.after
        # Free functions are striped independently of the class placement.
        work = loads.copy()
        for ordinal, cost in enumerate(self.functions):
            work[ordinal % shards] += cost
        return work


class ModuleUnitCompiler:
    """Lower, optimize and emit one C unit per group, reusing unchanged units.

    Every stale group is lowered in its own session against the whole analyzed
    program, so a unit's text depends only on its group's inputs. Program facts
    that whole-program lowering reads from every body are combined across
    units. Error clauses from every unit contribute to a program-wide solve.
    Reused units are lowered again if a consulted atom or thunk owner changes.
    """

    MAX_GROUP_SHARDS = 12

    def __init__(
        self,
        lower: Callable[..., IRModule],
        finalize: Callable[[IRModule], None],
        runtime_catalog: RuntimeHelperCatalog,
        freestanding_runtime,
        prepare_facts: Callable[..., tuple[set[str], dict[str, IRModule]]] | None = None,
    ) -> None:
        self._lower = lower
        self._finalize = finalize
        self._runtime_catalog = runtime_catalog
        self._freestanding_runtime = freestanding_runtime
        self._prepare_facts = prepare_facts
        self._workers: InlineModuleUnitWorkers | ForkedModuleUnitWorkers | None = None
        # The compile's target row label, set before any worker forks.
        self._target = ""
        self._stdlib_archive: StdlibArchivePartition | None = None
        self._declarations_native_units: frozenset[str] = frozenset()

    def unavailable_hosted(self) -> frozenset[str]:
        """The hosted names the compile's target row does not declare."""
        return HOSTED_ABI.platform_unavailable_names(self._target)

    @staticmethod
    def module_roots(unit: IRModule) -> tuple[str, ...]:
        """Keep externally visible app storage. Compiler-owned tables follow live references."""
        return tuple(
            sorted(
                {
                    data.name
                    for data in unit.global_decls
                    if not data.is_static and not data.is_extern and not data.name.startswith("__btrc_")
                }
            )
        )

    @staticmethod
    def unit_name(group: str) -> str:
        """A stable output name for a group's unit: its file stem and path hash."""
        stem = group.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].removesuffix(".btrc")
        # Both frontends use ASCII file-safe names and count UTF-8 bytes.
        slug = (
            "".join(
                chr(byte) if 48 <= byte <= 57 or 65 <= byte <= 90 or 97 <= byte <= 122 else "-"
                for byte in stem.encode("utf-8", errors="surrogatepass")
            ).strip("-")
            or "group"
        )
        return f"unit-{slug}-{hashlib.sha256(group.encode('utf-8', errors='surrogatepass')).hexdigest()[:12]}"

    @staticmethod
    def _append_key_field(digest, value: str) -> None:
        encoded = value.encode("utf-8", errors="surrogatepass")
        digest.update(str(len(encoded)).encode("ascii") + b":")
        digest.update(encoded)

    @classmethod
    def _append_source_line(cls, digest, path: str, line: int, text: str) -> None:
        for value in (path, str(line), text):
            cls._append_key_field(digest, value)

    @classmethod
    def _cache_context(
        cls,
        options: CompilerOptions,
        target: str,
        native_defines: Sequence[tuple[str, str]],
        stdlib_archive_digest: str = "",
        *,
        syntax_only: bool = False,
    ) -> str:
        # Parsed interfaces carry source locations, never the output path
        # embedded in a debug C unit. Keep those identities separate.
        debug_output = options.debug and not syntax_only
        digest = hashlib.sha256(b"btrc-module-context-v1\n")
        for flag in (
            debug_output,
            options.dce,
            options.strict_imports,
            options.include_stdlib,
            options.stdlib_strict,
            options.gpu_unchecked,
            options.gpu_metallib,
            options.batch_runtime,
            options.unsafe,
        ):
            cls._append_key_field(digest, "1" if flag else "0")
        for value in (
            options.gpu_target,
            target,
            NativeLinkPlan.output_prefix(options.units_prefix or "") if debug_output else "",
            os.path.abspath(options.generated_c_path) if debug_output and options.generated_c_path else "",
            str(len(native_defines)),
        ):
            cls._append_key_field(digest, value)
        for name, value in sorted(native_defines):
            cls._append_key_field(digest, name)
            cls._append_key_field(digest, value)
        if stdlib_archive_digest:
            cls._append_key_field(digest, "stdlib-archive-v1")
            cls._append_key_field(digest, stdlib_archive_digest)
        cls._append_key_field(digest, "m4-headers-v9")
        cls._append_key_field(digest, "m4-constant-values-v1")
        cls._append_key_field(digest, "m4-native-owners-v1")
        cls._append_key_field(digest, "m4-runtime-visitors-v1")
        cls._append_key_field(digest, "m5-module-roots-v1")
        cls._append_key_field(digest, "m5-stdlib-groups-v6")
        return digest.hexdigest()

    @classmethod
    def _cache_key(cls, context: str, group: str, source: str, program: str) -> str:
        digest = hashlib.sha256(b"btrc-module-unit-v9\n")
        for value in (context, group, source, program):
            cls._append_key_field(digest, value)
        return digest.hexdigest()

    @classmethod
    def _group_sources(cls, source: ResolvedSource, groups: CompilationGroups) -> tuple[dict[str, str], dict[str, int]]:
        """Digest each group's resolved lines with their original positions; count them."""
        digests: dict[str, hashlib._Hash] = {}
        counts: dict[str, int] = {}
        membership: dict[str, tuple[str, str]] = {}
        for (path, line), text in zip(source.source_positions, source.user_source.split("\n"), strict=False):
            if path not in membership:
                membership[path] = groups.group_of(path), SourceDependencyGraph.canonical_file(path)
            owner, canonical = membership[path]
            if owner not in digests:
                digests[owner] = hashlib.sha256()
            counts[owner] = counts.get(owner, 0) + 1
            cls._append_source_line(digests[owner], canonical, line, text)
        if source.qualified_names:
            for digest in digests.values():
                cls._append_key_field(digest, source.qualified_names)
        return {name: digest.hexdigest() for name, digest in digests.items()}, counts

    _PROGRAM_FACT_SECTIONS = (
        "files",
        "realtime",
        "class-views",
        "method-views",
        "classes",
        "methods",
        "callable-policy",
        "callables",
        "stdlib",
        "method-names",
        "unreached",
        "reached",
    )

    @staticmethod
    def _fact_row(values: Sequence[str]) -> str:
        return "".join(f"{len(value.encode('utf-8'))}:{value}" for value in values)

    @classmethod
    def program_facts_digest(cls, sections: dict[str, list[str]]) -> str:
        digest = hashlib.sha256(b"btrc-module-program-v1\n")
        for name in cls._PROGRAM_FACT_SECTIONS:
            values = sections[name]
            for value in (name, str(len(values)), *values):
                cls._append_key_field(digest, value)
        return digest.hexdigest()

    @classmethod
    def scoped_program_identity(cls, interface: str, program: str) -> str:
        digest = hashlib.sha256(b"btrc-module-program-scope-v1\n")
        for value in (interface, program):
            cls._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def _class_declarations(analyzed) -> tuple[dict[str, ClassDecl], dict[int, ClassDecl]]:
        """The program's classes by name, and each method's declaring class."""
        classes: dict[str, ClassDecl] = {}
        method_owners: dict[int, ClassDecl] = {}
        for declaration in analyzed.program.declarations:
            if isinstance(declaration, ClassDecl):
                classes.setdefault(declaration.name, declaration)
                for member in declaration.members:
                    if isinstance(member, MethodDecl):
                        method_owners[id(member)] = declaration
        return classes, method_owners

    @staticmethod
    def _merged_methods(name: str, classes: Mapping[str, ClassDecl]) -> list[MethodDecl]:
        """A class's methods with inherited ones first, each name at its first position."""
        merged: dict[str, MethodDecl] = {}
        visited: set[str] = set()

        def collect(current: str) -> None:
            declaration = classes.get(current)
            if declaration is None or current in visited:
                return
            visited.add(current)
            if declaration.parent:
                collect(declaration.parent)
            for member in declaration.members:
                if isinstance(member, MethodDecl) and not member.is_constructor and member.name != "__del__":
                    merged[member.name] = member

        collect(name)
        return list(merged.values())

    @classmethod
    def hierarchy_row(cls, declaration: object) -> str:
        """Inheritance can change dispatch in a group that does not import this declaration."""
        if not isinstance(declaration, (ClassDecl, InterfaceDecl)):
            return ""
        interfaces = declaration.interfaces if isinstance(declaration, ClassDecl) else ()
        if not declaration.parent and not interfaces:
            return ""
        fields = [declaration.name, declaration.parent or "", ",".join(interfaces)]
        if isinstance(declaration, ClassDecl) and declaration.parent_generic_args:
            renderer = AstCanonicalRenderer.position_free_renderer()
            fields.extend(renderer.render(arg) for arg in declaration.parent_generic_args)
        return "@bases:" + cls._fact_row(fields)

    @staticmethod
    def _class_needs_weak_detach(analyzed, class_name: str) -> bool:
        targets = analyzed.weak_target_bases
        if not targets:
            return False
        seen: set[str] = set()
        pending = [class_name]
        while pending:
            cur = pending.pop()
            if cur in seen:
                continue
            seen.add(cur)
            if cur in targets:
                return True
            info = analyzed.class_table.get(cur)
            if info is not None:
                if info.parent:
                    pending.append(info.parent)
                pending.extend(info.interfaces)
            else:
                iface = analyzed.interface_table.get(cur)
                if iface is not None and iface.parent:
                    pending.append(iface.parent)
        return False

    @classmethod
    def _weak_detach_row(cls, analyzed, name: str) -> str:
        return f"{name}:{int(cls._class_needs_weak_detach(analyzed, name))}"

    @classmethod
    def weak_detach_rows(cls, analyzed, declarations: Iterable[object]) -> list[str]:
        """Key each concrete destructor by the weak references it must detach."""
        return sorted(
            cls._weak_detach_row(analyzed, decl.name)
            for decl in declarations
            if isinstance(decl, ClassDecl) and not decl.generic_params and not decl.is_aspect
        )

    @staticmethod
    def _argument_name(base: str) -> str:
        return base.partition(" ")[2] if base.startswith(("struct ", "union ")) else base

    @staticmethod
    def _collect_type_names(type_exprs: Iterable[TypeExpr], out: list[str]) -> None:
        pending = list(type_exprs)
        while pending:
            expr = pending.pop()
            if expr is None:
                continue
            if expr.base:
                out.append(ModuleUnitCompiler._argument_name(expr.base))
            if expr.generic_args:
                pending.extend(expr.generic_args)

    @staticmethod
    def _header_type_digests(header: str, ordered: list[str] | None = None) -> dict[str, list[str]]:
        """Extract per-type canonical declaration digests from a pre-analysis group header."""
        result: dict[str, list[str]] = {}
        if not header.startswith(ProgramInterface.HEADER):
            return result
        content = header[len(ProgramInterface.HEADER) :].encode("utf-8")
        offset = 0
        total = len(content)
        while offset < total:
            colon = content.find(b":", offset)
            if colon < 0:
                return {}
            raw = content[offset:colon]
            if not raw or len(raw) > 10 or raw.startswith(b"0") or not raw.isdigit():
                return {}
            size = int(raw)
            offset = colon + 1
            if size > total - offset:
                return {}
            entry_bytes = content[offset : offset + size]
            offset += size
            try:
                entry = entry_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return {}
            name = ""
            for prefix in (
                '(ClassDecl\n  name="',
                '(StructDecl\n  name="',
                '(EnumDecl\n  name="',
                '(RichEnumDecl\n  name="',
                '(InterfaceDecl\n  name="',
            ):
                if entry.startswith(prefix):
                    end = entry.find('"', len(prefix))
                    if end > len(prefix):
                        name = entry[len(prefix) : end]
                    break
            if not name and entry.startswith("(TypedefDecl\n"):
                marker = '\n  alias="'
                pos = entry.rfind(marker)
                if pos >= 0:
                    start = pos + len(marker)
                    end = entry.find('"', start)
                    if end > start:
                        name = entry[start:end]
            if name or ordered is not None:
                digest = hashlib.sha256(entry_bytes).hexdigest()
                if name:
                    result.setdefault(name, []).append(digest)
                if ordered is not None:
                    ordered.append(digest)
        return result

    @classmethod
    def _type_arg_rows(
        cls,
        type_exprs: Iterable[TypeExpr],
        extra_names: Iterable[str],
        type_groups: Mapping[str, str],
        type_decls: Mapping[str, list[object]],
        cyclable_types: frozenset[str],
        interfaces: ProgramInterface,
        group_header_memo: dict[str, dict[str, list[str]]],
        interface_renderer: AstCanonicalRenderer,
        digest_memo: dict[str, str],
        layout_rows: dict[tuple[str, ...], list[str]],
    ) -> list[str]:
        pending: list[str] = list(extra_names)
        cls._collect_type_names(type_exprs, pending)
        # Within one frozen declaration table the layout closure depends only
        # on the named roots. Argument order, primitives and pointer depth
        # remain in the separate specialization fact.
        if len(pending) > 1:
            pending = sorted({name for name in pending if name in type_decls})
        if not pending or pending[0] not in type_decls:
            return []
        roots = tuple(pending)
        if roots in layout_rows:
            return layout_rows[roots]
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            if not name or name in seen:
                continue
            seen.add(name)
            decls = type_decls.get(name)
            if not decls:
                continue
            for decl in decls:
                if isinstance(decl, ClassDecl):
                    if decl.parent:
                        pending.append(decl.parent)
                    if decl.parent_generic_args:
                        cls._collect_type_names(decl.parent_generic_args, pending)
                    for iface in decl.interfaces:
                        pending.append(iface)
                    # Follow embedded values without walking the object graph.
                    for member in decl.members:
                        if not isinstance(member, FieldDecl) or member.access == "class" or member.type.pointer_depth:
                            continue
                        base = cls._argument_name(member.type.base)
                        if any(isinstance(d, (StructDecl, TypedefDecl)) for d in type_decls.get(base, ())):
                            pending.append(base)
                elif isinstance(decl, InterfaceDecl):
                    if decl.parent:
                        pending.append(decl.parent)
                elif isinstance(decl, TypedefDecl):
                    if decl.original is not None:
                        cls._collect_type_names((decl.original,), pending)
                elif isinstance(decl, StructDecl):
                    # A specialization can read an inner field without naming
                    # its record. Include that layout and its owner in the key.
                    fields = list(decl.fields)
                    while fields:
                        member = fields.pop()
                        if isinstance(member, AnonymousMember):
                            fields.extend(member.fields)
                        elif isinstance(member, FieldDef):
                            cls._collect_type_names((member.type,), pending)
        rows: list[str] = []
        for name in sorted(seen):
            decls = type_decls.get(name)
            if not decls:
                continue
            owner = type_groups.get(name, "")
            digest = digest_memo.get(name)
            if digest is None:
                header_digests: list[str] | None = None
                if owner:
                    parsed = group_header_memo.get(owner)
                    if parsed is None:
                        parsed = cls._header_type_digests(interfaces.group_header(owner))
                        group_header_memo[owner] = parsed
                    header_digests = parsed.get(name)
                if header_digests:
                    digest = hashlib.sha256(cls._fact_row(header_digests).encode("utf-8")).hexdigest()
                else:
                    rendered = [hashlib.sha256(interface_renderer.render(d).encode("utf-8")).hexdigest() for d in decls]
                    digest = hashlib.sha256(cls._fact_row(rendered).encode("utf-8")).hexdigest()
                digest_memo[name] = digest
            cyc = "1" if name in cyclable_types else "0"
            # Two apps can give the same name and layout to different records.
            # Keep the layout digest for scoped edits, and bind its provenance
            # separately for generated instance C and headers.
            native = interfaces.group_natives.get(owner, "") if owner else ""
            rows.append(f"{name}:{cyc}:{digest}:" + cls._fact_row((owner, native)))
        layout_rows[roots] = rows
        return rows

    @classmethod
    def _instance_cache_key(
        cls,
        context: str,
        fragment_kind: str,
        symbol: str,
        owner_group: str,
        owner_source: str,
        scoped_interface: str,
        flags: tuple[str, str, str],
        weak_detach: bool,
        fact_row: str,
        callables: Sequence[str],
        reach_rows: Sequence[str],
        cycle_rows: Sequence[str],
        type_arg_rows: Sequence[str],
    ) -> str:
        digest = hashlib.sha256(b"btrc-generic-instance-v1\n")
        for value in (
            context,
            fragment_kind,
            symbol,
            owner_group,
            owner_source,
            scoped_interface,
            *flags,
            "1" if weak_detach else "0",
            fact_row,
        ):
            cls._append_key_field(digest, value)
        for section in (callables, reach_rows, cycle_rows, type_arg_rows):
            cls._append_key_field(digest, str(len(section)))
            for value in section:
                cls._append_key_field(digest, value)
        return digest.hexdigest()

    @classmethod
    def _base_cache_key(
        cls,
        context: str,
        owner_group: str,
        shard_index: int,
        shard_count: int,
        owner_source: str,
        scoped_interface: str,
        flags: tuple[str, str, str],
        reach_rows: Sequence[str],
        cycle_rows: Sequence[str],
        native_rows: Sequence[str],
        weak_detach_rows: Sequence[str],
    ) -> str:
        digest = hashlib.sha256(b"btrc-generic-base-v1\n")
        for value in (
            context,
            owner_group,
            str(shard_index),
            str(shard_count),
            owner_source,
            scoped_interface,
            *flags,
        ):
            cls._append_key_field(digest, value)
        for section in (reach_rows, cycle_rows, native_rows, weak_detach_rows):
            cls._append_key_field(digest, str(len(section)))
            for value in section:
                cls._append_key_field(digest, value)
        return digest.hexdigest()

    @staticmethod
    def _scoped_cycles(dependencies: Iterable[str], cycle_rows: Mapping[str, Sequence[str]]) -> list[str]:
        return sorted(row for group in dependencies for row in cycle_rows.get(group, ()))

    @classmethod
    def _shard_program_digest(
        cls,
        flags: tuple[str, str, str],
        reach: Sequence[str],
        cycles: Sequence[str],
        natives: Sequence[str],
        class_symbols: Sequence[str] = (),
        method_symbols: Sequence[str] = (),
        classes: Sequence[str] = (),
        methods: Sequence[str] = (),
        callables: Sequence[str] = (),
        weak_detach: Sequence[str] = (),
        type_args: Sequence[str] = (),
    ) -> str:
        digest = hashlib.sha256(b"btrc-module-shard-program-v1\n")
        for value in flags:
            cls._append_key_field(digest, value)
        for section in (
            class_symbols,
            method_symbols,
            classes,
            methods,
            callables,
            weak_detach,
            reach,
            cycles,
            natives,
            type_args,
        ):
            cls._append_key_field(digest, str(len(section)))
            for value in section:
                cls._append_key_field(digest, value)
        return digest.hexdigest()

    @classmethod
    def non_generic_shard_digest(
        cls,
        group: str,
        dependencies: Iterable[str],
        shard_flags: tuple[str, str, str],
        reach_rows: Mapping[str, Sequence[str]],
        cycle_rows: Mapping[str, Sequence[str]],
        native_rows: Mapping[str, Sequence[str]],
        weak_detach_rows: Sequence[str],
    ) -> str:
        """Rebuild a shard's program digest when it owns no generic instances."""
        return cls._shard_program_digest(
            shard_flags,
            reach_rows.get(group, ()),
            cls._scoped_cycles(dependencies, cycle_rows),
            native_rows.get(group, ()),
            weak_detach=weak_detach_rows,
        )

    @classmethod
    def _prepare_shard_facts(
        cls,
        analyzed,
        facts: ProgramLoweringFacts,
        source: ResolvedSource,
        groups: CompilationGroups,
        dependencies: Mapping[str, frozenset[str]],
        interfaces: ProgramInterface,
        visitors: set[str] | frozenset[str],
        archive_digest: str,
        group_shards: Mapping[str, int],
        header_index: ModularHeaderIndex,
        debug: bool,
    ) -> _ShardFacts:
        """Compute per-shard and per-instance semantic facts and digests.

        Generic specializations are assigned to shards by deterministic hash
        of their mangled symbol (``instance_shard``), so adding one instance
        changes only its own shard's digest while leaving sibling shards intact.
        """
        renderer = AstCanonicalRenderer.position_free_renderer()
        interface_renderer = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)
        identity = TypeIdentity()

        def arguments(values) -> list[str]:
            return [str(len(values)), *(renderer.render(value) for value in values)]

        classes, method_owners = cls._class_declarations(analyzed)
        bases: set[str] = set()
        cycles: dict[str, list[str]] = {}
        weak_detach_by_group: dict[str, list[str]] = {}
        natives: dict[str, list[str]] = {}
        reach_by_group: dict[str, list[str]] = {}
        reach_by_template: dict[tuple[str, str], list[str]] = {}
        templates: dict[str, list[ClassDecl]] = {}
        has_base: dict[str, bool] = {}
        type_groups: dict[str, str] = {}
        type_decls: dict[str, list[object]] = {}
        cyclable_types: set[str] = set()
        group_header_memo: dict[str, dict[str, list[str]]] = {}
        type_digest_memo: dict[str, str] = {}
        layout_rows: dict[tuple[str, ...], list[str]] = {}

        def group_of(declaration: object) -> str:
            return groups.group_of(getattr(declaration, "source_file", None)) if declaration is not None else ""

        seen_adapters: set[str] = set()
        seen_constants: set[str] = set()
        for declaration in source.native_declarations:
            stamp = getattr(declaration, "source_file", None)
            if not isinstance(stamp, NativeHeaderSource):
                continue
            name = getattr(declaration, "name", "")
            emits = isinstance(declaration, ClassDecl) and not stamp.coalesced and not stamp.invocation
            if (
                isinstance(declaration, VarDeclStmt)
                and (stamp.language in ("objective-c", "c++") or name in analyzed.native_owned_globals)
                and name not in seen_constants
            ):
                seen_constants.add(name)
                emits = emits or declaration.initializer is None
            if isinstance(declaration, FunctionDecl) and stamp.call_contract is not None and name not in seen_adapters:
                seen_adapters.add(name)
                emits = True
            owner = ProgramInterface.native_owner(declaration, groups)
            if owner:
                if name:
                    type_groups.setdefault(name, owner)
                alias = getattr(declaration, "alias", None)
                if isinstance(alias, str) and alias:
                    type_groups.setdefault(alias, owner)
                if emits:
                    natives.setdefault(owner, []).append(f"{stamp.language}:{stamp.header}:{name}")
                    has_base[owner] = True

        plan = facts.stdlib_reachability
        for declaration in analyzed.program.declarations:
            if isinstance(declaration, (ClassDecl, StructDecl, EnumDecl, RichEnumDecl, InterfaceDecl)):
                if declaration.name:
                    type_decls.setdefault(declaration.name, []).append(declaration)
            elif isinstance(declaration, TypedefDecl) and declaration.alias:
                type_decls.setdefault(declaration.alias, []).append(declaration)
            if isinstance(getattr(declaration, "source_file", None), NativeHeaderSource):
                continue
            owner = group_of(declaration)
            if not owner:
                continue
            if isinstance(declaration, (ClassDecl, StructDecl, EnumDecl, RichEnumDecl, InterfaceDecl)):
                if declaration.name:
                    type_groups.setdefault(declaration.name, owner)
            elif isinstance(declaration, TypedefDecl) and declaration.alias:
                type_groups.setdefault(declaration.alias, owner)
            if (
                not debug
                and isinstance(declaration, ClassDecl)
                and not declaration.is_aspect
                and not declaration.parent
                and (
                    declaration.generic_params
                    or any(isinstance(member, MethodDecl) and member.generic_params for member in declaration.members)
                )
            ):
                templates.setdefault(owner, []).append(declaration)
            if isinstance(declaration, ClassDecl) and not declaration.generic_params and not declaration.is_aspect:
                visited = f"__btrc_arc_visit_{declaration.name}" in visitors
                if visited:
                    cyclable_types.add(declaration.name)
                cycles.setdefault(owner, []).append(f"{declaration.name}:{'1' if visited else '0'}")
                weak_detach_by_group.setdefault(owner, []).append(cls._weak_detach_row(analyzed, declaration.name))
            hierarchy = cls.hierarchy_row(declaration)
            if hierarchy:
                cycles.setdefault(owner, []).append(hierarchy)
                if declaration.parent:
                    bases.add(declaration.parent)
                if isinstance(declaration, ClassDecl):
                    bases.update(declaration.interfaces)
            if isinstance(declaration, PreprocessorDirective):
                if ".c" in declaration.text:
                    has_base[owner] = True
            elif isinstance(declaration, VarDeclStmt):
                has_base[owner] = True
            elif (
                isinstance(declaration, (EnumDecl, RichEnumDecl, FunctionDecl, TypedefDecl, StructDecl))
                or (isinstance(declaration, InterfaceDecl) and not declaration.generic_params)
                or (isinstance(declaration, ClassDecl) and not declaration.generic_params and not declaration.is_aspect)
            ):
                if plan is None or plan.reaches(declaration):
                    has_base[owner] = True
            if plan is None or not StdlibReachability.is_prunable_declaration(declaration):
                continue
            reached = plan.reaches(declaration)
            decl_name = getattr(declaration, "name", "") or ""
            decl_row = f"d:{decl_name}:{'1' if reached else '0'}"
            reach_by_group.setdefault(owner, []).append(decl_row)
            if isinstance(declaration, ClassDecl):
                tmpl_rows = reach_by_template.setdefault((owner, declaration.name), [])
                tmpl_rows.append(decl_row)
                if reached:
                    for member in declaration.members:
                        if isinstance(member, MethodDecl):
                            flag = "1" if plan.reaches_method(declaration, member) else "0"
                            row = f"m:{declaration.name}.{member.name}:{flag}"
                            reach_by_group[owner].append(row)
                            tmpl_rows.append(row)
                    if declaration.parent and declaration.parent in classes:
                        for member in cls._merged_methods(declaration.parent, classes):
                            flag = "1" if plan.reaches_method(declaration, member) else "0"
                            row = f"i:{declaration.name}.{member.name}:{flag}"
                            reach_by_group[owner].append(row)
                            tmpl_rows.append(row)

        # A downstream subclass changes the ARC helper selected by every
        # user of its base, including generic fragments lowered in other groups.
        if bases:
            metadata = CycleMetadata(analyzed, ManagedValueSemantics(analyzed, identity), identity)
            for name, base in sorted(metadata.inherited_visitors(bases).items()):
                if owner := type_groups.get(base):
                    cycles.setdefault(owner, []).append("@visitor:" + name)

        class_callables_by_symbol: dict[str, list[str]] = {}
        active_templates: set[str] = set()
        if facts.class_views is None or facts.method_views is None:
            # A partial plan cannot establish that any template is inactive.
            active_templates.update(decl.name for decls in templates.values() for decl in decls)
        for key, instances in analyzed.generic_class_callable_instances.items():
            template = classes.get(key.owner)
            if template is None or not template.generic_params:
                continue
            for instance in instances:
                active_templates.add(key.owner)
                sym = identity.specialization_symbol(key.owner, instance)
                class_callables_by_symbol.setdefault(sym, []).append(
                    cls._fact_row([key.owner, key.kind, key.name, *arguments(instance)])
                )
        for rows in class_callables_by_symbol.values():
            rows.sort()

        shard_class_views: dict[tuple[str, int], list] = {}
        shard_method_views: dict[tuple[str, int], list] = {}
        class_fact_by_symbol: dict[str, str] = {}
        method_fact_by_symbol: dict[str, str] = {}
        weak_detach_by_base: dict[str, bool] = {}

        for view in facts.class_views or ():
            active_templates.add(view.base_name)
            owner = group_of(view.declaration)
            if not owner:
                continue
            shards = group_shards.get(owner, 1)
            shard = ProgramLoweringFacts.instance_shard(view.symbol, shards)
            shard_class_views.setdefault((owner, shard), []).append(view)
            class_fact_by_symbol[view.symbol] = cls._fact_row(
                [
                    view.base_name,
                    *arguments(view.type_arguments),
                    *header_index.instance_inputs("class", view.symbol, owner),
                ]
            )
            if view.base_name not in weak_detach_by_base:
                weak_detach_by_base[view.base_name] = cls._class_needs_weak_detach(analyzed, view.base_name)

        for view in facts.method_views or ():
            active_templates.add(view.owner_name)
            owner = group_of(method_owners.get(id(view.declaration)))
            if not owner:
                continue
            shards = group_shards.get(owner, 1)
            shard = ProgramLoweringFacts.instance_shard(view.symbol, shards)
            shard_method_views.setdefault((owner, shard), []).append(view)
            split = len(view.type_arguments) - len(view.declaration.generic_params)
            class_args = view.type_arguments[:split]
            method_args = view.type_arguments[split:]
            method_fact_by_symbol[view.symbol] = cls._fact_row(
                [
                    view.owner_name,
                    view.declaration.name,
                    *arguments(class_args),
                    *arguments(method_args),
                    *header_index.instance_inputs("method", view.symbol, owner),
                ]
            )

        cyclable_frozen = frozenset(cyclable_types)
        flags = ("1" if analyzed.realtime_safe_callables else "0", "1" if plan is not None else "0", archive_digest)
        shard_program_digests: dict[tuple[str, int], str] = {}
        class_type_arg_rows: dict[str, list[str]] = {}
        method_type_arg_rows: dict[str, list[str]] = {}
        for group in groups.names():
            shards = group_shards.get(group, 1)
            base_deps = dependencies.get(group, frozenset({group}))
            cy_rows = cls._scoped_cycles(base_deps, cycles)
            base_weak_rows = weak_detach_by_group.get(group, [])
            base_weak_rows.sort()
            for shard in range(shards):
                c_views = shard_class_views.get((group, shard), ())
                m_views = shard_method_views.get((group, shard), ())
                cv_rows: list[str] = []
                cl_rows: list[str] = []
                ca_rows: list[str] = []
                wd_bases: set[str] = set()
                ta_set: set[str] = set()
                for view in c_views:
                    cv_rows.append(view.symbol)
                    cl_rows.append(class_fact_by_symbol[view.symbol])
                    ca_rows.extend(class_callables_by_symbol.get(view.symbol, ()))
                    wd_bases.add(view.base_name)
                    rows = cls._type_arg_rows(
                        view.type_arguments,
                        (),
                        type_groups,
                        type_decls,
                        cyclable_frozen,
                        interfaces,
                        group_header_memo,
                        interface_renderer,
                        type_digest_memo,
                        layout_rows,
                    )
                    class_type_arg_rows[view.symbol] = rows
                    ta_set.update(rows)
                mv_rows: list[str] = []
                me_rows: list[str] = []
                for view in m_views:
                    mv_rows.append(view.symbol)
                    me_rows.append(method_fact_by_symbol[view.symbol])
                    rows = cls._type_arg_rows(
                        view.type_arguments,
                        (view.owner_name,),
                        type_groups,
                        type_decls,
                        cyclable_frozen,
                        interfaces,
                        group_header_memo,
                        interface_renderer,
                        type_digest_memo,
                        layout_rows,
                    )
                    method_type_arg_rows[view.symbol] = rows
                    ta_set.update(rows)
                cl_rows.sort()
                me_rows.sort()
                ca_rows.sort()
                wd_rows = [f"{b}:{'1' if weak_detach_by_base.get(b, False) else '0'}" for b in sorted(wd_bases)]
                wd_rows.extend(base_weak_rows)
                ta_rows = sorted(ta_set)
                shard_program_digests[(group, shard)] = cls._shard_program_digest(
                    flags,
                    reach_by_group.get(group, ()),
                    cy_rows,
                    natives.get(group, ()),
                    cv_rows,
                    mv_rows,
                    cl_rows,
                    me_rows,
                    ca_rows,
                    wd_rows,
                    ta_rows,
                )

        # Keep the exact dependencies used for instance keys, including
        # inherited and embedded layouts not spelled in a generic call.
        argument_groups: dict[str, dict[str, str]] = {}
        for name, digest in type_digest_memo.items():
            if owner := type_groups.get(name):
                argument_groups.setdefault(owner, {})[name] = digest

        return {
            "type_groups": type_groups,
            "cycles": cycles,
            "natives": natives,
            "reach_by_group": reach_by_group,
            "reach_by_template": reach_by_template,
            "templates": templates,
            "template_scopes": {},
            "active_templates": active_templates,
            "imported_contracts": {},
            "qualification": hashlib.sha256(source.qualified_names.encode("utf-8")).hexdigest() if templates else "",
            "has_base": has_base,
            "shard_class_views": shard_class_views,
            "shard_method_views": shard_method_views,
            "class_callables_by_symbol": class_callables_by_symbol,
            "class_fact_by_symbol": class_fact_by_symbol,
            "method_fact_by_symbol": method_fact_by_symbol,
            "weak_detach_by_base": weak_detach_by_base,
            "weak_detach_by_group": weak_detach_by_group,
            "class_type_arg_rows": class_type_arg_rows,
            "method_type_arg_rows": method_type_arg_rows,
            "type_argument_groups": argument_groups,
            "shard_program_digests": shard_program_digests,
            "flags": flags,
        }

    @staticmethod
    def _plan_shards(
        analyzed,
        groups: CompilationGroups,
        facts: ProgramLoweringFacts,
        parallel: bool,
        restored: Mapping[str, int] | None = None,
    ) -> tuple[dict[str, int], dict[str, int], dict[str, list[int]]]:
        """Deterministically partition large compilation groups into balanced shards."""
        bodies: dict[str, ModuleShardWork] = {}
        gen_plans: dict[str, int] = {}
        for d in analyzed.program.declarations:
            if not isinstance(d, (ClassDecl, FunctionDecl)):
                continue
            source_file = getattr(d, "source_file", None)
            if isinstance(source_file, NativeHeaderSource):
                continue
            group = groups.group_of(source_file)
            if not group or (restored and group in restored):
                continue
            if group not in bodies:
                bodies[group] = ModuleShardWork()
            bodies[group].add(d, facts.stdlib_reachability)
        for view in facts.class_views or ():
            group = groups.group_of(getattr(view.declaration, "source_file", None))
            if group:
                gen_plans[group] = gen_plans.get(group, 0) + 1
        # A method view counts toward the group of the class declaring the method.
        _, method_owners = ModuleUnitCompiler._class_declarations(analyzed)
        for view in facts.method_views or ():
            owner = method_owners.get(id(view.declaration))
            group = groups.group_of(owner.source_file) if owner is not None else ""
            if group:
                gen_plans[group] = gen_plans.get(group, 0) + 1
        group_shards: dict[str, int] = {}
        group_work: dict[str, list[int]] = {}
        for group in groups.names():
            if restored and group in restored:
                group_shards[group] = restored[group]
                continue
            work = bodies.get(group) or ModuleShardWork()
            shards = work.shard_count(gen_plans.get(group, 0))
            group_shards[group] = shards
            costs = work.place(shards, facts.method_shards)
            if parallel:
                group_work[group] = costs
        return group_shards, gen_plans, group_work

    def compile(
        self,
        analyzed,
        source: ResolvedSource,
        filename: str,
        options: CompilerOptions,
        *,
        split_source_spaces: bool,
        interface_digest: str,
        interfaces: ProgramInterface,
        stdlib_archive: StdlibArchivePartition | None = None,
        store: ModuleUnitStore | None = None,
        input_path: str | None = None,
        profile: dict[str, float] | None = None,
        timed: Callable[[dict[str, float] | None, str, float], None] | None = None,
        prebuilt_shards: Mapping[str, int] | None = None,
    ) -> ModuleUnitBuild:
        if not interface_digest:
            raise CodegenError("module units require a pre-analysis interface snapshot")
        store = store or DisabledModuleUnitStore()
        timed = timed or (lambda _profile, _label, _start: None)
        self._target = source.native_plan.target.label
        self._native_defines = source.native_plan.preprocessor_definitions()
        self._stdlib_archive = stdlib_archive
        source_map = source.source_map(split_spaces=split_source_spaces)
        groups = interfaces.inputs.groups
        facts = ProgramLoweringFacts()
        start = time.perf_counter()
        if self._prepare_facts is None:
            raise CodegenError("module units require prepare_facts callback")
        visitors, native_sidecars = self._prepare_facts(
            analyzed, filename, options, source_map, groups, facts, native_defines=self._native_defines
        )
        self._declarations_native_units = frozenset(native_sidecars)
        # The program unit is always lowered: it owns unowned declarations,
        # carries the combined ObjC/C++ native sidecars, and gathers every
        # helper any unit uses, which the runtime unit defines.
        program_facts = ModuleLoweringFacts()
        program_unit = self.lower_group(
            analyzed,
            filename,
            options,
            source_map,
            groups,
            CompilationGroups.PROGRAM,
            facts,
            unit_facts=program_facts,
        )
        raw_program_preproc = tuple(ModularHeaderIndex._peek_source_directives(program_unit))
        base_unit_preprocessor = tuple(program_unit.preprocessor_decls)
        program_unit.native_units.update(native_sidecars)
        if stdlib_archive is not None:
            stdlib_archive.partition(program_unit)
        dependencies = interfaces.inputs.reached
        header_index = ModularHeaderIndex(
            analyzed,
            source,
            groups,
            facts,
            dependencies,
            self._native_defines,
            freestanding=options.freestanding,
            stdlib_archive=stdlib_archive,
            program_unit_directives=raw_program_preproc,
        )
        prog_hdr_mod, prog_hdr_provided, prog_hdr_exported, prog_hdr_empty = header_index.extract_header_ir(
            program_unit
        )
        prog_hdr_syms = frozenset().union(*prog_hdr_provided) | frozenset(
            desc.entry for desc in prog_hdr_mod.gpu_descriptors if desc.entry
        )
        prog_hdr_structs = frozenset(prog_hdr_provided[0] | prog_hdr_provided[5])
        header_index.set_program_header_symbols(prog_hdr_syms, not prog_hdr_empty, prog_hdr_structs)
        program_graph = ModuleUnitGraph.from_unit(program_unit, program_facts)
        program_rules, program_raises, program_mentions = self.error_inputs(program_unit, "unit-program")
        program_releases = IROptimizer.releases_cyclable_values(program_unit)
        archive_digest = stdlib_archive.digest if stdlib_archive is not None else ""
        group_sources, group_lines = interfaces.inputs.digests, interfaces.inputs.line_counts
        context = self._cache_context(options, source.native_plan.target.label, self._native_defines, archive_digest)
        # Elided blocks have no statement weights. Use the producer's layout
        # and require a complete set of checked unit keys for that layout.
        group_shards, group_class_plans, group_work = self._plan_shards(
            analyzed, groups, facts, options.module_jobs > 1, prebuilt_shards
        )
        shard_facts = self._prepare_shard_facts(
            analyzed,
            facts,
            source,
            groups,
            dependencies,
            interfaces,
            visitors,
            archive_digest,
            group_shards,
            header_index,
            options.debug,
        )
        shard_programs = shard_facts["shard_program_digests"]
        shard_class_views = shard_facts["shard_class_views"]
        shard_method_views = shard_facts["shard_method_views"]
        prologue_digest = header_index.prologue_digest()
        header_texts: dict[str, str] = {}
        states: list[_GroupState] = []
        for name in groups.names():
            shards = group_shards.get(name, 1)
            base_lines = group_lines.get(name, 0)
            gen_weight = group_class_plans.get(name, 0) * 120
            shard_weight = (base_lines + gen_weight) // shards
            work = None if prebuilt_shards and name in prebuilt_shards else group_work.get(name)
            base_scoped_interface = interfaces.scoped_digest(dependencies.get(name, frozenset({name})))
            for shard in range(shards):
                state_name = name if shard == 0 else f"{name}#shard:{shard}"
                key_group = f"{name}#shard:{shard}/{shards}" if shards > 1 else name
                program_identity = self.scoped_program_identity(base_scoped_interface, shard_programs[(name, shard)])
                identity = self._cache_key(context, key_group, group_sources.get(name, ""), program_identity)
                has_frags = bool(shard_class_views.get((name, shard))) or bool(shard_method_views.get((name, shard)))
                state = _GroupState(
                    state_name,
                    identity,
                    scoped_identity=program_identity,
                    base_group=name,
                    shard_index=shard,
                    shard_count=shards,
                    lines=shard_weight,
                    work=work[shard] if work else 0,
                    error_group=self.unit_name(state_name),
                    has_fragments=has_frags,
                )
                payload = store.load_module_artifacts(identity, input_path)
                state.record = (
                    ModuleUnitRecord.from_text(payload.record, payload.text, state_name)
                    if payload is not None
                    else None
                )
                if state.record is not None and (
                    payload.interface_header != interfaces.group_header(name)
                    or payload.link_plan_fragment
                    != NativeLinkPlan.module_fragment(self.unit_name(state_name), state.record.text, state.record.kept)
                ):
                    state.record = None
                check_seed = (
                    state.record is not None
                    and state.record.declaration_table != header_index.group_prologue_digest(name)
                )
                if (
                    state.record is not None
                    and state.record.uses_program_header
                    and not header_index.has_program_header
                ):
                    state.record = None
                # A unit that copied another group's bodies or positions is exact
                # only while that group's source is unchanged.
                if state.record is not None and any(
                    group_sources.get(group) != digest for group, digest in state.record.consulted_sources.items()
                ):
                    state.record = None
                if state.record is not None and not ModularHeaderIndex.load_cached_headers(
                    state.record, store, input_path, header_texts
                ):
                    state.record = None
                if (
                    state.record is not None
                    and check_seed
                    and not header_index.accepts_seed_prologue(name, state.record, header_texts)
                ):
                    state.record = None
                if state.record is None and state.has_fragments:
                    self._expand_shard(
                        state,
                        context,
                        shard_facts,
                        dependencies,
                        interfaces,
                        group_sources,
                        header_index,
                        header_texts,
                        store,
                        input_path,
                    )
                states.append(state)

        lowering = (analyzed, filename, options, source_map, groups, facts)
        local = ModuleUnitWorker(self, lowering, header_index)
        self._workers = None
        lowered: set[str] = set()
        groups_with_header: frozenset[str] = frozenset()
        empty_groups: frozenset[str] = frozenset()
        pkg_headers_map: dict[str, tuple[str, ...]] = {}
        upstream_pkg_headers: dict[str, tuple[str, ...]] = {}
        try:
            while True:
                active = self._active_states(states)
                to_lower = [state for state in active if state.record is None and not state.stale]
                if to_lower:
                    if prebuilt_shards:
                        missing = [state for state in to_lower if state.base_group in prebuilt_shards]
                        if missing:
                            if profile is not None:
                                for state in missing:
                                    profile[f"prebuilt-stdlib-miss={self.unit_name(state.name)}"] = 0.0
                            raise PrebuiltMiss(frozenset(state.base_group for state in missing))
                    self._lower_groups(self._pool(local, lowering, header_index, options, len(to_lower)), to_lower)
                    lowered.update(state.name for state in to_lower)
                stale = [state for state in active if state.stale]
                reused = [state for state in active if not state.stale]
                releases = (
                    program_releases
                    or any(state.releases_cyclable for state in stale)
                    or any(state.record.releases_cyclable for state in reused)
                )
                relower = [
                    state
                    for state in reused
                    if (state.record.defines_entry and state.record.program_release != releases)
                ]
                inputs = [(state.error_group, state if state.stale else state.record) for state in active]
                rules = [("unit-program", program_rules), *((name, row.effect_clauses) for name, row in inputs)]
                error_solution, owned_entries = self._solve_errors(
                    rules,
                    program_raises or any(row.has_raise for _, row in inputs),
                    facts,
                    stdlib_archive=stdlib_archive,
                )
                for state in reused:
                    recorded = {name for name in state.record.exports if name.startswith("__btrc_entry_")}
                    if recorded != owned_entries.get(state.error_group, set()):
                        relower.append(state)
                relower.extend(
                    state
                    for state in reused
                    if any(error_solution.holds(atom) != old for atom, old in state.record.effect_reads.items())
                )
                if relower:
                    self._invalidate_entries(
                        relower,
                        context,
                        shard_facts,
                        dependencies,
                        interfaces,
                        group_sources,
                        header_index,
                        header_texts,
                        store,
                        input_path,
                    )
                    continue
                needed = self._prove_realtime(
                    self._pool(local, lowering, header_index, options, len(stale)), program_unit, active
                )
                relower = [state for state in reused if state.name in needed]
                if relower:
                    self._invalidate_entries(
                        relower,
                        context,
                        shard_facts,
                        dependencies,
                        interfaces,
                        group_sources,
                        header_index,
                        header_texts,
                        store,
                        input_path,
                    )
                    continue
                self._demand_instances(active, program_graph, dce=options.dce)
                relower = [state for state in reused if state.kept_instances != state.record.kept_instances]
                if relower:
                    self._invalidate_entries(
                        relower,
                        context,
                        shard_facts,
                        dependencies,
                        interfaces,
                        group_sources,
                        header_index,
                        header_texts,
                        store,
                        input_path,
                    )
                    continue
                # Resolve the program-wide header graph & upstream pure package headers.
                has_hdr_set: set[str] = set()
                pure_by_group: dict[str, bool] = {}
                for state in active:
                    if state.shard_index != 0 or (state.is_fragment and state.fragment_kind != "base"):
                        continue
                    grp = state.base_group
                    if state.stale:
                        if state.has_header:
                            has_hdr_set.add(grp)
                            pure_by_group[grp] = state.header_pure
                    else:
                        expected_hdr = header_index.group_header_name(grp)
                        for hname, _hd, _hk, hpure in state.record.headers:
                            if hname == expected_hdr:
                                has_hdr_set.add(grp)
                                pure_by_group[grp] = hpure
                                break
                groups_with_header = frozenset(has_hdr_set)
                empty_groups = frozenset(g for g in header_index.group_order if g not in groups_with_header)
                pkg_headers_map, upstream_pkg_headers = header_index.compute_package_headers(
                    groups_with_header, pure_by_group
                )
                relower = [
                    state
                    for state in reused
                    if (
                        not state.is_fragment
                        and state.record.kept
                        and state.record.pkg_headers != upstream_pkg_headers.get(state.base_group, ())
                    )
                    or state.record.declaration_digest
                    != self._instance_header_digest(state, shard_facts, header_index, empty_groups)
                ]
                if relower:
                    self._invalidate_entries(
                        relower,
                        context,
                        shard_facts,
                        dependencies,
                        interfaces,
                        group_sources,
                        header_index,
                        header_texts,
                        store,
                        input_path,
                    )
                    continue
                break
            timed(profile, "lower", start)

            start = time.perf_counter()

            def finish_requests() -> Iterator[tuple[int, dict]]:
                for state in stale:
                    own_hdr = (
                        header_index.group_header_name(state.base_group)
                        if state.base_group in groups_with_header
                        else ""
                    )
                    if state.is_fragment and state.fragment_kind in ("class", "method"):
                        hdr_name = header_index.instance_header_name(state.fragment_symbol)
                        dep_hdrs = header_index.resolve_instance_dep_headers(
                            state.fragment_kind, state.fragment_symbol, state.base_group, empty_groups
                        )
                    elif state.shard_index == 0 and (not state.is_fragment or state.fragment_kind == "base"):
                        hdr_name = header_index.group_header_name(state.base_group) if state.has_header else ""
                        dep_hdrs = header_index.resolve_dep_headers(state.base_group, empty_groups)
                    else:
                        hdr_name = ""
                        dep_hdrs = header_index.resolve_dep_headers(state.base_group, empty_groups)
                    yield (
                        state.worker,
                        {
                            "op": "finish",
                            "group": state.name,
                            "base": state.base_group,
                            "error_group": state.error_group,
                            "fragment": state.is_fragment,
                            "fragment_tag": state.fragment_tag,
                            "releases": releases,
                            "entries": frozenset(owned_entries.get(state.error_group, ())),
                            "error_atoms": error_solution.project(state.mentions),
                            "realtime_safe": state.realtime_reached,
                            "unneeded_instances": state.graph.instances - state.kept_instances,
                            "kept_instances": state.kept_instances,
                            "header_name": hdr_name,
                            "own_header": own_hdr,
                            "dep_headers": dep_hdrs,
                            "pkg_headers": upstream_pkg_headers.get(state.base_group, ()),
                            "empty_groups": empty_groups,
                        },
                    )

            finished = (
                self._exchange(self._pool(local, lowering, header_index, options, len(stale)), finish_requests())
                if stale
                else ()
            )
            # Store complete records in submission order as they arrive. Assembly
            # and generation publication still require a successful worker close.
            helpers: set[str] = set()
            hosted: list[tuple[str, str]] = []
            for state, (_worker, reply) in zip(stale, finished, strict=True):
                rec_headers: tuple[tuple[str, str, str, bool], ...] = ()
                r_hdr_name = reply["header_name"]
                r_hdr_text = reply["header_text"]
                if r_hdr_name and r_hdr_text:
                    header_texts[r_hdr_name] = r_hdr_text
                    if not reply["hosted"]:
                        hdigest, hkey = ModularHeaderIndex.store_header_blob(store, r_hdr_name, r_hdr_text, input_path)
                    else:
                        hdigest = hashlib.sha256(r_hdr_text.encode("utf-8", errors="surrogatepass")).hexdigest()
                        hkey = ProgramInterface.cache_key(ModularHeaderIndex.HEADER_BLOB_KIND, r_hdr_name, hdigest)
                    rec_headers = ((r_hdr_name, hdigest, hkey, reply["header_pure"]),)
                record = ModuleUnitRecord(
                    group=state.name,
                    text=reply["text"],
                    kept=reply["kept"],
                    exports=reply["exports"],
                    has_raise=state.has_raise,
                    effect_clauses=state.effect_clauses,
                    effect_reads=reply["effect_reads"],
                    releases_cyclable=state.releases_cyclable,
                    defines_entry=reply["entry"],
                    program_release=releases,
                    helpers=reply["helpers"],
                    realtime_roots=state.realtime_roots,
                    graph=state.graph,
                    kept_instances=state.kept_instances,
                    declaration_roots=reply["module_roots"],
                    declaration_digest=self._instance_header_digest(state, shard_facts, header_index, empty_groups),
                    declaration_table=header_index.group_prologue_digest(state.base_group),
                    realtime_proofs={name: tuple(sorted(callees)) for name, callees in state.realtime_proofs.items()},
                    consulted_sources={
                        group: group_sources[group]
                        for group in reply["sources"]
                        if group in group_sources
                        and (group != state.base_group or state.fragment_kind in ("class", "method"))
                    },
                    headers=rec_headers,
                    pkg_headers=reply["pkg_headers"],
                    uses_program_header=reply["uses_program_header"],
                )
                record = header_index.bind_prologue(state.base_group, record, header_texts)
                # A unit naming a hosted name its row lacks fails the compile
                # and is never stored, so a reused unit never names one.
                hosted.extend(reply["hosted"])
                if state.is_fragment:
                    state.payload = FragmentPayload.decode(record.text) if record.kept else None
                    if not reply["hosted"]:
                        meta = record.to_text()
                        if meta:
                            store.store_module_unit(
                                state.key,
                                _FRAGMENT_RECORD_PREFIX + meta,
                                record.text,
                                input_path,
                            )
                elif not reply["hosted"]:
                    store.store_module_unit(
                        state.key,
                        record.to_text(),
                        record.text,
                        input_path,
                        interface_header=interfaces.group_header(state.base_group),
                        link_plan_fragment=NativeLinkPlan.module_fragment(
                            self.unit_name(state.name), record.text, record.kept
                        ),
                    )
                state.record = record
            worker_profiles: tuple[str, ...] = ()
            if self._workers is not None:
                forked = self._workers if isinstance(self._workers, ForkedModuleUnitWorkers) else None
                if profile is not None and forked is not None:
                    worker_profiles = self._worker_profiles(forked)
                self._workers.close()
                self._workers = None
                if forked is not None:
                    worker_profiles = tuple(
                        self.with_usage(report, forked.usage(index)) for index, report in enumerate(worker_profiles)
                    )
        finally:
            if self._workers is not None:
                self._workers.terminate()
                self._workers = None
        for state in states:
            if state.expanded:
                lowered.add(state.name)
                own_hdr = (
                    header_index.group_header_name(state.base_group) if state.base_group in groups_with_header else ""
                )
                dep_hdrs = header_index.resolve_dep_headers(state.base_group, empty_groups)
                assembled = self._assemble_shard(
                    state,
                    header_index,
                    options,
                    releases,
                    stdlib_archive,
                    own_header=own_hdr,
                    dep_headers=dep_hdrs,
                    pkg_headers=upstream_pkg_headers.get(state.base_group, ()),
                    empty_groups=empty_groups,
                    declaration_digest=self._instance_header_digest(state, shard_facts, header_index, empty_groups),
                )
                assembled = header_index.bind_prologue(state.base_group, assembled, header_texts)
                state.record = assembled
                if not hosted:
                    meta = assembled.to_text()
                    if meta:
                        store.store_module_unit(
                            state.key,
                            meta,
                            assembled.text,
                            input_path,
                            interface_header=interfaces.group_header(state.base_group),
                            link_plan_fragment=NativeLinkPlan.module_fragment(
                                self.unit_name(state.name), assembled.text, assembled.kept
                            ),
                        )
            helpers.update(state.record.helpers)
        if stdlib_archive is not None:
            helpers -= stdlib_archive.archive_helpers
        program_own_roots = set(program_unit.runtime_roots)
        program_unit.runtime_roots.update(helpers)
        analysis = ErrorEffectAnalysis(program_unit, self._runtime_catalog, HOSTED_ABI)
        program_solution = analysis.unit_solution("unit-program", error_solution.project(program_mentions))
        program_solution.owned_entries = frozenset(owned_entries.get("unit-program", ()))
        self.optimize_unit(program_unit, options, releases, error_solution=program_solution)
        # Only this owner refuses, over every unit's surviving references.
        hosted.extend(IROptimizer.unavailable_hosted_references(program_unit, self.unavailable_hosted()))
        IROptimizer.refuse_unavailable_references(hosted, self._target)
        if stdlib_archive is not None:
            stdlib_archive.partition(program_unit)
        self.finalize_unit(program_unit)
        timed(profile, "optimize", start)

        start = time.perf_counter()
        emitted = [(self.unit_name(state.name), state.record.text) for state in states if state.record.kept]
        emitted_runtime_text = ""
        runtime_header_text = ""
        if not options.freestanding:
            runtime_header_text = header_index.emit_runtime_header(program_unit)
            header_texts[ModularHeaderIndex.RUNTIME_HEADER] = runtime_header_text
        if program_unit.helper_decls:
            runtime_mod = header_index.runtime_module(program_unit)
            emitted_runtime_text = CEmitter().emit_runtime_unit(runtime_mod)
            emitted.insert(0, (RUNTIME_UNIT_NAME, emitted_runtime_text))
        program_header_text = ""
        if not prog_hdr_empty:
            prog_tokens = ModularHeaderIndex._header_referenced_tokens(prog_hdr_mod)
            prog_dep_hdrs = [
                header_index.group_header_name(g)
                for g in header_index.group_order
                if g not in empty_groups and (prog_tokens & header_index.group_symbols.get(g, set()))
            ]
            prog_inst_hdrs = sorted(
                {
                    header_index.inst_class_header_by_symbol[tok]
                    for tok in prog_tokens
                    if tok in header_index.inst_class_header_by_symbol
                }
            )
            prog_dep_hdrs.extend(h for h in prog_inst_hdrs if h not in prog_dep_hdrs)
            program_header_text = header_index.emit_header(
                prog_hdr_mod,
                ModularHeaderIndex.PROGRAM_HEADER,
                prog_dep_hdrs,
                prog_hdr_exported,
                self._freestanding_runtime,
                allow_program_header=False,
            )
            header_texts[ModularHeaderIndex.PROGRAM_HEADER] = program_header_text
        for pkg_hdr, member_hdrs in sorted(pkg_headers_map.items()):
            header_texts[pkg_hdr] = CEmitter().emit_package_header(
                ModularHeaderIndex.guard_from_filename(pkg_hdr), member_hdrs
            )
        if options.debug and options.generated_c_path:
            program_unit.debug_cfile = os.path.abspath(options.generated_c_path)
        primary, _prog_uses_hdr = header_index.emit_modular_unit(
            program_unit,
            group="",
            own_header="",
            dep_headers=(),
            pkg_headers=(),
            empty_groups=empty_groups,
            header_provided=prog_hdr_provided if not prog_hdr_empty else None,
            is_program_unit=True,
        )
        sorted_header_names = tuple(sorted(header_texts))
        sorted_headers = tuple(header_texts[h] for h in sorted_header_names)
        timed(profile, "emit", start)
        program_module_roots = self.module_roots(program_unit)
        module_roots = set(program_module_roots)
        for state in states:
            if state.record is not None and state.record.kept:
                module_roots.update(state.record.declaration_roots)
        generation_snapshot = None
        if not isinstance(store, DisabledModuleUnitStore) and not hosted:
            all_kept_inst = frozenset(
                inst for state in states if state.record is not None for inst in state.record.kept_instances
            )
            helper_counts: dict[str, int] = {}
            releases_count = 1 if program_releases else 0
            for state in states:
                rec = state.record
                if rec is None:
                    continue
                if rec.releases_cyclable:
                    releases_count += 1
                for h in rec.helpers:
                    helper_counts[h] = helper_counts.get(h, 0) + 1
            saved_roots = program_unit.runtime_roots
            program_unit.runtime_roots = program_own_roots
            program_own_helpers = IROptimizer(
                program_unit,
                dce=False,
                runtime_catalog=self._runtime_catalog,
                freestanding_runtime=self._freestanding_runtime,
            ).referenced_helpers()
            program_unit.runtime_roots = saved_roots
            for h in program_own_helpers:
                if stdlib_archive is None or h not in stdlib_archive.archive_helpers:
                    helper_counts[h] = helper_counts.get(h, 0) + 1
            unit_rows = []
            unstored_unit_texts: dict[str, str] = {}
            for state in states:
                rec = state.record
                if rec is None:
                    continue
                row_key = state.key if (rec.to_text() or not state.stale) else ""
                unit_rows.append(
                    ModularGenUnitRow(
                        state_name=state.name,
                        base_group=state.base_group or state.name,
                        unit_name=self.unit_name(state.name),
                        unit_key=row_key,
                        text_digest=hashlib.sha256(rec.text.encode("utf-8")).hexdigest(),
                        kept=rec.kept,
                        scoped_program_identity=state.scoped_identity,
                        shard_program_digest=shard_programs[(state.base_group, state.shard_index)],
                        has_raise=rec.has_raise,
                        clauses_digest=self.clauses_digest(rec.effect_clauses),
                        releases_cyclable=rec.releases_cyclable,
                        defines_entry=rec.defines_entry,
                        realtime_digest=self.realtime_digest(rec.realtime_roots, rec.realtime_proofs),
                        instance_refs=self.external_instance_refs(rec.graph, all_kept_inst),
                        helpers=tuple(rec.helpers),
                        consulted_sources=tuple(sorted(rec.consulted_sources)),
                        headers=rec.headers,
                        pkg_headers=rec.pkg_headers,
                        uses_program_header=rec.uses_program_header,
                        module_roots=rec.declaration_roots,
                    )
                )
                if rec.kept and not row_key:
                    unstored_unit_texts[state.name] = rec.text
            generation_snapshot = ModularUnitSnapshot(
                shared_preprocessor=raw_program_preproc,
                unit_preprocessor=base_unit_preprocessor,
                global_error_atoms=error_solution.all_atoms(),
                owned_entries={k: tuple(sorted(v)) for k, v in owned_entries.items()},
                program_releases_cyclable=releases,
                releases_cyclable_count=releases_count,
                kept_instances=tuple(sorted(all_kept_inst)),
                type_argument_groups=shard_facts["type_argument_groups"],
                helper_counts=helper_counts,
                group_shards=dict(group_shards),
                shard_flags=shard_facts["flags"],
                cycle_rows={g: tuple(rows) for g, rows in shard_facts["cycles"].items()},
                native_rows={g: tuple(rows) for g, rows in shard_facts["natives"].items()},
                reach_rows={g: tuple(rows) for g, rows in shard_facts["reach_by_group"].items()},
                interface_digests=interfaces.group_digests,
                native_digests=interfaces.group_natives,
                unowned_natives_digest=interfaces.unowned_natives_digest,
                others_digest=interfaces.others_digest,
                unstored_unit_texts=unstored_unit_texts,
                program_native_headers=header_index.export_native_headers(),
                unit_rows=tuple(unit_rows),
                runtime_unit_text=emitted_runtime_text,
                program_declaration_table=prologue_digest,
                runtime_header_text=runtime_header_text,
                program_header_text=program_header_text,
                program_module_roots=program_module_roots,
                program_header_symbols=tuple(sorted(prog_hdr_syms)),
                program_header_structs=tuple(sorted(prog_hdr_structs)),
                package_headers=pkg_headers_map,
                group_packages=dict(header_index.group_package),
                header_texts=header_texts,
            )
        lowered_bases = {state.base_group or state.name for state in states if state.name in lowered}
        all_bases = {state.base_group or state.name for state in states}
        return ModuleUnitBuild(
            program=program_unit,
            primary=primary,
            units=tuple(text for _name, text in emitted),
            unit_names=tuple(name for name, _text in emitted),
            lowered=tuple(sorted(lowered_bases)),
            reused=tuple(sorted(all_bases - lowered_bases)),
            worker_profiles=worker_profiles,
            generation_snapshot=generation_snapshot,
            header_names=sorted_header_names,
            headers=sorted_headers,
            module_roots=tuple(sorted(module_roots)),
        )

    @staticmethod
    def clauses_digest(clauses: Sequence[ErrorClause]) -> str:
        rows = sorted({clause.row() for clause in clauses})
        return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()

    @staticmethod
    def realtime_digest(roots: Sequence[str], proofs: Mapping[str, Sequence[str]]) -> str:
        ordered_roots = sorted(roots)
        proof_lines = []
        for name in sorted(proofs):
            callees = sorted(proofs[name])
            proof_lines.append("\t".join([name, *callees]))
        text = ",".join(ordered_roots) + "\n---\n" + "\n".join(proof_lines)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def external_instance_refs(graph: ModuleUnitGraph, program_instances: frozenset[str]) -> tuple[str, ...]:
        refs: set[str] = set()
        for root in graph.roots:
            if root in program_instances and root not in graph.edges:
                refs.add(root)
        for targets in graph.edges.values():
            for target in targets:
                if target in program_instances and target not in graph.edges:
                    refs.add(target)
        return tuple(sorted(refs))

    def _pool(self, local: ModuleUnitWorker, lowering: tuple, header_index: ModularHeaderIndex, options, stale: int):
        """Workers start on first need and serve the rest of the compile."""
        if self._workers is None:
            count = min(options.module_jobs, stale)
            workers = None
            if count > 1:
                worker = ModuleUnitWorker(self, lowering, header_index, profiled=options.profile)
                workers = ForkedModuleUnitWorkers.start(count, worker)
            self._workers = workers or InlineModuleUnitWorkers(local)
        return self._workers

    def _worker_profiles(self, workers: ForkedModuleUnitWorkers) -> tuple[str, ...]:
        """Each forked worker's own timing report, in worker order.

        Only the owner writes to stderr, so reports from several workers
        never interleave.
        """
        replies = self._exchange(workers, [(worker, {"op": "timing"}) for worker in range(workers.size)])
        return tuple(reply["timing"] for _worker, reply in replies)

    @staticmethod
    def with_usage(report: str, used: WorkerUsage | None) -> str:
        """A worker's report with `usage=user:Nus,sys:Nus,maxrss:NKiB` appended:
        what the worker process used over its whole life, as close() reaped
        it. A host that reports no usage leaves the report as it was."""
        if used is None:
            return report
        return (
            f"{report} usage=user:{used.user_micros}us,sys:{used.system_micros}us,"
            f"maxrss:{used.max_resident_kibibytes}KiB"
        )

    @staticmethod
    def _exchange(
        workers, requests: Iterable[tuple[int, dict]], *, window: int = 0
    ) -> Iterator[tuple[int, dict]]:
        """Start work during request preparation and yield replies in submission order.

        Lowering can use any idle worker. Later steps need the worker holding
        the lowered unit. Only its queue and the shared queue compete when
        that worker replies, with the earliest request taking precedence.
        With a bounded window each ordered retirement releases one slot,
        including when an earlier reply arrived before the owner was ready.
        """
        shared: deque[tuple[int, dict]] = deque()
        pinned: list[deque[tuple[int, dict]]] = [deque() for _ in range(workers.size)]
        serving = [-1] * workers.size
        replies: list[tuple[int, dict] | None] = []
        first_idle = 0
        remaining = 0

        def submit(affinity: int, request: dict) -> None:
            nonlocal first_idle, remaining
            if not -1 <= affinity < workers.size:
                raise CodegenError("invalid module-unit worker affinity")
            index = len(replies)
            replies.append(None)
            remaining += 1
            if affinity == -1:
                while first_idle < workers.size and serving[first_idle] >= 0:
                    first_idle += 1
                worker = first_idle
            else:
                worker = affinity
            if worker < workers.size and serving[worker] < 0:
                workers.send(worker, request)
                serving[worker] = index
            else:
                queue = shared if affinity == -1 else pinned[affinity]
                queue.append((index, request))

        incoming = iter(requests)
        for affinity, request in islice(incoming, window or None):
            submit(affinity, request)
        cursor = 0
        while cursor < len(replies):
            # Refill before returning a record to the owner, even if the next
            # reply was buffered. Never wait for a later reply to do so.
            while remaining:
                response = workers.await_reply() if replies[cursor] is None else workers.poll_reply()
                if response is None:
                    break
                worker, reply = response
                replies[serving[worker]] = (worker, reply)
                remaining -= 1
                queue = pinned[worker]
                if shared and (not queue or shared[0][0] < queue[0][0]):
                    queue = shared
                if "ordered_failure" in reply:
                    # No later request can affect the first failure.
                    window = 0
                elif queue:
                    index, request = queue.popleft()
                    workers.send(worker, request)
                    serving[worker] = index
                elif window:
                    serving[worker] = -1
                    first_idle = min(first_idle, worker)
                # Drain ready workers while unbound work remains. A buffered
                # reply must never make the owner wait for a later request.
                if replies[cursor] is not None and not shared:
                    break
            answer = replies[cursor]
            assert answer is not None
            if "ordered_failure" in answer[1]:
                raise answer[1]["ordered_failure"]
            replies[cursor] = None
            cursor += 1
            if window and (item := next(incoming, None)) is not None:
                submit(*item)
            yield answer

    @staticmethod
    def _active_states(states: Sequence[_GroupState]) -> list[_GroupState]:
        active: list[_GroupState] = []
        for state in states:
            if state.expanded:
                active.extend(state.fragments)
            else:
                active.append(state)
        return active

    @classmethod
    def _instance_header_digest(
        cls,
        state: _GroupState,
        facts: _ShardFacts,
        index: ModularHeaderIndex,
        empty: frozenset[str],
    ) -> str:
        """Empty owners forward their imports. Only the final graph knows which headers are present."""
        if state.has_fragments:
            key = state.base_group, state.shard_index
            entries = [("class", view.symbol) for view in facts["shard_class_views"].get(key, ())]
            entries.extend(("method", view.symbol) for view in facts["shard_method_views"].get(key, ()))
        elif state.fragment_kind in ("class", "method"):
            entries = [(state.fragment_kind, state.fragment_symbol)]
        else:
            return ""
        digest = hashlib.sha256()
        for kind, symbol in entries:
            headers = index.resolve_instance_dep_headers(kind, symbol, state.base_group, empty)
            cls._append_key_field(digest, cls._fact_row((kind, symbol, *headers)))
        return digest.hexdigest()

    def _load_fragment_record(
        self,
        frag: _GroupState,
        header_index: ModularHeaderIndex,
        header_texts: dict[str, str],
        group_sources: Mapping[str, str],
        store: ModuleUnitStore,
        input_path: str | None,
    ) -> None:
        loaded = store.load_module_unit(frag.key, input_path)
        if loaded is None or not loaded[0].startswith(_FRAGMENT_RECORD_PREFIX):
            return
        meta = loaded[0][len(_FRAGMENT_RECORD_PREFIX) :]
        record = ModuleUnitRecord.from_text(meta, loaded[1], frag.name)
        if record is None:
            return
        payload = None
        if record.kept:
            payload = FragmentPayload.decode(record.text)
            if payload is None:
                return
        if any(group_sources.get(group) != digest for group, digest in record.consulted_sources.items()):
            return
        if not ModularHeaderIndex.load_cached_headers(record, store, input_path, header_texts):
            return
        if record.declaration_table != header_index.group_prologue_digest(frag.base_group):
            if not header_index.accepts_seed_prologue(frag.base_group, record, header_texts):
                return
        frag.record = record
        frag.payload = payload

    @classmethod
    def _template_scope(
        cls,
        owner: str,
        visible: frozenset[str],
        scope: str,
        facts: _ShardFacts,
        interfaces: ProgramInterface,
    ) -> _TemplateScope:
        """Bind this template's body and the exact contracts visible at its definition."""
        if owner not in visible:
            return _TemplateScope(scope)
        result = cls._template_projection(owner, facts, interfaces, imported=False)
        if not result.sources:
            return _TemplateScope(scope)
        contracts = {owner: result.interface} if result.interface else {}
        imported = facts["imported_contracts"]
        for dep in visible:
            if dep == owner or dep not in facts["templates"]:
                continue
            # Cache misses too. A shared supplier's header is decoded at most
            # once for all its importers, even across a diamond.
            if dep not in imported:
                imported[dep] = cls._template_projection(dep, facts, interfaces, imported=True).interface
            if imported[dep]:
                contracts[dep] = imported[dep]
        result.interface = scope
        if contracts:
            result.interface = ProgramInterface.scoped_interface(
                visible,
                interfaces.group_digests,
                interfaces.group_natives,
                interfaces.unowned_natives_digest,
                interfaces.others_digest,
                contracts=contracts,
            )
        return result

    @staticmethod
    def _inactive_template(decl: ClassDecl, active: set[str]) -> bool:
        """Exclude templates with live lowering plans or foreign-body checks."""
        if (
            not decl.generic_params
            or decl.name in active
            or decl.interfaces
            or decl.is_abstract
            or not ModularHeaderIndex._has_plain_prologue(decl)
        ):
            return False
        return all(
            (isinstance(member, FieldDecl) and not member.decorators)
            or (
                isinstance(member, MethodDecl)
                and member.body is not None
                and not (member.is_nothrow or member.is_noalloc or member.is_alloc_arena or member.is_realtime)
            )
            for member in decl.members
        )

    @classmethod
    def _template_projection(
        cls, owner: str, facts: _ShardFacts, interfaces: ProgramInterface, *, imported: bool
    ) -> _TemplateScope:
        """Replace only byte-matched declarations. Keep all other interface entries verbatim."""
        result = _TemplateScope("")
        declarations = facts["templates"].get(owner, ())
        if imported:
            declarations = [d for d in declarations if cls._inactive_template(d, facts["active_templates"])]
        if not declarations:
            return result
        header = interfaces.group_header(owner)
        captured = interfaces.group_digests.get("group:" + owner)
        if not captured or header == ProgramInterface.HEADER or "__LINE__" in header or "__FILE__" in header:
            return result
        # A single class template with no independently emitted methods is
        # already covered in full by the owner interface. Skip rendering it.
        if not imported and len(declarations) == 1 and not any(
            isinstance(member, MethodDecl) and member.generic_params for member in declarations[0].members
        ):
            result.sources[declarations[0].name] = cls._fact_row(("template-v1", facts["qualification"], captured))
            return result
        ordered: list[str] = []
        classes = cls._header_type_digests(header, ordered)
        original = hashlib.sha256("".join(ordered).encode("ascii")).hexdigest()
        if original != captured:
            return result
        full = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)
        members = AstCanonicalRenderer.position_free_renderer()
        contracts = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body, template_bodies=False)
        projections: dict[str, str] = {}
        for declaration in declarations:
            entries = classes.get(declaration.name, ())
            if len(entries) != 1:
                continue
            body = entries[0]
            methods = [
                member for member in declaration.members if isinstance(member, MethodDecl) and member.generic_params
            ]
            # Never substitute a signature from a rewritten or partial declaration.
            if hashlib.sha256(full.render(declaration).encode("utf-8")).hexdigest() != body:
                continue
            if len({method.name for method in methods}) != len(methods):
                continue
            projections[body] = hashlib.sha256(contracts.render(declaration).encode("utf-8")).hexdigest()
            if imported:
                continue
            if methods:
                # Class lowering emits the ordinary members. Generic methods
                # have independent fragments and bind their own bodies.
                regular = hashlib.sha256()
                for member in declaration.members:
                    member_digest = hashlib.sha256(members.render(member).encode("utf-8")).hexdigest()
                    if isinstance(member, MethodDecl) and member.generic_params:
                        name = declaration.name + "." + member.name
                        result.sources[name] = cls._fact_row(("template-v1", facts["qualification"], member_digest))
                    else:
                        regular.update(member_digest.encode("ascii"))
                body = regular.hexdigest()
            result.sources[declaration.name] = cls._fact_row(("template-v1", facts["qualification"], body))
        if projections:
            projected = "".join(projections.get(entry, entry) for entry in ordered)
            result.interface = hashlib.sha256(projected.encode("ascii")).hexdigest()
        return result

    def _expand_shard(
        self,
        shard: _GroupState,
        context: str,
        shard_facts: _ShardFacts,
        dependencies: Mapping[str, frozenset[str]],
        interfaces: ProgramInterface,
        group_sources: Mapping[str, str],
        header_index: ModularHeaderIndex,
        header_texts: dict[str, str],
        store: ModuleUnitStore,
        input_path: str | None,
    ) -> None:
        if shard.expanded:
            return
        shard.expanded = True
        shard.record = None
        owner = shard.base_group
        owner_source = group_sources.get(owner, "")
        base_deps = dependencies.get(owner, frozenset({owner}))
        type_groups = shard_facts["type_groups"]
        natives = shard_facts["natives"]
        reach_by_group = shard_facts["reach_by_group"]
        reach_by_template = shard_facts["reach_by_template"]
        has_base = shard_facts["has_base"]
        shard_class_views = shard_facts["shard_class_views"]
        shard_method_views = shard_facts["shard_method_views"]
        class_callables = shard_facts["class_callables_by_symbol"]
        class_facts = shard_facts["class_fact_by_symbol"]
        method_facts = shard_facts["method_fact_by_symbol"]
        weak_detach = shard_facts["weak_detach_by_base"]
        class_type_arg_rows = shard_facts["class_type_arg_rows"]
        method_type_arg_rows = shard_facts["method_type_arg_rows"]
        flags = shard_facts["flags"]
        owner_scoped_interface = interfaces.scoped_digest(base_deps)
        base_cycles = self._scoped_cycles(base_deps, shard_facts["cycles"])
        scopes = shard_facts["template_scopes"]
        if owner not in scopes:
            scopes[owner] = self._template_scope(owner, base_deps, owner_scoped_interface, shard_facts, interfaces)
        scope = scopes[owner]

        fragments: list[_GroupState] = []
        if has_base.get(owner, False):
            frag_name = f"{shard.name}#inst:base"
            base_key = self._base_cache_key(
                context,
                owner,
                shard.shard_index,
                shard.shard_count,
                owner_source,
                self._fact_row((owner_scoped_interface, header_index.external_prologue(owner))),
                flags,
                reach_by_group.get(owner, ()),
                base_cycles,
                natives.get(owner, ()),
                shard_facts["weak_detach_by_group"].get(owner, ()),
            )
            base_err = (
                "inst-base-" + hashlib.sha256(shard.name.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
            )
            frag = _GroupState(
                frag_name,
                base_key,
                base_group=owner,
                shard_index=shard.shard_index,
                shard_count=shard.shard_count,
                lines=shard.lines,
                work=shard.work,
                error_group=base_err,
                is_fragment=True,
                fragment_kind="base",
                fragment_symbol="",
                fragment_tag="base",
            )
            self._load_fragment_record(frag, header_index, header_texts, group_sources, store, input_path)
            fragments.append(frag)

        for view in shard_class_views.get((owner, shard.shard_index), ()):
            sym = view.symbol
            template = scope.sources.get(view.base_name)
            sym_hash = hashlib.sha256(sym.encode("utf-8", errors="surrogatepass")).hexdigest()
            inst_key = self._instance_cache_key(
                context,
                "class",
                sym,
                owner,
                template or owner_source,
                scope.interface if template else owner_scoped_interface,
                flags,
                weak_detach.get(view.base_name, False),
                class_facts[sym],
                class_callables.get(sym, ()),
                reach_by_template.get((owner, view.base_name), ()),
                base_cycles,
                class_type_arg_rows.get(sym, ()),
            )
            frag = _GroupState(
                f"{owner}#inst:class:{sym}",
                inst_key,
                base_group=owner,
                shard_index=shard.shard_index,
                shard_count=shard.shard_count,
                lines=120,
                work=len(class_callables.get(sym, ())),
                template=view.declaration,
                error_group="inst-class-" + sym_hash[:16],
                is_fragment=True,
                fragment_kind="class",
                fragment_symbol=sym,
                fragment_tag=sym_hash[:12],
            )
            self._load_fragment_record(frag, header_index, header_texts, group_sources, store, input_path)
            fragments.append(frag)

        for view in shard_method_views.get((owner, shard.shard_index), ()):
            owner_grp = type_groups.get(view.owner_name)
            template = scope.sources.get(view.base_name) if owner_grp == owner else None
            sym = view.symbol
            rows = method_type_arg_rows.get(sym, ())
            if template:
                # The declaring class is also a layout root. Its contract
                # and cycle facts are already in scope. Keep all nested rows.
                rows = [row for row in rows if not row.startswith(view.owner_name + ":")]
            sym_hash = hashlib.sha256(sym.encode("utf-8", errors="surrogatepass")).hexdigest()
            reach_rows = reach_by_template.get((owner_grp or owner, view.owner_name), ())
            inst_key = self._instance_cache_key(
                context,
                "method",
                sym,
                owner,
                template or owner_source,
                scope.interface if template else owner_scoped_interface,
                flags,
                False,
                method_facts[sym],
                (),
                reach_rows,
                base_cycles,
                rows,
            )
            frag = _GroupState(
                f"{owner}#inst:method:{sym}",
                inst_key,
                base_group=owner,
                shard_index=shard.shard_index,
                shard_count=shard.shard_count,
                lines=60,
                template=view.declaration,
                error_group="inst-method-" + sym_hash[:16],
                is_fragment=True,
                fragment_kind="method",
                fragment_symbol=sym,
                fragment_tag=sym_hash[:12],
            )
            self._load_fragment_record(frag, header_index, header_texts, group_sources, store, input_path)
            fragments.append(frag)

        shard.fragments = fragments

    def _invalidate_entries(
        self,
        entries: Iterable[_GroupState],
        context: str,
        shard_facts: _ShardFacts,
        dependencies: Mapping[str, frozenset[str]],
        interfaces: ProgramInterface,
        group_sources: Mapping[str, str],
        header_index: ModularHeaderIndex,
        header_texts: dict[str, str],
        store: ModuleUnitStore,
        input_path: str | None,
    ) -> None:
        for entry in entries:
            if not entry.is_fragment and entry.has_fragments:
                self._expand_shard(
                    entry,
                    context,
                    shard_facts,
                    dependencies,
                    interfaces,
                    group_sources,
                    header_index,
                    header_texts,
                    store,
                    input_path,
                )
            else:
                entry.record = None
                entry.payload = None

    @staticmethod
    def _merge_fragment_graphs(fragments: Sequence[_GroupState]) -> ModuleUnitGraph:
        merged_edges: dict[str, tuple[str, ...]] = {}
        merged_roots: set[str] = set()
        merged_instances: set[str] = set()
        for frag in fragments:
            rec = frag.record
            assert rec is not None
            graph = rec.graph
            exported_set = set(rec.exports)
            local_keys = {
                key
                for key in graph.edges
                if key not in graph.instances and key not in exported_set and key not in {"main", "btrc_main"}
            }
            rename = {key: f"__f_{frag.fragment_tag}_{key}" for key in local_keys}
            for src, targets in graph.edges.items():
                dst_src = rename.get(src, src)
                merged_edges[dst_src] = tuple(sorted({rename.get(t, t) for t in targets}))
            for root in graph.roots:
                merged_roots.add(rename.get(root, root))
            merged_instances.update(graph.instances)
        return ModuleUnitGraph(merged_edges, tuple(sorted(merged_roots)), frozenset(merged_instances))

    @staticmethod
    def _merge_fragment_realtime_proofs(fragments: Sequence[_GroupState]) -> dict[str, tuple[str, ...]]:
        raw: dict[str, tuple[str, ...]] = {}
        for frag in fragments:
            rec = frag.record
            assert rec is not None
            for fn_name, callees in rec.realtime_proofs.items():
                raw[fn_name] = callees
        closed: dict[str, tuple[str, ...]] = {}
        for fn_name in sorted(raw):
            external: set[str] = set()
            visited: set[str] = {fn_name}
            pending = list(raw[fn_name])
            while pending:
                callee = pending.pop()
                if callee in raw:
                    if callee not in visited:
                        visited.add(callee)
                        pending.extend(raw[callee])
                else:
                    external.add(callee)
            closed[fn_name] = tuple(sorted(external))
        return closed

    def _assemble_shard(
        self,
        shard: _GroupState,
        header_index: ModularHeaderIndex,
        options: CompilerOptions,
        releases: bool,
        stdlib_archive: StdlibArchivePartition | None,
        *,
        own_header: str,
        dep_headers: Sequence[str],
        pkg_headers: tuple[str, ...],
        empty_groups: frozenset[str],
        declaration_digest: str,
    ) -> ModuleUnitRecord:
        fragments = shard.fragments
        kept_frags = [frag for frag in fragments if frag.record is not None and frag.record.kept]
        all_exports: set[str] = set()
        all_has_raise = False
        all_clauses: dict[str, ErrorClause] = {}
        all_reads: dict[str, bool] = {}
        all_releases_cyclable = False
        all_defines_entry = False
        all_realtime_roots: set[str] = set()
        all_consulted: dict[str, str] = {}
        all_kept_instances: set[str] = set()
        all_helpers: set[str] = set()
        all_headers: list[tuple[str, str, str, bool]] = []
        seen_headers: set[str] = set()
        owned_inst_headers: list[str] = []

        for frag in fragments:
            rec = frag.record
            assert rec is not None
            all_exports.update(rec.exports)
            all_has_raise = all_has_raise or rec.has_raise
            for clause in rec.effect_clauses:
                all_clauses[clause.row()] = clause
            all_reads.update(rec.effect_reads)
            all_releases_cyclable = all_releases_cyclable or rec.releases_cyclable
            all_defines_entry = all_defines_entry or rec.defines_entry
            all_realtime_roots.update(rec.realtime_roots)
            all_consulted.update(rec.consulted_sources)
            all_kept_instances.update(rec.kept_instances)
            for h_entry in rec.headers:
                if h_entry[0] not in seen_headers:
                    seen_headers.add(h_entry[0])
                    all_headers.append(h_entry)
                if frag.fragment_kind in ("class", "method") and h_entry[0] not in owned_inst_headers:
                    owned_inst_headers.append(h_entry[0])
            if rec.kept:
                all_helpers.update(rec.helpers)

        # The assembled shard key already binds the complete owner source.
        all_consulted.pop(shard.base_group, None)
        merged_graph = self._merge_fragment_graphs(fragments)
        merged_proofs = self._merge_fragment_realtime_proofs(fragments)
        prologue_digest = header_index.group_prologue_digest(shard.base_group)

        if not kept_frags:
            return ModuleUnitRecord(
                group=shard.name,
                text="",
                kept=False,
                exports=tuple(sorted(all_exports)),
                has_raise=all_has_raise,
                effect_clauses=tuple(all_clauses[row] for row in sorted(all_clauses)),
                effect_reads=all_reads,
                releases_cyclable=all_releases_cyclable,
                defines_entry=all_defines_entry,
                program_release=releases,
                helpers=(),
                realtime_roots=tuple(sorted(all_realtime_roots)),
                realtime_proofs=merged_proofs,
                consulted_sources=all_consulted,
                graph=merged_graph,
                kept_instances=frozenset(all_kept_instances),
                declaration_roots=(),
                declaration_digest=declaration_digest,
                declaration_table=prologue_digest,
                headers=tuple(all_headers),
                pkg_headers=(),
                uses_program_header=False,
            )

        all_exported_symbols: set[str] = set()
        extra_includes: set[str] = set()
        local_forwards: dict[str, str] = {}
        local_enums: dict[str, str] = {}
        local_fnptrs: dict[str, str] = {}
        local_decls: dict[str, str] = {}
        local_globals: dict[str, str] = {}
        local_fn_defs: dict[str, str] = {}
        own_types_parts: list[str] = []
        own_gpu_parts: list[str] = []
        own_globals_parts: list[str] = []
        own_objc_iface_parts: list[str] = []
        own_objc_impl_parts: list[str] = []
        own_functions_parts: list[str] = []

        for frag in kept_frags:
            payload = frag.payload
            if payload is None:
                assert frag.record is not None
                payload = FragmentPayload.decode(frag.record.text)
                assert payload is not None
                frag.payload = payload
            all_exported_symbols.update(payload.exported)
            extra_includes.update(payload.extra_includes)
            for k, v in payload.local_forwards.items():
                local_forwards.setdefault(k, v)
            for k, v in payload.local_enums.items():
                local_enums.setdefault(k, v)
            for k, v in payload.local_fnptrs.items():
                local_fnptrs.setdefault(k, v)
            for k, v in payload.local_decls.items():
                local_decls.setdefault(k, v)
            for k, v in payload.local_globals.items():
                local_globals.setdefault(k, v)
            for k, v in payload.local_fn_defs.items():
                local_fn_defs.setdefault(k, v)
            if payload.own_types:
                own_types_parts.append(payload.own_types)
            if payload.own_gpu:
                own_gpu_parts.append(payload.own_gpu)
            if payload.own_globals:
                own_globals_parts.append(payload.own_globals)
            if payload.own_objc_iface:
                own_objc_iface_parts.append(payload.own_objc_iface)
            if payload.own_objc_impl:
                own_objc_impl_parts.append(payload.own_objc_impl)
            if payload.own_functions:
                own_functions_parts.append(payload.own_functions)

        body_parts: list[str] = []
        if local_forwards:
            body_parts.append("\n".join(local_forwards[k] for k in sorted(local_forwards)) + "\n\n")
        if local_enums:
            body_parts.extend(local_enums[k] for k in sorted(local_enums))
        if local_fnptrs:
            body_parts.extend(local_fnptrs[k] for k in sorted(local_fnptrs))
        body_parts.extend(own_types_parts)
        if local_decls:
            body_parts.append("\n".join(local_decls[k] for k in sorted(local_decls)) + "\n\n")
        if local_globals:
            body_parts.append("\n".join(local_globals[k] for k in sorted(local_globals)) + "\n\n")
        body_parts.extend(own_gpu_parts)
        body_parts.extend(own_globals_parts)
        body_parts.extend(own_objc_iface_parts)
        body_parts.extend(own_objc_impl_parts)
        if local_fn_defs:
            body_parts.extend(local_fn_defs[k] for k in sorted(local_fn_defs))
        body_parts.extend(own_functions_parts)
        body_text = "".join(body_parts)

        if stdlib_archive is not None:
            all_helpers -= stdlib_archive.archive_helpers
        helper_defs = [
            defn
            for defn in self._runtime_catalog.definitions_for(all_helpers, batch_runtime=options.batch_runtime)
            if stdlib_archive is None or defn.name not in stdlib_archive.archive_helpers
        ]
        final_helpers = tuple(sorted(defn.name for defn in helper_defs))
        preamble_preproc: list[IRInclude | IRMacroDef | IRMacroUndef] = []
        shard_deps = list(dep_headers)
        for entry in sorted(extra_includes):
            is_sys = entry.startswith("1:")
            hdr = entry[2:]
            if not is_sys and hdr in header_index.instance_layout_headers:
                owned_inst_headers.append(hdr)
                continue
            if not is_sys and hdr in header_index.group_by_header:
                if hdr != own_header and hdr not in shard_deps:
                    shard_deps.append(hdr)
                continue
            inc = IRInclude(header=hdr, is_system=is_sys)
            if inc not in preamble_preproc:
                preamble_preproc.append(inc)
        preamble = IRModule(
            freestanding=options.freestanding,
            batch_runtime=options.batch_runtime,
            debug=options.debug,
            preprocessor_decls=preamble_preproc,
            helper_decls=(
                [IRHelperDecl.from_runtime(defn, options.batch_runtime) for defn in helper_defs]
                if options.freestanding
                else []
            ),
            needs_runtime=options.freestanding
            and any(isinstance(d, IRInclude) and not d.is_system and d.header == "btrc_rt.h" for d in preamble_preproc),
        )
        preamble_text, uses_program_header = header_index.emit_modular_unit(
            preamble,
            group=shard.base_group,
            own_header=own_header,
            dep_headers=shard_deps,
            pkg_headers=pkg_headers,
            empty_groups=empty_groups,
            header_provided=None,
            is_program_unit=False,
            owned_inst_headers=owned_inst_headers,
            extra_exported=frozenset(all_exported_symbols),
            body_text=body_text,
        )
        full_text = preamble_text + body_text
        if options.debug:
            debug_cfile = f"{NativeLinkPlan.output_prefix(options.units_prefix or '')}.{self.unit_name(shard.name)}.c"
            full_text = CEmitter.fix_fragment_line_resets(full_text, debug_cfile)

        return ModuleUnitRecord(
            group=shard.name,
            text=full_text,
            kept=True,
            exports=tuple(sorted(all_exports)),
            has_raise=all_has_raise,
            effect_clauses=tuple(all_clauses[row] for row in sorted(all_clauses)),
            effect_reads=all_reads,
            releases_cyclable=all_releases_cyclable,
            defines_entry=all_defines_entry,
            program_release=releases,
            helpers=final_helpers,
            realtime_roots=tuple(sorted(all_realtime_roots)),
            realtime_proofs=merged_proofs,
            consulted_sources=all_consulted,
            graph=merged_graph,
            kept_instances=frozenset(all_kept_instances),
            declaration_roots=tuple(
                sorted({root for fragment in kept_frags for root in fragment.record.declaration_roots})
            ),
            declaration_digest=declaration_digest,
            declaration_table=prologue_digest,
            headers=tuple(all_headers),
            pkg_headers=pkg_headers,
            uses_program_header=uses_program_header,
        )

    @staticmethod
    def _lowering_order(states: Sequence[_GroupState]) -> list[_GroupState]:
        """Start the largest missing bodies first, counting each template only once per wave."""
        templates: dict[int, int] = {}

        def cost(state: _GroupState) -> int:
            template = state.template
            if template is None:
                return state.work
            key = id(template)
            if key not in templates:
                if isinstance(template, MethodDecl):
                    templates[key] = ClassLowerer.method_shard_weight(template.body)
                else:
                    templates[key] = sum(
                        ClassLowerer.method_shard_weight(member.body)
                        for member in template.members
                        if isinstance(member, MethodDecl) and not member.generic_params and member.gpu is None
                    )
            return state.work + templates[key]

        return sorted(states, key=cost, reverse=True)

    @classmethod
    def _lower_groups(cls, workers, states: Sequence[_GroupState]) -> None:
        """Only dispatch order changes. The owner still assembles in group order."""
        order = cls._lowering_order(states) if workers.size > 1 else sorted(states, key=lambda state: -state.lines)
        replies = cls._exchange(
            workers,
            (
                (
                    -1,
                    {
                        "op": "lower",
                        "group": state.name,
                        "base": state.base_group or state.name,
                        "shard": state.shard_index,
                        "shards": state.shard_count,
                        "fragment_kind": state.fragment_kind,
                        "fragment_symbol": state.fragment_symbol,
                        "error_group": state.error_group,
                    },
                )
                for state in order
            ),
        )
        failures = {}
        for state, (worker, reply) in zip(order, replies, strict=True):
            if "diagnostic" in reply:
                failures[state.name] = reply["diagnostic"]
                continue
            state.stale = True
            state.worker = worker
            state.exports = reply["exports"]
            state.graph = reply["graph"]
            state.effect_clauses, state.has_raise, state.mentions = reply["error_inputs"]
            state.releases_cyclable = reply["releases"]
            state.realtime_roots = reply["realtime_roots"]
            state.realtime_safe = reply["realtime_safe"]
            state.has_header = reply["has_header"]
            state.header_pure = reply["header_pure"]
        if failures:
            # Match the former serial schedule, including stable ties.
            first = max((s for s in states if s.name in failures), key=lambda s: s.lines)
            raise failures[first.name]

    @staticmethod
    def _demand_instances(states: Sequence[_GroupState], program: ModuleUnitGraph, *, dce: bool) -> None:
        graphs = {state.name: state.graph if state.stale else state.record.graph for state in states}
        owners = {name: group for group, graph in graphs.items() for name in graph.instances}
        graphs[CompilationGroups.PROGRAM] = program
        reached: dict[str, set[str]] = {group: set() for group in graphs}
        pending = [(group, name) for group, graph in graphs.items() for name in graph.roots]
        while pending:
            group, name = pending.pop()
            graph = graphs[group]
            if name not in graph.edges:
                owner = owners.get(name)
                if owner is not None and owner != group:
                    pending.append((owner, name))
                continue
            if name in reached[group]:
                continue
            reached[group].add(name)
            pending.extend((group, target) for target in graph.edges[name])
        for state in states:
            instances = graphs[state.name].instances
            state.kept_instances = instances & reached[state.name] if dce else instances

    def _prove_realtime(self, workers, program_unit: IRModule, states: Sequence[_GroupState]) -> set[str]:
        """Realtime proofs across units; returns reused groups to lower again.

        Each unit proves functions through its own definitions (the program
        unit here, stale units in their workers) and returns the calls it
        cannot resolve; a reused unit's part of a proof is the one its record
        kept, since its code has not changed. A call into another unit's export
        continues the proof there; any other call must be a program-wide
        realtime-safe external; calls between units must not form a cycle.
        Roots are every unit's realtime functions. A reused group whose
        function a proof reaches without a recorded proof is returned.
        """
        exporters = {function.name: "" for function in program_unit.function_defs if not function.is_static}
        for name, owner in self._exporters(states).items():
            exporters.setdefault(name, owner)
        program_safe = set(program_unit.realtime_safe_externals)
        by_name = {state.name: state for state in states}
        pending: list[tuple[str, str, tuple[str, ...]]] = []
        proven: set[tuple[str, str]] = set()
        for function in program_unit.function_defs:
            if function.is_realtime:
                pending.append(("", function.name, ()))
                proven.add(("", function.name))
        for state in states:
            if state.stale:
                program_safe |= state.realtime_safe
                state.realtime_proofs = {}
                roots = state.realtime_roots
            else:
                roots = state.record.realtime_roots
            for root in roots:
                pending.append((state.name, root, ()))
                proven.add((state.name, root))
        edges: dict[tuple[str, str], list[tuple[str, str]]] = {}
        reached: dict[str, set[str]] = {}
        needed: set[str] = set()
        while pending:
            by_group: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
            for group, name, path in pending:
                by_group.setdefault(group, []).append((name, path))
            pending = []
            calls: list[tuple[str, str, str, tuple[str, ...]]] = []
            if "" in by_group:
                names, paths = zip(*by_group.pop(""), strict=True)
                calls.extend(("", *call) for call in IRVerifier.prove_realtime_within(program_unit, names, paths))
            requested = []
            for group, items in sorted(by_group.items()):
                owner = by_name[group]
                if owner.stale:
                    requested.append(group)
                    for name, _path in items:
                        owner.realtime_proofs.setdefault(name, [])
                    continue
                # A reused unit resumes the proof from its record.
                for name, path in items:
                    callees = owner.record.realtime_proofs.get(name)
                    if callees is None:
                        needed.add(group)
                        continue
                    calls.extend((group, name, callee, (*path, name)) for callee in callees)
            requests = (
                (
                    by_name[group].worker,
                    {
                        "op": "realtime",
                        "group": group,
                        "names": [name for name, _path in by_group[group]],
                        "paths": [path for _name, path in by_group[group]],
                    },
                )
                for group in requested
            )
            for group, (_worker, reply) in zip(requested, self._exchange(workers, requests), strict=True):
                proofs = by_name[group].realtime_proofs
                for start, callee, path in reply["pending"]:
                    calls.append((group, start, callee, path))
                    if callee not in proofs[start]:
                        proofs[start].append(callee)
            for group, start, callee, path in calls:
                owner = exporters.get(callee)
                if owner is not None and owner != group:
                    reached.setdefault(group, set()).add(callee)
                    target = (owner, callee)
                    edges.setdefault((group, start), []).append(target)
                    if target not in proven:
                        proven.add(target)
                        pending.append((owner, callee, path))
                elif callee in program_safe:
                    reached.setdefault(group, set()).add(callee)
                else:
                    raise ValueError(
                        f"IR realtime backstop rejected external/runtime call {callee!r} via {' -> '.join(path)}"
                    )
        self._reject_realtime_cycles(edges)
        for state in states:
            if state.stale:
                state.realtime_reached = frozenset(reached.get(state.name, ()))
        program_unit.realtime_safe_externals.update(reached.get("", ()))
        return needed

    @staticmethod
    def _reject_realtime_cycles(edges: Mapping[tuple[str, str], Sequence[tuple[str, str]]]) -> None:
        """A realtime call chain that leaves a unit and comes back is recursion no unit sees alone."""
        color: dict[tuple[str, str], int] = {}
        for start in sorted(edges):
            if start in color:
                continue
            stack = [start]
            positions = [0]
            color[start] = 1
            while stack:
                node = stack[-1]
                successors = edges.get(node, ())
                if positions[-1] >= len(successors):
                    color[node] = 2
                    stack.pop()
                    positions.pop()
                    continue
                successor = successors[positions[-1]]
                positions[-1] += 1
                if color.get(successor) == 1:
                    cycle = " -> ".join(name for _group, name in (*stack, successor))
                    raise ValueError(f"IR realtime backstop rejected recursive call cycle via {cycle}")
                if successor not in color:
                    color[successor] = 1
                    stack.append(successor)
                    positions.append(0)

    def lower_group(
        self,
        analyzed,
        filename,
        options,
        source_map,
        groups,
        name,
        facts,
        *,
        unit_facts: ModuleLoweringFacts | None = None,
        shard_index: int = 0,
        shard_count: int = 1,
        fragment_kind: str = "",
        fragment_symbol: str = "",
        unit_key: str | None = None,
    ) -> IRModule:
        """Lower only what one group owns; shared declarations are merged later."""
        unit = self._lower(
            analyzed,
            filename,
            options,
            source_map,
            groups,
            name,
            facts,
            unit_facts=unit_facts,
            declarations_elsewhere=True,
            modular_headers=True,
            shard_index=shard_index,
            shard_count=shard_count,
            fragment_kind=fragment_kind,
            fragment_symbol=fragment_symbol,
            native_defines=self._native_defines,
        )
        if options.debug and name != CompilationGroups.PROGRAM and not fragment_kind:
            unit.debug_cfile = (
                f"{NativeLinkPlan.output_prefix(options.units_prefix or '')}.{self.unit_name(unit_key or name)}.c"
            )
        return unit

    @staticmethod
    def _mark_stale(states: Iterable[_GroupState]) -> None:
        for state in states:
            state.record = None

    @staticmethod
    def _solve_errors(
        units: list[tuple[str, tuple[ErrorClause, ...]]],
        raises: bool,
        facts: ProgramLoweringFacts,
        *,
        stdlib_archive: StdlibArchivePartition | None = None,
    ):
        clauses = [rule for _, rules in units for rule in rules]
        if stdlib_archive is not None:
            clauses.extend(stdlib_archive.effect_clauses)
        if raises:
            clauses.append(ErrorClause("E", "1"))
        solution = ErrorEffectAnalysis.solve_units(clauses)
        owners = {}
        for owner, rules in units:
            for rule in rules:
                if (
                    rule.head.startswith("T:__btrc_entry_")
                    and rule.first.startswith("T:")
                    and rule.head == "T:__btrc_entry_" + rule.first[2:]
                    and rule.first[2:] in facts.error_definitions
                ):
                    owners.setdefault(rule.first[2:], owner)
        entries: dict[str, set[str]] = {}
        for target, owner in owners.items():
            if stdlib_archive is not None and stdlib_archive.owns_function(target):
                continue
            thunk = "__btrc_entry_" + target
            if solution.may_throw(target) or solution.holds(ErrorEffectAnalysis.entry_handler(thunk)):
                entries.setdefault(owner, set()).add(thunk)
        return solution, entries

    def error_inputs(self, unit: IRModule, name: str) -> tuple[tuple[ErrorClause, ...], bool, frozenset[str]]:
        return ErrorEffectAnalysis(unit, self._runtime_catalog, HOSTED_ABI).unit_inputs(name)

    def optimize_unit(
        self,
        unit: IRModule,
        options: CompilerOptions,
        releases: bool,
        *,
        unneeded_instances: frozenset[str] = frozenset(),
        kept_instances: frozenset[str] = frozenset(),
        error_solution: ErrorEffectSolution | None = None,
    ) -> None:
        """Stage-five optimization of one module unit."""
        IRVerifier(unit).validate_schema()
        IROptimizer(
            unit,
            dce=options.dce,
            runtime_catalog=self._runtime_catalog,
            freestanding_runtime=self._freestanding_runtime,
            module_unit=True,
            program_cyclable_release=releases,
            unneeded_instances=unneeded_instances,
            kept_instances=kept_instances,
            error_solution=error_solution,
        ).optimize()

    def finalize_unit(self, unit: IRModule) -> None:
        """Materialize an optimized unit's runtime and headers for emission."""
        self._finalize(unit)

    @staticmethod
    def _exporters(states: Sequence[_GroupState]) -> dict[str, str]:
        """Which group defines each externally linked function."""
        exporters: dict[str, str] = {}
        for state in states:
            names = state.exports if state.stale else state.record.exports
            for name in names:
                exporters.setdefault(name, state.name)
        return exporters


class ModuleUnitWorker:
    """The worker side of a module-unit compile.

    It lowers the groups it is given, keeps their units, and answers the
    owner's realtime and finish requests about them. It runs in a
    forked copy of the owner, which shares the analyzed program and shared
    declarations, or in the owner itself.
    """

    def __init__(
        self, compiler: ModuleUnitCompiler, lowering: tuple, header_index: ModularHeaderIndex, *, profiled: bool = False
    ) -> None:
        self._compiler = compiler
        self._lowering = lowering
        self._header_index = header_index
        self._units: dict[str, IRModule] = {}
        self._headers: dict[str, tuple[IRModule, tuple[set[str], ...], frozenset[str], bool, bool]] = {}
        # A forked copy runs in another process and, when profiled, keeps its
        # own report for the owner to print.
        self._profiled = profiled
        self._owner_process = os.getpid()
        self._idle_since: float | None = None
        self._waited = 0.0
        self._requests = dict.fromkeys(_TIMED_OPERATIONS, 0)
        self._busy = dict.fromkeys(_TIMED_OPERATIONS, 0.0)

    def __call__(self, request: dict) -> dict:
        """Answer one request; a profiled forked worker also times it.

        It counts the idle time before each request from its first one
        (`w-wait`), and each operation's requests and busy time. The owner asks
        for the report just before it closes the pool; an in-process worker's
        time is the owner's own.
        """
        try:
            if not self._profiled or os.getpid() == self._owner_process:
                return self._answer(request)
            return self._timed_answer(request)
        except (CodegenError, ValueError) as error:
            if os.getpid() == self._owner_process:
                raise
            if request["op"] == "lower":
                return {"diagnostic": error}
            return {"ordered_failure": error}

    def _timed_answer(self, request: dict) -> dict:
        started = time.perf_counter()
        if self._idle_since is not None:
            self._waited += started - self._idle_since
        operation = request["op"]
        if operation == "timing":
            return {"timing": self._timing_report()}
        try:
            return self._answer(request)
        finally:
            self._idle_since = time.perf_counter()
            self._requests[operation] = self._requests.get(operation, 0) + 1
            self._busy[operation] = self._busy.get(operation, 0.0) + self._idle_since - started

    def _timing_report(self) -> str:
        """`pid=<pid> requests=lower:n,... busy=lower:Nus,... w-wait=Nus`."""
        requests = ",".join(f"{operation}:{self._requests[operation]}" for operation in _TIMED_OPERATIONS)
        busy = ",".join(f"{operation}:{int(self._busy[operation] * 1_000_000)}us" for operation in _TIMED_OPERATIONS)
        return f"pid={os.getpid()} requests={requests} busy={busy} w-wait={int(self._waited * 1_000_000)}us"

    def _answer(self, request: dict) -> dict:
        operation = request["op"]
        group = request["group"]
        if operation == "lower":
            return self._lower(
                group,
                base_group=request.get("base", group),
                shard_index=request.get("shard", 0),
                shard_count=request.get("shards", 1),
                fragment_kind=request.get("fragment_kind", ""),
                fragment_symbol=request.get("fragment_symbol", ""),
                error_group=request.get("error_group", ""),
            )
        unit = self._units[group]
        if operation == "realtime":
            return {"pending": IRVerifier.prove_realtime_within(unit, request["names"], request["paths"])}
        if operation == "finish":
            return self._finish(group, unit, request)
        raise CodegenError(f"unknown module-unit request {operation!r}")

    def _lower(
        self,
        group: str,
        *,
        base_group: str = "",
        shard_index: int = 0,
        shard_count: int = 1,
        fragment_kind: str = "",
        fragment_symbol: str = "",
        error_group: str = "",
    ) -> dict:
        analyzed, filename, options, source_map, groups, facts = self._lowering
        unit_facts = ModuleLoweringFacts()
        unit = self._compiler.lower_group(
            analyzed,
            filename,
            options,
            source_map,
            groups,
            base_group or group,
            facts,
            unit_facts=unit_facts,
            shard_index=shard_index,
            shard_count=shard_count,
            fragment_kind=fragment_kind,
            fragment_symbol=fragment_symbol,
            unit_key=group,
        )
        # Only the program unit's adapter units reach the link plan; declarations
        # already copied every native sidecar unit into program_unit.native_units.
        unexpected_native = set(unit.native_units) - self._compiler._declarations_native_units
        if unexpected_native:
            raise CodegenError(
                f"native adapters belong to the program unit; group {group!r} lowered {sorted(unexpected_native)}"
            )
        unit.native_units.clear()
        self._header_index.prepare_prologue(unit, base_group or group)
        owns_header = (
            (not fragment_kind and shard_index == 0)
            or (fragment_kind == "base" and shard_index == 0)
            or fragment_kind in ("class", "method")
        )
        has_header = False
        header_pure = False
        if owns_header:
            header_mod, header_provided, header_exported, is_empty = self._header_index.extract_header_ir(
                unit, base_group
            )
            archive = self._compiler._stdlib_archive
            if archive is not None and not is_empty:
                archive.partition(header_mod)
                is_empty = not (
                    header_mod.struct_forwards
                    or header_mod.enum_defs
                    or header_mod.function_pointer_typedefs
                    or header_mod.typedef_defs
                    or header_mod.tagged_union_defs
                    or header_mod.struct_defs
                    or header_mod.function_decls
                    or header_mod.global_decls
                    or header_mod.gpu_descriptors
                )
            has_header = not is_empty
            header_pure = self._header_index.header_is_pure(header_mod, is_empty, base_group or group)
            self._headers[group] = (header_mod, header_provided, header_exported, is_empty, header_pure)
        self._units[group] = unit
        resolved_error_group = error_group or self._compiler.unit_name(group)
        return {
            "exports": tuple(function.name for function in unit.function_defs if not function.is_static),
            "graph": ModuleUnitGraph.from_unit(unit, unit_facts),
            "error_inputs": self._compiler.error_inputs(unit, resolved_error_group),
            "releases": IROptimizer.releases_cyclable_values(unit),
            "realtime_roots": tuple(function.name for function in unit.function_defs if function.is_realtime),
            "realtime_safe": frozenset(unit.realtime_safe_externals),
            "has_header": has_header,
            "header_pure": header_pure,
        }

    def _finish(self, group: str, unit: IRModule, request: dict) -> dict:
        """Optimize and emit the unit with the program facts the owner settled."""
        _analyzed, _filename, options, _source_map, groups, _facts = self._lowering
        unit.realtime_safe_externals.update(request["realtime_safe"])
        analysis = ErrorEffectAnalysis(unit, self._compiler._runtime_catalog, HOSTED_ABI)
        resolved_error_group = request.get("error_group") or self._compiler.unit_name(group)
        error_solution = analysis.unit_solution(resolved_error_group, request["error_atoms"])
        error_solution.owned_entries = request["entries"]
        self._compiler.optimize_unit(
            unit,
            options,
            request["releases"],
            unneeded_instances=request["unneeded_instances"],
            kept_instances=request["kept_instances"],
            error_solution=error_solution,
        )
        # The owner refuses these over the whole program; a worker only reports.
        hosted = IROptimizer.unavailable_hosted_references(unit, self._compiler.unavailable_hosted())
        archive = self._compiler._stdlib_archive
        funcs_before = len(unit.function_defs)
        if archive is not None:
            archive.partition(unit)
        if archive is not None and len(unit.function_defs) < funcs_before:
            helpers = tuple(
                sorted(
                    IROptimizer(
                        unit,
                        dce=False,
                        runtime_catalog=self._compiler._runtime_catalog,
                        freestanding_runtime=self._compiler._freestanding_runtime,
                    ).referenced_helpers()
                    - archive.archive_helpers
                )
            )
        else:
            helpers = tuple(sorted(helper.name for helper in unit.helper_decls))
        is_fragment = bool(request.get("fragment", False))
        if is_fragment:
            FragmentLocalQualifier.qualify(unit, request.get("fragment_tag", ""))
        self._compiler.finalize_unit(unit)
        # Emit this unit's/fragment's modular header (even when its `.c` is not kept).
        hdr_info = self._headers.get(group)
        header_name = request.get("header_name", "")
        header_text = ""
        header_pure = False
        header_provided: tuple[set[str], ...] | None = None
        if hdr_info is not None:
            header_mod, header_provided, header_exported, is_empty, header_pure = hdr_info
            if header_name and not is_empty:
                header_text = self._header_index.emit_header(
                    header_mod,
                    header_name,
                    request.get("dep_headers", ()),
                    header_exported,
                    self._compiler._freestanding_runtime,
                )
        # Imported C implementations define symbols outside the btrc AST.
        # Their owning unit must survive even without btrc definitions, and so
        # must a module of nothing but @gpu kernels: it defines no C function,
        # yet other units link against the shader descriptors it owns.
        kept = (
            any(not function.is_static for function in unit.function_defs)
            or any(not declaration.is_extern for declaration in unit.global_decls)
            or bool(unit.gpu_descriptors)
            or any(
                isinstance(declaration, IRInclude) and declaration.header.endswith(".c")
                for declaration in unit.preprocessor_decls
            )
        )
        pkg_headers: tuple[str, ...] = tuple(request.get("pkg_headers", ()))
        uses_program_header = False
        if is_fragment:
            if header_provided is None:
                header_provided = self._header_index.imported_declarations(unit)
            skip_includes = (
                {f"1:{h}" for h in _STANDARD_INCLUDE_SET}
                | {
                    self._header_index._directive_key(d)
                    for d in self._header_index.user_directives
                    if isinstance(d, IRInclude)
                }
                | {f"0:{inc.header}" for inc in self._header_index.native_includes}
            )
            text = ""
            if kept:
                payload = CEmitter().emit_fragment(unit, header_provided, skip_includes, header_guards=True)
                # Shard assembly sees the cached C sections, not the typed receiver.
                idx = self._header_index
                layouts = []
                for sym in unit.required_instance_layouts:
                    if sym in idx.inst_header_by_class:
                        layouts.append("0:" + idx.inst_header_by_class[sym])
                    else:
                        owner = idx.class_and_interface_owner.get(sym)
                        if owner and owner not in request["empty_groups"]:
                            layouts.append("0:" + idx.group_headers[owner])
                payload.extra_includes += tuple(layouts)
                text = payload.encode()
            pkg_headers = ()
        else:
            if kept:
                text, uses_program_header = self._header_index.emit_modular_unit(
                    unit,
                    group=request.get("base", group),
                    own_header=request.get("own_header", ""),
                    dep_headers=request.get("dep_headers", ()),
                    pkg_headers=pkg_headers,
                    empty_groups=request.get("empty_groups", frozenset()),
                    header_provided=header_provided,
                    is_program_unit=False,
                )
            else:
                text = ""
                pkg_headers = ()
        # The groups whose bodies or positions the unit copied.
        sources = set(unit.consulted_sources)
        consulted = {groups.group_of(source) for source in sources if isinstance(source, str) and source}
        return {
            "kept": kept,
            "module_roots": self._compiler.module_roots(unit)
            if kept and request.get("base", group) not in self._header_index.stdlib_groups
            else (),
            "effect_reads": error_solution.reads,
            "text": text,
            "exports": tuple(sorted(function.name for function in unit.function_defs if not function.is_static)),
            "entry": any(function.name in {"main", "btrc_main"} for function in unit.function_defs),
            "helpers": helpers,
            "sources": tuple(sorted(consulted - {CompilationGroups.PROGRAM})),
            "hosted": tuple(hosted),
            "header_name": header_name if header_text else "",
            "header_text": header_text,
            "header_pure": header_pure,
            "pkg_headers": pkg_headers,
            "uses_program_header": uses_program_header,
        }
